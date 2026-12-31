# SiftLab Web UI Approachability — Phased Plan

**Date:** 2026-12-31  
**Status:** Planning draft; no implementation authorized by this document alone  
**Design:** [Approachability specification](../specs/2026-12-31-web-ui-approachability-design.md)  
**Version and baseline:** Release version unassigned; source reviewed at `41a014d` (v0.5.3); supplied captures show v0.5.2. Reconcile against the actual implementation baseline before work begins.

## Working rules

Deliver a broad redesign in phases without sacrificing existing workflows. The end state gives comparable attention to onboarding, everyday use, visual design, and accessibility; sequencing is not a permanent ranking. For implementation, use failing tests first, verify RED, implement minimally, then run targeted and full tests on Python 3.12 under the repository's timeout guidance. Review code changes against standards and this spec. Preserve API compatibility, legacy schemas, security controls, and the no-new-runtime-dependencies rule unless separately approved.

## Phase 0 — Baseline and discovery

- [x] Inventory current screens, output formats, exports, accessibility behavior, responsive layouts, theme handling, and backend support; reconcile current behavior with existing docs and concurrent work. See [baseline inventory](2026-12-31-web-ui-baseline-inventory.md).
- [ ] Walk both prospective first-use paths and representative jobs, profile/Lab, and watch/change tasks. Record friction and current unassisted completion using project-team participants. Note that internal participants may not represent newcomers. **Agent walkthrough performed; participant testing still needed.**
- [x] Evaluate visual picker approaches for individual fields and repeating rows, including snapshot isolation, untrusted content, security, accessibility, selector quality, and fallback to manual selectors. Document a recommendation and estimated scope. See [feasibility](2026-12-31-ui-picker-feasibility.md).
- [ ] Inventory automation capabilities and user needs; compare scheduling, notifications, and other candidates with operational and security implications.
- [ ] Decide after discovery whether picker and automation belong in this release or subsequent work. Record decisions and update scope before implementation; neither blocks nor is excluded by default.

**Exit:** A documented baseline, design direction, and explicit picker/automation decisions or decision owners; outstanding unknowns are visible.

**Current discovery status:** [Source and PDF inventory](2026-12-31-web-ui-baseline-inventory.md), picker feasibility, and live agent testing are documented. The release owner chose to decide automation scope later. Picker inclusion remains undecided. Live agent testing confirmed the full pipeline works (E2E scrape: 7.5s, 0 errors) and identified 6 UI issues (no focus indicator, no skip link, table overflow at 375px, missing aria-labels). Participant testing and iPhone Safari checks remain open. Agent-assisted browser testing is available via the `siftlab-ui-testing` skill.

## Phase 1 — Design foundation and first journey

- [x] Define reusable light/dark styles, accessible interaction states, responsive layouts, and plain-language conventions; retain compatibility with the existing stack. **Implemented:** focus indicators (`:focus-visible`), skip navigation link, ARIA labels on 39 form elements, `role="navigation"` on nav, mobile table scroll styles, `.sr-only` utility. **Note:** Light theme not yet implemented (Phase 2).
- [x] Design and implement the guided entry choice: immediate output or structured extraction. Preserve access to advanced settings and show honest progress, failures, and next steps. **Implemented:** Two-path entry choice with plain-language descriptions, keyboard accessible cards, advanced options in collapsible `<details>` for both paths.
- [ ] Connect each path to results and clearly labeled preview/download actions using available capabilities; specify and separately review any necessary backend changes. **Note:** Job detail/results redesign is Phase 2 scope.
- [x] Add focused regression tests, keyboard and focus checks, labels and contrast checks, and desktop/phone checks. Run the full suite. **Implemented:** `tests/test_ui_accessibility.py` (20 tests), `tests/test_ui_entry_choice.py` (16 tests), comprehensive Playwright test suite, all 309 pytest tests pass. **Note:** iPhone Safari testing still needed (requires real device). Light theme contrast testing deferred to Phase 2.
- [ ] Have project-team participants attempt both paths without assistance; record completion, friction, limitations, and follow-up fixes.

**Exit:** Both paths reach useful available output or explain actionable failure; core checks pass and known gaps are documented.

**Phase 1 status (2026-12-31):** 4 of 5 items complete. Guided entry choice, accessibility foundation, and responsive mobile styles implemented and verified. Code review findings addressed (7 fixes committed as `bcceaeb`). Remaining: participant testing (needs human participants), iPhone Safari testing (needs real device), job detail/results journey mapping (Phase 2 scope).

## Phase 2 — Everyday workflows

- [ ] Redesign jobs/results, profiles/Selector Lab, and watches/changes for coherent navigation, discoverability, empty states, errors, and next actions; preserve existing capabilities.
- [ ] Make existing watch-diff scope and unavailable/pruned job behavior clear. Preserve snapshot-first Lab behavior.
- [ ] Develop generic starter patterns after confirming which existing profile features support them; test the examples against representative data.
- [ ] Apply the same automated, responsive, theme, accessibility, and project-team task checks to each workflow. Record unresolved issues.

**Exit:** All three workflow areas receive substantive usability treatment and pass relevant regression and hands-on checks.

## Phase 3 — Discovery-dependent capabilities

- [ ] If approved after phase 0, write detailed picker requirements and a security design before implementing selection of fields and repeating lists; retain manual selector fallback and test untrusted content handling.
- [ ] If approved after phase 0, specify automation behavior, persistence, failure handling, security, migration, and operational controls before implementation.
- [ ] Validate each approved capability with automated and hands-on tests; update docs and disclose limitations. If deferred, record why and the follow-up owner or decision point.

**Exit:** Each candidate is either delivered against an approved specification or explicitly deferred.

## Release readiness

- [ ] Review the complete experience for balanced coverage of first use, daily workflows, visuals, and accessibility; resolve or document gaps.
- [ ] Run targeted tests and `timeout 45 .venv/bin/pytest -q` on the primary host, plus applicable lint/type checks. Use the documented sandbox command if working there.
- [ ] Check desktop and phone layouts, both themes, keyboard/focus behavior, labels, contrast, job/result/error states, and API/profile/legacy-schema compatibility.
- [ ] Update user-facing documentation and release notes, including known limitations and any deferred features; agree on version and rollout with the concurrent release work.
- [ ] Review the scoped code diff against the spec and repository standards. Check off completed phases only after verification.
