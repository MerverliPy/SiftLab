"""TDD tests for generic Selector Lab starter patterns.

The patterns must only use profile features that already exist, and each
example must extract the expected values from a representative page.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.artifacts import FileArtifactStore
from app.config import Settings
from app.main import create_app
from app.starter_patterns import (
    STARTER_PATTERNS,
    SUPPORTED_FIELD_KEYS,
    SUPPORTED_ITEM_SELECTOR_TYPES,
    SUPPORTED_SELECTOR_TYPES,
)
from app.store import SqliteJobStore

# A representative page covering every starter pattern: a heading, meta tags,
# a main region, a nav link list, figures with images, and a data table.
REPRESENTATIVE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <title>Widget Pro — Example Shop</title>
  <meta name="description" content="A representative product page used by the starter pattern tests.">
  <link rel="canonical" href="https://shop.example/widget-pro">
</head>
<body>
  <header>
    <nav>
      <ul class="links">
        <li><a href="/home">Home</a></li>
        <li><a href="/pricing">Pricing</a></li>
      </ul>
    </nav>
  </header>
  <main>
    <h1>Widget Pro</h1>
    <p>Long description of the widget that a reader would paste into a document.</p>
    <figure><img src="/img/widget-front.jpg" alt="Widget front view"></figure>
    <figure><img src="/img/widget-back.jpg" alt="Widget back view"></figure>
    <table class="products">
      <tbody>
        <tr><td>Widget</td><td>$10</td></tr>
        <tr><td>Gadget</td><td>$12</td></tr>
        <tr><td>Doohickey</td><td>$9</td></tr>
      </tbody>
    </table>
  </main>
</body>
</html>
"""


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


def _client_with_snapshot(tmp_path: Path) -> tuple[TestClient, str]:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg, start_background=False)
    store = SqliteJobStore(cfg.db_path)
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    job = store.create_job("https://shop.example/widget-pro", mode="http")
    artifacts.save_text(job["id"], "raw.html", REPRESENTATIVE_HTML)

    client = TestClient(app)
    client.post("/login", data={"password": "test-password"})
    client.headers["Origin"] = "http://testserver"
    return client, str(job["id"])


def _pattern(key: str) -> dict:
    for pattern in STARTER_PATTERNS:
        if pattern["key"] == key:
            return pattern
    raise AssertionError(f"Unknown starter pattern {key!r}")


# ============================================================
# Pattern definitions only use existing profile features
# ============================================================


def test_starter_patterns_are_generic_and_uniquely_keyed():
    """Patterns must be site-agnostic and addressable by a stable key."""
    keys = [p["key"] for p in STARTER_PATTERNS]
    assert len(keys) == len(set(keys)), "Pattern keys must be unique"
    for key in keys:
        assert key.islower() and "_" in key, f"Key {key} should be snake_case"

    for pattern in STARTER_PATTERNS:
        assert pattern["label"], "Every pattern needs a label"
        assert pattern["description"], "Every pattern needs a description"
        assert pattern["selectors"], "Every pattern needs at least one selector"


def test_starter_patterns_only_use_supported_profile_features():
    """No pattern may depend on a selector feature the extractor does not have."""
    pattern_keys = {"key", "label", "description", "selectors",
                    "item_selector", "item_selector_type"}
    for pattern in STARTER_PATTERNS:
        extra = set(pattern) - pattern_keys
        assert not extra, f"{pattern['key']} uses unknown keys {extra}"

        for spec in pattern["selectors"]:
            unknown = set(spec) - SUPPORTED_FIELD_KEYS
            assert not unknown, f"{pattern['key']} uses unknown selector keys {unknown}"
            assert spec["type"] in SUPPORTED_SELECTOR_TYPES, (
                f"{pattern['key']} uses unsupported selector type {spec['type']}"
            )
            assert spec["name"] and spec["selector"], (
                f"{pattern['key']} has an empty name or selector"
            )

        if pattern["item_selector"]:
            assert pattern["item_selector_type"] in SUPPORTED_ITEM_SELECTOR_TYPES
        else:
            assert pattern["item_selector_type"] is None, (
                f"{pattern['key']} sets item_selector_type without item_selector"
            )


def test_lab_page_offers_the_starter_pattern_picker(tmp_path: Path):
    """Selector Lab must expose the starter patterns as a labeled picker."""
    client, _job_id = _client_with_snapshot(tmp_path)
    resp = client.get("/lab")

    assert resp.status_code == 200
    assert 'id="lab-starter-select"' in resp.text, "Missing starter pattern picker"
    assert 'aria-label="Starter pattern"' in resp.text, "Picker needs an accessible name"
    for pattern in STARTER_PATTERNS:
        assert pattern["label"] in resp.text, f"Picker must list {pattern['label']}"
    assert "STARTER_PATTERNS" in resp.text, "Page must ship the pattern definitions"


# ============================================================
# Examples extract the expected values from representative data
# ============================================================


SINGLE_RECORD_EXPECTATIONS = {
    "page_title": ("title", "Widget Pro"),
    "meta_description": ("description", "A representative product page used by the starter pattern tests."),
    "canonical_url": ("canonical", "https://shop.example/widget-pro"),
}


@pytest.mark.parametrize("pattern_key", sorted(SINGLE_RECORD_EXPECTATIONS))
def test_single_record_starter_patterns_extract_expected_values(
    tmp_path: Path, pattern_key: str
):
    client, job_id = _client_with_snapshot(tmp_path)
    pattern = _pattern(pattern_key)
    field, expected = SINGLE_RECORD_EXPECTATIONS[pattern_key]

    resp = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job_id,
            "selectors": pattern["selectors"],
            "item_selector": pattern["item_selector"],
            "item_selector_type": pattern["item_selector_type"] or "css",
            "auto_save": False,
        },
    )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["fields"][field]["value"] == expected
    assert data["fields"][field]["match_mode"] == "direct"


def test_main_content_pattern_captures_the_page_body(tmp_path: Path):
    """The main content pattern must capture readable body text, not the chrome."""
    client, job_id = _client_with_snapshot(tmp_path)
    pattern = _pattern("main_content")

    resp = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job_id,
            "selectors": pattern["selectors"],
            "item_selector": None,
            "item_selector_type": "css",
            "auto_save": False,
        },
    )

    assert resp.status_code == 200, resp.text
    value = resp.json()["fields"]["content"]["value"]
    assert "Long description of the widget" in value
    assert "Widget Pro" in value


ROW_PATTERN_EXPECTATIONS = {
    "link_list": (2, {"link": "/home", "label": "Home"}),
    "image_gallery": (2, {"src": "/img/widget-front.jpg", "alt": "Widget front view"}),
    "table_rows": (3, {"product": "Widget", "price": "$10"}),
}


@pytest.mark.parametrize("pattern_key", sorted(ROW_PATTERN_EXPECTATIONS))
def test_repeating_row_starter_patterns_extract_expected_rows(
    tmp_path: Path, pattern_key: str
):
    client, job_id = _client_with_snapshot(tmp_path)
    pattern = _pattern(pattern_key)
    expected_count, first_row = ROW_PATTERN_EXPECTATIONS[pattern_key]

    resp = client.post(
        "/api/v1/lab/test",
        json={
            "job_id": job_id,
            "selectors": pattern["selectors"],
            "item_selector": pattern["item_selector"],
            "item_selector_type": pattern["item_selector_type"] or "css",
            "auto_save": False,
        },
    )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["item_count"] == expected_count, (
        f"{pattern_key} should produce {expected_count} rows"
    )
    first = data["items"][0]["fields"]
    for name, expected in first_row.items():
        assert first[name]["value"] == expected, (
            f"{pattern_key} field {name} mismatch: {first[name]['value']!r}"
        )


def test_all_defined_patterns_are_covered_by_the_examples():
    """Every shipped pattern must be exercised by an expectation above."""
    covered = set(SINGLE_RECORD_EXPECTATIONS) | set(ROW_PATTERN_EXPECTATIONS) | {"main_content"}
    defined = {p["key"] for p in STARTER_PATTERNS}
    assert defined == covered, (
        f"Uncovered patterns: {sorted(defined - covered)}; "
        f"stale expectations: {sorted(covered - defined)}"
    )
