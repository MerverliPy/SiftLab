"""TDD tests for connect-time IP-pinning SSRF policy and egress proxy."""

from __future__ import annotations

import asyncio
import pytest

from app.ssrf_proxy import (
    SSRFBlockedError,
    SSRFEgressProxy,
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
