"""TDD tests for connect-time IP-pinning SSRF policy and egress proxy."""

from __future__ import annotations

import asyncio
import time
import pytest

from app.ssrf_proxy import (
    SSRFBlockedError,
    SSRFEgressProxy,
    _pipe,
    _relay_bidirectional,
    async_validate_and_pin_host,
    is_ip_blocked,
    validate_and_pin_host,
)


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.255.255.1",
        "::1",
        "10.0.0.1",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "192.168.137.2",
        "192.168.137.20",
        "169.254.169.254",
        "100.64.0.1",
        "100.118.141.33",
        "100.125.217.78",
        "0.0.0.0",
        "224.0.0.1",
        "fe80::1",
        "fc00::1",
    ],
)
def test_blocks_private_loopback_link_local_and_tailscale_ips(ip: str):
    assert is_ip_blocked(ip, allow_private=False) is True


@pytest.mark.parametrize("ip", ["93.184.216.34", "1.1.1.1", "8.8.8.8", "2606:2800:220:1:248:1893:25c8:1946"])
def test_allows_public_ips(ip: str):
    assert is_ip_blocked(ip, allow_private=False) is False


def test_allow_private_override_permits_rfc1918_and_tailscale():
    assert is_ip_blocked("192.168.137.20", allow_private=True) is False
    assert is_ip_blocked("100.118.141.33", allow_private=True) is False


def test_validate_and_pin_rejects_disallowed_schemes():
    for bad_url in ["file:///etc/passwd", "ftp://example.com/a", "gopher://127.0.0.1:25"]:
        with pytest.raises(SSRFBlockedError):
            validate_and_pin_host(bad_url, allow_private=False)


def test_validate_and_pin_blocks_rebound_resolver_result():
    def fake_resolver(host: str, port: int) -> list[str]:
        return ["127.0.0.1"] if host == "rebind.test" else ["93.184.216.34"]

    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_and_pin_host(
            "http://rebind.test/secret",
            allow_private=False,
            resolver=fake_resolver,
        )


def test_validate_and_pin_returns_single_pinned_public_ip():
    def fake_resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34", "192.168.1.5"]

    # If ANY resolved IP is blocked, reject to avoid round-robin bypass.
    with pytest.raises(SSRFBlockedError):
        validate_and_pin_host(
            "https://mixed.example.com/",
            allow_private=False,
            resolver=fake_resolver,
        )

    def clean_resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    pinned = validate_and_pin_host(
        "https://example.com/path",
        allow_private=False,
        resolver=clean_resolver,
    )
    assert pinned.pinned_ip == "93.184.216.34"
    assert pinned.host == "example.com"
    assert pinned.port == 443


@pytest.mark.asyncio
async def test_egress_proxy_blocks_connect_to_loopback():
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, allow_private=False)
    await proxy.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"CONNECT 127.0.0.1:22 HTTP/1.1\r\nHost: 127.0.0.1:22\r\n\r\n")
        await writer.drain()
        response = await reader.readline()
        writer.close()
        await writer.wait_closed()
        assert b"403" in response
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_egress_proxy_blocks_http_forward_to_tailscale_ip():
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, allow_private=False)
    await proxy.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"GET http://100.118.141.33:4096/ HTTP/1.1\r\nHost: 100.118.141.33\r\n\r\n")
        await writer.drain()
        response = await reader.readline()
        writer.close()
        await writer.wait_closed()
        assert b"403" in response
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_async_validate_and_pin_host_offloads_blocking_dns():
    def slow_resolver(host: str, port: int) -> list[str]:
        time.sleep(0.2)
        return ["93.184.216.34"]

    dns_task = asyncio.create_task(
        async_validate_and_pin_host(
            "https://example.com/",
            allow_private=False,
            resolver=slow_resolver,
        )
    )
    await asyncio.sleep(0)  # Allow DNS task to begin before measuring the tick.

    tick_start = time.monotonic()
    await asyncio.sleep(0.01)
    tick_elapsed = time.monotonic() - tick_start

    assert tick_elapsed < 0.15, f"event loop tick was blocked for {tick_elapsed:.3f}s"
    assert not dns_task.done(), "blocking resolver ran on the event loop thread"

    pinned = await dns_task
    assert pinned.pinned_ip == "93.184.216.34"
    assert pinned.host == "example.com"


@pytest.mark.asyncio
async def test_pipe_closes_within_idle_timeout_when_no_data_arrives():
    reader = asyncio.StreamReader()

    class _RecordingWriter:
        def __init__(self) -> None:
            self.closed = False

        def write(self, data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            pass

    recording_writer = _RecordingWriter()
    idle_timeout_s = 0.05
    start = time.monotonic()
    await asyncio.wait_for(
        _pipe(reader, recording_writer, idle_timeout_s=idle_timeout_s),
        timeout=idle_timeout_s + 0.5,
    )
    elapsed = time.monotonic() - start

    assert elapsed < idle_timeout_s + 0.5
    assert recording_writer.closed is True


@pytest.mark.asyncio
async def test_relay_cancels_reverse_pipe_on_timeout_not_on_eof():
    class _RecordingWriter:
        def __init__(self) -> None:
            self.closed = False
            self.data = bytearray()

        def write(self, data: bytes) -> None:
            self.data.extend(data)

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            pass

    # 1. Timeout in one direction cancels the active reverse direction immediately.
    client_r = asyncio.StreamReader()  # idle: never sends data or EOF
    upstream_r = asyncio.StreamReader()
    client_w = _RecordingWriter()
    upstream_w = _RecordingWriter()

    async def keepalive() -> None:
        while not client_w.closed:
            upstream_r.feed_data(b".")
            await asyncio.sleep(0.02)

    ka_task = asyncio.create_task(keepalive())
    try:
        start = time.monotonic()
        await asyncio.wait_for(
            _relay_bidirectional(client_r, client_w, upstream_r, upstream_w, idle_timeout_s=0.06),
            timeout=0.5,
        )
        elapsed = time.monotonic() - start
    finally:
        ka_task.cancel()
        await asyncio.gather(ka_task, return_exceptions=True)

    assert elapsed < 0.5
    assert upstream_w.closed is True
    assert client_w.closed is True

    # 2. Normal EOF from client does NOT cancel reverse direction mid-response.
    eof_client_r = asyncio.StreamReader()
    eof_client_r.feed_eof()
    resp_upstream_r = asyncio.StreamReader()
    resp_client_w = _RecordingWriter()
    resp_upstream_w = _RecordingWriter()

    async def delayed_response() -> None:
        await asyncio.sleep(0.04)
        resp_upstream_r.feed_data(b"ok")
        resp_upstream_r.feed_eof()

    resp_task = asyncio.create_task(delayed_response())
    await asyncio.wait_for(
        _relay_bidirectional(eof_client_r, resp_client_w, resp_upstream_r, resp_upstream_w, idle_timeout_s=0.5),
        timeout=0.5,
    )
    await resp_task
    assert bytes(resp_client_w.data) == b"ok"
    assert resp_client_w.closed is True
    assert resp_upstream_w.closed is True
