# Changelog

All notable changes to **SiftLab** will be documented in this file and published in GitHub Releases.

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
