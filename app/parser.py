"""Adaptive selector extraction and clean Markdown/JSON/CSV export builders."""

from __future__ import annotations

import csv
import html
import io
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from lxml import etree as lxml_etree
from lxml import html as lxml_html
from markdownify import markdownify as md_convert

PROFILE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
ATTR_NAME_RE = re.compile(r"^[A-Za-z_:][A-Za-z0-9_.:-]{0,63}$")
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_JSONLD_BLOCKS = 20
MAX_JSONLD_BLOCK_BYTES = 65_536
MAX_JSONLD_TOTAL_BYTES = 262_144
MAX_METADATA_META_TAGS = 64


class InvalidSelectorError(ValueError):
    """Raised when a CSS or XPath selector expression has invalid syntax."""


def _fingerprint_element(el: Any) -> dict[str, Any]:
    parent = el.parent if el.parent and getattr(el.parent, "name", None) else None
    attrs: dict[str, Any] = {}
    for k, v in (getattr(el, "attrs", {}) or {}).items():
        if k == "class":
            attrs[k] = sorted(v) if isinstance(v, list) else [str(v)]
        else:
            attrs[k] = str(v)
    return {
        "tag": el.name,
        "text": el.get_text(" ", strip=True),
        "attrs": attrs,
        "parent_tag": parent.name if parent else None,
        "parent_classes": sorted(parent.get("class", [])) if parent else [],
    }


def _similarity_score(fp: dict[str, Any], candidate: Any) -> float:
    score = 0.0
    max_score = 0.0

    # Tag match
    max_score += 0.25
    if candidate.name == fp.get("tag"):
        score += 0.25

    # Exact id / aria-label / data-testid / semantic meta identity attributes
    fp_attrs = fp.get("attrs", {})
    cand_attrs = getattr(candidate, "attrs", {}) or {}
    for identity_key in ("name", "property", "itemprop"):
        if identity_key in fp_attrs and str(cand_attrs.get(identity_key, "")) != str(fp_attrs[identity_key]):
            return 0.0
    for key, weight in (
        ("id", 0.30),
        ("data-testid", 0.20),
        ("aria-label", 0.15),
        ("name", 0.15),
        ("property", 0.15),
        ("itemprop", 0.15),
    ):
        if key in fp_attrs:
            max_score += weight
            if str(cand_attrs.get(key, "")) == str(fp_attrs[key]):
                score += weight

    # Text overlap
    fp_text = fp.get("text", "").strip().lower()
    cand_text = candidate.get_text(" ", strip=True).lower()
    if fp_text and not cand_text:
        return 0.0
    if fp_text:
        max_score += 0.20
        if cand_text == fp_text:
            score += 0.20
        elif fp_text in cand_text or cand_text in fp_text:
            score += 0.12

    # Parent tag & class match
    parent = candidate.parent if candidate.parent and getattr(candidate.parent, "name", None) else None
    if fp.get("parent_tag"):
        max_score += 0.10
        if parent and parent.name == fp["parent_tag"]:
            score += 0.05
            fp_pc = set(fp.get("parent_classes", []))
            cand_pc = set(parent.get("class", []))
            if fp_pc and fp_pc & cand_pc:
                score += 0.05

    return round(score / max_score, 3) if max_score else 0.0


def _load_fingerprints(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_fingerprints(path: Path, data: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_fp_", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(data, indent=2))
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def validate_profile_key(profile_key: str) -> str:
    if not isinstance(profile_key, str) or ".." in profile_key or not PROFILE_KEY_RE.match(profile_key):
        raise ValueError(f"Invalid profile_key: {profile_key!r}")
    return profile_key


def _resolve_fingerprint_path(adaptive_dir: Path, profile_key: str) -> Path:
    safe_key = validate_profile_key(profile_key)
    base = Path(adaptive_dir).resolve()
    candidate = (base / f"{safe_key}.json").resolve()
    if candidate.parent != base:
        raise ValueError(f"Invalid profile_key: {profile_key!r}")
    return candidate


def _load_fingerprint_state(
    adaptive_dir: Path | None, profile_key: str
) -> tuple[Path | None, dict[str, dict[str, Any]]]:
    fp_path = _resolve_fingerprint_path(adaptive_dir, profile_key) if adaptive_dir else None
    return fp_path, (_load_fingerprints(fp_path) if fp_path else {})


def merge_and_save_fingerprints(
    adaptive_dir: Path,
    profile_key: str,
    updates: dict[str, dict[str, Any]],
) -> Path | None:
    """Merge field fingerprint updates into the profile's JSON file atomically."""
    if not updates:
        return None
    fp_path = _resolve_fingerprint_path(adaptive_dir, profile_key)
    current = _load_fingerprints(fp_path)
    current.update(updates)
    _save_fingerprints(fp_path, current)
    return fp_path


def delete_fingerprints(adaptive_dir: Path, profile_key: str) -> bool:
    """Remove a profile's adaptive fingerprint JSON file if it exists."""
    fp_path = _resolve_fingerprint_path(adaptive_dir, profile_key)
    if not fp_path.is_file():
        return False
    fp_path.unlink()
    return True


def reap_orphan_fingerprints(adaptive_dir: Path, valid_profile_ids: set[str]) -> int:
    """Delete orphaned prof_*.json fingerprint files whose profile no longer exists."""
    if not adaptive_dir.is_dir():
        return 0
    deleted = 0
    for fp_path in list(adaptive_dir.glob("prof_*.json")):
        if not fp_path.is_file():
            continue
        if fp_path.stem not in valid_profile_ids:
            fp_path.unlink(missing_ok=True)
            deleted += 1
    return deleted


def _select_direct(soup: BeautifulSoup, selector: str, sel_type: str) -> tuple[Any | None, bool, dict[str, Any] | None]:
    """Return (matched_element, can_fingerprint, parent_meta_override)."""
    sel_type = (sel_type or "css").lower()
    if sel_type == "css":
        try:
            return soup.select_one(selector), True, None
        except Exception as exc:
            raise InvalidSelectorError(f"Invalid CSS selector {selector!r}: {exc}") from exc
    if sel_type == "text":
        needle = selector.lower()
        for el in soup.find_all(True):
            if el.children and needle in el.get_text(" ", strip=True).lower():
                if not any(
                    needle in child.get_text(" ", strip=True).lower()
                    for child in el.find_all(True, recursive=False)
                ):
                    return el, True, None
        return None, False, None
    if sel_type == "xpath":
        tree = lxml_html.fromstring(str(soup))
        try:
            matches = tree.xpath(selector)
        except lxml_etree.XPathError as exc:
            raise InvalidSelectorError(f"Invalid XPath selector {selector!r}: {exc}") from exc
        if not matches:
            return None, False, None
        first = matches[0]
        if isinstance(first, str):
            wrapper = BeautifulSoup(
                f"<span>{html.escape(first)}</span>", "html.parser"
            )
            return wrapper.find("span"), False, None
        parent = first.getparent()
        parent_meta = None
        if parent is not None and isinstance(parent.tag, str):
            parent_cls = parent.get("class", "").split()
            parent_meta = {
                "parent_tag": parent.tag,
                "parent_classes": sorted(parent_cls),
            }
        wrapper = BeautifulSoup(lxml_html.tostring(first, encoding="unicode"), "html.parser")
        found = wrapper.find(True)
        return found, found is not None, parent_meta
    return None, False, None


def _extract_element_value(el: Any, attr: str | None) -> str | None:
    if not attr:
        return el.get_text(" ", strip=True)
    raw = el.get(attr)
    if raw is None:
        return None
    if isinstance(raw, list):
        val = " ".join(str(part).strip() for part in raw if str(part).strip()).strip()
    else:
        val = str(raw).strip()
    return val or None


def _extract_from_root(
    root: Any,
    selectors: list[dict[str, Any]],
    fingerprints: dict[str, dict[str, Any]],
    allow_save: bool,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Extract named fields relative to root and return updated fingerprint deltas."""
    fp_updates: dict[str, dict[str, Any]] = {}
    results: dict[str, dict[str, Any]] = {}

    for spec in selectors:
        name = spec["name"]
        selector = spec["selector"]
        sel_type = spec.get("type", "css")
        adaptive = bool(spec.get("adaptive", True))
        attr = (spec.get("attr") or "").strip() or None

        matched, can_fp, parent_meta = _select_direct(root, selector, sel_type)
        if matched is not None:
            value = _extract_element_value(matched, attr)
            if attr is not None and value is None:
                results[name] = {
                    "value": None,
                    "match_mode": "missing",
                    "similarity": 0.0,
                }
                continue
            results[name] = {
                "value": value,
                "match_mode": "direct",
                "similarity": 1.0,
            }
            if adaptive and allow_save and can_fp:
                fp = _fingerprint_element(matched)
                if parent_meta:
                    fp.update(parent_meta)
                fingerprints[name] = fp
                fp_updates[name] = fp
            continue

        # Attempt adaptive relocation from saved fingerprint within this root
        if adaptive and name in fingerprints:
            fp = fingerprints[name]
            best_el = None
            best_score = 0.0
            for candidate in root.find_all(fp.get("tag", True)):
                score = _similarity_score(fp, candidate)
                if score > best_score:
                    best_score = score
                    best_el = candidate
            if best_el is not None and best_score >= 0.55:
                relocated_value = _extract_element_value(best_el, attr)
                if attr is None or relocated_value is not None:
                    results[name] = {
                        "value": relocated_value,
                        "match_mode": "adaptive_relocated",
                        "similarity": best_score,
                    }
                    continue

        results[name] = {
            "value": None,
            "match_mode": "missing",
            "similarity": 0.0,
        }

    return results, fp_updates


def extract_fields(
    html: str,
    selectors: list[dict[str, Any]],
    profile_key: str = "default",
    adaptive_dir: Path | None = None,
    auto_save: bool = True,
) -> dict[str, dict[str, Any]]:
    """Extract single-record named fields with direct or adaptive relocation tracking."""
    records, fp_updates = extract_records_with_updates(
        html=html,
        selectors=selectors,
        item_selector=None,
        profile_key=profile_key,
        adaptive_dir=adaptive_dir,
        auto_save=auto_save,
    )
    if auto_save and fp_updates and adaptive_dir is not None:
        merge_and_save_fingerprints(adaptive_dir, profile_key, fp_updates)
    return records[0] if records else {}


def _select_item_containers(
    html: str,
    soup: BeautifulSoup,
    item_selector: str,
    item_selector_type: str,
    max_items: int,
) -> list[Any]:
    limit = max(0, int(max_items))
    if limit == 0:
        return []
    if (item_selector_type or "css").lower() == "xpath":
        tree = lxml_html.fromstring(html)
        try:
            nodes = tree.xpath(item_selector)
        except lxml_etree.XPathError as exc:
            raise InvalidSelectorError(f"Invalid item XPath selector {item_selector!r}: {exc}") from exc
        containers: list[Any] = []
        for node in nodes:
            if not hasattr(node, "tag"):
                continue
            wrapper = BeautifulSoup(lxml_html.tostring(node, encoding="unicode"), "html.parser")
            container = wrapper.find(True)
            if container is not None:
                containers.append(container)
                if len(containers) >= limit:
                    break
        return containers
    try:
        return soup.select(item_selector, limit=limit)
    except Exception as exc:
        raise InvalidSelectorError(f"Invalid item CSS selector {item_selector!r}: {exc}") from exc


def extract_records_with_updates(
    html: str,
    selectors: list[dict[str, Any]],
    item_selector: str | None = None,
    item_selector_type: str = "css",
    max_items: int = 500,
    profile_key: str = "default",
    adaptive_dir: Path | None = None,
    auto_save: bool = True,
) -> tuple[list[dict[str, dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Extract records without writing to disk, returning (records, fingerprint_updates)."""
    soup = BeautifulSoup(html, "lxml")
    fp_path, fingerprints = _load_fingerprint_state(adaptive_dir, profile_key)
    selector_text = (item_selector or "").strip()
    if not selector_text:
        fields, fp_updates = _extract_from_root(
            soup, selectors, fingerprints, allow_save=bool(auto_save and fp_path is not None)
        )
        return [fields], fp_updates

    containers = _select_item_containers(
        html, soup, selector_text, item_selector_type, max_items
    )
    records: list[dict[str, dict[str, Any]]] = []
    fp_updates_all: dict[str, dict[str, Any]] = {}
    for row_index, container in enumerate(containers):
        # Only row 0 direct matches may update/save adaptive fingerprints.
        allow_save = bool(auto_save and fp_path is not None and row_index == 0)
        fields, updates = _extract_from_root(
            container, selectors, fingerprints, allow_save=allow_save
        )
        records.append(fields)
        if updates:
            fp_updates_all.update(updates)
    return records, fp_updates_all


def extract_records(
    html: str,
    selectors: list[dict[str, Any]],
    item_selector: str | None = None,
    item_selector_type: str = "css",
    max_items: int = 500,
    profile_key: str = "default",
    adaptive_dir: Path | None = None,
    auto_save: bool = True,
) -> list[dict[str, dict[str, Any]]]:
    """Extract one record per matched item container, or a single record if no item_selector."""
    records, fp_updates = extract_records_with_updates(
        html=html,
        selectors=selectors,
        item_selector=item_selector,
        item_selector_type=item_selector_type,
        max_items=max_items,
        profile_key=profile_key,
        adaptive_dir=adaptive_dir,
        auto_save=auto_save,
    )
    if auto_save and fp_updates and adaptive_dir is not None:
        merge_and_save_fingerprints(adaptive_dir, profile_key, fp_updates)
    return records


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant not allowed: {token}")


def _extract_embedded_metadata_from_soup(soup: BeautifulSoup) -> dict[str, Any]:
    """Extract byte-capped JSON-LD blocks, OpenGraph/Twitter meta tags, and canonical URL."""
    json_ld: list[Any] = []
    open_graph: dict[str, str] = {}
    canonical_url: str | None = None
    truncated = False
    total_jsonld_bytes = 0

    for script in soup.find_all("script"):
        raw_type = script.get("type")
        if not raw_type:
            continue
        media_type = str(raw_type).split(";", 1)[0].strip().lower()
        if media_type != "application/ld+json":
            continue
        raw_text = (script.string if script.string is not None else script.get_text()) or ""
        raw_text = raw_text.strip()
        if not raw_text:
            continue
        block_bytes = len(raw_text.encode("utf-8"))
        if block_bytes > MAX_JSONLD_BLOCK_BYTES:
            truncated = True
            continue
        if len(json_ld) >= MAX_JSONLD_BLOCKS or (total_jsonld_bytes + block_bytes) > MAX_JSONLD_TOTAL_BYTES:
            truncated = True
            continue
        try:
            parsed = json.loads(raw_text, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, list):
            for entry in parsed:
                if len(json_ld) >= MAX_JSONLD_BLOCKS:
                    truncated = True
                    break
                if isinstance(entry, dict):
                    json_ld.append(entry)
            total_jsonld_bytes += block_bytes
        elif isinstance(parsed, dict):
            json_ld.append(parsed)
            total_jsonld_bytes += block_bytes

    for meta in soup.find_all("meta"):
        key_raw = meta.get("property") or meta.get("name")
        content_raw = meta.get("content")
        if not key_raw or content_raw is None:
            continue
        key = str(key_raw).strip().lower()
        if not (key.startswith("og:") or key.startswith("twitter:")):
            continue
        val = str(content_raw).strip()
        if not val:
            continue
        if key not in open_graph and len(open_graph) >= MAX_METADATA_META_TAGS:
            truncated = True
            continue
        open_graph[key] = val

    for link in soup.find_all("link"):
        rel = link.get("rel")
        href = link.get("href")
        if not rel or not href:
            continue
        rel_tokens = (
            [str(tok).strip().lower() for tok in rel]
            if isinstance(rel, list)
            else [tok.strip().lower() for tok in str(rel).split()]
        )
        if "canonical" in rel_tokens:
            href_str = str(href).strip()
            if href_str:
                canonical_url = href_str
                break

    return {
        "json_ld": json_ld,
        "open_graph": open_graph,
        "canonical_url": canonical_url,
        "truncated": truncated,
    }


def extract_embedded_metadata(html: str) -> dict[str, Any]:
    """Extract byte-capped JSON-LD, OpenGraph/Twitter tags, and canonical URL from HTML."""
    soup = BeautifulSoup(html, "lxml")
    return _extract_embedded_metadata_from_soup(soup)


def html_to_markdown(html: str) -> str:
    """Convert HTML to clean LLM-ready Markdown, stripping scripts/styles/nav boilerplate."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    raw_md = md_convert(str(root), heading_style="ATX", strip=["img"])
    lines = [line.rstrip() for line in raw_md.splitlines()]
    compact: list[str] = []
    blank = False
    for line in lines:
        if not line:
            if not blank:
                compact.append("")
                blank = True
        else:
            compact.append(line)
            blank = False
    return "\n".join(compact).strip()


def _resolve_item_records(
    fields: dict[str, dict[str, Any]],
    records: list[dict[str, dict[str, Any]]] | None,
    item_selector: str | None,
) -> tuple[str, list[dict[str, dict[str, Any]]]]:
    selector_text = (item_selector or "").strip()
    if not selector_text:
        return "", []
    row_records = records if records is not None else ([fields] if fields else [])
    return selector_text, row_records


def _neutralize_csv_value(val: Any) -> Any:
    if isinstance(val, str) and val.startswith(CSV_FORMULA_PREFIXES):
        return f"'{val}"
    return val


def _cell_value(field: dict[str, Any] | None) -> Any:
    return _neutralize_csv_value((field or {}).get("value") or "")


def render_csv(
    job_id: str,
    url: str,
    tier_used: str | None,
    fields: dict[str, dict[str, Any]],
    records: list[dict[str, dict[str, Any]]] | None = None,
    item_selector: str | None = None,
) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    selector_text, row_records = _resolve_item_records(fields, records, item_selector)
    if selector_text:
        field_names = list(fields.keys())
        for record in row_records:
            for name in record:
                if name not in field_names:
                    field_names.append(name)
        writer.writerow(["job_id", "url", "tier_used", "row_index", *field_names])
        for row_index, record in enumerate(row_records):
            writer.writerow(
                [
                    job_id,
                    url,
                    tier_used or "",
                    row_index,
                    *[_cell_value(record.get(k)) for k in field_names],
                ]
            )
        return buf.getvalue()

    field_names = list(fields.keys())
    writer.writerow(["job_id", "url", "tier_used", *field_names])
    writer.writerow([job_id, url, tier_used or "", *[_cell_value(fields[k]) for k in field_names]])
    return buf.getvalue()


def find_missing_required_fields(
    records: list[dict[str, dict[str, Any]]],
    selectors: list[dict[str, Any]],
) -> list[str]:
    """Return names of required selectors missing or blank in extracted records."""
    required_names = [
        sel["name"] for sel in selectors if sel.get("required") and sel.get("name")
    ]
    if not required_names:
        return []
    if not records:
        return required_names
    missing: list[str] = []
    first = records[0]
    for name in required_names:
        field = first.get(name)
        val = field.get("value") if field else None
        if not field or field.get("match_mode") == "missing" or val is None or not str(val).strip():
            missing.append(name)
    return missing


def render_json(
    job_id: str,
    url: str,
    final_url: str,
    status: str,
    tier_used: str | None,
    http_status: int | None,
    duration_ms: int,
    escalation_trace: list[dict[str, Any]],
    fields: dict[str, dict[str, Any]],
    records: list[dict[str, dict[str, Any]]] | None = None,
    item_selector: str | None = None,
    missing_required_fields: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "job_id": job_id,
        "url": url,
        "final_url": final_url,
        "status": status,
        "tier_used": tier_used,
        "http_status": http_status,
        "duration_ms": duration_ms,
        "escalation_trace": escalation_trace,
        "fields": fields,
        "markdown_path": f"/api/v1/jobs/{job_id}/artifacts/markdown",
        "html_path": f"/api/v1/jobs/{job_id}/artifacts/html",
    }
    if missing_required_fields:
        payload["missing_required_fields"] = missing_required_fields
    if metadata and (
        metadata.get("json_ld")
        or metadata.get("open_graph")
        or metadata.get("canonical_url")
    ):
        payload["metadata"] = metadata
    selector_text, row_records = _resolve_item_records(fields, records, item_selector)
    if selector_text:
        payload["item_selector"] = selector_text
        payload["item_count"] = len(row_records)
        payload["items"] = [
            {"row_index": row_index, "fields": record}
            for row_index, record in enumerate(row_records)
        ]
        payload["fields"] = row_records[0] if row_records else {}
    return json.dumps(payload, indent=2)
