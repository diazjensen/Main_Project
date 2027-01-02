"""Phase 5: the sandbox reaches only the site of its job and the LLM, and only during the job."""

import asyncio
import http.client
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

import pytest

from core.gateway import MAX_LLM_REQUESTS, Gateway, post_json
from tests.conftest import Site

TOKEN = "gateway-token"
Work = Callable[[dict[str, Any]], dict[str, Any]]


class Server:
    """Answers POST requests with a function, and keeps what it got."""

    def __init__(self, work: Callable[[str, dict[str, Any]], dict[str, Any]]) -> None:
        self.requests: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.piece = 1024 * 1024
        self.pause = 0.0
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append((self.path, body, dict(self.headers)))
                answer = json.dumps(work(self.path, body)).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                for start in range(0, len(answer), server.piece):
                    self.wfile.write(answer[start : start + server.piece])
                    time.sleep(server.pause)

            def log_message(self, format: str, *args: object) -> None:
                """Keep test output quiet."""

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = ("127.0.0.1", self.server.server_port)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def llm() -> Iterator[Server]:
    server = Server(lambda path, body: {"choices": [body["model"]]})
    yield server
    server.close()


class Setup:
    """A gateway and a stand-in for the sandbox, whose work is a function of the test."""

    def __init__(self, llm: Server) -> None:
        self.llm = llm
        self.gateway: Gateway | None = None
        self.sandbox: Server | None = None

    def job(self, url: str, **changes: Any) -> dict[str, Any]:
        host, port = self.llm.address
        job = {
            "url": url,
            "allow_private": True,
            "seconds": 10,
            "llm_url": f"http://{host}:{port}/v1",
            "llm_key": "secret-llm-key",
            "llm_model": "chosen-model",
            "llm_thinking": "low",
        }
        return {**job, **changes}

    def run(
        self,
        work: Work,
        job: dict[str, Any],
        *,
        token: str = TOKEN,
        after: Work | None = None,
        loopback: str | None = None,
        pause: float = 0,
    ) -> tuple[int, dict[str, Any]]:
        """Send a job. `after` runs when the job is over, while the gateway still listens."""
        self.sandbox = Server(lambda path, body: work(body))
        if pause:
            self.sandbox.piece, self.sandbox.pause = 1, pause

        async def start() -> tuple[int, dict[str, Any]]:
            assert self.sandbox
            async with Gateway(
                TOKEN, self.sandbox.address, host="127.0.0.1", loopback=loopback
            ) as gateway:
                self.gateway = gateway
                url = f"http://127.0.0.1:{gateway.control_port}/explore"
                status, body = await asyncio.to_thread(post_json, url, job, token, 30)
                if after:
                    await asyncio.to_thread(after, job)
                return status, json.loads(body or b"{}")

        try:
            return asyncio.run(start())
        finally:
            self.sandbox.close()

    def fetch(self, url: str) -> int | str:
        """Open a page as the sandbox would: through the proxy of the gateway."""
        assert self.gateway
        connection = http.client.HTTPConnection("127.0.0.1", self.gateway.proxy_port, timeout=5)
        try:
            connection.request("GET", url)
            return connection.getresponse().status
        except (http.client.HTTPException, OSError) as e:
            return type(e).__name__
        finally:
            connection.close()

    def ask_llm(self, path: str = "/v1/chat/completions", **body: Any) -> int:
        assert self.gateway
        url = f"http://127.0.0.1:{self.gateway.llm_port}{path}"
        return post_json(url, {"model": "expensive-model", **body}, None, 5)[0]


@pytest.fixture
def setup(llm: Server) -> Setup:
    return Setup(llm)


def test_sandbox_reaches_only_the_site_of_the_job(
    setup: Setup, site: Site, internal_site: Site
) -> None:
    site.pages["/"] = "hello"

    def work(job: dict[str, Any]) -> dict[str, Any]:
        return {"site": setup.fetch(f"{site.url}/"), "other": setup.fetch(f"{internal_site.url}/")}

    def after(job: dict[str, Any]) -> dict[str, Any]:
        assert setup.fetch(f"{site.url}/") == "RemoteDisconnected"
        return {}

    status, answer = setup.run(work, setup.job(site.url), after=after)
    assert (status, answer) == (200, {"site": 200, "other": "RemoteDisconnected"})
    assert site.hits == ["/"]
    assert internal_site.hits == []


def test_public_sites_are_closed_too(setup: Setup, site: Site) -> None:
    def work(job: dict[str, Any]) -> dict[str, Any]:
        return {"other": setup.fetch("http://93.184.216.34/")}

    _, answer = setup.run(work, setup.job(site.url))
    assert answer == {"other": "RemoteDisconnected"}
    assert setup.gateway
    assert setup.gateway.proxy.problems == ["Not the site of this job: 93.184.216.34:80"]


def test_private_site_needs_to_be_allowed(setup: Setup, site: Site) -> None:
    def work(job: dict[str, Any]) -> dict[str, Any]:
        return {"site": setup.fetch(f"{site.url}/")}

    _, answer = setup.run(work, setup.job(site.url, allow_private=False))
    assert answer == {"site": "RemoteDisconnected"}
    assert site.hits == []


def test_open_connection_is_cut_when_the_job_ends(setup: Setup, site: Site) -> None:
    kept: list[socket.socket] = []
    target = urlsplit(site.url).netloc

    def work(job: dict[str, Any]) -> dict[str, Any]:
        assert setup.gateway
        tunnel = socket.create_connection(("127.0.0.1", setup.gateway.proxy_port), 5)
        tunnel.sendall(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
        kept.append(tunnel)
        return {"answer": tunnel.recv(100).decode().split("\r\n")[0]}

    def after(job: dict[str, Any]) -> dict[str, Any]:
        assert kept[0].recv(100) == b""
        kept[0].close()
        return {}

    _, answer = setup.run(work, setup.job(site.url), after=after)
    assert answer == {"answer": "HTTP/1.1 200 Connection established"}


def test_sandbox_never_gets_the_key_and_cannot_choose_the_model(
    setup: Setup, llm: Server, site: Site
) -> None:
    def work(job: dict[str, Any]) -> dict[str, Any]:
        return {"status": setup.ask_llm(messages=["hi"]), "other": setup.ask_llm("/v1/files")}

    def after(job: dict[str, Any]) -> dict[str, Any]:
        assert setup.ask_llm() == 403
        return {}

    _, answer = setup.run(work, setup.job(site.url), after=after)
    assert answer == {"status": 200, "other": 404}
    assert setup.sandbox
    assert "secret-llm-key" not in str(setup.sandbox.requests)
    assert TOKEN not in str(setup.sandbox.requests)
    [(path, body, headers)] = llm.requests
    assert path == "/v1/chat/completions"
    assert body == {"model": "chosen-model", "messages": ["hi"]}
    assert headers["Authorization"] == "Bearer secret-llm-key"


def test_number_of_llm_requests_is_limited(setup: Setup, llm: Server, site: Site) -> None:
    def work(job: dict[str, Any]) -> dict[str, Any]:
        return {"statuses": [setup.ask_llm() for _ in range(MAX_LLM_REQUESTS + 1)]}

    _, answer = setup.run(work, setup.job(site.url))
    assert answer["statuses"] == [200] * MAX_LLM_REQUESTS + [429]
    assert len(llm.requests) == MAX_LLM_REQUESTS


def test_control_needs_the_token(setup: Setup, site: Site) -> None:
    """Otherwise code in the sandbox could open another site for itself."""
    status, _ = setup.run(lambda job: {}, setup.job(site.url), token="wrong")
    assert status == 401
    assert setup.sandbox
    assert setup.sandbox.requests == []


def test_slow_sandbox_is_given_up_on(setup: Setup, site: Site) -> None:
    def work(job: dict[str, Any]) -> dict[str, Any]:
        time.sleep(3)
        return {}

    def after(job: dict[str, Any]) -> dict[str, Any]:
        assert setup.fetch(f"{site.url}/") == "RemoteDisconnected"
        return {}

    started = time.monotonic()
    status, answer = setup.run(work, setup.job(site.url, seconds=1), after=after)
    assert status == 504
    assert "1 seconds" in answer["error"]
    assert time.monotonic() - started < 6


@pytest.mark.parametrize(
    "changes",
    [{"url": "ftp://example.com/"}, {"url": "nonsense"}, {"seconds": "x"}, {"seconds": 0}],
)
def test_bad_job_is_refused(setup: Setup, site: Site, changes: dict[str, Any]) -> None:
    status, _ = setup.run(lambda job: {}, {**setup.job(site.url), **changes})
    assert status == 400


def test_sandbox_that_does_not_run_is_reported(site: Site, setup: Setup) -> None:
    async def start() -> tuple[int, bytes]:
        async with Gateway(TOKEN, ("127.0.0.1", 9), host="127.0.0.1") as gateway:
            url = f"http://127.0.0.1:{gateway.control_port}/explore"
            return await asyncio.to_thread(post_json, url, setup.job(site.url, seconds=1), TOKEN, 9)

    status, body = asyncio.run(start())
    assert status == 502
    assert b"sandbox" in body


def test_nothing_is_open_while_the_sandbox_restarts(setup: Setup, site: Site, llm: Server) -> None:
    """Code of the last job may still run then. It must not get the access of the new job."""
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        closed_port = found.getsockname()[1]

    async def start() -> tuple[int | str, int]:
        async with Gateway(TOKEN, ("127.0.0.1", closed_port), host="127.0.0.1") as gateway:
            setup.gateway = gateway
            url = f"http://127.0.0.1:{gateway.control_port}/explore"
            job = setup.job(site.url, seconds=4)
            running = asyncio.create_task(asyncio.to_thread(post_json, url, job, TOKEN, 9))
            while not gateway.busy:
                await asyncio.sleep(0.01)
            page = await asyncio.to_thread(setup.fetch, f"{site.url}/")
            llm_status = await asyncio.to_thread(setup.ask_llm)
            assert gateway.busy
            await running
            return page, llm_status

    assert asyncio.run(start()) == ("RemoteDisconnected", 403)
    assert site.hits == []
    assert llm.requests == []


@pytest.mark.parametrize(("allowed", "result"), [(True, 200), (False, "RemoteDisconnected")])
def test_localhost_means_this_computer_only_if_allowed(
    setup: Setup, site: Site, allowed: bool, result: int | str
) -> None:
    """In the container, `loopback` is the name of the computer that Docker runs on."""

    def work(job: dict[str, Any]) -> dict[str, Any]:
        return {"site": setup.fetch(f"{site.url}/")}

    site.pages["/"] = "hello"
    job = setup.job(site.url, allow_private=allowed)
    _, answer = setup.run(work, job, loopback="127.0.0.1")
    assert answer == {"site": result}


def test_answer_that_trickles_in_cannot_pass_the_limit(setup: Setup, site: Site) -> None:
    times: list[float] = []

    def after(job: dict[str, Any]) -> dict[str, Any]:
        times.append(time.monotonic() - started)
        return {}

    started = time.monotonic()
    answer = {"urls": ["x" * 10]}
    status, _ = setup.run(
        lambda job: answer, setup.job(site.url, seconds=1), after=after, pause=0.2
    )
    assert status == 504
    assert times[0] < 3
