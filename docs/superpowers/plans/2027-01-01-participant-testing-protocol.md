# Participant testing protocol

**Date:** 2027-01-01
**Status:** Ready to run. Findings feed [Phase 0 item 2](2026-12-31-web-ui-approachability.md), [Phase 1 item 5](2026-12-31-web-ui-approachability.md), and [Phase 2 item 4](2026-12-31-web-ui-approachability.md) of the approachability plan.
**Important caveat:** project-team participants already know SiftLab. Record each participant's prior exposure and do not report these results as newcomer evidence — the plan requires this caveat wherever findings are recorded.

## Participants

- 3–5 people per round; include at least one person who has never used SiftLab if one is available.
- Mix of how the product is actually used: someone who runs scrapes, someone who writes profiles, someone who watches pages for changes.
- Record per participant: role, prior SiftLab exposure (none / light / heavy), device, browser.

## Environment

- Fresh instance per session: `/tmp/siftlab-test-start.sh` (credentials in `/tmp/siftlab-test-secrets.env`). Use a clean `SIFTLAB_DATA_DIR` so empty states are visible at least once.
- Desktop at 1280×900 plus a phone-sized check at 375px; run one session on iPhone Safari if a device is available (open item in the plan).
- Start on the participant's system theme; the theme toggle is tested in T8.
- **Seeded jobs** (verified 2027-01-01 in the test environment):

  | Purpose | URL to submit | Expected result |
  | --- | --- | --- |
  | Completed job with results | `https://example.com` (internet) or `http://127.0.0.1:8000/health` (test env) | `completed`, preview and downloads available |
  | Failed job | `http://127.0.0.1:22/` | `failed`, "Server disconnected without sending a response." |
  | Rejected submission (no job created) | `http://192.168.1.1/` with `SIFTLAB_ALLOW_PRIVATE_NETWORKS=false` | inline `role="alert"` error, form keeps its values |

- A `blocked` job only appears when the runner denies a target after creation; if the instance already has one, use it for T4, otherwise the failed job serves the same purpose.
- Do **not** create API keys during a session (the raw key is displayed once). Use example.com and local targets only — no real credentials, internal hostnames, or personal URLs in any screenshot.

## Facilitator rules

- **Unassisted means unassisted:** read the task verbatim, then stay silent. No pointing, no leading vocabulary.
- If a participant is stuck for 3 minutes, record "needed hint", give the smallest hint that unblocks them, and record exactly which hint.
- Capture per task: completion (yes / with hint / no), time, friction notes, a verbatim quote when something surprises them, a screenshot (check for secrets first), and a severity: blocker / major / minor / polish.
- Do not demo the product beforehand. If asked "how do I…?", answer with "what would you try?"

## Tasks

| # | Task (read verbatim) | Success criterion | What to watch |
| --- | --- | --- | --- |
| T1 | "You have a URL and want its readable content. Get it." | Reaches job detail and points at the extracted content | Does the two-path entry choice make sense? Does "What to do next" tell them where they are? |
| T2 | "Now get just the fields you care about — a title and a price — from a page and keep them for reuse." | Structured job runs, or they reach Selector Lab and can explain why | Is the structured path discoverable from the entry choice? Do they find Lab? |
| T3 | "On the finished job, show me the content, copy it, and download it as CSV." | Finds preview, Copy, and the CSV download unassisted | Are "Preview" and "Download results" understood as different things? |
| T4 | "This job did not finish. Tell me what happened and what you'd do next." | States a next step (check URL / re-run) in their own words | Does the raw error text (`http_502`, "Server disconnected…") help or confuse? (known issue 8) |
| T5 | "Using the captured page in Selector Lab, pull out the page title using a starter pattern, test it, and save it as a profile." | Profile saved and values match the page | Is the starter picker found? Is snapshot-first behavior clear? Any error region seen? |
| T6 | "Find the profile you just saved and change one of its selectors." | Edit saved | Is it clear they are editing rather than creating? Is `item_selector` explained? |
| T7 | "Set up a watch for a page, run a check, and tell me what changed and what SiftLab compares." | Watch created, check run, diff interpreted | Is the "What watch diffs compare" callout noticed? Do they understand `row_index=0` without help? |
| T8 | "Switch the color theme, then go to another page and come back." | Theme switches and persists | Does the toggle's label make sense? Any flash of wrong theme? |
| T9 | (phone or 375px) Repeat T1 and T3. | Both completed without horizontal hunting | Anything clipped, too small, or requiring zoom? |
| T10 | Short interview — ask the five questions in the [automation memo](2027-01-01-automation-feasibility.md) verbatim | Answers recorded | Cadence, channel, failure alerts, watch count, current workaround |

## Recording template

Copy per participant:

```
Participant: <role, prior exposure, device, browser>   Date:
| Task | Unassisted? | Time | Friction / verbatim quote | Severity | Follow-up |
|------|-------------|------|---------------------------|----------|-----------|
| T1   |             |      |                           |          |           |
...
T10 answers:
1.
2.
3.
4.
5.
```

## After the session

1. Append findings to the approachability plan under the matching unchecked items; keep the familiarity caveat next to any number you report.
2. File each follow-up with severity and an owner; fixes that land before release get checked off in the plan, the rest become recorded unresolved issues.
3. If T1 or T2 fails unassisted for most participants, treat that as a first-use blocker and prioritize it over Phase 3 work.
