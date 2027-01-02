"""Waits for one job, runs it, answers and stops. Docker then starts a clean sandbox again.

This is the first process of the container. When it stops, everything that the AI's code may have
left running stops too, and the next job finds nothing of this one.
"""

import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

MAX_JOB = 64 * 1024
MAX_RESULT = 128 * 1024
PR_SET_DUMPABLE = 4


def protect_this_process() -> None:
    """Keep other processes of the same user from reading or changing this one."""
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl failed")


def run(command: tuple[str, ...], job: bytes, seconds: float) -> tuple[int, bytes]:
    """Run the explorer and return a status and its JSON answer."""
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
    ) as process:
        try:
            output, _ = process.communicate(job, timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            return 504, error("The explorer took too long")
    lines = output.strip().splitlines()
    if process.returncode != 0 or not lines:
        return 500, error(f"The explorer stopped with exit code {process.returncode}")
    if len(lines[-1]) > MAX_RESULT:
        return 500, error("The answer of the explorer is too large")
    return 200, lines[-1]


def error(message: str) -> bytes:
    return json.dumps({"error": message}).encode()


class Server(HTTPServer):
    allow_reuse_address = False  # Otherwise other programs could share the port.


class Handler(BaseHTTPRequestHandler):
    explorer = (sys.executable, "explore.py")
    finished = False

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_JOB:
            self.send_error(413)
            return
        job = self.rfile.read(length)
        try:
            seconds = min(float(json.loads(job)["seconds"]), 300)
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        Handler.finished = True
        # Nobody else gets in during the job. The port stays taken, so that the AI's code cannot
        # open it and pretend to be the next, clean sandbox.
        self.server.socket.shutdown(socket.SHUT_RDWR)
        status, answer = run(self.explorer, job, seconds)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


def main() -> None:
    protect_this_process()
    with Server((os.environ["SANDBOX_HOST"], 8000), Handler) as server:
        while not Handler.finished:
            server.handle_request()


if __name__ == "__main__":
    main()
