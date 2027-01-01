"""End-to-end FastAPI REST API + HTMX UI smoke tests for SiftLab v0.1.0."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from app.artifacts import FileArtifactStore
from app.auth import generate_api_key, hash_api_key
from app.config import Settings
from app.main import API_KEY_TOUCH_INTERVAL_S, create_app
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
    client.headers["Origin"] = "http://testserver"

    # UI pages render cleanly
    for route in ["/", "/jobs", "/lab", "/profiles", "/settings"]:
        assert client.get(route).status_code == 200

    # SSRF block on API create job
    blocked = client.post("/api/v1/jobs", json={"url": "http://100.64.0.42:8080/", "mode": "auto"})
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
    client.headers["Origin"] = "http://testserver"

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


def test_auth_status_split_401_vs_403(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    # Missing, malformed, and invalid credentials all return 401.
    assert client.get("/api/v1/jobs").status_code == 401
    assert client.get("/api/v1/jobs", headers={"Authorization": "Token nope"}).status_code == 401
    assert client.get("/api/v1/jobs", headers={"Authorization": "Bearer"}).status_code == 401
    assert client.get("/api/v1/jobs", headers={"Authorization": "Bearer sfl_invalid"}).status_code == 401

    # Create keys through the admin UI endpoint.
    assert client.post("/login", data={"password": "test-password"}).status_code in (200, 303)
    client.headers["Origin"] = "http://testserver"
    read_key = client.post(
        "/api/v1/keys", data={"name": "reader", "scopes": ["jobs:read"]}
    ).json()
    revoke_key = client.post(
        "/api/v1/keys", data={"name": "temp", "scopes": ["jobs:read"]}
    ).json()
    assert client.delete(f"/api/v1/keys/{revoke_key['id']}").status_code == 200
    client.cookies.clear()

    # Revoked key is authentication failure -> 401, not 403.
    revoked_headers = {"Authorization": f"Bearer {revoke_key['raw_key']}"}
    assert client.get("/api/v1/jobs", headers=revoked_headers).status_code == 401

    # Valid active key lacking required scope -> 403.
    read_headers = {"Authorization": f"Bearer {read_key['raw_key']}"}
    assert client.get("/api/v1/jobs", headers=read_headers).status_code == 200
    assert (
        client.post("/api/v1/jobs", json={"url": "http://127.0.0.1:9/"}, headers=read_headers).status_code
        == 403
    )


def test_per_key_queue_cap_429_and_admin_exempt(tmp_path: Path):
    cfg = replace(
        _make_settings(tmp_path),
        allow_private_networks=True,
        max_queued_jobs_per_key=2,
    )
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"
    key_resp = client.post(
        "/api/v1/keys", data={"name": "writer", "scopes": ["jobs:write", "jobs:read"]}
    )
    assert key_resp.status_code == 201
    raw_key = key_resp.json()["raw_key"]
    client.cookies.clear()

    headers = {"Authorization": f"Bearer {raw_key}"}
    payload = {"url": "http://127.0.0.1:9/", "mode": "http"}
    assert client.post("/api/v1/jobs", json=payload, headers=headers).status_code == 201
    assert client.post("/api/v1/jobs", json=payload, headers=headers).status_code == 201
    assert client.post("/api/v1/jobs", json=payload, headers=headers).status_code == 429

    # Admin Web UI session is exempt from the per-key cap.
    client.post("/login", data={"password": "test-password"})
    assert client.post("/api/v1/jobs", json=payload).status_code == 201


def test_queue_limit_error_message_is_shared_not_duplicated():
    """AGENTS.md shared-constants rule: one literal for the 429 detail."""
    source = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(
        encoding="utf-8"
    )
    assert source.count("Per-key queued job limit exceeded") == 1, (
        "The queue-limit message must live in one shared constant"
    )


def test_watch_check_respects_per_key_queue_cap(tmp_path: Path):
    """Watch checks must honor the same per-key cap as ordinary job creation."""
    cfg = replace(
        _make_settings(tmp_path),
        allow_private_networks=True,
        max_queued_jobs_per_key=1,
    )
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    client = TestClient(app)

    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"
    watch = store.create_watch(name="cap-watch", url="http://127.0.0.1:9/")
    key_resp = client.post(
        "/api/v1/keys", data={"name": "watcher", "scopes": ["jobs:write", "jobs:read"]}
    )
    assert key_resp.status_code == 201
    raw_key = key_resp.json()["raw_key"]
    client.cookies.clear()

    headers = {"Authorization": f"Bearer {raw_key}"}
    payload = {"url": "http://127.0.0.1:9/", "mode": "http"}
    assert client.post("/api/v1/jobs", json=payload, headers=headers).status_code == 201

    # The key is at its cap; a watch check must not bypass it.
    capped = client.post(f"/api/v1/watches/{watch['id']}/check", headers=headers)
    assert capped.status_code == 429, "Watch check must respect max_queued_jobs_per_key"
    assert capped.json()["detail"] == "Per-key queued job limit exceeded"

    # Admin session stays exempt, matching the jobs endpoint semantics.
    client.post("/login", data={"password": "test-password"})
    assert client.post(f"/api/v1/watches/{watch['id']}/check").status_code == 201


def test_profile_get_and_partial_patch(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    selectors = [
        {"name": "title", "selector": "h1", "type": "css", "adaptive": True, "required": True}
    ]
    created = client.post(
        "/api/v1/profiles",
        json={
            "name": "listing",
            "description": "Initial",
            "target_url_pattern": "example.com",
            "selectors": selectors,
        },
    )
    assert created.status_code == 201
    profile_id = created.json()["id"]

    fetched = client.get(f"/api/v1/profiles/{profile_id}")
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["id"] == profile_id
    assert body["item_selector"] is None
    assert body["item_selector_type"] == "css"
    assert client.get("/api/v1/profiles/prof_missing").status_code == 404

    patched = client.patch(
        f"/api/v1/profiles/{profile_id}",
        json={"item_selector": ".product-card", "item_selector_type": "css"},
    )
    assert patched.status_code == 200
    pbody = patched.json()
    assert pbody["name"] == "listing"
    assert pbody["description"] == "Initial"
    assert pbody["selectors"] == selectors
    assert pbody["item_selector"] == ".product-card"
    assert pbody["item_selector_type"] == "css"

    # Partial update preserves omitted fields; explicit null clears item_selector.
    patched2 = client.patch(
        f"/api/v1/profiles/{profile_id}", json={"description": "Updated"}
    )
    assert patched2.status_code == 200
    assert patched2.json()["description"] == "Updated"
    assert patched2.json()["item_selector"] == ".product-card"
    assert patched2.json()["item_selector_type"] == "css"

    cleared = client.patch(f"/api/v1/profiles/{profile_id}", json={"item_selector": None})
    assert cleared.status_code == 200
    assert cleared.json()["item_selector"] is None

    assert client.patch("/api/v1/profiles/prof_missing", json={"description": "x"}).status_code == 404
    assert client.patch(f"/api/v1/profiles/{profile_id}", json={"name": None}).status_code == 422
    assert (
        client.patch(
            f"/api/v1/profiles/{profile_id}", json={"item_selector_type": "jquery"}
        ).status_code
        == 422
    )

    other = client.post(
        "/api/v1/profiles",
        json={"name": "other", "description": "", "target_url_pattern": "", "selectors": []},
    )
    assert other.status_code == 201
    dup = client.patch(f"/api/v1/profiles/{other.json()['id']}", json={"name": "listing"})
    assert dup.status_code == 409


def test_artifact_utf8_byte_slicing_and_headers(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("http://127.0.0.1:9/", mode="http")
    content = "A😀B"  # 1 + 4 + 1 = 6 UTF-8 bytes
    artifacts.save_text(job["id"], "raw.html", content)

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    full = client.get(f"/api/v1/jobs/{job['id']}/artifacts/html")
    assert full.status_code == 200
    assert full.text == content
    assert full.headers["X-SiftLab-Truncated"] == "false"
    assert full.headers["X-SiftLab-Total-Bytes"] == "6"

    split = client.get(
        f"/api/v1/jobs/{job['id']}/artifacts/html", params={"offset": 0, "max_bytes": 2}
    )
    assert split.status_code == 200
    assert split.text == "A\ufffd"
    assert split.headers["X-SiftLab-Truncated"] == "true"
    assert split.headers["X-SiftLab-Total-Bytes"] == "6"

    emoji = client.get(
        f"/api/v1/jobs/{job['id']}/artifacts/html", params={"offset": 1, "max_bytes": 5}
    )
    assert emoji.status_code == 200
    assert emoji.text == "😀B"
    assert emoji.headers["X-SiftLab-Truncated"] == "false"
    assert emoji.headers["X-SiftLab-Total-Bytes"] == "6"

    negative = client.get(
        f"/api/v1/jobs/{job['id']}/artifacts/html", params={"offset": -1}
    )
    assert negative.status_code in (400, 422)


def test_job_get_includes_ordered_items_and_row0_fields(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    job = store.create_job("http://127.0.0.1:9/list", mode="http")
    records = [
        {"title": {"value": "First", "match_mode": "direct", "similarity": 1.0}},
        {"title": {"value": "Second", "match_mode": "direct", "similarity": 1.0}},
    ]
    store.save_extraction_records(job["id"], None, records)

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get(f"/api/v1/jobs/{job['id']}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["fields"]["title"]["value"] == "First"
    assert [item["row_index"] for item in body["items"]] == [0, 1]
    assert [item["fields"]["title"]["value"] for item in body["items"]] == ["First", "Second"]


def test_lab_test_supports_item_selector_multi_row(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("http://127.0.0.1:9/list", mode="http")
    artifacts.save_text(
        job["id"],
        "raw.html",
        """
        <html><body>
          <div class="card"><h3>Alpha</h3></div>
          <div class="card"><h3>Beta</h3></div>
        </body></html>
        """,
    )

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"
    resp = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job["id"],
            "selectors": [{"name": "title", "selector": "h3", "type": "css"}],
            "item_selector": ".card",
            "item_selector_type": "css",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["item_selector"] == ".card"
    assert body["item_count"] == 2
    assert [item["row_index"] for item in body["items"]] == [0, 1]
    assert [item["fields"]["title"]["value"] for item in body["items"]] == ["Alpha", "Beta"]
    assert body["fields"]["title"]["value"] == "Alpha"


def test_html_job_detail_repeating_and_profile_lab_item_selector_inputs(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)

    single_job = store.create_job("http://127.0.0.1:9/single", mode="http")
    store.save_extraction_results(
        single_job["id"],
        None,
        {"title": {"value": "Single Record Title", "match_mode": "direct", "similarity": 1.0}},
    )
    artifacts.save_text(single_job["id"], "raw.html", "<html><body><h1>Single</h1></body></html>")

    multi_job = store.create_job("http://127.0.0.1:9/multi", mode="http")
    store.save_extraction_records(
        multi_job["id"],
        None,
        [
            {"title": {"value": "First Item", "match_mode": "direct", "similarity": 1.0}},
            {"title": {"value": "Second Item", "match_mode": "direct", "similarity": 1.0}},
        ],
    )
    artifacts.save_text(multi_job["id"], "raw.html", "<html><body><div>Multi</div></body></html>")

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    single_page = client.get(f"/jobs/{single_job['id']}")
    assert single_page.status_code == 200
    assert "Single Record Title" in single_page.text
    assert "Extracted Fields" in single_page.text

    multi_page = client.get(f"/jobs/{multi_job['id']}")
    assert multi_page.status_code == 200
    assert "First Item" in multi_page.text
    assert "Second Item" in multi_page.text

    profiles_page = client.get("/profiles")
    assert profiles_page.status_code == 200
    assert 'name="item_selector"' in profiles_page.text

    lab_page = client.get(f"/lab?job_id={single_job['id']}")
    assert lab_page.status_code == 200
    assert 'name="item_selector"' in lab_page.text


def test_api_create_job_returns_507_when_disk_low(tmp_path: Path, monkeypatch):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    checks: list[int] = []

    def fake_has_free_space(self: FileArtifactStore, min_free_bytes: int) -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("has_free_space must be offloaded with asyncio.to_thread")
        checks.append(min_free_bytes)
        return False

    monkeypatch.setattr(FileArtifactStore, "has_free_space", fake_has_free_space, raising=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    resp = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com/api", "mode": "http"},
    )
    assert resp.status_code == 507
    assert resp.json() == {"detail": "Insufficient free disk space under /data"}
    assert checks == [cfg.min_free_disk_bytes]
    assert SqliteJobStore(cfg.db_path).list_jobs(limit=10) == []


def test_ui_create_job_returns_507_html_when_disk_low(tmp_path: Path, monkeypatch):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    checks: list[int] = []

    def fake_has_free_space(self: FileArtifactStore, min_free_bytes: int) -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("has_free_space must be offloaded with asyncio.to_thread")
        checks.append(min_free_bytes)
        return False

    monkeypatch.setattr(FileArtifactStore, "has_free_space", fake_has_free_space, raising=False)
    client = TestClient(app)
    login = client.post(
        "/login",
        data={"password": "test-password"},
        follow_redirects=False,
    )
    assert login.status_code == 303
    client.headers["Origin"] = "http://testserver"

    resp = client.post(
        "/ui/jobs",
        data={"url": "https://example.com/ui", "mode": "http"},
    )
    assert resp.status_code == 507
    assert resp.headers["content-type"].startswith("text/html")
    assert "Insufficient free disk space under /data" in resp.text
    assert checks == [cfg.min_free_disk_bytes]
    assert SqliteJobStore(cfg.db_path).list_jobs(limit=10) == []


def test_stats_endpoint_requires_auth_and_returns_telemetry_disk_and_proxy(tmp_path: Path, monkeypatch):
    cfg = replace(_make_settings(tmp_path), min_free_disk_bytes=250)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    assert client.get("/api/v1/stats").status_code == 401
    assert client.get(
        "/api/v1/stats", headers={"Authorization": "Bearer sfl_invalid"}
    ).status_code == 401
    assert client.get(
        "/api/v1/stats", headers={"Authorization": "Token nope"}
    ).status_code == 401

    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"
    key_resp = client.post(
        "/api/v1/keys", data={"name": "stats-reader", "scopes": ["jobs:read"]}
    )
    assert key_resp.status_code == 201
    key = key_resp.json()
    raw_key = key["raw_key"]
    client.cookies.clear()

    store = SqliteJobStore(cfg.db_path)
    job = store.create_job("https://example.com/stats", created_by_key_id=key["id"])
    store.save_extraction_records(
        job["id"],
        None,
        [
            {
                "title": {"value": "X", "match_mode": "adaptive_relocated", "similarity": 0.85},
                "price": {"value": None, "match_mode": "missing", "similarity": 0.0},
            }
        ],
    )

    disk_calls: list[int] = []
    disk_state = {
        "used_bytes": 100,
        "free_bytes": 200,
        "total_bytes": 300,
    }

    def fake_disk_usage(self: FileArtifactStore) -> dict[str, int]:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("disk_usage must be offloaded with asyncio.to_thread")
        disk_calls.append(1)
        return dict(disk_state)

    monkeypatch.setattr(FileArtifactStore, "disk_usage", fake_disk_usage, raising=False)

    gate_calls: list[int] = []
    original_gate_telemetry = SqliteJobStore.gate_telemetry

    def checked_gate_telemetry(self: SqliteJobStore, days: int = 7):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("gate_telemetry must be offloaded with asyncio.to_thread")
        gate_calls.append(days)
        return original_gate_telemetry(self, days)

    monkeypatch.setattr(
        SqliteJobStore, "gate_telemetry", checked_gate_telemetry, raising=False
    )

    headers = {"Authorization": f"Bearer {raw_key}"}
    resp = client.get("/api/v1/stats", headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert disk_calls == [1]
    assert gate_calls == [7]
    assert body["window_days"] == 7
    assert body["total_jobs"] == 1
    assert body["by_status"] == {"queued": 1}
    assert body["by_tier"] == {"none": 1}
    assert body["by_client"] == {"stats-reader": 1}
    assert body["repeated_urls"] == 0
    assert body["same_domain_burst_days"] == []
    assert body["adaptive_relocations_total"] == 1
    assert body["adaptive_missing_total"] == 1
    assert body["disk"] == disk_state
    assert body["disk_low"] is True
    assert body["ssrf_proxy"]["active_connections"] == 0
    assert body["ssrf_proxy"]["max_connections"] == cfg.ssrf_proxy_max_connections
    assert body["ssrf_proxy"]["rejected_429"] == 0
    assert body["ssrf_proxy"]["rejected_431"] == 0

    # Threshold is evaluated against the live disk_usage payload, not hard-coded.
    disk_state["free_bytes"] = 500
    resp_ok = client.get("/api/v1/stats", headers=headers)
    assert resp_ok.status_code == 200
    assert resp_ok.json()["disk_low"] is False
    assert gate_calls == [7, 7]

    # No raw key, key hash/prefix, or server secrets may appear in the JSON.
    key_record = store.lookup_api_key(hash_api_key(raw_key))
    assert key_record is not None
    raw_json = json.dumps([body, resp_ok.json()])
    assert raw_key not in raw_json
    assert key_record["key_hash"] not in raw_json
    assert key_record["key_prefix"] not in raw_json
    assert "key_hash" not in raw_json
    assert "test-password" not in raw_json
    assert "test-secret-key" not in raw_json
    assert "test-worker-token" not in raw_json


def test_api_key_touch_is_debounced_and_offloaded(tmp_path: Path, monkeypatch):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    raw_key, prefix, key_hash = generate_api_key()
    key = store.create_api_key("rapid-reader", prefix, key_hash, ["jobs:read"])

    def _assert_off_loop(method_name: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError(f"{method_name} must be offloaded with asyncio.to_thread")

    lookup_calls: list[str] = []
    real_lookup = SqliteJobStore.lookup_api_key

    def checked_lookup(self: SqliteJobStore, key_hash_arg: str):
        _assert_off_loop("lookup_api_key")
        lookup_calls.append(key_hash_arg)
        return real_lookup(self, key_hash_arg)

    touch_calls: list[str] = []
    real_touch = SqliteJobStore.touch_api_key

    def checked_touch(self: SqliteJobStore, key_id: str) -> None:
        _assert_off_loop("touch_api_key")
        touch_calls.append(key_id)
        real_touch(self, key_id)

    list_calls: list[tuple[int, str | None]] = []
    real_list = SqliteJobStore.list_jobs

    def checked_list(self: SqliteJobStore, limit: int = 50, status: str | None = None):
        _assert_off_loop("list_jobs")
        list_calls.append((limit, status))
        return real_list(self, limit=limit, status=status)

    monkeypatch.setattr(SqliteJobStore, "lookup_api_key", checked_lookup)
    monkeypatch.setattr(SqliteJobStore, "touch_api_key", checked_touch)
    monkeypatch.setattr(SqliteJobStore, "list_jobs", checked_list)

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {raw_key}"}
    for _ in range(5):
        resp = client.get("/api/v1/jobs", headers=headers)
        assert resp.status_code == 200

    assert API_KEY_TOUCH_INTERVAL_S == 60.0
    assert len(lookup_calls) == 5
    assert touch_calls == [key["id"]]
    assert len(list_calls) == 5


def test_delete_profile_removes_adaptive_fingerprint_file(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    created = client.post(
        "/api/v1/profiles",
        json={"name": "ephemeral-prof", "selectors": [{"name": "title", "selector": "h1"}]},
    )
    assert created.status_code == 201
    profile_id = created.json()["id"]

    fp_path = cfg.adaptive_dir / f"{profile_id}.json"
    fp_path.write_text(json.dumps({"title": {"tag": "h1"}}), encoding="utf-8")
    assert fp_path.is_file()

    deleted = client.delete(f"/api/v1/profiles/{profile_id}")
    assert deleted.status_code == 200
    assert not fp_path.exists()


def test_profile_and_lab_api_accept_valid_attr_and_reject_invalid_attr(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/attr-api", mode="http")
    artifacts.save_text(job["id"], "raw.html", '<html><body><a class="p" href="/ok">Go</a></body></html>')

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    created = client.post(
        "/api/v1/profiles",
        json={
            "name": "attr-prof",
            "selectors": [
                {"name": "link", "selector": "a.p", "type": "css", "attr": " href "},
                {"name": "text", "selector": "a.p", "type": "css"},
            ],
        },
    )
    assert created.status_code == 201
    prof = created.json()
    assert prof["selectors"][0]["attr"] == "href"
    assert "attr" not in prof["selectors"][1]

    patched = client.patch(
        f"/api/v1/profiles/{prof['id']}",
        json={
            "selectors": [
                {"name": "link", "selector": "a.p", "type": "css", "attr": "data-href"},
                {"name": "text", "selector": "a.p", "type": "css"},
            ]
        },
    )
    assert patched.status_code == 200
    assert patched.json()["selectors"][0]["attr"] == "data-href"
    assert "attr" not in patched.json()["selectors"][1]

    lab_ok = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job["id"],
            "selectors": [{"name": "link", "selector": "a.p", "type": "css", "attr": "href"}],
        },
    )
    assert lab_ok.status_code == 200
    assert lab_ok.json()["fields"]["link"]["value"] == "/ok"

    bad_prof = client.post(
        "/api/v1/profiles",
        json={
            "name": "bad-attr",
            "selectors": [{"name": "x", "selector": "a.p", "attr": "href onclick=bad"}],
        },
    )
    assert bad_prof.status_code == 422

    bad_lab = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job["id"],
            "selectors": [{"name": "x", "selector": "a.p", "attr": "bad attr"}],
        },
    )
    assert bad_lab.status_code == 422


def test_lab_test_returns_embedded_metadata(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/meta-lab", mode="http")
    artifacts.save_text(
        job["id"],
        "raw.html",
        (
            "<html><head>"
            '<meta property="og:title" content="Lab Meta Title" />'
            '<script type="application/ld+json">{"@type":"Product","sku":"SKU-1"}</script>'
            "</head><body><h1>Heading</h1></body></html>"
        ),
    )

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"
    resp = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job["id"],
            "selectors": [{"name": "title", "selector": "h1", "type": "css"}],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["fields"]["title"]["value"] == "Heading"
    assert body["metadata"]["open_graph"] == {"og:title": "Lab Meta Title"}
    assert body["metadata"]["json_ld"] == [{"@type": "Product", "sku": "SKU-1"}]


def test_ui_create_job_persists_wait_for_selector(tmp_path: Path, monkeypatch):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)

    async def fake_validate(url: str, allow_private: bool = False, **kwargs):
        return None

    monkeypatch.setattr("app.main.async_validate_and_pin_host", fake_validate)

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    jobs_page = client.get("/jobs")
    assert jobs_page.status_code == 200
    assert 'name="wait_for_selector"' in jobs_page.text

    resp = client.post(
        "/ui/jobs",
        data={
            "url": "https://example.com/dynamic-price",
            "mode": "dynamic",
            "profile_id": "",
            "wait_for_selector": " .product-price ",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    store = SqliteJobStore(cfg.db_path)
    jobs = store.list_jobs(limit=5)
    assert len(jobs) == 1
    assert jobs[0]["wait_for_selector"] == ".product-price"

    detail = client.get(f"/jobs/{jobs[0]['id']}")
    assert detail.status_code == 200
    assert 'name="wait_for_selector"' in detail.text
    assert 'value=".product-price"' in detail.text

    rerun = client.post(
        "/ui/jobs",
        data={
            "url": "https://example.com/dynamic-price",
            "mode": "dynamic",
            "profile_id": "",
            "wait_for_selector": ".product-price",
        },
        follow_redirects=False,
    )
    assert rerun.status_code == 303
    rerun_jobs = store.list_jobs(limit=5)
    assert len(rerun_jobs) == 2
    assert rerun_jobs[0]["wait_for_selector"] == ".product-price"




