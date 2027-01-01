# Automation feasibility and decision memo

**Date:** 2027-01-01
**Status:** Discovery; not an implementation approval. The release owner records the decision below.
**Design:** [Approachability specification](../specs/2026-12-31-web-ui-approachability-design.md) · **Companion:** [Visual picker feasibility](2026-12-31-ui-picker-feasibility.md)

## Conclusion

Externally driven automation already works: API keys with scopes, a watch API, and MCP tools (`siftlab_check_watch`, `siftlab_list_watches`, `siftlab_diff_watch`, `siftlab_list_changes`) let a cron job, systemd timer, or agent create watches, trigger checks, and read diffs. What does **not** exist is any in-app recurring schedule and any push notification.

**Recommendation for this release:** ship the redesigned manual watch workflow as-is; defer in-app scheduling and push notifications to separately specified work. Include one cheap, docs-only automation item — an "external scheduling recipe" (cron/systemd/agent + REST or MCP + Atom feed) so the existing capability is discoverable — plus, if automation is expected to be used, one small hardening: watch checks currently bypass the per-API-key queue cap.

Rationale: discovery found no validated user need for in-app scheduling (participant testing is still outstanding), while both features add unattended-fetch, disk-growth, and secret-handling surface. Old roadmaps planned cron scheduling and webhooks for v0.3.0 ([v0.2.0 design](../specs/2026-12-24-siftlab-v0.2.0-design.md)) but nothing shipped; the baseline inventory explicitly warns not to treat roadmap mentions as shipped functionality.

## Existing capabilities

- **Watches are pull-only and manual.** `POST /api/v1/watches/{id}/check` (scope `jobs:write`) validates the host, then enqueues a job ([`app/main.py:853-881`](../../../app/main.py#L853-L881)); the runner completes it and, on success, sets the baseline on first completion or records a row-0 diff ([`app/runner.py:41-57`](../../../app/runner.py#L41-L57)). The `watches` table has **no interval, schedule, or enabled column** ([`app/store.py:265-276`](../../../app/store.py#L265-L276)).
- **No scheduler anywhere.** The only background task is the runner loop ([`app/runner.py:260`](../../../app/runner.py#L260)), which reclaims leases, claims one job per iteration, and runs a 24 h cleanup sweep. No `BackgroundTasks`, no cron/interval libraries. The `settings` table exists but is unused and reserved ([`app/store.py:180-185`](../../../app/store.py#L180-L185)).
- **No push notifications.** No webhook, email, or chat integration anywhere in `app/`; the only outward surface is the authenticated Atom feed ([`app/main.py:918-941`](../../../app/main.py#L918-L941)) and `GET /api/v1/changes` (scope `jobs:read`). The feed has no `ETag`/`Last-Modified` and needs Bearer/cookie auth, so ordinary feed readers cannot consume it unauthenticated.
- **Outbound HTTP already exists** via `httpx` ([`requirements.txt:5`](../../../requirements.txt#L5)) for tier-1 fetches, the browser-worker client, and the MCP adapter — a webhook could reuse it with no new dependency. Email would use stdlib `smtplib`.
- **Non-interactive auth exists:** `sfl_…` keys, sha256-hashed, shown once, three scopes (`jobs:read`, `jobs:write`, `profiles:write`) ([`app/auth.py:12-28`](../../../app/auth.py#L12-L28)); API-key calls skip session/CSRF handling ([`app/main.py:311-344`](../../../app/main.py#L311-L344)).
- **MCP already exposes watches:** 18 tools including create/list/check/delete/diff watch and list changes, scoped as documented in [`mcp_server/README.md:44-52`](../../../mcp_server/README.md#L44-L52). An external agent can therefore already run a recurring check loop.
- **Queue and retention behavior that automation would inherit:** in-flight cap = `http_concurrency + browser_concurrency` (8 + 2 default), per-key active-job cap of 50 → 429 ([`app/main.py:478-484`](../../../app/main.py#L478-L484)), disk guard → 507, artifact retention 30 d / job retention 90 d with baseline and last watch jobs protected from pruning ([`app/store.py:907-911`](../../../app/store.py#L907-L911)).

## User needs (not yet validated)

No participant data exists; the manual path is "Add watch → Check Now → read the Change Inbox or Atom feed." Candidate needs to confirm with participants, in priority order:

1. How do you currently notice that a page changed — do you re-check by hand, and how often?
2. Would a fixed cadence (e.g. daily) remove real work, or would you keep triggering checks yourself?
3. If something changed or a check failed, how should you hear about it: in-app only, Atom feed, webhook, email, phone push?
4. How many pages would you watch at once, and what cadence? (Drives disk and concurrency projections.)
5. Is a failed check (blocked/CAPTCHA/timeout) worth alerting on separately from a content change?

Until (1)–(5) produce answers, treat demand for in-app scheduling as unconfirmed. Fold these questions into the participant-testing protocol.

## Candidates compared

Estimates are exploratory, one experienced engineer, not commitments.

| # | Candidate | What it delivers | Dependencies | Operational implications | Security implications | Scope |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | **External scheduling recipe** (docs) | Cron/systemd/agent drives `POST …/check` or `siftlab_check_watch`; results via API, MCP, or Atom feed | None (docs only) | Sits outside app observability; failures visible only via job status/feed | Reuses existing scope enforcement and SSRF pinning unchanged | **S** (0.5–1 d) |
| 2 | **Watch-check quota hardening** | Enforce `max_queued_jobs_per_key` (and a per-key watch-check rate) on `POST /api/v1/watches/{id}/check` | None | Prevents an automated client flooding the queue; today that endpoint bypasses the cap ([`app/main.py:478-484`](../../../app/main.py#L478-L484) vs `:853-881`) | Closes an automation-era abuse path; additive, no API shape change | **S** (0.5 d + tests) |
| 3 | **In-app interval schedule per watch** | `interval`/`next_run` columns, a tick inside the runner loop, UI with plain-language cadence | None (stdlib only) | Catch-up after downtime, jitter, missed-run semantics, concurrency with browser worker; each check creates a job + 30 d of artifacts; `watch_changes` grows unbounded (never pruned) | Unattended fetches: each tick must re-run SSRF pinning and the disk guard; schedule must respect quotas; timezone/UTC honesty | **M–L** (3–10 d) |
| 4 | **Push notifications** (webhook first, email later) | Alert on change or on failed check | Webhook: existing `httpx`; email: stdlib `smtplib` | Delivery retries with backoff off the event loop, visible delivery failures, payload size limits, dedupe | Outbound target validation policy (allow/deny private ranges — LAN webhooks are legitimate here), secret storage with one-time display, no payload/URL logging | **M** (2–5 d webhook; +2 d email) |
| 5 | **Feed enhancements** | `ETag`/`Last-Modified`, per-watch feeds, failure entries | None | Cheap; makes pull-based automation usable by ordinary readers | Keeps pull model (no new egress, no secrets) | **S–M** (1–2 d) |
| 6 | **Bundle: schedule + notify** | The v0.3.0 roadmap item | — | Compound failure modes; hardest to reason about | Largest review surface | **L** |

## Security and privacy requirements (if any of 3–6 is approved)

- Every scheduled or triggered check reuses the existing per-job SSRF validation and allowed-port rules; no code path may enqueue a fetch that skips `async_validate_and_pin_host`.
- Quotas apply to machine-driven traffic: per-key caps, a global cap on scheduled checks per day, randomized jitter, and no reduction of the existing in-flight concurrency cap.
- Disk growth must be quantified before scheduling ships (N watches × checks/day × artifact size), with the existing 507 guard and retention sweeps as the backstop; `watch_changes` retention must be decided at the same time.
- Notification secrets follow the API-key pattern (hash or one-time display, never logged); webhook payloads and target URLs may contain sensitive content and must not appear in logs or job errors.
- Outbound targets need an explicit policy: default-deny private ranges unless `allow_private_networks` is set, so a webhook cannot become an internal probe.
- Delivery and schedule failures must surface in the UI and feed rather than fail silently; delivery work runs off the event loop with hard timeouts.
- No new runtime dependencies; additive nullable schema columns only, preserving `/api/v1/*` and legacy SQLite compatibility.

## Accessibility and validation (if UI ships)

Schedule and notification controls need labelled inputs with plain-language cadence ("every 6 hours"), explicit timezone behavior, keyboard operation, visible focus, `.alert-error` regions for failures, and phone layouts — verifiable with the existing check harness (`scripts/ui_checks.py`). Validate failure states (missed run, delivery failure, blocked target) with the same honesty standard used for job errors: state what happened, do not promise delivery.

## Rough scope and decision gates

Proceed with 3–4 only if participant discovery (questions 1–5) confirms a need and the security requirements above can be met in review; otherwise record a deferral with an owner and revisit after the next participant round. Candidate 1 (recipe) and candidate 2 (quota) are small enough to include now without committing to 3–6.

## Decision (release owner)

Recorded 2027-01-01 in the [release decisions](2026-12-31-web-ui-approachability.md#release-decisions-2027-01-01):

- [x] Include external scheduling recipe + watch-check quota hardening in this release (recommended). **Approved and delivered:** recipe as [`docs/automation-recipe.md`](../../automation-recipe.md); quota reuses the per-key active-job cap with `429` on watch checks, documented as best-effort rather than a flood shield.
- [ ] Include in-app scheduling and/or notifications in this release — specify which, then write the Phase 3 design before implementation. **Not approved: deferred** to subsequent work; owner = release owner; revisit trigger = participant testing surfaces a validated automation need.
- [ ] Defer all automation to subsequent work; record owner and decision point. **Not chosen as stated** — the two small items above were included while in-app capabilities were deferred.
