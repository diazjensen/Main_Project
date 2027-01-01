"""Phase 1: browser traffic can reach only public addresses and allowlisted demo apps."""

import asyncio

import pytest

from core.guard import BlockedAddress, FilterProxy, check_address
from tests.conftest import Site


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.1",
        "2130706433",
        "localhost",
        "0.0.0.0",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.1",
        "100.64.0.1",
        "169.254.169.254",
        "224.0.0.1",
        "::1",
        "::",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::1",
    ],
)
def test_internal_address_is_blocked(host: str) -> None:
    with pytest.raises(BlockedAddress):
        asyncio.run(check_address(host, 80, frozenset()))


@pytest.mark.parametrize("host", ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
def test_public_address_is_allowed(host: str) -> None:
    assert asyncio.run(check_address(host, 443, frozenset())) == [host]


def test_allowlist_entry_covers_only_its_own_port() -> None:
    allowed = frozenset({("127.0.0.1", 4001)})
    assert asyncio.run(check_address("127.0.0.1", 4001, allowed)) == ["127.0.0.1"]
    with pytest.raises(BlockedAddress):
        asyncio.run(check_address("127.0.0.1", 4002, allowed))


async def send(proxy: FilterProxy, data: bytes) -> bytes:
    host, port = proxy.url.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(data)
    await writer.drain()
    try:
        return await reader.read()
    finally:
        writer.close()


def exchange(data: str, allowed: frozenset[tuple[str, int]]) -> tuple[bytes, list[str]]:
    async def run() -> tuple[bytes, list[str]]:
        async with FilterProxy(allowed) as proxy:
            async with asyncio.timeout(5):
                return await send(proxy, data.encode()), proxy.problems

    return asyncio.run(run())


def test_tunnel_used_by_https_is_checked(site: Site) -> None:
    site.pages["/"] = "hello"
    target = site.url.removeprefix("http://")
    port = site.server.server_port
    request = f"CONNECT {target} HTTP/1.1\r\n\r\nGET / HTTP/1.0\r\n\r\n"

    answer, problems = exchange(request, frozenset())
    assert answer.startswith(b"HTTP/1.1 403")
    assert problems == [f"Blocked internal address: {target}"]
    assert site.hits == []

    answer, problems = exchange(request, frozenset({("127.0.0.1", port)}))
    assert answer.startswith(b"HTTP/1.1 200")
    assert answer.endswith(b"hello")
    assert problems == []


@pytest.mark.parametrize(
    "request_text",
    [
        "GET ftp://example.com/ HTTP/1.1\r\n\r\n",
        "GET / HTTP/1.1\r\nHost: example.com\r\n\r\n",
        "CONNECT example.com:port HTTP/1.1\r\n\r\n",
        "nonsense\r\n\r\n",
        "GET http://example.com/",
    ],
)
def test_malformed_proxy_request_is_refused(request_text: str) -> None:
    async def run() -> bytes:
        async with FilterProxy(frozenset()) as proxy:
            host, port = proxy.url.removeprefix("http://").split(":")
            reader, writer = await asyncio.open_connection(host, int(port))
            writer.write(request_text.encode())
            writer.write_eof()
            async with asyncio.timeout(5):
                answer = await reader.read()
            writer.close()
            return answer

    assert asyncio.run(run()) in (b"", b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
