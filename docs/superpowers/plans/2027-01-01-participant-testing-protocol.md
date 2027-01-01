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
  | Rejected submission (no job created) | `http://does-not-exist.invalid/` | inline `role="alert"` error, job count unchanged — also exercises unresolved issue 9 (`Blocked: DNS resolution failed…`) |

  The rejected-submission seed works in any configuration. On a deployment with `SIFTLAB_ALLOW_PRIVATE_NETWORKS=false`, `http://192.168.1.1/` produces the same inline-error path instead.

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

Copy per session (participant or solo run):

```
Participant: <role, prior exposure, device, browser — or "solo self-test">   Date:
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

## Solo self-test mode

Use this when you are running the sessions yourself. It follows the same tasks and rules, with four additions:

1. **Discipline.** Use a separate browser profile with no stored SiftLab session or `localStorage` (so the theme default really is your system preference), keep the repository closed during the run, think aloud, and time every task. You are both facilitator and participant: read the task, then act as a first-time user would.
2. **Record the knowledge you supply yourself.** For each task, note anything you understood only because you already know the product — "I knew to click Lab because I built it" is exactly where a newcomer stalls. Those notes are the useful output of a solo run.
3. **T10 changes shape.** There is no one to interview, so answer the five automation questions yourself as a *hypothesis* and mark them unvalidated; they still feed the memo until real participants answer.
4. **Label it honestly.** A solo run by a familiar user is a *self-review*: it reliably finds breakage, dead ends, and wording problems, but it is not participant evidence. Keep the plan's participant-testing items unchecked and annotate them with what the self-test found; report the familiarity caveat alongside any number.

**Run order:** fresh instance → capture the empty states on `/jobs`, `/lab`, `/profiles`, `/changes` → run the [seed snippet](#appendix-verified-seed-snippet) → tasks T1–T10 (T9 in a 375px window or on a phone) → fill the recording template → append findings to the plan.

## Appendix: verified seed snippet

Run from the repository root against a freshly started instance (verified 2027-01-01; wipes test data, starts services, seeds two jobs, and confirms a rejected submission creates none):

```bash
pkill -9 -f "app[.]main:create" 2>/dev/null; pkill -9 -f "browser_worker[.]server" 2>/dev/null
rm -rf /tmp/siftlab-test-data
/tmp/siftlab-test-start.sh
```

```bash
.venv/bin/python - <<'PY'
import re, time, httpx

BASE, PW = "http://127.0.0.1:8000", "SiftLab-Test-2026!"
c = httpx.Client(base_url=BASE, timeout=30.0, follow_redirects=False)
c.post("/login", data={"password": PW}, headers={"Origin": BASE})
print("fresh job count:", len(c.get("/api/v1/jobs", params={"limit": 10}).json()))

for url in ("https://example.com", "http://127.0.0.1:22/"):   # completed, failed
    r = c.post("/ui/jobs", data={"url": url, "mode": "http", "profile_id": "",
                                 "wait_for_selector": ""}, headers={"Origin": BASE})
    print("seeded:", r.status_code, r.headers.get("location", ""))

r = c.post("/ui/jobs", data={"url": "http://does-not-exist.invalid/", "mode": "http",
                             "profile_id": "", "wait_for_selector": ""}, headers={"Origin": BASE})
m = re.search(r'id="job-form-error"[^>]*>(.*?)</div>', r.text, re.S)
print("rejected:", r.status_code, "|", m.group(1).strip() if m else "NO INLINE ERROR")

for _ in range(60):
    jobs = c.get("/api/v1/jobs", params={"limit": 10}).json()
    if len(jobs) >= 2 and all(j["status"] in ("completed", "failed", "blocked", "cancelled")
                              for j in jobs):
        break
    time.sleep(2)
for j in jobs:
    print(f"  {j['status']:10} {j['url']:35} {j.get('error_summary') or ''}")
print("job count after rejection (must still be 2):", len(jobs))
PY
```

Expected tail of output: one `completed` (example.com), one `failed` (`http://127.0.0.1:22/`), `rejected: 400` with the inline error, and a final count of `2` (a fresh instance; if you skipped the wipe, the count reflects your existing jobs).

## After the session

1. Append findings to the approachability plan under the matching unchecked items; keep the familiarity caveat next to any number you report.
2. File each follow-up with severity and an owner; fixes that land before release get checked off in the plan, the rest become recorded unresolved issues.
3. If T1 or T2 fails unassisted for most participants, treat that as a first-use blocker and prioritize it over Phase 3 work.
