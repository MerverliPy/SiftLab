"""Hands-on SiftLab UI checks: theme, contrast, labels, keyboard, and responsive layout.

Runs a real Chromium against a *running* SiftLab instance (see
``siftlab-ui-testing`` skill for the startup script), then reports structured
findings. Not part of the pytest suite because it needs a live server and a
browser; run it manually:

    scripts/ui_checks.py            # expects http://127.0.0.1:8000

Writes a JSON report to /tmp/opencode/phase2-checks.json and screenshots to
/tmp/opencode/phase2-shots/.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_URL = "http://127.0.0.1:8000"
ADMIN_PASSWORD = "SiftLab-Test-2026!"
SHOTS = Path("/tmp/opencode/phase2-shots")
PAGES = ["/jobs", "/lab", "/profiles", "/changes", "/settings"]

report: dict = {"steps": [], "issues": [], "screenshots": []}


def step(name: str, detail: str = "") -> None:
    report["steps"].append({"name": name, "detail": detail})
    print(f"  · {name}: {detail}")


def issue(check: str, detail: str) -> None:
    report["issues"].append({"check": check, "detail": detail})
    print(f"  ✗ {check}: {detail}")


JS_CONTRAST = """
(selectorList) => {
  function parse(color) {
    const m = color.match(/rgba?\\(([^)]+)\\)/);
    if (!m) return null;
    const parts = m[1].split(',').map(parseFloat);
    return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
  }
  function lum(c) {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  }
  function bgOf(el) {
    let node = el;
    while (node && node !== document.documentElement) {
      const bg = parse(getComputedStyle(node).backgroundColor);
      if (bg && bg.a > 0.9) return bg;
      node = node.parentElement;
    }
    return parse(getComputedStyle(document.body).backgroundColor);
  }
  const results = [];
  for (const sel of selectorList) {
    let worst = { selector: sel, ratio: null, sample: '' };
    for (const el of Array.from(document.querySelectorAll(sel)).slice(0, 20)) {
      const fg = parse(getComputedStyle(el).color);
      const bg = bgOf(el);
      if (!fg || !bg) continue;
      const a = lum(fg), b = lum(bg);
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      if (worst.ratio === null || ratio < worst.ratio) {
        worst = { selector: sel, ratio: Math.round(ratio * 100) / 100,
                  sample: (el.textContent || '').trim().slice(0, 40) };
      }
    }
    if (worst.ratio !== null) results.push(worst);
  }
  return results;
}
"""

JS_OVERFLOW = """
() => ({
  docScrollWidth: document.documentElement.scrollWidth,
  viewport: window.innerWidth,
  overflowing: document.documentElement.scrollWidth > window.innerWidth + 1
})
"""

JS_LABELS = """
() => {
  const issues = [];
  document.querySelectorAll('input, select, textarea').forEach((el) => {
    if (el.type === 'hidden') return;
    const id = el.id;
    const hasLabel = id && document.querySelector(`label[for="${id}"]`);
    const wrapped = el.closest('label');
    if (!hasLabel && !wrapped && !el.getAttribute('aria-label') && !el.getAttribute('placeholder')) {
      issues.push(el.tagName + (id ? '#' + id : '') + (el.name ? '[name=' + el.name + ']' : ''));
    }
  });
  return issues;
}
"""

CONTRAST_SELECTORS = [
    ".text-white",
    ".text-slate-300",
    ".text-slate-400",
    ".text-accent",
    ".text-emerald-300",
    ".text-amber-300",
    ".text-rose-300",
]


def settle(page, timeout_ms: int = 10000) -> None:
    """Wait for network idle, but never hang.

    ``networkidle`` is unreachable while htmx polling is active or when the
    server is down, and it has no default timeout - a dead server once left a
    check run hanging indefinitely. Later waits (selectors, poll loops) catch
    real failures, so proceeding is safe.
    """
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:  # noqa: BLE001 - timeout or page closed; continue
        page.wait_for_timeout(200)


def wait_for_terminal(page, job_id: str, attempts: int = 40) -> str | None:
    """Poll a job until it reaches a terminal status (best effort)."""
    status = None
    for _ in range(attempts):
        status = page.evaluate(
            "async (id) => (await (await fetch('/api/v1/jobs/' + id)).json()).status",
            job_id,
        )
        if status in ("completed", "blocked", "failed", "cancelled"):
            return status
        page.wait_for_timeout(500)
    return status


def check_page(page, path: str, label: str, expected_status: int = 200) -> None:
    response = page.goto(BASE_URL + path, wait_until="domcontentloaded")
    page.wait_for_timeout(400)
    status = response.status if response is not None else 0
    if status != expected_status:
        issue(f"status:{label}", f"{path} returned HTTP {status}, expected {expected_status}")
    theme = page.evaluate("() => document.documentElement.getAttribute('data-theme')")

    overflow = page.evaluate(JS_OVERFLOW)
    if overflow["overflowing"]:
        issue(
            f"overflow:{label}:{theme}",
            f"{path} horizontal overflow {overflow['docScrollWidth']} > {overflow['viewport']}",
        )

    labels = page.evaluate(JS_LABELS)
    if labels:
        issue(f"labels:{label}:{theme}", f"{path} unlabeled controls: {labels}")

    h1_count = page.evaluate("() => document.querySelectorAll('h1').length")
    if h1_count != 1:
        issue(f"headings:{label}:{theme}", f"{path} has {h1_count} h1 elements")

    contrasts = page.evaluate(JS_CONTRAST, CONTRAST_SELECTORS)
    for c in contrasts:
        if c["ratio"] is not None and c["ratio"] < 4.5:
            issue(
                f"contrast:{label}:{theme}",
                f"{path} {c['selector']} ratio {c['ratio']} on {theme} (sample: {c['sample']!r})",
            )
    report.setdefault("contrast", {})[f"{path}:{theme}"] = contrasts

    shot = SHOTS / f"{label}-{theme}-{path.strip('/').replace('/', '_') or 'root'}.png"
    page.screenshot(path=str(shot))
    report["screenshots"].append(str(shot))


def set_theme(page, wanted: str) -> None:
    current = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
    if current != wanted:
        page.click("#theme-toggle")
        page.wait_for_timeout(200)
        now = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
        if now != wanted:
            issue("theme:set", f"Could not switch to {wanted} (stuck on {now})")


def main() -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    started = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        console_errors: list[str] = []
        # Resource-load errors from the deliberately failing probes are expected
        # noise; they are ignored by URL so a real missing-asset regression
        # anywhere else still counts as an issue.
        expected_error_paths = ("/ui/jobs", "/jobs/job_does_not_exist")

        def _on_console(msg) -> None:
            if msg.type != "error":
                return
            text = msg.text or ""
            if "Failed to load resource" in text:
                url = (msg.location or {}).get("url") or ""
                if any(path in url for path in expected_error_paths):
                    return
            console_errors.append(text)

        page.on("console", _on_console)
        page.on("pageerror", lambda e: console_errors.append(str(e)))

        # Login page (pre-auth) - failure-state coverage
        check_page(page, "/login", "pre-login")

        # Login
        page.goto(BASE_URL + "/", wait_until="domcontentloaded")
        page.fill('input[name="password"]', ADMIN_PASSWORD)
        page.click('button[type="submit"]')
        settle(page)
        step("login", page.url)

        # Create a job so job detail and Lab have data
        page.goto(BASE_URL + "/jobs", wait_until="domcontentloaded")

        # A rejected submission must re-render the jobs page with an announced
        # inline error - not a bare fragment, and not framed as a security block.
        page.fill('input[name="url"]', "http://does-not-exist.invalid/")
        page.click('#form-immediate button[type="submit"]')
        page.wait_for_selector("#job-form-error", state="visible", timeout=15000)
        rejected = page.evaluate(
            """() => {
                const el = document.getElementById('job-form-error');
                return { text: (el.textContent || '').trim(), role: el.getAttribute('role'),
                         onJobsPage: location.pathname === '/jobs' };
            }"""
        )
        step("rejected_submission", json.dumps(rejected))
        if rejected["role"] != "alert" or not rejected["text"]:
            issue("error-region:rejected", f"Inline error missing or unannounced: {rejected}")
        if not rejected["onJobsPage"]:
            issue("error-region:rejected", "Failure did not re-render the jobs page")
        if "Blocked:" in rejected["text"]:
            issue("error-wording:rejected", "DNS failure still framed as Blocked")

        page.fill('input[name="url"]', "http://127.0.0.1:8000/health")
        page.click('#form-immediate button[type="submit"]')
        settle(page)
        job_url = page.url
        step("create_job", job_url)

        # Wait for the job to finish (best effort)
        job_id = job_url.rstrip("/").split("/")[-1]
        status = wait_for_terminal(page, job_id)
        step("job_status", str(status))
        job_detail = f"/jobs/{job_id}"

        # Seed a failed job so failure states are covered, not just happy paths
        page.goto(BASE_URL + "/jobs", wait_until="domcontentloaded")
        page.fill('input[name="url"]', "http://127.0.0.1:22/")
        page.click('#form-immediate button[type="submit"]')
        settle(page)
        failed_id = page.url.rstrip("/").split("/")[-1]
        failed_status = wait_for_terminal(page, failed_id)
        step("failed_job_status", str(failed_status))
        if failed_status != "failed":
            issue("seed:failed-job", f"Expected a failed job, got {failed_status}")
        failed_detail = f"/jobs/{failed_id}"

        # --- Initial theme must follow the system preference ---
        page.goto(BASE_URL + "/jobs", wait_until="domcontentloaded")
        page.wait_for_timeout(300)
        initial = page.evaluate(
            """() => ({
                theme: document.documentElement.getAttribute('data-theme'),
                system: window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
            })"""
        )
        step("initial_theme", json.dumps(initial))
        if initial["theme"] != initial["system"]:
            issue(
                "theme:system-default",
                f"data-theme {initial['theme']} does not match system {initial['system']}",
            )

        # Keyboard: first Tab reaches the skip link and shows a visible outline
        page.goto(BASE_URL + "/jobs", wait_until="domcontentloaded")
        page.keyboard.press("Tab")
        focus = page.evaluate(
            """() => {
                const el = document.activeElement;
                const cs = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return { tag: el.tagName, text: (el.textContent || '').trim().slice(0, 40),
                         outlineStyle: cs.outlineStyle, outlineWidth: cs.outlineWidth,
                         outlineColor: cs.outlineColor, rect: [r.x, r.y, r.width, r.height] };
            }"""
        )
        step("first_tab_focus", json.dumps(focus))
        if focus["text"] != "Skip to main content":
            issue("keyboard:skip-link", f"First tab stop was {focus}")
        if focus["outlineStyle"] in ("none", "") or focus["outlineWidth"] in ("0px", ""):
            issue("keyboard:focus-visible", f"No visible outline on first tab stop: {focus}")
        if focus["rect"][2] <= 0 or focus["rect"][3] <= 0:
            issue("keyboard:skip-link-hidden", f"Focused skip link has no size: {focus}")

        # Failure-state pages: missing job (404) and a failed job's explanation
        # (the failed job's detail page is swept with the other pages below).
        check_page(page, "/jobs/job_does_not_exist", "missing-job", expected_status=404)
        page.goto(BASE_URL + failed_detail, wait_until="domcontentloaded")
        next_steps = page.evaluate(
            "() => (document.getElementById('next-steps') || {}).textContent || ''"
        ).strip()
        step("failed_next_steps", next_steps[:200])
        if not next_steps:
            issue("failure-explanation", "Failed job shows no next-steps text")

        for path in PAGES + [job_detail, failed_detail]:
            check_page(page, path, "desktop")

        # --- Theme toggle round trip: light -> dark -> light ---
        page.goto(BASE_URL + "/jobs", wait_until="domcontentloaded")
        start_theme = page.evaluate(
            "() => document.documentElement.getAttribute('data-theme')"
        )
        other = "dark" if start_theme == "light" else "light"
        page.click("#theme-toggle")
        page.wait_for_timeout(200)
        after = page.evaluate(
            """() => ({
                theme: document.documentElement.getAttribute('data-theme'),
                label: document.getElementById('theme-toggle').getAttribute('aria-label'),
                bg: getComputedStyle(document.body).backgroundColor
            })"""
        )
        step("toggle_theme", json.dumps(after))
        if after["theme"] != other:
            issue("theme:toggle", f"Expected {other}, got {after['theme']}")

        # Persistence across navigation
        page.goto(BASE_URL + "/changes", wait_until="domcontentloaded")
        persisted = page.evaluate(
            "() => document.documentElement.getAttribute('data-theme')"
        )
        if persisted != other:
            issue("theme:persistence", f"Theme reset to {persisted} after navigation")
        step("theme_persisted", persisted)

        # Toggle label must describe the next action (the theme you switch back to)
        label = page.evaluate(
            "() => document.getElementById('theme-toggle').getAttribute('aria-label')"
        )
        if start_theme not in (label or ""):
            issue("theme:toggle-label", f"aria-label {label!r} does not mention {start_theme}")

        for path in PAGES + [job_detail, failed_detail]:
            check_page(page, path, "desktop")

        # --- Mobile viewports, both themes ---
        page.set_viewport_size({"width": 375, "height": 812})
        for theme_name in ("light", "dark"):
            page.goto(BASE_URL + "/jobs", wait_until="domcontentloaded")
            set_theme(page, theme_name)
            for path in PAGES + [job_detail, failed_detail]:
                check_page(page, path, "mobile")

        # Keyboard reachability of the theme toggle
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(BASE_URL + "/jobs", wait_until="domcontentloaded")
        reachable = page.evaluate(
            """() => {
                const btn = document.getElementById('theme-toggle');
                if (!btn) return false;
                btn.focus();
                return document.activeElement === btn;
            }"""
        )
        if not reachable:
            issue("keyboard:theme-toggle", "Theme toggle is not focusable")
        step("theme_toggle_focusable", str(reachable))

        report["console_errors"] = console_errors
        for err in console_errors:
            issue("console", err)

        browser.close()

    report["total_seconds"] = round(time.time() - started, 1)
    report["issue_count"] = len(report["issues"])
    out = Path("/tmp/opencode/phase2-checks.json")
    out.write_text(json.dumps(report, indent=2))
    print(f"\nIssues: {report['issue_count']}  Report: {out}")


if __name__ == "__main__":
    main()
