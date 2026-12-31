"""TDD tests for lease renewal, ownership checks, authoritative cancellation, and runner resilience."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

import app.runner as runner_module
from app.artifacts import FileArtifactStore
from app.config import Settings
from app.escalation import classify_fetch_outcome
from app.main import create_app
from app.runner import JobRunner
from app.store import SqliteJobStore


class _FakeBrowserClient:
    async def health(self) -> dict[str, Any]:
        return {"status": "online"}

    async def fetch(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("browser fetch was not expected")

    async def cancel(self, job_id: str) -> bool:
        return True


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "data_dir": tmp_path,
        "admin_password": "test-password",
        "session_secret": "test-secret-key",
        "internal_worker_token": "test-worker-token",
        "browser_worker_url": "http://127.0.0.1:65500",
        "http_concurrency": 2,
        "browser_concurrency": 1,
        "app_http_timeout_s": 55.0,
        "worker_hard_deadline_s": 45.0,
        "allow_private_networks": False,
        "ssrf_proxy_port": 0,
        "artifact_retention_days": 30,
        "lease_duration_s": 30,
        "poll_interval_s": 0.02,
        "process_pool_workers": 1,
    }
    values.update(overrides)
    settings = Settings(**values)
    settings.ensure_dirs()
    return settings


def test_store_lease_renewal_and_ownership_guarded_finish(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()
    job = store.create_job("https://example.com/lease", mode="http", max_attempts=3)

    t0 = datetime.now(timezone.utc) + timedelta(seconds=1)
    claimed = store.claim_next_job("worker-a", lease_seconds=30, now_iso=t0.isoformat())
    assert claimed is not None
    initial_exp = claimed["lease_expires_at"]

    # Wrong worker cannot renew
    t1 = t0 + timedelta(seconds=15)
    assert store.renew_lease(job["id"], "worker-b", lease_seconds=30, now_iso=t1.isoformat()) is False
    assert store.get_job(job["id"])["lease_expires_at"] == initial_exp

    # Active owner can renew
    assert store.renew_lease(job["id"], "worker-a", lease_seconds=30, now_iso=t1.isoformat()) is True
    assert store.get_job(job["id"])["lease_expires_at"] > initial_exp

    # Stale worker cannot overwrite after another worker owns the job
    assert (
        store.finish_job(job["id"], status="completed", worker_id="worker-stale")
        is False
    )
    assert store.get_job(job["id"])["status"] == "running"

    # Active owner can finish
    assert (
        store.finish_job(job["id"], status="completed", worker_id="worker-a")
        is True
    )
    assert store.get_job(job["id"])["status"] == "completed"


def test_requeue_job_respects_max_attempts_on_busy_saturation(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()
    job = store.create_job("https://example.com/busy", mode="dynamic", max_attempts=2)

    c1 = store.claim_next_job("w1", lease_seconds=60)
    assert c1 is not None and c1["attempt"] == 1
    assert store.requeue_job(job["id"], delay_seconds=0.0, error_summary="busy", respect_max_attempts=True) is True
    assert store.get_job(job["id"])["status"] == "queued"

    c2 = store.claim_next_job("w1", lease_seconds=60)
    assert c2 is not None and c2["attempt"] == 2
    assert store.requeue_job(job["id"], delay_seconds=0.0, error_summary="busy", respect_max_attempts=True) is False
    final = store.get_job(job["id"])
    assert final is not None
    assert final["status"] == "failed"
    assert "busy" in (final["error_summary"] or "").lower()


async def test_runner_renews_lease_during_slow_job(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path, lease_duration_s=30)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    store.create_job("https://example.com/slow", mode="http")

    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    monkeypatch.setattr(runner, "_lease_renew_interval_s", 0.03)
    claimed = store.claim_next_job(runner.worker_id, lease_seconds=30)
    assert claimed is not None

    renewals: list[str] = []
    real_renew = store.renew_lease

    def spy_renew(job_id: str, worker_id: str, lease_seconds: int = 90, now_iso: str | None = None) -> bool:
        renewals.append(job_id)
        return real_renew(job_id, worker_id, lease_seconds=lease_seconds, now_iso=now_iso)

    monkeypatch.setattr(store, "renew_lease", spy_renew)

    async def slow_fetch(url: str, **kwargs: Any) -> dict[str, Any]:
        await asyncio.sleep(0.1)
        return {"ok": True, "status_code": 200, "final_url": url, "html": "<html><body><h1>Done</h1></body></html>", "duration_ms": 100}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", slow_fetch)
    await runner._execute_job(claimed)

    assert len(renewals) >= 2
    assert store.get_job(claimed["id"])["status"] == "completed"


async def test_cancellation_during_http_and_browser_fetch_is_authoritative(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)

    # 1. Cancel arrives mid-HTTP fetch that still returns 200 HTML
    job_http = store.create_job("https://example.com/cancel-http", mode="http")
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    claimed_http = store.claim_next_job(runner.worker_id, lease_seconds=60)
    assert claimed_http is not None

    async def cancelling_http(url: str, **kwargs: Any) -> dict[str, Any]:
        store.request_cancel(job_http["id"])
        return {"ok": True, "status_code": 200, "final_url": url, "html": "<html><body><h1>Late</h1></body></html>", "duration_ms": 10}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", cancelling_http)
    await runner._execute_job(claimed_http)

    finished_http = store.get_job(job_http["id"])
    assert finished_http["status"] == "cancelled"
    assert artifacts.read_text(job_http["id"], "raw.html") is None

    # 2. Cancel kills browser subprocess -> worker returns empty output, job still finishes cancelled
    job_dyn = store.create_job("https://example.com/cancel-dyn", mode="dynamic")
    claimed_dyn = store.claim_next_job(runner.worker_id, lease_seconds=60)
    assert claimed_dyn is not None

    class _CancelledBrowser(_FakeBrowserClient):
        async def fetch(self, **kwargs: Any) -> dict[str, Any]:
            store.request_cancel(job_dyn["id"])
            return {"ok": False, "status_code": None, "final_url": kwargs["url"], "html": "", "duration_ms": 5, "error": "Empty worker output"}

    async def fake_validate(url: str, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runner_module, "async_validate_and_pin_host", fake_validate)
    runner_dyn = JobRunner(settings, store, artifacts, _CancelledBrowser(), proxy_url=None)
    claimed_dyn["locked_by"] = runner_dyn.worker_id
    # update DB owner so ownership check passes
    store.finish_job(job_dyn["id"], status="queued")
    claimed_dyn = store.claim_next_job(runner_dyn.worker_id, lease_seconds=60)
    assert claimed_dyn is not None

    await runner_dyn._execute_job(claimed_dyn)
    assert store.get_job(job_dyn["id"])["status"] == "cancelled"


async def test_runner_handles_unexpected_worker_http_error_and_invalid_selector(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)

    # 1. Unexpected HTTPStatusError from browser worker marks job failed cleanly
    class _ErrorBrowser(_FakeBrowserClient):
        async def fetch(self, **kwargs: Any) -> dict[str, Any]:
            req = httpx.Request("POST", "http://browser-worker:8001/internal/fetch")
            resp = httpx.Response(500, request=req)
            raise httpx.HTTPStatusError("worker 500", request=req, response=resp)

    async def fake_validate(url: str, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runner_module, "async_validate_and_pin_host", fake_validate)
    j1 = store.create_job("https://example.com/err", mode="dynamic")
    runner = JobRunner(settings, store, artifacts, _ErrorBrowser(), proxy_url=None)
    c1 = store.claim_next_job(runner.worker_id, lease_seconds=60)
    assert c1 is not None

    await runner._execute_job(c1)
    f1 = store.get_job(j1["id"])
    assert f1["status"] == "failed"
    assert "500" in (f1["error_summary"] or "")

    # 2. Invalid CSS selector in profile fails job cleanly instead of crashing task
    bad_prof = store.create_profile(
        name="bad-css",
        description="",
        target_url_pattern="",
        selectors=[{"name": "broken", "selector": "div[", "type": "css"}],
    )
    j2 = store.create_job("https://example.com/bad-sel", mode="http", profile_id=bad_prof["id"])

    async def ok_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": "<html><body><div>Hi</div></body></html>", "duration_ms": 5}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", ok_http)
    c2 = store.claim_next_job(runner.worker_id, lease_seconds=60)
    assert c2 is not None
    await runner._execute_job(c2)
    f2 = store.get_job(j2["id"])
    assert f2["status"] == "failed"
    assert "selector" in (f2["error_summary"] or "").lower()


def test_lab_test_returns_422_on_invalid_selector_syntax(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/sel", mode="http")
    artifacts.save_text(job["id"], "raw.html", "<html><body><h1>Hi</h1></body></html>")

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    bad_css = client.post(
        "/api/v1/lab/test",
        json={"job_id": job["id"], "selectors": [{"name": "t", "selector": "div[", "type": "css"}]},
    )
    assert bad_css.status_code == 422

    bad_xpath = client.post(
        "/api/v1/lab/test",
        json={"job_id": job["id"], "selectors": [{"name": "t", "selector": "///[", "type": "xpath"}]},
    )
    assert bad_xpath.status_code == 422


def test_empty_html_escalates_as_js_shell():
    for empty in ("", "   \n\t  "):
        dec = classify_fetch_outcome(current_tier="http", status_code=200, html=empty)
        assert dec.next_tier == "dynamic"
        assert dec.outcome == "escalated"
        assert dec.reason == "js_shell_detected"


async def test_explicit_http_challenge_marks_blocked_and_missing_required_recorded_in_json(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)

    # 1. Explicit http mode encountering Cloudflare challenge -> blocked (not failed)
    j_chal = store.create_job("https://example.com/cf", mode="http")

    async def cf_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "status_code": 403,
            "final_url": url,
            "html": "<html><title>Just a moment...</title><body>cf-turnstile</body></html>",
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", cf_http)
    await runner._execute_job(j_chal)
    assert store.get_job(j_chal["id"])["status"] == "blocked"

    # 2. Final extraction records missing required fields in result.json
    prof = store.create_profile(
        name="req-check",
        description="",
        target_url_pattern="",
        selectors=[{"name": "price", "selector": ".price", "type": "css", "required": True}],
    )
    j_req = store.create_job("https://example.com/no-price", mode="http", profile_id=prof["id"])

    async def ok_no_price(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": "<html><body><h1>Only Title</h1></body></html>", "duration_ms": 5}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", ok_no_price)
    await runner._execute_job(j_req)
    assert store.get_job(j_req["id"])["status"] == "completed"
    result_json = json.loads(artifacts.read_text(j_req["id"], "result.json") or "{}")
    assert result_json["missing_required_fields"] == ["price"]


async def test_runner_loop_offloads_retention_sweep_to_thread(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)

    # Simulate freshly booted host (e.g. ephemeral CI VM with uptime < 86400s).
    real_monotonic = runner_module.time.monotonic
    t0 = real_monotonic()
    monkeypatch.setattr(
        runner_module.time,
        "monotonic",
        lambda: 42.0 + (real_monotonic() - t0),
    )

    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    swept = asyncio.Event()
    sweep_threads: list[int] = []

    def fake_sweep(retention_days: int, protected_job_ids=None) -> int:
        sweep_threads.append(threading.get_ident())
        loop.call_soon_threadsafe(swept.set)
        return 0

    monkeypatch.setattr(artifacts, "sweep_expired", fake_sweep)
    await runner.start()
    try:
        await asyncio.wait_for(swept.wait(), timeout=2.0)
    finally:
        await runner.stop()

    assert sweep_threads
    assert all(tid != loop_thread for tid in sweep_threads)


def test_importing_app_and_worker_modules_has_no_startup_side_effects(tmp_path: Path):
    env = os.environ.copy()
    for name in (
        "SIFTLAB_ADMIN_PASSWORD",
        "SIFTLAB_SESSION_SECRET",
        "INTERNAL_WORKER_TOKEN",
        "SIFTLAB_DATA_DIR",
    ):
        env.pop(name, None)
    env["SIFTLAB_STRICT_SECRETS"] = "true"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])

    proc = subprocess.run(
        [sys.executable, "-c", "import app.main, browser_worker.server"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "data").exists()


async def test_runner_retention_sweep_also_sweeps_expired_jobs(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path, job_retention_days=17)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)

    real_monotonic = runner_module.time.monotonic
    t0 = real_monotonic()
    monkeypatch.setattr(
        runner_module.time,
        "monotonic",
        lambda: 42.0 + (real_monotonic() - t0),
    )

    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    artifact_swept = asyncio.Event()
    store_swept = asyncio.Event()
    artifact_threads: list[int] = []
    store_threads: list[int] = []
    artifact_retention: list[int] = []
    store_retention: list[int] = []

    def fake_artifact_sweep(retention_days: int, protected_job_ids=None) -> int:
        artifact_threads.append(threading.get_ident())
        artifact_retention.append(retention_days)
        loop.call_soon_threadsafe(artifact_swept.set)
        return 0

    def fake_store_sweep(retention_days: int) -> int:
        store_threads.append(threading.get_ident())
        store_retention.append(retention_days)
        loop.call_soon_threadsafe(store_swept.set)
        return 0

    monkeypatch.setattr(artifacts, "sweep_expired", fake_artifact_sweep)
    monkeypatch.setattr(store, "sweep_expired_jobs", fake_store_sweep)

    await runner.start()
    try:
        await asyncio.wait_for(
            asyncio.gather(artifact_swept.wait(), store_swept.wait()),
            timeout=2.0,
        )
    finally:
        await runner.stop()

    assert artifact_threads
    assert all(tid != loop_thread for tid in artifact_threads)
    assert store_threads
    assert all(tid != loop_thread for tid in store_threads)
    assert artifact_retention[0] == settings.artifact_retention_days
    assert store_retention[0] == 17


async def test_runner_retention_sweep_also_sweeps_expired_revoked_sessions(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)

    real_monotonic = runner_module.time.monotonic
    t0 = real_monotonic()
    monkeypatch.setattr(
        runner_module.time,
        "monotonic",
        lambda: 42.0 + (real_monotonic() - t0),
    )

    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    swept = asyncio.Event()
    sweep_threads: list[int] = []

    def fake_session_sweep(now_ts: int | None = None) -> int:
        sweep_threads.append(threading.get_ident())
        loop.call_soon_threadsafe(swept.set)
        return 0

    monkeypatch.setattr(store, "sweep_expired_revoked_sessions", fake_session_sweep)
    await runner.start()
    try:
        await asyncio.wait_for(swept.wait(), timeout=2.0)
    finally:
        await runner.stop()

    assert sweep_threads
    assert all(tid != loop_thread for tid in sweep_threads)


async def test_runner_offloads_sqlite_store_calls_off_event_loop(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path, poll_interval_s=0.01)
    real_store = SqliteJobStore(settings.db_path)
    real_store.initialize()
    profile = real_store.create_profile(
        name="offload-prof",
        description="",
        target_url_pattern="",
        selectors=[{"name": "title", "selector": "h1", "type": "css", "adaptive": True}],
    )
    job = real_store.create_job("https://example.com/offload", mode="http", profile_id=profile["id"])

    recorded: dict[str, list[int]] = {}
    tracked = (
        "reclaim_expired_leases",
        "claim_next_job",
        "get_profile",
        "get_job",
        "record_attempt",
        "save_extraction_records",
        "finish_job",
    )

    class _TrackingStore:
        def __getattr__(self, name: str) -> Any:
            attr = getattr(real_store, name)
            if name not in tracked:
                return attr

            def _wrapped(*args: Any, **kwargs: Any) -> Any:
                recorded.setdefault(name, []).append(threading.get_ident())
                return attr(*args, **kwargs)

            return _wrapped

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "status_code": 200,
            "final_url": url,
            "html": "<html><body><h1>Offloaded Title</h1><p>Full page body text for tier 1.</p></body></html>",
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    loop_thread = threading.get_ident()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    runner = JobRunner(settings, _TrackingStore(), artifacts, _FakeBrowserClient(), proxy_url=None)  # type: ignore[arg-type]

    await runner.start()
    try:
        for _ in range(200):
            cur = real_store.get_job(job["id"])
            if cur and cur["status"] == "completed":
                break
            await asyncio.sleep(0.01)
    finally:
        await runner.stop()

    finished = real_store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    for method in tracked:
        assert method in recorded and recorded[method], f"{method} was not invoked"
        assert all(tid != loop_thread for tid in recorded[method]), (
            f"{method} ran synchronously on the asyncio event loop thread"
        )

