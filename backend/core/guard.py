"""Keeps the browser away from internal addresses.

All browser traffic goes through a local proxy. It looks up each host, refuses internal
addresses and connects to the exact address it checked. This covers redirects, page
resources and WebSockets, and a host cannot change its address after the check.
"""

import asyncio
import contextlib
import ipaddress
import logging
import socket
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

Allowed = frozenset[tuple[str, int]]

CONNECT_TIMEOUT = 10
MAX_HEAD = 256 * 1024
REFUSED = b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n"
# IPv6 ranges that can carry an internal IPv4 address (NAT64 and 6to4).
TRANSLATED = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("2002::/16"))


class BlockedAddress(Exception):
    """The host is on an internal address that is not allowlisted."""


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in TRANSLATED):
            return False
    return ip.is_global and not ip.is_multicast


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def check_address(host: str, port: int, allowed: Allowed) -> list[str]:
    """Return the host's addresses, or raise BlockedAddress if any of them is internal."""
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(str(entry[4][0]) for entry in found))
    if (host.lower(), port) not in allowed and not all(map(is_public, addresses)):
        raise BlockedAddress(f"{host}:{port}")
    return addresses


class FilterProxy:
    """An HTTP proxy, by default on a free local port. Use it with `async with`."""

    def __init__(
        self,
        allowed: Allowed,
        *,
        only: Allowed | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.allowed = allowed
        self.only = only  # If set, every other host is refused, also public ones.
        self.loopback: str | None = None  # Another name for this computer, used inside Docker.
        self.address = (host, port)
        self.problems: list[str] = []  # Hosts that were blocked or unreachable.
        self.url = ""
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._accept, *self.address, limit=MAX_HEAD)
        self.url = f"http://{self.address[0]}:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._server:
            self._server.close()
        await self.disconnect()

    async def disconnect(self) -> None:
        """Cut every open connection."""
        for task in self._connections:
            task.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._serve(reader, writer))
        self._connections.add(task)
        task.add_done_callback(self._connections.discard)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._forward(reader, writer)
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
            logger.debug("proxy connection ended: %r", e)
        finally:
            writer.close()

    async def _forward(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        request_line, *headers = head.removesuffix("\r\n\r\n").split("\r\n")
        method, target, version = request_line.split(" ")
        tunnel = method == "CONNECT"
        url = urlsplit(f"//{target}" if tunnel else target)
        port = url.port or (None if tunnel else 80)
        if not url.hostname or port is None or (not tunnel and url.scheme != "http"):
            writer.write(REFUSED)
            return

        upstream = await self._connect(url.hostname, port)
        if upstream is None:
            # Chromium reports an error for a refused tunnel, but would show a plain HTTP
            # answer as a page. Closing without an answer makes that an error too.
            if tunnel:
                writer.write(REFUSED)
            return
        up_reader, up_writer = upstream
        try:
            if tunnel:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                # One request per connection, so every request is checked.
                dropped = ("connection:", "proxy-", "keep-alive:")
                kept = [line for line in headers if not line.lower().startswith(dropped)]
                path = (url.path or "/") + (f"?{url.query}" if url.query else "")
                lines = [f"{method} {path} {version}", *kept, "Connection: close", "", ""]
                up_writer.write("\r\n".join(lines).encode("latin-1"))
            upload = asyncio.create_task(pipe(reader, up_writer))
            try:
                await pipe(up_reader, writer)
            finally:
                upload.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await upload
        finally:
            up_writer.close()

    async def _connect(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        if self.only is not None and (host.lower(), port) not in self.only:
            self.problems.append(f"Not the site of this job: {host}:{port}")
            return None
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                if self.loopback and (host.lower(), port) in self.allowed and is_loopback(host):
                    return await asyncio.open_connection(self.loopback, port)
                addresses = await check_address(host, port, self.allowed)
                for address in addresses[:-1]:
                    try:
                        return await asyncio.open_connection(address, port)
                    except OSError as e:
                        logger.debug("%s (%s) did not answer: %r", host, address, e)
                return await asyncio.open_connection(addresses[-1], port)
        except BlockedAddress as e:
            self.problems.append(f"Blocked internal address: {e}")
        except OSError as e:  # Includes TimeoutError and failed lookups.
            self.problems.append(f"Could not connect to {host}:{port}: {e or 'timed out'}")
        return None


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy until the sender is done, then tell the receiver."""
    try:
        while data := await reader.read(64 * 1024):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError as e:
        logger.debug("proxy copy ended: %r", e)
