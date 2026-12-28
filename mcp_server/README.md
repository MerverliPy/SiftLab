# SiftLab MCP Server (thin stdio adapter)

`mcp_server/server.py` is a stateless, newline-delimited JSON-RPC 2.0 MCP adapter
(`protocolVersion: "2024-11-05"`) that runs over `stdin`/`stdout` and calls the
SiftLab `/api/v1/*` REST API with a Bearer API key.

It does **not** access SQLite, `/data`, or any `app/` code. Logs are written to
`stderr` only; `stdout` carries JSON-RPC responses exclusively.

## Environment variables

| Variable | Required | Description |
| :--- | :--- | :--- |
| `SIFTLAB_BASE_URL` | Yes | SiftLab base URL, e.g. `https://siftlab.example.com` |
| `SIFTLAB_API_KEY` | Yes | Scoped `sfl_...` Bearer key (needs `jobs:read`, `jobs:write`, and `profiles:write` for profile saving) |

## Tools

- `siftlab_scrape(url, mode="auto", profile_id=None, wait_for_selector=None, poll_timeout_s=60, preview_max_bytes=4096)` *(bounded `0..32768`)*
- `siftlab_get_job(job_id)`
- `siftlab_list_jobs(limit=20, status=None)` *(clamped `1..200`)*
- `siftlab_cancel_job(job_id)`
- `siftlab_get_artifact(job_id, artifact="markdown", max_bytes=32768, offset=0)`
- `siftlab_lab_test(job_id, selectors, item_selector=None, item_selector_type="css", profile_key="lab_preview", auto_save=False)` *(selectors support optional `attr`, e.g. `href`, `src`, `content`, `datetime`; setting `auto_save=True` requires `profiles:write`)*
- `siftlab_list_profiles()`
- `siftlab_get_profile(profile_id)`
- `siftlab_save_profile(name, selectors, item_selector=None, item_selector_type="css", profile_id=None)` *(selectors support optional `attr`)*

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
