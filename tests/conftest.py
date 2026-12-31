"""Shared pytest fixtures for SiftLab test isolation."""

from __future__ import annotations

from collections import namedtuple
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

_DiskUsage = namedtuple("_DiskUsage", ("total", "used", "free"))
_DEFAULT_DISK_USAGE = _DiskUsage(
    total=20 * 1024**3,
    used=1 * 1024**3,
    free=19 * 1024**3,
)


@pytest.fixture(autouse=True)
def _default_sufficient_disk_space(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tmp_path tests passing on small /tmp tmpfs mounts (e.g. 512 MiB).

    Patches ``app.artifacts.shutil.disk_usage`` rather than setting
    ``MIN_FREE_DISK_BYTES=0`` globally so production default tests
    (``Settings.from_env().min_free_disk_bytes == 5_368_709_120``) and explicit
    low-disk HTTP 507 tests (which monkeypatch ``has_free_space`` or
    ``disk_usage`` directly) stay unmasked.
    """
    monkeypatch.setattr(
        "app.artifacts.shutil.disk_usage",
        lambda _path: _DEFAULT_DISK_USAGE,
    )


@pytest.fixture
def make_settings(tmp_path: Path):
    """Factory fixture for creating test Settings."""
    def _make_settings(**overrides) -> Settings:
        defaults = dict(
            data_dir=tmp_path,
            admin_password="test-password",
            session_secret="test-secret-key",
            internal_worker_token="test-worker-token",
            browser_worker_url="http://127.0.0.1:65500",
            http_concurrency=4,
            browser_concurrency=2,
            app_http_timeout_s=55.0,
            worker_hard_deadline_s=45.0,
            allow_private_networks=False,
            ssrf_proxy_port=0,
            artifact_retention_days=30,
            lease_duration_s=90,
            poll_interval_s=0.2,
            process_pool_workers=1,
        )
        defaults.update(overrides)
        return Settings(**defaults)
    return _make_settings


@pytest.fixture
def app_client(make_settings):
    """Factory fixture for creating a logged-in TestClient."""
    def _make_client(**overrides) -> TestClient:
        cfg = make_settings(**overrides)
        app = create_app(cfg, start_background=False)
        client = TestClient(app)
        client.post("/login", data={"password": "test-password"})
        return client
    return _make_client
