"""Environment-driven configuration for SiftLab v0.1.0."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    admin_password: str
    session_secret: str
    internal_worker_token: str
    browser_worker_url: str
    http_concurrency: int
    browser_concurrency: int
    app_http_timeout_s: float
    worker_hard_deadline_s: float
    allow_private_networks: bool
    ssrf_proxy_port: int
    artifact_retention_days: int
    lease_duration_s: int
    poll_interval_s: float
    process_pool_workers: int
    ssrf_proxy_host: str = "127.0.0.1"
    max_http_response_bytes: int = 10_485_760
    max_queued_jobs_per_key: int = 50
    ssrf_pipe_idle_timeout_s: float = 60.0
    max_extract_items: int = 500
    ssrf_proxy_max_connections: int = 64
    ssrf_proxy_max_conns_per_host: int = 16
    ssrf_proxy_max_headers: int = 100
    ssrf_proxy_max_header_bytes: int = 65536
    min_free_disk_bytes: int = 5_368_709_120

    @property
    def db_path(self) -> Path:
        return self.data_dir / "siftlab.db"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def adaptive_dir(self) -> Path:
        return self.data_dir / "adaptive"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.adaptive_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
        app_timeout = float(os.getenv("APP_HTTP_TIMEOUT_S", "55"))
        worker_deadline = float(os.getenv("WORKER_HARD_DEADLINE_S", "45"))
        if worker_deadline >= app_timeout:
            raise ValueError(
                f"WORKER_HARD_DEADLINE_S ({worker_deadline}) must be strictly less than "
                f"APP_HTTP_TIMEOUT_S ({app_timeout}) to prevent phantom concurrency."
            )
        return cls(
            data_dir=Path(os.getenv("SIFTLAB_DATA_DIR", "./data")),
            admin_password=os.getenv("SIFTLAB_ADMIN_PASSWORD", "dev-admin-password"),
            session_secret=os.getenv("SIFTLAB_SESSION_SECRET", "dev-session-secret-change-me"),
            internal_worker_token=os.getenv("INTERNAL_WORKER_TOKEN", "dev-worker-token-change-me"),
            browser_worker_url=os.getenv("BROWSER_WORKER_URL", "http://browser-worker:8001").rstrip("/"),
            http_concurrency=max(1, int(os.getenv("HTTP_CONCURRENCY", "8"))),
            browser_concurrency=max(1, int(os.getenv("BROWSER_CONCURRENCY", "2"))),
            app_http_timeout_s=app_timeout,
            worker_hard_deadline_s=worker_deadline,
            allow_private_networks=_env_bool("SIFTLAB_ALLOW_PRIVATE_NETWORKS", False),
            ssrf_proxy_host=os.getenv("SSRF_PROXY_HOST", "127.0.0.1"),
            ssrf_proxy_port=int(os.getenv("SSRF_PROXY_PORT", "8899")),
            artifact_retention_days=max(1, int(os.getenv("ARTIFACT_RETENTION_DAYS", "30"))),
            lease_duration_s=max(30, int(os.getenv("LEASE_DURATION_S", "90"))),
            poll_interval_s=max(0.05, float(os.getenv("POLL_INTERVAL_S", "0.5"))),
            process_pool_workers=max(1, int(os.getenv("PROCESS_POOL_WORKERS", "2"))),
            max_http_response_bytes=max(1024, int(os.getenv("MAX_HTTP_RESPONSE_BYTES", "10485760"))),
            max_queued_jobs_per_key=max(1, int(os.getenv("MAX_QUEUED_JOBS_PER_KEY", "50"))),
            ssrf_pipe_idle_timeout_s=max(1.0, float(os.getenv("SSRF_PIPE_IDLE_TIMEOUT_S", "60"))),
            max_extract_items=max(1, int(os.getenv("MAX_EXTRACT_ITEMS", "500"))),
            ssrf_proxy_max_connections=max(1, int(os.getenv("SSRF_PROXY_MAX_CONNECTIONS", "64"))),
            ssrf_proxy_max_conns_per_host=max(1, int(os.getenv("SSRF_PROXY_MAX_CONNS_PER_HOST", "16"))),
            ssrf_proxy_max_headers=max(1, int(os.getenv("SSRF_PROXY_MAX_HEADERS", "100"))),
            ssrf_proxy_max_header_bytes=max(1, int(os.getenv("SSRF_PROXY_MAX_HEADER_BYTES", "65536"))),
            min_free_disk_bytes=max(0, int(os.getenv("MIN_FREE_DISK_BYTES", "5368709120"))),
        )
