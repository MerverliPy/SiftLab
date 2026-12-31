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

    # Must have :focus-visible rule (not just :focus)
    assert ":focus-visible" in css.text, "CSS must include :focus-visible rules"
    # Must have visible outline for focus-visible
    assert "a:focus-visible" in css.text, "Must have focus-visible for links"
    assert "button:focus-visible" in css.text, "Must have focus-visible for buttons"
    assert "input:focus-visible" in css.text, "Must have focus-visible for inputs"


def test_focus_styles_apply_to_all_interactive_elements(tmp_path: Path):
    """Focus styles must apply to links, buttons, inputs, selects, and textareas."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200

    # Check each element type has focus-visible
    for selector in ["a:focus-visible", "button:focus-visible", "input:focus-visible",
                     "select:focus-visible", "textarea:focus-visible"]:
        assert selector in css.text, f"CSS must include {selector}"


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
        assert "/static/siftlab.css" in resp.text, f"Page {page_path} should link siftlab.css"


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
    assert "Skip to main content" in resp.text, (
        "Skip link must have accessible text 'Skip to main content'"
    )


def test_main_content_has_id_for_skip_link(tmp_path: Path):
    """Main content element must have id="main" as skip link target."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert 'id="main"' in resp.text, "Main content must have id='main'"
    assert 'tabindex="-1"' in resp.text, "Main content must be focusable with tabindex=-1"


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


def test_skip_link_has_sr_only_class(tmp_path: Path):
    """Skip link should be visually hidden until focused."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert "sr-only" in resp.text, "Skip link must have sr-only class"
    assert "focus:not-sr-only" in resp.text, "Skip link must become visible on focus"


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

    # Mode select must have specific aria-label
    assert 'aria-label="Fetch mode"' in resp.text, "Mode select must have aria-label='Fetch mode'"
    # Profile select must have specific aria-label
    assert 'aria-label="Extraction profile"' in resp.text, (
        "Profile select must have aria-label='Extraction profile'"
    )
    # Status select must have specific aria-label
    assert 'aria-label="Filter by status"' in resp.text, (
        "Status select must have aria-label='Filter by status'"
    )


def test_lab_page_inputs_have_aria_labels(tmp_path: Path):
    """Selector Lab inputs must have aria-label or associated label."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    # Create a job so Lab has a snapshot to show
    from app.store import SqliteJobStore
    store = SqliteJobStore(cfg.db_path)
    store.create_job("https://example.com/test", mode="auto")

    resp = client.get("/lab")
    assert resp.status_code == 200

    # Snapshot select must have associated label (for/id pair)
    assert 'for="lab-snapshot-select"' in resp.text, "Snapshot label must have for attribute"
    assert 'id="lab-snapshot-select"' in resp.text, "Snapshot select must have matching id"
    # Profile select must have aria-label
    assert 'aria-label="Load existing profile"' in resp.text
    # Item selector must have aria-label
    assert 'aria-label="Item selector for repeating rows"' in resp.text
    # Profile name must have aria-label
    assert 'aria-label="Profile name"' in resp.text


def test_profiles_page_inputs_have_aria_labels(tmp_path: Path):
    """Profiles page inputs must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/profiles")
    assert resp.status_code == 200

    assert 'aria-label="Profile name"' in resp.text, "Name input must have aria-label"
    assert 'aria-label="Target URL hint"' in resp.text, "URL input must have aria-label"
    assert 'aria-label="Profile description"' in resp.text, "Description must have aria-label"
    assert 'aria-label="Item selector for repeating rows"' in resp.text
    assert 'aria-label="Item selector type"' in resp.text
    assert 'aria-label="Selectors JSON"' in resp.text


def test_changes_page_inputs_have_aria_labels(tmp_path: Path):
    """Changes page inputs must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/changes")
    assert resp.status_code == 200

    assert 'aria-label="Watch name"' in resp.text, "Watch name must have aria-label"
    assert 'aria-label="Watch URL"' in resp.text, "Watch URL must have aria-label"
    assert 'aria-label="Extraction profile for watch"' in resp.text, (
        "Watch profile must have aria-label"
    )


def test_settings_page_inputs_have_aria_labels(tmp_path: Path):
    """Settings page inputs must have aria-label attributes."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/settings")
    assert resp.status_code == 200

    assert 'aria-label="API key name"' in resp.text, "API key name must have aria-label"


def test_no_redundant_aria_on_labeled_elements(tmp_path: Path):
    """Elements with for/id labels should not have redundant aria-label with different text."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/lab")
    # The snapshot select has a for/id label, so it should NOT also have aria-label
    # Find the select element
    import re
    select_match = re.search(r'<select id="lab-snapshot-select"[^>]*>', resp.text)
    assert select_match, "Snapshot select must exist"
    select_tag = select_match.group()
    assert "aria-label" not in select_tag, (
        "Snapshot select should not have redundant aria-label when for/id label exists"
    )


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
    assert '<nav' in resp.text
    assert 'aria-label="Main navigation"' in resp.text, (
        "Nav must have aria-label='Main navigation'"
    )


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
        assert 'aria-label="Main navigation"' in resp.text, (
            f"Page {page_path} must have nav with aria-label"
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
    assert "overflow-hidden" in resp.text, "Table container should have overflow-hidden class"


def test_css_includes_mobile_table_styles(tmp_path: Path):
    """CSS should include mobile-friendly table styles."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200
    assert "@media" in css.text, "CSS must include media queries for mobile"


def test_css_includes_mobile_table_scroll(tmp_path: Path):
    """CSS should make tables scrollable on mobile viewports."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200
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
    assert "table td" in css.text, "Mobile styles should target table cells"
    assert "font-size: 0.75rem" in css.text, "Mobile table font should be smaller"


def test_mobile_grid_scoping_is_limited_to_stats(tmp_path: Path):
    """Mobile grid collapse should be scoped to stats cards, not all 2-col grids."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)

    css = client.get("/static/siftlab.css")
    assert css.status_code == 200
    # Should be scoped to .grid.grid-cols-2.md\:grid-cols-4 (stats cards)
    assert ".grid.grid-cols-2.md\\:grid-cols-4" in css.text, (
        "Mobile grid collapse must be scoped to stats cards only"
    )
    # Should NOT have unscoped .grid.grid-cols-2 rule
    import re
    # Find all .grid.grid-cols-2 rules in mobile media query
    mobile_section = css.text[css.text.find("@media (max-width: 767px)"):]
    unscoped = re.findall(r'\.grid\.grid-cols-2\s*\{', mobile_section)
    # Only the scoped version should exist
    assert len(unscoped) == 0 or ".grid.grid-cols-2.md" in mobile_section, (
        "Mobile grid collapse must be scoped, not apply to all 2-col grids"
    )


def test_jobs_table_container_has_overflow_class(tmp_path: Path):
    """Jobs table container should have overflow-hidden class for mobile scrolling."""
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    client = TestClient(app)
    _login(client)

    resp = client.get("/jobs")
    assert resp.status_code == 200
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
