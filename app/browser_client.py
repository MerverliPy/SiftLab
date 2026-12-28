"""Async HTTP client for the isolated siftlab-browser worker."""

from __future__ import annotations

from typing import Any

import httpx


class BrowserWorkerBusyError(RuntimeError):
    """Raised on HTTP 429 from browser-worker so the job requeues with Retry-After."""

    def __init__(self, retry_after_s: float = 5.0) -> None:
        super().__init__(f"Browser worker busy; retry after {retry_after_s}s")
        self.retry_after_s = retry_after_s


class BrowserWorkerUnavailableError(RuntimeError):
    """Raised when browser-worker cannot be reached."""


class HttpBrowserClient:
    def __init__(
        self,
        base_url: str,
        worker_token: str,
        app_http_timeout_s: float = 55.0,
        worker_hard_deadline_s: float = 45.0,
    ) -> None:
        if worker_hard_deadline_s >= app_http_timeout_s:
            raise ValueError("worker_hard_deadline_s must be strictly less than app_http_timeout_s")
        self.base_url = base_url.rstrip("/")
        self.worker_token = worker_token
        self.app_http_timeout_s = app_http_timeout_s
        self.worker_hard_deadline_s = worker_hard_deadline_s

    @property
    def _headers(self) -> dict[str, str]:
        return {"X-Worker-Token": self.worker_token}

    async def health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{self.base_url}/internal/health", headers=self._headers)
                if resp.status_code == 200:
                    data = resp.json()
                    return {**data, "status": "online", "worker_status": data.get("status")}
                return {"status": "unhealthy", "http_status": resp.status_code}
        except Exception as exc:
            return {"status": "unavailable", "error": str(exc)}

    async def fetch(
        self,
        job_id: str,
        url: str,
        tier: str,
        wait_for_selector: str | None = None,
        deadline_ms: int | None = None,
        max_response_bytes: int | None = None,
    ) -> dict[str, Any]:
        effective_deadline = deadline_ms or int(self.worker_hard_deadline_s * 1000)
        payload: dict[str, Any] = {
            "job_id": job_id,
            "url": url,
            "tier": tier,
            "wait_for_selector": wait_for_selector,
            "deadline_ms": effective_deadline,
        }
        if max_response_bytes is not None:
            payload["max_response_bytes"] = max_response_bytes
        try:
            async with httpx.AsyncClient(timeout=self.app_http_timeout_s) as client:
                resp = await client.post(
                    f"{self.base_url}/internal/fetch",
                    headers=self._headers,
                    json=payload,
                )
        except httpx.RequestError as exc:
            raise BrowserWorkerUnavailableError(str(exc)) from exc

        if resp.status_code == 429:
            retry_after = float(resp.headers.get("Retry-After", "5"))
            raise BrowserWorkerBusyError(retry_after_s=retry_after)
        resp.raise_for_status()
        return resp.json()

    async def cancel(self, job_id: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.delete(
                    f"{self.base_url}/internal/fetch/{job_id}",
                    headers=self._headers,
                )
                if resp.status_code == 200:
                    return bool(resp.json().get("cancelled", False))
                return False
        except Exception:
            return False
