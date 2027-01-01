# External scheduling recipe

SiftLab has **no in-app scheduler**: nothing inside the app fetches a URL on a
recurring basis. Recurring checks are driven from *outside* the app using the
existing API, MCP tools, or Atom feed. This page is the supported recipe;
the discovery memo that justified the docs-only scope is
[automation feasibility](superpowers/plans/2027-01-01-automation-feasibility.md).

## What you need

- A scoped API key from `/settings` (shown once). Scopes used below:
  `jobs:write` (create jobs, run watch checks), `jobs:read` (read jobs, changes,
  feed), `profiles:write` (create watches).
- The app URL (`https://siftlab.example` in the examples).

```bash
export SIFT="https://siftlab.example"
export SIFT_KEY="sfl_..."
auth=(-H "Authorization: Bearer $SIFT_KEY")
```

## Recipe A — cron + curl (watch checks)

```bash
# 1. Create a watch once (profiles:write scope)
curl -fsS "${auth[@]}" -H 'Content-Type: application/json' \
  -X POST "$SIFT/api/v1/watches" \
  -d '{"name":"pricing","url":"https://example.com/product","profile_id":null}'

# 2. From cron/systemd-timer: run a check (jobs:write scope)
curl -fsS "${auth[@]}" -X POST "$SIFT/api/v1/watches/$WATCH_ID/check"

# 3. Poll until the job reaches a terminal state, then read the diff
curl -fsS "${auth[@]}" "$SIFT/api/v1/jobs/$JOB_ID"          # status field
curl -fsS "${auth[@]}" "$SIFT/api/v1/changes?limit=20"       # recorded diffs
```

Example crontab (hourly at minute 17):

```cron
17 * * * * curl -fsS -H "Authorization: Bearer $SIFT_KEY" -X POST "$SIFT/api/v1/watches/$WATCH_ID/check" || logger -t siftlab "watch check failed"
```

## Recipe B — systemd timer

`/etc/systemd/system/siftlab-watch.service`:

```ini
[Service]
Type=oneshot
Environment=SIFT=https://siftlab.example
Environment=SIFT_KEY=sfl_...
Environment=WATCH_ID=watch_abc123
ExecStart=/usr/bin/curl -fsS -H "Authorization: Bearer ${SIFT_KEY}" -X POST ${SIFT}/api/v1/watches/${WATCH_ID}/check
```

`/etc/systemd/system/siftlab-watch.timer`:

```ini
[Timer]
OnCalendar=hourly
Persistent=true
[Install]
WantedBy=timers.target
```

## Recipe C — agent-driven checks via MCP

The MCP server already exposes the watch lifecycle, so an agent with a timer can
drive the same flow without HTTP: `siftlab_list_watches`,
`siftlab_create_watch`, `siftlab_check_watch`, `siftlab_diff_watch`,
`siftlab_list_changes`. Configure `SIFTLAB_BASE_URL` and `SIFTLAB_API_KEY` as
described in [`mcp_server/README.md`](../mcp_server/README.md).

## Recipe D — pull-based change feed

`GET /api/v1/changes/feed.atom` returns Atom XML for the newest changes. It
requires authentication (`jobs:read`), so plain feed readers need a
reverse-proxy that injects the header — for example:

```bash
curl -fsS -H "Authorization: Bearer $SIFT_KEY" "$SIFT/api/v1/changes/feed.atom"
```

## Semantics you inherit

- **Diff scope:** watch diffs compare only the first extracted row
  (`row_index=0`) of single-record profiles. Multi-row results are not compared.
- **Queue quota:** watch checks honor the same best-effort per-key queued-job
  cap as ordinary job creation (`429 Per-key queued job limit exceeded`). It is
  a quota, not a concurrency-guaranteed flood shield — pace your scheduler
  accordingly.
- **Retention:** jobs and artifacts age out per `JOB_RETENTION_DAYS` /
  `ARTIFACT_RETENTION_DAYS`, but the baseline and latest job of each watch are
  protected from pruning so diffs keep working.
- **Failure visibility:** a failed or blocked check shows up as a job status and
  in the escalation trace; it does not silently disappear. Check job status
  after each run if you need to alert on failures.
- **Target policy:** every check reuses the app's SSRF validation — private
  networks are denied unless `SIFTLAB_ALLOW_PRIVATE_NETWORKS=true`, and
  destination ports are restricted by `SSRF_ALLOWED_PORTS`.

## Why nothing runs inside the app

Unattended in-app scheduling and push notifications add unattended-fetch,
disk-growth, and secret-handling surface with unvalidated demand. They are
deferred pending participant research; see the
[automation feasibility memo](superpowers/plans/2027-01-01-automation-feasibility.md)
for the comparison and the revisit trigger.
