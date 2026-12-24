# SiftLab

**Self-hosted adaptive web extraction, zero bloat.**

Built on [`D4Vinci/Scrapling`](https://github.com/D4Vinci/Scrapling) with 100% free, open-source tools. SiftLab separates the lightweight control plane (`siftlab-app`) from an isolated headless Chromium worker (`siftlab-browser`) so leaked browser tabs can never take down your UI, API, or database.

## Highlights (`v0.1.0`)
- **Two-Container Split (Hardened Option A):** `siftlab-app` (FastAPI, HTMX dark-slate UI, SQLite WAL, `uvicorn --workers 1`, bounded `ProcessPoolExecutor`) + `siftlab-browser` (zero `/data` mount, `init: true`, `mem_limit: 4g`, `shm_size: 1g`, `os.killpg` reaping, `429 Retry-After`, `DELETE /internal/fetch/{job_id}`).
- **Smart Fetcher Escalation:** Fast HTTP/TLS first → dynamic Playwright → Stealth anti-bot only when needed, with full attempt-by-attempt escalation trace.
- **Adaptive Selector Lab:** Snapshot-first selector testing with direct vs. `adaptive_relocated` match badges.
- **Clean Exports:** Markdown (LLM/RAG-ready), JSON, CSV, and Raw HTML written atomically to disk.
- **Security by Default:** Connect-time IP-pinning SSRF egress proxy blocking loopback, RFC1918, link-local, and Tailscale (`100.64.0.0/10`) unless `SIFTLAB_ALLOW_PRIVATE_NETWORKS=true`; 3-scope SHA-256 Bearer API keys (`jobs:read`, `jobs:write`, `profiles:write`).

## Quick Start (Self-Host)
```bash
cp .env.example .env
# Generate strong secrets:
#   openssl rand -hex 32
docker compose up -d
```
Open `http://127.0.0.1:8000` (or front with `tailscale serve` HTTPS on the homelab `existing VM`).

## Self-Hosted GitHub Actions Runner Evaluation
For a **public** repository like `MerverliPy/SiftLab`:
- **PR & branch tests (`ci.yml`) → Keep on `ubuntu-latest`:** GitHub-hosted runners are free for public repos and ephemeral. Running untrusted fork PRs on a homelab self-hosted runner creates a remote code execution risk inside your LAN/Tailscale network.
- **Tag releases (`release.yml`) → `ubuntu-latest` default, optional trusted self-hosted:** If you want faster local Docker layer caching for `siftlab-browser`, you can run a dedicated, isolated runner VM strictly scoped to `push` on `tags: ["v*"]` (never `pull_request`).

## Documentation
- [Technical Architecture](docs/architecture.md)
- [Product & UX Design](docs/design.md)
- [Design Spec](docs/superpowers/specs/2026-12-24-siftlab-design.md)
- [v0.1.0 Implementation Plan](docs/superpowers/plans/2026-12-24-siftlab-v0.1.0.md)
- [Changelog](CHANGELOG.md)

## License
MIT
