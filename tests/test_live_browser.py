"""Opt-in live-browser smoke tests for Playwright through the SSRF egress proxy.

These tests require a real Chromium browser installed for Playwright and are
skipped unless ``SIFTLAB_RUN_LIVE_BROWSER_TESTS=1`` is set.
"""

from __future__ import annotations

import asyncio
import os

import pytest

import browser_worker.worker_proc as worker_proc_module
from app.ssrf_proxy import SSRFEgressProxy
from browser_worker.worker_proc import SubprocessRegistry

LIVE_BROWSER_SKIP_REASON = "requires live Chromium/Playwright (set SIFTLAB_RUN_LIVE_BROWSER_TESTS=1)"
SPA_MARKER = "SPA-RENDERED-CONTENT"
SPA_HTML = f"""<!doctype html>
<html>
  <body>
    <div id="app">loading</div>
    <script>
      document.getElementById("app").innerHTML =
        '<span id="rendered">{SPA_MARKER}</span>';
    </script>
  </body>
</html>
""".encode()


async def _start_spa_server() -> tuple[asyncio.AbstractServer, int, list[int]]:
    hits: list[int] = []

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        hits.append(1)
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/html; charset=utf-8\r\n"
                + f"Content-Length: {len(SPA_HTML)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
                + SPA_HTML
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, hits


@pytest.mark.live_browser
@pytest.mark.skipif(
    os.getenv("SIFTLAB_RUN_LIVE_BROWSER_TESTS") != "1",
    reason=LIVE_BROWSER_SKIP_REASON,
)
@pytest.mark.asyncio
async def test_live_playwright_renders_js_through_authenticated_ssrf_proxy(monkeypatch):
    spa_server, spa_port, hits = await _start_spa_server()
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, allow_private=True, proxy_token="tok")
    await proxy.start()
    try:
        monkeypatch.setenv("SSRF_EGRESS_PROXY", f"http://127.0.0.1:{proxy.port}")
        monkeypatch.setenv("SSRF_PROXY_TOKEN", "tok")
        result = await SubprocessRegistry().run_fetch(
            job_id="live-render-auth",
            url=f"http://127.0.0.1:{spa_port}/",
            tier="dynamic",
            wait_for_selector="#rendered",
            deadline_ms=30000,
        )
    finally:
        await proxy.stop()
        spa_server.close()
        await spa_server.wait_closed()

    assert hits, "local SPA server was never reached"
    assert result["ok"] is True, result.get("error")
    assert result["status_code"] == 200
    assert SPA_MARKER in result["html"]


@pytest.mark.live_browser
@pytest.mark.skipif(
    os.getenv("SIFTLAB_RUN_LIVE_BROWSER_TESTS") != "1",
    reason=LIVE_BROWSER_SKIP_REASON,
)
@pytest.mark.asyncio
async def test_live_playwright_blocks_private_ip_through_default_deny_proxy(monkeypatch):
    spa_server, spa_port, hits = await _start_spa_server()
    proxy = SSRFEgressProxy(
        host="127.0.0.1",
        port=0,
        allow_private=False,
        allowed_ports=frozenset({spa_port}),
    )
    await proxy.start()
    try:
        monkeypatch.setenv("SSRF_EGRESS_PROXY", f"http://127.0.0.1:{proxy.port}")
        monkeypatch.delenv("SSRF_PROXY_TOKEN", raising=False)
        result = await SubprocessRegistry().run_fetch(
            job_id="live-block-loopback",
            url=f"http://127.0.0.1:{spa_port}/",
            tier="dynamic",
            deadline_ms=30000,
        )
    finally:
        await proxy.stop()
        spa_server.close()
        await spa_server.wait_closed()

    assert not hits, "default-deny proxy allowed a request to reach the loopback server"
    assert SPA_MARKER not in (result.get("html") or "")
    assert result.get("ok") is False or result.get("status_code") == 403


@pytest.mark.live_browser
@pytest.mark.skipif(
    os.getenv("SIFTLAB_RUN_LIVE_BROWSER_TESTS") != "1",
    reason=LIVE_BROWSER_SKIP_REASON,
)
@pytest.mark.asyncio
async def test_live_stealth_renders_js_through_authenticated_ssrf_proxy(monkeypatch):
    spa_server, spa_port, hits = await _start_spa_server()
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, allow_private=True, proxy_token="tok")
    await proxy.start()
    try:
        monkeypatch.setenv("SSRF_EGRESS_PROXY", f"http://127.0.0.1:{proxy.port}")
        monkeypatch.setenv("SSRF_PROXY_TOKEN", "tok")
        result = await SubprocessRegistry().run_fetch(
            job_id="live-stealth-auth",
            url=f"http://127.0.0.1:{spa_port}/",
            tier="stealth",
            wait_for_selector="#rendered",
            deadline_ms=60000,
        )
    finally:
        await proxy.stop()
        spa_server.close()
        await spa_server.wait_closed()

    assert hits, "local SPA server was never reached"
    assert result["ok"] is True, result.get("error")
    assert result["status_code"] == 200
    assert SPA_MARKER in result["html"]


@pytest.mark.live_browser
@pytest.mark.skipif(
    os.getenv("SIFTLAB_RUN_LIVE_BROWSER_TESTS") != "1",
    reason=LIVE_BROWSER_SKIP_REASON,
)
@pytest.mark.asyncio
async def test_live_worker_gets_407_with_mismatched_proxy_token(monkeypatch):
    spa_server, spa_port, hits = await _start_spa_server()
    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, allow_private=True, proxy_token="tok")
    await proxy.start()
    try:
        monkeypatch.setenv("SSRF_EGRESS_PROXY", f"http://127.0.0.1:{proxy.port}")
        monkeypatch.setenv("SSRF_PROXY_TOKEN", "wrong-token")
        result = await SubprocessRegistry().run_fetch(
            job_id="live-bad-proxy-token",
            url=f"http://127.0.0.1:{spa_port}/",
            tier="dynamic",
            deadline_ms=20000,
        )
    finally:
        await proxy.stop()
        spa_server.close()
        await spa_server.wait_closed()

    assert not hits, "mismatched proxy token must not reach the upstream server"
    assert result.get("ok") is False or result.get("status_code") == 407
    assert SPA_MARKER not in (result.get("html") or "")


@pytest.mark.asyncio
async def test_worker_drains_over_200kib_stderr_within_hard_deadline(monkeypatch):
    noisy_child_script = (
        "import json, sys\n"
        "sys.stdin.read()\n"
        "sys.stderr.write('S' * (220 * 1024))\n"
        "sys.stderr.flush()\n"
        "out = {'ok': True, 'status_code': 200, "
        "'final_url': 'https://example.com/noisy', "
        "'html': '<html><body>ok</body></html>', 'duration_ms': 1}\n"
        "sys.stdout.write(json.dumps(out))\n"
    )
    monkeypatch.setattr(worker_proc_module, "_CHILD_SCRIPT", noisy_child_script)
    result = await asyncio.wait_for(
        SubprocessRegistry().run_fetch(
            job_id="job-noisy-stderr",
            url="https://example.com/noisy",
            tier="dynamic",
            deadline_ms=5000,
        ),
        timeout=15,
    )
    assert result["ok"] is True
    assert result["html"] == "<html><body>ok</body></html>"
