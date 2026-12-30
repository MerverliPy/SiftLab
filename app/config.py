"""Environment-driven configuration for SiftLab."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


DEV_ADMIN_PASSWORD = "dev-admin-password"
DEV_SESSION_SECRET = "dev-session-secret-change-me"
DEV_WORKER_TOKEN = "dev-worker-token-change-me"
DEV_SSRF_PROXY_TOKEN = "dev-ssrf-proxy-token-change-me"
PLACEHOLDER_SECRET_PREFIX = "change-me-"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
DEFAULT_SSRF_ALLOWED_PORTS: frozenset[int] = frozenset({80, 443, 8080, 8443})
DEFAULT_TRUSTED_PROXIES: tuple[str, ...] = ("127.0.0.1", "::1")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_csv(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None:
        return default
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _env_ports(name: str) -> frozenset[int] | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    ports: set[int] = set()
    for token in raw.split(","):
        item = token.strip()
        if not item:
            continue
        port = int(item)
        if not (1 <= port <= 65535):
            raise ValueError(f"{name} contains out-of-range port: {port}")
        ports.add(port)
    return frozenset(ports) if ports else None


def validate_secret_value(name: str, value: str, dev_default: str, *, strict: bool) -> str:
    cleaned = value.strip()
    if not cleaned or cleaned.lower().startswith(PLACEHOLDER_SECRET_PREFIX):
        raise ValueError(
            f"{name} uses an insecure placeholder value; generate a strong secret."
        )
    if strict and cleaned == dev_default:
        raise ValueError(
            f"{name} must be explicitly configured when SIFTLAB_STRICT_SECRETS=true."
        )
    return value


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
    job_retention_days: int = 90
    ssrf_proxy_host: str = "127.0.0.1"
    ssrf_proxy_token: str | None = None
    max_http_response_bytes: int = 10_485_760
    max_browser_response_bytes: int = 10_485_760
    max_queued_jobs_per_key: int = 50
    ssrf_pipe_idle_timeout_s: float = 60.0
    max_extract_items: int = 500
    internal_deny_cidrs: tuple[str, ...] = ()
    ssrf_proxy_max_connections: int = 64
    ssrf_proxy_max_conns_per_host: int = 16
    ssrf_proxy_max_headers: int = 100
    ssrf_proxy_max_header_bytes: int = 65536
    min_free_disk_bytes: int = 5_368_709_120
    cookie_secure: bool = False
    strict_secrets: bool = False
    ssrf_allowed_ports: frozenset[int] | None = None
    trusted_proxies: tuple[str, ...] = DEFAULT_TRUSTED_PROXIES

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
        strict_secrets = _env_bool("SIFTLAB_STRICT_SECRETS", False)
        admin_password = validate_secret_value(
            "SIFTLAB_ADMIN_PASSWORD",
            os.getenv("SIFTLAB_ADMIN_PASSWORD", DEV_ADMIN_PASSWORD),
            DEV_ADMIN_PASSWORD,
            strict=strict_secrets,
        )
        session_secret = validate_secret_value(
            "SIFTLAB_SESSION_SECRET",
            os.getenv("SIFTLAB_SESSION_SECRET", DEV_SESSION_SECRET),
            DEV_SESSION_SECRET,
            strict=strict_secrets,
        )
        internal_worker_token = validate_secret_value(
            "INTERNAL_WORKER_TOKEN",
            os.getenv("INTERNAL_WORKER_TOKEN", DEV_WORKER_TOKEN),
            DEV_WORKER_TOKEN,
            strict=strict_secrets,
        )
        ssrf_proxy_host = os.getenv("SSRF_PROXY_HOST", "127.0.0.1")
        ssrf_proxy_token_raw = (os.getenv("SSRF_PROXY_TOKEN") or "").strip()
        if ssrf_proxy_token_raw.lower().startswith(PLACEHOLDER_SECRET_PREFIX):
            raise ValueError(
                "SSRF_PROXY_TOKEN uses an insecure placeholder value; generate a strong secret."
            )
        ssrf_proxy_token_required = strict_secrets or ssrf_proxy_host not in LOOPBACK_HOSTS
        if ssrf_proxy_token_required:
            if not ssrf_proxy_token_raw:
                raise ValueError(
                    "SSRF_PROXY_TOKEN must be explicitly configured when "
                    "SIFTLAB_STRICT_SECRETS=true or SSRF_PROXY_HOST is non-loopback."
                )
            if ssrf_proxy_token_raw == DEV_SSRF_PROXY_TOKEN:
                raise ValueError(
                    "SSRF_PROXY_TOKEN must be explicitly configured when "
                    "SIFTLAB_STRICT_SECRETS=true or SSRF_PROXY_HOST is non-loopback."
                )
        ssrf_proxy_token = ssrf_proxy_token_raw or None
        return cls(
            data_dir=Path(os.getenv("SIFTLAB_DATA_DIR", "./data")),
            admin_password=admin_password,
            session_secret=session_secret,
            internal_worker_token=internal_worker_token,
            browser_worker_url=os.getenv("BROWSER_WORKER_URL", "http://browser-worker:8001").rstrip("/"),
            http_concurrency=max(1, int(os.getenv("HTTP_CONCURRENCY", "8"))),
            browser_concurrency=max(1, int(os.getenv("BROWSER_CONCURRENCY", "2"))),
            app_http_timeout_s=app_timeout,
            worker_hard_deadline_s=worker_deadline,
            allow_private_networks=_env_bool("SIFTLAB_ALLOW_PRIVATE_NETWORKS", False),
            ssrf_proxy_host=ssrf_proxy_host,
            ssrf_proxy_port=int(os.getenv("SSRF_PROXY_PORT", "8899")),
            ssrf_proxy_token=ssrf_proxy_token,
            artifact_retention_days=max(1, int(os.getenv("ARTIFACT_RETENTION_DAYS", "30"))),
            job_retention_days=max(0, int(os.getenv("JOB_RETENTION_DAYS", "90"))),
            lease_duration_s=max(30, int(os.getenv("LEASE_DURATION_S", "90"))),
            poll_interval_s=max(0.05, float(os.getenv("POLL_INTERVAL_S", "0.5"))),
            process_pool_workers=max(1, int(os.getenv("PROCESS_POOL_WORKERS", "2"))),
            max_http_response_bytes=max(1024, int(os.getenv("MAX_HTTP_RESPONSE_BYTES", "10485760"))),
            max_browser_response_bytes=max(1024, int(os.getenv("MAX_BROWSER_RESPONSE_BYTES", "10485760"))),
            max_queued_jobs_per_key=max(1, int(os.getenv("MAX_QUEUED_JOBS_PER_KEY", "50"))),
            ssrf_pipe_idle_timeout_s=max(1.0, float(os.getenv("SSRF_PIPE_IDLE_TIMEOUT_S", "60"))),
            max_extract_items=max(1, int(os.getenv("MAX_EXTRACT_ITEMS", "500"))),
            internal_deny_cidrs=_env_csv("SIFTLAB_INTERNAL_DENY_CIDRS", ()),
            ssrf_proxy_max_connections=max(1, int(os.getenv("SSRF_PROXY_MAX_CONNECTIONS", "64"))),
            ssrf_proxy_max_conns_per_host=max(1, int(os.getenv("SSRF_PROXY_MAX_CONNS_PER_HOST", "16"))),
            ssrf_proxy_max_headers=max(1, int(os.getenv("SSRF_PROXY_MAX_HEADERS", "100"))),
            ssrf_proxy_max_header_bytes=max(1, int(os.getenv("SSRF_PROXY_MAX_HEADER_BYTES", "65536"))),
            min_free_disk_bytes=max(0, int(os.getenv("MIN_FREE_DISK_BYTES", "5368709120"))),
            cookie_secure=_env_bool("SIFTLAB_COOKIE_SECURE", False),
            strict_secrets=strict_secrets,
            ssrf_allowed_ports=_env_ports("SSRF_PROXY_ALLOWED_PORTS"),
            trusted_proxies=_env_csv("SIFTLAB_TRUSTED_PROXIES", DEFAULT_TRUSTED_PROXIES),
        )
