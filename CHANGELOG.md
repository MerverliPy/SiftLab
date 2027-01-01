# Changelog

All notable changes to **SiftLab** will be documented in this file and published in GitHub Releases.

## [0.6.0] - 2027-01-01

### Added
- Light and dark themes with a pre-paint theme bootstrap, an operating-system preference default, and an accessible header toggle.
- Guided two-path entry on the Jobs page (immediate output vs. structured extraction) with advanced options kept in reach.
- Plain-language subtitles on every workflow page, a breadcrumb on job detail, and empty states that explain the state and offer a next action (filtered jobs, profiles, watches, changes, Selector Lab).
- "What to do next" guidance on job detail for queued, blocked, failed, cancelled, and pruned-result jobs, plus a labeled Preview/Download split that only offers downloads when artifacts exist.
- An HTML 404 page for missing or pruned jobs with next actions, instead of a JSON error.
- Seven generic Selector Lab starter patterns (page title, meta description, canonical URL, main content, link list, image gallery, table rows) with a labeled picker, restricted to selector features profiles already support.
- A "What watch diffs compare" callout stating the `row_index=0` scope, and `(pruned)` markers on watch job references that no longer exist.
- `scripts/ui_checks.py`: reproducible browser checks (contrast, labels, headings, horizontal overflow, keyboard focus, theme persistence, and failure states) against a running instance.
- External scheduling recipe (`docs/automation-recipe.md`) covering cron, systemd timers, MCP-driven checks, and the Atom feed.

### Changed
- Job failures are explained in plain language on job detail; the raw `error_summary` stays visible next to it. Stored, API, and MCP values are unchanged.
- DNS resolution failures are no longer framed as `Blocked:` in the UI submission error; genuine policy rejections keep that wording.
- Watch checks now honor the per-key queued-job cap (`429`), matching ordinary job creation.
- Failed scrape submissions re-render the jobs page with an announced inline error instead of a bare fragment (status codes and messages preserved).
- Header, navigation, and status groups wrap on narrow screens; the stylesheet now defines the ~50 utility classes templates reference (including skip-link focus styles) plus light-theme overrides for them.
- The release workflow pushes only versioned image tags and promotes `:latest` after the smoke test passes, so a failed run can no longer mutate the default tag.

### Fixed
- Selector Lab row controls and the raw JSON textarea carry accessible names; lab output wraps and selector rows stack at phone widths.
- Job detail polling no longer throws a redeclaration error when HTMX re-renders the page.

### Known limitations and deferrals
- **Evidence:** first-use paths were validated by automated checks and an owner self-review only. Participant testing has not run; those plan items remain unchecked.
- **Devices:** iPhone Safari was not tested. Phone layouts are verified at 375px in Chromium only.
- **Deferred (owner decision 2027-01-01):** the visual picker and in-app scheduling/notifications. Recurring checks are driven externally — see `docs/automation-recipe.md`.
- **Quota semantics:** the per-key queued-job cap is best-effort, not a concurrency-guaranteed flood shield.
- **Not claimed:** WCAG certification. Contrast was sampled programmatically over representative pairs in both themes.

## [0.5.3] - 2026-12-31

### Fixed
- Avoid logging malformed MCP input, which could contain sensitive values.
- Reject invalid artifact types and invalid watch modes instead of raising internal errors or silently applying defaults.
- Clarify MCP tool scopes, batch cache-hit behavior, and list-job limits.

## [0.5.2] - 2026-12-31

### Fixed
- Align application, browser worker, and MCP server versions for clean-checkout CI.
- Advertise the existing changes and stats MCP tools, and omit the watch filter when not supplied.
- Restore accidentally removed MCP regression tests.

## [0.5.1] - 2026-12-31

### Changed
- README MCP tool list reconciled with the adapter; deferred items moved to `v0.5.1+` in `architecture.md`; Ruff import cleanups.

## [0.5.0] - 2026-12-31

### Added
- MCP parity: watch lifecycle tools (`siftlab_create_watch`, `siftlab_list_watches`, `siftlab_delete_watch`, `siftlab_check_watch`, `siftlab_diff_watch`), change and stats tools (`siftlab_list_changes`, `siftlab_get_stats`), and submit-only `siftlab_scrape_batch` with passive tool-call logging.

### Changed
- Design and architecture notes reconciled; homelab and personal details scrubbed from the repository.

## [0.4.1] - 2026-12-31

### Added
- **Watch Auto-Diff & Retention Protection (`app/store.py`, `app/runner.py`, `app/interfaces.py`, `app/artifacts.py`, `app/templates/changes.html`):** Completed jobs tagged with nullable `jobs.watch_id` automatically set the watch baseline or diff `row_index=0` (single-record) extracted fields and record `watch_changes`; baseline/last watch artifacts are protected from `sweep_expired()`, and pruned job links render cleanly. Manual `POST /api/v1/watches/{id}/diff` remains compatible.
- **Atomic Batch Creation & Cache-Aware Quota (`app/store.py`, `app/main.py`):** Added `SqliteJobStore.create_jobs_batch()` inside a single write transaction; `POST /api/v1/jobs/batch` performs validation and `max_age_s` cache lookups before enforcing per-key quota strictly on cache misses.
- **Reproducible Builds & Release Smoke Gates (`browser_worker/requirements.in`, `browser_worker/requirements.lock`, `mcp_server/requirements.txt`, `.github/workflows/release.yml`):** Pinned browser-worker dependencies seeded from the verified `v0.4.0` image (`pip install --no-deps -r requirements.lock`), declared MCP `httpx>=0.27.0,<1.0.0`, and expanded tag release smoke tests with four distinct random secrets, `/health` online check, disposable local fixture `dynamic` + `stealth` scrapes with rendered-marker verification, `407` proxy-auth and `:8000 → 403` checks, default-deny SSRF block check, and unconditional teardown.
- **Live Browser & Ops Hardening Tests (`tests/test_live_browser.py`, `tests/test_ops_hardening.py`, `tests/test_browser_worker.py`):** Added opt-in authenticated-proxy `stealth` and mismatched-token `407` live tests, `>200 KiB` child stderr drain stress test, and lockfile/workflow guard tests.
- **Operational UI & MCP Polish:** Settings shows retention, trusted proxies, SSRF token configured boolean, and proxy connection/`429`/`431` stats; key creation refreshes the list without clearing the one-time banner; job Re-run preserves hidden `wait_for_selector`. MCP adds `cache_hit` on scrape, `search`/`offset`/`parent_job_id` on list jobs, `description`/`target_url_pattern` on save profile, and `siftlab_delete_profile`.
- **Security Policy & Documentation Reconciliation (`SECURITY.md`, `README.md`, `docs/architecture.md`, `docs/design.md`, `mcp_server/README.md`, `.env.example`):** Added GitHub Private Vulnerability Reporting policy, documented all four required secrets, removed stale Tailwind/`lab.html`/`settings.html` claims, added `/api/v1/*` contract table, and documented watch `row_index=0` diff scope.

### Security
- **Fail-Closed `SSRF_PROXY_TOKEN` & `stderr` Deadlock Fix (`app/config.py`, `app/ssrf_proxy.py`, `browser_worker/server.py`, `browser_worker/worker_proc.py`, `docker-compose.yml`):** Removed `INTERNAL_WORKER_TOKEN` fallback; placeholder/blank credentials now fail closed under strict secrets or non-loopback bind. Browser child stderr is continuously drained while retaining a 64 KiB diagnostic tail so noisy Chromium logs cannot deadlock the pipe, with clean task cancellation/await on timeout and overflow.
- **Internal Bridge Isolation, Persistent Session Revocation & Strict CSRF (`app/main.py`, `app/store.py`, `app/auth.py`, `docker-compose.yml`):** Fixed `siftlab-internal` subnet `172.28.240.0/24` and denied peers from `SIFTLAB_INTERNAL_DENY_CIDRS` on `siftlab-app:8000` (`403`) while leaving `:8899` open. Added SQLite-backed revoked session `jti` persistence and sweep, rejected legacy 2-part session tokens, tightened same-origin CSRF validation, and added operational logging for sweeps, lease reclaims, and SSRF blocks without secret leakage.
- **Browser Read-Only Home Fix (`browser_worker/Dockerfile`):** Set writable `HOME=/tmp` so Chromium crashpad launches cleanly under `read_only: true` with tmpfs mounts.
- **Parser XPath Escape (`app/parser.py`):** Escaped XPath string matches so `<`, `>`, and `&` remain literal in extracted spans.

### Fixed
- **Read-only Browser Stealth Failure:** Chromium `TargetClosedError` in the read-only browser container caused by non-writable home/crashpad state; verified end-to-end `stealth` scraping in local release-smoke flow.
- **Cache Hits No Longer Count Against Batch Quota:** Batch cache hits bypass quota accounting and are returned alongside newly inserted child jobs.

### Upgrade / Deploy Notes
- **Fourth required secret:** Add a distinct `SSRF_PROXY_TOKEN` to `.env`; `docker-compose.yml` no longer falls back to `INTERNAL_WORKER_TOKEN`, and placeholder values are rejected.
- **One-time admin re-login:** Legacy two-part session cookies without a `jti` are rejected after upgrade; sign in again once. Existing logout revocations are stored in the additive `revoked_sessions` table.
- **Additive schema only:** `_migrate_v020()` adds nullable `jobs.watch_id` and `revoked_sessions` idempotently; rollback ignores them.
- **Back up SQLite before upgrading** using Python's built-in `sqlite3` module (the `sqlite3` CLI is not in the app image):
  `docker exec siftlab-app python -c "import sqlite3; src=sqlite3.connect('/data/siftlab.db'); dst=sqlite3.connect('/data/siftlab.db.pre-v0.4.1'); src.backup(dst); dst.close(); src.close()"`
- **Rollback:** Re-pin `SIFTLAB_VERSION=v0.4.0` in `.env` and run `docker compose up -d`; restore the backup only if database corruption occurs.

## [0.4.0] - 2026-12-30

### Added
- **Jobs Search, Filtering & Pagination (`app/store.py`, `app/main.py`, `app/templates/jobs.html`):** Added `search`, `offset`, and `parent_job_id` filters plus `count_jobs()` across `GET /api/v1/jobs` and `/jobs` UI, with validation (`400` on negative `offset`).
- **Response Cache (`max_age_s`) & MCP Forwarding (`app/main.py`, `mcp_server/server.py`):** `POST /api/v1/jobs` and `siftlab_scrape` accept optional `max_age_s` (`0..604800`) to reuse recent completed jobs isolated per API key (returning `200` with `X-SiftLab-Cache: hit` and `"cache_hit": true`).
- **Batch Job Submission (`POST /api/v1/jobs/batch`):** Submits multiple URLs atomically as child jobs linked by `parent_job_id`, validating all URLs against SSRF rules before inserting any row.
- **Profile Auto-Routing (`profile_id: "auto"`):** Matches submitted URLs against saved `target_url_pattern` rules via `match_profile_by_url()` (exact > longest prefix wildcard > shortest wildcard).
- **Change-Tracking Watches & Atom Feed (`app/store.py`, `app/main.py`, `app/templates/changes.html`):** Added `watches` and `watch_changes` tables, `/api/v1/watches` + `/api/v1/watches/{id}/diff` endpoints (`compute_extraction_diff`), baseline-job protection from DB retention pruning, `/changes` UI, and `/api/v1/changes/feed.atom`.
- **UI Polish (`app/templates/job_detail.html`, `app/templates/lab.html`):** Added embedded metadata panel (`canonical_url`, OpenGraph, JSON-LD) on `/jobs/{id}` and a structured row-based selector editor synchronized with JSON in Selector Lab.

### Security
- **SSRF Transition CIDR Hardening & Error Sanitization (`app/ssrf_proxy.py`):** Blocked `0.0.0.0/8`, NAT64 (`64:ff9b::/96`, `64:ff9b:1::/48`), 6to4 (`2002::/16`), and Teredo (`2001::/32`) transition ranges, and sanitized `502 Bad Gateway` responses to omit upstream exception details.
- **Session `jti` Revocation & CSRF Hardening (`app/auth.py`, `app/main.py`):** Embedded per-session `jti` nonces in signed admin session cookies with logout revocation tracking and strengthened CSRF checks.
- **Container & CI Least-Privilege Hardening (`docker-compose.yml`, `.env.example`, `.github/workflows/ci.yml`):** Hardened `siftlab-browser` with `read_only: true`, `tmpfs` (`/tmp`, `/var/tmp`, `/run`), `cap_drop: [ALL]`, and `no-new-privileges:true`; decoupled `SSRF_PROXY_TOKEN` with `INTERNAL_WORKER_TOKEN` fallback; and scoped `ci.yml` to `permissions: contents: read`.

### Fixed
- **CI & Sandbox Test Isolation (`app/main.py`, `tests/conftest.py`, `.github/workflows/`):** Narrowed `json_text` typing for `mypy`, bumped GitHub Actions (`checkout`, `setup-python`) to Node 24 (`v7`), and isolated `app.artifacts.shutil.disk_usage` in `tests/conftest.py` so `pytest` passes in constrained `/tmp` containers without relaxing `app/config.py`'s 5 GiB production default.

### Upgrade / Deploy Notes
- Additive SQLite tables (`watches`, `watch_changes`) are created automatically via `CREATE TABLE IF NOT EXISTS`; zero breaking schema migrations.
- Recommended: set a dedicated `SSRF_PROXY_TOKEN` in `.env` distinct from `INTERNAL_WORKER_TOKEN` (if unset, `docker-compose.yml` falls back to `INTERNAL_WORKER_TOKEN`).
- Rollback to `v0.3.0` requires only re-pinning `SIFTLAB_VERSION=v0.3.0` and running `docker compose up -d`.

## [0.3.0] - 2026-12-28

### Added
- **Adaptive CSS Attribute Extraction (`SelectorSpec.attr`):** Optional `attr` field (`href`, `src`, `content`, `datetime`, etc., validated against `ATTR_NAME_RE`) extracts HTML attributes on both single-record and repeating `item_selector` profiles while preserving `can_fp=True` adaptive relocation (including textless `<meta>`/`<input>` elements via `name`/`property`/`itemprop` similarity scoring). Missing or blank attributes classify as `missing` and trigger `required_selector_missing` auto-escalation.
- **Byte-Capped Embedded Metadata Extraction (`app/parser.py`, `app/runner.py`, `app/main.py`):** Extracts all valid `<script type="application/ld+json">` blocks (capped at `20` blocks, `64 KiB`/block, `256 KiB`/page), OpenGraph/Twitter `<meta>` tags (capped at `64`), and `<link rel="canonical">` into `"metadata"` on `result.json` (when non-empty) and `POST /api/v1/lab/test` responses. Explicitly excludes unbounded `__NEXT_DATA__` hydration blobs.
- **Zero-New-Route MCP Parity (`mcp_server/server.py`):** Added `siftlab_lab_test`, `siftlab_list_jobs`, and `siftlab_cancel_job` tools (9 tools total), exposed `attr` in `SELECTOR_SCHEMA`, and added configurable `preview_max_bytes` (`0..32768`, default `4096`) on `siftlab_scrape`.
- **Selector Lab & `/ui/jobs` Authoring Upgrades:** Wired existing-profile load/edit (`PATCH /api/v1/profiles/{id}`) into Selector Lab, raised the Lab snapshot picker limit from `25` to `100` (preserving explicit older `?job_id=`), and exposed optional `wait_for_selector` on `/ui/jobs`.

### Fixed
- **Full `JobRunner` Async SQLite Offload (`app/runner.py`):** Offloaded all remaining synchronous `self.store.*` calls (`reclaim_expired_leases`, `claim_next_job`, `get_profile`, `get_job`, `record_attempt`, `requeue_job`, `save_extraction_records`, `finish_job`) via `asyncio.to_thread()` so SQLite WAL/busy-timeout activity cannot stall FastAPI or the co-located `SSRFEgressProxy`.
- **Completed-Only Adaptive `auto_save` & Serialized Persistence (`app/parser.py`, `app/runner.py`, `app/main.py`):** Gated adaptive fingerprint updates strictly to `status == "completed"` so blocked WAF/challenge HTML cannot poison fingerprints; moved fingerprint disk writes out of `ProcessPoolExecutor` workers into a cross-platform `asyncio.Lock`-serialized main-process writer (`extract_records_with_updates` + `merge_and_save_fingerprints`) shared with `/api/v1/lab/test`.
- **`/api/v1/lab/test` Scope Gate & Lab Pollution Fix (`app/main.py`, `app/templates/lab.html`):** Enforced `profiles:write` for API keys sending `auto_save=True` to `POST /api/v1/lab/test` (preserving admin session cookies and `jobs:write` for `auto_save=False`), and changed `lab.html` preview clicks to `auto_save: false`.
- **Adaptive Fingerprint Cleanup & Orphan Reaping (`app/parser.py`, `app/main.py`, `app/runner.py`):** `DELETE /api/v1/profiles/{id}` now deletes `/data/adaptive/<profile_id>.json`, and the runner retention sweep automatically reaps orphaned `prof_*.json` files.

### Upgrade / Deploy Notes
- Zero SQLite schema migrations and zero new runtime dependencies; rollback to `v0.2.5` requires only re-pinning `SIFTLAB_VERSION=v0.2.5` and running `docker compose up -d`.
- On startup, the first runner retention sweep automatically deletes any orphaned `/data/adaptive/prof_*.json` files left behind by previously deleted profiles.

## [0.2.5] - 2026-12-28

### Added
- **Tabbed Job Detail exports:** Markdown, JSON, CSV, and Raw HTML tabs with Copy button on `/jobs/{id}`.
- **`item_selector` shipping:** Profiles and Selector Lab support `item_selector`/`item_selector_type` for repeating list/container extraction; multi-row `result.csv` and JSON with `row_index`.
- **`SIFTLAB_TRUSTED_PROXIES`:** Comma-separated list of trusted proxy IPs/CIDRs honored for forwarded headers, login rate-limiting, and cookie `Secure` flag.
- **`SSRF_PROXY_TOKEN` and `407` Proxy Auth:** Optional token for connect-time IP-pinning egress proxy; missing/wrong `Proxy-Authorization` returns `407 Proxy Authentication Required` with `Proxy-Authenticate` header; `X-SiftLab-SSRF-Blocked: 1` on blocked 403s.
- **`JOB_RETENTION_DAYS`:** `default=90` read-only setting for DB job-queue pruning (`sweep_expired_jobs()`); `0` disables; separate from `ARTIFACT_RETENTION_DAYS`.
- **Self-hosted `/static` assets:** `/static/siftlab.css` and `/static/htmx.min.js` served from app container, no external CDNs.
- **`--factory` startup:** Both `app/Dockerfile` and `browser_worker/Dockerfile` use `uvicorn --factory` with lazy `create_app()` / `create_worker_app()` factory functions.
- **Tabbed Selector Lab:** Snapshot-first testing with `item_selector` support; `Test on Snapshot` parses saved `raw.html` locally.
- **Profile Edit/Delete:** Full edit and delete workflow in UI and API (`PATCH /api/v1/profiles/{id}`, `DELETE /api/v1/profiles/{id}`).

### Fixed
- **`detected_challenge?` removed** from `/internal/fetch` response contract (replaced by `error?`).
- **Forwarded header spoofing** mitigated by `SIFTLAB_TRUSTED_PROXIES` gating.
- **Login failure bucket eviction** bounded at `LOGIN_RATE_LIMIT_MAX_BUCKETS=1024`.
- **Artifact retention sweep** now runs daily via `asyncio.to_thread()` in `JobRunner._loop()`.
- **SSRF proxy** `407` auth validates `Proxy-Authorization` before upstream connect; no slot leakage on rejection.
- **Disk circuit breaker** `507 Insufficient Storage` with `MIN_FREE_DISK_BYTES` check before job creation.
- **`uvicorn --factory`** used in both Dockerfiles for lazy ASGI initialization.

### Upgrade / Deploy Notes
- Zero SQLite schema migrations (idempotent `_migrate_v020()` adds missing columns).
- Ensure `.env` sets real secrets for `SIFTLAB_ADMIN_PASSWORD`, `SIFTLAB_SESSION_SECRET`, and `INTERNAL_WORKER_TOKEN` (placeholders and dev defaults are now rejected on container startup with `SIFTLAB_STRICT_SECRETS=true`).
- If upgrading from pre-v0.2.5, the `JOB_RETENTION_DAYS` env var is now respected (default `90`). Set `JOB_RETENTION_DAYS=0` to disable DB pruning.
- Update `SIFTLAB_TRUSTED_PROXIES` if fronting with `tailscale serve` or a reverse proxy; otherwise default `127.0.0.1,::1` is fine.
- New optional env vars documented in `.env.example`: `SIFTLAB_TRUSTED_PROXIES`, `SSRF_PROXY_TOKEN`, `JOB_RETENTION_DAYS`.

## [0.2.4] - 2026-12-27

### Security
- **Sandboxed HTML Artifact Delivery (`app/main.py`):** Serve `html` artifacts as `text/plain; charset=utf-8` with `Content-Disposition: attachment; filename="raw.html"`, `Content-Security-Policy: sandbox`, and `X-Content-Type-Options: nosniff` (with `nosniff` across all artifact downloads) to prevent stored XSS in the application origin.
- **Fingerprint Path Traversal Defense & Atomic Writes (`app/parser.py`, `app/main.py`):** Strictly validate `profile_key` against `^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`, reject `..` and paths escaping `adaptive_dir`, and write fingerprint JSON atomically (`mkstemp` + `os.replace`).
- **UI XSS, Mode Validation & Query Clamping (`app/main.py`, `app/templates/lab.html`):** HTML-escape `SSRFBlockedError` in `POST /ui/jobs`, validate `mode`, JSON-encode `selected_job` values inside `lab.html` scripts, reject `limit < 1` on `GET /api/v1/jobs`, validate `profile_id` on job submission (`404`), and restrict `POST /api/v1/profiles` `409` handling to `sqlite3.IntegrityError`.
- **Auth, Secret & Container Hardening (`app/config.py`, `app/main.py`, `browser_worker/server.py`, Dockerfiles):** Reject `.env.example` `change-me-*` placeholder secrets unconditionally and `dev-*` defaults when `SIFTLAB_STRICT_SECRETS=true` (enabled in both Dockerfiles); set `Secure` on session cookies over HTTPS / `X-Forwarded-Proto: https` / `SIFTLAB_COOKIE_SECURE=true`; add sliding-window login failure throttling (`429`) and same-origin CSRF checks on cookie-authenticated unsafe requests; run both containers as non-root `USER siftlab`.
- **SSRF Destination Port Allowlist & CSV Formula Neutralization (`app/ssrf_proxy.py`, `app/parser.py`):** Enforce default `{80, 443, 8080, 8443}` port allowlist when `allow_private=False` (configurable via `SSRF_PROXY_ALLOWED_PORTS`) and prefix leading `=`, `+`, `-`, `@`, `\t`, `\r` CSV cells with `'`.

### Fixed
- **Lease Renewal, Ownership Guards & Authoritative Cancellation (`app/store.py`, `app/runner.py`):** Added `renew_lease()` + background lease-renewal heartbeat, ownership-guarded `finish_job()` / `requeue_job()`, max-attempt cap on busy-worker requeues, post-fetch and pre-finalize cancellation checks, and a top-level exception handler in `JobRunner._execute_job()` plus clean `InvalidSelectorError` (`422` in Selector Lab).
- **Escalation & Validation Polish (`app/escalation.py`, `app/runner.py`, `app/parser.py`):** Treat empty/whitespace-only HTML as `js_shell_detected`, mark explicit-mode challenges as `blocked`, and include `missing_required_fields` in `result.json`.
- **Browser Response Cap, Health Status Bug & Non-Blocking I/O (`browser_worker/`, `app/browser_client.py`, `app/artifacts.py`, `app/main.py`, `app/runner.py`):** Enforce `MAX_BROWSER_RESPONSE_BYTES` (default 10 MiB) in both child script and parent stdout reader; preserve `"status": "online"` in `HttpBrowserClient.health()` so the UI worker pill renders green; add seek-based `FileArtifactStore.read_slice()` and offload artifact reads, `/api/v1/lab/test`, and daily retention sweeps via `asyncio.to_thread()`.
- **UI Controls, Release Gate, Soak Script & Docs:** Added Cancel/Re-run buttons (`job_detail.html`), Edit/Delete profile actions (`profiles.html`), inline one-time API-key copy banner + Revoke buttons (`settings.html`), `test` job gating in `.github/workflows/release.yml`, end-to-end latency + non-completed failure exit in `scripts/soak_check.py`, `scrapling<1.0.0` upper bound, and reconciled `README.md`, `docs/architecture.md`, `docs/design.md`, and `.env.example`.

### Upgrade / Deploy Notes
- Zero SQLite schema migrations.
- **Non-root container migration:** If upgrading an existing root-owned `/data` Docker volume, run once before restarting:
  `docker compose run --rm --user root siftlab-app chown -R siftlab:siftlab /data`
- Ensure `.env` sets real secrets for `SIFTLAB_ADMIN_PASSWORD`, `SIFTLAB_SESSION_SECRET`, and `INTERNAL_WORKER_TOKEN` (placeholders and dev defaults are now rejected on container startup).

## [0.2.3] - 2026-12-26

### Fixed
- **Empty-Candidate Adaptive Relocation (`app/parser.py`):** Guarded `cand_text` in `_similarity_score()` so empty/whitespace-only elements no longer match non-empty fingerprints via substring check and silently relocate missing fields to `""`.
- **XPath Fingerprint Preservation (`app/parser.py`):** Real XPath element matches now preserve actual tag, attributes (`id`, `data-testid`, `aria-label`, etc.), and parent tag/class metadata instead of wrapping text in a synthetic `<span>`; pure string XPath matches skip adaptive fingerprint saves to prevent poisoning.
- **Dead Import Cleanup (`app/parser.py`):** Removed unused `_ScraplingAdaptor` module-level import and hoisted `lxml.html` import to top level.
- **Whitespace-Only Required Selectors (`app/runner.py`):** `_has_missing_required_selector()` now treats empty or whitespace-only values as missing so `auto` mode escalates from `http` to `dynamic` Playwright.

### Upgrade / Deploy Notes
- Zero SQLite schema migrations; rollback to `v0.2.2` requires only re-pinning `SIFTLAB_VERSION=v0.2.2` and running `docker compose up -d`.

## [0.2.2] - 2026-12-26

### Fixed
- **Auto-Mode Required-Selector Escalation (`app/runner.py`):** Wired `_has_missing_required_selector()` (read-only `extract_records(..., max_items=1, adaptive_dir=None, auto_save=False)` offloaded via `asyncio.to_thread()`) into `classify_fetch_outcome()` instead of hardcoded `False`. In `auto` mode, Tier 1 (`http`) now escalates cleanly to Tier 2 (`dynamic` Playwright) with `escalation_reason: "required_selector_missing"` when any `required: true` selector (single-record or repeating `item_selector`) fails to match.

### Upgrade / Deploy Notes
- Zero SQLite schema migrations; rollback to `v0.2.1` requires only re-pinning `SIFTLAB_VERSION=v0.2.1` and running `docker compose up -d`.

## [0.2.1] - 2026-12-26

### Added
- **Bounded `SSRFEgressProxy`:** Global active-connection cap (`SSRF_PROXY_MAX_CONNECTIONS=64`), per-`pinned_ip` cap (`SSRF_PROXY_MAX_CONNS_PER_HOST=16`) returning `429 Too Many Requests`, header count (`SSRF_PROXY_MAX_HEADERS=100`) and byte caps (`SSRF_PROXY_MAX_HEADER_BYTES=65536`) returning `431 Request Header Fields Too Large`, `StreamReader` line-limit alignment, independent `finally:` slot release, and live `proxy.stats()`.
- **Non-Blocking `/data` Disk Circuit Breaker:** `FileArtifactStore.disk_usage()` / `has_free_space()` and `MIN_FREE_DISK_BYTES` (default `5 GiB`). Returns `507 Insufficient Storage` on `POST /api/v1/jobs` and `POST /ui/jobs`, and runs a single `asyncio.to_thread(sweep_expired)` attempt inside `JobRunner` before failing cleanly with `DISK_LOW_ERROR`.
- **Read-Only Gate Telemetry (`GET /api/v1/stats`):** Requires `jobs:read`; reports `window_days`, `total_jobs`, `by_status`, `by_tier`, `by_client`, normalized `repeated_urls`, `same_domain_burst_days` (`>10`/day), lifetime adaptive relocation/missing totals, disk usage, `disk_low`, and `ssrf_proxy` counters with zero schema migrations and zero secret leakage.
- **Opt-In Soak Checker:** Added standalone `scripts/soak_check.py` (never runs in CI; env-var auth only).

### Upgrade / Deploy Notes
- Zero SQLite schema migrations; rollback to `v0.2.0` requires only re-pinning `SIFTLAB_VERSION=v0.2.0` and running `docker compose up -d`.

## [0.2.0] - 2026-12-24

### Added
- **Repeating `item_selector` Extraction:** Nullable `profiles.item_selector` / `item_selector_type` (`css` or `xpath`), `extraction_results.row_index`, and reserved `jobs.parent_job_id` / `jobs.created_by_key_id` via idempotent `_migrate_v020()`.
- **Multi-Row Parser, Exports & UI:** `extract_records()` with container-relative extraction, `max_items` truncation, row-0-only adaptive fingerprint saving, multi-row `result.csv`/`result.json` (`items`, `item_count`), and updated Selector Lab, Profiles, and Job Detail templates.
- **Agent-Ready `/api/v1/*` Contract Polish:** `GET`/`PATCH /api/v1/profiles/{id}`, `items` on `GET /api/v1/jobs/{id}`, UTF-8 byte-sliced artifact reads (`?max_bytes=&offset=`) with `X-SiftLab-Truncated` / `X-SiftLab-Total-Bytes`, and optional repeating `POST /api/v1/lab/test`.
- **Stateless `stdio` MCP Adapter (`mcp_server/`):** Newline-delimited JSON-RPC 2.0 adapter speaking strictly over `/api/v1/*` with Bearer `sfl_` key (zero SQLite access, zero `/data` mount, zero new deps in `siftlab-app`).
- **Per-Key Queue Cap:** `MAX_QUEUED_JOBS_PER_KEY` (default `50`) returns `429 Too Many Requests` for Bearer API keys while exempting the admin Web UI session.

### Fixed
- **Python 3.12 SSRF Proxy Hang:** Close client `writer` in `_send_error()` to prevent `asyncio.Server.wait_closed()` hangs.
- **Async DNS Offload & Idle Pipe Timeout:** Offload blocking DNS via `async_validate_and_pin_host()` at all 5 async call sites; add `SSRF_PIPE_IDLE_TIMEOUT_S` (default `60s`) with timeout-only peer pipe cancellation preserving normal EOF half-close responses.
- **Bounded Job Claiming & HTTP Byte Cap:** Gate `claim_next_job()` on `http_concurrency + browser_concurrency`; stream Tier 1 HTTP responses with `MAX_HTTP_RESPONSE_BYTES` (default `10 MiB`), aborting cleanly without escalating oversized failures to Chromium.
- **Auth Status Codes:** Return `401 Unauthorized` for missing/invalid/revoked Bearer keys and `403 Forbidden` strictly for valid keys lacking scope.

### Upgrade / Deploy Notes
- Back up SQLite before upgrading using Python's built-in `sqlite3` module (the `sqlite3` CLI binary is not installed in `siftlab-app`): `docker exec siftlab-app python -c "import sqlite3; src=sqlite3.connect('/data/siftlab.db'); dst=sqlite3.connect('/data/siftlab.db.pre-v0.2.0'); src.backup(dst); dst.close(); src.close()"`.
- Note on non-root container hardening (`USER siftlab` in `app/Dockerfile`): if upgrading an existing root-owned `/data` Docker volume, run `docker compose run --rm --user root siftlab-app chown -R siftlab:siftlab /data` once before restarting.
- New optional env vars documented in `.env.example`: `MAX_HTTP_RESPONSE_BYTES`, `MAX_BROWSER_RESPONSE_BYTES`, `MAX_QUEUED_JOBS_PER_KEY`, `SSRF_PIPE_IDLE_TIMEOUT_S`, `MAX_EXTRACT_ITEMS`, `SSRF_PROXY_ALLOWED_PORTS`, `SIFTLAB_COOKIE_SECURE`, `SIFTLAB_STRICT_SECRETS`.

## [0.1.2] - 2026-12-24

### Fixed
- **SSRF IP Pinning:** Prefer IPv4 deterministically in `validate_and_pin_host` so containers without IPv6 egress never fail randomly due to hash/set ordering.

## [0.1.1] - 2026-12-24

### Fixed
- **Browser Worker:** Fixed Playwright dynamic tier and installed Patchright Chromium plus `libatomic1` in `siftlab-browser`.
- **SSRF Egress Proxy Wiring:** Added configurable `SSRF_PROXY_HOST` (`0.0.0.0` in `docker-compose.yml`) and wired `SSRF_EGRESS_PROXY=http://siftlab-app:8899` into `siftlab-browser`.

## [0.1.0] - 2026-12-24

### Added
- **Two-Container Split (Hardened Option A):**
  - `siftlab-app` (`uvicorn --workers 1`, FastAPI, Jinja2/HTMX/Tailwind dark-slate UI, SQLite WAL with `BEGIN IMMEDIATE` and `busy_timeout=5000`).
  - `siftlab-browser` (isolated internal bridge network, zero `/data` mount, `init: true`, `mem_limit: 4g`, `shm_size: 1g`, `X-Worker-Token`, `429 Retry-After`, `DELETE /internal/fetch/{job_id}`, per-job `os.killpg` reaping).
- **Connect-Time IP-Pinning SSRF Egress Proxy:** Blocks loopback, RFC1918, link-local, and Tailscale `100.64.0.0/10` at `connect()` time (no `NET_ADMIN` required), with opt-in `SIFTLAB_ALLOW_PRIVATE_NETWORKS=false`.
- **Lease-Based Durable Queue:** `locked_by`, `lease_expires_at`, `attempt`, `max_attempts`, `run_after`, `cancel_requested`, plus bounded `ProcessPoolExecutor` for CPU-bound parsing and Markdown conversion.
- **Smart Fetcher Escalation:** Tier 1 (`http`) → Tier 2 (`dynamic`) → Tier 3 (`stealth`) → honest `blocked` state, with full per-attempt trace.
- **Adaptive Selector Lab:** Snapshot-first single-record extraction with direct vs. `adaptive_relocated` match badges and similarity scoring.
- **Clean Exports:** Atomic filesystem artifacts (`tmp` → `os.replace`) for Markdown, JSON, CSV, and Raw HTML with configurable retention sweep.
- **Auth & Scoped API Keys:** Admin session cookie + SHA-256 Bearer `sfl_` API keys (`jobs:read`, `jobs:write`, `profiles:write`).
- **CI/CD:** GitHub Actions PR/push test workflow (`ubuntu-latest`) and `linux/amd64` GHCR image + GitHub Release workflow on `v*` tags.

### Upgrade / Deploy Notes
- Copy `.env.example` to `.env`, generate secrets with `openssl rand -hex 32`, and run `docker compose up -d`.
- Phase B (self-hosted deployment) follows the deployment guardrails in `docs/architecture.md`.
