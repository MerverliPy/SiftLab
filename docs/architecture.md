# SiftLab — Technical Architecture

> **Status:** Current architecture reference (reconciled with `v0.4.1`)  
> **Companion docs:** [Product & UX Design](design.md) · [v0.3.0 Design Spec](superpowers/specs/2026-12-28-siftlab-v0.3.0-design.md) · [v0.3.0 Plan](superpowers/plans/2026-12-28-siftlab-v0.3.0.md)

---

## 1. System Overview

**SiftLab** uses a **two-container split** (`app` + isolated `browser-worker`) powered by [`D4Vinci/Scrapling`](https://github.com/D4Vinci/Scrapling). Separating the lightweight API/UI/HTTP plane from the headless Chromium plane ensures runaway browser memory or hung tabs never crash the control plane, while keeping self-hosting to a single `docker compose up` with zero external database or queue services in `v0.1.0`.

```mermaid
flowchart TB
    subgraph Clients["Clients"]
        UI_U["Human Operator<br/>(Web Browser)"]
        API_C["Scripts / AI Agents<br/>(Bearer sfl_... key)"]
        HP["dev-host Homepage<br/>(Service Tile Link)"]
    end

    subgraph Ingress["Private Ingress (Phase B: the homelab)"]
        TS["tailscale serve HTTPS<br/>https://siftlab.example.com/"]
    end

    subgraph VM["Dedicated Host (docker-host siftlab VM or any Docker Host)"]
        subgraph NetPub["Docker bridge: siftlab-edge"]
            APP["siftlab-app (FastAPI + HTMX)<br/>mem_limit: 1g · port 8000"]
        end

        subgraph NetInt["Docker bridge: siftlab-internal (internal: true)<br/>subnet 172.28.240.0/24 · :8000 denied"]
            BW["siftlab-browser (Playwright / Stealth)<br/>mem_limit: 4g · read_only · no host ports"]
        end

        VOL[("/data volume<br/>siftlab.db (WAL)<br/>artifacts/ · adaptive/")]

        APP --- VOL
        APP -- "HTTP :8001 + X-Worker-Token" --> BW
        BW -- "SSRF proxy :8899 (Proxy-Authorization)" --> APP
    end

    UI_U --> TS
    API_C --> TS
    HP -.-> TS
    TS --> APP
```

---

## 2. the homelab Deployment Topology (Phase B)

SiftLab runs on **always-on `docker-host`** (`6-core CPU 6C/12T · GPU · host RAM · NVMe storage`) inside its own isolated VM—keeping `dev-host` (`dev VM`, 8 GB RAM) lightweight and avoiding any dependence on `workstation` (which sleeps when idle).

| Node / Layer | Spec / Setting | Purpose |
| :--- | :--- | :--- |
| **`docker-host` Host** | ~20 GiB RAM avail (pre-VM) · 1.71 TiB NVMe `storage-pool` | Hosts `siftlab VM` with ~14 GiB RAM still available. |
| **`siftlab VM` (`siftlab`)** | Ubuntu 24.04 LTS · 4 vCPU (`host`) · 10 GB RAM · 80 GB NVMe thin (`virtio-scsi-single`, `discard=on`, `ssd=1`) | Runs Docker Engine + `SiftLab` Compose stack. |
| **LAN Backbone** | `192.0.2.10/24` (gw `192.0.2.1`) | Direct 1 GbE link; L2-blocked from `docker-host:22,8006` matching `dev-host`. |
| **Tailscale Mesh** | `lab-label` · `https://siftlab.example.com/` | Tailnet-only HTTPS via `tailscale serve`. Zero public WAN ports. |
| **`dev-host` Homepage** | Clickable HTTPS tile in `Apps` tab | Opens SiftLab in its own tab (no iframe / no `reverse proxy` needed). |

> **Container RAM budget inside `siftlab VM`:** `siftlab-app` capped at `1g`, `siftlab-browser` capped at `4g` (configurable up to `6g` via `.env`), leaving ample headroom for OS page cache, Docker, and SQLite WAL checkpoints.

---

## 3. Component Responsibilities

### 3.1 `siftlab-app` Container
- **Runtime:** Python 3.12+, FastAPI, **Uvicorn (`--workers 1` enforced)**, Jinja2 + HTMX + self-hosted dark-slate CSS (no Node.js build step or external CDN).
- **Subsystems:**
  - **Web UI Router:** Server-rendered dark-slate dashboard, job monitor (HTMX 2s polling while active), Selector Lab, Profiles, API Keys, Settings.
  - **REST API Router (`/api/v1/*`):** Full programmatic access for job creation, status/trace inspection, profile management, and artifact downloads.
  - **Auth Middleware:** Session cookie for admin UI (`SIFTLAB_ADMIN_PASSWORD`) + SHA-256 hashed Bearer API keys (`sfl_...`) for API clients.
  - **Narrow Adapter Interfaces:** `JobStore`, `BrowserClient`, and `ArtifactStore` protocols keep business logic decoupled so storage, browser, and artifact backends remain cleanly swappable.
  - **Background Worker Loop:** In-process `asyncio` dispatcher polling the lease-based SQLite `jobs` table (`BEGIN IMMEDIATE`, `busy_timeout=5000`, `wal_autocheckpoint=1000`) with every `SqliteJobStore` call offloaded via `asyncio.to_thread()`, bounded semaphores (`HTTP_CONCURRENCY=8`, `BROWSER_CONCURRENCY=2`), lease renewal heartbeats, ownership-guarded completion, bounded busy-worker requeue, timeouts, and authoritative cancellation flags. Completed jobs carrying `watch_id` run automatic watch baseline/diff updates off the event loop.
  - **Bounded `ProcessPoolExecutor`:** Offloads CPU-bound BeautifulSoup/lxml matching, adaptive attribute (`SelectorSpec.attr`) & byte-capped JSON-LD/OpenGraph metadata extraction (`app/parser.py`), and HTML→Markdown conversion so Python GIL contention cannot starve `/health` or HTMX polling. Worker processes return adaptive fingerprint deltas without touching disk; the main process merges and persists them atomically only for `completed` jobs under a shared `asyncio.Lock` (also shared with `/api/v1/lab/test` and profile deletion).
  - **Smart Escalation Router:** Orchestrates Tier 1 (`http`) → Tier 2 (`dynamic`) → Tier 3 (`stealth`) fallback logic and persists an attempt-by-attempt trace.
  - **Tier 1 HTTP Fetcher:** Async `httpx` client with browser-like headers and streaming `MAX_HTTP_RESPONSE_BYTES` enforcement running through the connect-time IP-pinning SSRF egress proxy.
  - **Artifact, Job & Adaptive Retention Sweep:** Daily background sweep (offloaded via `asyncio.to_thread`) deleting expired `/data/artifacts/<job_id>/` directories while protecting watch baseline/last job artifacts, pruning terminal DB jobs past `JOB_RETENTION_DAYS`, sweeping expired `revoked_sessions`, and reaping orphaned `/data/adaptive/prof_*.json` files.

### 3.2 `siftlab-browser` Container (`browser-worker`)
- **Runtime:** Python 3.12+, FastAPI (internal only), pinned `browser_worker/requirements.lock` (`pip install --no-deps`) with Scrapling, Playwright, and Patchright Chromium, **`init: true` (`tini`)** for PID 1 zombie reaping.
- **Network Isolation:** Attached **only** to `siftlab-internal` (`internal: true` bridge, fixed subnet `172.28.240.0/24`) with zero published host ports and **zero `/data` mount** (zero access to SQLite or API-key hashes). Every worker request requires `X-Worker-Token: <INTERNAL_WORKER_TOKEN>`. The app denies `172.28.240.0/24` peers on `:8000` (`403`) while leaving the SSRF egress proxy on `:8899` reachable. The browser container runs read-only with `HOME=/tmp`, so Chromium crashpad state stays on tmpfs.
- **Engines:**
  - `dynamic`: Playwright headless Chromium JS rendering.
  - `stealth`: Scrapling `StealthyFetcher` for anti-bot / Cloudflare interstitial handling.
- **Stability Guardrails:**
  - Hard `mem_limit: 4g` and `shm_size: 1g` (prevents Chromium `/dev/shm` crashes).
  - Concurrency semaphore (`BROWSER_CONCURRENCY=2`); returns **`429 Too Many Requests` + `Retry-After`** when saturated.
  - **Deadline & Cancellation Contract:** `worker_hard_deadline < app_http_timeout` (5–10 s margin) so the worker always aborts before `app` gives up, preventing phantom concurrency. Supports `DELETE /internal/fetch/{job_id}` for immediate cancellation.
  - **Deterministic Process Reaping:** Per-job subprocess/context execution with `os.killpg` cleanup on timeout/cancel reclaims 100% of Chromium RSS deterministically—replacing the arbitrary 50-request container bounce.
  - Stateless `GET <url>` + optional `wait_for_selector` (no cookies or secrets persisted inside the browser worker). Chrome traffic exits through the authenticated SSRF egress proxy when `SSRF_EGRESS_PROXY` is set; the worker rejects missing/placeholder `SSRF_PROXY_TOKEN` under the same fail-closed rules as the app.
- **Graceful Degradation:** If `siftlab-browser` is stopped, omitted, or unhealthy, `siftlab-app` reports `browser_worker: unavailable` on `/health` and continues serving Tier 1 (`http`) jobs normally.

---

## 4. Smart Fetcher Escalation Flow

```mermaid
sequenceDiagram
    participant U as User / API
    participant Q as SQLite Job Queue
    participant E as Escalation Router
    participant H as Tier 1: HTTP/TLS (app)
    participant B as Tier 2/3: browser-worker
    participant P as Parser & Exporter

    U->>Q: POST /api/v1/jobs (url, mode=auto, profile_id?)
    Q->>E: Dispatch job (status=running)
    E->>E: SSRF check (scheme, DNS -> IP)
    E->>H: Fetch URL (impersonated TLS/headers)
    alt Looks complete (non-empty text, no challenge, selector matched)
        H-->>E: 200 HTML + timing
    else JS shell / missing expected selector
        E->>B: POST /internal/fetch (mode=dynamic)
        B-->>E: 200 Rendered HTML (or challenge signal)
        opt Anti-bot / 403 / 503 challenge detected
            E->>B: POST /internal/fetch (mode=stealth)
            B-->>E: 200 HTML or blocked diagnostics
        end
    end
    E->>P: Extract fields (adaptive tracking) + build MD/JSON/CSV/HTML
    P->>Q: Save artifacts, trace rows, job status=completed|blocked|failed
```

### Escalation Heuristics (Auto Mode)
- **Tier 1 → Tier 2 (`dynamic`):** Triggered if body is tiny/empty, matches common SPA shells (e.g., `<div id="root"></div>` / `<div id="app"></div>` with very low visible text ratio), or a required profile selector returns 0 matches.
- **Tier 1/2 → Tier 3 (`stealth`):** Triggered on HTTP `403`/`429`/`503` with challenge signatures (Cloudflare interstitial, JS challenge markers, Turnstile/verification markers).
- **Honest Blocked State:** If Tier 3 still lands on an interactive CAPTCHA or human verification gate, SiftLab marks the job **`blocked`** with the exact reason and HTTP snapshot rather than looping indefinitely or claiming guaranteed bypass.

---

## 5. Internal Worker API Contract

All endpoints live strictly on `http://browser-worker:8001` inside `siftlab-internal` and require `X-Worker-Token`.

| Method & Path | Purpose | Payload / Response |
| :--- | :--- | :--- |
| `GET /internal/health` | Liveness & pool stats | `{ status, active_browsers, max_browsers, requests_served, rss_mb }` |
| `POST /internal/fetch` | Execute Tier 2 or Tier 3 fetch (`429 Retry-After` if full) | Req: `{ job_id, url, tier: "dynamic"\|"stealth", wait_for_selector?, deadline_ms, max_response_bytes? }` → Res: `{ ok, status_code, final_url, html, duration_ms, error? }` |
| `DELETE /internal/fetch/{job_id}` | Cancel active render (`os.killpg`) | `{ cancelled: bool, job_id }` |


### 5.1 Public `/api/v1/*` Contract

Bearer API keys require `Authorization: Bearer sfl_...` unless noted as Admin UI session only. Scope failures return `403`; missing/invalid/revoked credentials return `401`.

| Method & Path | Required auth / scope | Purpose / notes |
| :--- | :--- | :--- |
| `POST /api/v1/jobs` | `jobs:write` | Create job; optional `max_age_s` cache hit returns `200`, `X-SiftLab-Cache: hit`, and `"cache_hit": true`. |
| `POST /api/v1/jobs/batch` | `jobs:write` | Atomically insert cache-miss child jobs under `parent_job_id="batch_<hex>"`. |
| `GET /api/v1/jobs` | `jobs:read` | List/filter jobs with `limit`, `status`, `search`, `offset`, `parent_job_id`. |
| `GET /api/v1/jobs/{job_id}` | `jobs:read` | Job detail with attempts, extracted fields, and repeating items. |
| `POST /api/v1/jobs/{job_id}/cancel` | `jobs:write` | Request cancellation and notify the browser worker. |
| `GET /api/v1/jobs/{job_id}/artifacts/{name}` | `jobs:read` | `html`, `markdown`, `json`, or `csv` slices via `max_bytes`/`offset` and truncation headers. |
| `POST /api/v1/lab/test` | `jobs:write` (`profiles:write` when `auto_save=true`) | Parse a saved snapshot and optionally persist adaptive fingerprints. |
| `GET /api/v1/profiles`, `GET /api/v1/profiles/{id}` | `jobs:read` | List or fetch extraction profiles. |
| `POST /api/v1/profiles`, `PATCH /api/v1/profiles/{id}`, `DELETE /api/v1/profiles/{id}` | `profiles:write` | Create, update, or delete profiles (deletion also removes fingerprints). |
| `POST /api/v1/keys`, `DELETE /api/v1/keys/{id}` | Admin UI session only | Key management; `POST /api/v1/keys` is **Form-encoded** (`name`, repeated `scopes`) and returns the raw key once. |
| `GET /api/v1/watches`, `POST /api/v1/watches`, `DELETE /api/v1/watches/{id}` | `jobs:read` / `profiles:write` | Manage pull-only watches. |
| `POST /api/v1/watches/{id}/check` | `jobs:write` | Enqueue a watch check job tagged with `watch_id`; completion auto-diffs `row_index=0`. |
| `POST /api/v1/watches/{id}/diff` | `jobs:write` | Manual backwards-compatible baseline/diff for an existing completed job (`row_index=0`). |
| `GET /api/v1/changes`, `GET /api/v1/changes/feed.atom` | `jobs:read` (Bearer or admin session) | Change inbox JSON or Atom feed; **`feed.atom` is Bearer-authenticated**, not a public toggle. |
| `GET /api/v1/stats` | `jobs:read` | Read-only gate telemetry, disk status, and SSRF proxy counters. |

---

## 6. Storage & Data Model (`/data`)

```text
/data/
├── siftlab.db              # SQLite database (WAL mode, busy_timeout=5000)
├── artifacts/
│   └── <job_id>/
│       ├── raw.html        # Captured snapshot (used by Selector Lab re-parse)
│       ├── content.md      # Clean LLM-ready Markdown
│       ├── result.json     # Metadata + escalation trace + extracted fields
│       └── result.csv      # Flattened single-record or multi-row fields (when profile used)
└── adaptive/               # Local atomic JSON adaptive element fingerprint store (app/parser.py)
```

### Core SQLite Tables (`v0.1.0` – `v0.4.1`)
| Table | Key Columns |
| :--- | :--- |
| `jobs` | `id`, `url`, `mode` (`auto`/`http`/`dynamic`/`stealth`), `profile_id` (nullable), `status` (`queued`/`running`/`completed`/`blocked`/`failed`/`cancelled`), `locked_by`, `lease_expires_at`, `attempt`, `max_attempts`, `run_after`, `cancel_requested`, `tier_used`, `http_status`, `duration_ms`, `error_summary`, `created_at`, `started_at`, `finished_at`, `parent_job_id`, `created_by_key_id`, `watch_id` (nullable) |
| `job_attempts` | `id`, `job_id`, `attempt_num`, `tier`, `status_code`, `duration_ms`, `bytes`, `escalation_reason`, `outcome`, `created_at` |
| `profiles` | `id`, `name`, `description`, `target_url_pattern`, `selectors_json`, `item_selector` (nullable), `item_selector_type` (default `css`), `updated_at` |
| `extraction_results` | `id`, `job_id`, `profile_id`, `field_name`, `value`, `match_mode` (`direct`/`adaptive_relocated`/`missing`), `similarity`, `row_index` (default `0`) |
| `api_keys` | `id`, `name`, `key_prefix` (`sfl_...`), `key_hash` (SHA-256), `scopes` (`jobs:read`, `jobs:write`, `profiles:write`), `last_used_at`, `revoked_at`, `created_at` |
| `settings` | `key`, `value`, `updated_at` (non-secret runtime preferences such as retention days and default timeouts) |
| `watches` | `id`, `name`, `url`, `mode`, `profile_id`, `wait_for_selector`, `baseline_job_id`, `last_job_id`, `created_at` |
| `watch_changes` | `id`, `watch_id`, `previous_job_id`, `current_job_id`, `diff_json`, `created_at` (self-contained diff records) |
| `revoked_sessions` | `jti` (primary key), `expires_at` (persistent logout/session revocation across restarts) |

---

## 7. Security Model

### 7.1 Auth & Scopes
- **Web UI Admin Session:** Single password configured via `SIFTLAB_ADMIN_PASSWORD` in `.env`, issued as an `HttpOnly`, `SameSite=Lax` signed cookie containing a per-session `jti` nonce. Legacy two-part session tokens without `jti` are rejected (one-time re-login after upgrade), and logout revocations persist in SQLite `revoked_sessions` across restarts. Unsafe cookie-authenticated requests require a same-origin `Origin`/`Referer` or `Sec-Fetch-Site` signal. Only the admin session can create/revoke API keys or edit settings.
- **API Keys (`sfl_<random>`):** Shown once on creation, stored solely as SHA-256 hashes. Three scopes:
  - `jobs:read` — list/inspect jobs, attempts, and download artifacts.
  - `jobs:write` — create/cancel jobs and run Selector Lab snapshot/re-fetch tests (`auto_save=False`).
  - `profiles:write` — create, update, and delete extraction profiles, and persist adaptive fingerprints via `POST /api/v1/lab/test` (`auto_save=True`).

> **Atomic artifacts:** All files under `/data/artifacts/<job_id>/` are written to a temp file and atomically moved into place via `os.replace` (never stored as SQLite BLOBs). Exports use short-lived read queries so `-wal` checkpoints are never pinned.

### 7.2 Outbound SSRF Defense-in-Depth (Connect-Time IP-Pinning Proxy)
Because `siftlab VM` sits on `192.0.2.0/24` and the `lab-label` Tailscale mesh, naive pre-flight URL checks fail against TTL=0 DNS rebinding and Chromium subresource/redirect bypasses. Outbound fetches enforce SSRF protection at **`connect()` time** (zero `NET_ADMIN` required, so rootless Docker & restricted VPS self-hosters keep working):
1. Allowed schemes: `http` and `https` only (rejects `file://`, `ftp://`, `gopher://`, etc.).
2. **In-path IP-pinning HTTP/CONNECT egress proxy:** Resolves hostname once, validates every resolved IP against the blocklist, and dials the validated IP directly—eliminating DNS rebinding TOCTOU:
   - Loopback (`127.0.0.0/8`, `::1`)
   - RFC1918 private (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`)
   - Link-local & cloud metadata (`169.254.0.0/16`, `fe80::/10`)
   - Tailscale CGNAT (`100.64.0.0/10`)
   - Multicast/reserved ranges
3. **Both tiers routed identically:** Tier 1 (`httpx`) and Tiers 2/3 (Chromium via proxy config) pass every request, redirect hop, and iframe/subresource through the same validator (including the default destination port allowlist `{80, 443, 8080, 8443}` when private networks are blocked).
4. **Opt-in override:** `SIFTLAB_ALLOW_PRIVATE_NETWORKS=false` by default. Setting it to `true` allows homelab users to explicitly scrape internal apps.

### 7.3 Secrets Hygiene
- `.env` is gitignored; repository ships `.env.example` only.
- Four distinct strong secrets are required in `.env`: `SIFTLAB_ADMIN_PASSWORD`, `SIFTLAB_SESSION_SECRET`, `INTERNAL_WORKER_TOKEN`, and `SSRF_PROXY_TOKEN`. Compose has no fallback between them; placeholder or `dev-*` values fail closed.
- Secrets are never logged or returned by any API endpoint; settings exposes only whether `SSRF_PROXY_TOKEN` is configured.

---


### 7.4 SSRF Proxy Token (`407`) & Trusted Proxies

- **`SSRF_PROXY_TOKEN` (required, fail-closed):** A fourth distinct secret independent of `INTERNAL_WORKER_TOKEN`. Placeholder values are always rejected; missing or `dev-*` values are rejected under strict secrets or whenever the proxy binds a non-loopback host. The proxy validates `Proxy-Authorization: Basic <b64(siftlab:<token>)>` on every CONNECT/GET request. Failure returns `407 Proxy Authentication Required` with `Proxy-Authenticate: Basic realm="siftlab-proxy"`, releases connection slots without leaking, and never forwards `Proxy-*` headers upstream.
- **`SIFTLAB_TRUSTED_PROXIES`**: Comma-separated list of trusted proxy IPs, CIDRs, or `"*"`. When `request.client.host` matches a trusted proxy, forwarded header fields (`X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`) are honored for login rate-limiting, cookie `Secure` flag, and CSRF origin checks. Default: `("127.0.0.1", "::1")` (parsed from `SIFTLAB_TRUSTED_PROXIES` env var). Untrusted peers have all forwarded headers ignored.
- **`X-SiftLab-SSRF-Blocked`**: Response header `X-SiftLab-SSRF-Blocked: 1` added to `403` replies when the SSRF proxy blocks a request (e.g., loopback, RFC1918, link-local, Tailscale CGNAT). This header is also checked in `_fetch_tier1_http()` to mark jobs `status="blocked"` with `escalation_reason="ssrf_blocked"` without escalating to stealth tier.
- **`407 Proxy Authentication Required`**: Returned by the SSRF egress proxy when the `Proxy-Authorization` header is missing or wrong. Returns `407` with `Proxy-Authenticate: Basic realm="siftlab-proxy"` and does NOT increment active connection slots.
- **Internal Bridge Isolation (`:8000` vs `:8899`):** `siftlab-internal` uses fixed subnet `172.28.240.0/24`. ASGI middleware denies HTTP requests on `siftlab-app:8000` from `SIFTLAB_INTERNAL_DENY_CIDRS` (Compose sets `172.28.240.0/24`) with `403`, preventing the browser container from reaching admin/API routes directly while keeping `siftlab-app:8899` open to the browser worker's egress proxy.

### 7.5 Self-Hosted `/static` Assets

- `/static/siftlab.css` and `/static/htmx.min.js` are self-hosted via FastAPI `StaticFiles` at `/static`, eliminating CDN dependencies.
- `base.html` and `login.html` reference `/static/siftlab.css` and `/static/htmx.min.js` instead of `cdn.tailwindcss.com` / `unpkg.com`.
- CSS defines dark-slate tokens: `canvas` (`#0B1120`), `panel` (`#111827`), `card` (`#1E293B`), `line` (`#334155`), `accent` (`#38BDF8`).
- All utility classes used across the 7 templates are covered.

### 7.6 `--factory` Startup

- Both `app/Dockerfile` and `browser_worker/Dockerfile` use `uvicorn ... --factory` to launch the app via `app.main:create_app` and `browser_worker.server:create_worker_app` factory functions.
- This enables lazy app initialization (no module-level `app = create_app()`), avoids import-side effects at startup, and supports zero-downtime restarts.
- The `--factory` flag is required for the lazy ASGI pattern described in Task 4.

## 8. Release & CI/CD Pipeline

- **Repository:** `https://github.com/MerverliPy/SiftLab` (public, MIT License).
- **GitHub Actions Workflows:**
  - **On PR / push to `main`:** Run `ruff`, `mypy`, and `pytest` unit/integration tests (mocked fetchers, TTL=0 DNS-rebinding/redirect/`100.64.0.0/10` SSRF suite, lease/SIGKILL recovery, adaptive relocation) on **`ubuntu-latest`** with `permissions: contents: read` *(free for public repos, safe against untrusted fork PRs; live-browser tests stay opt-in)*.
  - **On tag `v*`:** Build **`linux/amd64`** Docker images from pinned lockfiles (`requirements.lock` for app; `browser_worker/requirements.lock` installed with `--no-deps` for browser), push to:
    - `ghcr.io/merverlipy/siftlab-app:<version>` + `:latest`
    - `ghcr.io/merverlipy/siftlab-browser:<version>` + `:latest`
    - Smoke-test published containers with four distinct random secrets, `/health` online check, disposable local HTML/JS fixture scrapes in `dynamic` and `stealth` tiers, `407` proxy-auth negative check, `browser → app:8000` `403` check, and default-deny SSRF block check, with unconditional teardown.
  - **Self-Hosted Runner Evaluation:** For a **public** GitHub repo, do **not** attach PR checks from arbitrary forks to a `docker-host` self-hosted runner (untrusted PR code execution risk inside the homelab). Keep `pull_request` on free `ubuntu-latest`; optionally add an isolated, ephemeral self-hosted runner scoped **strictly** to trusted `push` on `main` / `tag v*` image builds.
  - **GitHub Release:** Detailed release notes from `CHANGELOG.md` covering features, breaking changes, upgrade commands, and verification notes.

---

## 9. Implemented vs. Planned Evolution

- **Implemented (`v0.2.0` – `v0.4.1`):**
  - **Repeating list/container extraction** (`item_selector`) and **adaptive CSS attribute extraction** (`SelectorSpec.attr`, e.g. `href`/`src`/`content`/`datetime`).
  - **Byte-capped embedded metadata extraction** (all valid JSON-LD blocks, OpenGraph/Twitter tags, and canonical URL in `result.json` and `/api/v1/lab/test`, excluding `__NEXT_DATA__`).
  - Stateless **`stdio` MCP adapter** (`mcp_server/server.py`, 10 tools including `siftlab_lab_test`, `siftlab_list_jobs`, `siftlab_cancel_job`, `siftlab_save_profile`, `siftlab_delete_profile`, and configurable `preview_max_bytes`).
  - Full async SQLite offloading in `JobRunner`, completed-only serialized adaptive fingerprint persistence, automatic orphan reaping, `profiles:write` gating on `lab/test` `auto_save=True`, bounded SSRF proxy (`407` auth + port allowlist + caps), and self-hosted static UI assets.
  - **`v0.4.x` workflow and hardening features:** `max_age_s` freshness caching, atomic batch submission (`parent_job_id`), `profile_id: "auto"` URL pattern routing, `/jobs` search/pagination, pull-only watches with automatic completion diffing (explicit `row_index=0` single-record scope) and potential baseline-artifact protection, `/changes` UI + Bearer-authenticated Atom feed, `/data` disk circuit breaker, `GET /api/v1/stats` telemetry, fail-closed four-secret configuration, internal `:8000` bridge denial, persistent session revocation, and strict CSRF checks.
- **Deferred (`v0.5.0+`):**
  - Multi-user auth / RBAC / OIDC; Redis / Postgres backends and multi-worker horizontal scaling; `linux/arm64` GHCR builds; a third-container SSRF proxy split; and MCP tools for watches/changes/batch/stats.
