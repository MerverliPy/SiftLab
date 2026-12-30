"""TDD tests for security hardening, validation, and SSRF port controls."""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.artifacts import FileArtifactStore
from app.config import Settings
from app.main import (
    LOGIN_RATE_LIMIT_MAX_BUCKETS,
    LOGIN_RATE_LIMIT_MAX_FAILURES,
    create_app,
)
from app.parser import extract_fields, extract_records, render_csv
from app.ssrf_proxy import SSRFBlockedError, validate_and_pin_host
from app.store import SqliteJobStore
from browser_worker.server import create_worker_app


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    base = Settings(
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
    return replace(base, **overrides) if overrides else base


def test_html_artifact_served_safely_as_sandboxed_attachment(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/xss", mode="http")
    artifacts.save_text(job["id"], "raw.html", "<script>alert(1)</script>")

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    resp = client.get(f"/api/v1/jobs/{job['id']}/artifacts/html")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert "attachment" in resp.headers.get("content-disposition", "").lower()
    assert "sandbox" in resp.headers.get("content-security-policy", "").lower()
    assert resp.headers.get("x-content-type-options", "").lower() == "nosniff"
    assert resp.text == "<script>alert(1)</script>"


@pytest.mark.parametrize("bad_key", ["../escape", "..\\escape", "a/b", "a\\b", ".hidden", "..", ""])
def test_parser_rejects_profile_key_path_traversal(tmp_path: Path, bad_key: str):
    adaptive_dir = tmp_path / "adaptive"
    html = "<html><body><h1>Hello</h1></body></html>"
    selectors = [{"name": "title", "selector": "h1", "type": "css", "adaptive": True}]

    with pytest.raises(ValueError, match="profile_key"):
        extract_fields(html, selectors, profile_key=bad_key, adaptive_dir=adaptive_dir, auto_save=True)

    with pytest.raises(ValueError, match="profile_key"):
        extract_records(
            html,
            selectors,
            item_selector="body",
            profile_key=bad_key,
            adaptive_dir=adaptive_dir,
            auto_save=True,
        )

    assert not (tmp_path / "escape.json").exists()


def test_lab_test_api_rejects_path_traversal_profile_key(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/page", mode="http")
    artifacts.save_text(job["id"], "raw.html", "<html><body><h1>Hello</h1></body></html>")

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    resp = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job["id"],
            "selectors": [{"name": "title", "selector": "h1", "type": "css"}],
            "profile_key": "../escaped",
            "auto_save": True,
        },
    )
    assert resp.status_code in (400, 422)
    assert not (tmp_path / "escaped.json").exists()


def test_ui_create_job_escapes_ssrf_error_and_validates_mode(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    xss_resp = client.post(
        "/ui/jobs",
        data={"url": "http://<svg/onload=alert(1)>", "mode": "http"},
    )
    assert xss_resp.status_code == 400
    assert "<svg" not in xss_resp.text
    assert "&lt;svg" in xss_resp.text

    bad_mode = client.post(
        "/ui/jobs",
        data={"url": "https://example.com", "mode": "bogus"},
    )
    assert bad_mode.status_code == 400
    assert SqliteJobStore(cfg.db_path).list_jobs(limit=10) == []


def test_lab_page_json_encodes_job_url_in_script(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    job = store.create_job("https://example.com/a'b\\", mode="http")

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get(f"/lab?job_id={job['id']}")
    assert resp.status_code == 200
    # Must be JSON-encoded inside <script>, never raw single-quoted string ending in backslash
    assert "target_url_pattern: 'https://example.com/a" not in resp.text
    assert 'target_url_pattern: "https://example.com/a\\u0027b\\\\"' in resp.text


def test_api_list_jobs_rejects_non_positive_limit(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    assert client.get("/api/v1/jobs", params={"limit": -1}).status_code == 400
    assert client.get("/api/v1/jobs", params={"limit": 0}).status_code == 400
    assert client.get("/api/v1/jobs", params={"limit": 500}).status_code == 200


def test_api_and_ui_reject_nonexistent_profile_id(tmp_path: Path):
    cfg = _make_settings(tmp_path, allow_private_networks=True)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    api_resp = client.post(
        "/api/v1/jobs",
        json={"url": "http://127.0.0.1:9/", "mode": "http", "profile_id": "prof_does_not_exist"},
    )
    assert api_resp.status_code == 404

    ui_resp = client.post(
        "/ui/jobs",
        data={"url": "http://127.0.0.1:9/", "mode": "http", "profile_id": "prof_does_not_exist"},
    )
    assert ui_resp.status_code == 404
    assert SqliteJobStore(cfg.db_path).list_jobs(limit=10) == []


def test_create_profile_only_maps_integrity_error_to_409(tmp_path: Path, monkeypatch):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app, raise_server_exceptions=False)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    ok = client.post("/api/v1/profiles", json={"name": "dup-test", "selectors": []})
    assert ok.status_code == 201
    dup = client.post("/api/v1/profiles", json={"name": "dup-test", "selectors": []})
    assert dup.status_code == 409

    def boom(*args, **kwargs):
        raise RuntimeError("unexpected db failure")

    monkeypatch.setattr(SqliteJobStore, "create_profile", boom)
    err = client.post("/api/v1/profiles", json={"name": "other", "selectors": []})
    assert err.status_code == 500


def test_settings_rejects_placeholder_and_strict_dev_secrets(monkeypatch):
    monkeypatch.setenv("SIFTLAB_ADMIN_PASSWORD", "change-me-strong-password")
    monkeypatch.setenv("SIFTLAB_SESSION_SECRET", "real-random-secret-value-123456")
    monkeypatch.setenv("INTERNAL_WORKER_TOKEN", "real-random-token-value-123456")
    with pytest.raises(ValueError, match="SIFTLAB_ADMIN_PASSWORD"):
        Settings.from_env()

    monkeypatch.delenv("SIFTLAB_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("SIFTLAB_SESSION_SECRET", raising=False)
    monkeypatch.delenv("INTERNAL_WORKER_TOKEN", raising=False)
    monkeypatch.setenv("SIFTLAB_STRICT_SECRETS", "true")
    with pytest.raises(ValueError, match="SIFTLAB_ADMIN_PASSWORD"):
        Settings.from_env()

    monkeypatch.setenv("INTERNAL_WORKER_TOKEN", "change-me-run-openssl-rand-hex-32")
    with pytest.raises(ValueError, match="INTERNAL_WORKER_TOKEN"):
        create_worker_app()


def test_login_sets_secure_cookie_over_https_and_rate_limits_failures(tmp_path: Path):
    cfg = _make_settings(tmp_path, trusted_proxies=("testclient",))
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    ok = client.post(
        "/login",
        data={"password": "test-password"},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    set_cookie = ok.headers.get("set-cookie", "").lower()
    assert "secure" in set_cookie

    client.cookies.clear()
    statuses = []
    for _ in range(12):
        r = client.post("/login", data={"password": "wrong"})
        statuses.append(r.status_code)
    assert 429 in statuses


def test_untrusted_peer_cannot_spoof_forwarded_headers(tmp_path: Path):
    cfg = _make_settings(tmp_path, trusted_proxies=(), cookie_secure=False)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    proto_resp = client.post(
        "/login",
        data={"password": "test-password"},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    assert proto_resp.status_code == 303
    assert "secure" not in proto_resp.headers.get("set-cookie", "").lower()

    spoofed_csrf = client.post(
        "/api/v1/keys",
        data={"name": "evil", "scopes": ["jobs:read"]},
        headers={
            "X-Forwarded-Host": "evil.example",
            "Origin": "https://evil.example",
        },
    )
    assert spoofed_csrf.status_code == 403

    client.cookies.clear()
    for idx in range(LOGIN_RATE_LIMIT_MAX_FAILURES):
        resp = client.post(
            "/login",
            data={"password": "wrong"},
            headers={"X-Forwarded-For": f"203.0.113.{idx + 1}"},
        )
        assert resp.status_code == 401
    blocked = client.post(
        "/login",
        data={"password": "test-password"},
        headers={"X-Forwarded-For": "198.51.100.1"},
    )
    assert blocked.status_code == 429


def test_trusted_proxy_honors_forwarded_headers(tmp_path: Path):
    cfg = _make_settings(
        tmp_path,
        trusted_proxies=("127.0.0.1", "::1", "testclient"),
        cookie_secure=False,
    )
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    ok = client.post(
        "/login",
        data={"password": "test-password"},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert "secure" in ok.headers.get("set-cookie", "").lower()

    loopback = TestClient(app, client=("127.0.0.1", 50000))
    loopback_ok = loopback.post(
        "/login",
        data={"password": "test-password"},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    assert loopback_ok.status_code == 303
    assert "secure" in loopback_ok.headers.get("set-cookie", "").lower()

    client.cookies.clear()
    for _ in range(LOGIN_RATE_LIMIT_MAX_FAILURES):
        resp = client.post(
            "/login",
            data={"password": "wrong"},
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        assert resp.status_code == 401
    blocked_a = client.post(
        "/login",
        data={"password": "wrong"},
        headers={"X-Forwarded-For": "203.0.113.10"},
    )
    assert blocked_a.status_code == 429
    other_b = client.post(
        "/login",
        data={"password": "wrong"},
        headers={"X-Forwarded-For": "203.0.113.20"},
    )
    assert other_b.status_code == 401


def test_login_failure_buckets_are_pruned_and_bounded(tmp_path: Path):
    cfg = _make_settings(tmp_path, trusted_proxies=("testclient",))
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    last_ip = ""
    for idx in range(LOGIN_RATE_LIMIT_MAX_BUCKETS + 25):
        last_ip = f"10.{idx // 256}.{idx % 256}.1"
        resp = client.post(
            "/login",
            data={"password": "wrong"},
            headers={"X-Forwarded-For": last_ip},
        )
        assert resp.status_code == 401

    buckets = app.state.login_failures
    assert len(buckets) <= LOGIN_RATE_LIMIT_MAX_BUCKETS
    assert last_ip in buckets


def test_trusted_proxies_csv_setting_defaults_and_empty(monkeypatch):
    monkeypatch.delenv("SIFTLAB_TRUSTED_PROXIES", raising=False)
    assert Settings.from_env().trusted_proxies == ("127.0.0.1", "::1")

    monkeypatch.setenv("SIFTLAB_TRUSTED_PROXIES", " 127.0.0.1,10.0.0.0/8 ,, ::1 ")
    assert Settings.from_env().trusted_proxies == ("127.0.0.1", "10.0.0.0/8", "::1")

    monkeypatch.setenv("SIFTLAB_TRUSTED_PROXIES", "")
    assert Settings.from_env().trusted_proxies == ()


def test_csrf_origin_check_blocks_cross_origin_cookie_post_allows_same_origin_and_bearer(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    # Cross-origin cookie-authenticated POST is rejected
    cross = client.post(
        "/api/v1/keys",
        data={"name": "evil", "scopes": ["jobs:read"]},
        headers={"Origin": "https://evil.example"},
    )
    assert cross.status_code == 403

    # Same-origin cookie-authenticated POST succeeds
    same = client.post(
        "/api/v1/keys",
        data={"name": "good", "scopes": ["jobs:read", "profiles:write"]},
        headers={"Origin": "http://testserver"},
    )
    assert same.status_code == 201
    raw_key = same.json()["raw_key"]

    # Bearer API clients are not cookie-authenticated so Origin doesn't block them
    client.cookies.clear()
    bearer_resp = client.post(
        "/api/v1/profiles",
        json={"name": "api-created", "selectors": []},
        headers={"Authorization": f"Bearer {raw_key}", "Origin": "https://client.example"},
    )
    assert bearer_resp.status_code == 201


def test_ssrf_port_allowlist_blocks_non_web_ports_by_default():
    def public_resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    # Default ports 80, 443, 8080, 8443 are allowed
    assert validate_and_pin_host("https://example.com/", allow_private=False, resolver=public_resolver).port == 443
    assert validate_and_pin_host("http://example.com:8080/", allow_private=False, resolver=public_resolver).port == 8080

    # Non-web ports like SSH (22) and SMTP (25) are blocked by default
    with pytest.raises(SSRFBlockedError, match="port"):
        validate_and_pin_host("93.184.216.34:22", allow_private=False)
    with pytest.raises(SSRFBlockedError, match="port"):
        validate_and_pin_host("http://93.184.216.34:25/", allow_private=False)

    # Explicit allow_private permits custom homelab ports
    pinned = validate_and_pin_host("http://127.0.0.1:9/", allow_private=True)
    assert pinned.port == 9


def test_render_csv_neutralizes_spreadsheet_formulas():
    fields = {
        "title": {"value": "=CMD|' /C calc'!A0", "match_mode": "direct", "similarity": 1.0},
        "note": {"value": "+1+1", "match_mode": "direct", "similarity": 1.0},
        "neg": {"value": "-2+3", "match_mode": "direct", "similarity": 1.0},
        "mention": {"value": "@SUM(A1:A2)", "match_mode": "direct", "similarity": 1.0},
        "price": {"value": "$129.00", "match_mode": "direct", "similarity": 1.0},
    }
    csv_text = render_csv(job_id="job_1", url="https://example.com", tier_used="http", fields=fields)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert rows[0]["title"] == "'=CMD|' /C calc'!A0"
    assert rows[0]["note"] == "'+1+1"
    assert rows[0]["neg"] == "'-2+3"
    assert rows[0]["mention"] == "'@SUM(A1:A2)"
    assert rows[0]["price"] == "$129.00"


def test_lab_test_auto_save_requires_profiles_write_scope(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/lab-scope", mode="http")
    artifacts.save_text(job["id"], "raw.html", "<html><body><h1>Scope Check</h1></body></html>")

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"

    lab_page = client.get(f"/lab?job_id={job['id']}")
    assert lab_page.status_code == 200
    assert "auto_save: false" in lab_page.text
    assert "auto_save: true" not in lab_page.text

    jobs_only_key = client.post(
        "/api/v1/keys",
        data={"name": "jobs-only", "scopes": ["jobs:read", "jobs:write"]},
    ).json()["raw_key"]
    full_key = client.post(
        "/api/v1/keys",
        data={"name": "full-key", "scopes": ["jobs:read", "jobs:write", "profiles:write"]},
    ).json()["raw_key"]
    client.cookies.clear()

    payload = {
        "job_id": job["id"],
        "selectors": [{"name": "title", "selector": "h1", "type": "css", "adaptive": True}],
        "profile_key": "prof_target",
        "auto_save": False,
    }
    ok_read = client.post(
        "/api/v1/lab/test",
        json=payload,
        headers={"Authorization": f"Bearer {jobs_only_key}"},
    )
    assert ok_read.status_code == 200
    assert not (cfg.adaptive_dir / "prof_target.json").exists()

    payload["auto_save"] = True
    denied = client.post(
        "/api/v1/lab/test",
        json=payload,
        headers={"Authorization": f"Bearer {jobs_only_key}"},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Missing required scope: profiles:write"
    assert not (cfg.adaptive_dir / "prof_target.json").exists()

    allowed = client.post(
        "/api/v1/lab/test",
        json=payload,
        headers={"Authorization": f"Bearer {full_key}"},
    )
    assert allowed.status_code == 200
    assert (cfg.adaptive_dir / "prof_target.json").is_file()


def test_admin_logout_revokes_session_token_jti(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    cookie_val = client.cookies.get("siftlab_session")
    assert cookie_val

    assert client.get("/api/v1/jobs").status_code == 200
    assert (
        client.post(
            "/logout", headers={"Origin": "http://testserver"}, follow_redirects=False
        ).status_code
        == 303
    )

    # Replaying the logged-out session cookie must be rejected
    replay = TestClient(app)
    replay.cookies.set("siftlab_session", cookie_val)
    assert replay.get("/api/v1/jobs").status_code == 401


def test_csrf_blocks_cross_site_sec_fetch_site(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    blocked = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com", "mode": "http"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert blocked.status_code == 403

    same_origin = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com", "mode": "http"},
        headers={"Sec-Fetch-Site": "same-origin"},
    )
    assert same_origin.status_code == 201


def test_internal_deny_cidr_blocks_8000_requests_from_worker_subnet(tmp_path: Path):
    cfg = _make_settings(tmp_path, internal_deny_cidrs=("172.28.240.0/24",))
    app = create_app(cfg, start_background=False)

    denied = TestClient(app, client=("172.28.240.9", 50000))
    assert denied.get("/health").status_code == 403

    allowed = TestClient(app, client=("127.0.0.1", 50000))
    assert allowed.get("/health").status_code == 200


def test_internal_deny_cidrs_default_empty_and_csv_parsing(monkeypatch):
    monkeypatch.delenv("SIFTLAB_INTERNAL_DENY_CIDRS", raising=False)
    monkeypatch.delenv("SSRF_PROXY_TOKEN", raising=False)
    monkeypatch.delenv("SSRF_PROXY_HOST", raising=False)
    monkeypatch.delenv("SIFTLAB_STRICT_SECRETS", raising=False)
    monkeypatch.setenv("SIFTLAB_ADMIN_PASSWORD", "real-random-secret-value-123456")
    monkeypatch.setenv("SIFTLAB_SESSION_SECRET", "real-random-secret-value-123456")
    monkeypatch.setenv("INTERNAL_WORKER_TOKEN", "real-random-token-value-123456")
    assert Settings.from_env().internal_deny_cidrs == ()
    monkeypatch.setenv("SIFTLAB_INTERNAL_DENY_CIDRS", "172.28.240.0/24,10.0.0.0/8")
    assert Settings.from_env().internal_deny_cidrs == ("172.28.240.0/24", "10.0.0.0/8")


def test_compose_pins_internal_subnet_and_denies_it_on_app():
    compose_text = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    assert "172.28.240.0/24" in compose_text
    assert "SIFTLAB_INTERNAL_DENY_CIDRS=172.28.240.0/24" in compose_text


def test_session_revocation_persists_across_app_restart(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    cookie_val = client.cookies.get("siftlab_session")
    assert cookie_val
    assert (
        client.post(
            "/logout", headers={"Origin": "http://testserver"}, follow_redirects=False
        ).status_code
        == 303
    )

    restarted = create_app(cfg, start_background=False)
    replay = TestClient(restarted)
    replay.cookies.set("siftlab_session", cookie_val)
    assert replay.get("/api/v1/jobs").status_code == 401


def test_legacy_two_part_session_token_is_rejected(tmp_path: Path):
    import base64
    import hashlib
    import hmac
    import time

    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    expires = int(time.time()) + 3600
    payload = f"admin:{expires}".encode("utf-8")
    sig = hmac.new(cfg.session_secret.encode("utf-8"), payload, hashlib.sha256).digest()
    legacy = base64.urlsafe_b64encode(payload).decode("ascii") + "." + base64.urlsafe_b64encode(sig).decode("ascii")

    client = TestClient(app)
    client.cookies.set("siftlab_session", legacy)
    assert client.get("/api/v1/jobs").status_code == 401


def test_csrf_rejects_cookie_post_without_any_origin_evidence(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    missing = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com", "mode": "http"},
    )
    assert missing.status_code == 403

    missing_logout = client.post("/logout", follow_redirects=False)
    assert missing_logout.status_code == 403


def test_csrf_rejects_origin_scheme_mismatch(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    mismatch = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com", "mode": "http"},
        headers={"Origin": "https://testserver"},
    )
    assert mismatch.status_code == 403


def test_csrf_bearer_requests_remain_exempt_from_origin_evidence(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"}, headers={"Origin": "http://testserver"})
    created = client.post(
        "/api/v1/keys",
        data={"name": "bearer-key", "scopes": ["jobs:read", "jobs:write"]},
        headers={"Origin": "http://testserver"},
    )
    assert created.status_code == 201
    raw_key = created.json()["raw_key"]
    client.cookies.clear()

    bearer = client.post(
        "/api/v1/jobs",
        json={"url": "https://example.com", "mode": "http"},
        headers={"Authorization": f"Bearer {raw_key}"},
    )
    assert bearer.status_code == 201


def _set_real_secret_env(monkeypatch) -> None:
    monkeypatch.setenv("SIFTLAB_ADMIN_PASSWORD", "real-random-secret-value-123456")
    monkeypatch.setenv("SIFTLAB_SESSION_SECRET", "real-random-secret-value-123456")
    monkeypatch.setenv("INTERNAL_WORKER_TOKEN", "real-random-token-value-123456")
    monkeypatch.delenv("SSRF_PROXY_TOKEN", raising=False)
    monkeypatch.delenv("SSRF_PROXY_HOST", raising=False)
    monkeypatch.delenv("SIFTLAB_STRICT_SECRETS", raising=False)


def test_settings_rejects_ssrf_proxy_token_placeholder_even_when_not_strict(monkeypatch):
    _set_real_secret_env(monkeypatch)
    monkeypatch.setenv("SSRF_PROXY_TOKEN", "change-me-run-openssl-rand-hex-32")
    with pytest.raises(ValueError, match="SSRF_PROXY_TOKEN"):
        Settings.from_env()


def test_settings_allows_missing_ssrf_proxy_token_on_loopback_when_not_strict(monkeypatch):
    _set_real_secret_env(monkeypatch)
    monkeypatch.setenv("SSRF_PROXY_HOST", "127.0.0.1")
    settings = Settings.from_env()
    assert settings.ssrf_proxy_token is None


def test_settings_rejects_missing_ssrf_proxy_token_when_strict(monkeypatch):
    _set_real_secret_env(monkeypatch)
    monkeypatch.setenv("SIFTLAB_STRICT_SECRETS", "true")
    with pytest.raises(ValueError, match="SSRF_PROXY_TOKEN"):
        Settings.from_env()


def test_settings_rejects_dev_ssrf_proxy_token_when_strict(monkeypatch):
    _set_real_secret_env(monkeypatch)
    monkeypatch.setenv("SIFTLAB_STRICT_SECRETS", "true")
    monkeypatch.setenv("SSRF_PROXY_TOKEN", "dev-ssrf-proxy-token-change-me")
    with pytest.raises(ValueError, match="SSRF_PROXY_TOKEN"):
        Settings.from_env()


def test_settings_rejects_missing_ssrf_proxy_token_on_nonloopback_host(monkeypatch):
    _set_real_secret_env(monkeypatch)
    monkeypatch.setenv("SSRF_PROXY_HOST", "0.0.0.0")
    with pytest.raises(ValueError, match="SSRF_PROXY_TOKEN"):
        Settings.from_env()


def test_settings_accepts_explicit_ssrf_proxy_token_on_nonloopback_host(monkeypatch):
    _set_real_secret_env(monkeypatch)
    monkeypatch.setenv("SSRF_PROXY_HOST", "0.0.0.0")
    monkeypatch.setenv("SSRF_PROXY_TOKEN", "real-random-ssrf-token-value-123456")
    settings = Settings.from_env()
    assert settings.ssrf_proxy_token == "real-random-ssrf-token-value-123456"
    assert settings.ssrf_proxy_host == "0.0.0.0"


def test_compose_requires_explicit_ssrf_proxy_token_without_worker_token_fallback():
    compose_text = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    assert "${SSRF_PROXY_TOKEN:-${INTERNAL_WORKER_TOKEN}}" not in compose_text
    assert compose_text.count("${SSRF_PROXY_TOKEN}") == 2


