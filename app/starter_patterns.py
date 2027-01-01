"""Generic, site-agnostic starter selector patterns for Selector Lab.

Every pattern uses only profile features the extractor already supports:
CSS selectors, optional HTML attribute extraction, adaptive relocation flags,
and repeating rows through ``item_selector``. The patterns are generic
starting points, not website-specific templates; users edit them against a
captured snapshot before saving a profile.
"""

from __future__ import annotations

from typing import Any

#: Selector keys accepted by ``SelectorSpec`` in the API.
SUPPORTED_FIELD_KEYS = frozenset(
    {"name", "selector", "type", "attr", "adaptive", "required"}
)
#: Selector types the extractor understands.
SUPPORTED_SELECTOR_TYPES = frozenset({"css", "xpath", "text"})
#: ``item_selector`` types accepted by the lab and profile APIs.
SUPPORTED_ITEM_SELECTOR_TYPES = frozenset({"css", "xpath"})

_PATTERN_KEYS = frozenset(
    {"key", "label", "description", "selectors", "item_selector", "item_selector_type"}
)


def _field(
    name: str,
    selector: str,
    *,
    attr: str | None = None,
    adaptive: bool = True,
    required: bool = False,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "name": name,
        "selector": selector,
        "type": "css",
        "adaptive": adaptive,
        "required": required,
    }
    if attr:
        spec["attr"] = attr
    return spec


def _pattern(
    key: str,
    label: str,
    description: str,
    selectors: list[dict[str, Any]],
    item_selector: str | None = None,
    item_selector_type: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "description": description,
        "selectors": selectors,
        "item_selector": item_selector,
        "item_selector_type": item_selector_type,
    }


STARTER_PATTERNS: tuple[dict[str, Any], ...] = (
    _pattern(
        "page_title",
        "Page title",
        "The main heading of the page.",
        [_field("title", "h1")],
    ),
    _pattern(
        "meta_description",
        "Meta description",
        "The summary from the page's meta description tag.",
        [_field("description", 'meta[name="description"]', attr="content")],
    ),
    _pattern(
        "canonical_url",
        "Canonical URL",
        "The preferred URL the page declares for itself.",
        [_field("canonical", 'link[rel="canonical"]', attr="href")],
    ),
    _pattern(
        "main_content",
        "Main content",
        "The primary content region, ignoring navigation and footers.",
        [_field("content", "main, article, [role=main]")],
    ),
    _pattern(
        "link_list",
        "Link list",
        "Every list item as a row with its link and label. Set the item selector to a container such as nav li.",
        [
            _field("link", "a", attr="href"),
            _field("label", "a"),
        ],
        item_selector="li",
        item_selector_type="css",
    ),
    _pattern(
        "image_gallery",
        "Image gallery",
        "Every figure as a row with the image source and alt text.",
        [
            _field("src", "img", attr="src"),
            _field("alt", "img", attr="alt"),
        ],
        item_selector="figure",
        item_selector_type="css",
    ),
    _pattern(
        "table_rows",
        "Table rows",
        "Every body row of a data table as a record of its cells.",
        [
            _field("cell_1", "td:nth-of-type(1)"),
            _field("cell_2", "td:nth-of-type(2)"),
        ],
        item_selector="tbody tr",
        item_selector_type="css",
    ),
)


def validate_starter_patterns() -> None:
    """Raise AssertionError if a pattern drifts from supported profile features."""
    keys = [pattern["key"] for pattern in STARTER_PATTERNS]
    assert len(keys) == len(set(keys)), "starter pattern keys must be unique"
    for pattern in STARTER_PATTERNS:
        assert set(pattern) <= _PATTERN_KEYS, f"unknown keys in {pattern['key']}"
        for spec in pattern["selectors"]:
            assert set(spec) <= SUPPORTED_FIELD_KEYS, (
                f"unsupported selector keys in {pattern['key']}"
            )
            assert spec["type"] in SUPPORTED_SELECTOR_TYPES, (
                f"unsupported selector type in {pattern['key']}"
            )
        if pattern["item_selector"]:
            assert pattern["item_selector_type"] in SUPPORTED_ITEM_SELECTOR_TYPES
        else:
            assert pattern["item_selector_type"] is None
