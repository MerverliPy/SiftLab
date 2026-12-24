"""TDD tests for Smart Fetcher Escalation heuristics."""

from __future__ import annotations

from app.escalation import classify_fetch_outcome


def test_clean_html_needs_no_escalation():
    html = (
        "<html><body><main><h1>Pricing</h1>"
        "<p>" + ("Great self-hosted web scraping platform. " * 20) + "</p>"
        "</main></body></html>"
    )
    decision = classify_fetch_outcome(
        current_tier="http",
        status_code=200,
        html=html,
        missing_required_selector=False,
    )
    assert decision.next_tier is None
    assert decision.outcome == "succeeded"
    assert decision.reason is None


def test_spa_js_shell_escalates_http_to_dynamic():
    html = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
    decision = classify_fetch_outcome(
        current_tier="http",
        status_code=200,
        html=html,
        missing_required_selector=False,
    )
    assert decision.next_tier == "dynamic"
    assert decision.outcome == "escalated"
    assert decision.reason == "js_shell_detected"


def test_missing_required_selector_escalates_http_to_dynamic():
    html = "<html><body><h1>Welcome</h1><p>" + ("content " * 50) + "</p></body></html>"
    decision = classify_fetch_outcome(
        current_tier="http",
        status_code=200,
        html=html,
        missing_required_selector=True,
    )
    assert decision.next_tier == "dynamic"
    assert decision.outcome == "escalated"
    assert decision.reason == "required_selector_missing"


def test_cloudflare_challenge_escalates_to_stealth():
    html = "<html><head><title>Just a moment...</title></head><body>Checking your browser cf-chl-bypass</body></html>"
    decision = classify_fetch_outcome(
        current_tier="http",
        status_code=403,
        html=html,
        missing_required_selector=False,
    )
    assert decision.next_tier == "stealth"
    assert decision.outcome == "escalated"
    assert decision.reason == "challenge_detected"


def test_persistent_challenge_on_stealth_marks_blocked():
    html = "<html><head><title>Just a moment...</title></head><body>cf-turnstile verification required</body></html>"
    decision = classify_fetch_outcome(
        current_tier="stealth",
        status_code=403,
        html=html,
        missing_required_selector=False,
    )
    assert decision.next_tier is None
    assert decision.outcome == "blocked"
    assert decision.reason == "anti_bot_blocked"
