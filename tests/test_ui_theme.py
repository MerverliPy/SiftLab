"""TDD tests for the light theme: tokens, toggle, bootstrap script, and contrast."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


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


def _css(tmp_path: Path) -> str:
    resp = _client(tmp_path).get("/static/siftlab.css")
    assert resp.status_code == 200
    return resp.text


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.strip().lstrip("#")
    assert len(value) in (3, 6), f"Expected hex color, got {value!r}"
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    channels = []
    for raw in rgb:
        c = raw / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG 2.1 contrast ratio between two hex colors (independent reference formula)."""
    lum_a = _relative_luminance(_hex_to_rgb(fg))
    lum_b = _relative_luminance(_hex_to_rgb(bg))
    lighter, darker = max(lum_a, lum_b), min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


# ============================================================
# Light theme tokens
# ============================================================


def test_css_defines_light_theme_scope_with_distinct_tokens(tmp_path: Path):
    """CSS must define a [data-theme=light] scope that overrides the dark tokens."""
    css = _css(tmp_path)

    assert '[data-theme="light"]' in css, "CSS must include a light theme scope"
    assert "color-scheme: light" in css, "Light theme must set color-scheme: light"

    light_block_match = re.search(
        r'\[data-theme="light"\]\s*\{([^}]*)\}', css
    )
    assert light_block_match, "Light theme token block must exist"
    light_block = light_block_match.group(1)

    for token in ("--canvas", "--panel", "--card", "--line", "--accent"):
        assert token in light_block, f"Light theme must override {token}"

    # Light tokens must differ from the dark defaults.
    dark_block = re.search(r":root\s*\{([^}]*)\}", css).group(1)
    for token in ("--canvas", "--panel", "--card", "--line"):
        dark_val = re.search(re.escape(token) + r":\s*(#\w+)", dark_block).group(1)
        light_val = re.search(re.escape(token) + r":\s*(#\w+)", light_block).group(1)
        assert dark_val != light_val, f"{token} must change in the light theme"


def test_css_overrides_dark_only_utility_classes_in_light_theme(tmp_path: Path):
    """Hardcoded dark-theme colors must be overridden inside the light scope."""
    css = _css(tmp_path)

    required_overrides = [
        '[data-theme="light"] body',
        '[data-theme="light"] .text-white',
        '[data-theme="light"] .bg-emerald-950',
        '[data-theme="light"] .bg-amber-950',
        '[data-theme="light"] .bg-rose-950',
        '[data-theme="light"] .artifact-tab',
    ]
    for selector in required_overrides:
        assert selector in css, f"Missing light theme override for {selector}"


def test_light_theme_contrast_meets_wcag_aa(tmp_path: Path):
    """Body text, muted text, and status badges must reach 4.5:1 on light surfaces."""
    css = _css(tmp_path)

    light_block = re.search(r'\[data-theme="light"\]\s*\{([^}]*)\}', css).group(1)
    tokens = dict(re.findall(r"(--[\w-]+):\s*(#\w+)", light_block))
    body_color = re.search(
        r'\[data-theme="light"\]\s+body\s*\{([^}]*)\}', css
    ).group(1)
    body_text = re.search(r"color:\s*(#\w+)", body_color).group(1)

    # Primary body text on the page canvas.
    assert contrast_ratio(body_text, tokens["--canvas"]) >= 4.5, "body text fails AA"
    # Muted helper text on panels.
    muted = re.search(
        r'\[data-theme="light"\]\s+\.text-slate-400\s*\{([^}]*)\}', css
    ).group(1)
    muted_text = re.search(r"color:\s*(#\w+)", muted).group(1)
    assert contrast_ratio(muted_text, tokens["--panel"]) >= 4.5, "muted text fails AA"

    # Status badges: text color on its own badge background.
    for badge in ("emerald", "amber", "rose", "sky"):
        text_match = re.search(
            rf'\[data-theme="light"\]\s+\.text-{badge}-300\s*\{{([^}}]*)\}}', css
        )
        bg_match = re.search(
            rf'\[data-theme="light"\]\s+\.bg-{badge}-950\s*\{{([^}}]*)\}}', css
        )
        assert text_match and bg_match, f"Missing light overrides for {badge} badge"
        fg = re.search(r"color:\s*(#\w+)", text_match.group(1)).group(1)
        bg = re.search(r"background-color:\s*(#\w+)", bg_match.group(1)).group(1)
        assert contrast_ratio(fg, bg) >= 4.5, f"{badge} badge fails AA"


# ============================================================
# Theme bootstrap and toggle
# ============================================================


def test_base_template_bootstraps_theme_before_render(tmp_path: Path):
    """An inline head script must pick the stored or system theme before paint."""
    resp = _client(tmp_path).get("/jobs")
    assert resp.status_code == 200

    text = resp.text
    assert "data-theme" in text, "html element must carry a data-theme attribute"
    assert "localStorage" in text, "Theme choice must persist in localStorage"
    assert "prefers-color-scheme" in text, "Theme must fall back to system preference"
    # Bootstrap must run inside <head>, before the body renders.
    assert text.index("localStorage") < text.index("</head>")


def test_header_has_theme_toggle_with_accessible_name(tmp_path: Path):
    """The header must expose a keyboard-reachable theme toggle button."""
    resp = _client(tmp_path).get("/jobs")
    assert resp.status_code == 200

    match = re.search(r'<button[^>]*id="theme-toggle"[^>]*>', resp.text)
    assert match, "Header must include a #theme-toggle button"
    tag = match.group()
    assert "aria-label" in tag or "theme" in tag.lower(), (
        "Theme toggle must have an accessible name mentioning the theme"
    )
    assert "type=" in tag, "Toggle button must declare its type"
    assert "aria-pressed" not in tag, (
        "A pressed state would contradict the action-oriented label "
        "('Switch to light theme' while light is active)"
    )


def test_theme_toggle_updates_accessible_label(tmp_path: Path):
    """The toggle script must keep the button label in sync with the active theme."""
    css_resp = _client(tmp_path).get("/jobs")
    script = css_resp.text
    assert "theme-toggle" in script
    # The label should be written by script so it always describes the next action.
    assert re.search(
        r"theme-toggle[\s\S]{0,400}aria-label", script
    ), "Script must set the toggle's aria-label"
