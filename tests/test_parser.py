"""TDD tests for adaptive extraction, clean exports, and atomic ArtifactStore."""

from __future__ import annotations

import csv
import io
import json
import os
import time
from pathlib import Path

from app.artifacts import FileArtifactStore
from app.parser import extract_fields, html_to_markdown, render_csv, render_json


def test_direct_extraction_and_adaptive_relocation(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    selectors = [
        {"name": "title", "selector": "h1.product-title", "type": "css", "adaptive": True, "required": True},
        {"name": "price", "selector": "span.old-price", "type": "css", "adaptive": True, "required": False},
    ]

    original_html = """
    <html><body>
      <article class="card">
        <h1 class="product-title" data-testid="title">Pro Mechanical Keyboard</h1>
        <div class="pricing"><span class="old-price" id="item-price" aria-label="price">$129.00</span></div>
      </article>
    </body></html>
    """
    first = extract_fields(
        html=original_html,
        selectors=selectors,
        profile_key="product-v1",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert first["title"]["value"] == "Pro Mechanical Keyboard"
    assert first["title"]["match_mode"] == "direct"
    assert first["price"]["value"] == "$129.00"
    assert first["price"]["match_mode"] == "direct"

    # Simulate a redesign renaming .old-price -> .new-price-val
    redesigned_html = """
    <html><body>
      <article class="card">
        <h1 class="product-title" data-testid="title">Pro Mechanical Keyboard</h1>
        <div class="pricing"><span class="new-price-val" id="item-price" aria-label="price">$129.00</span></div>
      </article>
    </body></html>
    """
    second = extract_fields(
        html=redesigned_html,
        selectors=selectors,
        profile_key="product-v1",
        adaptive_dir=adaptive_dir,
        auto_save=False,
    )
    assert second["title"]["match_mode"] == "direct"
    assert second["price"]["value"] == "$129.00"
    assert second["price"]["match_mode"] == "adaptive_relocated"
    assert second["price"]["similarity"] > 0.0


def test_html_to_markdown_strips_scripts_and_styles():
    html = """
    <html><head><style>.x{color:red}</style><script>alert(1)</script></head>
    <body><nav>Menu</nav><main><h1>Hello SiftLab</h1><p>Clean <strong>output</strong>.</p></main></body></html>
    """
    md = html_to_markdown(html)
    assert "Hello SiftLab" in md
    assert "Clean **output**" in md
    assert "alert(1)" not in md
    assert "color:red" not in md


def test_render_csv_and_json_single_record():
    fields = {
        "title": {"value": "Keyboard", "match_mode": "direct", "similarity": 1.0},
        "price": {"value": "$129.00", "match_mode": "adaptive_relocated", "similarity": 0.89},
    }
    csv_text = render_csv(job_id="job_1", url="https://example.com", tier_used="dynamic", fields=fields)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == 1
    assert rows[0]["job_id"] == "job_1"
    assert rows[0]["title"] == "Keyboard"
    assert rows[0]["price"] == "$129.00"

    json_text = render_json(
        job_id="job_1",
        url="https://example.com",
        final_url="https://example.com",
        status="completed",
        tier_used="dynamic",
        http_status=200,
        duration_ms=420,
        escalation_trace=[],
        fields=fields,
    )
    parsed = json.loads(json_text)
    assert parsed["fields"]["price"]["match_mode"] == "adaptive_relocated"


def test_artifact_store_atomic_write_and_retention_sweep(tmp_path: Path):
    store = FileArtifactStore(tmp_path / "artifacts")
    store.save_text("job_keep", "content.md", "# Keep")
    store.save_text("job_old", "content.md", "# Old")

    assert store.read_text("job_keep", "content.md") == "# Keep"

    old_dir = tmp_path / "artifacts" / "job_old"
    old_ts = time.time() - (40 * 86400)
    os.utime(old_dir, (old_ts, old_ts))

    deleted = store.sweep_expired(retention_days=30)
    assert deleted == 1
    assert store.read_text("job_old", "content.md") is None
    assert store.read_text("job_keep", "content.md") == "# Keep"
