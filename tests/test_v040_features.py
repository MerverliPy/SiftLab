"""Tests for UI polish and v0.4.0 feature additions."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.artifacts import FileArtifactStore
from app.auth import generate_api_key
from app.config import Settings
from app.main import create_app
from app.store import SqliteJobStore, compute_extraction_diff, match_profile_by_url
from mcp_server.server import SiftLabMcpServer


def _make_settings(tmp_path: Path, **overrides) -> Settings:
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
        allow_private_networks=True,
        ssrf_proxy_port=0,
        artifact_retention_days=30,
        lease_duration_s=90,
        poll_interval_s=0.2,
        process_pool_workers=1,
        max_queued_jobs_per_key=10,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _login(client: TestClient) -> None:
    r = client.post("/login", data={"password": "test-password"}, follow_redirects=False)
    assert r.status_code == 303
    client.headers["Origin"] = "http://testserver"


def _make_api_key(store: SqliteJobStore, name: str, scopes: list[str]) -> str:
    raw, prefix, key_hash = generate_api_key()
    store.create_api_key(name=name, key_prefix=prefix, key_hash=key_hash, scopes=scopes)
    return raw


def test_job_detail_renders_embedded_metadata(tmp_path: Path):
    settings = _make_settings(tmp_path)
    app = create_app(settings, start_background=False)
    store = SqliteJobStore(settings.db_path)
    artifacts = FileArtifactStore(settings.artifacts_dir)
    job = store.create_job(url="https://example.com/product", mode="http")
    store.finish_job(job["id"], status="completed", tier_used="http", http_status=200)
    artifacts.save_text(
        job["id"],
        "result.json",
        json.dumps(
            {
                "job_id": job["id"],
                "metadata": {
                    "canonical_url": "https://example.com/canonical",
                    "open_graph": {"og:title": "Widget Pro"},
                    "json_ld": [{"@type": "Product", "name": "Widget Pro"}],
                    "truncated": True,
                },
            }
        ),
    )

    client = TestClient(app)
    _login(client)
    resp = client.get(f"/jobs/{job['id']}")
    assert resp.status_code == 200
    assert 'id="embedded-metadata"' in resp.text
    assert "https://example.com/canonical" in resp.text
    assert "og:title" in resp.text
    assert "Widget Pro" in resp.text
    assert "truncated" in resp.text


def test_lab_renders_structured_selector_editor(tmp_path: Path):
    settings = _make_settings(tmp_path)
    app = create_app(settings, start_background=False)
    store = SqliteJobStore(settings.db_path)
    job = store.create_job(url="https://example.com/page", mode="http")
    store.finish_job(job["id"], status="completed", tier_used="http", http_status=200)

    client = TestClient(app)
    _login(client)
    resp = client.get(f"/lab?job_id={job['id']}")
    assert resp.status_code == 200
    assert 'id="lab-selector-rows"' in resp.text
    assert 'id="lab-add-row-btn"' in resp.text
    assert "syncJsonFromRows" in resp.text
    assert "syncRowsFromJson" in resp.text


def test_jobs_search_filter_and_pagination(tmp_path: Path):
    settings = _make_settings(tmp_path)
    app = create_app(settings, start_background=False)
    store = SqliteJobStore(settings.db_path)
    j1 = store.create_job(url="https://alpha.example.com/one", mode="http")
    store.finish_job(j1["id"], status="completed", tier_used="http", http_status=200)
    j2 = store.create_job(url="https://beta.example.com/two", mode="http")
    store.finish_job(j2["id"], status="failed", tier_used="http", http_status=500, error_summary="boom")
    j3 = store.create_job(url="https://alpha.example.com/three", mode="http")
    store.finish_job(j3["id"], status="completed", tier_used="http", http_status=200)

    client = TestClient(app)
    _login(client)
    # API search & offset
    res = client.get("/api/v1/jobs?search=alpha.example.com&limit=1&offset=0")
    assert res.status_code == 200
    assert len(res.json()) == 1
    assert "alpha.example.com" in res.json()[0]["url"]

    res_bad = client.get("/api/v1/jobs?offset=-1")
    assert res_bad.status_code == 400

    res_err = client.get("/api/v1/jobs?search=boom")
    assert res_err.status_code == 200
    assert len(res_err.json()) == 1
    assert res_err.json()[0]["id"] == j2["id"]

    # UI filter & search
    ui = client.get("/jobs?status=failed&search=beta")
    assert ui.status_code == 200
    assert "beta.example.com/two" in ui.text
    assert "alpha.example.com/one" not in ui.text


def test_match_profile_by_url_precedence():
    profiles = [
        {"id": "p_short", "target_url_pattern": "https://shop.example.com/*"},
        {"id": "p_long", "target_url_pattern": "https://shop.example.com/items/*"},
        {"id": "p_exact", "target_url_pattern": "https://shop.example.com/items/special"},
        {"id": "p_empty", "target_url_pattern": ""},
    ]
    assert match_profile_by_url("https://shop.example.com/items/special", profiles)["id"] == "p_exact"
    assert match_profile_by_url("https://shop.example.com/items/123", profiles)["id"] == "p_long"
    assert match_profile_by_url("https://shop.example.com/about", profiles)["id"] == "p_short"
    assert match_profile_by_url("https://other.example.com/", profiles) is None


def test_max_age_s_cache_isolation_and_profile_invalidation(tmp_path: Path):
    settings = _make_settings(tmp_path)
    app = create_app(settings, start_background=False)
    store = SqliteJobStore(settings.db_path)
    key_a = _make_api_key(store, "agent-a", ["jobs:read", "jobs:write", "profiles:write"])
    key_b = _make_api_key(store, "agent-b", ["jobs:read", "jobs:write"])
    headers_a = {"Authorization": f"Bearer {key_a}"}
    headers_b = {"Authorization": f"Bearer {key_b}"}

    client = TestClient(app)
    created = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com/cached", "mode": "http"},
        headers=headers_a,
    )
    assert created.status_code == 201
    job_id = created.json()["id"]
    store.finish_job(job_id, status="completed", tier_used="http", http_status=200)

    # Same key gets cache hit
    hit = client.post(
        "/api/v1/jobs",
        json={"url": "https://EXAMPLE.COM/cached", "mode": "http", "max_age_s": 300},
        headers=headers_a,
    )
    assert hit.status_code == 200
    assert hit.headers.get("X-SiftLab-Cache") == "hit"
    assert hit.json()["id"] == job_id
    assert hit.json()["cache_hit"] is True

    # Different key is isolated (creates a new job)
    miss = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com/cached", "mode": "http", "max_age_s": 300},
        headers=headers_b,
    )
    assert miss.status_code == 201
    assert miss.json()["id"] != job_id

    # Profile auto-routing + creation
    prof = client.post(
        "/api/v1/profiles",
        json={
            "name": "auto-demo",
            "target_url_pattern": "https://example.com/auto/*",
            "selectors": [{"name": "title", "selector": "h1", "type": "css"}],
        },
        headers=headers_a,
    )
    assert prof.status_code == 201
    auto_job = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com/auto/item-1", "mode": "http", "profile_id": "auto"},
        headers=headers_a,
    )
    assert auto_job.status_code == 201
    assert auto_job.json()["profile_id"] == prof.json()["id"]


def test_batch_jobs_endpoint_and_parent_filter(tmp_path: Path):
    settings = _make_settings(tmp_path, allow_private_networks=False)
    app = create_app(settings, start_background=False)
    store = SqliteJobStore(settings.db_path)
    key = _make_api_key(store, "batcher", ["jobs:read", "jobs:write"])
    headers = {"Authorization": f"Bearer {key}"}
    client = TestClient(app)

    # SSRF check rejects entire batch before inserting any row
    bad = client.post(
        "/api/v1/jobs/batch",
        json={"urls": ["https://example.com/ok", "http://127.0.0.1/secret"], "mode": "http"},
        headers=headers,
    )
    assert bad.status_code == 400
    assert store.count_jobs() == 0

    # Valid batch creates linked child jobs
    ok = client.post(
        "/api/v1/jobs/batch",
        json={"urls": ["https://example.com/a", "https://example.com/b"], "mode": "http"},
        headers=headers,
    )
    assert ok.status_code == 201
    body = ok.json()
    assert body["count"] == 2
    parent_id = body["parent_job_id"]
    children = client.get(f"/api/v1/jobs?parent_job_id={parent_id}", headers=headers)
    assert children.status_code == 200
    assert len(children.json()) == 2


def test_watches_diff_retention_pinning_and_atom_feed(tmp_path: Path):
    assert compute_extraction_diff(
        {"price": {"value": "$10"}, "old": {"value": "x"}},
        {"price": {"value": "$12"}, "new": {"value": "y"}},
    ) == [
        {"field": "new", "kind": "added", "before": None, "after": "y"},
        {"field": "old", "kind": "removed", "before": "x", "after": None},
        {"field": "price", "kind": "changed", "before": "$10", "after": "$12"},
    ]

    settings = _make_settings(tmp_path)
    app = create_app(settings, start_background=False)
    store = SqliteJobStore(settings.db_path)
    client = TestClient(app)
    _login(client)

    w = client.post(
        "/api/v1/watches",
        json={"name": "Price Watch", "url": "https://example.com/item", "mode": "http"},
    )
    assert w.status_code == 201
    watch_id = w.json()["id"]

    j1 = store.create_job(url="https://example.com/item", mode="http")
    store.save_extraction_records(j1["id"], None, [{"price": {"value": "$10", "match_mode": "direct", "similarity": 1.0}}])
    store.finish_job(j1["id"], status="completed", tier_used="http", http_status=200)

    d1 = client.post(f"/api/v1/watches/{watch_id}/diff", json={"current_job_id": j1["id"]})
    assert d1.status_code == 200
    assert d1.json()["baseline_set"] is True

    # Baseline job is protected from DB retention pruning
    assert store.sweep_expired_jobs(retention_days=1, now_iso="2099-01-01T00:00:00+00:00") == 0

    j2 = store.create_job(url="https://example.com/item", mode="http")
    store.save_extraction_records(j2["id"], None, [{"price": {"value": "$15", "match_mode": "direct", "similarity": 1.0}}])
    store.finish_job(j2["id"], status="completed", tier_used="http", http_status=200)

    d2 = client.post(f"/api/v1/watches/{watch_id}/diff", json={"current_job_id": j2["id"]})
    assert d2.status_code == 200
    assert d2.json()["changed"] is True
    assert d2.json()["diff"][0]["after"] == "$15"

    # Changes UI & Atom feed
    page = client.get("/changes")
    assert page.status_code == 200
    assert "Price Watch" in page.text
    assert "$15" in page.text

    feed = client.get("/api/v1/changes/feed.atom")
    assert feed.status_code == 200
    assert "application/atom+xml" in feed.headers["content-type"]
    assert "Price Watch" in feed.text


def test_mcp_scrape_forwards_max_age_s():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(201, json={"id": "job_1", "status": "queued"})
        if request.method == "GET" and request.url.path == "/api/v1/jobs/job_1":
            return httpx.Response(200, json={"id": "job_1", "url": "https://example.com", "mode": "auto", "status": "completed"})
        if request.method == "GET" and request.url.path == "/api/v1/jobs/job_1/artifacts/markdown":
            return httpx.Response(200, text="# hi", headers={"X-SiftLab-Truncated": "false", "X-SiftLab-Total-Bytes": "4"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with httpx.Client(base_url="http://test", transport=transport) as client:
        srv = SiftLabMcpServer(client)
        resp = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "siftlab_scrape",
                    "arguments": {"url": "https://example.com", "max_age_s": 120},
                },
            }
        )
    assert resp is not None and not resp["result"]["isError"]
    assert captured["body"]["max_age_s"] == 120
