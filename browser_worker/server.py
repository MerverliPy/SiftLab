"""Internal FastAPI server for siftlab-browser (zero /data mount, X-Worker-Token auth)."""

from __future__ import annotations

import asyncio
import hmac
import os
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from browser_worker.worker_proc import SubprocessRegistry


class FetchRequest(BaseModel):
    job_id: str = Field(..., min_length=1, max_length=128)
    url: str = Field(..., min_length=1, max_length=4096)
    tier: str = Field(..., pattern="^(dynamic|stealth)$")
    wait_for_selector: str | None = None
    deadline_ms: int = Field(default=45000, ge=1000, le=120000)
    max_response_bytes: int | None = Field(default=None, ge=1024)


def _rss_mb() -> float:
    try:
        with open("/proc/self/statm", encoding="utf-8") as fh:
            rss_pages = int(fh.read().split()[1])
        return round((rss_pages * os.sysconf("SC_PAGE_SIZE")) / (1024 * 1024), 1)
    except Exception:
        return 0.0


DEV_WORKER_TOKEN = "dev-worker-token-change-me"
DEV_SSRF_PROXY_TOKEN = "dev-ssrf-proxy-token-change-me"
PLACEHOLDER_SECRET_PREFIX = "change-me-"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _validate_worker_token(token: str) -> str:
    strict = os.getenv("SIFTLAB_STRICT_SECRETS", "").strip().lower() in {"1", "true", "yes", "on"}
    cleaned = token.strip()
    if not cleaned or cleaned.lower().startswith(PLACEHOLDER_SECRET_PREFIX):
        raise ValueError(
            "INTERNAL_WORKER_TOKEN uses an insecure placeholder value; generate a strong secret."
        )
    if strict and cleaned == DEV_WORKER_TOKEN:
        raise ValueError(
            "INTERNAL_WORKER_TOKEN must be explicitly configured when SIFTLAB_STRICT_SECRETS=true."
        )
    return token


def _validate_ssrf_proxy_token() -> None:
    """Fail closed when an egress proxy is configured without a usable token."""
    proxy_url = (os.getenv("SSRF_EGRESS_PROXY") or "").strip()
    if not proxy_url:
        return
    strict = os.getenv("SIFTLAB_STRICT_SECRETS", "").strip().lower() in {"1", "true", "yes", "on"}
    token = (os.getenv("SSRF_PROXY_TOKEN") or "").strip()
    if token.lower().startswith(PLACEHOLDER_SECRET_PREFIX):
        raise ValueError(
            "SSRF_PROXY_TOKEN uses an insecure placeholder value; generate a strong secret."
        )
    proxy_host = (urlsplit(proxy_url).hostname or "").lower()
    token_required = strict or proxy_host not in LOOPBACK_HOSTS
    if token_required and (not token or token == DEV_SSRF_PROXY_TOKEN):
        raise ValueError(
            "SSRF_PROXY_TOKEN must be explicitly configured when SSRF_EGRESS_PROXY points "
            "to a non-loopback proxy or SIFTLAB_STRICT_SECRETS=true."
        )


def create_worker_app(
    worker_token: str | None = None,
    max_browsers: int | None = None,
    fetch_runner: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    ssrf_proxy_token: str | None = None,
) -> FastAPI:
    expected_token = _validate_worker_token(
        worker_token if worker_token is not None else os.getenv("INTERNAL_WORKER_TOKEN", DEV_WORKER_TOKEN)
    )
    if ssrf_proxy_token is not None:
        cleaned = ssrf_proxy_token.strip()
        if cleaned.lower().startswith(PLACEHOLDER_SECRET_PREFIX):
            raise ValueError(
                "SSRF_PROXY_TOKEN uses an insecure placeholder value; generate a strong secret."
            )
    else:
        _validate_ssrf_proxy_token()
    cap = max_browsers if max_browsers is not None else max(1, int(os.getenv("BROWSER_CONCURRENCY", "2")))
    default_max_bytes = max(1024, int(os.getenv("MAX_BROWSER_RESPONSE_BYTES", "10485760")))
    registry = SubprocessRegistry()
    runner = fetch_runner or registry.run_fetch

    state = {"active": 0, "requests_served": 0}
    lock = asyncio.Lock()

    app = FastAPI(title="SiftLab Browser Worker", docs_url=None, redoc_url=None)

    def require_token(x_worker_token: str | None = Header(default=None)) -> None:
        if not x_worker_token or not hmac.compare_digest(x_worker_token, expected_token):
            raise HTTPException(status_code=401, detail="Invalid worker token")

    @app.get("/internal/health", dependencies=[Depends(require_token)])
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "active_browsers": state["active"],
            "max_browsers": cap,
            "requests_served": state["requests_served"],
            "rss_mb": _rss_mb(),
        }

    @app.post("/internal/fetch", dependencies=[Depends(require_token)])
    async def fetch(req: FetchRequest) -> Response:
        async with lock:
            if state["active"] >= cap:
                return JSONResponse(
                    status_code=429,
                    content={"ok": False, "error": "browser_worker_saturated"},
                    headers={"Retry-After": "5"},
                )
            state["active"] += 1

        try:
            result = await runner(
                job_id=req.job_id,
                url=req.url,
                tier=req.tier,
                wait_for_selector=req.wait_for_selector,
                deadline_ms=req.deadline_ms,
                max_response_bytes=req.max_response_bytes or default_max_bytes,
            )
            state["requests_served"] += 1
            return JSONResponse(status_code=200, content=result)
        finally:
            async with lock:
                state["active"] -= 1

    @app.delete("/internal/fetch/{job_id}", dependencies=[Depends(require_token)])
    async def cancel_fetch(job_id: str) -> dict[str, Any]:
        cancelled = registry.cancel(job_id)
        return {"cancelled": cancelled, "job_id": job_id}

    return app
