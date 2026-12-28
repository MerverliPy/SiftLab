# SiftLab

**Self-hosted adaptive web extraction, zero bloat.**

Built with 100% free, open-source tools. SiftLab separates the lightweight control plane (`siftlab-app`) from an isolated headless Chromium worker (`siftlab-browser`) so leaked browser tabs can never take down your UI, API, or database.

## Highlights (`v0.2.5`)
- **Two-Container Split (Hardened Option A):** `siftlab-app` (FastAPI, HTMX dark-slate UI, SQLite WAL, `uvicorn --workers 1 --factory`, bounded `ProcessPoolExecutor`, non-root runtime user) + `siftlab-browser` (zero `/data` mount, `init: true`, `mem_limit: 4g`, `shm_size: 1g`, `os.killpg` reaping, `429 Retry-After`, `DELETE /internal/fetch/{job_id}`, `MAX_BROWSER_RESPONSE_BYTES` cap).
- **Smart Fetcher Escalation:** Fast HTTPX Tier 1 first (stream-capped at `MAX_HTTP_RESPONSE_BYTES`) → dynamic Playwright → Stealth (`StealthyFetcher`) only when needed, with full attempt-by-attempt escalation trace.
- **Repeating `item_selector` & Adaptive Selector Lab:** Single-record or repeating CSS/XPath container extraction with local atomic JSON row-0 fingerprints, direct vs. `adaptive_relocated` match badges, and multi-row CSV/JSON previews.
- **Stateless `stdio` MCP Adapter (`mcp_server/`):** Connects OpenCode directly to SiftLab over Tailscale HTTPS using scoped `sfl_` Bearer keys (zero SQLite access, zero `/data` mount).
- **Clean Exports:** Markdown (LLM/RAG-ready), JSON, CSV (formula-neutralized), and Raw HTML (served safely as sandboxed `text/plain` attachment) written atomically to disk, with bounded `?max_bytes=&offset=` seek-sliced artifact reads.
- **Security by Default:** Connect-time IP-pinning SSRF egress proxy (async DNS offload, idle pipe timeout, destination port allowlist) blocking loopback, RFC1918, link-local, and Tailscale (`100.64.0.0/10`) unless `SIFTLAB_ALLOW_PRIVATE_NETWORKS=true`; strict secret validation; CSRF origin checks; login throttling; `401`/`403` auth split; per-key queued-job cap (`429`); 3-scope SHA-256 Bearer API keys (`jobs:read`, `jobs:write`, `profiles:write`).
- **DB Job Retention:** `JOB_RETENTION_DAYS` (`default=90`, `0` disables) prunes only terminal jobs (`completed`/`failed`/`blocked`/`cancelled`) older than configured age, cascading `job_attempts` and `extraction_results`.
- **Self-Hosted Static Assets:** `/static/siftlab.css` and `/static/htmx.min.js` served from the app container, no external CDNs.

## Quick Start (Self-Host)
```bash
cp .env.example .env

# Generate and assign three distinct strong secrets in .env:
#   SIFTLAB_ADMIN_PASSWORD, SIFTLAB_SESSION_SECRET, INTERNAL_WORKER_TOKEN
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 32

# Optional: pin an explicit release tag in .env (defaults to latest)
#   SIFTLAB_VERSION=v0.2.5

docker compose up -d
```
1. Open `http://127.0.0.1:8000` on the Docker host (or front with `tailscale serve` HTTPS on the homelab `siftlab VM`) and sign in with `SIFTLAB_ADMIN_PASSWORD`.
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
- [MCP Server](mcp_server/README.md)
- [Changelog](CHANGELOG.md)

## License
MIT
