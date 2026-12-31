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
| `SIFTLAB_API_KEY` | Yes | Scoped `sfl_...` Bearer key (needs `jobs:read`, `jobs:write`, and `profiles:write` for profile saving) |

## Tools (10 total)

- `siftlab_scrape(url, mode="auto", profile_id=None, wait_for_selector=None, max_age_s=None, poll_timeout_s=60, preview_max_bytes=4096)` *(bounded `0..32768`; `max_age_s` is `0..604800`; the returned summary includes `cache_hit` from the API JSON / `X-SiftLab-Cache: hit` header)*
- `siftlab_get_job(job_id)`
- `siftlab_list_jobs(limit=20, status=None, search=None, offset=0, parent_job_id=None)` *(limit clamped `1..200`, `offset >= 0`)*
- `siftlab_cancel_job(job_id)`
- `siftlab_get_artifact(job_id, artifact="markdown", max_bytes=32768, offset=0)`
- `siftlab_lab_test(job_id, selectors, item_selector=None, item_selector_type="css", profile_key="lab_preview", auto_save=False)` *(selectors support optional `attr`, e.g. `href`, `src`, `content`, `datetime`; setting `auto_save=True` requires `profiles:write`)*
- `siftlab_list_profiles()`
- `siftlab_get_profile(profile_id)`
- `siftlab_save_profile(name, description=None, target_url_pattern=None, selectors, item_selector=None, item_selector_type="css", profile_id=None)` *(creates on POST when `profile_id` is omitted, otherwise PATCHes; selectors support optional `attr`; null optional fields are omitted from the request)*
- `siftlab_delete_profile(profile_id)` *(requires `profiles:write`)*

## OpenCode config on `dev-host`

Add a local `stdio` MCP entry to the OpenCode config (for example
`~/.config/opencode/opencode.json` on `dev-host`), pointing at the SiftLab clone
and its Python 3.12 virtualenv. This assumes OpenCode invokes `server.py` from
the local clone at `$HOME/SiftLab` using `$HOME/SiftLab/.venv`
(not a `uv`/`pipx` install); adjust the two paths if the clone lives elsewhere:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "siftlab": {
      "type": "local",
      "command": [
        "$HOME/SiftLab/.venv/bin/python",
        "$HOME/SiftLab/mcp_server/server.py"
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
$HOME/SiftLab/.venv/bin/python $HOME/SiftLab/mcp_server/server.py

{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"manual","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
```
