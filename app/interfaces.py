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
        created_by_key_id: str | None = None,
        parent_job_id: str | None = None,
        watch_id: str | None = None,
    ) -> dict[str, Any]: ...

    def create_jobs_batch(
        self, jobs: list[dict[str, Any]]
    ) -> list[dict[str, Any]]: ...

    def get_job(self, job_id: str) -> dict[str, Any] | None: ...

    def list_jobs(
        self,
        limit: int = 50,
        status: str | None = None,
        search: str | None = None,
        offset: int = 0,
        parent_job_id: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def count_jobs(
        self,
        status: str | None = None,
        search: str | None = None,
        parent_job_id: str | None = None,
    ) -> int: ...

    def claim_next_job(
        self, worker_id: str, lease_seconds: int = 90, now_iso: str | None = None
    ) -> dict[str, Any] | None: ...

    def renew_lease(
        self,
        job_id: str,
        worker_id: str,
        lease_seconds: int = 90,
        now_iso: str | None = None,
    ) -> bool: ...

    def reclaim_expired_leases(self, now_iso: str | None = None) -> int: ...

    def request_cancel(self, job_id: str) -> bool: ...

    def record_attempt(self, job_id: str, attempt_data: dict[str, Any]) -> None: ...

    def save_extraction_records(
        self,
        job_id: str,
        profile_id: str | None,
        records: list[dict[str, dict[str, Any]]],
    ) -> None: ...

    def get_extraction_records(self, job_id: str) -> list[dict[str, Any]]: ...

    def finish_job(
        self,
        job_id: str,
        status: str,
        tier_used: str | None = None,
        http_status: int | None = None,
        duration_ms: int | None = None,
        error_summary: str | None = None,
        worker_id: str | None = None,
    ) -> bool: ...

    def requeue_job(
        self,
        job_id: str,
        delay_seconds: float,
        error_summary: str | None = None,
        worker_id: str | None = None,
        respect_max_attempts: bool = False,
    ) -> bool: ...

    def sweep_expired_jobs(self, retention_days: int, now_iso: str | None = None) -> int: ...

    def list_profiles(self) -> list[dict[str, Any]]: ...

    def list_protected_job_ids(self) -> set[str]: ...

    def revoke_session_jti(self, jti: str, expires_at: int) -> None: ...

    def is_session_jti_revoked(self, jti: str) -> bool: ...

    def sweep_expired_revoked_sessions(self, now_ts: int | None = None) -> int: ...


class BrowserClient(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def fetch(
        self,
        job_id: str,
        url: str,
        tier: str,
        wait_for_selector: str | None = None,
        deadline_ms: int | None = None,
        max_response_bytes: int | None = None,
    ) -> dict[str, Any]: ...

    async def cancel(self, job_id: str) -> bool: ...


class ArtifactStore(Protocol):
    def disk_usage(self) -> dict[str, int]: ...

    def has_free_space(self, min_free_bytes: int) -> bool: ...

    def save_text(self, job_id: str, filename: str, content: str) -> str: ...

    def read_text(self, job_id: str, filename: str) -> str | None: ...

    def read_slice(
        self,
        job_id: str,
        filename: str,
        offset: int = 0,
        max_bytes: int | None = None,
    ) -> tuple[bytes, int, bool] | None: ...

    def sweep_expired(
        self,
        retention_days: int,
        protected_job_ids: set[str] | None = None,
    ) -> int: ...
