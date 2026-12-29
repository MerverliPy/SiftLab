# SiftLab Agent Guidelines

## Environment & Test Verification
- **Target runtime:** Python 3.12 (matches Docker, GitHub Actions `ubuntu-latest`, and `dev-host`).
- **Primary verification host:** `$HOME/SiftLab` on `dev-host` (use `.venv/bin/pytest`). Always wrap test runs with a timeout (e.g., `timeout 45 .venv/bin/pytest -q`).
- **Containerized Agent sandbox:** The repo is mounted at `/workspace/SiftLab` (host `.venv` is shadowed read-only); run verification via `PYTHONDONTWRITEBYTECODE=1 timeout 45 /opt/sandbox-py/siftlab-venv/bin/python -m pytest -q`.
- **Windows dev host:** `workstation` (`C:\dev\SiftLab`) may trail `origin/main` or run an older Python; run `git pull --ff-only origin main` before local work and verify async/socket behavior on Python 3.12.

## Coding Standards
- **Zero new runtime deps in `siftlab-app` / `siftlab-browser`:** `mcp_server/` and `app/` stay stdlib/existing-dependency only unless explicitly approved in a spec.
- **Backwards compatibility:** Single-record profiles (`item_selector=None`), legacy SQLite schemas, and existing `/api/v1/*` contracts must remain compatible.
- **Async safety:** Never call blocking DNS (`socket.getaddrinfo`) or synchronous file/network I/O directly on the single `uvicorn --workers 1` event loop; use `async_validate_and_pin_host()` / `asyncio.to_thread()`.
- **Shared constants:** Reuse constants for error messages referenced across control-flow branches instead of duplicating literals.
- **Imports:** Keep imports at the top of modules and test files (avoid inline imports inside test functions unless testing optional dependencies).
- **Minimal scope:** Modify only files required for the active phase; leave other phases untouched.

## OpenCode Workflow Conventions
- **Skills to use:** `tdd` and `code-review` (plus `diagnosing-bugs` if an unexpected failure occurs). Do not reference uninstalled skills.
- **Strict TDD:** Write failing tests first -> verify RED -> write minimal implementation -> verify targeted tests and full `timeout 45 .venv/bin/pytest -q` GREEN.
- **Scoped `code-review` diffs:** Pass code-only diffs (e.g., `git diff -- app/ tests/ mcp_server/`) to Standards/Spec review subagents to keep cache-read token usage low.
- **Completion:** Check off the phase in the active plan in `docs/superpowers/plans/`; commit with a conventional message, and push to `origin/main`.
- **Secrets:** Never commit `.env`, API keys (`sfl_...`), passwords, or Tailscale tokens.
