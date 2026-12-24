"""Pure Smart Fetcher Escalation heuristics (HTTP -> Dynamic -> Stealth -> Blocked)."""

from __future__ import annotations

import re
from dataclasses import dataclass

CHALLENGE_MARKERS = (
    "just a moment...",
    "cf-chl-bypass",
    "cf-turnstile",
    "checking your browser",
    "enable javascript and cookies to continue",
    "attention required! | cloudflare",
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
)

SPA_SHELL_MARKERS = (
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    'id="__next"',
    'id="__nuxt"',
)

_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class EscalationDecision:
    next_tier: str | None
    outcome: str  # succeeded | escalated | blocked | failed
    reason: str | None


def _visible_text_len(html: str) -> int:
    text = _TAG_RE.sub(" ", html)
    return len(_WS_RE.sub(" ", text).strip())


def has_challenge_signature(status_code: int | None, html: str) -> bool:
    lowered = html.lower()
    marker_hit = any(marker in lowered for marker in CHALLENGE_MARKERS)
    if marker_hit:
        return True
    if status_code in {403, 429, 503} and _visible_text_len(html) < 500:
        return True
    return False


def is_js_shell(html: str) -> bool:
    lowered = html.lower()
    visible = _visible_text_len(html)
    if visible == 0 and len(html.strip()) > 0:
        return True
    if visible < 120 and any(marker in lowered for marker in SPA_SHELL_MARKERS):
        return True
    return False


def classify_fetch_outcome(
    current_tier: str,
    status_code: int | None,
    html: str,
    missing_required_selector: bool = False,
) -> EscalationDecision:
    """Decide whether to succeed, escalate to a stronger tier, or report blocked."""
    if has_challenge_signature(status_code, html):
        if current_tier in {"http", "dynamic"}:
            return EscalationDecision(
                next_tier="stealth",
                outcome="escalated",
                reason="challenge_detected",
            )
        return EscalationDecision(
            next_tier=None,
            outcome="blocked",
            reason="anti_bot_blocked",
        )

    if current_tier == "http" and is_js_shell(html):
        return EscalationDecision(
            next_tier="dynamic",
            outcome="escalated",
            reason="js_shell_detected",
        )

    if current_tier == "http" and missing_required_selector:
        return EscalationDecision(
            next_tier="dynamic",
            outcome="escalated",
            reason="required_selector_missing",
        )

    if status_code is not None and status_code >= 400:
        return EscalationDecision(
            next_tier=None,
            outcome="failed",
            reason=f"http_{status_code}",
        )

    return EscalationDecision(next_tier=None, outcome="succeeded", reason=None)
