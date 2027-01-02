"""Starts the real containers, a demo app, a database and an LLM that gives prepared answers."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "explorer-sandbox-test"
DATABASE = f"{PROJECT}-database"
TOKEN = "token-of-the-tests"
KEY = "llm-key-of-the-tests"


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True, **kwargs)


def free_port():
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return found.getsockname()[1]


class Llm:
    """An OpenAI-compatible server. Each answer is one tool call: its name and arguments."""

    def __init__(self):
        self.answers = []
        self.requests = []
        llm = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                llm.requests.append({"path": self.path, "headers": dict(self.headers), **body})
                name, arguments = llm.answers.pop(0) if llm.answers else ("finish", {})
                call = {"name": name, "arguments": json.dumps(arguments)}
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": f"call{len(llm.requests)}", "type": "function", "function": call}
                    ],
                }
                answer = json.dumps(
                    {
                        "id": "1",
                        "object": "chat.completion",
                        "created": 1,
                        "model": body["model"],
                        "choices": [
                            {"index": 0, "finish_reason": "tool_calls", "message": message}
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                """Keep test output quiet."""

        self.server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Explorer:
    def __init__(self, port, llm):
        self.port = port
        self.llm = llm

    def run(self, url, *answers, seconds=90):
        """Send a job through the gateway. The LLM gives the answers in this order."""
        self.llm.answers = list(answers)
        self.llm.requests.clear()
        job = {
            "url": url,
            "allow_private": True,
            "seconds": seconds,
            "llm_url": f"http://localhost:{self.llm.port}/v1",
            "llm_key": KEY,
            "llm_model": "prepared-answers",
            "llm_thinking": "low",
        }
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/explore",
            json.dumps(job).encode(),
            {"Authorization": f"Bearer {TOKEN}"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=seconds + 60) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)


@pytest.fixture(scope="session")
def demo_app():
    """todo_good, reachable from containers. Its address is the one the user would type."""
    command = [sys.executable, ROOT / "demo_apps/todo_good/server.py", "--host", "0.0.0.0"]
    with subprocess.Popen([*command, "--port", "0"], stdout=subprocess.PIPE, text=True) as process:
        port = process.stdout.readline().strip().rpartition(":")[2]
        yield f"http://localhost:{port}/"
        process.terminate()


@pytest.fixture(scope="session")
def explorer():
    llm = Llm()
    port = free_port()
    env = {**os.environ, "GATEWAY_TOKEN": TOKEN, "GATEWAY_PORT": str(port)}
    compose = ["compose", "-p", PROJECT, "-f", str(ROOT / "docker-compose.yml")]
    services = ["gateway", "sandbox"]
    try:
        docker(*compose, "up", "--build", "--wait", *services, env=env)
        yield Explorer(port, llm)
    finally:
        docker(*compose, "down", "--timeout", "1", env=env)
        llm.server.shutdown()


@pytest.fixture(scope="session")
def database(explorer):
    """A real PostgreSQL next to the gateway. Return its addresses."""
    port = free_port()
    docker(
        *("run", "--rm", "--detach", "--name", DATABASE, "--network", f"{PROJECT}_outside"),
        *("-e", "POSTGRES_PASSWORD=test", "-p", f"0.0.0.0:{port}:5432", "postgres:17-alpine"),
    )
    try:
        wait_until_ready(DATABASE)
        details = json.loads(docker("inspect", DATABASE).stdout)[0]
        network = details["NetworkSettings"]["Networks"][f"{PROJECT}_outside"]
        yield {
            "by name": (DATABASE, 5432),
            "by address": (network["IPAddress"], 5432),
            "through this computer": (network["Gateway"], port),
        }
    finally:
        docker("stop", "--time", "1", DATABASE)


def wait_until_ready(database):
    """Ask over the network: while it sets itself up, the database answers only locally."""
    deadline = time.monotonic() + 30
    while True:
        try:
            docker("exec", database, "pg_isready", "--host", "127.0.0.1")
            return
        except subprocess.CalledProcessError:
            if time.monotonic() > deadline:
                raise
        time.sleep(0.2)
