"""Isolated per-job subprocess runner with os.killpg reaping for Chromium."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from typing import Any


BROWSER_MAX_BYTES_ERROR = "Response exceeded max_browser_response_bytes"
DEFAULT_MAX_BROWSER_RESPONSE_BYTES = 10_485_760
_STDOUT_ENVELOPE_OVERHEAD = 8192
_CHILD_GOTO_TIMEOUT_CAP_MS = 35000
_CHILD_SELECTOR_TIMEOUT_CAP_MS = 15000
_CHILD_MIN_TIMEOUT_MS = 1000


def compute_child_timeouts(deadline_ms: int) -> tuple[int, int]:
    """Scale child goto/selector timeouts to stay within the job deadline."""
    deadline_ms = int(deadline_ms)
    goto_timeout_ms = min(
        _CHILD_GOTO_TIMEOUT_CAP_MS,
        max(_CHILD_MIN_TIMEOUT_MS, deadline_ms * 7 // 10),
    )
    selector_timeout_ms = min(
        _CHILD_SELECTOR_TIMEOUT_CAP_MS,
        max(_CHILD_MIN_TIMEOUT_MS, deadline_ms - goto_timeout_ms),
    )
    if deadline_ms >= 2 * _CHILD_MIN_TIMEOUT_MS:
        selector_timeout_ms = min(selector_timeout_ms, deadline_ms - goto_timeout_ms)
    return goto_timeout_ms, selector_timeout_ms


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


_CHILD_SCRIPT = r"""
import json, os, sys, time
req = json.loads(sys.stdin.read())
url = req["url"]
tier = req["tier"]
wait_for = req.get("wait_for_selector")
max_response_bytes = req.get("max_response_bytes")
goto_timeout_ms = int(req.get("goto_timeout_ms", 35000))
selector_timeout_ms = int(req.get("selector_timeout_ms", 15000))
proxy = os.getenv("SSRF_EGRESS_PROXY") or None
proxy_token = (os.getenv("SSRF_PROXY_TOKEN") or "").strip() or None
t0 = time.monotonic()

proxy_config = None
if proxy:
    proxy_config = {"server": proxy}
    if proxy_token:
        proxy_config["username"] = "siftlab"
        proxy_config["password"] = proxy_token

try:
    if tier == "stealth":
        from scrapling.fetchers import StealthyFetcher
        kwargs = {"headless": True, "network_idle": True, "timeout": goto_timeout_ms}
        if proxy_config:
            kwargs["proxy"] = proxy_config
        if wait_for:
            kwargs["wait_selector"] = wait_for
        page = StealthyFetcher.fetch(url, **kwargs)
        html = getattr(page, "html_content", None) or str(page)
        status = getattr(page, "status", 200)
        final_url = getattr(page, "url", url)
    else:
        from playwright.sync_api import sync_playwright
        launch_kwargs = {"headless": True}
        if proxy_config:
            launch_kwargs["proxy"] = proxy_config
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            try:
                context = browser.new_context()
                pg = context.new_page()
                resp = pg.goto(url, wait_until="networkidle", timeout=goto_timeout_ms)
                if wait_for:
                    pg.wait_for_selector(wait_for, timeout=selector_timeout_ms)
                html = pg.content()
                status = resp.status if resp is not None else 200
                final_url = pg.url
            finally:
                browser.close()
    if max_response_bytes and len(html.encode("utf-8")) > int(max_response_bytes):
        out = {
            "ok": False,
            "status_code": status,
            "final_url": final_url,
            "html": "",
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": "Response exceeded max_browser_response_bytes",
        }
    else:
        out = {
            "ok": True,
            "status_code": status,
            "final_url": final_url,
            "html": html,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
except Exception as exc:
    out = {
        "ok": False,
        "status_code": None,
        "final_url": url,
        "html": "",
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "error": str(exc),
    }
sys.stdout.write(json.dumps(out))
"""


class SubprocessRegistry:
    """Tracks active browser subprocesses keyed by job_id for DELETE cancellation."""

    def __init__(self) -> None:
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    def cancel(self, job_id: str) -> bool:
        proc = self._procs.pop(job_id, None)
        if proc is None:
            return False
        _kill_process_group(proc)
        return True

    async def run_fetch(
        self,
        job_id: str,
        url: str,
        tier: str,
        wait_for_selector: str | None = None,
        deadline_ms: int = 45000,
        max_response_bytes: int | None = None,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        effective_max_bytes = (
            max(1024, int(max_response_bytes))
            if max_response_bytes is not None
            else DEFAULT_MAX_BROWSER_RESPONSE_BYTES
        )
        stdout_limit = effective_max_bytes + _STDOUT_ENVELOPE_OVERHEAD
        popen_kwargs: dict[str, Any] = {}
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _CHILD_SCRIPT,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **popen_kwargs,
        )
        self._procs[job_id] = proc
        goto_timeout_ms, selector_timeout_ms = compute_child_timeouts(deadline_ms)
        payload = json.dumps(
            {
                "url": url,
                "tier": tier,
                "wait_for_selector": wait_for_selector,
                "max_response_bytes": effective_max_bytes,
                "deadline_ms": deadline_ms,
                "goto_timeout_ms": goto_timeout_ms,
                "selector_timeout_ms": selector_timeout_ms,
            }
        ).encode("utf-8")

        async def _read_bounded(stream: asyncio.StreamReader | None, limit: int) -> tuple[bytes, bool]:
            if stream is None:
                return b"", False
            buf = bytearray()
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    return bytes(buf), False
                if len(buf) + len(chunk) > limit:
                    return bytes(buf), True
                buf.extend(chunk)

        async def _read_stderr_tail(stream: asyncio.StreamReader | None, limit: int = 65536) -> bytes:
            """Drain stderr to EOF, retaining only the trailing ``limit`` bytes.

            Chromium can emit unbounded diagnostics; stopping at the cap would
            fill the OS pipe buffer and block the child in ``write(2)``.
            """
            if stream is None:
                return b""
            buf = bytearray()
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    break
                if len(buf) + len(chunk) > limit:
                    excess = len(buf) + len(chunk) - limit
                    if excess < len(buf):
                        del buf[:excess]
                    else:
                        buf.clear()
                    room = limit - len(buf)
                    if room > 0:
                        buf.extend(chunk[-room:])
                else:
                    buf.extend(chunk)
            return bytes(buf)

        async def _communicate_bounded() -> tuple[bytes, bytes, bool]:
            if proc.stdin is not None:
                proc.stdin.write(payload)
                await proc.stdin.drain()
                proc.stdin.close()
            stdout_task = asyncio.create_task(_read_bounded(proc.stdout, stdout_limit))
            stderr_task = asyncio.create_task(_read_stderr_tail(proc.stderr, 65536))
            try:
                stdout_data, exceeded = await stdout_task
            except asyncio.CancelledError:
                stdout_task.cancel()
                stderr_task.cancel()
                await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
                raise
            if exceeded:
                _kill_process_group(proc)
                stderr_task.cancel()
                await asyncio.gather(stderr_task, return_exceptions=True)
                await proc.wait()
                return b"", b"", True
            try:
                stderr_data = await stderr_task
            except asyncio.CancelledError:
                stderr_task.cancel()
                await asyncio.gather(stderr_task, return_exceptions=True)
                raise
            await proc.wait()
            return stdout_data, stderr_data, False

        try:
            stdout, stderr, exceeded = await asyncio.wait_for(
                _communicate_bounded(),
                timeout=max(1.0, deadline_ms / 1000.0),
            )
        except asyncio.TimeoutError:
            _kill_process_group(proc)
            await proc.wait()
            return {
                "ok": False,
                "status_code": None,
                "final_url": url,
                "html": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "error": f"worker_hard_deadline_exceeded ({deadline_ms}ms)",
            }
        except asyncio.CancelledError:
            _kill_process_group(proc)
            await proc.wait()
            raise
        finally:
            self._procs.pop(job_id, None)

        if exceeded:
            return {
                "ok": False,
                "status_code": None,
                "final_url": url,
                "html": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "error": BROWSER_MAX_BYTES_ERROR,
            }

        if not stdout:
            return {
                "ok": False,
                "status_code": None,
                "final_url": url,
                "html": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "error": stderr.decode("utf-8", errors="replace").strip() or "Empty worker output",
            }
        try:
            parsed = json.loads(stdout.decode("utf-8"))
        except json.JSONDecodeError as exc:
            return {
                "ok": False,
                "status_code": None,
                "final_url": url,
                "html": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "error": f"Invalid worker output: {exc}",
            }
        html_out = parsed.get("html") or ""
        if isinstance(html_out, str) and len(html_out.encode("utf-8")) > effective_max_bytes:
            return {
                "ok": False,
                "status_code": parsed.get("status_code"),
                "final_url": parsed.get("final_url") or url,
                "html": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "error": BROWSER_MAX_BYTES_ERROR,
            }
        return parsed
