# SiftLab — Product & UX Design

> **Tagline:** *Self-hosted adaptive web extraction, zero bloat.*  
> **Companion docs:** [Technical Architecture](architecture.md) · [Brainstorming Spec](superpowers/specs/2026-12-24-siftlab-design.md)

---

## 1. Design Goals & Principles

SiftLab exists to replace brittle scripts, noisy HTML dumps, and runaway browser containers with a calm, transparent control panel that anyone can self-host.

1. **Explain every fetch:** Never just say *"failed"* or *"success"*. Always show which tier ran (`HTTP`, `Dynamic`, `Stealth`), how long it took, HTTP status, and *why* it escalated.
2. **Respect the target & the user's time:** Selector Lab tests against the **last captured HTML snapshot** by default (instant, zero wasted requests) and only re-fetches when asked.
3. **Calm, zero-build UI:** Match the dark-slate aesthetic of **the homelab's Homepage** dashboard using server-rendered HTML + HTMX + Tailwind CSS. Fast on desktop and iPhone Safari without a heavy JavaScript SPA.
4. **Honest about limits:** CAPTCHAs and hard anti-bot gates render clearly as `Blocked` with diagnostic details rather than faking reliability.
5. **API-first for automation & future channels:** Every UI button maps cleanly to `/api/v1/*`, making the `v0.2.0` optional Discord bot and MCP server thin adapters over the same platform.

---

## 2. Pain-Point → Solution Matrix

| Common Scraping Pain Point | How SiftLab Solves It (`v0.1.0`) |
| :--- | :--- |
| Selectors break silently after redesigns | **Adaptive Selector Lab** saves local JSON element fingerprints (`app/parser.py`) and flags fields as `Direct` vs. `Relocated` (with heuristic similarity score). |
| Headless browsers eat RAM & crash the app | **Two-container split** (`browser-worker` isolated with `mem_limit: 4g`, `shm_size: 1g`, `init: true`, per-job `os.killpg` reaping) + **HTTP-first smart escalation**. |
| Scripts crash with no history or retries | **Persistent SQLite job queue** with retries, backoff, status badges, and full escalation trace per job. |
| Raw HTML wastes LLM tokens / needs cleanup | Built-in **Clean Exports** generating Markdown, JSON, CSV, and Raw HTML for every job. |
| Hard to self-host or share safely | **Two-container Docker Compose**, public GHCR images, SSRF default-deny, and 3-scope `sfl_` API keys. |

---

## 3. Visual Design System

Cohesive with **the homelab** (`#0F172A` dark slate, crisp borders, high-contrast status pills):

| Token | Value / Usage |
| :--- | :--- |
| **Background** | `#0B1120` (deep slate canvas), `#111827` / `#1E293B` (cards & panels) |
| **Borders** | `#334155` (subtle 1px dividers) |
| **Primary Accent** | `#38BDF8` (sky blue — primary buttons, active nav, HTTP tier badge) |
| **Typography** | System sans-serif for UI; monospace (`ui-monospace`) for URLs, selectors, traces, and JSON/Markdown previews |
| **Status Badges** | `Queued` (slate) · `Running` (sky, animated pulse) · `Completed` (emerald `#22C55E`) · `Blocked` (amber `#F59E0B`) · `Failed` (rose `#F43F5E`) · `Cancelled` (zinc) |
| **Tier Badges** | `HTTP` (emerald/sky) · `Dynamic` (violet) · `Stealth` (amber) |
| **Match Badges** | `Direct` (emerald) · `Relocated` (amber — adaptive match) · `Missing` (rose) |

---

## 4. Navigation & Core Screens (`v0.1.0`)

Top navigation bar (collapses cleanly on mobile):
**`SiftLab`** | `Jobs` | `Selector Lab` | `Profiles` | `Settings` | `[Browser Worker: Online]` *(live pill)*

### 4.1 Dashboard & Jobs Queue (`/` and `/jobs`)
At-a-glance status bar + live-polling job table (HTMX polls every 2s only while jobs are `queued`/`running`).

```text
+-------------------------------------------------------------------------+
| SiftLab   [Jobs]  [New Scrape]  [Selector Lab]  [Profiles]  [Settings]  |
|                                                ● Browser Worker: Online |
+-------------------------------------------------------------------------+
| [ Active: 2 ]  [ Completed (24h): 48 ]  [ Blocked: 3 ]  [ HTTP%: 79% ]  |
+-------------------------------------------------------------------------+
| Quick Scrape: [ https://example.com/article        ] [Auto ▼] [Run Now] |
+-------------------------------------------------------------------------+
| Status     URL                         Tier      Profile      Time      |
| ● Done     example.com/pricing         HTTP      pricing-v1   210 ms    |
| ● Done     spa-app.example.com         Dynamic   —            2.4 s     |
| ● Blocked  protected.example.com       Stealth   —            6.1 s     |
| ● Running  news.example.com            HTTP...   headlines    1.2 s     |
+-------------------------------------------------------------------------+
```

### 4.2 Job Detail & Escalation Trace (`/jobs/{id}`)
Shows *what happened and why*, plus tabbed export viewers and one-click downloads:
- **Header:** URL, status badge, final tier badge, total duration, HTTP status, `[Open in Selector Lab]`, `[Re-run]`, `[Cancel]` (if active).
- **Escalation Trace Timeline:**
  1. `Tier 1 (HTTP)` → `200 OK`, `1.8 KB`, `142 ms` — *Escalated: JS shell detected (`<div id="root">` with 14 visible chars)*
  2. `Tier 2 (Dynamic)` → `200 OK`, `84.2 KB`, `1,920 ms` — *Succeeded: DOM rendered cleanly*
- **Output Tabs** (client-side tabs using already-captured artifacts):
  - `Markdown` (rendered preview + copy button) — `<script>`/`<style>` stripped, LLM/RAG-ready
  - `JSON` (syntax-highlighted trace + extracted fields)
  - `CSV` (flat table + download) — single-record or multi-row when using `item_selector` profile
  - `Raw HTML` (source snapshot preview + download, served with `Content-Sandbox` + `nosniff`)
- **Copy** button copies the currently-selected artifact text to clipboard
- **[Re-run]** and **[Cancel]** buttons (active jobs only)

### 4.3 Adaptive Selector Lab (`/lab`)
Two-pane interactive workspace (stacks vertically on mobile) designed around **snapshot-first testing**:

```text
+-------------------------------------------------------------------------+
| Selector Lab                                                            |
| Target URL: [ https://example.com/product     ] [Re-fetch URL] [Auto ▼] |
| Snapshot: Captured 2m ago via Dynamic (84.2 KB)                         |
+------------------------------------+------------------------------------+
| Selectors (Single-Record v0.1.0 /   | Live Extraction Preview           |
| Repeating v0.2.0 with `item_selector`)                            |
|                                    |                                    |
| Field: title       [CSS ▼] [✓ Adp] | title     [Direct]                 |
| [ h1.product-title               ] | "Pro Mechanical Keyboard"          |
|                                    |                                    |
| Field: price       [CSS ▼] [✓ Adp] | price     [Relocated 0.89]         |
| [ .old-price-class               ] | "$129.00" (moved to span.p-val)    |
|                                    |                                    |
| [+ Add Field]   [Test on Snapshot] | Profile Name: [ product-page     ] |
|                                    |                   [Save Profile]   |
+------------------------------------+------------------------------------+
```

- **Key UX detail:** Editing a selector and clicking **Test on Snapshot** parses the saved `raw.html` locally without triggering any outbound traffic (`auto_save: false` by default).
- **Adaptive feedback:** When a saved profile's CSS class changes on a future fetch, the field renders an amber **`Relocated`** badge with the similarity score so the user knows it *worked* and can optionally update the stored selector.
- **Attribute extraction, embedded metadata & profile editing (`v0.3.0`):** Selectors support optional `"attr"` (e.g. `"href"`, `"src"`, `"content"`, `"datetime"`) with adaptive relocation preserved; `/api/v1/lab/test` and `result.json` include byte-capped JSON-LD + OpenGraph/canonical `"metadata"`; and Selector Lab lets you load and `PATCH` existing profiles directly while listing up to `100` recent snapshots (plus any explicit `?job_id=`). `/ui/jobs` also exposes optional `wait_for_selector`.

### 4.4 Profiles (`/profiles`)
- Saved **single-record** extraction profiles: name, URL hint, field count, last used, and actions (`Test in Lab`, `Edit`, `Run Scrape`, `Delete`).
- Also supports **repeating list/container extraction** profiles via `item_selector` / `item_selector_type` / `row_index`, producing multi-row CSV/JSON outputs.
- UI actions: `Edit` pre-fills the form for updating, `Delete` removes the profile.
- Clear note that single-record profiles work with `item_selector=None`, and repeating profiles use `item_selector` with a CSS or XPath selector.

### 4.5 Settings & API Keys (`/settings`) — *Admin Session Only*
- **API Keys panel:** Create key with name + checkboxes for `jobs:read`, `jobs:write`, `profiles:write`. Displays the full `sfl_...` token **once** in a copy modal; table shows prefix, scopes, last-used timestamp, and `[Revoke]`.
- **System Health panel:** `app` version (matches GitHub Release tag), `browser-worker` status/active browsers/`max_browsers` (plus `429` backpressure counter), SQLite size, disk usage, and SSRF policy badge (`Private Networks: Blocked` / `Allowed`).
- **Retention:** Configurable artifact cleanup age (e.g., default `30 days` via `ARTIFACT_RETENTION_DAYS`); read-only `JOB_RETENTION_DAYS` setting for job queue pruning (`default=90`, `0` disables).
- **Trusted Proxies:** Comma-separated list of trusted proxy IPs/CIDRs (e.g., `127.0.0.1,::1,testclient`) configured via `SIFTLAB_TRUSTED_PROXIES`. Forwarded header fields (`X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`) are only honored when the request peer matches a trusted proxy.
- **SSRF Proxy Token:** Optional `INTERNAL_WORKER_TOKEN`-scoped token (wired to `INTERNAL_WORKER_TOKEN` in `docker-compose.yml`) for the connect-time IP-pinning egress proxy; when set, `CONNECT` and `GET` requests require `Proxy-Authorization: Basic <b64(siftlab:<token>)` or receive `407 Proxy Authentication Required`.

---

## 5. Export Format Contracts

### `result.json`
```json
{
  "job_id": "job_01J...",
  "url": "https://example.com/product",
  "final_url": "https://example.com/product",
  "status": "completed",
  "tier_used": "dynamic",
  "http_status": 200,
  "duration_ms": 2062,
  "escalation_trace": [
    {
      "attempt_num": 1,
      "tier": "http",
      "status_code": 200,
      "duration_ms": 142,
      "bytes": 1840,
      "outcome": "escalated",
      "escalation_reason": "js_shell_detected"
    },
    {
      "attempt_num": 2,
      "tier": "dynamic",
      "status_code": 200,
      "duration_ms": 1920,
      "bytes": 84200,
      "outcome": "succeeded",
      "escalation_reason": null
    }
  ],
  "fields": {
    "title": { "value": "Pro Mechanical Keyboard", "match_mode": "direct", "similarity": 1.0 },
    "price": { "value": "$129.00", "match_mode": "adaptive_relocated", "similarity": 0.89 }
  },
  "metadata": {
    "json_ld": [{ "@type": "Product", "name": "Pro Mechanical Keyboard" }],
    "open_graph": { "og:title": "Pro Mechanical Keyboard" },
    "canonical_url": "https://example.com/product",
    "truncated": false
  },
  "markdown_path": "/api/v1/jobs/job_01J.../artifacts/markdown",
  "html_path": "/api/v1/jobs/job_01J.../artifacts/html"
}
```

### `content.md`
Clean article/main-content Markdown stripped of `<script>`, `<style>`, `<noscript>`, `<svg>`, `<nav>`, and `<footer>` boilerplate (preferring `<main>` or `<article>` when present)—ready to paste directly into LLMs or RAG pipelines.

### `result.csv`
Single header row (`job_id,url,tier_used,<field_1>,<field_2>,...`) with one data row per completed job using a single-record profile, or multiple rows (with `row_index`) when using a repeating `item_selector` profile.

---

## 6. Future UX Preview: Deferred `v0.3.1+` Candidates

Future capabilities are gated by live `GET /api/v1/stats` telemetry and real-world dogfooding (see [v0.3.0 Design Spec](superpowers/specs/2026-12-28-siftlab-v0.3.0-design.md)):
- **Pull-Only Watches + Structured Diffing (`/changes` inbox)** if passive recurring monitoring proves to be the dominant workload.
- **Freshness Caching (`max_age_s`) + Bounded Batching (`parent_job_id`)** if multi-URL agent sessions prove dominant.
- Out-of-tree thin chat clients (e.g., Discord) remain external consumers of `/api/v1/*` rather than a core Compose profile.
