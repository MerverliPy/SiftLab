# SiftLab Web UI Approachability — Design Specification

**Date:** 2026-12-31  
**Status:** Planning draft; discovery-dependent decisions remain open  
**Release version:** To be determined; coordinate with the existing v0.5.0 work.  
**Implementation plan:** [Phased plan](../plans/2026-12-31-web-ui-approachability.md)

## Outcome and audience

Make SiftLab approachable to people new to the product, including people with limited scraping experience, without removing capabilities relied upon by existing users. A successful first experience takes a user from a URL to useful extracted data without assistance. Give equal long-term investment to first use, everyday workflows, visual design, and accessibility; the first milestone may focus on foundations and the core journey.

## Experience

- Offer a guided entry point with an explicit choice between immediate output and structured extraction. Explain the outcomes in plain language and let users reach existing advanced controls.
- Map the complete journey from URL submission through status, results, preview, and download. Use existing capabilities where possible; investigate targeted backend additions where needed. Do not imply that a fetch guarantees useful content or that a page can always be extracted.
- Redesign jobs and results, profiles and Selector Lab, and changes and watches as parts of one coherent product. Give each area meaningful attention across the full release, even if delivered in separate phases.
- Explain failures and suggest relevant next steps based on observed information. Do not promise a fix or conceal blocked sites, CAPTCHAs, fetch tiers, escalation reasons, or other important limitations.
- Investigate generic, adaptable starter patterns rather than website-specific templates. Prioritize understandable result previews and downloads; inventory existing formats before proposing new ones.
- Explore a visual picker for individual fields and repeating lists, with manual selectors retained. Compare rendering and interaction approaches before committing to one. A captured page must be treated as untrusted: assess script execution, navigation, network access, isolation, and selector reliability before implementation.
- Investigate automation needs and existing capabilities before choosing between scheduling, notifications, or another enhancement. The release impact of a difficult picker or automation feature will be reassessed after discovery rather than assumed.

## Design and accessibility

Create a complete visual reset: clean, welcoming, and coherent, with both light and dark themes. Design core workflows for desktop and for phone-width viewports; real-device Safari verification is deferred for this release (owner decision 2027-01-01, recorded in the [implementation plan](../plans/2026-12-31-web-ui-approachability.md#release-decisions-2027-01-01)), with phone layouts verified at 375px in Chromium. Establish reusable components, typography, spacing, interaction states, and plain-language conventions; avoid a build-heavy SPA or external CDN unless separately approved.

Use a practical accessibility baseline: keyboard operation and visible focus, meaningful labels, readable contrast in both themes, responsive layouts, and understandable status and error feedback. Test these behaviors and document remaining gaps; this is not a claim of WCAG certification.

## Constraints and compatibility

- Preserve existing `/api/v1/*` contracts, single-record profiles, and legacy SQLite compatibility. Backend changes may be proposed, but require explicit design, migration and rollback consideration when relevant.
- Add no app or browser runtime dependencies without explicit approval. Follow existing async-safety and security requirements.
- Preserve the snapshot-first Lab model unless a separately reviewed design changes it. Clearly label the existing watch diff limitation to `row_index=0` and handle missing/pruned jobs gracefully.
- Preserve the single-operator security model, one-time key disclosure, and private-network protections. Do not represent anti-bot challenges as bypassable.
- Keep existing advanced workflows discoverable and available through the transition. Coordinate implementation with concurrent release work instead of assuming its baseline.

## Validation and release decisions

For each milestone, combine automated tests with hands-on desktop/mobile, light/dark, and accessibility checks. Use project-team participants for task-based evaluation; record that their familiarity may limit what this reveals about newcomers. Observe unassisted URL-to-useful-output completion and document failure points, rather than inventing a numerical success threshold.

The phase-one journey is ready when users can choose either path, understand progress and outcomes, access useful available results, and identify the next step on desktop and mobile; automated regression tests and the practical accessibility checks must pass. Later phases must demonstrate equivalent usability and compatibility for their affected workflows.

Discovery must produce a recommendation, risks, estimated scope, and a release decision for the visual picker and automation. Until then, neither is promised as part of the core redesign. Remaining gaps and release decisions belong in the implementation plan and release notes.
