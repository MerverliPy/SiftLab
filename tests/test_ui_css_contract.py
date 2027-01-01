"""Contract test: every class used in a template must exist in siftlab.css.

SiftLab ships a hand-written utility stylesheet instead of Tailwind, so a class
that is used but never defined silently renders unstyled. This test keeps the
two in sync.
"""

from __future__ import annotations

import re
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "app" / "templates"
CSS_PATH = Path(__file__).resolve().parent.parent / "app" / "static" / "siftlab.css"

# Tokens that appear inside class="..." but are not class names: Jinja
# conditionals/interpolations, the legacy `class="dark"` marker on <html>, and
# JS-only hooks that intentionally carry no CSS.
IGNORED_TOKENS = frozenset(
    {
        "==",
        "active_nav",
        "bw_status",
        "d.kind",
        "dark",
        "elif",
        "else",
        "endif",
        "entry-path",
        "for",
        "if",
        "info.match_mode",
        "job.status",
        "lab-sel-row",
    }
)


def _class_tokens() -> set[str]:
    tokens: set[str] = set()
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        text = path.read_text()
        for pattern in (r'class="([^"]*)"', r"className = '([^']*)'"):
            for match in re.finditer(pattern, text):
                for token in match.group(1).split():
                    if any(ch in token for ch in "{}%'\""):
                        continue  # Jinja block or string literal inside the attribute
                    if token in IGNORED_TOKENS:
                        continue
                    tokens.add(token)
    return tokens


def _defined(css: str, token: str) -> bool:
    escaped = re.sub(r"([.:/\[\]])", r"\\\1", token)
    return re.search(re.escape(escaped) + r"\s*[,{:\s]", css) is not None


def test_every_class_used_in_templates_exists_in_css():
    css = CSS_PATH.read_text()
    tokens = _class_tokens()
    assert tokens, "Class extraction found nothing - the pattern is broken"

    missing = sorted(token for token in tokens if not _defined(css, token))
    assert not missing, (
        "Classes used in templates but never defined in siftlab.css: "
        + ", ".join(missing)
    )


def test_css_extracts_a_non_trivial_number_of_classes():
    """Guard against the extraction pattern silently matching nothing useful."""
    tokens = _class_tokens()
    # Sanity: the entry page, lab rows and focus utilities are all represented.
    for expected in ("bg-panel", "text-accent", "grid-cols-12", "focus:absolute"):
        assert expected in tokens or expected in CSS_PATH.read_text()
    assert len(tokens) > 150, f"Only {len(tokens)} class tokens extracted"
