# SiftLab — Design Document

**Tagline:** *Self-hosted adaptive web extraction, zero bloat.*  
**Date:** 2026-12-24  
**Status:** Approved — Hardened Option (A) (`v0.1.0`)  
**Primary Host:** `docker-host` (the homelab Proxmox VE hub, 6-core CPU / host RAM / NVMe storage)  
**Upstream Core:** [`D4Vinci/Scrapling`](https://github.com/D4Vinci/Scrapling) (free, open-source Python scraping framework)  
**Repository Name:** `MerverliPy/SiftLab` *(public repo, public GHCR images)*

---

## 1. Intent & The Why

Users of modern web scraping platforms run into the same recurring friction points:
1. **Brittle selectors** that break silently whenever a site tweaks its CSS classes or DOM structure.
2. **Bot blocks and runaway browser RAM** from launching full headless Chromium for every request instead of escalating only when needed.
3. **Opaque, ad-hoc job management** (CLI scripts with no queue, no retries, no diagnostics, and no easy way to inspect *why* a fetch succeeded or failed).
4. **Noisy raw HTML output** that wastes tokens and requires custom post-processing before it is useful for humans, spreadsheets, or AI agents.
5. **Paid lock-in** for features that can be built cleanly with free, open-source tools.

**SiftLab** solves these problems in a self-hosted, open-source platform built on `D4Vinci/Scrapling`. It runs privately on the owner's **the homelab** homelab (`docker-host`) behind Tailscale, while shipping as a clean two-container Docker Compose package via **GitHub Releases** so anyone can self-host their own instance in minutes.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Functional ASAP (`v0.1.0`):** Deliver a usable thin full-stack vertical slice (Web UI + REST API + isolated browser worker + persistent job queue + exports) in the first release.
- **100% Free & Open-Source Stack:** Zero paid SaaS dependencies required to run core scraping, adaptive parsing, storage, or UI.
- **Smart Fetcher Escalation:** Default to lightweight HTTP/TLS-impersonating fetches first; escalate to dynamic JS rendering and stealth mode only when needed, logging which tier succeeded and why.
- **Adaptive Selector Lab:** Let users test CSS/XPath/text selectors, save Scrapling adaptive fingerprints, and clearly see when an element was relocated after a layout change.
- **Clean Multi-Format Exports:** Output raw HTML, LLM-ready clean Markdown, structured JSON, and CSV from every completed job.
- **Safe Self-Hostable Packaging:** Run privately on `docker-host` over Tailscale HTTPS while shipping a portable `docker-compose.yml` + versioned container images and detailed **GitHub Releases** (`v0.1.0` → `v0.2.0` → `v0.3.0`).

### Non-Goals (`v0.1.0`)
- Multi-tenant public SaaS signup, billing, or hosting strangers on the owner's home IP.
- Built-in free residential proxy network (unreliable/impossible at scale without paid providers; bring-your-own-proxy support arrives in `v0.3.0`).
- Multi-node distributed worker clusters in `v0.1.0` (deferred to an optional Postgres/Redis profile in `v0.3.0`).
- Multi-page spider crawling, repeating list-item extraction, MCP server, optional Discord bot adapter, and cron scheduling in `v0.1.0` (planned explicitly for `v0.1.1` / `v0.2.0` / `v0.3.0`).

### Anti-Goals (Failure even if it technically works)
- **No leaked-browser crashes:** A hung or memory-leaking Chromium tab must never take down the Web UI, REST API, or `docker-host` host.
- **No home-network/host exposure:** `SiftLab` must never expose ports publicly on WAN or weaken the homelab's `lab-label` / L2 isolation boundaries (`docker-host:22,8006` stay blocked from the VM/LXC).
- **No heavy dependency bloat:** Self-hosters should not need 5+ containers (Redis, Postgres, Celery, Node build step) just to run `v0.1.0`.
- **No dependence on `workstation`:** Because `workstation` sleeps when idle, `SiftLab` runs 100% on always-on `docker-host`.

---

## 3. Constraints & the homelab Context

From `a private homelab repository`:
- **`docker-host` (Always-On Proxmox VE):** 6-core CPU (6C/12T), GPU, host RAM (~26 GiB available), NVMe storage (`storage-pool` 1.75 TB thin pool, ~1.83% used). Plenty of headroom for a dedicated `SiftLab` VM/LXC.
- **`dev-host` (dev VM, `lab-label`):** 4 vCPU, 8 GB RAM (6.9 GiB available). Already hosts Homepage (`:443`), `reverse proxy` (`:8092/:8093`), monitoring (`:8090`), dashboard (`:8455`), and OpenCode (`:8080`). **Do not run headless browsers inside `dev-host`.** Keep `dev-host` strictly as a dashboard link/reverse-proxy entry point.
- **Network & ACLs:** Direct 1 GbE backbone `192.0.2.0/24` (gw `192.0.2.1`), Tailscale mesh with `lab-label` ACLs, and L2 isolation blocking `lab-label` VMs from `docker-host:22,8006`.
- **WAN Baseline:** ~broadband — more than enough for typical scraping workloads, but reinforces not exposing a public scraping service.
- **Secrets Hygiene:** Never commit API keys, admin passwords, Tailscale keys, or live tokens to git. Provide `.env.example` only.

---

## 4. Approaches Considered

| Approach | Summary | Tradeoffs | Verdict |
| :--- | :--- | :--- | :--- |
| **A — Single Container** | FastAPI + HTMX + SQLite + Scrapling HTTP & Playwright in one container | Fastest to ship (`~150 MB` idle), simplest Compose file, **but** Chromium memory leaks share the process space with UI and API. | Rejected |
| **B — Full Microservices** | React/Vite SPA + FastAPI + Redis + Postgres + Celery (5+ containers) | Scales horizontally from day one, **but** heavy RAM footprint, slower to reach `v0.1.0`, and painful for casual self-hosters. | Rejected |
| **C — Two-Container Split** | `app` (FastAPI + HTMX/Tailwind + SQLite WAL + HTTP/TLS fetcher) + `browser-worker` (isolated Scrapling Playwright/Stealth pool with hard memory cap & auto-recycle) | Solves runaway browser RAM while staying dead simple (2 containers, zero Redis/Postgres in `v0.1.0`, works in HTTP-only mode if worker is disabled). Clean upgrade path for `v0.2.0`/`v0.3.0`. | **Chosen** |

---

## 5. Architecture & Design (`v0.1.0`)

```mermaid
flowchart LR
    U["User / Browser<br/>(Tailscale HTTPS)"] --> APP
    A["OpenCode / Scripts<br/>(Bearer API Key)"] --> APP
    HP["dev-host Homepage<br/>(Dashboard Link)"] -.-> U

    subgraph Host["Dedicated docker-host VM (or any Docker host)"]
        subgraph APP["app container (FastAPI + HTMX)"]
            UI["Dark-Slate Web UI<br/>(HTMX + Tailwind)"]
            API["REST API + Auth<br/>(API Keys / Admin Session)"]
            ESC["Smart Escalation<br/>Router & Retry Engine"]
            HTTP["Scrapling Fetcher<br/>(Fast HTTP / TLS Impersonation)"]
            PARSE["Adaptive Parser<br/>& Export Engine<br/>(MD / JSON / CSV / HTML)"]
            DB[("SQLite (WAL)<br/>+ Adaptive Storage")]
        end

        subgraph BW["browser-worker container (Isolated)"]
            POOL["Playwright / Stealth Pool<br/>Concurrency Cap (default: 2)<br/>mem_limit + Auto-Recycle"]
        end

        ESC -- "Tier 1: Fast HTTP" --> HTTP
        ESC -- "Tier 2/3: Dynamic or Stealth<br/>(internal Docker network)" --> POOL
        API --- DB
        ESC --- PARSE
        PARSE --- DB
    end
```

### 5.1 `app` Container
- **Stack:** Python 3.12+, FastAPI, **Uvicorn (`--workers 1` enforced)**, Jinja2 + HTMX + Tailwind (no Node.js runtime needed inside the container).
- **Database & Storage:** Single persistent volume `/data` containing:
  - `siftlab.db` (SQLite in `WAL` mode, `busy_timeout=5000`, `wal_autocheckpoint=1000`): lease-based `jobs` (`locked_by`, `lease_expires_at`, `attempt`, `run_after`, `cancel_requested`), `job_attempts`, saved extraction profiles, API keys (hashed), adaptive selector metadata, app settings.
  - `artifacts/`: exported payloads (raw HTML, Markdown, JSON, CSV) written atomically (`tmp` → `os.replace`, never BLOBs) with daily retention cleanup.
  - `adaptive/`: Scrapling's adaptive element fingerprint storage.
- **Background Worker Loop:** In-process `asyncio` job runner using `BEGIN IMMEDIATE` transactions, narrow `JobStore` / `BrowserClient` / `ArtifactStore` interfaces (so `v0.3.0` Postgres/Redis stays additive), configurable concurrency caps (`HTTP_CONCURRENCY=8`, `BROWSER_CONCURRENCY=2`), exponential backoff retries, and clean cancellation/timeouts.
- **CPU Offloading:** Bounded `ProcessPoolExecutor` for Scrapling/lxml matching, adaptive relocation, and Markdown/export conversion so Python GIL contention never starves `/health` or HTMX polling.
- **Auth:**
  - Single admin password (via `.env` `SIFTLAB_ADMIN_PASSWORD`, session cookie) for the Web UI.
  - Scoped API keys (`Authorization: Bearer sfl_...`, stored as SHA-256 hashes) generated/revoked from the Web UI (admin-session-only) with three scopes:
    - `jobs:read` — list, inspect, and export jobs/artifacts
    - `jobs:write` — create/cancel jobs and run Selector Lab tests
    - `profiles:write` — create, update, and delete extraction profiles
  - Binding defaults cleanly so internal Docker users or Tailscale Serve fronts HTTPS.
- **Outbound SSRF Policy (Connect-Time IP-Pinning Proxy):**
  - Default-deny private/RFC1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), loopback, link-local (`169.254.0.0/16`), and Tailscale CGNAT (`100.64.0.0/10`) targets at **`connect()` time** (no `NET_ADMIN` required) for **both** `app` and `browser-worker`, eliminating DNS rebinding TOCTOU and Chromium redirect/subresource bypasses.
  - Controlled via `.env` `SIFTLAB_ALLOW_PRIVATE_NETWORKS=false` so homelab users can explicitly opt in to internal targets if desired.

### 5.2 `browser-worker` Container
- **Isolation:** Separate container on an internal-only Docker bridge network (no published host ports). Authenticated with a shared internal token (`INTERNAL_WORKER_TOKEN`) from `.env`.
- **Scrapling Engines:** Exposes internal HTTP endpoints for `GET <url>` plus optional `wait_for_selector` (stateless fetcher in `v0.1.0`; no stored auth cookies or custom credential headers yet):
  - `dynamic`: Playwright headless Chromium JS rendering.
  - `stealth`: Scrapling StealthyFetcher (anti-bot / Cloudflare challenge evasion).
- **Memory & Stability Guardrails:**
  - Hard Docker `mem_limit: 4g` and `shm_size: 1g` (configurable via `.env`), plus **`init: true` (`tini`)** for zombie reaping.
  - Strict concurrency semaphore (`BROWSER_CONCURRENCY=2` default); returns `429 Retry-After` when full.
  - `worker_hard_deadline < app_http_timeout` (5–10 s margin) plus `DELETE /internal/fetch/{job_id}` cancellation so timed-out requests never create phantom concurrency.
  - Deterministic per-job subprocess/context reaping (`os.killpg` on timeout/cancel) replaces the arbitrary 50-request container bounce.
  - Zero `/data` mount inside `browser-worker` so renderer exploits cannot touch SQLite or API-key hashes.
  - Graceful fallback: if `browser-worker` is disabled or unreachable, `app` stays healthy and runs Tier 1 HTTP/TLS fetches while reporting browser tiers unavailable.

### 5.3 Smart Fetcher Escalation (Pain-Point Solver #1)
When a job uses `mode=auto` (default), SiftLab executes tiers in order and records a structured escalation trace:
1. **Tier 1 (`http`):** Scrapling `Fetcher` with TLS/header impersonation. Fast, minimal RAM.
2. **Tier 2 (`dynamic`):** Escalates if Tier 1 fails due to empty/JS-shell body (e.g., SPA root `<div id="app"></div>` with tiny text ratio), missing expected selector, or configurable trigger rules.
3. **Tier 3 (`stealth`):** Escalates if Tier 1 or Tier 2 encounters known anti-bot signatures (403/503 challenge pages, Cloudflare/Turnstile interstitials, CAPTCHA/verification pages).

Users can also force a specific tier (`http`, `dynamic`, or `stealth`). Every completed or failed job displays **which tier ran, duration, status code, fallback reason, and byte size**. Note: CAPTCHAs/interactive human gates are surfaced honestly as blocked diagnostics—never promised as guaranteed bypasses.

### 5.4 Adaptive Selector Lab (Pain-Point Solver #2)
- Users enter a URL + one or more CSS/XPath/text selectors, toggle **Adaptive Tracking**, and test extraction live.
- **Snapshot-first testing:** Re-running selectors tests instantly against the **last captured HTML snapshot** (polite, zero extra requests), with an explicit **Re-fetch URL** button when a fresh fetch is needed.
- **Single-record profiles in `v0.1.0`:** One flat set of named fields per URL (1 JSON object / 1 CSV row per page). Repeating list/container extraction (`item_selector`) is scheduled for `v0.1.1` / `v0.2.0`.
- Saving a **Profile** stores Scrapling's adaptive element signatures in `/data/adaptive/`.
- Subsequent runs using that profile indicate whether each field matched **directly** or was **adaptively relocated** (with similarity context), eliminating silent selector breakage.

### 5.5 Clean Exports (Pain-Point Solver #3)
Every successful job generates/serves:
- **Markdown** (stripped boilerplate/nav/scripts, clean headings/links/lists — ready for LLMs/RAG)
- **JSON** (metadata + escalation trace + extracted fields + optional raw content)
- **CSV** (flattened structured fields when extracted via selectors)
- **Raw HTML** (snapshot for debugging/re-parsing without re-fetching)

### 5.6 the homelab Deployment (`docker-host`)
- **Dedicated VM (preferred over LXC for clean Docker + Chromium isolation):** `siftlab VM` (`siftlab`, `lab-label`), Ubuntu Server 24.04 LTS, **4 vCPU (`host`)**, **10 GB RAM**, **80 GB NVMe thin disk** (`virtio-scsi-single`, `discard=on`, `ssd=1`). *(Originally planned as `existing VM`; moved to `104` because LXC `103` hosts `existing-lxc`.)*
- **Networking:** Static `192.0.2.10/24` (gw `192.0.2.1`), Tailscale node with `lab-label` ACLs, **L2-blocked from `docker-host:22,8006`** matching `dev-host`.
- **Ingress:** `tailscale serve` HTTPS at `https://siftlab.example.com/`, plus a service tile in `dev-host`'s Homepage dashboard (`Apps` tab).
- **Host Safety:** `app` container capped at `1g`, `browser-worker` capped at `4g`–`6g`, leaving generous RAM headroom inside the VM and ~16 GiB untouched on `docker-host`.

### 5.7 Self-Hosting, Rollout Phases & GitHub Releases Strategy
- **Rollout phases:**
  - **Phase A (Repo & Local Verification):** Build, test, and publish `MerverliPy/SiftLab` (public MIT repo), `docker-compose.yml`, `.env.example`, GitHub Actions CI/GHCR release pipeline (`ghcr.io/merverlipy/siftlab-app` and `ghcr.io/merverlipy/siftlab-browser`), and `v0.1.0` GitHub Release.
  - **Phase B (the homelab Deployment):** Provision `siftlab VM` (`siftlab`, `192.0.2.10`, `lab-label`) on `docker-host`, apply L2 firewall blocks for `docker-host:22,8006`, enable `tailscale serve` HTTPS, deploy the GHCR Compose stack, and add a tile to `dev-host`'s Homepage dashboard.
- **Repo structure:** `MerverliPy/SiftLab` with MIT license, `README.md`, `CHANGELOG.md`, `docker-compose.yml`, `.env.example`, `docs/`, `app/`, and `browser-worker/`.
- **Release discipline:** Every release (`v0.1.0`, `v0.2.0`, …) includes a `CHANGELOG.md` entry and detailed GitHub Release notes covering new features, breaking changes, upgrade commands, and verified test status.

| Version | Focus |
| :--- | :--- |
| **`v0.1.0`** | Two-container split, Smart Fetcher Escalation, Adaptive Selector Lab (single-record, snapshot-first), MD/JSON/CSV/HTML exports, persistent SQLite job queue, 3-scope Bearer API keys, SSRF default-deny guardrails, dark-slate HTMX Web UI, Docker Compose + public GHCR images, Phase B `docker-host` deployment. |
| **`v0.2.0`** | Optional **`discord-bot` Compose profile** (slash commands, progress embeds, small file exports + Web UI deep links), repeating **list/container extraction** (`item_selector`), built-in **MCP server** (plugs directly into OpenCode on `dev-host`), multi-page **Spider engine** with sitemap discovery, rate limiting, and pause/resume checkpoints. |
| **`v0.3.0`** | Cron **scheduling**, DOM/content **change diffing + webhook alerts**, bring-your-own **proxy pool manager**, optional **Postgres + Redis** Compose profile for multi-node scaling. |

---

## 6. Left to the Builder (Minor Implementation Decisions)

- Exact SQLite table schema and migration helper (lightweight SQL migrations or Alembic).
- Exact HTML-to-Markdown library choice (e.g., `markdownify` / `trafilatura` — pick whichever is cleanest, actively maintained, and MIT/Apache licensed).
- Specific HTMX polling intervals (e.g., 2s while job is `queued`/`running`) and Tailwind dark-slate styling tokens.
- Exact base Docker image digests and Playwright Chromium install flags inside `browser-worker`.
- Whether to include a simple `Makefile` or `scripts/release.sh` helper for local checks and tagging.
