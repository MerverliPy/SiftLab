# SiftLab Web UI Approachability — Phased Plan

**Date:** 2026-12-31  
**Status:** Planning draft; no implementation authorized by this document alone  
**Design:** [Approachability specification](../specs/2026-12-31-web-ui-approachability-design.md)  
**Version and baseline:** Release version unassigned; source reviewed at `41a014d` (v0.5.3); supplied captures show v0.5.2. Reconcile against the actual implementation baseline before work begins.

## Working rules

Deliver a broad redesign in phases without sacrificing existing workflows. The end state gives comparable attention to onboarding, everyday use, visual design, and accessibility; sequencing is not a permanent ranking. For implementation, use failing tests first, verify RED, implement minimally, then run targeted and full tests on Python 3.12 under the repository's timeout guidance. Review code changes against standards and this spec. Preserve API compatibility, legacy schemas, security controls, and the no-new-runtime-dependencies rule unless separately approved.

## Phase 0 — Baseline and discovery

- [x] Inventory current screens, output formats, exports, accessibility behavior, responsive layouts, theme handling, and backend support; reconcile current behavior with existing docs and concurrent work. See [baseline inventory](2026-12-31-web-ui-baseline-inventory.md).
- [ ] Walk both prospective first-use paths and representative jobs, profile/Lab, and watch/change tasks. Record friction and current unassisted completion using project-team participants. Note that internal participants may not represent newcomers. **Agent walkthrough performed; participant testing still needed — run it with the [participant testing protocol](2027-01-01-participant-testing-protocol.md).**
- [x] Evaluate visual picker approaches for individual fields and repeating rows, including snapshot isolation, untrusted content, security, accessibility, selector quality, and fallback to manual selectors. Document a recommendation and estimated scope. See [feasibility](2026-12-31-ui-picker-feasibility.md).
- [x] Inventory automation capabilities and user needs; compare scheduling, notifications, and other candidates with operational and security implications. **Done:** [automation feasibility memo](2027-01-01-automation-feasibility.md) — existing capability is external automation (API keys + MCP watch tools + Atom feed); no in-app scheduler or push notification exists. User needs remain unvalidated; five participant questions are recorded in the memo and belong in the testing protocol.
- [ ] Decide after discovery whether picker and automation belong in this release or subsequent work. Record decisions and update scope before implementation; neither blocks nor is excluded by default. **Inputs ready:** [picker feasibility](2026-12-31-ui-picker-feasibility.md) and [automation memo](2027-01-01-automation-feasibility.md), each with a recommendation and decision checklist. Awaiting the release owner.

**Exit:** A documented baseline, design direction, and explicit picker/automation decisions or decision owners; outstanding unknowns are visible.

**Current discovery status:** [Source and PDF inventory](2026-12-31-web-ui-baseline-inventory.md), [picker feasibility](2026-12-31-ui-picker-feasibility.md), [automation feasibility](2027-01-01-automation-feasibility.md), and live agent testing are documented. The release owner chose to decide automation scope later; the automation memo now supplies its recommendation (docs-only scheduling recipe + watch-check quota hardening now; in-app scheduling and notifications deferred pending participant needs). Picker inclusion remains undecided. Live agent testing confirmed the full pipeline works (E2E scrape: 7.5s, 0 errors) and identified 6 UI issues (no focus indicator, no skip link, table overflow at 375px, missing aria-labels) — all since fixed in Phase 1/2. Participant testing and iPhone Safari checks remain open. Agent-assisted browser testing is available via the `siftlab-ui-testing` skill.

## Phase 1 — Design foundation and first journey

- [x] Define reusable light/dark styles, accessible interaction states, responsive layouts, and plain-language conventions; retain compatibility with the existing stack. **Implemented:** focus indicators (`:focus-visible`), skip navigation link, ARIA labels on 39 form elements, `role="navigation"` on nav, mobile table scroll styles, `.sr-only` utility. **Note:** Light theme not yet implemented (Phase 2).
- [x] Design and implement the guided entry choice: immediate output or structured extraction. Preserve access to advanced settings and show honest progress, failures, and next steps. **Implemented:** Two-path entry choice with plain-language descriptions, keyboard accessible cards, advanced options in collapsible `<details>` for both paths.
- [x] Connect each path to results and clearly labeled preview/download actions using available capabilities; specify and separately review any necessary backend changes. **Done in Phase 2:** job detail now has a breadcrumb, a "What to do next" panel, and separate labeled Preview and Download results sections; the only backend change is rendering the jobs page inline on a rejected submission (status codes and messages preserved).
- [x] Add focused regression tests, keyboard and focus checks, labels and contrast checks, and desktop/phone checks. Run the full suite. **Implemented:** `tests/test_ui_accessibility.py` (20 tests), `tests/test_ui_entry_choice.py` (16 tests), comprehensive Playwright test suite, all 309 pytest tests pass. **Note:** iPhone Safari testing still needed (requires real device). Light theme contrast testing deferred to Phase 2.
- [ ] Have project-team participants attempt both paths without assistance; record completion, friction, limitations, and follow-up fixes. **Protocol:** [participant testing protocol](2027-01-01-participant-testing-protocol.md) (tasks T1–T10, seeds, and recording template).

**Exit:** Both paths reach useful available output or explain actionable failure; core checks pass and known gaps are documented.

**Phase 1 status (2026-12-31):** 4 of 5 items complete. Guided entry choice, accessibility foundation, and responsive mobile styles implemented and verified. Code review findings addressed (7 fixes committed as `bcceaeb`). Remaining: participant testing (needs human participants), iPhone Safari testing (needs real device), job detail/results journey mapping (Phase 2 scope).

## Phase 2 — Everyday workflows

- [x] Redesign jobs/results, profiles/Selector Lab, and watches/changes for coherent navigation, discoverability, empty states, errors, and next actions; preserve existing capabilities. **Implemented:** one `h1` per page, with a plain-language subtitle on jobs, Lab, profiles, changes, and job detail (Settings keeps its section-level "API Keys" heading); breadcrumb on job detail; empty states with next actions for filtered jobs, profiles, watches, changes, and Lab; inline `role="alert"` error regions replacing `window.alert()` everywhere (including Settings and job cancel). Failed scrape submissions re-render the jobs page with the inline error instead of a bare fragment; `/jobs/{id}` for a missing job renders an HTML 404 page with next actions; download links render only when an artifact exists, so pruned and failed jobs never offer links that resolve to a JSON 404.
- [x] Make existing watch-diff scope and unavailable/pruned job behavior clear. Preserve snapshot-first Lab behavior. **Implemented:** "What watch diffs compare" callout (baseline snapshot, `row_index=0` only, what is not compared), watch rows link existing baseline/last jobs and mark missing ones `(pruned)`, job detail explains pruned artifacts against the retention window and shows honest per-status next steps (blocked jobs state that SiftLab does not bypass anti-bot challenges), and a test locks the snapshot-first Lab wording.
- [x] Develop generic starter patterns after confirming which existing profile features support them; test the examples against representative data. **Implemented:** `app/starter_patterns.py` defines seven generic patterns (page title, meta description, canonical URL, main content, link list, image gallery, table rows) restricted to supported selector keys/types and `item_selector`; Selector Lab exposes them through a labeled picker that appends rows. `tests/test_ui_starter_patterns.py` validates the feature restriction and extracts every pattern from a representative page via `/api/v1/lab/test`.
- [ ] Apply the same automated, responsive, theme, accessibility, and project-team task checks to each workflow. Record unresolved issues. **Automated/responsive/theme/accessibility checks complete:** full suite green, plus Playwright checks at 1280x900 and 375x812 in both themes across `/jobs`, `/lab`, `/profiles`, `/changes`, `/settings`, and job detail (contrast, labels, single `h1`, horizontal overflow, skip link and focus visibility, theme toggle/persistence/label, console errors) reporting **0 issues** after fixes; screenshots under `/tmp/opencode/phase2-shots/`. The checks are reproducible via `scripts/ui_checks.py` against a running instance. **Outstanding:** project-team task checks need human participants — use the [participant testing protocol](2027-01-01-participant-testing-protocol.md).

**Exit:** All three workflow areas receive substantive usability treatment and pass relevant regression and hands-on checks.

**Phase 2 status (2027-01-01):** Items 1-3 complete; item 4 complete for automated, responsive, theme, and accessibility checks, with participant testing still open (same gap as Phase 1). Browser checks found and drove fixes for: header overflow at 375px, missing utility classes (Lab rows, skip-link focus styling), unlabeled Lab row controls, `window.alert()` error handling, an htmx redeclaration error on job detail, and unwrappable Lab output. Full suite: **356 passed, 4 skipped** on Python 3.12 (`timeout 90 .venv/bin/python -m pytest -q`).

**Code review (2027-01-01):** A two-axis review (repository standards vs this spec) over `9d51dae...HEAD` produced the following fixes, now included: one shared retention message instead of two literals; an `.alert-error` utility replacing six duplicated class strings; `bw_missing` renamed to `bw_health`; theme toggle `aria-pressed` removed because it contradicted the action-oriented label; download links gated to jobs that actually have artifacts; `table_rows` field names made generic (`cell_1`/`cell_2`); a subtitle added under the job detail heading. Deliberately not adopted: moving the pre-paint theme bootstrap to an external script (that would add a blocking request before first paint, and both copies are covered by tests) and hoisting test settings helpers into `conftest.py` (per-file `_make_settings` is the established pattern across this suite).

**Recorded unresolved issues:**
1. Participant testing (Phase 1 and Phase 2) still needs human participants; internal/agent walkthroughs may not represent newcomers.
2. iPhone Safari checks still require a real device.
3. Watch diffs remain limited to `row_index=0`; multi-row profiles are now clearly labeled but still cannot be watched — a product gap, not a wording gap.
4. Starter patterns are generic starting points; site-specific tuning is still manual. Visual picker and automation remain undecided (Phase 0 items), so Phase 3 scope is still open.
5. Light/dark contrast was sampled programmatically over representative text/background pairs, not a full WCAG audit.
6. The Playwright checks live in `scripts/ui_checks.py` and need a running instance plus Chromium, so they are not part of the pytest suite.
7. The theme default is the stored choice, else the operating system preference, else dark; users who never touch the toggle get whatever their OS reports.
8. Failure text is still technical in places: a failed job shows raw summaries such as `http_502` or "Server disconnected without sending a response." in its next-steps panel (long-standing issue from the baseline inventory; Phase 2 surfaced but did not translate these to plain language).
9. A DNS failure at submission is reported as `Blocked: DNS resolution failed for …`, which frames an unreachable or misspelled domain as a security block. The observed cause is stated, but the "Blocked:" prefix is misleading.

## Phase 3 — Discovery-dependent capabilities

- [ ] If approved after phase 0, write detailed picker requirements and a security design before implementing selection of fields and repeating lists; retain manual selector fallback and test untrusted content handling.
- [ ] If approved after phase 0, specify automation behavior, persistence, failure handling, security, migration, and operational controls before implementation. **Input:** the [automation memo](2027-01-01-automation-feasibility.md) already records the requirements, security constraints, and scope gates to expand on.
- [ ] Validate each approved capability with automated and hands-on tests; update docs and disclose limitations. If deferred, record why and the follow-up owner or decision point.

**Exit:** Each candidate is either delivered against an approved specification or explicitly deferred.

## Release readiness

- [ ] Review the complete experience for balanced coverage of first use, daily workflows, visuals, and accessibility; resolve or document gaps.
- [ ] Run targeted tests and `timeout 45 .venv/bin/pytest -q` on the primary host, plus applicable lint/type checks. Use the documented sandbox command if working there.
- [ ] Check desktop and phone layouts, both themes, keyboard/focus behavior, labels, contrast, job/result/error states, and API/profile/legacy-schema compatibility.
- [ ] Update user-facing documentation and release notes, including known limitations and any deferred features; agree on version and rollout with the concurrent release work.
- [ ] Review the scoped code diff against the spec and repository standards. Check off completed phases only after verification.
