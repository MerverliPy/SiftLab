"""Connect-time IP-pinning SSRF policy and HTTP/CONNECT egress proxy.

Prevents DNS rebinding (TOCTOU) and redirect/subresource SSRF against private
LANs, loopback, link-local metadata, and Tailscale (100.64.0.0/10) without
requiring NET_ADMIN container privileges.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import logging
import socket
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

logger = logging.getLogger("siftlab.ssrf_proxy")


def _redact_target_for_log(target: str) -> str:
    """Strip credentials, query, and fragment from proxy targets before logging."""
    try:
        parsed = urlsplit(target if "://" in target else f"http://{target}")
        hostname = parsed.hostname or ""
        host = f"[{hostname}]" if ":" in hostname else hostname
        try:
            port = parsed.port
        except ValueError:
            port = None
        netloc = f"{host}:{port}" if port else host
        return f"{parsed.scheme or 'http'}://{netloc}{parsed.path or ''}"
    except ValueError:
        return "<invalid-target>"

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
BLOCKED_V4_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    TAILSCALE_CGNAT,
)
BLOCKED_V6_NETWORKS = (
    ipaddress.ip_network("64:ff9b::/96"),    # NAT64 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),  # NAT64 local-use prefix
    ipaddress.ip_network("2002::/16"),       # 6to4 transition
    ipaddress.ip_network("2001::/32"),       # Teredo tunneling
)
ALLOWED_SCHEMES = {"http", "https"}
DEFAULT_ALLOWED_PORTS: frozenset[int] = frozenset({80, 443, 8080, 8443})
TOO_MANY_REQUESTS_MESSAGE = "Too Many Requests"
HEADER_TOO_LARGE_MESSAGE = "Request Header Fields Too Large"
SSRF_BLOCKED_HEADER = "X-SiftLab-SSRF-Blocked"
PROXY_AUTH_REQUIRED_MESSAGE = "Proxy Authentication Required"
PROXY_AUTH_REALM = 'Basic realm="siftlab-proxy"'
PROXY_AUTH_USERNAME = "siftlab"


class SSRFBlockedError(ValueError):
    """Raised when a URL scheme, host, or resolved IP violates egress policy."""


@dataclass(frozen=True)
class PinnedTarget:
    scheme: str
    host: str
    port: int
    pinned_ip: str


def is_ip_blocked(ip_str: str, allow_private: bool = False) -> bool:
    """Return True if the given IP literal must be denied by egress policy."""
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return True

    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if allow_private:
        return ip.is_unspecified or ip.is_multicast

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    if ip.version == 4 and any(ip in net for net in BLOCKED_V4_NETWORKS):
        return True
    if ip.version == 6 and any(ip in net for net in BLOCKED_V6_NETWORKS):
        return True
    return False


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: set[str] = set()
    for info in infos:
        addr = info[4][0]
        if isinstance(addr, str):
            addresses.add(addr)
    return list(addresses)


def validate_and_pin_host(
    url_or_host: str,
    allow_private: bool = False,
    resolver: Callable[[str, int], list[str]] | None = None,
    allowed_ports: frozenset[int] | None = None,
) -> PinnedTarget:
    """Validate URL scheme, port, resolve DNS once, check every IP, and return one pinned IP."""
    if "://" in url_or_host:
        parsed = urlsplit(url_or_host)
        scheme = parsed.scheme.lower()
        if scheme not in ALLOWED_SCHEMES:
            raise SSRFBlockedError(f"Disallowed URL scheme: {scheme!r}")
        host = parsed.hostname
        if not host:
            raise SSRFBlockedError("URL is missing a hostname")
        try:
            port = parsed.port or (443 if scheme == "https" else 80)
        except ValueError as exc:
            raise SSRFBlockedError(f"Invalid URL port: {exc}") from exc
    else:
        scheme = "connect"
        host_part, sep, port_str = url_or_host.rpartition(":")
        if sep and port_str.isdigit():
            host = host_part.strip("[]")
            port = int(port_str)
        else:
            host = url_or_host.strip("[]")
            port = 443

    if not (1 <= port <= 65535):
        raise SSRFBlockedError(f"Disallowed destination port: {port}")
    effective_ports = allowed_ports if allowed_ports is not None else (None if allow_private else DEFAULT_ALLOWED_PORTS)
    if effective_ports is not None and port not in effective_ports:
        raise SSRFBlockedError(f"Disallowed destination port: {port}")

    # Fast path for IP literals
    try:
        ipaddress.ip_address(host)
        resolved = [host]
    except ValueError:
        resolve_fn = resolver or _default_resolver
        try:
            resolved = resolve_fn(host, port)
        except socket.gaierror as exc:
            raise SSRFBlockedError(f"DNS resolution failed for {host!r}: {exc}") from exc

    if not resolved:
        raise SSRFBlockedError(f"No DNS records returned for {host!r}")

    for ip in resolved:
        if is_ip_blocked(ip, allow_private=allow_private):
            raise SSRFBlockedError(f"Target {host!r} resolved to blocked IP {ip}")

    # Prefer IPv4 deterministically so containers without IPv6 egress never fail
    # randomly due to set/hash ordering.
    resolved_sorted = sorted(
        resolved,
        key=lambda addr: (ipaddress.ip_address(addr.split("%", 1)[0]).version != 4, addr),
    )
    return PinnedTarget(scheme=scheme, host=host, port=port, pinned_ip=resolved_sorted[0])


async def async_validate_and_pin_host(
    url_or_host: str,
    allow_private: bool = False,
    resolver: Callable[[str, int], list[str]] | None = None,
    allowed_ports: frozenset[int] | None = None,
) -> PinnedTarget:
    """Offload blocking DNS resolution and pinning to a worker thread."""
    return await asyncio.to_thread(
        validate_and_pin_host,
        url_or_host,
        allow_private=allow_private,
        resolver=resolver,
        allowed_ports=allowed_ports,
    )


async def _pipe(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    idle_timeout_s: float = 60.0,
) -> bool:
    """Copy bytes from reader to writer; return True if stopped by idle timeout."""
    timed_out = False
    try:
        while True:
            try:
                chunk = await asyncio.wait_for(reader.read(65536), timeout=idle_timeout_s)
            except asyncio.TimeoutError:
                timed_out = True
                break
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
    return timed_out


async def _relay_bidirectional(
    client_r: asyncio.StreamReader,
    client_w: asyncio.StreamWriter,
    upstream_r: asyncio.StreamReader,
    upstream_w: asyncio.StreamWriter,
    idle_timeout_s: float = 60.0,
) -> None:
    """Relay both directions, cancelling the peer pipe only on idle timeout (not EOF)."""
    t_up = asyncio.create_task(_pipe(client_r, upstream_w, idle_timeout_s=idle_timeout_s))
    t_down = asyncio.create_task(_pipe(upstream_r, client_w, idle_timeout_s=idle_timeout_s))
    done, pending = await asyncio.wait({t_up, t_down}, return_when=asyncio.FIRST_COMPLETED)
    if pending:
        timed_out = any(
            (not t.cancelled() and t.exception() is None and bool(t.result()))
            for t in done
        )
        if timed_out:
            for task in pending:
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


class SSRFEgressProxy:
    """Lightweight async HTTP & CONNECT proxy enforcing connect-time IP pinning."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8899,
        allow_private: bool = False,
        idle_timeout_s: float = 60.0,
        max_connections: int = 64,
        max_conns_per_host: int = 16,
        max_headers: int = 100,
        max_header_bytes: int = 65536,
        allowed_ports: frozenset[int] | None = None,
        proxy_token: str | None = None,
        allow_unauthenticated: bool = False,
    ) -> None:
        if host not in LOOPBACK_HOSTS and not proxy_token and not allow_unauthenticated:
            raise ValueError(
                "proxy_token is required when binding the SSRF egress proxy to a "
                "non-loopback host; pass allow_unauthenticated=True only for tests."
            )
        self.host = host
        self._requested_port = port
        self.port = port
        self.allow_private = allow_private
        self.allowed_ports = allowed_ports
        self.proxy_token = proxy_token or None
        self.idle_timeout_s = idle_timeout_s
        self.max_connections = max_connections
        self.max_conns_per_host = max_conns_per_host
        self.max_headers = max_headers
        self.max_header_bytes = max_header_bytes
        self._server: asyncio.AbstractServer | None = None
        self._active_connections = 0
        self._active_by_ip: dict[str, int] = {}
        self._rejected_429 = 0
        self._rejected_431 = 0

    def stats(self) -> dict[str, int]:
        return {
            "active_connections": self._active_connections,
            "max_connections": self.max_connections,
            "active_hosts": len(self._active_by_ip),
            "rejected_429": self._rejected_429,
            "rejected_431": self._rejected_431,
        }

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client,
            self.host,
            self._requested_port,
            limit=max(65536, self.max_header_bytes),
        )
        sock = self._server.sockets[0]
        self.port = sock.getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _send_error(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        message: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = message.encode("utf-8")
        headers = (
            f"HTTP/1.1 {status} {message}\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n"
        )
        if extra_headers:
            for name, value in extra_headers.items():
                headers += f"{name}: {value}\r\n"
        writer.write((headers + "\r\n").encode("ascii") + body)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def _reject_429(self, writer: asyncio.StreamWriter) -> None:
        self._rejected_429 += 1
        await self._send_error(writer, 429, TOO_MANY_REQUESTS_MESSAGE)

    async def _reject_431(self, writer: asyncio.StreamWriter) -> None:
        self._rejected_431 += 1
        await self._send_error(writer, 431, HEADER_TOO_LARGE_MESSAGE)

    def _proxy_authorization_valid(self, headers: list[bytes]) -> bool:
        if not self.proxy_token:
            return True
        credentials = f"{PROXY_AUTH_USERNAME}:{self.proxy_token}".encode("utf-8")
        expected = b"Basic " + base64.b64encode(credentials)
        for hdr in headers:
            name, sep, value = hdr.partition(b":")
            if sep and name.strip().lower() == b"proxy-authorization":
                if hmac.compare_digest(value.strip(), expected):
                    return True
        return False

    async def _reject_407(self, writer: asyncio.StreamWriter) -> None:
        await self._send_error(
            writer,
            407,
            PROXY_AUTH_REQUIRED_MESSAGE,
            extra_headers={"Proxy-Authenticate": PROXY_AUTH_REALM},
        )

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        global_acquired = False
        acquired_ip: str | None = None
        try:
            if self._active_connections >= self.max_connections:
                await self._reject_429(writer)
                return
            self._active_connections += 1
            global_acquired = True

            try:
                request_line = await asyncio.wait_for(reader.readline(), timeout=15)
            except (ValueError, asyncio.LimitOverrunError):
                await self._reject_431(writer)
                return
            if not request_line:
                writer.close()
                await writer.wait_closed()
                return

            total_bytes = len(request_line)
            if total_bytes > self.max_header_bytes:
                await self._reject_431(writer)
                return

            parts = request_line.decode("latin-1").strip().split()
            if len(parts) < 3:
                await self._send_error(writer, 400, "Bad Request")
                return

            method, target, version = parts[0], parts[1], parts[2]
            headers: list[bytes] = []
            while True:
                try:
                    line = await asyncio.wait_for(reader.readline(), timeout=15)
                except (ValueError, asyncio.LimitOverrunError):
                    await self._reject_431(writer)
                    return
                if line in (b"\r\n", b"\n", b""):
                    break
                if len(headers) >= self.max_headers or total_bytes + len(line) > self.max_header_bytes:
                    await self._reject_431(writer)
                    return
                total_bytes += len(line)
                headers.append(line)

            if not self._proxy_authorization_valid(headers):
                await self._reject_407(writer)
                return

            try:
                pinned = await async_validate_and_pin_host(
                    target,
                    allow_private=self.allow_private,
                    allowed_ports=self.allowed_ports,
                )
            except SSRFBlockedError as exc:
                logger.warning(
                    "SSRF proxy blocked target %r: %s",
                    _redact_target_for_log(target),
                    exc,
                )
                await self._send_error(
                    writer,
                    403,
                    f"SSRF Blocked: {exc}",
                    extra_headers={SSRF_BLOCKED_HEADER: "1"},
                )
                return

            if self._active_by_ip.get(pinned.pinned_ip, 0) >= self.max_conns_per_host:
                await self._reject_429(writer)
                return
            self._active_by_ip[pinned.pinned_ip] = self._active_by_ip.get(pinned.pinned_ip, 0) + 1
            acquired_ip = pinned.pinned_ip

            try:
                upstream_r, upstream_w = await asyncio.wait_for(
                    asyncio.open_connection(pinned.pinned_ip, pinned.port),
                    timeout=15,
                )
            except Exception:
                await self._send_error(writer, 502, "Bad Gateway")
                return

            if method.upper() == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await _relay_bidirectional(reader, writer, upstream_r, upstream_w, idle_timeout_s=self.idle_timeout_s)
                return

            # Plain HTTP proxy forward using origin-form path
            parsed = urlsplit(target)
            path = parsed.path or "/"
            if parsed.query:
                path = f"{path}?{parsed.query}"
            upstream_w.write(f"{method} {path} {version}\r\n".encode("latin-1"))
            for hdr in headers:
                if not hdr.lower().startswith(b"proxy-"):
                    upstream_w.write(hdr)
            upstream_w.write(b"\r\n")
            await upstream_w.drain()
            await _relay_bidirectional(reader, writer, upstream_r, upstream_w, idle_timeout_s=self.idle_timeout_s)
        except Exception:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
        finally:
            if acquired_ip is not None:
                remaining = self._active_by_ip.get(acquired_ip, 0) - 1
                if remaining > 0:
                    self._active_by_ip[acquired_ip] = remaining
                else:
                    self._active_by_ip.pop(acquired_ip, None)
            if global_acquired:
                self._active_connections -= 1
