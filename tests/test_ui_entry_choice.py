"""TDD tests for guided entry choice on Jobs page."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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


def _login(client: TestClient) -> None:
    client.post("/login", data={"password": "test-password"})


# ============================================================
# Guided Entry Choice Tests
# ============================================================


def test_jobs_page_includes_entry_choice(tmp_path: Path):
    """Jobs page must include guided entry choice between immediate and structured paths."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert resp.status_code == 200
    assert 'id="entry-choice"' in resp.text, "Jobs page must include entry choice component"
    assert 'role="region"' in resp.text, "Entry choice must have region role"
    assert 'aria-label="Choose extraction path"' in resp.text


def test_entry_choice_has_two_paths(tmp_path: Path):
    """Entry choice must offer both immediate output and structured extraction paths."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Immediate path card
    assert 'data-path="immediate"' in resp.text, "Must have immediate path card"
    assert "Get Clean Output" in resp.text, "Immediate path must have title"
    # Structured path card
    assert 'data-path="structured"' in resp.text, "Must have structured path card"
    assert "Extract Specific Fields" in resp.text, "Structured path must have title"


def test_entry_choice_explains_paths_in_plain_language(tmp_path: Path):
    """Entry choice must explain what each path does in plain language."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Immediate path explanation - should mention clean/readable content
    assert "clean, readable content" in resp.text, (
        "Immediate path should explain it produces clean output"
    )
    # Structured path explanation - should mention extracting fields
    assert "Define exactly what to extract" in resp.text, (
        "Structured path should explain it extracts specific fields"
    )
    # Both should have "Best for" use cases
    assert resp.text.count("Best for:") >= 2, "Both paths should have use case examples"


def test_entry_choice_defaults_to_immediate(tmp_path: Path):
    """Entry choice should default to immediate output path for beginners."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Immediate form should be visible (not hidden)
    assert 'id="form-immediate"' in resp.text
    # Check that immediate form does NOT have the hidden class
    import re
    form_match = re.search(r'<form id="form-immediate"[^>]*>', resp.text)
    assert form_match, "Immediate form must exist"
    assert "hidden" not in form_match.group(), "Immediate form should be visible by default"
    # Structured form should be hidden
    struct_match = re.search(r'<form id="form-structured"[^>]*>', resp.text)
    assert struct_match, "Structured form must exist"
    assert "hidden" in struct_match.group(), "Structured form should be hidden by default"


def test_entry_choice_links_to_selector_lab(tmp_path: Path):
    """Structured extraction path must link to Selector Lab."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert 'href="/lab"' in resp.text, "Structured path must link to Selector Lab"
    assert "Open Selector Lab" in resp.text


def test_entry_choice_preserves_advanced_controls(tmp_path: Path):
    """Entry choice must preserve access to advanced controls on both paths."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Both forms should have mode select
    assert resp.text.count('name="mode"') >= 2, "Both forms must have mode select"
    # Both forms should have profile select (in advanced options)
    assert resp.text.count('name="profile_id"') >= 2, "Both forms must have profile select"
    # Both forms should have wait_for_selector
    assert resp.text.count('name="wait_for_selector"') >= 2, "Both forms must have wait_for_selector"
    # Advanced options should be collapsible (details element)
    assert "details" in resp.text.lower(), "Advanced options should be collapsible"
    assert "Advanced options" in resp.text


def test_entry_choice_is_keyboard_accessible(tmp_path: Path):
    """Entry choice must be keyboard accessible with proper focus states."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Cards should have tabindex="0" for keyboard focus
    assert 'tabindex="0"' in resp.text, "Entry cards must be focusable"
    # Cards should have role="button"
    assert 'role="button"' in resp.text, "Entry cards must have button role"
    # Cards should have aria-label
    assert 'aria-label="Immediate output' in resp.text, "Immediate card must have aria-label"
    assert 'aria-label="Structured extraction' in resp.text, "Structured card must have aria-label"
    # JavaScript should handle Enter/Space keys
    assert "keydown" in resp.text, "Must have keyboard event handler"
    assert "Enter" in resp.text, "Must handle Enter key"
    assert "Space" in resp.text or " " in resp.text, "Must handle Space key"


def test_entry_choice_has_visual_distinction(tmp_path: Path):
    """Entry choice paths must be visually distinct cards."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Should have entry-path class on both cards
    assert resp.text.count("entry-path") >= 2, "Both cards must have entry-path class"
    # Active card should have border-accent
    assert "border-accent" in resp.text, "Active card should have accent border"


def test_immediate_path_form_submits_to_ui_jobs(tmp_path: Path):
    """Immediate path form must submit to /ui/jobs endpoint."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Both forms should post to /ui/jobs
    assert resp.text.count('action="/ui/jobs"') >= 2, "Both forms must submit to /ui/jobs"
    assert 'method="post"' in resp.text


def test_entry_choice_visible_with_existing_jobs(tmp_path: Path):
    """Entry choice should remain visible when user has existing jobs."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    # Create a job first
    store = SqliteJobStore(cfg.db_path)
    store.create_job("https://example.com/test", mode="auto")

    resp = client.get("/jobs")
    # Entry choice should still be visible
    assert 'id="entry-choice"' in resp.text, "Entry choice should remain visible with existing jobs"
    # Jobs list should be present (either table or empty state)
    assert "jobs" in resp.text.lower(), "Jobs section should be present"


def test_forms_do_not_use_unused_path_field(tmp_path: Path):
    """Forms should not include unused path field that backend ignores."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # The path hidden input was removed because backend doesn't use it
    assert 'name="path"' not in resp.text, "Forms should not include unused path field"


def test_stealth_mode_description_is_neutral(tmp_path: Path):
    """Stealth mode description should not imply bypassing protections."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Should not claim stealth bypasses protected sites
    assert "for protected sites" not in resp.text, (
        "Stealth mode should not imply bypassing site protections"
    )
    # Should just say "Stealth"
    assert ">Stealth<" in resp.text or "Stealth</option>" in resp.text


def test_immediate_path_does_not_guarantee_output(tmp_path: Path):
    """Immediate path should not guarantee clean Markdown output."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Should not say "ready to use" (implies guarantee)
    assert "ready to use" not in resp.text, (
        "Should not guarantee output is ready to use"
    )
    # Should say "extract" instead of "give you"
    assert "extract its main content" in resp.text, (
        "Should describe extraction without guarantee"
    )
