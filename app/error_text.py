"""Display-only plain-language rendering of stored job error summaries.

Stored summaries are a contract: they are forwarded by the MCP server, searched
by the job store, and asserted by the release smoke test. This module never
rewrites them - it produces companion text for the job detail page, which keeps
the raw summary visible next to it for diagnostics.
"""

from __future__ import annotations

import re

_HTTP_STATUS_RE = re.compile(r"^http_(\d{3})$")
_DISCONNECTED = "Server disconnected without sending a response."
#: Summaries that describe a resolution failure rather than a policy rejection.
RESOLUTION_PREFIXES = ("DNS resolution failed", "No DNS records returned")


def plain_error_summary(summary: str | None) -> str:
    """Return human-readable wording for a stored error summary.

    Unknown summaries pass through unchanged so novel failures keep their exact
    recorded text instead of being mislabeled.
    """
    if not summary:
        return ""
    text = summary.strip()
    match = _HTTP_STATUS_RE.match(text)
    if match:
        return f"The site or its proxy responded with an HTTP {match.group(1)} error."
    if text.startswith(RESOLUTION_PREFIXES):
        return "The domain name could not be resolved."
    if text == _DISCONNECTED:
        return "The connection was closed before the site sent a response."
    return summary
