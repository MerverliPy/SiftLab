"""TDD tests for bounded job claiming, streaming HTTP byte cap, and repeating runner plumbing."""

from __future__ import annotations

import asyncio
import csv
import inspect
import io
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import app.artifacts as artifacts_module
import app.runner as runner_module
from app.artifacts import FileArtifactStore
from app.config import Settings
from app.runner import JobRunner, _fetch_tier1_http
from app.ssrf_proxy import SSRFBlockedError, SSRFEgressProxy
from app.store import SqliteJobStore


class _FakeBrowserClient:
    async def health(self) -> dict[str, Any]:
        return {"status": "online"}

    async def fetch(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("browser fetch was not expected in this test")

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
        "lease_duration_s": 90,
        "poll_interval_s": 0.02,
        "process_pool_workers": 1,
    }
    values.update(overrides)
    settings = Settings(**values)
    settings.ensure_dirs()
    return settings


def _set_profile_item_selector(
    store: SqliteJobStore,
    profile_id: str,
    item_selector: str | None,
    item_selector_type: str = "css",
) -> None:
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "UPDATE profiles SET item_selector = ?, item_selector_type = ? WHERE id = ?",
            (item_selector, item_selector_type, profile_id),
        )
        conn.commit()
    finally:
        conn.close()


async def test_bounded_job_claiming_never_exceeds_concurrency_slots(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    for i in range(20):
        store.create_job(f"https://example.com/job-{i}", mode="http")

    artifacts = FileArtifactStore(settings.artifacts_dir)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)

    started = asyncio.Event()
    release = asyncio.Event()
    started_count = 0
    peak_active_tasks = 0

    async def fake_execute_job(job: dict[str, Any]) -> None:
        nonlocal started_count, peak_active_tasks
        started_count += 1
        peak_active_tasks = max(peak_active_tasks, len(runner._active_tasks))
        if started_count >= 3:
            started.set()
        await release.wait()

    monkeypatch.setattr(runner, "_execute_job", fake_execute_job)

    await runner.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await asyncio.sleep(0.05)

        assert peak_active_tasks <= 3
        assert len(runner._active_tasks) <= 3

        jobs = store.list_jobs(limit=100)
        running = [j for j in jobs if j["status"] == "running"]
        queued = [j for j in jobs if j["status"] == "queued"]
        assert len(running) == 3
        assert len(queued) == 17
        assert all(j["locked_by"] is None for j in queued)
        assert all(j["lease_expires_at"] is None for j in queued)
    finally:
        release.set()
        await runner.stop()


@pytest.mark.parametrize(
    "blocked_target",
    [
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/internal",
    ],
)
async def test_tier1_redirect_blocked_by_ssrf_proxy_marks_job_blocked_without_escalating(
    tmp_path: Path, monkeypatch, blocked_target: str
):
    redirect_state = {"location": blocked_target}
    upstream_request_seen = asyncio.Event()

    async def handle_upstream(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            upstream_request_seen.set()
            writer.write(
                (
                    "HTTP/1.1 302 Found\r\n"
                    f"Location: {redirect_state['location']}\r\n"
                    "Content-Length: 0\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    upstream = await asyncio.start_server(handle_upstream, "127.0.0.1", 0)
    upstream_port = upstream.sockets[0].getsockname()[1]
    real_open_connection = asyncio.open_connection

    async def redirecting_open_connection(host: str, port: int, **kwargs: Any):
        if host == "93.184.216.34":
            return await real_open_connection("127.0.0.1", upstream_port, **kwargs)
        return await real_open_connection(host, port, **kwargs)

    monkeypatch.setattr(asyncio, "open_connection", redirecting_open_connection)

    proxy = SSRFEgressProxy(host="127.0.0.1", port=0, allow_private=False)
    await proxy.start()
    proxy_url = f"http://127.0.0.1:{proxy.port}"
    try:
        with pytest.raises(SSRFBlockedError):
            await _fetch_tier1_http(
                "http://93.184.216.34/redirect",
                proxy_url=proxy_url,
                allow_private=False,
                timeout_s=5.0,
            )
        assert upstream_request_seen.is_set()

        settings = _make_settings(tmp_path)
        store = SqliteJobStore(settings.db_path)
        store.initialize()
        artifacts = FileArtifactStore(settings.artifacts_dir)
        job = store.create_job("http://93.184.216.34/redirect", mode="auto")

        class _RecordingBrowserClient:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            async def health(self) -> dict[str, Any]:
                return {"status": "online"}

            async def fetch(self, **kwargs: Any) -> dict[str, Any]:
                self.calls.append(kwargs)
                raise AssertionError("browser fetch must not be called for SSRF block")

            async def cancel(self, job_id: str) -> bool:
                return True

        browser = _RecordingBrowserClient()
        runner = JobRunner(
            settings,
            store,
            artifacts,
            browser,
            proxy_url=proxy_url,
        )
        await runner._execute_job(job)

        finished = store.get_job(job["id"])
        assert finished is not None
        assert finished["status"] == "blocked"
        assert finished["http_status"] == 403
        assert browser.calls == []
        attempts = store.get_attempts(job["id"])
        assert len(attempts) == 1
        assert attempts[0]["escalation_reason"] == "ssrf_blocked"
        assert attempts[0]["outcome"] == "blocked"
    finally:
        await proxy.stop()
        upstream.close()
        await upstream.wait_closed()


async def test_fetch_tier1_http_streams_and_aborts_past_max_bytes(monkeypatch):
    calls: list[tuple[str, str]] = []
    chunks_yielded: list[int] = []
    stream_closed: list[bool] = []

    class _FakeStreamResponse:
        status_code = 200
        encoding = "utf-8"

        def __init__(self, url: str) -> None:
            self.url = url

        async def aiter_bytes(self):
            for i, chunk in enumerate([b"a" * 60, b"b" * 60, b"c" * 60]):
                chunks_yielded.append(i)
                yield chunk

    class _FakeStreamContext:
        def __init__(self, url: str) -> None:
            self._url = url

        async def __aenter__(self) -> _FakeStreamResponse:
            return _FakeStreamResponse(self._url)

        async def __aexit__(self, exc_type, exc, tb) -> None:
            stream_closed.append(True)

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            pass

        def stream(self, method: str, url: str) -> _FakeStreamContext:
            calls.append((method, url))
            return _FakeStreamContext(url)

        async def get(self, url: str):
            raise AssertionError("_fetch_tier1_http must use client.stream('GET', url)")

    async def fake_validate(url: str, allow_private: bool) -> None:
        return None

    monkeypatch.setattr(runner_module.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(runner_module, "async_validate_and_pin_host", fake_validate)

    result = await _fetch_tier1_http(
        "https://example.com/large",
        proxy_url=None,
        allow_private=False,
        timeout_s=5.0,
        max_bytes=100,
    )

    assert calls == [("GET", "https://example.com/large")]
    assert result["ok"] is False
    assert "max_http_response_bytes" in result["error"]
    assert result["html"] == ""
    assert chunks_yielded == [0, 1]
    assert stream_closed == [True]


async def test_auto_mode_over_cap_fails_without_escalating(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    job = store.create_job("https://example.com/large", mode="auto")

    async def fake_fetch(
        url: str,
        proxy_url: str | None,
        allow_private: bool,
        timeout_s: float,
        max_bytes: int = 10_485_760,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "status_code": 200,
            "final_url": url,
            "html": "",
            "duration_ms": 5,
            "error": "Response exceeded max_http_response_bytes",
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_fetch)

    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "failed"
    assert finished["error_summary"] == "Response exceeded max_http_response_bytes"


async def test_repeating_item_selector_runner_plumbing_persists_all_rows(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path, max_extract_items=7)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)

    html = """
    <html><body>
      <div class="product-card">
        <h2 class="name">Alpha</h2>
        <span class="price">$10.00</span>
      </div>
      <div class="product-card">
        <h2 class="name">Beta</h2>
        <span class="price">$20.00</span>
      </div>
      <div class="product-card">
        <h2 class="name">Gamma</h2>
        <span class="price">$30.00</span>
      </div>
    </body></html>
    """
    selectors = [
        {"name": "title", "selector": ".name", "type": "css", "adaptive": True},
        {"name": "price", "selector": ".price", "type": "css", "adaptive": True},
    ]
    profile = store.create_profile("products", "Repeating cards", "example.com", selectors)
    _set_profile_item_selector(store, profile["id"], "//div[@class='product-card']", "xpath")
    job = store.create_job("https://example.com/products", mode="http", profile_id=profile["id"])

    original_parse = runner_module._parse_and_export_sync
    parse_signature = inspect.signature(original_parse)
    captured: dict[str, Any] = {}

    def parse_spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
        bound = parse_signature.bind(*args, **kwargs)
        bound.apply_defaults()
        captured.update(bound.arguments)
        return original_parse(*args, **kwargs)

    fetch_kwargs: dict[str, Any] = {}

    async def fake_fetch(
        url: str,
        proxy_url: str | None,
        allow_private: bool,
        timeout_s: float,
        max_bytes: int = 10_485_760,
    ) -> dict[str, Any]:
        fetch_kwargs["max_bytes"] = max_bytes
        return {
            "ok": True,
            "status_code": 200,
            "final_url": url,
            "html": html,
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_parse_and_export_sync", parse_spy)
    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_fetch)

    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    assert fetch_kwargs["max_bytes"] == settings.max_http_response_bytes
    assert captured["item_selector"] == "//div[@class='product-card']"
    assert captured["item_selector_type"] == "xpath"
    assert captured["max_items"] == settings.max_extract_items

    stored = store.get_extraction_records(job["id"])
    assert [row["row_index"] for row in stored] == [0, 1, 2]
    assert [row["fields"]["title"]["value"] for row in stored] == ["Alpha", "Beta", "Gamma"]
    assert [row["fields"]["price"]["value"] for row in stored] == ["$10.00", "$20.00", "$30.00"]
    assert store.get_extraction_results(job["id"])["title"]["value"] == "Alpha"

    csv_text = artifacts.read_text(job["id"], "result.csv")
    assert csv_text is not None
    csv_reader = csv.DictReader(io.StringIO(csv_text))
    csv_rows = list(csv_reader)
    assert csv_reader.fieldnames == [
        "job_id",
        "url",
        "tier_used",
        "row_index",
        "title",
        "price",
    ]
    assert [row["row_index"] for row in csv_rows] == ["0", "1", "2"]
    assert [row["title"] for row in csv_rows] == ["Alpha", "Beta", "Gamma"]

    json_text = artifacts.read_text(job["id"], "result.json")
    assert json_text is not None
    parsed = json.loads(json_text)
    assert parsed["item_selector"] == "//div[@class='product-card']"
    assert parsed["item_count"] == 3
    assert len(parsed["items"]) == 3
    assert [item["fields"]["title"]["value"] for item in parsed["items"]] == [
        "Alpha",
        "Beta",
        "Gamma",
    ]
    assert parsed["fields"] == stored[0]["fields"]

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"


async def test_single_record_profile_keeps_legacy_row_and_exports(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)

    html = """
    <html><body>
      <h1 class="title">Solo Product</h1>
      <span class="price">$9.99</span>
    </body></html>
    """
    selectors = [
        {"name": "title", "selector": "h1.title", "type": "css", "adaptive": True},
        {"name": "price", "selector": ".price", "type": "css", "adaptive": True},
    ]
    profile = store.create_profile("solo", "Single record", "example.com", selectors)
    assert profile["item_selector"] is None
    job = store.create_job("https://example.com/solo", mode="http", profile_id=profile["id"])

    async def fake_fetch(
        url: str,
        proxy_url: str | None,
        allow_private: bool,
        timeout_s: float,
        max_bytes: int = 10_485_760,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "status_code": 200,
            "final_url": url,
            "html": html,
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_fetch)

    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    stored = store.get_extraction_records(job["id"])
    assert len(stored) == 1
    assert stored[0]["row_index"] == 0
    assert stored[0]["fields"]["title"]["value"] == "Solo Product"
    assert store.get_extraction_results(job["id"])["price"]["value"] == "$9.99"

    csv_text = artifacts.read_text(job["id"], "result.csv")
    assert csv_text is not None
    csv_reader = csv.DictReader(io.StringIO(csv_text))
    csv_rows = list(csv_reader)
    assert csv_reader.fieldnames == ["job_id", "url", "tier_used", "title", "price"]
    assert len(csv_rows) == 1
    assert csv_rows[0]["title"] == "Solo Product"

    json_text = artifacts.read_text(job["id"], "result.json")
    assert json_text is not None
    parsed = json.loads(json_text)
    assert "item_selector" not in parsed
    assert "item_count" not in parsed
    assert "items" not in parsed
    assert parsed["fields"]["title"]["value"] == "Solo Product"

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"


def test_file_artifact_store_disk_usage_and_threshold(tmp_path: Path, monkeypatch):
    artifacts = FileArtifactStore(tmp_path / "artifacts")

    real_usage = artifacts.disk_usage()
    assert set(real_usage) == {"used_bytes", "free_bytes", "total_bytes"}
    for key in ("used_bytes", "free_bytes", "total_bytes"):
        assert isinstance(real_usage[key], int)
        assert real_usage[key] >= 0

    fake_usage = SimpleNamespace(total=1000, used=400, free=600)
    monkeypatch.setattr(
        artifacts_module.shutil,
        "disk_usage",
        lambda path: fake_usage,
    )

    assert artifacts.disk_usage() == {
        "used_bytes": 400,
        "free_bytes": 600,
        "total_bytes": 1000,
    }
    assert artifacts.has_free_space(600) is True
    assert artifacts.has_free_space(601) is False


async def test_runner_sweeps_once_and_recovers_when_disk_frees_space(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    job = store.create_job("https://example.com/recover", mode="http")
    html = "<html><body><h1>Recovered</h1></body></html>"

    async def fake_fetch(
        url: str,
        proxy_url: str | None,
        allow_private: bool,
        timeout_s: float,
        max_bytes: int = 10_485_760,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "status_code": 200,
            "final_url": url,
            "html": html,
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_fetch)

    loop_thread = threading.get_ident()
    calls = {"has_free": 0, "sweep": 0}

    def fake_has_free_space(min_free_bytes: int) -> bool:
        assert min_free_bytes == settings.min_free_disk_bytes
        assert threading.get_ident() != loop_thread
        calls["has_free"] += 1
        return calls["has_free"] > 1

    def fake_sweep_expired(retention_days: int, protected_job_ids=None) -> int:
        assert retention_days == settings.artifact_retention_days
        assert threading.get_ident() != loop_thread
        calls["sweep"] += 1
        return 1

    monkeypatch.setattr(artifacts, "has_free_space", fake_has_free_space, raising=False)
    monkeypatch.setattr(artifacts, "sweep_expired", fake_sweep_expired)

    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["error_summary"] is None
    assert calls == {"has_free": 2, "sweep": 1}
    assert artifacts.read_text(job["id"], "raw.html") == html


async def test_runner_fails_cleanly_when_disk_stays_low(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    job = store.create_job("https://example.com/full", mode="http")
    html = "<html><body><h1>Too Full</h1></body></html>"

    async def fake_fetch(
        url: str,
        proxy_url: str | None,
        allow_private: bool,
        timeout_s: float,
        max_bytes: int = 10_485_760,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "status_code": 200,
            "final_url": url,
            "html": html,
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_fetch)

    loop_thread = threading.get_ident()
    calls = {"has_free": 0, "sweep": 0}

    def fake_has_free_space(min_free_bytes: int) -> bool:
        assert min_free_bytes == settings.min_free_disk_bytes
        assert threading.get_ident() != loop_thread
        calls["has_free"] += 1
        return False

    def fake_sweep_expired(retention_days: int, protected_job_ids=None) -> int:
        assert retention_days == settings.artifact_retention_days
        assert threading.get_ident() != loop_thread
        calls["sweep"] += 1
        return 0

    monkeypatch.setattr(artifacts, "has_free_space", fake_has_free_space, raising=False)
    monkeypatch.setattr(artifacts, "sweep_expired", fake_sweep_expired)

    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "failed"
    assert finished["error_summary"] == "Insufficient free disk space under /data"
    assert calls == {"has_free": 2, "sweep": 1}
    for filename in ("raw.html", "content.md", "result.json", "result.csv"):
        assert artifacts.read_text(job["id"], filename) is None


async def test_runner_normal_job_succeeds_without_sweep_when_space_sufficient(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    job = store.create_job("https://example.com/normal", mode="http")
    html = "<html><body><h1>Normal</h1></body></html>"

    async def fake_fetch(
        url: str,
        proxy_url: str | None,
        allow_private: bool,
        timeout_s: float,
        max_bytes: int = 10_485_760,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "status_code": 200,
            "final_url": url,
            "html": html,
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_fetch)

    loop_thread = threading.get_ident()
    calls = {"has_free": 0, "sweep": 0}

    def fake_has_free_space(min_free_bytes: int) -> bool:
        assert threading.get_ident() != loop_thread
        calls["has_free"] += 1
        return True

    def fake_sweep_expired(retention_days: int, protected_job_ids=None) -> int:
        calls["sweep"] += 1
        return 0

    monkeypatch.setattr(artifacts, "has_free_space", fake_has_free_space, raising=False)
    monkeypatch.setattr(artifacts, "sweep_expired", fake_sweep_expired)

    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert calls == {"has_free": 1, "sweep": 0}
    assert artifacts.read_text(job["id"], "raw.html") == html


async def test_auto_mode_escalates_to_dynamic_when_repeating_required_selector_missing(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="js-quotes",
        description="",
        target_url_pattern="",
        selectors=[
            {"name": "text", "selector": ".text", "type": "css", "adaptive": True, "required": True},
            {"name": "author", "selector": ".author", "type": "css", "adaptive": True, "required": True},
        ],
        item_selector=".quote",
        item_selector_type="css",
    )
    job = store.create_job("https://quotes.toscrape.com/js/", mode="auto", profile_id=profile["id"])

    shell_html = (
        "<html><body><h1>Quotes to Scrape</h1>"
        "<p>Loading quotes via JavaScript script tag with plenty of visible text so is_js_shell returns False here.</p>"
        "<script>renderQuotes()</script></body></html>"
    )
    rendered_html = (
        "<html><body>"
        '<div class="quote"><span class="text">Hello JS</span><small class="author">Ada</small></div>'
        "</body></html>"
    )

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": shell_html, "duration_ms": 12}

    class _DynamicBrowserClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def health(self) -> dict[str, Any]:
            return {"status": "online"}

        async def fetch(self, **kwargs: Any) -> dict[str, Any]:
            self.calls.append(kwargs["tier"])
            return {
                "ok": True,
                "status_code": 200,
                "final_url": kwargs["url"],
                "html": rendered_html,
                "duration_ms": 40,
            }

        async def cancel(self, job_id: str) -> bool:
            return True

    async def fake_validate(url: str, allow_private: bool) -> None:
        return None

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    monkeypatch.setattr(runner_module, "async_validate_and_pin_host", fake_validate)
    browser = _DynamicBrowserClient()
    runner = JobRunner(settings, store, artifacts, browser, proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["tier_used"] == "dynamic"
    assert browser.calls == ["dynamic"]
    attempts = store.get_attempts(job["id"])
    assert len(attempts) == 2
    assert attempts[0]["tier"] == "http"
    assert attempts[0]["outcome"] == "escalated"
    assert attempts[0]["escalation_reason"] == "required_selector_missing"
    assert attempts[1]["tier"] == "dynamic"
    assert attempts[1]["outcome"] == "succeeded"


async def test_auto_mode_escalates_to_dynamic_when_single_required_selector_missing(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="single-req",
        description="",
        target_url_pattern="",
        selectors=[
            {"name": "price", "selector": ".price", "type": "css", "adaptive": False, "required": True},
        ],
    )
    job = store.create_job("https://example.com/product", mode="auto", profile_id=profile["id"])

    shell_html = (
        "<html><body><h1>Widget</h1>"
        "<p>This description has plenty of visible text so is_js_shell does not trigger on length alone.</p>"
        "</body></html>"
    )
    rendered_html = '<html><body><h1>Widget</h1><span class="price">$19.99</span></body></html>'

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": shell_html, "duration_ms": 10}

    class _DynamicBrowserClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def health(self) -> dict[str, Any]:
            return {"status": "online"}

        async def fetch(self, **kwargs: Any) -> dict[str, Any]:
            self.calls.append(kwargs["tier"])
            return {
                "ok": True,
                "status_code": 200,
                "final_url": kwargs["url"],
                "html": rendered_html,
                "duration_ms": 30,
            }

        async def cancel(self, job_id: str) -> bool:
            return True

    async def fake_validate(url: str, allow_private: bool) -> None:
        return None

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    monkeypatch.setattr(runner_module, "async_validate_and_pin_host", fake_validate)
    browser = _DynamicBrowserClient()
    runner = JobRunner(settings, store, artifacts, browser, proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["tier_used"] == "dynamic"
    assert browser.calls == ["dynamic"]
    attempts = store.get_attempts(job["id"])
    assert attempts[0]["escalation_reason"] == "required_selector_missing"


async def test_auto_mode_stays_on_http_when_required_selector_present(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="static-quotes",
        description="",
        target_url_pattern="",
        selectors=[
            {"name": "text", "selector": ".text", "type": "css", "adaptive": True, "required": True},
        ],
        item_selector=".quote",
        item_selector_type="css",
    )
    job = store.create_job("https://example.com/quotes", mode="auto", profile_id=profile["id"])

    html = '<html><body><div class="quote"><span class="text">Static quote</span></div></body></html>'

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": html, "duration_ms": 8}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["tier_used"] == "http"
    attempts = store.get_attempts(job["id"])
    assert len(attempts) == 1
    assert attempts[0]["outcome"] == "succeeded"


async def test_explicit_http_mode_does_not_escalate_on_missing_required_selector(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="single-req-http",
        description="",
        target_url_pattern="",
        selectors=[
            {"name": "price", "selector": ".price", "type": "css", "adaptive": False, "required": True},
        ],
    )
    job = store.create_job("https://example.com/product", mode="http", profile_id=profile["id"])
    html = "<html><body><h1>Widget</h1><p>No price element here at all.</p></body></html>"

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": html, "duration_ms": 8}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["tier_used"] == "http"


async def test_auto_mode_escalates_when_required_selector_value_is_whitespace_only(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="whitespace-req",
        description="",
        target_url_pattern="",
        selectors=[
            {"name": "price", "selector": ".price", "type": "css", "adaptive": False, "required": True},
        ],
    )
    job = store.create_job("https://example.com/ws", mode="auto", profile_id=profile["id"])

    shell_html = (
        "<html><body><h1>Widget</h1>"
        "<p>Plenty of visible text so is_js_shell does not trigger here on length alone.</p>"
        '<span class="price">   </span></body></html>'
    )
    rendered_html = '<html><body><h1>Widget</h1><span class="price">$29.99</span></body></html>'

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": shell_html, "duration_ms": 10}

    class _DynamicBrowserClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def health(self) -> dict[str, Any]:
            return {"status": "online"}

        async def fetch(self, **kwargs: Any) -> dict[str, Any]:
            self.calls.append(kwargs["tier"])
            return {
                "ok": True,
                "status_code": 200,
                "final_url": kwargs["url"],
                "html": rendered_html,
                "duration_ms": 25,
            }

        async def cancel(self, job_id: str) -> bool:
            return True

    async def fake_validate(url: str, allow_private: bool) -> None:
        return None

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    monkeypatch.setattr(runner_module, "async_validate_and_pin_host", fake_validate)
    browser = _DynamicBrowserClient()
    runner = JobRunner(settings, store, artifacts, browser, proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["tier_used"] == "dynamic"
    assert browser.calls == ["dynamic"]
    attempts = store.get_attempts(job["id"])
    assert attempts[0]["escalation_reason"] == "required_selector_missing"


async def test_runner_does_not_auto_save_fingerprints_on_blocked_or_failed_html(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="blocked-guard",
        description="",
        target_url_pattern="",
        selectors=[{"name": "title", "selector": "h1.title", "type": "css", "adaptive": True}],
    )
    fp_path = settings.adaptive_dir / f"{profile['id']}.json"
    original_fp = {
        "title": {
            "tag": "h1",
            "text": "Real Product Title",
            "attrs": {"class": ["title"]},
            "parent_tag": "body",
            "parent_classes": [],
        }
    }
    fp_path.write_text(json.dumps(original_fp), encoding="utf-8")

    challenge_html = (
        "<html><head><title>Just a moment...</title></head>"
        "<body><h1 class='title'>Checking your browser</h1></body></html>"
    )

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "status_code": 403,
            "final_url": url,
            "html": challenge_html,
            "duration_ms": 12,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    job = store.create_job("https://example.com/waf", mode="http", profile_id=profile["id"])
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "blocked"
    assert json.loads(fp_path.read_text(encoding="utf-8")) == original_fp


async def test_runner_persists_fingerprint_updates_serially_in_main_process(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path, poll_interval_s=0.01, process_pool_workers=2)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="serial-fp",
        description="",
        target_url_pattern="",
        selectors=[
            {"name": "title", "selector": "h1.title", "type": "css", "adaptive": True},
            {"name": "price", "selector": "span.price", "type": "css", "adaptive": True},
        ],
    )
    orphan_fp = settings.adaptive_dir / "prof_orphan123.json"
    orphan_fp.write_text("{}", encoding="utf-8")

    job_a = store.create_job("https://example.com/a", mode="http", profile_id=profile["id"])
    job_b = store.create_job("https://example.com/b", mode="http", profile_id=profile["id"])

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        if url.endswith("/a"):
            html = "<html><body><h1 class='title'>Only Title</h1><p>Body text to avoid JS shell check.</p></body></html>"
        else:
            html = "<html><body><span class='price'>$19.99</span><p>Body text to avoid JS shell check.</p></body></html>"
        return {"ok": True, "status_code": 200, "final_url": url, "html": html, "duration_ms": 5}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    shared_lock = asyncio.Lock()
    runner = JobRunner(
        settings,
        store,
        artifacts,
        _FakeBrowserClient(),
        proxy_url=None,
        adaptive_write_lock=shared_lock,
    )
    await runner.start()
    try:
        for _ in range(300):
            ja = store.get_job(job_a["id"])
            jb = store.get_job(job_b["id"])
            if ja and jb and ja["status"] == "completed" and jb["status"] == "completed":
                break
            await asyncio.sleep(0.01)
    finally:
        await runner.stop()

    assert not orphan_fp.exists()
    fp_path = settings.adaptive_dir / f"{profile['id']}.json"
    assert fp_path.is_file()
    saved = json.loads(fp_path.read_text(encoding="utf-8"))
    assert saved["title"]["text"] == "Only Title"
    assert saved["price"]["text"] == "$19.99"


async def test_auto_mode_escalates_when_required_attr_is_missing_in_tier1(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="req-attr",
        description="",
        target_url_pattern="",
        selectors=[
            {
                "name": "link",
                "selector": "a.buy",
                "type": "css",
                "attr": "href",
                "adaptive": False,
                "required": True,
            }
        ],
    )
    job = store.create_job("https://example.com/attr-esc", mode="auto", profile_id=profile["id"])

    tier1_html = (
        "<html><body><h1>Product</h1>"
        "<p>Enough visible content so js_shell does not fire on length alone.</p>"
        '<a class="buy">Buy Now</a></body></html>'
    )
    tier2_html = '<html><body><h1>Product</h1><a class="buy" href="/checkout/42">Buy Now</a></body></html>'

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "status_code": 200, "final_url": url, "html": tier1_html, "duration_ms": 10}

    class _DynamicBrowserClient:
        async def health(self) -> dict[str, Any]:
            return {"status": "online"}

        async def fetch(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "ok": True,
                "status_code": 200,
                "final_url": kwargs["url"],
                "html": tier2_html,
                "duration_ms": 20,
            }

        async def cancel(self, job_id: str) -> bool:
            return True

    async def fake_validate(url: str, allow_private: bool, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    monkeypatch.setattr(runner_module, "async_validate_and_pin_host", fake_validate)
    runner = JobRunner(settings, store, artifacts, _DynamicBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["tier_used"] == "dynamic"
    attempts = store.get_attempts(job["id"])
    assert attempts[0]["escalation_reason"] == "required_selector_missing"
    fields = store.get_extraction_results(job["id"])
    assert fields["link"]["value"] == "/checkout/42"


async def test_runner_emits_embedded_metadata_in_result_json(tmp_path: Path, monkeypatch):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)

    rich_html = (
        "<html><head>"
        '<link rel="canonical" href="https://example.com/widget" />'
        '<meta property="og:title" content="Widget 3000" />'
        '<script type="application/ld+json">{"@type":"Product","name":"Widget 3000"}</script>'
        "</head><body><h1>Widget 3000</h1><p>Plenty of body text for tier 1 HTTP.</p></body></html>"
    )
    plain_html = "<html><body><h1>Plain Page</h1><p>Plenty of body text with no metadata.</p></body></html>"

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        html = rich_html if url.endswith("/rich") else plain_html
        return {"ok": True, "status_code": 200, "final_url": url, "html": html, "duration_ms": 8}

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)

    rich_job = store.create_job("https://example.com/rich", mode="http")
    plain_job = store.create_job("https://example.com/plain", mode="http")
    await runner._execute_job(rich_job)
    await runner._execute_job(plain_job)

    rich_json = json.loads(artifacts.read_text(rich_job["id"], "result.json") or "{}")
    assert rich_json["metadata"]["canonical_url"] == "https://example.com/widget"
    assert rich_json["metadata"]["open_graph"] == {"og:title": "Widget 3000"}
    assert rich_json["metadata"]["json_ld"] == [{"@type": "Product", "name": "Widget 3000"}]

    plain_json = json.loads(artifacts.read_text(plain_job["id"], "result.json") or "{}")
    assert "metadata" not in plain_json


async def test_runner_does_not_resurrect_fingerprint_for_profile_deleted_mid_job(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="mid-delete",
        description="",
        target_url_pattern="",
        selectors=[{"name": "title", "selector": "h1.t", "type": "css", "adaptive": True}],
    )
    job = store.create_job("https://example.com/mid-delete", mode="http", profile_id=profile["id"])

    async def fake_http(url: str, **kwargs: Any) -> dict[str, Any]:
        # Simulate DELETE /api/v1/profiles/{id} completing while the fetch is in flight
        store.delete_profile(profile["id"])
        return {
            "ok": True,
            "status_code": 200,
            "final_url": url,
            "html": "<html><body><h1 class='t'>Ghost Title</h1><p>Enough body text for tier 1.</p></body></html>",
            "duration_ms": 5,
        }

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_http)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)
    await runner._execute_job(job)

    finished = store.get_job(job["id"])
    assert finished is not None
    assert finished["status"] == "completed"
    assert not (settings.adaptive_dir / f"{profile['id']}.json").exists()


async def test_watch_auto_diff_runs_on_completed_jobs_only_and_offloads(
    tmp_path: Path, monkeypatch
):
    settings = _make_settings(tmp_path)
    store = SqliteJobStore(settings.db_path)
    store.initialize()
    artifacts = FileArtifactStore(settings.artifacts_dir)
    profile = store.create_profile(
        name="watch-price",
        description="",
        target_url_pattern="",
        selectors=[
            {
                "name": "price",
                "selector": ".price",
                "type": "css",
                "adaptive": True,
            }
        ],
    )
    watch = store.create_watch(
        name="Price Watch",
        url="https://example.com/item",
        mode="http",
        profile_id=profile["id"],
    )

    fetch_queue: list[dict[str, Any]] = []
    prices = iter(["$10", "$15"])

    async def fake_fetch(url: str, **kwargs: Any) -> dict[str, Any]:
        outcome = fetch_queue.pop(0)
        if outcome["ok"]:
            price = next(prices)
            outcome = {
                **outcome,
                "html": (
                    "<html><body><span class='price'>"
                    f"{price}</span><p>Enough body text.</p></body></html>"
                ),
            }
        return outcome

    monkeypatch.setattr(runner_module, "_fetch_tier1_http", fake_fetch)
    runner = JobRunner(settings, store, artifacts, _FakeBrowserClient(), proxy_url=None)

    loop_thread = threading.get_ident()
    offloaded_watch_calls: list[int] = []
    real_get_watch = store.get_watch

    def checked_get_watch(watch_id: str) -> dict[str, Any] | None:
        tid = threading.get_ident()
        if tid != loop_thread:
            offloaded_watch_calls.append(tid)
        return real_get_watch(watch_id)

    monkeypatch.setattr(store, "get_watch", checked_get_watch)

    job1 = store.create_job(
        "https://example.com/item",
        mode="http",
        profile_id=profile["id"],
        watch_id=watch["id"],
    )
    fetch_queue.append(
        {"ok": True, "status_code": 200, "final_url": job1["url"], "duration_ms": 5}
    )
    await runner._execute_job(job1)

    first_watch = store.get_watch(watch["id"])
    assert first_watch is not None
    assert first_watch["baseline_job_id"] == job1["id"]
    assert first_watch["last_job_id"] == job1["id"]
    assert store.list_watch_changes() == []

    job2 = store.create_job(
        "https://example.com/item",
        mode="http",
        profile_id=profile["id"],
        watch_id=watch["id"],
    )
    fetch_queue.append(
        {"ok": True, "status_code": 200, "final_url": job2["url"], "duration_ms": 5}
    )
    await runner._execute_job(job2)

    second_watch = store.get_watch(watch["id"])
    assert second_watch is not None
    assert second_watch["baseline_job_id"] == job1["id"]
    assert second_watch["last_job_id"] == job2["id"]
    changes = store.list_watch_changes()
    assert len(changes) == 1
    assert changes[0]["previous_job_id"] == job1["id"]
    assert changes[0]["current_job_id"] == job2["id"]
    assert changes[0]["diff"] == [
        {"field": "price", "kind": "changed", "before": "$10", "after": "$15"}
    ]

    job3 = store.create_job(
        "https://example.com/item",
        mode="http",
        profile_id=profile["id"],
        watch_id=watch["id"],
    )
    fetch_queue.append(
        {
            "ok": False,
            "status_code": 500,
            "final_url": job3["url"],
            "html": "",
            "duration_ms": 5,
            "error": "upstream exploded",
        }
    )
    await runner._execute_job(job3)

    assert store.get_job(job3["id"])["status"] == "failed"
    final_watch = store.get_watch(watch["id"])
    assert final_watch is not None
    assert final_watch["last_job_id"] == job2["id"]
    assert len(store.list_watch_changes()) == 1
    assert offloaded_watch_calls
    assert all(tid != loop_thread for tid in offloaded_watch_calls)


def test_artifact_sweep_skips_protected_watch_baseline_and_last(tmp_path: Path):
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    for job_id in ("job_baseline", "job_last", "job_old"):
        artifacts.save_text(job_id, "content.md", f"# {job_id}")

    old_ts = time.time() - (40 * 86400)
    for job_id in ("job_baseline", "job_last", "job_old"):
        job_dir = tmp_path / "artifacts" / job_id
        os.utime(job_dir, (old_ts, old_ts))

    removed = artifacts.sweep_expired(
        retention_days=30,
        protected_job_ids={"job_baseline", "job_last"},
    )
    assert removed == 1
    assert artifacts.read_text("job_baseline", "content.md") == "# job_baseline"
    assert artifacts.read_text("job_last", "content.md") == "# job_last"
    assert artifacts.read_text("job_old", "content.md") is None







