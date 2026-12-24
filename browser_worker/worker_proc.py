"""Isolated per-job subprocess runner with os.killpg reaping for Chromium."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from typing import Any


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
proxy = os.getenv("SSRF_EGRESS_PROXY") or None
t0 = time.monotonic()

try:
    if tier == "stealth":
        from scrapling.fetchers import StealthyFetcher
        kwargs = {"headless": True, "network_idle": True}
        if proxy:
            kwargs["proxy"] = proxy
        if wait_for:
            kwargs["wait_selector"] = wait_for
        page = StealthyFetcher.fetch(url, **kwargs)
        html = getattr(page, "html_content", None) or str(page)
        status = getattr(page, "status", 200)
        final_url = getattr(page, "url", url)
    else:
        from playwright.sync_api import sync_playwright
        launch_kwargs = {"headless": True}
        if proxy:
            launch_kwargs["proxy"] = {"server": proxy}
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            try:
                context = browser.new_context()
                pg = context.new_page()
                resp = pg.goto(url, wait_until="networkidle", timeout=35000)
                if wait_for:
                    pg.wait_for_selector(wait_for, timeout=15000)
                html = pg.content()
                status = resp.status if resp is not None else 200
                final_url = pg.url
            finally:
                browser.close()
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
    ) -> dict[str, Any]:
        t0 = time.monotonic()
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
        payload = json.dumps(
            {
                "url": url,
                "tier": tier,
                "wait_for_selector": wait_for_selector,
            }
        ).encode("utf-8")

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(payload),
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

        if not stdout:
            return {
                "ok": False,
                "status_code": None,
                "final_url": url,
                "html": "",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "error": stderr.decode("utf-8", errors="replace").strip() or "Empty worker output",
            }
        return json.loads(stdout.decode("utf-8"))
