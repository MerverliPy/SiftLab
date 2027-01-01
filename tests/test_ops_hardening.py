"""TDD tests for worker health status, browser response byte cap, bounded artifact slicing, and soak_check."""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import app
import browser_worker
import browser_worker.worker_proc as worker_proc_module
import mcp_server.server as mcp_server_server
import scripts.soak_check as soak_check_module
from app.artifacts import FileArtifactStore
from app.browser_client import HttpBrowserClient
from app.config import Settings
from app.interfaces import ArtifactStore, BrowserClient, JobStore
from app.main import create_app
from app.ssrf_proxy import SSRFEgressProxy
from app.store import SqliteJobStore
from browser_worker.worker_proc import SubprocessRegistry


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


@pytest.mark.asyncio
async def test_browser_client_health_reports_online_not_overwritten_by_worker_ok(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/health"
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "active_browsers": 1,
                "max_browsers": 2,
                "requests_served": 5,
                "rss_mb": 42.5,
            },
        )

    real_async_client = httpx.AsyncClient

    def mock_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", mock_async_client)
    client = HttpBrowserClient(base_url="http://browser-worker:8001", worker_token="tok")
    health = await client.health()
    assert health["status"] == "online"
    assert health["active_browsers"] == 1
    assert health["max_browsers"] == 2


@pytest.mark.asyncio
async def test_browser_worker_enforces_max_response_bytes(monkeypatch):
    huge_child_script = (
        "import json, sys\n"
        "req = json.loads(sys.stdin.read())\n"
        "html = 'x' * 5000\n"
        "max_bytes = req.get('max_response_bytes')\n"
        "if max_bytes and len(html.encode('utf-8')) > max_bytes:\n"
        "    out = {'ok': False, 'status_code': 200, 'final_url': req['url'], 'html': '', 'duration_ms': 1, 'error': 'Response exceeded max_browser_response_bytes'}\n"
        "else:\n"
        "    out = {'ok': True, 'status_code': 200, 'final_url': req['url'], 'html': html, 'duration_ms': 1}\n"
        "sys.stdout.write(json.dumps(out))\n"
    )
    monkeypatch.setattr(worker_proc_module, "_CHILD_SCRIPT", huge_child_script)

    reg = SubprocessRegistry()
    res = await reg.run_fetch(
        job_id="job_big",
        url="https://example.com/huge",
        tier="dynamic",
        deadline_ms=5000,
        max_response_bytes=1024,
    )
    assert res["ok"] is False
    assert "max_browser_response_bytes" in (res.get("error") or "")
    assert res["html"] == ""


@pytest.mark.asyncio
async def test_run_fetch_passes_deadline_ms_to_child_stdin(monkeypatch):
    echo_child_script = (
        "import json, sys\n"
        "req = json.loads(sys.stdin.read())\n"
        "out = {'ok': True, 'status_code': 200, 'final_url': req['url'], 'html': '', 'duration_ms': 1, "
        "'deadline_ms': req.get('deadline_ms'), 'goto_timeout_ms': req.get('goto_timeout_ms'), "
        "'selector_timeout_ms': req.get('selector_timeout_ms')}\n"
        "sys.stdout.write(json.dumps(out))\n"
    )
    monkeypatch.setattr(worker_proc_module, "_CHILD_SCRIPT", echo_child_script)

    reg = SubprocessRegistry()
    res = await reg.run_fetch(
        job_id="job_deadline",
        url="https://example.com/slow",
        tier="dynamic",
        deadline_ms=10000,
    )
    assert res["ok"] is True
    assert res["deadline_ms"] == 10000
    assert res["goto_timeout_ms"] == 7000
    assert res["selector_timeout_ms"] == 3000


def test_compose_browser_healthcheck_does_not_pass_worker_token_in_curl_argv():
    compose_text = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    assert "X-Worker-Token: ${INTERNAL_WORKER_TOKEN}" not in compose_text
    assert "os.environ['INTERNAL_WORKER_TOKEN']" in compose_text


@pytest.mark.asyncio
async def test_browser_worker_enforces_stdout_cap_even_if_child_ignores_limit(monkeypatch):
    rogue_child_script = (
        "import sys\n"
        "sys.stdin.read()\n"
        "sys.stdout.write('A' * 20000)\n"
    )
    monkeypatch.setattr(worker_proc_module, "_CHILD_SCRIPT", rogue_child_script)

    reg = SubprocessRegistry()
    res = await reg.run_fetch(
        job_id="job_rogue",
        url="https://example.com/rogue",
        tier="dynamic",
        deadline_ms=5000,
        max_response_bytes=1024,
    )
    assert res["ok"] is False
    assert "max_browser_response_bytes" in (res.get("error") or "")


def test_artifact_read_slice_and_api_offloads_without_loading_full_file(tmp_path: Path, monkeypatch):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/slice", mode="http")
    artifacts.save_text(job["id"], "content.md", "0123456789ABCDEF")

    # Direct unit test of read_slice
    chunk, total, truncated = artifacts.read_slice(job["id"], "content.md", offset=4, max_bytes=6)
    assert chunk == b"456789"
    assert total == 16
    assert truncated is True

    chunk_end, total_end, trunc_end = artifacts.read_slice(job["id"], "content.md", offset=10, max_bytes=10)
    assert chunk_end == b"ABCDEF"
    assert total_end == 16
    assert trunc_end is False

    # Verify API uses read_slice offloaded via asyncio.to_thread and never calls read_text
    slice_calls: list[tuple[int, int | None]] = []
    real_read_slice = FileArtifactStore.read_slice

    def spy_read_slice(self: FileArtifactStore, job_id: str, filename: str, offset: int = 0, max_bytes: int | None = None):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("read_slice must be offloaded via asyncio.to_thread")
        slice_calls.append((offset, max_bytes))
        return real_read_slice(self, job_id, filename, offset=offset, max_bytes=max_bytes)

    def forbid_read_text(*args: Any, **kwargs: Any):
        raise AssertionError("api_get_artifact must use read_slice instead of read_text")

    monkeypatch.setattr(FileArtifactStore, "read_slice", spy_read_slice)
    monkeypatch.setattr(FileArtifactStore, "read_text", forbid_read_text)

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get(
        f"/api/v1/jobs/{job['id']}/artifacts/markdown",
        params={"offset": 4, "max_bytes": 6},
    )
    assert resp.status_code == 200
    assert resp.text == "456789"
    assert resp.headers["X-SiftLab-Truncated"] == "true"
    assert resp.headers["X-SiftLab-Total-Bytes"] == "16"
    assert slice_calls == [(4, 6)]


def test_soak_check_measures_submission_latency_and_fails_on_blocked_jobs(monkeypatch, capsys):
    clock = [100.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += seconds

    job_counter = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            job_counter[0] += 1
            clock[0] += 0.25  # each submission takes 250ms while earlier jobs finish in background
            return httpx.Response(201, json={"id": f"job_{job_counter[0]}", "status": "queued"})
        if request.method == "GET" and request.url.path.startswith("/api/v1/jobs/"):
            status = "blocked" if request.url.path.endswith("job_2") else "completed"
            return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1], "status": status})
        if request.method == "GET" and request.url.path == "/api/v1/stats":
            return httpx.Response(200, json={"total_jobs": 2})
        raise AssertionError(f"Unexpected {request.method} {request.url}")

    real_client = httpx.Client

    def mock_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(soak_check_module.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(soak_check_module.time, "sleep", fake_sleep)
    monkeypatch.setattr(soak_check_module.httpx, "Client", mock_client)
    monkeypatch.setenv("SIFTLAB_BASE_URL", "https://siftlab.test")
    monkeypatch.setenv("SIFTLAB_API_KEY", "sfl_test")
    monkeypatch.setattr(sys, "argv", ["soak_check.py", "--count", "2", "--target-url", "https://example.com"])

    exit_code = soak_check_module.main()
    out = json.loads(capsys.readouterr().out)

    # Blocked job must cause non-zero exit code
    assert exit_code == 1
    assert out["outcomes"] == {"blocked": 1, "completed": 1}
    # Job 1 was submitted at t=100.0 (after POST completed at 100.25), polled at t=100.50 -> >= 250ms
    assert out["p95_ms"] >= 250.0


def test_ui_renders_cancel_rerun_profile_actions_and_key_revoke_controls(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    job = store.create_job("https://example.com/ui-test", mode="auto")
    store.create_profile("ui-prof", "", "", [{"name": "title", "selector": "h1", "type": "css"}])

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.post("/api/v1/keys", data={"name": "k1", "scopes": ["jobs:read"]})
    # Download controls only render when there is an artifact to download.
    FileArtifactStore(cfg.artifacts_dir).save_text(
        job["id"], "raw.html", "<html><body><h1>Hi</h1></body></html>"
    )

    detail = client.get(f"/jobs/{job['id']}")
    assert detail.status_code == 200
    assert "cancelJob(" in detail.text
    assert "Re-run" in detail.text
    assert 'download="raw.html"' in detail.text

    profiles = client.get("/profiles")
    assert profiles.status_code == 200
    assert "editProfile(" in profiles.text
    assert "deleteProfile(" in profiles.text

    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "new-key-banner" in settings.text
    assert "revokeApiKey(" in settings.text
    assert 'id="keys-list"' in settings.text


def test_settings_ui_renders_operational_security_fields_without_proxy_token(
    tmp_path: Path, monkeypatch
):
    cfg = replace(
        _make_settings(tmp_path),
        job_retention_days=33,
        trusted_proxies=("10.0.0.7", "127.0.0.1"),
        ssrf_proxy_token="very-secret-proxy-token",
    )

    monkeypatch.setattr(
        SSRFEgressProxy,
        "stats",
        lambda self: {
            "active_connections": 7,
            "max_connections": 64,
            "active_hosts": 2,
            "rejected_429": 3,
            "rejected_431": 5,
        },
    )

    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get("/settings")
    assert resp.status_code == 200
    text = resp.text
    assert "33 days" in text
    assert "10.0.0.7" in text
    assert "Configured" in text
    assert "7 / 64" in text
    assert "3 / 5" in text
    assert "createElement" in text
    assert "very-secret-proxy-token" not in text


def test_ui_serves_self_hosted_static_assets_without_external_cdns(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")

    htmx = client.get("/static/htmx.min.js")
    assert htmx.status_code == 200
    assert "2.0.4" in htmx.text

    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert "/static/siftlab.css" in login_page.text
    assert "cdn.tailwindcss.com" not in login_page.text
    assert "unpkg.com" not in login_page.text

    client.post("/login", data={"password": "test-password"})
    jobs_page = client.get("/jobs")
    assert jobs_page.status_code == 200
    assert "/static/siftlab.css" in jobs_page.text
    assert "/static/htmx.min.js" in jobs_page.text
    assert "cdn.tailwindcss.com" not in jobs_page.text
    assert "unpkg.com" not in jobs_page.text


def test_settings_ui_renders_worker_metrics_and_disk_usage(tmp_path: Path, monkeypatch):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)

    async def fake_health(self: HttpBrowserClient) -> dict[str, Any]:
        return {
            "status": "online",
            "active_browsers": 2,
            "max_browsers": 4,
            "requests_served": 17,
            "rss_mb": 123.4,
        }

    monkeypatch.setattr(HttpBrowserClient, "health", fake_health)

    disk_state = {
        "used_bytes": 2 * 1024**3,
        "free_bytes": 6 * 1024**3,
        "total_bytes": 8 * 1024**3,
    }
    disk_calls: list[int] = []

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

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get("/settings")
    assert resp.status_code == 200
    text = resp.text
    assert "2 / 4" in text
    assert "17" in text
    assert "123.4 MB" in text
    assert "/data" in text
    assert "6.0 GB" in text
    assert "8.0 GB" in text
    assert disk_calls == [1]


def test_job_detail_ui_renders_tabbed_markdown_json_csv_and_escaped_raw_html(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/tabbed", mode="http")
    artifacts.save_text(job["id"], "content.md", "# Markdown Export\n\nHello")
    artifacts.save_text(job["id"], "result.json", '{"title": "Example"}')
    artifacts.save_text(job["id"], "result.csv", "field,value\ntitle,Example\n")
    artifacts.save_text(
        job["id"],
        "raw.html",
        '<html><body><script>alert("xss")</script></body></html>',
    )

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get(f"/jobs/{job['id']}")
    assert resp.status_code == 200
    text = resp.text
    for label in ("Markdown", "JSON", "CSV", "Raw HTML"):
        assert label in text
    assert "&lt;script&gt;" in text
    assert "<script>alert(" not in text
    assert "Copy" in text


def test_app_requirements_do_not_include_unused_scrapling_and_lockfile_exists():
    root = Path(__file__).resolve().parent.parent
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    assert "scrapling" not in requirements

    for py_file in (root / "app").rglob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        for line in source.splitlines():
            if "scrapling" in line and "import" in line:
                raise AssertionError(f"unexpected scrapling import in {py_file}: {line}")

    lock_path = root / "requirements.lock"
    assert lock_path.exists()
    lock_lines = [
        line.strip()
        for line in lock_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lock_lines
    for line in lock_lines:
        assert "==" in line, f"unpinned requirement in requirements.lock: {line}"
        assert ">=" not in line and "<" not in line, f"range requirement in requirements.lock: {line}"

    dockerfile = (root / "app" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY requirements.lock ." in dockerfile
    assert "pip install --no-deps -r requirements.lock" in dockerfile


def test_browser_worker_lockfile_is_pinned_and_dockerfile_installs_no_deps():
    root = Path(__file__).resolve().parent.parent
    req_in = root / "browser_worker" / "requirements.in"
    assert req_in.exists()
    assert "scrapling" in req_in.read_text(encoding="utf-8")

    lock_path = root / "browser_worker" / "requirements.lock"
    assert lock_path.exists()
    lock_lines = [
        line.strip()
        for line in lock_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lock_lines
    for line in lock_lines:
        assert "==" in line, f"unpinned browser requirement: {line}"
        assert ">=" not in line and "<" not in line, f"range browser requirement: {line}"
        assert "--hash=" not in line
    pinned = {line.split("==", 1)[0].lower(): line for line in lock_lines}
    for package in ("scrapling", "playwright", "patchright"):
        assert package in pinned

    dockerfile = (root / "browser_worker" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY browser_worker/requirements.lock ." in dockerfile
    assert "pip install --no-deps -r requirements.lock" in dockerfile
    assert 'scrapling[fetchers]>=' not in dockerfile
    # Read-only rootfs needs a writable HOME for Chromium's crashpad handler.
    assert "HOME=/tmp" in dockerfile


def test_mcp_server_requirements_declares_httpx():
    root = Path(__file__).resolve().parent.parent
    requirements = (root / "mcp_server" / "requirements.txt").read_text(encoding="utf-8")
    assert "httpx>=0.27.0,<1.0.0" in requirements


def test_release_workflow_smoke_covers_live_browser_proxy_and_ssrf_gates():
    root = Path(__file__).resolve().parent.parent
    release = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for secret in (
        "SIFTLAB_ADMIN_PASSWORD",
        "SIFTLAB_SESSION_SECRET",
        "INTERNAL_WORKER_TOKEN",
        "SSRF_PROXY_TOKEN",
    ):
        assert secret in release
    for required in (
        "SIFTLAB-LIVE-FIXTURE-MARKER",
        'create_and_verify("dynamic")',
        'create_and_verify("stealth")',
        "trap cleanup EXIT",
        "docker rm -f siftlab-fixture",
        'test "$PROXY_CODE" = "407"',
        'test "$APP_CODE" = "403"',
        "SIFTLAB_ALLOW_PRIVATE_NETWORKS=false",
        "SSRF blocked",
    ):
        assert required in release, f"release smoke missing {required!r}"
    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in ci
    assert "SIFTLAB_RUN_LIVE_BROWSER_TESTS" not in ci


def test_release_workflow_promotes_latest_only_after_smoke():
    """:latest must move only for a build that already passed the smoke test."""
    root = Path(__file__).resolve().parent.parent
    release = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    build_section, sep, _tail = release.partition("Smoke test published containers")
    assert sep, "release workflow must keep its smoke test step"
    assert ":latest" not in build_section, (
        "Build steps must not push :latest before the smoke test runs"
    )

    smoke_idx = release.index("Smoke test published containers")
    promote_idx = release.index("Promote :latest")
    release_idx = release.index("Create GitHub Release")
    assert smoke_idx < promote_idx < release_idx, (
        ":latest promotion must run after smoke and before the GitHub Release"
    )
    assert "docker buildx imagetools create" in release, (
        "Promotion must copy the tested manifest instead of rebuilding"
    )


def test_package_versions_are_aligned():
    assert app.__version__ == browser_worker.__version__ == mcp_server_server.SERVER_VERSION
    assert app.__version__ == "0.6.0"


def test_interfaces_match_concrete_methods():
    interface_pairs = [
        (
            JobStore,
            SqliteJobStore,
            {
                "create_job",
                "get_job",
                "list_jobs",
                "count_jobs",
                "claim_next_job",
                "renew_lease",
                "reclaim_expired_leases",
                "request_cancel",
                "record_attempt",
                "save_extraction_records",
                "get_extraction_records",
                "finish_job",
                "requeue_job",
                "sweep_expired_jobs",
                "list_profiles",
                "revoke_session_jti",
                "is_session_jti_revoked",
                "sweep_expired_revoked_sessions",
                "create_jobs_batch",
                "list_protected_job_ids",
            },
        ),
        (BrowserClient, HttpBrowserClient, {"health", "fetch", "cancel"}),
        (
            ArtifactStore,
            FileArtifactStore,
            {
                "save_text",
                "read_text",
                "read_slice",
                "disk_usage",
                "has_free_space",
                "sweep_expired",
            },
        ),
    ]

    def _params(func: Any) -> list[tuple[str, bool]]:
        sig = inspect.signature(func)
        return [
            (name, param.default is inspect.Parameter.empty)
            for name, param in sig.parameters.items()
            if name != "self"
        ]

    for protocol, concrete, expected_methods in interface_pairs:
        protocol_methods = {
            name
            for name, member in inspect.getmembers(protocol, predicate=inspect.isfunction)
            if not name.startswith("_")
        }
        assert protocol_methods == expected_methods
        for method_name in expected_methods:
            assert hasattr(concrete, method_name), f"{concrete.__name__} missing {method_name}"
            assert _params(getattr(protocol, method_name)) == _params(
                getattr(concrete, method_name)
            ), f"{protocol.__name__}.{method_name} signature drift"


def test_ui_lab_lists_up_to_100_jobs_and_preserves_explicit_older_job_id(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)

    jobs = [store.create_job(f"https://example.com/item/{i}", mode="http") for i in range(30)]
    oldest_30 = jobs[0]

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})

    resp_30 = client.get("/lab")
    assert resp_30.status_code == 200
    assert oldest_30["id"] in resp_30.text

    # Add 80 more (total 110 > 100); explicitly requesting oldest_30 keeps it selected in the picker
    for i in range(30, 110):
        store.create_job(f"https://example.com/item/{i}", mode="http")

    resp_old = client.get(f"/lab?job_id={oldest_30['id']}")
    assert resp_old.status_code == 200
    assert f'value="{oldest_30["id"]}" selected' in resp_old.text


def test_ui_lab_renders_profile_loader_with_safe_json_and_patch_support(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    job = store.create_job("https://example.com/product", mode="http")
    store.create_profile(
        name="prod</script><img src=x>",
        description="",
        target_url_pattern="https://example.com/product",
        selectors=[{"name": "link", "selector": "a.buy", "type": "css", "attr": "href"}],
    )

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get(f"/lab?job_id={job['id']}")
    assert resp.status_code == 200
    assert 'id="lab-profile-select"' in resp.text
    assert "</script><img" not in resp.text
    assert "'PATCH'" in resp.text or '"PATCH"' in resp.text
    assert "auto_save: false" in resp.text
    assert "auto_save: true" not in resp.text


def test_ui_lab_patch_preserves_description_updates_state_and_catches_errors(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    job = store.create_job("https://example.com/product", mode="http")

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    resp = client.get(f"/lab?job_id={job['id']}")
    assert resp.status_code == 200
    save_fn = resp.text.split("async function saveProfile()", 1)[1].split("</script>", 1)[0]
    assert "try {" in save_fn
    assert "if (!editingProfileId)" in save_fn
    assert "LAB_PROFILES" in save_fn


def test_conftest_isolates_tmp_path_from_small_host_tmp(tmp_path: Path) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    assert artifacts.has_free_space(5_368_709_120) is True




