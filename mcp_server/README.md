# SiftLab MCP Server (thin stdio adapter)

`mcp_server/server.py` is a stateless, newline-delimited JSON-RPC 2.0 MCP adapter
(`protocolVersion: "2024-11-05"`) that runs over `stdin`/`stdout` and calls the
SiftLab `/api/v1/*` REST API with a Bearer API key.

It does **not** access SQLite, `/data`, or any `app/` code. Logs are written to
`stderr` only; `stdout` carries JSON-RPC responses exclusively.

Runtime dependency: `httpx>=0.27.0,<1.0.0` (declared in `mcp_server/requirements.txt`;
install with `pip install -r mcp_server/requirements.txt`).

## Environment variables

| Variable | Required | Description |
| :--- | :--- | :--- |
| `SIFTLAB_BASE_URL` | Yes | SiftLab base URL, e.g. `https://siftlab.example.com` |
| `SIFTLAB_API_KEY` | Yes | Scoped `sfl_...` Bearer key; grant only the scopes needed by the tools used (see below) |

## Tools (18 total)

- `siftlab_scrape(url, mode="auto", profile_id=None, wait_for_selector=None, max_age_s=None, poll_timeout_s=60, preview_max_bytes=4096)` *(bounded `0..32768`; `max_age_s` is `0..604800`; the returned summary includes `cache_hit` from the API JSON / `X-SiftLab-Cache: hit` header)*
- `siftlab_get_job(job_id)`
- `siftlab_list_jobs(limit=20, status=None, search=None, offset=0, parent_job_id=None)` *(limit must be `1..200`, `offset >= 0`)*
- `siftlab_cancel_job(job_id)`
- `siftlab_get_artifact(job_id, artifact="markdown", max_bytes=32768, offset=0)`
- `siftlab_lab_test(job_id, selectors, item_selector=None, item_selector_type="css", profile_key="lab_preview", auto_save=False)` *(selectors support optional `attr`, e.g. `href`, `src`, `content`, `datetime`; setting `auto_save=True` requires `profiles:write`)*
- `siftlab_list_profiles()`
- `siftlab_get_profile(profile_id)`
- `siftlab_save_profile(name, description=None, target_url_pattern=None, selectors, item_selector=None, item_selector_type="css", profile_id=None)` *(creates on POST when `profile_id` is omitted, otherwise PATCHes; selectors support optional `attr`; null optional fields are omitted from the request)*
- `siftlab_delete_profile(profile_id)` *(requires `profiles:write`)*

### Added in v0.5.x (8 tools)

- `siftlab_scrape_batch(urls, mode="auto", profile_id=None, wait_for_selector=None, max_age_s=None)` *(submit-only `POST /api/v1/jobs/batch`; returns `parent_job_id`, `count`, and child job summaries; **no in-adapter polling** — use `siftlab_list_jobs(parent_job_id=...)` or `siftlab_get_job` with the returned child IDs. Cache hits may belong to an earlier batch and not appear in the parent-filtered list.)*
- `siftlab_list_watches()` *(`GET /api/v1/watches` — lists all watches)*
- `siftlab_create_watch(name, url, mode="auto", profile_id=None, wait_for_selector=None)` *(`POST /api/v1/watches` — creates a new watch)*
- `siftlab_delete_watch(watch_id)` *(`DELETE /api/v1/watches/{watch_id}` — deletes a watch)*
- `siftlab_check_watch(watch_id)` *(`POST /api/v1/watches/{watch_id}/check` — checks a watch, returns `{"watch_id", "job"}`)*
- `siftlab_diff_watch(watch_id, current_job_id)` *(`POST /api/v1/watches/{watch_id}/diff` — diffs a watch against a current job)*
- `siftlab_list_changes(limit=50, watch_id=None)` *(`GET /api/v1/changes` — lists recent watch changes; `limit` `1..200`, default `50`, optional `watch_id` filter)*
- `siftlab_get_stats()` *(`GET /api/v1/stats` — returns full SiftLab telemetry payload unchanged)*

### API key scopes

| Scope | Tools |
| :--- | :--- |
| `jobs:read` | `siftlab_get_job`, `siftlab_list_jobs`, `siftlab_get_artifact`, `siftlab_list_profiles`, `siftlab_get_profile`, `siftlab_list_watches`, `siftlab_list_changes`, `siftlab_get_stats` |
| `jobs:write` | `siftlab_scrape`, `siftlab_scrape_batch`, `siftlab_cancel_job`, `siftlab_check_watch`, `siftlab_diff_watch`, `siftlab_lab_test` |
| `profiles:write` | `siftlab_save_profile`, `siftlab_delete_profile`, `siftlab_create_watch`, `siftlab_delete_watch`; also required by `siftlab_lab_test` when `auto_save=True` |

`siftlab_scrape` additionally needs `jobs:read` to poll the job and read its preview.

## OpenCode config

Add a local `stdio` MCP entry to the OpenCode config (for example
`~/.config/opencode/opencode.json`), pointing at your SiftLab clone
and its Python 3.12 virtualenv. This assumes OpenCode invokes `server.py` from
the local clone at `/path/to/SiftLab` using `/path/to/SiftLab/.venv`
(not a `uv`/`pipx` install); adjust the two paths if the clone lives elsewhere:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "siftlab": {
      "type": "local",
      "command": [
        "/path/to/SiftLab/.venv/bin/python",
        "/path/to/SiftLab/mcp_server/server.py"
      ],
      "enabled": true,
      "environment": {
        "SIFTLAB_BASE_URL": "https://siftlab.example.com",
        "SIFTLAB_API_KEY": "sfl_REPLACE_WITH_SCOPED_KEY"
      }
    }
  }
}
```

Keep the real `sfl_...` key out of git (use your shell environment or a private
OpenCode config file).

## Manual smoke test

```bash
SIFTLAB_BASE_URL=https://siftlab.example.com \
SIFTLAB_API_KEY=sfl_... \
/path/to/SiftLab/.venv/bin/python /path/to/SiftLab/mcp_server/server.py

{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"manual","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
```
