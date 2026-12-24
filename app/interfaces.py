"""Narrow adapter protocols so v0.3.0 Redis/Postgres backends stay additive."""

from __future__ import annotations

from typing import Any, Protocol


class JobStore(Protocol):
    def create_job(
        self,
        url: str,
        mode: str = "auto",
        profile_id: str | None = None,
        wait_for_selector: str | None = None,
        max_attempts: int = 3,
    ) -> dict[str, Any]: ...

    def get_job(self, job_id: str) -> dict[str, Any] | None: ...

    def list_jobs(self, limit: int = 50, status: str | None = None) -> list[dict[str, Any]]: ...

    def claim_next_job(self, worker_id: str, lease_seconds: int = 90) -> dict[str, Any] | None: ...

    def reclaim_expired_leases(self, now_iso: str | None = None) -> int: ...

    def request_cancel(self, job_id: str) -> bool: ...

    def record_attempt(self, job_id: str, attempt_data: dict[str, Any]) -> None: ...

    def finish_job(
        self,
        job_id: str,
        status: str,
        tier_used: str | None = None,
        http_status: int | None = None,
        error_summary: str | None = None,
    ) -> None: ...

    def requeue_job(self, job_id: str, delay_seconds: float, error_summary: str | None = None) -> None: ...


class BrowserClient(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def fetch(
        self,
        job_id: str,
        url: str,
        tier: str,
        wait_for_selector: str | None = None,
        deadline_ms: int | None = None,
    ) -> dict[str, Any]: ...

    async def cancel(self, job_id: str) -> bool: ...


class ArtifactStore(Protocol):
    def save_text(self, job_id: str, filename: str, content: str) -> str: ...

    def read_text(self, job_id: str, filename: str) -> str | None: ...

    def sweep_expired(self, retention_days: int) -> int: ...
