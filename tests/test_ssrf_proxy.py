"""TDD tests for connect-time IP-pinning SSRF policy and egress proxy."""

from __future__ import annotations

import asyncio
import base64
import time
import pytest

from app.config import Settings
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
        "192.168.56.2",
        "192.168.56.20",
        "169.254.169.254",
        "100.64.0.1",
        "100.64.0.42",
        "100.64.0.43",
        "0.0.0.0",
        "0.1.2.3",
        "0.255.255.1",
        "224.0.0.1",
        "fe80::1",
        "fc00::1",
        "64:ff9b::127.0.0.1",
        "64:ff9b:1::1",
        "2002:7f00:0001::",
        "2001:0000::1",
    ],
)
def test_blocks_private_loopback_link_local_and_tailscale_ips(ip: str):
    assert is_ip_blocked(ip, allow_private=False) is True


@pytest.mark.parametrize("ip", ["93.184.216.34", "1.1.1.1", "8.8.8.8", "2606:2800:220:1:248:1893:25c8:1946"])
def test_allows_public_ips(ip: str):
    assert is_ip_blocked(ip, allow_private=False) is False


def test_allow_private_override_permits_rfc1918_and_tailscale():
    assert is_ip_blocked("192.168.56.20", allow_private=True) is False
    assert is_ip_blocked("100.64.0.42", allow_private=True) is False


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
        writer.write(b"GET http://100.64.0.42:8080/ HTTP/1.1\r\nHost: 100.64.0.42\r\n\r\n")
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


def test_v021_settings_defaults(monkeypatch):
    for var in (
        "SSRF_PROXY_MAX_CONNECTIONS",
        "SSRF_PROXY_MAX_CONNS_PER_HOST",
        "SSRF_PROXY_MAX_HEADERS",
        "SSRF_PROXY_MAX_HEADER_BYTES",
        "MIN_FREE_DISK_BYTES",
    ):
        monkeypatch.delenv(var, raising=False)

    settings = Settings.from_env()
    assert settings.ssrf_proxy_max_connections == 64
    assert settings.ssrf_proxy_max_conns_per_host == 16
    assert settings.ssrf_proxy_max_headers == 100
    assert settings.ssrf_proxy_max_header_bytes == 65536
    assert settings.min_free_disk_bytes == 5_368_709_120


async def _wait_for_stats(proxy: SSRFEgressProxy, predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate(proxy.stats()):
            return
        await asyncio.sleep(0.01)
    assert predicate(proxy.stats())


async def _exchange(open_connection, port: int, payload: bytes) -> bytes:
    reader, writer = await open_connection("127.0.0.1", port)
    try:
        writer.write(payload)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), timeout=2)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except ConnectionResetError:
            pass


@pytest.mark.asyncio
async def test_proxy_global_connection_cap_returns_429_and_recovers():
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, max_connections=1)
    await proxy.start()
    assert proxy.stats() == {
        "active_connections": 0,
        "max_connections": 1,
        "active_hosts": 0,
        "rejected_429": 0,
        "rejected_431": 0,
    }
    real_open_connection = asyncio.open_connection
    try:
        holder_r, holder_w = await real_open_connection("127.0.0.1", proxy.port)
        await _wait_for_stats(proxy, lambda s: s["active_connections"] == 1)

        second_r, second_w = await real_open_connection("127.0.0.1", proxy.port)
        second = await asyncio.wait_for(second_r.read(), timeout=2)
        second_w.close()
        await second_w.wait_closed()
        assert second.startswith(b"HTTP/1.1 429")
        assert proxy.stats()["rejected_429"] == 1

        holder_w.close()
        await holder_w.wait_closed()
        await _wait_for_stats(proxy, lambda s: s["active_connections"] == 0)

        third = await _exchange(real_open_connection, proxy.port, b"BAD\r\n\r\n")
        assert third.startswith(b"HTTP/1.1 400")
        assert proxy.stats()["rejected_429"] == 1
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_per_pinned_ip_cap_returns_429_without_blocking_second_ip(monkeypatch):
    proxy = SSRFEgressProxy(
        host="127.0.0.1",
        port=0,
        max_connections=8,
        max_conns_per_host=1,
    )
    await proxy.start()
    real_open_connection = asyncio.open_connection
    release = asyncio.Event()

    async def fake_open_connection(host, port, **kwargs):
        if host == "93.184.216.34":
            await release.wait()
            raise ConnectionRefusedError("held target released")
        if host == "1.1.1.1":
            raise ConnectionRefusedError("second ip refused")
        return await real_open_connection(host, port, **kwargs)

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)
    first_w = None
    try:
        first_r, first_w = await real_open_connection("127.0.0.1", proxy.port)
        first_w.write(b"GET http://93.184.216.34/ HTTP/1.1\r\nHost: 93.184.216.34\r\n\r\n")
        await first_w.drain()
        await _wait_for_stats(
            proxy,
            lambda s: s["active_connections"] == 1 and s["active_hosts"] == 1,
        )

        same = await _exchange(
            real_open_connection,
            proxy.port,
            b"GET http://93.184.216.34/ HTTP/1.1\r\nHost: 93.184.216.34\r\n\r\n",
        )
        assert same.startswith(b"HTTP/1.1 429")
        assert proxy.stats()["rejected_429"] == 1

        other = await _exchange(
            real_open_connection,
            proxy.port,
            b"GET http://1.1.1.1/ HTTP/1.1\r\nHost: 1.1.1.1\r\n\r\n",
        )
        assert other.startswith(b"HTTP/1.1 502")
        assert proxy.stats()["rejected_429"] == 1

        release.set()
        first_response = await asyncio.wait_for(first_r.read(), timeout=2)
        assert first_response.startswith(b"HTTP/1.1 502")
        first_w.close()
        await first_w.wait_closed()
        await _wait_for_stats(
            proxy,
            lambda s: s["active_connections"] == 0 and s["active_hosts"] == 0,
        )
    finally:
        release.set()
        if first_w is not None and not first_w.is_closing():
            first_w.close()
            await first_w.wait_closed()
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_header_count_cap_returns_431():
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, max_headers=2)
    await proxy.start()
    try:
        payload = (
            b"GET http://93.184.216.34/ HTTP/1.1\r\n"
            b"X-A: 1\r\n"
            b"X-B: 2\r\n"
            b"X-C: 3\r\n"
            b"\r\n"
        )
        response = await _exchange(asyncio.open_connection, proxy.port, payload)
        assert response.startswith(b"HTTP/1.1 431")
        assert proxy.stats()["rejected_431"] == 1
        await _wait_for_stats(proxy, lambda s: s["active_connections"] == 0)
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_oversized_single_request_line_and_header_return_431():
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0)
    await proxy.start()
    try:
        huge_request_line = b"GET http://93.184.216.34/" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n"
        response = await _exchange(asyncio.open_connection, proxy.port, huge_request_line)
        assert response.startswith(b"HTTP/1.1 431")

        huge_header = (
            b"GET http://93.184.216.34/ HTTP/1.1\r\n"
            b"X-Long: " + b"b" * 70000 + b"\r\n\r\n"
        )
        response2 = await _exchange(asyncio.open_connection, proxy.port, huge_header)
        assert response2.startswith(b"HTTP/1.1 431")
        assert proxy.stats()["rejected_431"] == 2
        await _wait_for_stats(proxy, lambda s: s["active_connections"] == 0)
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_total_header_bytes_cap_returns_431():
    proxy = SSRFEgressProxy(
        host="127.0.0.1",
        port=0,
        max_headers=100,
        max_header_bytes=256,
    )
    await proxy.start()
    try:
        header_lines = b"".join(
            f"X-H{i}: {'v' * 30}\r\n".encode("ascii") for i in range(10)
        )
        payload = (
            b"GET http://93.184.216.34/ HTTP/1.1\r\n"
            + header_lines
            + b"\r\n"
        )
        response = await _exchange(asyncio.open_connection, proxy.port, payload)
        assert response.startswith(b"HTTP/1.1 431")
        assert proxy.stats()["rejected_431"] == 1
        await _wait_for_stats(proxy, lambda s: s["active_connections"] == 0)
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_ssrf_block_sets_explicit_header():
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, allow_private=False)
    await proxy.start()
    try:
        connect_resp = await _exchange(
            asyncio.open_connection,
            proxy.port,
            b"CONNECT 127.0.0.1:22 HTTP/1.1\r\nHost: 127.0.0.1:22\r\n\r\n",
        )
        assert connect_resp.startswith(b"HTTP/1.1 403")
        assert b"X-SiftLab-SSRF-Blocked: 1\r\n" in connect_resp

        http_resp = await _exchange(
            asyncio.open_connection,
            proxy.port,
            b"GET http://100.64.0.42:8080/ HTTP/1.1\r\nHost: 100.64.0.42\r\n\r\n",
        )
        assert http_resp.startswith(b"HTTP/1.1 403")
        assert b"X-SiftLab-SSRF-Blocked: 1\r\n" in http_resp
        await _wait_for_stats(proxy, lambda s: s["active_connections"] == 0)
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_token_enforces_407_for_http_and_connect_without_slot_leak():
    token = "secret-proxy-tok"
    proxy = SSRFEgressProxy(
        host="127.0.0.1",
        port=0,
        allow_private=True,
        proxy_token=token,
    )
    await proxy.start()
    upstream_requests: list[bytes] = []

    async def handle_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            upstream_requests.append(request)
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    upstream = await asyncio.start_server(handle_upstream, "127.0.0.1", 0)
    upstream_port = upstream.sockets[0].getsockname()[1]
    valid_auth = base64.b64encode(f"siftlab:{token}".encode("ascii")).decode("ascii")
    try:
        auth_failure_cases = [
            b"GET http://93.184.216.34/ HTTP/1.1\r\nHost: 93.184.216.34\r\n\r\n",
            (
                b"GET http://93.184.216.34/ HTTP/1.1\r\nHost: 93.184.216.34\r\n"
                b"Proxy-Authorization: Basic d3Jvbmc=\r\n\r\n"
            ),
            b"CONNECT 93.184.216.34:443 HTTP/1.1\r\nHost: 93.184.216.34:443\r\n\r\n",
            (
                b"CONNECT 93.184.216.34:443 HTTP/1.1\r\nHost: 93.184.216.34:443\r\n"
                b"Proxy-Authorization: Basic d3Jvbmc=\r\n\r\n"
            ),
        ]
        for payload in auth_failure_cases:
            response = await _exchange(asyncio.open_connection, proxy.port, payload)
            assert response.startswith(b"HTTP/1.1 407 Proxy Authentication Required"), response
            assert b'Proxy-Authenticate: Basic realm="siftlab-proxy"\r\n' in response, response
            await _wait_for_stats(proxy, lambda s: s["active_connections"] == 0)
            assert proxy.stats()["active_connections"] == 0

        assert upstream_requests == []

        valid_payload = (
            f"GET http://127.0.0.1:{upstream_port}/ok HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{upstream_port}\r\n"
            f"Proxy-Authorization: Basic {valid_auth}\r\n"
            "X-Test: keep\r\n"
            "Proxy-Connection: keep-alive\r\n"
            "\r\n"
        ).encode("ascii")
        response = await _exchange(asyncio.open_connection, proxy.port, valid_payload)
        assert response.startswith(b"HTTP/1.1 200 OK"), response
        assert response.endswith(b"ok")

        assert len(upstream_requests) == 1
        forwarded = upstream_requests[0]
        assert b"X-Test: keep\r\n" in forwarded
        assert b"proxy-authorization" not in forwarded.lower()
        assert b"proxy-connection" not in forwarded.lower()
        await _wait_for_stats(proxy, lambda s: s["active_connections"] == 0)
        assert proxy.stats()["active_connections"] == 0
    finally:
        await proxy.stop()
        upstream.close()
        await upstream.wait_closed()


@pytest.mark.asyncio
async def test_proxy_releases_slots_after_403_431_502(monkeypatch):
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, max_headers=1)
    await proxy.start()
    real_open_connection = asyncio.open_connection

    async def fake_open_connection(host, port, **kwargs):
        if host == "93.184.216.34":
            raise ConnectionRefusedError("upstream down")
        return await real_open_connection(host, port, **kwargs)

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)
    try:
        r403 = await _exchange(
            real_open_connection,
            proxy.port,
            b"CONNECT 127.0.0.1:22 HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
        )
        assert r403.startswith(b"HTTP/1.1 403")
        await _wait_for_stats(
            proxy,
            lambda s: s["active_connections"] == 0 and s["active_hosts"] == 0,
        )

        r431 = await _exchange(
            real_open_connection,
            proxy.port,
            b"GET http://93.184.216.34/ HTTP/1.1\r\nX-A: 1\r\nX-B: 2\r\n\r\n",
        )
        assert r431.startswith(b"HTTP/1.1 431")
        await _wait_for_stats(
            proxy,
            lambda s: s["active_connections"] == 0 and s["active_hosts"] == 0,
        )

        r502 = await _exchange(
            real_open_connection,
            proxy.port,
            b"GET http://93.184.216.34/ HTTP/1.1\r\nHost: 93.184.216.34\r\n\r\n",
        )
        assert r502.startswith(b"HTTP/1.1 502")
        await _wait_for_stats(
            proxy,
            lambda s: s["active_connections"] == 0 and s["active_hosts"] == 0,
        )
        assert proxy.stats()["rejected_431"] == 1
    finally:
        await proxy.stop()


def test_proxy_rejects_nonloopback_bind_without_token():
    with pytest.raises(ValueError, match="proxy_token"):
        SSRFEgressProxy(host="0.0.0.0", port=0)
    with pytest.raises(ValueError, match="proxy_token"):
        SSRFEgressProxy(host="192.168.1.10", port=0)


def test_proxy_allows_nonloopback_bind_with_token_and_explicit_override():
    proxy = SSRFEgressProxy(host="0.0.0.0", port=0, proxy_token="secret-tok")
    assert proxy.stats()["active_connections"] == 0
    override = SSRFEgressProxy(host="0.0.0.0", port=0, allow_unauthenticated=True)
    assert override.stats()["active_connections"] == 0


def test_proxy_allows_loopback_bind_without_token():
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0)
    assert proxy.stats()["active_connections"] == 0
