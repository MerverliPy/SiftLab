# Sandboxed Session & SiftLab Remediation Plan (v2 — Optimized)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate the 25-turn / 115.3s latency, 13-call auxiliary token burn, host `.venv` exposure, and 24 container `/tmp` HTTP 507 test failures observed in agent session `<session-id>` without weakening Docker sandbox isolation or SiftLab's production 5 GiB disk guard.

**Architecture:** Apply a four-phase, security-preserving remediation: (1) isolate `app.artifacts.shutil.disk_usage` in SiftLab's `tests/conftest.py` (preserving `app/config.py`'s 5 GiB default and explicit 507 tests) plus a 1-bullet `AGENTS.md` container note; (2) build a container-native Python 3.12 venv *inside* a one-shot `sandbox-image:desktop` container into `$HOME/.cache/sandbox` (solving host/container symlink and glibc ABI mismatches) and create an empty `0555` shadow dir for `/workspace/SiftLab/.venv`; (3) patch `~/.config/agent/config.yaml` on `dev-host` with `terminal.cwd: "/workspace"`, `:ro` shadow + Python 3.12 mounts, `auxiliary.background_review.enabled: false`, and stratified auxiliary routing (fast non-reasoning model for `title_generation` only once verified, keeping `approval` on the existing default model); (4) only after live sandbox verification passes, revert the curator's §7 SiftLab/Docker workarounds from `codebase-inspection/SKILL.md`.

**Tech Stack:** Python 3.12, pytest, `uv`, Docker (`sandbox-image:desktop`), Agent v1.1.2 (`~/.config/agent/config.yaml`), Bash/SSH on `dev-host`.

**Spec:** Multi-Council Debate (`CONVERGED`, 4 seats × 2 rounds) + 3-layer `skill-eval-creator` audit + `plan-critic-optimizer` v2 pass on agent session `<session-id>`.

## Global Constraints

- Zero new runtime dependencies in `siftlab-app` / `siftlab-browser` (`app/`, `mcp_server/`, `browser_worker/`).
- Preserve `app/config.py` production default `min_free_disk_bytes: int = 5_368_709_120` (5 GiB) and all explicit HTTP 507 unit tests (`tests/test_api.py`, `tests/test_runner.py`, `tests/test_ssrf_proxy.py`).
- Preserve Docker sandbox security boundaries on `dev-host`: `docker_mount_cwd_to_workspace: false`, `cap_drop: ALL`, `512 MiB` `/tmp`, `docker_run_as_host_user: true`, and never mount `~/.ssh`, `~/.config/editor`, or SiftLab `profiles:write` keys.
- Never downgrade `auxiliary.approval` without an adversarial safety recall eval (`>=99%` parity).
- Keep SiftLab `v0.3.0 -> v0.4.0` version/CHANGELOG release prep decoupled from this remediation pass.
- Do not revert `codebase-inspection/SKILL.md` §7 until Phase 3 live Docker sandbox verification passes.

## Review Focus

- **Explicit 507 & `disk_usage` tests stay unmasked:** `tests/test_runner.py::test_artifact_store_disk_usage_and_free_space`, `tests/test_api.py::test_api_create_job_returns_507_when_disk_low`, and `tests/test_api.py::test_ui_create_job_returns_507_html_when_disk_low` must still pass (test-level `monkeypatch.setattr` overrides the autouse fixture).
- **Production default test stays untouched:** `tests/test_ssrf_proxy.py::test_v021_settings_defaults` must still assert `Settings.from_env().min_free_disk_bytes == 5_368_709_120` (do NOT set `MIN_FREE_DISK_BYTES=0` globally in `conftest.py`).
- **Container-native Python 3.12 symlinks & glibc ABI:** Building the venv *inside* `sandbox-image:desktop` with `UV_PYTHON_INSTALL_DIR=/opt/sandbox-py/python` guarantees `/opt/sandbox-py/siftlab-venv/bin/python` resolves inside the container and runs cleanly under `:ro` with `PYTHONDONTWRITEBYTECODE=1`.
- **Host `.venv` shadow blocks container writes:** Writing to `/workspace/SiftLab/.venv` inside the container fails with `Read-only file system`; host `$HOME/SiftLab/.venv` remains untouched.
- **Verified agent config schema keys:** Only write keys confirmed in the agent source + validated by `agent doctor`; never guess `prompt_suggestion.enabled` without checking schema first.

---

### Phase 1: Isolate SiftLab Disk-Guard Tests from Constrained `/tmp`

**Files:**
- Create: `tests/conftest.py`
- Modify: `AGENTS.md:3-7`
- Test: `tests/test_ops_hardening.py`

**Interfaces:**
- Consumes: `app.artifacts` (`shutil.disk_usage`), `app.config.Settings`
- Produces: autouse fixture `_default_sufficient_disk_space(monkeypatch: pytest.MonkeyPatch) -> None` in `tests/conftest.py`

- [x] **Step 1 — Action:** Add `test_conftest_isolates_tmp_path_from_small_host_tmp` in `tests/test_ops_hardening.py` asserting `FileArtifactStore(tmp_path / "artifacts").has_free_space(5_368_709_120) is True`, then run it inside a 512 MiB `/tmp` container (or against `app.artifacts.shutil.disk_usage`) to observe RED before adding `tests/conftest.py`.
  - **Verification Gate:** Fails (`assert False is True`) under a 512 MiB `/tmp` tmpfs before `tests/conftest.py` exists.
  - **Rollback:** `N/A — read-only / test-only addition` (`git checkout -- tests/test_ops_hardening.py`).

- [x] **Step 2 — Action:** Create `tests/conftest.py` with an autouse fixture `_default_sufficient_disk_space(monkeypatch: pytest.MonkeyPatch) -> None` that monkeypatches `app.artifacts.shutil.disk_usage` to return `shutil._ntuple_diskusage(total=20 * 1024**3, used=1 * 1024**3, free=19 * 1024**3)`. Add one container-verification bullet to `AGENTS.md:3-7` pointing containerized sessions to `PYTHONDONTWRITEBYTECODE=1 timeout 45 /opt/sandbox-py/siftlab-venv/bin/python -m pytest -q`.
  - **Verification Gate:** On `dev-host`, `timeout 45 .venv/bin/pytest -q && .venv/bin/ruff check . && .venv/bin/mypy app browser_worker mcp_server scripts` exits `0` with `213 passed, 2 skipped` (including `test_v021_settings_defaults`, `test_artifact_store_disk_usage_and_free_space`, and both `507` tests in `test_api.py`), then commit and push to `origin/main`.
  - **Rollback:** `git revert <commit-sha> && git push origin main` if any CI or local test regresses.

---

### Phase 2: Provision Container-Native Read-Only Python 3.12 Venv & Host `.venv` Shadow on `dev-host`

**Files:**
- Create (host `dev-host`): `$HOME/.cache/sandbox-empty-venv/` (`chmod 555`)
- Create (host `dev-host`): `$HOME/.cache/sandbox/{python,siftlab-venv}` (built inside `sandbox-image:desktop` so symlinks resolve to `/opt/sandbox-py/python/...`)

**Interfaces:**
- Consumes: `$HOME/SiftLab/requirements-dev.txt`, `sandbox-image:desktop`
- Produces: `/opt/sandbox-py/siftlab-venv/bin/{python,pytest,ruff,mypy}` (`:ro` mount) and empty `:ro` `/workspace/SiftLab/.venv`

- [x] **Step 1 — Action:** On `dev-host`, create `$HOME/.cache/sandbox-empty-venv` (`chmod 555`) and `$HOME/.cache/sandbox`, then build the Python 3.12 venv **inside** a one-shot `sandbox-image:desktop` container with `$HOME/.cache/sandbox:/opt/sandbox-py:rw`:
  ```bash
  mkdir -p "$HOME/.cache/sandbox-empty-venv" "$HOME/.cache/sandbox"
  chmod 555 "$HOME/.cache/sandbox-empty-venv"
  docker run --rm --user 1000:1000 \
    -v "$HOME/.cache/sandbox:/opt/sandbox-py:rw" \
    -v "$HOME/SiftLab/requirements-dev.txt:/tmp/requirements-dev.txt:ro" \
    -e UV_PYTHON_INSTALL_DIR=/opt/sandbox-py/python \
    -e UV_CACHE_DIR=/tmp/uv-cache \
    sandbox-image:desktop \
    bash -lc 'uv venv /opt/sandbox-py/siftlab-venv --python 3.12 --python-preference only-managed && uv pip install --python /opt/sandbox-py/siftlab-venv/bin/python -r /tmp/requirements-dev.txt'
  ```
  - **Verification Gate:** Throwaway `:ro` container test (`--user 1000:1000 --cap-drop ALL --tmpfs /tmp:rw,nosuid,size=512m -v "$HOME/SiftLab:/workspace/SiftLab" -v "$HOME/.cache/sandbox-empty-venv:/workspace/SiftLab/.venv:ro" -v "$HOME/.cache/sandbox:/opt/sandbox-py:ro" -w /workspace/SiftLab -e PYTHONDONTWRITEBYTECODE=1`) verifies: (a) `touch /workspace/SiftLab/.venv/x` fails with `Read-only file system`, (b) `/opt/sandbox-py/siftlab-venv/bin/python --version` prints `Python 3.12.x`, and (c) `timeout 60 /opt/sandbox-py/siftlab-venv/bin/python -m pytest -q` exits `0` with `213 passed, 2 skipped` and ZERO `507` errors in `<15s`.
  - **Rollback:** `rm -rf "$HOME/.cache/sandbox" "$HOME/.cache/sandbox-empty-venv"` (host `$HOME/SiftLab/.venv` is never modified).

---

### Phase 3: Patch `~/.config/agent/config.yaml` on `dev-host` & Verify Live Session

**Files:**
- Backup (host `dev-host`): `~/.config/agent/config.yaml.bak-20261228`
- Modify (host `dev-host`): `~/.config/agent/config.yaml`

**Interfaces:**
- Consumes: Passing Phase 2 container verification; `OPENAI_API_KEY` (already present in `~/.config/agent/.env`)
- Produces: Hardened agent config with `/workspace` workdir, `:ro` `.venv` shadow + Python 3.12 mount, disabled autonomous `background_review` and `prompt_suggestions`, and a fast non-reasoning model on `title_generation`

- [x] **Step 1 — Action:** Back up `~/.config/agent/config.yaml` to `~/.config/agent/config.yaml.bak-20261228`. Apply ONLY these verified keys to `~/.config/agent/config.yaml`:
  - `terminal.cwd: "/workspace"`
  - Append to `terminal.docker_volumes`:
    - `"$HOME/.cache/sandbox-empty-venv:/workspace/SiftLab/.venv:ro"`
    - `"$HOME/.cache/sandbox:/opt/sandbox-py:ro"`
  - `display.prompt_suggestions: false` (verified in `agent/prompt_suggestion.py:70` — eliminates 46k cache-read suggestion call)
  - `auxiliary.background_review.enabled: false` (verified in `agent/background_review.py:322-323`)
  - `auxiliary.title_generation: { provider: "openai", model: "fast-model" }` (fast non-reasoning model via already-configured `OPENAI_API_KEY`; 0 reasoning tokens)
  - *(Leave `auxiliary.approval` unset so it stays on the existing default model; leave `docker_mount_cwd_to_workspace: false` and `docker_run_as_host_user: true` untouched.)*
  - Run `agent doctor` and `systemctl --user restart agent-gateway.service`.
  - **Verification Gate:** (a) `agent doctor` exits `0` with zero auxiliary/config warnings; (b) `systemctl --user is-active agent-gateway.service` returns `active`; (c) a fresh agent session asking `"What is the current state of this project"` logs `0` `Ignoring TERMINAL_CWD` lines, `0` `background_review` calls, `0` `/tmp` venv rebuilds/`rm -rf` approvals, `<200` `title_generation` reasoning tokens, `<=8` tool calls, `<30s` wall time, and green `pytest` on the first run.
  - **Rollback:** If `agent doctor` fails, `agent-gateway.service` fails to start, or the live test regresses: `cp -a ~/.config/agent/config.yaml.bak-20261228 ~/.config/agent/config.yaml && systemctl --user restart agent-gateway.service`.

---

### Phase 4: Sequenced Revert of Curator Auto-Patch on `codebase-inspection/SKILL.md`

**Files:**
- Backup (host `dev-host`): `$HOME/.config/agent/skills/software-development/codebase-inspection/SKILL.md.curator-bak-20261228`
- Modify (host `dev-host`): `$HOME/.config/agent/skills/software-development/codebase-inspection/SKILL.md`

**Interfaces:**
- Consumes: Passing Phase 3 live verification gate
- Produces: Clean `pygount` LOC `codebase-inspection/SKILL.md` passing `validate_skill.py`

- [x] **Step 1 — Action:** Only after Phase 3's Verification Gate passes, back up `SKILL.md` to `SKILL.md.curator-bak-20261228` and remove the curator's `§7 Project-state audit`, `Verifying tests in a sandbox...`, Pitfalls 5–7, and the `"current state"` bullet in `When to Use`, restoring `description` to `"Use when asked for LOC, language breakdown, codebase size, or code-vs-comment ratios."`.
  - **Verification Gate:** `python3 validate_skill.py "$HOME/.config/agent/skills/software-development/codebase-inspection"` exits `0` with `[PASS]` (`0 errors, 0 warnings`), and a follow-up `"What is the current state of this project"` session still meets Phase 3 latency/tool-call targets without `§7`.
  - **Rollback:** `cp -a "$HOME/.config/agent/skills/software-development/codebase-inspection/SKILL.md.curator-bak-20261228" "$HOME/.config/agent/skills/software-development/codebase-inspection/SKILL.md"` if follow-up status queries regress (`>2` wasted discovery turns or missed version-drift checks).
