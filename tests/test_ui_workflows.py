"""Phase 2 UI tests: navigation, empty states, errors, watch/pruned clarity."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.artifacts import FileArtifactStore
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


def _client(tmp_path: Path) -> TestClient:
    app = create_app(_make_settings(tmp_path), start_background=False)
    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    return client


def _client_with_lab_job(tmp_path: Path) -> tuple[TestClient, str]:
    """Client plus a captured job so Selector Lab has a snapshot to show."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/article", mode="auto")
    return client, str(job["id"])


# ============================================================
# Coherent navigation and headings
# ============================================================


def test_every_page_has_exactly_one_h1(tmp_path: Path):
    """Each workflow page needs one top-level heading for screen reader navigation."""
    client = _client(tmp_path)
    job = SqliteJobStore(_make_settings(tmp_path).db_path).create_job(
        "https://example.com/article", mode="auto"
    )

    for page in ["/", "/jobs", "/lab", "/profiles", "/changes", "/settings",
                 f"/jobs/{job['id']}"]:
        resp = client.get(page)
        assert resp.status_code == 200, f"{page} should render"
        assert resp.text.count("<h1") == 1, f"{page} must have exactly one <h1>"


def test_workflow_pages_explain_themselves_under_the_heading(tmp_path: Path):
    """Jobs, Lab, profiles, changes and job detail need a plain-language subtitle."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/article", mode="auto")

    for page in ["/jobs", "/lab", "/profiles", "/changes", f"/jobs/{job['id']}"]:
        resp = client.get(page)
        after_h1 = resp.text.split("</h1>", 1)
        assert len(after_h1) == 2, f"{page} must close its h1"
        assert "<p" in after_h1[1][:300], (
            f"{page} needs a plain-language subtitle directly under its heading"
        )


def test_jobs_page_heading_explains_the_page(tmp_path: Path):
    """The jobs page heading must name the page in plain language."""
    resp = _client(tmp_path).get("/jobs")
    assert "<h1" in resp.text
    assert "Jobs" in resp.text.split("<h1", 1)[1][:200]


def test_job_detail_links_back_to_the_jobs_list(tmp_path: Path):
    """Job detail must offer a breadcrumb back to the jobs list."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/article", mode="auto")
    resp = client.get(f"/jobs/{job['id']}")

    assert resp.status_code == 200
    assert 'aria-label="Breadcrumb"' in resp.text, "Job detail needs a breadcrumb"
    assert 'href="/jobs"' in resp.text, "Breadcrumb must link to the jobs list"


# ============================================================
# Empty states and next actions
# ============================================================


def _section(html: str, element_id: str, length: int = 700) -> str:
    """Return the markup following an id anchor, for scoped assertions."""
    idx = html.find(f'id="{element_id}"')
    assert idx != -1, f"Missing element #{element_id}"
    return html[idx : idx + length]


def test_filtered_jobs_empty_state_offers_to_clear_filters(tmp_path: Path):
    """A filter that matches nothing must say so and offer a way back."""
    resp = _client(tmp_path).get("/jobs", params={"status": "failed"})

    section = _section(resp.text, "jobs-empty-filtered")
    assert "No jobs match" in section
    assert 'href="/jobs"' in section, "Filtered empty state must offer Clear filters"


def test_unfiltered_jobs_empty_state_points_at_the_start_form(tmp_path: Path):
    """With no jobs at all, the empty state must point at the form above."""
    resp = _client(tmp_path).get("/jobs")
    section = _section(resp.text, "jobs-empty")
    assert "No jobs yet" in section
    assert "jobs-empty-filtered" not in section


def test_empty_profiles_state_links_to_selector_lab(tmp_path: Path):
    """With no profiles, point users at the place where profiles are created."""
    resp = _client(tmp_path).get("/profiles")
    section = _section(resp.text, "profiles-empty", length=400)
    assert "No profiles yet" in section
    assert 'href="/lab"' in section, "Empty state must link to Selector Lab"


def test_empty_watches_state_explains_what_a_watch_does(tmp_path: Path):
    """With no watches, explain the feature instead of showing a bare sentence."""
    resp = _client(tmp_path).get("/changes")
    section = _section(resp.text, "watches-empty")
    assert "No watches yet" in section
    assert "check" in section.lower(), "Explain that a watch runs checks"
    assert "diff" in section.lower(), "Explain that checks produce diffs"


def test_empty_changes_state_explains_when_changes_appear(tmp_path: Path):
    """With no recorded changes, say what will populate the inbox."""
    resp = _client(tmp_path).get("/changes")
    section = _section(resp.text, "changes-empty")
    assert "No changes yet" in section
    assert "row_index=0" in section or "first row" in section.lower(), (
        "Empty state should restate the single-record diff scope"
    )


def test_lab_without_snapshots_points_at_the_jobs_page(tmp_path: Path):
    """Lab with no captured snapshot must link to the jobs page to create one."""
    resp = _client(tmp_path).get("/lab")
    section = _section(resp.text, "lab-empty")
    assert "Run a scrape" in section
    assert 'href="/jobs"' in section, "Empty state must link to the Jobs page"


# ============================================================
# Inline, accessible error feedback
# ============================================================


def test_job_create_failure_renders_the_jobs_page_with_inline_error(tmp_path: Path):
    """A rejected scrape submission must return the jobs page with an alert region."""
    client = _client(tmp_path)
    client.headers["Origin"] = "http://testserver"

    resp = client.post("/ui/jobs", data={"url": "https://example.com", "mode": "bogus"})

    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("text/html")
    error_tag = re.search(r"<[^>]*id=\"job-form-error\"[^>]*>", resp.text)
    assert error_tag, "Failure must land in an inline region"
    assert 'role="alert"' in error_tag.group(), (
        "Inline error must be announced to screen readers"
    )
    assert "Invalid fetch mode" in resp.text
    # The page must still be the full jobs page, not a bare fragment.
    assert "Jobs" in resp.text and 'action="/ui/jobs"' in resp.text


def test_ui_pages_do_not_use_window_alert(tmp_path: Path):
    """Errors must render inline; window.alert is inaccessible and blocks the page."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/article", mode="auto")
    pages = ["/jobs", "/lab", "/profiles", "/changes", "/settings", f"/jobs/{job['id']}"]
    for page in pages:
        resp = client.get(page)
        assert resp.status_code == 200
        assert "alert(" not in resp.text, f"{page} must not call window.alert()"


def test_changes_page_has_watch_error_alert_region(tmp_path: Path):
    """Watch actions must report failures into a role=alert region."""
    resp = _client(tmp_path).get("/changes")
    match = re.search(r"<[^>]*id=\"watch-error\"[^>]*>", resp.text)
    assert match, "Changes page needs a #watch-error region"
    assert 'role="alert"' in match.group()


def test_profiles_page_has_profile_error_alert_region(tmp_path: Path):
    """Profile save/delete failures must report into a role=alert region."""
    resp = _client(tmp_path).get("/profiles")
    match = re.search(r"<[^>]*id=\"profile-error\"[^>]*>", resp.text)
    assert match, "Profiles page needs a #profile-error region"
    assert 'role="alert"' in match.group()


def test_lab_page_has_lab_error_alert_region(tmp_path: Path):
    """Lab actions must report failures into a role=alert region."""
    resp = _client(tmp_path).get("/lab")
    match = re.search(r"<[^>]*id=\"lab-error\"[^>]*>", resp.text)
    assert match, "Lab page needs a #lab-error region"
    assert 'role="alert"' in match.group()


# ============================================================
# Job detail: next steps, downloads, pruned and missing jobs
# ============================================================


def test_missing_job_page_is_html_404_with_next_actions(tmp_path: Path):
    """A pruned or unknown job id must render an explanatory HTML page, not JSON."""
    resp = _client(tmp_path).get("/jobs/999999")

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("text/html")
    section = _section(resp.text, "job-missing", length=700)
    assert "retention" in section.lower(), "Explain that retention removes jobs"
    assert 'href="/jobs"' in section, "Offer a way back to the jobs list"


def test_running_job_detail_promises_no_results(tmp_path: Path):
    """While a job is active, say what is happening instead of implying output."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/article", mode="auto")

    resp = client.get(f"/jobs/{job['id']}")
    section = _section(resp.text, "next-steps")
    assert "Waiting" in section or "waiting" in section
    assert "Re-run" not in section, "No re-run advice while the job is active"


def test_blocked_job_detail_explains_the_block_and_suggests_next_steps(tmp_path: Path):
    """Blocked jobs must state the observed reason and suggest honest next steps."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/product", mode="auto")
    store.finish_job(job["id"], "blocked", error_summary="HTTP 403 from origin")

    resp = client.get(f"/jobs/{job['id']}")
    section = _section(resp.text, "next-steps")
    assert "HTTP 403" in section, "The observed reason must be shown"
    assert "mode" in section.lower(), "Suggest trying a different fetch mode"
    assert "anti-bot" in section.lower() or "does not bypass" in section.lower(), (
        "Do not imply blocked sites can be bypassed"
    )


def test_failed_job_detail_suggests_checking_the_url_and_rerunning(tmp_path: Path):
    """Failed jobs must point at the URL and the existing re-run action."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/gone", mode="http")
    store.finish_job(job["id"], "failed", error_summary="DNS resolution failed")

    resp = client.get(f"/jobs/{job['id']}")
    section = _section(resp.text, "next-steps")
    assert "DNS resolution failed" in section
    assert "URL" in section
    assert "Re-run" in section


def test_completed_job_detail_labels_preview_and_downloads(tmp_path: Path):
    """Results must be split into a preview area and clearly labeled downloads."""
    client = _client(tmp_path)
    cfg = _make_settings(tmp_path)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://example.com/article", mode="auto")
    artifacts.save_text(job["id"], "content.md", "# Title\n\nBody")
    store.finish_job(job["id"], "completed")

    resp = client.get(f"/jobs/{job['id']}")
    downloads = _section(resp.text, "downloads", length=1500)
    for name in ("markdown", "json", "csv", "html"):
        assert f'/artifacts/{name}' in downloads, f"Downloads must include {name}"
    assert "Download" in downloads, "Download actions must be labeled"
    assert "Preview" in resp.text, "Artifact viewer must be labeled as a preview"


def test_completed_job_with_pruned_artifacts_explains_retention(tmp_path: Path):
    """A finished job whose artifacts are gone must say so instead of 'not yet'."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/article", mode="auto")
    store.finish_job(job["id"], "completed")

    resp = client.get(f"/jobs/{job['id']}")
    section = _section(resp.text, "next-steps")
    assert "retention" in section.lower(), "Explain why results are missing"
    assert "Re-run" in section, "Offer a way to get results again"
    assert "No Markdown captured yet." not in resp.text
    assert 'id="downloads"' not in resp.text, (
        "Download links must be hidden when there is nothing to download"
    )


# ============================================================
# Watch diff scope and pruned job references
# ============================================================


def test_changes_page_states_what_watch_diffs_compare(tmp_path: Path):
    """The changes page must state the row_index=0 diff scope up front."""
    resp = _client(tmp_path).get("/changes")
    section = _section(resp.text, "watch-scope", length=800)

    assert "row_index=0" in section, "State the compared row explicitly"
    assert "not compared" in section.lower(), "State what is left out of diffs"
    assert "snapshot" in section.lower(), "Explain that a baseline snapshot is pinned"


def test_watch_rows_mark_pruned_job_references(tmp_path: Path):
    """Baseline/last job ids that no longer exist must be marked, not linked."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/product", mode="auto")
    watch = store.create_watch(
        name="Price watch",
        url="https://example.com/product",
        baseline_job_id=str(job["id"]),
    )
    store.update_watch_jobs(watch["id"], last_job_id="999999")

    resp = client.get("/changes")
    section = _section(resp.text, f'watch-{watch["id"]}', length=900)

    assert f'href="/jobs/{job["id"]}"' in section, "Existing job reference must link"
    assert "999999 (pruned)" in section, "Missing job reference must say pruned"
    assert '<a href="/jobs/999999"' not in resp.text, "Pruned reference must not be a link"


def test_lab_preserves_snapshot_first_behavior(tmp_path: Path):
    """Selector Lab must keep advertising that it tests against a saved snapshot."""
    resp = _client(tmp_path).get("/lab")
    text = resp.text.lower()
    assert "snapshot-first" in text
    assert "without re-fetching" in text, "Lab must not imply it re-fetches pages"


# ============================================================
# Responsive header, Lab control labels, and poll-safe scripts
# ============================================================


def test_header_groups_can_wrap_on_narrow_screens(tmp_path: Path):
    """The brand/nav and status groups must wrap instead of overflowing at 375px."""
    resp = _client(tmp_path).get("/jobs")

    assert '<div class="flex items-center gap-6 flex-wrap">' in resp.text, (
        "Brand and nav group must be allowed to wrap"
    )
    nav_match = re.search(r"<nav[^>]*>", resp.text)
    assert nav_match and "flex-wrap" in nav_match.group(), (
        "Main navigation links must wrap on narrow screens"
    )
    assert '<div class="flex items-center gap-3 text-xs flex-wrap">' in resp.text, (
        "Status group must wrap on narrow screens"
    )


def test_lab_selector_row_controls_are_labeled(tmp_path: Path):
    """Dynamically generated Lab row controls need accessible names."""
    client, _job_id = _client_with_lab_job(tmp_path)
    resp = client.get("/lab")
    text = resp.text

    for label in (
        'aria-label="Field name"',
        'aria-label="Field selector"',
        'aria-label="Field type"',
        'aria-label="Field attribute"',
    ):
        assert label in text, f"Lab row controls missing {label}"
    assert 'aria-label="Raw selectors JSON"' in text, "Raw JSON textarea needs a label"


def test_job_detail_polling_script_has_no_redeclarable_bindings(tmp_path: Path):
    """htmx re-executes the detail script on every poll; `let` would throw."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/article", mode="auto")

    resp = client.get(f"/jobs/{job['id']}")
    assert "var activeArtifactTab" in resp.text
    assert "let activeArtifactTab" not in resp.text, (
        "Top-level `let` breaks when htmx re-runs the script"
    )


def test_rejected_submission_moves_the_url_off_the_post_endpoint(tmp_path: Path):
    """A rejected submission renders at POST /ui/jobs; correct the URL so a
    refresh re-GETs the page instead of offering to re-submit the form."""
    resp = _client(tmp_path).get("/jobs")
    assert "location.pathname === '/ui/jobs'" in resp.text
    assert "history.replaceState" in resp.text


def test_long_error_tokens_wrap_instead_of_widening_the_page(tmp_path: Path):
    """Paths and codes in error text must wrap at phone widths, not overflow."""
    client = _client(tmp_path)
    store = SqliteJobStore(_make_settings(tmp_path).db_path)
    job = store.create_job("https://example.com/product", mode="auto")
    store.finish_job(
        job["id"],
        "failed",
        error_summary="BrowserType.launch: Executable doesn't exist at "
        "/home/calvin/.cache/ms-playwright/chromium_headless_shell-1260/"
        "chrome-headless-shell-linux64/chrome-headless-shell",
    )

    resp = client.get(f"/jobs/{job['id']}")
    assert 'id="next-steps"' in resp.text
    next_steps_tag = re.search(r'<div[^>]*id="next-steps"[^>]*>', resp.text)
    assert next_steps_tag and "wrap-anywhere" in next_steps_tag.group(), (
        "next-steps must opt into wrapping long tokens"
    )
    status_line = re.search(r'<div[^>]*mt-1[^>]*>', resp.text)
    assert status_line and "wrap-anywhere" in status_line.group(), (
        "The status-panel error line must opt into wrapping long tokens"
    )
    assert ".wrap-anywhere" in _client(tmp_path).get("/static/siftlab.css").text, (
        "The wrap-anywhere utility must exist in the stylesheet"
    )


def test_css_lets_form_controls_shrink_and_stacks_lab_rows_on_mobile(tmp_path: Path):
    """Intrinsic input widths must not push the page wider than the viewport."""
    css = _client(tmp_path).get("/static/siftlab.css").text

    assert re.search(
        r"input,\s*select,\s*textarea\s*\{[^}]*min-width: 0", css
    ), "Form controls need min-width: 0 so grid/flex items can shrink"

    mobile = css[css.find("@media (max-width: 767px)") :]
    assert ".lab-sel-row" in mobile, "Selector Lab rows must adapt on narrow screens"
    assert "grid-template-columns: 1fr" in mobile, (
        "Lab rows should stack into one column on mobile"
    )


def test_lab_output_wraps_and_action_row_flows_on_narrow_screens(tmp_path: Path):
    """Unwrappable Lab content must not widen the page at 375px."""
    client, _job_id = _client_with_lab_job(tmp_path)
    text = client.get("/lab").text

    output_tag = re.search(r"<pre[^>]*id=\"lab-output\"[^>]*>", text)
    assert output_tag, "Lab output panel missing"
    assert "whitespace-pre-wrap" in output_tag.group(), (
        "Lab output must wrap instead of forcing horizontal scroll"
    )

    assert '<div class="flex flex-wrap gap-2">' in text, (
        "Lab test/save actions must wrap on narrow screens"
    )
