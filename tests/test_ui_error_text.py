"""Display-only plain-language error wording (v0.6.0 release lane).

Stored ``error_summary`` values are consumed by the API, MCP tools and store
search, so nothing here may rewrite them: these tests pin translation to the UI
only, and require the raw summary to stay visible for diagnostics.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.error_text import plain_error_summary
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


def _client(tmp_path: Path) -> TestClient:
    app = create_app(_make_settings(tmp_path), start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"
    return client


def _submitted_error(resp_text: str) -> str:
    match = re.search(r'id="job-form-error"[^>]*>(.*?)</div>', resp_text, re.S)
    assert match, "Submission failure must render the inline error region"
    return re.sub(r"\s+", " ", match.group(1)).strip()


# ============================================================
# Unit: plain_error_summary
# ============================================================


def test_http_status_summaries_become_plain_language():
    plain = plain_error_summary("http_502")
    assert plain != "http_502"
    assert "502" in plain
    assert "HTTP" in plain
    # Every http_NNN follows the same shape.
    assert "404" in plain_error_summary("http_404")


def test_dns_summaries_become_plain_language():
    plain = plain_error_summary("DNS resolution failed for 'example.test': [Errno -2]")
    assert "could not be resolved" in plain.lower()
    assert "example.test" not in plain, "Host stays in the raw summary, not the plain one"


def test_disconnect_summary_becomes_plain_language():
    raw = "Server disconnected without sending a response."
    plain = plain_error_summary(raw)
    assert plain != raw
    assert "connection" in plain.lower()


def test_unknown_summaries_pass_through_unchanged():
    assert plain_error_summary("some custom failure") == "some custom failure"
    assert plain_error_summary("") == ""
    assert plain_error_summary(None) == ""


# ============================================================
# Integration: submission errors
# ============================================================


def test_dns_failure_submission_is_not_labeled_blocked(tmp_path: Path):
    """A typo'd domain must not be framed as a security block."""
    resp = _client(tmp_path).post(
        "/ui/jobs",
        data={"url": "http://does-not-exist.invalid/", "mode": "http",
              "profile_id": "", "wait_for_selector": ""},
    )

    assert resp.status_code == 400
    error = _submitted_error(resp.text)
    assert "Blocked:" not in error, "Resolution failures must not be labeled Blocked"
    assert "resolve the domain name" in error, "Must explain the resolution failure plainly"
    assert "does-not-exist.invalid" in error, "Keep the offending host visible"
    assert "typos" in error.lower(), "Offer the obvious next step"


def test_policy_block_submission_still_labeled_blocked(tmp_path: Path):
    """Genuine SSRF policy rejections keep the Blocked framing."""
    resp = _client(tmp_path).post(
        "/ui/jobs",
        data={"url": "http://192.168.1.1/", "mode": "http",
              "profile_id": "", "wait_for_selector": ""},
    )

    assert resp.status_code == 400
    error = _submitted_error(resp.text)
    assert "Blocked:" in error, "Policy rejections must keep the Blocked framing"


# ============================================================
# Integration: job detail rendering
# ============================================================


def test_failed_job_detail_shows_plain_text_and_keeps_raw(tmp_path: Path):
    """Next steps must be readable while the raw summary stays available."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/product", mode="auto")
    store.finish_job(job["id"], "failed", error_summary="http_502")

    resp = client.get(f"/jobs/{job['id']}")
    section = _section(resp.text, "next-steps")

    assert "http_502" in section, "Raw diagnostics must remain visible"
    assert "responded with an HTTP 502" in section, "Expected a human-readable HTTP 502 phrase"
    assert "site or its proxy" in section, "Plain-language explanation must appear"


def test_job_detail_status_line_uses_plain_wording(tmp_path: Path):
    """The status-panel error line also gets the plain rendering."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/product", mode="auto")
    store.finish_job(job["id"], "failed", error_summary="http_502")

    resp = client.get(f"/jobs/{job['id']}")
    assert "HTTP 502" in resp.text
    assert "http_502" in resp.text, "Raw summary stays visible for diagnostics"


def _section(html: str, element_id: str, length: int = 700) -> str:
    idx = html.find(f'id="{element_id}"')
    assert idx != -1, f"Missing element #{element_id}"
    return html[idx : idx + length]
