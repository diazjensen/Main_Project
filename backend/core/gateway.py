"""The sandbox's only way out. It runs in its own container, next to the explorer sandbox.

The explorer's AI writes and runs its own code, so that code is not trusted. Its container has no
network except this gateway, which has three ports:
- control: the platform sends a job here. It needs the token, which the sandbox does not have.
- proxy: opens the site of the current job, and nothing else.
- LLM: passes requests to the LLM of the current job and adds the key, so the sandbox has no key.
Without a job, the proxy and the LLM port refuse everything.

This file uses only the standard library, because its container has nothing else.
"""

import asyncio
import hmac
import http.client
import json
import logging
import os
import socket
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

from core.guard import MAX_HEAD, FilterProxy

logger = logging.getLogger(__name__)

MAX_SECONDS = 300
MAX_LLM_REQUESTS = 40
MAX_BODY = 20 * 1024 * 1024  # LLM requests can hold screenshots.
MAX_RESULT = 256 * 1024
LLM_TIMEOUT = 180
CHAT_PATH = "/v1/chat/completions"
# The sandbox starts again after each job. After many short jobs, Docker waits up to a minute.
SANDBOX_START = 60
RETRY_PAUSE = 0.3


class BadRequest(Exception):
    """The request cannot be read or is not allowed."""


@dataclass
class Job:
    url: str
    targets: frozenset[tuple[str, int]]
    allow_private: bool
    seconds: float
    llm_url: str
    llm_key: str
    llm_model: str
    llm_thinking: str
    llm_requests: int = 0

    @classmethod
    def read(cls, body: bytes) -> Self:
        try:
            data = json.loads(body)
            url = str(data["url"])
            seconds = float(data["seconds"])
            parts = urlsplit(url)
            port = parts.port
            llm_url, llm_key, llm_model = (
                str(data[f"llm_{name}"]) for name in ("url", "key", "model")
            )
        except (ValueError, KeyError, TypeError) as e:
            raise BadRequest(f"The job is not valid: {e!r}") from e
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise BadRequest("The job needs a full http or https URL")
        if not 0 < seconds <= MAX_SECONDS:
            raise BadRequest(f"seconds must be at most {MAX_SECONDS}")
        # A site on the default ports may move between http and https.
        ports = {port} if port and port not in {80, 443} else {80, 443}
        return cls(
            url=url,
            targets=frozenset((parts.hostname, number) for number in ports),
            allow_private=data.get("allow_private") is True,
            seconds=seconds,
            llm_url=llm_url,
            llm_key=llm_key,
            llm_model=llm_model,
            llm_thinking=str(data.get("llm_thinking", "low")),
        )


class Gateway:
    """Use it with `async with`. Port 0 means any free port."""

    def __init__(
        self,
        token: str,
        sandbox: tuple[str, int],
        *,
        host: str,
        control_port: int = 0,
        proxy_port: int = 0,
        llm_port: int = 0,
        loopback: str | None = None,
    ) -> None:
        if not token:
            raise ValueError("The gateway needs a token")
        self.token = token
        self.sandbox = sandbox
        self.host = host
        self.control_port = control_port
        self.llm_port = llm_port
        self.loopback = loopback  # In a container, localhost means the container itself.
        self.proxy = FilterProxy(frozenset(), only=frozenset(), host=host, port=proxy_port)
        self.proxy.loopback = loopback
        self.job: Job | None = None
        self._lock = asyncio.Lock()
        self._servers: list[asyncio.Server] = []

    @property
    def proxy_port(self) -> int:
        return urlsplit(self.proxy.url).port or 0

    async def __aenter__(self) -> Self:
        await self.proxy.__aenter__()
        for handler, port in ((self._control, self.control_port), (self._llm, self.llm_port)):
            self._servers.append(await asyncio.start_server(handler, self.host, port))
        self.control_port, self.llm_port = (
            server.sockets[0].getsockname()[1] for server in self._servers
        )
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        for server in self._servers:
            server.close()
        await self.proxy.__aexit__(kind, error, trace)

    # Jobs from the platform.

    async def _control(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            method, path, headers, body = await read_request(reader)
            sent = headers.get("authorization", "")
            if not hmac.compare_digest(sent.encode(), f"Bearer {self.token}".encode()):
                status, answer = 401, as_error("The token is wrong")
            elif (method, path) != ("POST", "/explore"):
                status, answer = 404, as_error("Only POST /explore is known")
            else:
                job = Job.read(body)
                async with self._lock:  # One job at a time, because the rules belong to the job.
                    status, answer = await self._run(job)
        except BadRequest as e:
            status, answer = 400, as_error(str(e))
        await respond(writer, status, answer)

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def _run(self, job: Job) -> tuple[int, bytes]:
        loop = asyncio.get_running_loop()
        end = loop.time() + job.seconds
        try:
            async with asyncio.timeout_at(end):
                # Code of the last job may still run until a new sandbox answers. So nothing is
                # opened before that.
                await self._wait_for_sandbox(loop.time() + min(SANDBOX_START, job.seconds / 2))
                self._open(job)
                seconds = end - loop.time()
                task = {"url": job.url, "seconds": seconds, "thinking": job.llm_thinking}
                url = f"http://{self.sandbox[0]}:{self.sandbox[1]}/"
                return await asyncio.to_thread(post_json, url, task, None, seconds, MAX_RESULT)
        except TimeoutError:
            return 504, as_error(f"The explorer did not finish within {job.seconds:g} seconds")
        except (OSError, http.client.HTTPException) as e:
            return 502, as_error(f"The sandbox did not answer: {e!r}")
        finally:
            await self._close()

    def _open(self, job: Job) -> None:
        self.proxy.problems.clear()
        self.proxy.allowed = job.targets if job.allow_private else frozenset()
        self.proxy.only = job.targets
        self.job = job

    async def _close(self) -> None:
        self.job = None
        self.proxy.only = self.proxy.allowed = frozenset()
        await self.proxy.disconnect()

    async def _wait_for_sandbox(self, give_up: float) -> None:
        """Wait until a sandbox accepts a job. One that already has a job refuses connections."""
        while True:
            try:
                _, writer = await asyncio.open_connection(*self.sandbox)
            except (ConnectionRefusedError, socket.gaierror):  # It is starting.
                if asyncio.get_running_loop().time() > give_up:
                    raise
                await asyncio.sleep(RETRY_PAUSE)
            else:
                writer.close()
                return

    # LLM requests from the sandbox.

    async def _llm(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            method, path, _, body = await read_request(reader)
            status, answer = await self._ask_llm(method, path, body)
        except BadRequest as e:
            status, answer = 400, as_error(str(e))
        except (OSError, http.client.HTTPException) as e:
            logger.warning("the LLM did not answer: %r", e)
            status, answer = 502, as_error("The LLM did not answer")
        await respond(writer, status, answer)

    async def _ask_llm(self, method: str, path: str, body: bytes) -> tuple[int, bytes]:
        job = self.job
        if job is None:
            return 403, as_error("There is no job")
        if (method, path) != ("POST", CHAT_PATH):
            return 404, as_error(f"Only POST {CHAT_PATH} is known")
        if job.llm_requests >= MAX_LLM_REQUESTS:
            return 429, as_error("This job has used all its LLM requests")
        job.llm_requests += 1
        try:
            # The sandbox must not be able to use a model that costs more.
            request = {**json.loads(body), "model": job.llm_model}
        except (ValueError, TypeError) as e:
            raise BadRequest("The body is not a JSON object") from e
        url = job.llm_url.rstrip("/") + CHAT_PATH.removeprefix("/v1")
        host = urlsplit(url).hostname
        if self.loopback and host in {"localhost", "127.0.0.1"}:
            url = url.replace(host, self.loopback, 1)
        return await asyncio.to_thread(post_json, url, request, job.llm_key, LLM_TIMEOUT)


def as_error(message: str) -> bytes:
    return json.dumps({"error": message}).encode()


async def read_request(reader: asyncio.StreamReader) -> tuple[str, str, dict[str, str], bytes]:
    """Read a request with a Content-Length. Return the method, path, headers and body."""
    try:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        first, *lines = head.removesuffix("\r\n\r\n").split("\r\n")
        method, path, _ = first.split(" ")
        pairs = (line.partition(":") for line in lines)
        headers = {name.strip().lower(): value.strip() for name, _, value in pairs}
        length = int(headers.get("content-length", "0"))
        if not 0 <= length <= MAX_BODY or len(head) > MAX_HEAD:
            raise BadRequest("The request is too large")
        return method, path, headers, await reader.readexactly(length)
    except (ValueError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
        raise BadRequest("The request cannot be read") from e


async def respond(writer: asyncio.StreamWriter, status: int, body: bytes) -> None:
    head = (
        f"HTTP/1.1 {status} {http.client.responses.get(status, 'Status')}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    try:
        writer.write(head.encode() + body)
        await writer.drain()
    except OSError as e:
        logger.debug("the answer was not read: %r", e)
    finally:
        writer.close()


def post_json(
    url: str, data: dict[str, Any], token: str | None, timeout: float, limit: int = MAX_BODY
) -> tuple[int, bytes]:
    """Send JSON and return the status and body."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    connect = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = connect(host, parts.port, timeout=timeout)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        connection.request("POST", parts.path or "/", json.dumps(data).encode(), headers)
        answer = connection.getresponse()
        body = answer.read(limit + 1)
        if len(body) > limit:
            raise http.client.HTTPException("The answer is too large")
        return answer.status, body
    finally:
        connection.close()


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    gateway = Gateway(
        os.environ["GATEWAY_TOKEN"],
        ("sandbox", 8000),
        host=os.environ["GATEWAY_HOST"],
        control_port=8090,
        proxy_port=8080,
        llm_port=8081,
        loopback="host.docker.internal",
    )
    async with gateway:
        logger.info("The gateway is ready")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
