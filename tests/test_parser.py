"""TDD tests for adaptive extraction, clean exports, and atomic ArtifactStore."""

from __future__ import annotations

import csv
import io
import json
import os
import time
from pathlib import Path

import app.parser as parser_module
from app.artifacts import FileArtifactStore
from app.parser import extract_fields, extract_records, html_to_markdown, render_csv, render_json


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


def test_extract_records_css_item_selector_is_relative_and_ordered(tmp_path: Path):
    html = """
    <html><body>
      <h2 class="name">Page Heading</h2>
      <span class="price">$0.00</span>
      <div class="product-card">
        <h2 class="name">Alpha</h2>
        <span class="price">$10.00</span>
      </div>
      <div class="product-card">
        <h2 class="name">Beta</h2>
        <span class="price">$20.00</span>
      </div>
    </body></html>
    """
    selectors = [
        {"name": "title", "selector": ".name", "type": "css", "adaptive": True},
        {"name": "price", "selector": ".price", "type": "css", "adaptive": True},
    ]

    records = extract_records(
        html,
        selectors,
        item_selector=".product-card",
        adaptive_dir=tmp_path / "adaptive",
    )

    assert len(records) == 2
    assert records[0]["title"]["value"] == "Alpha"
    assert records[0]["price"]["value"] == "$10.00"
    assert records[1]["title"]["value"] == "Beta"
    assert records[1]["price"]["value"] == "$20.00"
    assert all(field["match_mode"] == "direct" for record in records for field in record.values())


def test_extract_records_xpath_item_selector(tmp_path: Path):
    html = """
    <html><body>
      <ul>
        <li class="row-item"><span class="label">One</span></li>
        <li class="row-item"><span class="label">Two</span></li>
      </ul>
    </body></html>
    """
    selectors = [
        {"name": "label", "selector": ".label", "type": "css", "adaptive": True},
        {"name": "direct_label", "selector": ":scope > .label", "type": "css", "adaptive": True},
    ]

    records = extract_records(
        html,
        selectors,
        item_selector="//li[@class='row-item']",
        item_selector_type="xpath",
        adaptive_dir=tmp_path / "adaptive",
    )

    assert [record["label"]["value"] for record in records] == ["One", "Two"]
    assert [record["direct_label"]["value"] for record in records] == ["One", "Two"]


def test_extract_records_max_items_truncates(tmp_path: Path):
    cards = "".join(
        f'<div class="card"><h2 class="title">Item {i}</h2></div>' for i in range(1, 6)
    )
    html = f"<html><body>{cards}</body></html>"
    selectors = [{"name": "title", "selector": ".title", "type": "css", "adaptive": True}]

    records = extract_records(
        html,
        selectors,
        item_selector=".card",
        max_items=3,
        adaptive_dir=tmp_path / "adaptive",
    )

    assert [record["title"]["value"] for record in records] == ["Item 1", "Item 2", "Item 3"]


def test_extract_records_saves_fingerprints_only_from_row_zero(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    selectors = [
        {"name": "title", "selector": "h1.title", "type": "css", "adaptive": True},
        {"name": "price", "selector": ".old-price", "type": "css", "adaptive": True},
    ]
    html = """
    <html><body>
      <article class="card">
        <h1 class="title">Alpha</h1>
        <div class="pricing">
          <span class="old-price" id="item-price" aria-label="price">$10.00</span>
        </div>
      </article>
      <article class="card">
        <h1 class="title">Sparse Beta</h1>
        <span class="old-price">EUR 20</span>
      </article>
    </body></html>
    """

    records = extract_records(
        html,
        selectors,
        item_selector=".card",
        profile_key="cards-v1",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )

    assert [record["price"]["value"] for record in records] == ["$10.00", "EUR 20"]
    saved = json.loads((adaptive_dir / "cards-v1.json").read_text(encoding="utf-8"))
    assert saved["price"]["text"] == "$10.00"
    assert saved["price"]["attrs"]["id"] == "item-price"

    redesigned_html = """
    <html><body>
      <article class="card">
        <h1 class="title">Alpha</h1>
        <div class="pricing">
          <span class="new-price" id="item-price" aria-label="price">$10.00</span>
        </div>
      </article>
    </body></html>
    """
    relocated = extract_records(
        redesigned_html,
        selectors,
        item_selector=".card",
        profile_key="cards-v1",
        adaptive_dir=adaptive_dir,
        auto_save=False,
    )
    assert relocated[0]["price"]["value"] == "$10.00"
    assert relocated[0]["price"]["match_mode"] == "adaptive_relocated"
    assert relocated[0]["price"]["similarity"] > 0.0


def test_extract_records_auto_save_false_writes_no_fingerprint(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    html = """
    <html><body>
      <article class="card"><h1 class="title">Alpha</h1></article>
    </body></html>
    """
    selectors = [{"name": "title", "selector": "h1.title", "type": "css", "adaptive": True}]

    records = extract_records(
        html,
        selectors,
        item_selector=".card",
        profile_key="no-save",
        adaptive_dir=adaptive_dir,
        auto_save=False,
    )

    assert records[0]["title"]["match_mode"] == "direct"
    assert not (adaptive_dir / "no-save.json").exists()


def test_single_record_mode_and_exports_are_backwards_compatible():
    html = '<html><body><h1 class="title">Solo Product</h1></body></html>'
    selectors = [{"name": "title", "selector": "h1.title", "type": "css", "adaptive": True}]

    fields = extract_fields(html=html, selectors=selectors)
    assert fields["title"]["value"] == "Solo Product"

    assert extract_records(html=html, selectors=selectors, item_selector=None) == [fields]
    assert extract_records(html=html, selectors=selectors, item_selector="") == [fields]

    csv_text = render_csv(
        job_id="job_single",
        url="https://example.com",
        tier_used="http",
        fields=fields,
    )
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert list(rows[0].keys()) == ["job_id", "url", "tier_used", "title"]
    assert len(rows) == 1
    assert rows[0]["title"] == "Solo Product"

    json_text = render_json(
        job_id="job_single",
        url="https://example.com",
        final_url="https://example.com",
        status="completed",
        tier_used="http",
        http_status=200,
        duration_ms=100,
        escalation_trace=[],
        fields=fields,
        item_selector=None,
    )
    parsed = json.loads(json_text)
    assert "item_selector" not in parsed
    assert "item_count" not in parsed
    assert "items" not in parsed
    assert parsed["fields"] == fields


def test_render_csv_and_json_multi_row_records():
    records = [
        {
            "title": {"value": "First", "match_mode": "direct", "similarity": 1.0},
            "price": {"value": "$1.00", "match_mode": "direct", "similarity": 1.0},
        },
        {
            "title": {"value": "Second", "match_mode": "direct", "similarity": 1.0},
            "price": {"value": "$2.00", "match_mode": "direct", "similarity": 1.0},
        },
    ]
    csv_text = render_csv(
        job_id="job_multi",
        url="https://example.com",
        tier_used="dynamic",
        fields=records[0],
        records=records,
        item_selector=".card",
    )
    reader = csv.DictReader(io.StringIO(csv_text))
    rows = list(reader)
    assert reader.fieldnames == ["job_id", "url", "tier_used", "row_index", "title", "price"]
    assert len(rows) == 2
    assert rows[0]["row_index"] == "0"
    assert rows[0]["title"] == "First"
    assert rows[1]["row_index"] == "1"
    assert rows[1]["title"] == "Second"
    assert rows[1]["price"] == "$2.00"

    json_text = render_json(
        job_id="job_multi",
        url="https://example.com",
        final_url="https://example.com",
        status="completed",
        tier_used="dynamic",
        http_status=200,
        duration_ms=250,
        escalation_trace=[],
        fields=records[0],
        records=records,
        item_selector=".card",
    )
    parsed = json.loads(json_text)
    assert parsed["item_selector"] == ".card"
    assert parsed["item_count"] == 2
    assert parsed["items"] == [
        {"row_index": 0, "fields": records[0]},
        {"row_index": 1, "fields": records[1]},
    ]
    assert parsed["fields"] == records[0]

    empty_csv = render_csv(
        job_id="job_empty",
        url="https://example.com",
        tier_used="dynamic",
        fields={},
        records=[],
        item_selector=".card",
    )
    assert list(csv.reader(io.StringIO(empty_csv))) == [
        ["job_id", "url", "tier_used", "row_index"]
    ]

    empty_json = render_json(
        job_id="job_empty",
        url="https://example.com",
        final_url="https://example.com",
        status="completed",
        tier_used="dynamic",
        http_status=200,
        duration_ms=10,
        escalation_trace=[],
        fields={},
        records=[],
        item_selector=".card",
    )
    empty_parsed = json.loads(empty_json)
    assert empty_parsed["item_selector"] == ".card"
    assert empty_parsed["item_count"] == 0
    assert empty_parsed["items"] == []
    assert empty_parsed["fields"] == {}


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


def test_adaptive_relocation_rejects_empty_candidate_text(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    selectors = [
        {"name": "headline", "selector": "h1.hero", "type": "css", "adaptive": True, "required": True},
    ]
    original_html = '<html><body><div class="box"><h1 class="hero">Welcome Home</h1></div></body></html>'
    first = extract_fields(
        html=original_html,
        selectors=selectors,
        profile_key="empty-cand-test",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert first["headline"]["match_mode"] == "direct"
    assert first["headline"]["value"] == "Welcome Home"

    # Redesign removes .hero and leaves only an empty <h1> inside a similar container
    empty_html = '<html><body><div class="box"><h1>   </h1></div></body></html>'
    second = extract_fields(
        html=empty_html,
        selectors=selectors,
        profile_key="empty-cand-test",
        adaptive_dir=adaptive_dir,
        auto_save=False,
    )
    assert second["headline"]["match_mode"] == "missing"
    assert second["headline"]["value"] is None


def test_xpath_element_preserves_fingerprint_metadata_and_text_skips_save(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    selectors = [
        {"name": "price", "selector": "//div[@class='pricing']/span", "type": "xpath", "adaptive": True, "required": True},
        {"name": "label", "selector": "//div[@class='pricing']/span/text()", "type": "xpath", "adaptive": True, "required": False},
    ]
    html = (
        '<html><body><div class="pricing">'
        '<span id="item-price" data-testid="price-val">$49.00</span>'
        "</div></body></html>"
    )
    res = extract_fields(
        html=html,
        selectors=selectors,
        profile_key="xpath-meta",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert res["price"]["value"] == "$49.00"
    assert res["price"]["match_mode"] == "direct"
    assert res["label"]["value"] == "$49.00"
    assert res["label"]["match_mode"] == "direct"

    fp_data = json.loads((adaptive_dir / "xpath-meta.json").read_text(encoding="utf-8"))
    # Real XPath element preserves tag, id, data-testid, and parent metadata
    assert fp_data["price"]["tag"] == "span"
    assert fp_data["price"]["attrs"]["id"] == "item-price"
    assert fp_data["price"]["attrs"]["data-testid"] == "price-val"
    assert fp_data["price"]["parent_tag"] == "div"
    assert fp_data["price"]["parent_classes"] == ["pricing"]
    # Pure string XPath match must NOT save a synthetic <span> fingerprint
    assert "label" not in fp_data


def test_xpath_string_values_keep_html_characters_literal():
    selectors = [
        {"name": "literal_tag", "selector": "//div[@class='pricing']/span/text()", "type": "xpath", "adaptive": False},
        {"name": "comparison", "selector": "//div[@class='pricing']/b/text()", "type": "xpath", "adaptive": False},
    ]
    html = (
        '<html><body><div class="pricing">'
        "<span>&lt;b&gt;literal&lt;/b&gt; &amp; stuff</span>"
        "<b>1 &lt; 2 &amp; 3 &gt; 2</b>"
        "</div></body></html>"
    )
    res = extract_fields(html=html, selectors=selectors, adaptive_dir=None, auto_save=False)
    assert res["literal_tag"]["value"] == "<b>literal</b> & stuff"
    assert res["comparison"]["value"] == "1 < 2 & 3 > 2"


def test_parser_does_not_keep_dead_scrapling_adaptor_import():
    assert not hasattr(parser_module, "_ScraplingAdaptor")


def test_extract_records_with_updates_does_not_write_disk_and_merge_preserves_siblings(
    tmp_path: Path,
):
    adaptive_dir = tmp_path / "adaptive"
    html_a = '<html><body><h1 class="a">Alpha</h1></body></html>'
    html_b = '<html><body><span class="b">$9.99</span></body></html>'
    sel_a = [{"name": "title", "selector": "h1.a", "type": "css", "adaptive": True}]
    sel_b = [{"name": "price", "selector": "span.b", "type": "css", "adaptive": True}]

    records_a, updates_a = parser_module.extract_records_with_updates(
        html=html_a,
        selectors=sel_a,
        profile_key="prof_merge1",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert records_a[0]["title"]["value"] == "Alpha"
    assert "title" in updates_a
    assert not (adaptive_dir / "prof_merge1.json").exists()

    records_b, updates_b = parser_module.extract_records_with_updates(
        html=html_b,
        selectors=sel_b,
        profile_key="prof_merge1",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert records_b[0]["price"]["value"] == "$9.99"
    assert "price" in updates_b

    parser_module.merge_and_save_fingerprints(adaptive_dir, "prof_merge1", updates_a)
    parser_module.merge_and_save_fingerprints(adaptive_dir, "prof_merge1", updates_b)

    saved = json.loads((adaptive_dir / "prof_merge1.json").read_text(encoding="utf-8"))
    assert set(saved.keys()) == {"title", "price"}
    assert saved["title"]["text"] == "Alpha"
    assert saved["price"]["text"] == "$9.99"


def test_delete_and_reap_orphan_fingerprints(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    adaptive_dir.mkdir(parents=True, exist_ok=True)
    live_fp = adaptive_dir / "prof_live.json"
    stale_fp = adaptive_dir / "prof_stale.json"
    preview_fp = adaptive_dir / "lab_preview.json"
    for path in (live_fp, stale_fp, preview_fp):
        path.write_text("{}", encoding="utf-8")

    assert parser_module.delete_fingerprints(adaptive_dir, "prof_stale") is True
    assert not stale_fp.exists()
    assert parser_module.delete_fingerprints(adaptive_dir, "prof_stale") is False

    orphan_fp = adaptive_dir / "prof_orphan.json"
    orphan_fp.write_text("{}", encoding="utf-8")

    reaped = parser_module.reap_orphan_fingerprints(adaptive_dir, {"prof_live"})
    assert reaped == 1
    assert not orphan_fp.exists()
    assert live_fp.exists()
    assert preview_fp.exists()


def test_extract_records_css_attr_and_adaptive_relocation(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    selectors = [
        {"name": "link", "selector": "a.prod-link", "type": "css", "attr": "href", "adaptive": True},
        {"name": "img", "selector": "img.thumb", "type": "css", "attr": "src", "adaptive": True},
        {"name": "pub", "selector": "time.published", "type": "css", "attr": "datetime", "adaptive": True},
        {"name": "meta_price", "selector": "meta.price-meta", "type": "css", "attr": "content", "adaptive": True},
    ]
    original_html = """
    <html><head>
      <meta class="price-meta" property="og:price:amount" content="49.99" />
    </head><body>
      <div class="card">
        <a class="prod-link" data-testid="p-link" href="/item/1">Widget One</a>
        <img class="thumb" id="thumb-1" src="https://cdn.example.com/1.png" />
        <time class="published" aria-label="posted" datetime="2026-12-28">Dec 28</time>
      </div>
    </body></html>
    """
    first = extract_fields(
        html=original_html,
        selectors=selectors,
        profile_key="prof_attr",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert first["link"] == {"value": "/item/1", "match_mode": "direct", "similarity": 1.0}
    assert first["img"]["value"] == "https://cdn.example.com/1.png"
    assert first["pub"]["value"] == "2026-12-28"
    assert first["meta_price"]["value"] == "49.99"

    # Redesign renames classes; adaptive relocation must still extract attributes (including textless <meta>)
    redesigned_html = """
    <html><head>
      <meta class="price-v2" property="og:price:amount" content="59.99" />
    </head><body>
      <div class="card">
        <a class="link-v2" data-testid="p-link" href="/item/1-new">Widget One</a>
        <img class="thumb-v2" id="thumb-1" src="https://cdn.example.com/1-new.png" />
        <time class="pub-v2" aria-label="posted" datetime="2026-12-29">Dec 28</time>
      </div>
    </body></html>
    """
    second = extract_fields(
        html=redesigned_html,
        selectors=selectors,
        profile_key="prof_attr",
        adaptive_dir=adaptive_dir,
        auto_save=False,
    )
    assert second["link"]["match_mode"] == "adaptive_relocated"
    assert second["link"]["value"] == "/item/1-new"
    assert second["img"]["match_mode"] == "adaptive_relocated"
    assert second["img"]["value"] == "https://cdn.example.com/1-new.png"
    assert second["meta_price"]["match_mode"] == "adaptive_relocated"
    assert second["meta_price"]["value"] == "59.99"

    # Repeating item_selector container extraction with attr
    list_html = """
    <html><body>
      <div class="row"><a class="go" href="/a">A</a></div>
      <div class="row"><a class="go" href="/b">B</a></div>
    </body></html>
    """
    rows = extract_records(
        html=list_html,
        selectors=[{"name": "href", "selector": "a.go", "type": "css", "attr": "href"}],
        item_selector=".row",
        adaptive_dir=adaptive_dir,
        profile_key="prof_attr_list",
        auto_save=True,
    )
    assert [r["href"]["value"] for r in rows] == ["/a", "/b"]


def test_extract_css_attr_missing_or_blank_marks_field_missing(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    html = '<html><body><a class="item">No Href</a><a class="blank" href="   ">Blank</a></body></html>'
    selectors = [
        {"name": "missing_href", "selector": "a.item", "type": "css", "attr": "href", "adaptive": True},
        {"name": "blank_href", "selector": "a.blank", "type": "css", "attr": "href", "adaptive": True},
    ]
    records, updates = parser_module.extract_records_with_updates(
        html=html,
        selectors=selectors,
        profile_key="prof_missing_attr",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert records[0]["missing_href"] == {"value": None, "match_mode": "missing", "similarity": 0.0}
    assert records[0]["blank_href"] == {"value": None, "match_mode": "missing", "similarity": 0.0}
    assert updates == {}


def test_extract_embedded_metadata_multi_block_jsonld_og_and_canonical():
    html = """
    <html><head>
      <link rel="canonical" href="https://shop.example.com/p/123" />
      <meta property="og:title" content="Brake Pads Pro" />
      <meta property="og:price:amount" content="42.50" />
      <meta name="twitter:card" content="summary_large_image" />
      <script type="application/ld+json">
        {"@context": "https://schema.org", "@type": "Organization", "name": "AutoShop"}
      </script>
      <script type="application/ld+json; charset=utf-8">
        {"@context": "https://schema.org", "@type": "Product", "name": "Brake Pads Pro", "offers": {"price": "42.50"}}
      </script>
      <script id="__NEXT_DATA__" type="application/json">
        {"props": {"pageProps": {"secretHydration": "must-ignore"}}}
      </script>
    </head><body><h1>Brake Pads Pro</h1></body></html>
    """
    meta = parser_module.extract_embedded_metadata(html)
    assert meta["truncated"] is False
    assert meta["canonical_url"] == "https://shop.example.com/p/123"
    assert meta["open_graph"] == {
        "og:title": "Brake Pads Pro",
        "og:price:amount": "42.50",
        "twitter:card": "summary_large_image",
    }
    assert len(meta["json_ld"]) == 2
    assert meta["json_ld"][0]["@type"] == "Organization"
    assert meta["json_ld"][1]["@type"] == "Product"
    assert meta["json_ld"][1]["offers"]["price"] == "42.50"
    assert "secretHydration" not in json.dumps(meta)


def test_extract_embedded_metadata_skips_malformed_and_enforces_byte_and_count_caps():
    huge_payload = '{"@type":"Product","blob":"' + ("x" * (parser_module.MAX_JSONLD_BLOCK_BYTES + 100)) + '"}'
    html = (
        "<html><head>"
        '<script type="application/ld+json">{broken json</script>'
        f'<script type="application/ld+json">{huge_payload}</script>'
        '<script type="application/ld+json">{"@type":"Product","name":"Valid Sibling"}</script>'
        "</head><body></body></html>"
    )
    meta = parser_module.extract_embedded_metadata(html)
    assert meta["truncated"] is True
    assert meta["json_ld"] == [{"@type": "Product", "name": "Valid Sibling"}]

    many_blocks = "".join(
        f'<script type="application/ld+json">{{"@type":"Thing","idx":{i}}}</script>'
        for i in range(parser_module.MAX_JSONLD_BLOCKS + 5)
    )
    meta_many = parser_module.extract_embedded_metadata(f"<html><head>{many_blocks}</head></html>")
    assert meta_many["truncated"] is True
    assert len(meta_many["json_ld"]) == parser_module.MAX_JSONLD_BLOCKS

    # Total-byte budget cap across multiple valid blocks under per-block cap
    chunk = "a" * 50_000
    total_html = "".join(
        f'<script type="application/ld+json">{{"@type":"Thing","i":{i},"d":"{chunk}"}}</script>'
        for i in range(8)
    )
    meta_total = parser_module.extract_embedded_metadata(f"<html><head>{total_html}</head></html>")
    assert meta_total["truncated"] is True
    assert 0 < len(meta_total["json_ld"]) < 8


def test_extract_embedded_metadata_handles_deep_recursion_and_nan_constants():
    deep_nesting = ("[" * 5000) + ("]" * 5000)
    html = (
        "<html><head>"
        f'<script type="application/ld+json">{deep_nesting}</script>'
        '<script type="application/ld+json">{"@type":"Product","price":NaN}</script>'
        '<script type="application/ld+json">{"@type":"Product","price":Infinity}</script>'
        '<script type="application/ld+json">{"@type":"Product","name":"Safe Product"}</script>'
        "</head><body></body></html>"
    )
    meta = parser_module.extract_embedded_metadata(html)
    assert meta["json_ld"] == [{"@type": "Product", "name": "Safe Product"}]
    # Must be strict RFC-compliant JSON (allow_nan=False)
    json.dumps(meta, allow_nan=False)


def test_adaptive_relocation_rejects_mismatched_meta_identity_attribute(tmp_path: Path):
    adaptive_dir = tmp_path / "adaptive"
    selectors = [
        {"name": "meta_price", "selector": "meta.price-meta", "type": "css", "attr": "content", "adaptive": True},
    ]
    original_html = (
        '<html><head><meta class="price-meta" property="og:price:amount" content="49.99" /></head><body></body></html>'
    )
    first = extract_fields(
        html=original_html,
        selectors=selectors,
        profile_key="prof_meta_guard",
        adaptive_dir=adaptive_dir,
        auto_save=True,
    )
    assert first["meta_price"]["value"] == "49.99"

    # Price meta disappears; unrelated og:title meta remains in <head>
    changed_html = '<html><head><meta property="og:title" content="Wrong Title" /></head><body></body></html>'
    second = extract_fields(
        html=changed_html,
        selectors=selectors,
        profile_key="prof_meta_guard",
        adaptive_dir=adaptive_dir,
        auto_save=False,
    )
    assert second["meta_price"] == {"value": None, "match_mode": "missing", "similarity": 0.0}





