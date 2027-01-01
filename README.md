# SiftLab

**Self-hosted adaptive web extraction, zero bloat.**

Built with 100% free, open-source tools. SiftLab separates the lightweight control plane (`siftlab-app`) from an isolated headless Chromium worker (`siftlab-browser`) so leaked browser tabs can never take down your UI, API, or database.

## Highlights (`v0.6.0`)
- **Approachability Redesign:** light/dark themes with a pre-paint system-preference default and an accessible header toggle, guided two-path entry (immediate output vs. structured extraction), plain-language job states with inline `role="alert"` errors, empty states with next actions, watch-diff scope callouts, and seven generic Selector Lab starter patterns.
- **Two-Container Split (Hardened Option A):** `siftlab-app` (FastAPI, HTMX dark-slate UI, SQLite WAL with fully async-offloaded runner/API DB calls, `uvicorn --workers 1 --factory`, bounded `ProcessPoolExecutor`, non-root runtime user) + `siftlab-browser` (zero `/data` mount, `read_only: true`, `cap_drop: ALL`, `no-new-privileges:true`, `init: true`, `mem_limit: 4g`, `shm_size: 1g`, `os.killpg` reaping, `429 Retry-After`, `DELETE /internal/fetch/{job_id}`, `MAX_BROWSER_RESPONSE_BYTES` cap).
- **Smart Fetcher Escalation:** Fast HTTPX Tier 1 first (stream-capped at `MAX_HTTP_RESPONSE_BYTES`) → dynamic Playwright → Stealth (`StealthyFetcher`) only when needed, with full attempt-by-attempt escalation trace and `wait_for_selector` support in API and UI.
- **Adaptive Selector Lab, CSS `attr` & Embedded Metadata:** Single-record or repeating `item_selector` CSS/XPath extraction with optional CSS `attr` (`href`, `src`, `content`, `datetime`), completed-only serialized local JSON row-0 fingerprints (with automatic orphan reaping), byte-capped JSON-LD + OpenGraph/canonical metadata extraction in `result.json` and `/api/v1/lab/test`, and Lab profile load/edit (`PATCH`).
- **Stateless `stdio` MCP Adapter (`mcp_server/`, 18 tools):** Connects OpenCode directly to SiftLab over Tailscale HTTPS using scoped `sfl_` Bearer keys (`siftlab_scrape`, `siftlab_scrape_batch`, `siftlab_get_job`, `siftlab_list_jobs`, `siftlab_cancel_job`, `siftlab_get_artifact`, `siftlab_lab_test`, `siftlab_list_profiles`, `siftlab_get_profile`, `siftlab_save_profile`, `siftlab_delete_profile`, `siftlab_list_watches`, `siftlab_create_watch`, `siftlab_delete_watch`, `siftlab_check_watch`, `siftlab_diff_watch`, `siftlab_list_changes`, `siftlab_get_stats`) with zero SQLite access and zero `/data` mount.
- **Clean Exports:** Markdown (LLM/RAG-ready), JSON, CSV (formula-neutralized), and Raw HTML (served safely as sandboxed `text/plain` attachment) written atomically to disk, with bounded `?max_bytes=&offset=` seek-sliced artifact reads.
- **Workflow & Automation Upgrades:** Jobs search/filtering/pagination, per-key `max_age_s` response cache (also exposed in `siftlab_scrape`), atomic `POST /api/v1/jobs/batch`, `profile_id: "auto"` URL pattern routing, and change-tracking watches with automatic post-check diffing (`row_index=0` single-record scope), `/changes` UI, and Bearer-authenticated `/api/v1/changes/feed.atom`.
- **Security by Default:** Connect-time IP-pinning SSRF egress proxy (async DNS offload, idle pipe timeout, destination port allowlist, NAT64/6to4/Teredo transition CIDR blocking) blocking loopback, RFC1918, link-local, and Tailscale (`100.64.0.0/10`) unless `SIFTLAB_ALLOW_PRIVATE_NETWORKS=true`; fail-closed distinct `SSRF_PROXY_TOKEN` with `407` proxy auth; internal bridge `172.28.240.0/24` denied on `siftlab-app:8000` (`403`) while `:8899` remains available to the worker; strict secret validation; persistent SQLite session `jti` revocation; strict same-origin CSRF checks; login throttling; `401`/`403` auth split; per-key queued-job cap (`429`); 3-scope SHA-256 Bearer API keys (`jobs:read`, `jobs:write`, `profiles:write`).
- **DB Job Retention:** `JOB_RETENTION_DAYS` (`default=90`, `0` disables) prunes only terminal jobs (`completed`/`failed`/`blocked`/`cancelled`) older than configured age, cascading `job_attempts` and `extraction_results`.
- **Self-Hosted Static Assets:** `/static/siftlab.css` and `/static/htmx.min.js` served from the app container, no external CDNs.

## Quick Start (Self-Host)
```bash
cp .env.example .env

# Generate and assign four distinct strong secrets in .env:
#   SIFTLAB_ADMIN_PASSWORD, SIFTLAB_SESSION_SECRET,
#   INTERNAL_WORKER_TOKEN, SSRF_PROXY_TOKEN
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 32

# Optional: pin an explicit release tag in .env (defaults to latest)
#   SIFTLAB_VERSION=v0.6.0

docker compose up -d
```
1. Open `http://127.0.0.1:8000` on the Docker host (or front it with a private HTTPS reverse proxy such as `tailscale serve`) and sign in with `SIFTLAB_ADMIN_PASSWORD`.
2. Create a scoped API key in `/settings` (shown once in a copy banner) for API scripts or `mcp_server/server.py`.
3. Submit a URL in `/jobs`, inspect the captured snapshot in `/lab`, and save a reusable profile in `/profiles`.
4. When finished, run `docker compose down` to stop and clean up containers.

## Self-Hosted GitHub Actions Runner Evaluation
For a **public** repository like `MerverliPy/SiftLab`:
- **PR & branch tests (`ci.yml`) → Keep on `ubuntu-latest`:** GitHub-hosted runners are free for public repos and ephemeral. Running untrusted fork PRs on a homelab self-hosted runner creates a remote code execution risk inside your LAN/Tailscale network.
- **Tag releases (`release.yml`) → `ubuntu-latest` default, optional trusted self-hosted:** If you want faster local Docker layer caching for `siftlab-browser`, you can run a dedicated, isolated runner VM strictly scoped to `push` on `tags: ["v*"]` (never `pull_request`).
- **Soak check:** Standalone `scripts/soak_check.py` (never runs in CI; env-var auth only).

## Documentation
- [Technical Architecture](docs/architecture.md)
- [Product & UX Design](docs/design.md)
- [Design Spec](docs/superpowers/specs/2026-12-24-siftlab-design.md)
- [v0.1.0 Implementation Plan](docs/superpowers/plans/2026-12-24-siftlab-v0.1.0.md)
- [v0.2.0 Implementation Plan](docs/superpowers/plans/2026-12-24-siftlab-v0.2.0.md)
- [v0.2.1 Implementation Plan](docs/superpowers/plans/2026-12-24-siftlab-v0.2.1.md)
- [v0.2.5 Hardening Plan](docs/superpowers/plans/2026-12-28-siftlab-v0.2.5-hardening.md)
- [v0.3.0 Design Spec](docs/superpowers/specs/2026-12-28-siftlab-v0.3.0-design.md)
- [v0.3.0 Implementation Plan](docs/superpowers/plans/2026-12-28-siftlab-v0.3.0.md)
- [v0.4.1 Hardening Plan](docs/superpowers/plans/2026-12-30-siftlab-v0.4.1-hardening.md)
- [v0.5.0 Design Spec](docs/superpowers/specs/2026-12-31-siftlab-v0.5.0-design.md)
- [v0.5.0 Implementation Plan](docs/superpowers/plans/2026-12-31-siftlab-v0.5.0.md)
- [MCP Server](mcp_server/README.md)
- [Security Policy](SECURITY.md)
- [Changelog](CHANGELOG.md)

## License
MIT
