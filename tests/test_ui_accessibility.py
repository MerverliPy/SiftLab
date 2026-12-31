"""TDD tests for UI accessibility: focus indicators, skip navigation, aria-labels, and nav roles."""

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
# Focus Indicator Tests
# ============================================================


def test_css_includes_visible_focus_indicator(tmp_path: Path):
    """CSS must define a visible focus style for interactive elements."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200

    # Should have a focus rule with visible outline or border
    assert ":focus" in css.text, "CSS must include :focus rules"
    # Check for outline or border changes on focus
    assert "outline" in css.text or "border-color" in css.text, (
        "Focus style must change outline or border-color for visibility"
    )


def test_all_pages_include_focus_styles(tmp_path: Path):
    """Every page should have focusable elements with visible focus styles."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    pages = ["/", "/jobs", "/lab", "/profiles", "/changes", "/settings"]
    for page_path in pages:
        resp = client.get(page_path)
        assert resp.status_code == 200, f"Page {page_path} should return 200"
        # CSS is linked in head
        assert 'rel="stylesheet"' in resp.text, f"Page {page_path} should link CSS"


# ============================================================
# Skip Navigation Tests
# ============================================================


def test_base_template_includes_skip_link(tmp_path: Path):
    """Base template must include a skip-to-content link for keyboard users."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert resp.status_code == 200
    # Skip link should point to main content
    assert 'href="#main"' in resp.text, "Skip link must point to #main"
    assert "Skip to" in resp.text or "skip" in resp.text.lower(), (
        "Skip link should have accessible text like 'Skip to main content'"
    )


def test_main_content_has_id_for_skip_link(tmp_path: Path):
    """Main content element must have id="main" as skip link target."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert 'id="main"' in resp.text, "Main content must have id='main'"


def test_skip_link_is_first_focusable_element(tmp_path: Path):
    """Skip link should appear before other focusable elements in DOM order."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Skip link should appear before nav links
    skip_pos = resp.text.find('href="#main"')
    nav_pos = resp.text.find("<nav")
    assert skip_pos != -1, "Skip link must exist"
    assert nav_pos != -1, "Nav must exist"
    assert skip_pos < nav_pos, "Skip link must appear before nav in DOM"


# ============================================================
# ARIA Label Tests
# ============================================================


def test_jobs_page_selects_have_aria_labels(tmp_path: Path):
    """Jobs page selects must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert resp.status_code == 200

    # Mode select
    assert 'aria-label' in resp.text, "Selects must have aria-label"
    # Check specific selects have labels
    assert 'name="mode"' in resp.text
    assert 'name="profile_id"' in resp.text
    assert 'name="status"' in resp.text


def test_lab_page_inputs_have_aria_labels(tmp_path: Path):
    """Selector Lab inputs must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/lab")
    assert resp.status_code == 200

    # Snapshot select should have label
    assert 'name="job_id"' in resp.text
    assert "aria-label" in resp.text or 'for="lab' in resp.text, (
        "Lab inputs must have aria-label or associated label"
    )


def test_profiles_page_selects_have_aria_labels(tmp_path: Path):
    """Profiles page selects must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/profiles")
    assert resp.status_code == 200

    # item_selector_type select
    assert 'name="item_selector_type"' in resp.text
    assert "aria-label" in resp.text, "Selects must have aria-label"


def test_changes_page_selects_have_aria_labels(tmp_path: Path):
    """Changes page selects must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/changes")
    assert resp.status_code == 200

    # watch-profile select
    assert 'id="watch-profile"' in resp.text
    assert "aria-label" in resp.text, "Selects must have aria-label"


def test_settings_page_inputs_have_aria_labels(tmp_path: Path):
    """Settings page inputs must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/settings")
    assert resp.status_code == 200

    assert "aria-label" in resp.text, "Inputs must have aria-label"


# ============================================================
# Navigation Role Tests
# ============================================================


def test_nav_element_has_navigation_role(tmp_path: Path):
    """Nav element must have role='navigation' for screen readers."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert 'role="navigation"' in resp.text, "Nav must have role='navigation'"


def test_nav_element_has_aria_label(tmp_path: Path):
    """Nav element must have aria-label describing its purpose."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Find nav with aria-label
    assert '<nav' in resp.text
    # Should have aria-label on or near nav
    assert "aria-label" in resp.text, "Nav should have aria-label"


def test_all_pages_have_navigation_role(tmp_path: Path):
    """All pages should include navigation with proper ARIA role."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    pages = ["/", "/jobs", "/lab", "/profiles", "/changes", "/settings"]
    for page_path in pages:
        resp = client.get(page_path)
        assert resp.status_code == 200
        assert 'role="navigation"' in resp.text, (
            f"Page {page_path} must have nav with role='navigation'"
        )


# ============================================================
# Table Overflow Tests (Responsive)
# ============================================================


def test_jobs_table_has_responsive_class(tmp_path: Path):
    """Jobs table container should have overflow handling for mobile."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    # Table should be in a container that handles overflow
    assert "overflow" in resp.text, "Table container should handle overflow"


def test_css_includes_mobile_table_styles(tmp_path: Path):
    """CSS should include mobile-friendly table styles."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200
    # Should have media query for mobile
    assert "@media" in css.text, "CSS must include media queries for mobile"


def test_css_includes_mobile_table_scroll(tmp_path: Path):
    """CSS should make tables scrollable on mobile viewports."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200
    # Should have mobile media query with table overflow handling
    assert "@media (max-width: 767px)" in css.text, "CSS must include mobile media query"
    assert "overflow-x: auto" in css.text, "Tables should be horizontally scrollable on mobile"
    assert ":has(table)" in css.text, "Scroll container should target table parents"


def test_css_includes_mobile_compact_tables(tmp_path: Path):
    """CSS should compact table cells on mobile."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200
    # Should have compact padding and font size for mobile
    assert "table td" in css.text, "Mobile styles should target table cells"
    assert "font-size: 0.75rem" in css.text, "Mobile table font should be smaller"


def test_jobs_table_container_has_overflow_class(tmp_path: Path):
    """Jobs table container should have overflow-hidden class for mobile scrolling."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert resp.status_code == 200
    # Table should be wrapped in overflow-hidden container
    assert "overflow-hidden" in resp.text, "Table container should have overflow-hidden class"


def test_profiles_table_container_has_overflow_class(tmp_path: Path):
    """Profiles table container should have overflow-hidden class for mobile scrolling."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/profiles")
    assert resp.status_code == 200
    assert "overflow-hidden" in resp.text, "Table container should have overflow-hidden class"
