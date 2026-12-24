"""End-to-end FastAPI REST API + HTMX UI smoke tests for SiftLab v0.1.0."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.artifacts import FileArtifactStore
from app.auth import generate_api_key
from app.config import Settings
from app.main import create_app
from app.store import SqliteJobStore


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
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


def test_health_and_auth_guards(tmp_path: Path):
    app = create_app(_make_settings(tmp_path), start_background=False)
    client = TestClient(app)

    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert h.json()["allow_private_networks"] is False

    # Unauthenticated API call rejected
    assert client.get("/api/v1/jobs").status_code == 401
    # Unauthenticated UI redirects to /login
    assert client.get("/", follow_redirects=False).status_code == 303


def test_admin_login_ui_and_scoped_api_keys(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    # Wrong password rejected
    bad = client.post("/login", data={"password": "wrong"})
    assert bad.status_code == 401

    # Valid admin login sets session cookie
    ok = client.post("/login", data={"password": "test-password"}, follow_redirects=False)
    assert ok.status_code == 303
    assert "siftlab_session" in client.cookies

    # UI pages render cleanly
    for route in ["/", "/jobs", "/lab", "/profiles", "/settings"]:
        assert client.get(route).status_code == 200

    # SSRF block on API create job
    blocked = client.post("/api/v1/jobs", json={"url": "http://100.118.141.33:4096/", "mode": "auto"})
    assert blocked.status_code == 400
    assert "SSRF blocked" in blocked.json()["detail"]

    # Create read-only API key via admin UI endpoint
    key_resp = client.post("/api/v1/keys", data={"name": "reader", "scopes": ["jobs:read"]})
    assert key_resp.status_code == 201
    raw_key = key_resp.json()["raw_key"]
    assert raw_key.startswith("sfl_")

    # Clear admin cookie and test Bearer scope enforcement
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {raw_key}"}
    assert client.get("/api/v1/jobs", headers=headers).status_code == 200
    assert client.post("/api/v1/jobs", json={"url": "https://example.com"}, headers=headers).status_code == 403


def test_selector_lab_snapshot_reparse_and_artifacts(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)

    job = store.create_job("https://example.com/item", mode="http")
    artifacts.save_text(
        job["id"],
        "raw.html",
        "<html><body><h1 class='title'>SiftLab Test</h1><p>Works cleanly.</p></body></html>",
    )

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    resp = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job["id"],
            "selectors": [{"name": "title", "selector": "h1.title", "type": "css", "adaptive": True}],
            "auto_save": True,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["fields"]["title"]["value"] == "SiftLab Test"
    assert resp.json()["fields"]["title"]["match_mode"] == "direct"

    html_art = client.get(f"/api/v1/jobs/{job['id']}/artifacts/html")
    assert html_art.status_code == 200
    assert "SiftLab Test" in html_art.text
