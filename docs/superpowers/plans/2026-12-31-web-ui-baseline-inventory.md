# Web UI Baseline: Source Walkthrough and Capability Inventory

**Date:** 2026-12-31  
**Method:** Read-only review of templates, CSS, application code, product documentation, five user-provided PDF page captures, and live Playwright browser testing against a local instance (v0.5.3).  
**Related:** [Design](../specs/2026-12-31-web-ui-approachability-design.md) · [Phased plan](2026-12-31-web-ui-approachability.md) · [UI Testing Skill](../../../.config/opencode/skills/siftlab-ui-testing/SKILL.md)

## First-use journeys

### Immediate output

1. The Jobs page presents a URL field, fetch mode, profile selection, optional `wait_for_selector`, and **Run Scrape**. It has a first-job empty state. The current entry point does not explicitly offer a choice between immediate and structured output. [`jobs.html`](../../../app/templates/jobs.html)
2. Jobs are listed with status, URL, tier, HTTP status, and duration; selecting a URL opens the job. Automatic list refresh is conditional on active jobs and an unfiltered first page. [`jobs.html`](../../../app/templates/jobs.html)
3. Job detail shows status, errors when available, escalation attempts, extracted fields when present, embedded metadata, and an artifact viewer. It links to Markdown, JSON, CSV, and HTML artifacts and provides a copy action for the selected artifact. [`job_detail.html`](../../../app/templates/job_detail.html)

**Usability hypotheses to test:** The first form exposes technical choices before explaining their purpose; users may not know that “no profile” can still produce useful output or where to find the result. Polling behavior on filtered or later pages may be surprising. Artifact links do not by themselves explain format suitability. These are hypotheses, not observed participant failures.

### Structured extraction

1. A user can open Selector Lab from job detail. The Lab uses a captured job snapshot and provides profile loading, editable selector rows, optional repeating-item selectors, a test action, JSON output, and profile saving. [`job_detail.html`](../../../app/templates/job_detail.html) · [`lab.html`](../../../app/templates/lab.html)
2. Field rows support CSS, XPath, and text selectors, optional attributes, and adaptive/required flags. Repeating rows use an `item_selector` with CSS or XPath. The parser and UI already support single-record and repeating profiles. [`lab.html`](../../../app/templates/lab.html) · [Product design](../../design.md)
3. There is no visual field picker in the reviewed Lab template. Users currently supply selectors; feasibility of a safe visual picker is still open.

**Usability hypotheses to test:** Terminology such as snapshot, selector, adaptive, and `item_selector`, plus JSON-oriented feedback, may make the path difficult for beginners. Verify whether users can discover how to return from a successful test to a reusable profile and future job.

## Existing capabilities

| Area | Source evidence | Planning implication |
| --- | --- | --- |
| Results | Job detail exposes Markdown, JSON, CSV, and raw HTML artifact links and text previews; fields, multiple rows, and metadata may also appear. [`job_detail.html`](../../../app/templates/job_detail.html) | Improve explanation and access before assuming new formats are needed. Check actual download/preview behavior in a browser. |
| Extraction | Lab tests captured snapshots without a new fetch, and can save or update profiles with field and repeating-item selectors. [`lab.html`](../../../app/templates/lab.html) · [Product design](../../design.md) | Build on existing structured extraction; keep manual selectors and snapshot-first behavior. |
| Watches | UI creates and manually checks watches; completed checks automatically update the watch and may record diffs. Diffs are explicitly labeled as first-row only. [`changes.html`](../../../app/templates/changes.html) · [`runner.py`](../../../app/runner.py) | Scheduling and notifications are not established by these UI paths; inventory deployment and other integrations before proposing automation. |
| Themes | Shared HTML sets a dark class and CSS declares `color-scheme: dark`. [`base.html`](../../../app/templates/base.html) · [`siftlab.css`](../../../app/static/siftlab.css) | A light theme and theme choice require design and implementation; confirm any other configuration before finalizing. |
| Mobile | Viewport metadata, wrapping layouts, and a 768px CSS breakpoint exist. [`base.html`](../../../app/templates/base.html) · [`siftlab.css`](../../../app/static/siftlab.css) | These do not prove phone usability. Test navigation, forms, and tables on phone widths and iPhone Safari; the jobs table container uses `overflow-hidden`. |
| Accessibility | Several Jobs controls use placeholders without visible associated labels, the Lab snapshot label is not associated via `for`, and the artifact tabs declare roles without visible `aria-selected` updates in their switch function. [`jobs.html`](../../../app/templates/jobs.html) · [`lab.html`](../../../app/templates/lab.html) · [`job_detail.html`](../../../app/templates/job_detail.html) | Verify accessible names, keyboard interaction, focus visibility, status announcements, and contrast in a real browser. This source review is not a conformance audit. |

## User-provided page captures

The five PDFs in the repository root depict Jobs, Selector Lab, Profiles, Changes & Watches, and Settings at a narrow rendered width. They identify the captured deployment as v0.5.2, while the checked-out [`app/__init__.py`](../../../app/__init__.py) identifies v0.5.3 (commit `41a014d`); do not treat screenshots as proof of identical current runtime behavior. The PDFs are user-provided local evidence, not release assets; the Settings capture contains operational information and partial key identifiers and should not be committed without review and redaction.

- **Jobs:** The form stacks, while the visible table is cut off after the URL column; long URLs and placeholder text are truncated. The capture has many existing jobs, so it does not show a first-use empty state.
- **Selector Lab:** Controls extend close to or beyond the panel edge, placeholders are clipped, and introductory text uses several implementation terms. The capture shows an untested initial state, not a completed extraction.
- **Profiles:** The profile table headings are clipped on the right, and the creation form presents selector JSON and `item_selector` immediately. No saved profile is shown.
- **Changes & Watches:** The empty-state page exposes the first-row limitation but describes it using implementation terminology; it does not show a watch check or diff.
- **Settings:** Key management and operational health appear together; the capture is insufficient to assess key creation, revocation, or accessibility.

These are observations of the PDF renderings, not proof of a specific device, interactive browser viewport, or user outcome. No job-detail capture was supplied. Prioritize testing clipped content and controls in a real phone browser.

## Automation discovery

The current UI exposes manually triggered watch checks, and the [watch endpoint](../../../app/main.py) enqueues a job; the [runner](../../../app/runner.py) automatically updates and compares completed watch jobs. The authenticated Atom feed and API enable external consumers, but this review found no in-app scheduler or notification implementation in `app/`; do not interpret old roadmap mentions as shipped functionality.

| Candidate | User value and implications | Relative scope |
| --- | --- | --- |
| Scheduled watch checks | Reduces manual checking. Requires persistence, restart and missed-run policy, duplicate/overlap control, quotas, and visibility into next/last run. | Large |
| Notifications | Makes changes discoverable. Requires delivery configuration, secret handling, retries, failure visibility, and careful outbound-network policy; users still need checks. | Large |
| Clearer manual workflow and Atom feed | Improves existing capabilities without promising scheduling; explain checks, baseline, first-row limits, and authenticated feed access. | Small–medium |

**Recommendation, pending release-owner decision:** Prioritize the existing manual watch workflow for the redesign; defer built-in scheduling and notifications to separately specified work unless discovery identifies a stronger need. User demand has not been independently validated; no time estimates or deployment-wide absence claims are implied by the relative scope.

**Release-owner direction:** Decide automation scope later; do not treat the recommendation as an approved deferral.

## Agent-assisted live walkthrough: tool evaluation

The available tool catalog exposes no dedicated browser interaction tool. The repository's Python environment can import Playwright, and Chromium headless shell has been installed. A Playwright-driven agent successfully exercised a disposable SiftLab instance, recording screenshots, checking navigable flows and browser errors, and inspecting desktop/mobile layouts. Chromium phone emulation is not iPhone Safari; real Safari or an appropriate device/browser service is still needed for that check.

An agent is not a substitute for a project-team participant: it has prior knowledge of this product and cannot provide independent evidence of a human newcomer's comprehension or unassisted task completion. Record agent observations separately from participant results. Do not point automated create/delete or scrape actions at the user's existing deployment without explicit authorization; do not record secrets in screenshots or logs.

**Status:** Live agent walkthrough performed on 2026-12-31 against local instance (v0.5.3). Results recorded in the live test results section above.

## Live agent-operability test results

A Playwright-driven agent tested the SiftLab web UI against a local instance (v0.5.3) with browser worker online. Tests covered navigation, responsive layout, keyboard accessibility, color contrast, ARIA attributes, error states, and form interactions. These are **agent-operability observations**, not human usability evidence.

### Test environment

| Component | Status |
|---|---|
| SiftLab App | Running at `127.0.0.1:8000` (v0.5.3) |
| Browser Worker | Running at `127.0.0.1:8001` (online) |
| Playwright Chromium | Headless shell installed |
| Test credentials | Generated per-session, stored in `/tmp/siftlab-test-secrets.env` |

### Comprehensive test suite results

**14 tests in 42.7 seconds: 9 passed, 4 warnings, 1 failed**

| Section | Passed | Warnings | Failed |
|---|---|---|---|
| Navigation | 4 | 1 | 0 |
| Responsive | 2 | 2 | 0 |
| Accessibility | 2 | 1 | 0 |
| Error Handling | 0 | 0 | 1 |
| Forms | 1 | 0 | 0 |

### Confirmed UI issues

| Issue | Severity | Evidence | Location | Status |
|---|---|---|---|---|
| No visible focus indicator | High | `focus_visible: false` in keyboard test | All pages | ✅ **Fixed** — `:focus-visible` styles added |
| No skip navigation link | Medium | No `a[href^="#"]` found | All pages | ✅ **Fixed** — Skip link added to `base.html` |
| Table overflow at 375px viewport | Medium | Jobs: 560px in 341px container; Profiles: 523px in 341px container | Jobs, Profiles | ✅ **Fixed** — `overflow-x: auto` on mobile |
| Missing `aria-label` on form controls | Medium | 3 SELECTs (Jobs), 6 elements (Lab), 1 (Profiles), 1 (Changes), 3 INPUTs (Settings) | All form pages | ✅ **Fixed** — 39 ARIA labels added |
| No `role="navigation"` on nav element | Low | 0 `role` attributes on nav | All pages | ✅ **Fixed** — `role="navigation"` added |
| Raw error messages shown | Low | `http_404`, `Execution error: [Errno 32] Broken pipe` displayed directly | Job detail | ⏳ Open (Phase 2) |
| No light theme | Medium | CSS is dark-only (`color-scheme: dark`) | All pages | ⏳ Open (Phase 2) |
| No journey mapping for results | Medium | Job detail/results/preview/download not redesigned | Job detail | ⏳ Open (Phase 2) |

### What passed

- **Navigation:** All 5 nav links work correctly (Jobs, Selector Lab, Profiles, Changes, Settings)
- **Color contrast:** 63 text elements checked, 0 low-contrast issues (all ratios ≥ 4.5:1)
- **Form interactions:** URL input has `required`, all buttons enabled
- **Keyboard navigation:** 20 focusable elements in logical tab order, skip link works
- **ARIA attributes:** 39 labels, 11 roles, 0 missing labels
- **Empty states:** Profiles and Changes show appropriate empty-state messages
- **Login error:** Invalid password shows error message correctly
- **Guided entry choice:** Two paths visible, keyboard accessible, advanced options available

### Code review findings addressed (commit `bcceaeb`)

- Added `.env.test` to `.gitignore` (secrets exposure risk)
- Removed unused `path` field from forms
- Added `profile_id` and `wait_for_selector` to immediate form (advanced controls)
- Merged duplicate `selectPath()` loops
- Added shared test fixtures to `conftest.py`
- Renamed misleading test name
- Removed dead `choice-card` class
- Fixed honesty wording ("ready to use" → "extract its main content")
- Fixed "Stealth (for protected sites)" → "Stealth"
- Scoped mobile grid collapse to stats cards only
- Removed redundant ARIA in lab.html
- Strengthened 13 test assertions

### Screenshots

Saved to `/tmp/siftlab-spike/comprehensive-test/`:
- Desktop (1280px): `jobs.png`, `selector_lab.png`, `profiles.png`, `changes.png`, `settings.png`
- Mobile (375px): `jobs-mobile.png`, `selector_lab-mobile.png`, `profiles-mobile.png`, `changes-mobile.png`

### Test artifacts

- Comprehensive test script: `/tmp/siftlab-spike/comprehensive-test-suite.py`
- Results JSON: `/tmp/siftlab-spike/comprehensive-test/comprehensive-test-results.json`
- Environment setup script: `/tmp/siftlab-test-start.sh`
- UI testing skill: `~/.config/opencode/skills/siftlab-ui-testing/`

### End-to-end pipeline verification

A full end-to-end scrape test confirmed the complete pipeline works:

| Metric | Value |
|---|---|
| Test URL | `https://example.com` |
| Job ID | `job_6979f779db9b46dd` |
| Job status | `completed` |
| Total time | 7.5 seconds |
| HTTP result | 200 OK, 88ms, 577 bytes |
| Markdown extraction | 307 bytes content |
| Console errors | 0 |

**Pipeline steps verified:**
1. Login → authenticated successfully
2. URL submission → `https://example.com` with HTTP mode
3. Job creation → queued, then dispatched to browser worker
4. HTTP fetch → 200 OK in 88ms
5. Markdown extraction → clean content produced
6. Artifact viewer → displays extracted content correctly
7. Artifact links → Markdown, JSON, CSV, HTML all present
8. Selector Lab integration → snapshot loaded with job ID
9. Re-run button → available on completed job
10. Console errors → none

**Conclusion:** The backend pipeline (app → browser worker → extraction → artifacts) is fully operational. UI issues identified in the test suite are frontend-only and do not affect core functionality.

## Hands-on work still needed

- Recruit project-team participants and run each journey without assistance; record tasks, environment, completion, time if useful, points of confusion, and failures. No participant testing was performed for this inventory.
- Check actual desktop and phone layouts, iPhone Safari, keyboard/focus behavior, accessible names, theme contrast, status updates, copy, and artifact links with realistic data.
- Confirm automation and export behavior across API, configuration, and deployment, not just the reviewed UI; document any external scheduling integrations separately.
- Compare visual picker approaches and untrusted-content isolation with a security-focused feasibility review; do not embed executable captured content in the application origin.
- Use the findings to inform the prototype and phase boundaries. Phase 0 remains open until its remaining discovery and release decisions are complete.
