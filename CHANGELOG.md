# Changelog

All notable changes to **SiftLab** will be documented in this file and published in GitHub Releases.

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
- Back up SQLite before upgrading: `docker exec siftlab-app sqlite3 /data/siftlab.db ".backup /data/siftlab.db.pre-v0.2.0"`.
- New optional env vars documented in `.env.example`: `MAX_HTTP_RESPONSE_BYTES`, `MAX_QUEUED_JOBS_PER_KEY`, `SSRF_PIPE_IDLE_TIMEOUT_S`, `MAX_EXTRACT_ITEMS`.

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
- Phase B (`docker-host` `siftlab VM` deployment) follows the `deployment-guardrails` guardrails in `docs/architecture.md`.
