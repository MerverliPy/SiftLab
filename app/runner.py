"""Background asyncio dispatcher with bounded ProcessPoolExecutor and Smart Escalation."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from typing import Any

import httpx

from app.artifacts import DISK_LOW_ERROR, FileArtifactStore
from app.browser_client import BrowserWorkerBusyError, BrowserWorkerUnavailableError
from app.config import Settings
from app.escalation import classify_fetch_outcome
from app.interfaces import BrowserClient
from app.parser import (
    extract_embedded_metadata,
    extract_records,
    extract_records_with_updates,
    find_missing_required_fields,
    html_to_markdown,
    merge_and_save_fingerprints,
    reap_orphan_fingerprints,
    render_csv,
    render_json,
)
from app.ssrf_proxy import (
    SSRF_BLOCKED_HEADER,
    SSRFBlockedError,
    async_validate_and_pin_host,
)
from app.store import SqliteJobStore, compute_extraction_diff

CANCELLED_BY_USER_ERROR = "Cancelled by user"
logger = logging.getLogger("siftlab.runner")


def _update_watch_after_completion(
    store: SqliteJobStore, watch_id: str, job_id: str
) -> None:
    """Auto-diff completed watch jobs on row_index=0 and advance the watch state."""
    watch = store.get_watch(watch_id)
    if watch is None:
        return
    previous_job_id = watch.get("last_job_id")
    if not previous_job_id:
        store.update_watch_jobs(watch_id, job_id, job_id)
        return
    previous_fields = store.get_extraction_results(previous_job_id)
    current_fields = store.get_extraction_results(job_id)
    diff = compute_extraction_diff(previous_fields, current_fields)
    if diff:
        store.record_watch_change(watch_id, previous_job_id, job_id, diff)
    store.update_watch_jobs(watch_id, job_id)


def _has_missing_required_selector(
    html: str,
    selectors: list[dict[str, Any]],
    item_selector: str | None = None,
    item_selector_type: str = "css",
) -> bool:
    """Return True if any required selector fails to match (without mutating fingerprints)."""
    if not html or not any(sel.get("required") and sel.get("name") for sel in selectors):
        return False
    records = extract_records(
        html=html,
        selectors=selectors,
        item_selector=item_selector,
        item_selector_type=item_selector_type,
        max_items=1,
        adaptive_dir=None,
        auto_save=False,
    )
    return bool(find_missing_required_fields(records, selectors))


def _parse_and_export_sync(
    job_id: str,
    url: str,
    final_url: str,
    status: str,
    tier_used: str | None,
    http_status: int | None,
    duration_ms: int,
    html: str,
    escalation_trace: list[dict[str, Any]],
    selectors: list[dict[str, Any]],
    profile_key: str,
    adaptive_dir_str: str,
    item_selector: str | None = None,
    item_selector_type: str = "css",
    max_items: int = 500,
) -> dict[str, Any]:
    """CPU-bound parsing/matching/Markdown work executed in ProcessPoolExecutor."""
    from pathlib import Path

    records, fingerprint_updates = (
        extract_records_with_updates(
            html=html,
            selectors=selectors,
            item_selector=item_selector,
            item_selector_type=item_selector_type,
            max_items=max_items,
            profile_key=profile_key,
            adaptive_dir=Path(adaptive_dir_str),
            auto_save=(status == "completed"),
        )
        if selectors
        else ([], {})
    )
    fields = records[0] if records else {}
    missing_required = find_missing_required_fields(records, selectors) if selectors else []
    metadata = extract_embedded_metadata(html)
    markdown = html_to_markdown(html)
    json_text = render_json(
        job_id=job_id,
        url=url,
        final_url=final_url,
        status=status,
        tier_used=tier_used,
        http_status=http_status,
        duration_ms=duration_ms,
        escalation_trace=escalation_trace,
        fields=fields,
        records=records,
        item_selector=item_selector,
        missing_required_fields=missing_required,
        metadata=metadata,
    )
    csv_text = render_csv(
        job_id=job_id,
        url=url,
        tier_used=tier_used,
        fields=fields,
        records=records,
        item_selector=item_selector,
    )
    return {
        "fields": fields,
        "records": records,
        "fingerprint_updates": fingerprint_updates,
        "markdown": markdown,
        "json_text": json_text,
        "csv_text": csv_text,
    }


async def _fetch_tier1_http(
    url: str,
    proxy_url: str | None,
    allow_private: bool,
    timeout_s: float,
    max_bytes: int = 10_485_760,
    allowed_ports: frozenset[int] | None = None,
) -> dict[str, Any]:
    """Tier 1 fast HTTP/TLS fetch routed through SSRF egress proxy."""
    t0 = time.monotonic()
    if allowed_ports is not None:
        await async_validate_and_pin_host(
            url,
            allow_private=allow_private,
            allowed_ports=allowed_ports,
        )
    else:
        await async_validate_and_pin_host(url, allow_private=allow_private)

    try:
        async with httpx.AsyncClient(
            proxy=proxy_url,
            follow_redirects=True,
            max_redirects=5,
            timeout=timeout_s,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        ) as client:
            async with client.stream("GET", url) as resp:
                if resp.status_code == 403 and resp.headers.get(SSRF_BLOCKED_HEADER) == "1":
                    detail_bytes = bytearray()
                    async for chunk in resp.aiter_bytes():
                        detail_bytes.extend(chunk[: 512 - len(detail_bytes)])
                        if len(detail_bytes) >= 512:
                            break
                    detail = detail_bytes.decode("utf-8", errors="replace").strip()
                    raise SSRFBlockedError(detail or "SSRF blocked by egress proxy")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    if len(body) + len(chunk) > max_bytes:
                        return {
                            "ok": False,
                            "status_code": resp.status_code,
                            "final_url": str(resp.url),
                            "html": "",
                            "duration_ms": int((time.monotonic() - t0) * 1000),
                            "error": "Response exceeded max_http_response_bytes",
                        }
                    body.extend(chunk)
                encoding = getattr(resp, "encoding", None) or "utf-8"
                return {
                    "ok": True,
                    "status_code": resp.status_code,
                    "final_url": str(resp.url),
                    "html": body.decode(encoding, errors="replace"),
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                }
    except SSRFBlockedError:
        raise
    except Exception as exc:
        return {
            "ok": False,
            "status_code": None,
            "final_url": url,
            "html": "",
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }


class JobRunner:
    def __init__(
        self,
        settings: Settings,
        store: SqliteJobStore,
        artifacts: FileArtifactStore,
        browser_client: BrowserClient,
        proxy_url: str | None = None,
        adaptive_write_lock: asyncio.Lock | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.artifacts = artifacts
        self.browser_client = browser_client
        self.proxy_url = proxy_url
        self._adaptive_write_lock = adaptive_write_lock or asyncio.Lock()
        self.worker_id = f"app-{uuid.uuid4().hex[:8]}"
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._active_tasks: set[asyncio.Task[None]] = set()
        self._http_sem = asyncio.Semaphore(settings.http_concurrency)
        self._browser_sem = asyncio.Semaphore(settings.browser_concurrency)
        self._pool: ProcessPoolExecutor | None = None
        self._last_sweep: float | None = None
        self._lease_renew_interval_s = max(5.0, settings.lease_duration_s / 3.0)

    async def start(self) -> None:
        reclaimed = await asyncio.to_thread(self.store.reclaim_expired_leases)
        if reclaimed:
            logger.warning("Reclaimed %d expired job lease(s) at startup", reclaimed)
        self._pool = ProcessPoolExecutor(max_workers=self.settings.process_pool_workers)
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for t in list(self._active_tasks):
            t.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                reclaimed = await asyncio.to_thread(self.store.reclaim_expired_leases)
                if reclaimed:
                    logger.warning("Reclaimed %d expired job lease(s)", reclaimed)
                now = time.monotonic()
                if self._last_sweep is None or (now - self._last_sweep) > 86400:
                    protected_job_ids = await asyncio.to_thread(
                        self.store.list_protected_job_ids
                    )
                    await asyncio.to_thread(
                        self.artifacts.sweep_expired,
                        self.settings.artifact_retention_days,
                        protected_job_ids=protected_job_ids,
                    )
                    await asyncio.to_thread(
                        self.store.sweep_expired_jobs,
                        self.settings.job_retention_days,
                    )
                    await asyncio.to_thread(self.store.sweep_expired_revoked_sessions)
                    async with self._adaptive_write_lock:
                        profiles = await asyncio.to_thread(self.store.list_profiles)
                        valid_profile_ids = {p["id"] for p in profiles}
                        await asyncio.to_thread(
                            reap_orphan_fingerprints,
                            self.settings.adaptive_dir,
                            valid_profile_ids,
                        )
                    self._last_sweep = now

                for done_task in [t for t in self._active_tasks if t.done()]:
                    self._active_tasks.discard(done_task)

                max_in_flight = (
                    self.settings.http_concurrency + self.settings.browser_concurrency
                )
                if len(self._active_tasks) >= max_in_flight:
                    await asyncio.sleep(self.settings.poll_interval_s)
                    continue

                job = await asyncio.to_thread(
                    self.store.claim_next_job,
                    self.worker_id,
                    lease_seconds=self.settings.lease_duration_s,
                )
                if job is not None:
                    task = asyncio.create_task(self._execute_job(job))
                    self._active_tasks.add(task)
                    task.add_done_callback(self._active_tasks.discard)
                else:
                    await asyncio.sleep(self.settings.poll_interval_s)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Runner loop iteration failed", exc_info=True)
                await asyncio.sleep(self.settings.poll_interval_s)

    async def _is_cancelled(self, job_id: str) -> bool:
        job = await asyncio.to_thread(self.store.get_job, job_id)
        return bool(job and job.get("cancel_requested"))

    async def _lease_heartbeat(self, job_id: str, owner: str) -> None:
        while True:
            await asyncio.sleep(self._lease_renew_interval_s)
            renewed = await asyncio.to_thread(
                self.store.renew_lease,
                job_id,
                owner,
                self.settings.lease_duration_s,
            )
            if not renewed:
                return

    async def _execute_job(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        owner: str | None = job.get("locked_by")
        heartbeat: asyncio.Task[None] | None = None
        if owner:
            heartbeat = asyncio.create_task(self._lease_heartbeat(job_id, owner))

        try:
            await self._run_job_body(job, owner)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await asyncio.to_thread(
                self.store.finish_job,
                job_id,
                status="failed",
                error_summary=f"Execution error: {exc}",
                worker_id=owner,
            )
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    async def _run_job_body(self, job: dict[str, Any], owner: str | None) -> None:
        job_id = job["id"]
        url = job["url"]
        mode = job["mode"]
        wait_for = job.get("wait_for_selector")
        profile = (
            await asyncio.to_thread(self.store.get_profile, job["profile_id"])
            if job.get("profile_id")
            else None
        )
        selectors = profile["selectors"] if profile else []
        profile_key = profile["id"] if profile else f"job_{job_id}"
        item_selector = profile.get("item_selector") if profile else None
        item_selector_type = (
            (profile.get("item_selector_type") or "css") if profile else "css"
        )

        tiers = ["http"] if mode == "auto" else [mode]
        trace: list[dict[str, Any]] = []
        total_ms = 0
        final_html = ""
        final_url = url
        final_status_code: int | None = None
        final_tier: str | None = None
        final_state = "failed"
        error_summary: str | None = None

        attempt_num = 0
        idx = 0
        while idx < len(tiers):
            if await self._is_cancelled(job_id):
                await self.browser_client.cancel(job_id)
                await asyncio.to_thread(
                    self.store.finish_job,
                    job_id,
                    status="cancelled",
                    error_summary=CANCELLED_BY_USER_ERROR,
                    worker_id=owner,
                )
                return

            tier = tiers[idx]
            idx += 1
            attempt_num += 1
            final_tier = tier

            try:
                if tier == "http":
                    async with self._http_sem:
                        fetch_kwargs: dict[str, Any] = {
                            "proxy_url": self.proxy_url,
                            "allow_private": self.settings.allow_private_networks,
                            "timeout_s": min(25.0, self.settings.worker_hard_deadline_s),
                            "max_bytes": self.settings.max_http_response_bytes,
                        }
                        if self.settings.ssrf_allowed_ports is not None:
                            fetch_kwargs["allowed_ports"] = self.settings.ssrf_allowed_ports
                        res = await _fetch_tier1_http(url, **fetch_kwargs)
                else:
                    validate_kwargs: dict[str, Any] = {
                        "allow_private": self.settings.allow_private_networks,
                    }
                    if self.settings.ssrf_allowed_ports is not None:
                        validate_kwargs["allowed_ports"] = self.settings.ssrf_allowed_ports
                    await async_validate_and_pin_host(url, **validate_kwargs)
                    async with self._browser_sem:
                        res = await self.browser_client.fetch(
                            job_id=job_id,
                            url=url,
                            tier=tier,
                            wait_for_selector=wait_for,
                            deadline_ms=int(self.settings.worker_hard_deadline_s * 1000),
                            max_response_bytes=self.settings.max_browser_response_bytes,
                        )
            except SSRFBlockedError as exc:
                await asyncio.to_thread(
                    self.store.record_attempt,
                    job_id,
                    {
                        "attempt_num": attempt_num,
                        "tier": tier,
                        "status_code": 403,
                        "duration_ms": 0,
                        "bytes": 0,
                        "escalation_reason": "ssrf_blocked",
                        "outcome": "blocked",
                    },
                )
                await asyncio.to_thread(
                    self.store.finish_job,
                    job_id,
                    status="blocked",
                    tier_used=tier,
                    http_status=403,
                    error_summary=str(exc),
                    worker_id=owner,
                )
                return
            except BrowserWorkerBusyError as exc:
                await asyncio.to_thread(
                    self.store.requeue_job,
                    job_id,
                    delay_seconds=exc.retry_after_s,
                    error_summary=str(exc),
                    worker_id=owner,
                    respect_max_attempts=True,
                )
                return
            except BrowserWorkerUnavailableError as exc:
                error_summary = f"browser-worker unavailable: {exc}"
                await asyncio.to_thread(
                    self.store.record_attempt,
                    job_id,
                    {
                        "attempt_num": attempt_num,
                        "tier": tier,
                        "status_code": None,
                        "duration_ms": 0,
                        "bytes": 0,
                        "escalation_reason": "browser_worker_unavailable",
                        "outcome": "failed",
                    },
                )
                final_state = "failed"
                break

            if await self._is_cancelled(job_id):
                await self.browser_client.cancel(job_id)
                await asyncio.to_thread(
                    self.store.finish_job,
                    job_id,
                    status="cancelled",
                    tier_used=final_tier,
                    duration_ms=total_ms,
                    error_summary=CANCELLED_BY_USER_ERROR,
                    worker_id=owner,
                )
                return

            dur = int(res.get("duration_ms") or 0)
            total_ms += dur
            html = res.get("html") or ""
            status_code = res.get("status_code")
            final_url = res.get("final_url") or url
            final_status_code = status_code
            final_html = html

            if not res.get("ok"):
                entry = {
                    "attempt_num": attempt_num,
                    "tier": tier,
                    "status_code": status_code,
                    "duration_ms": dur,
                    "bytes": len(html.encode("utf-8")),
                    "escalation_reason": res.get("error") or "fetch_error",
                    "outcome": "failed",
                }
                trace.append(entry)
                await asyncio.to_thread(self.store.record_attempt, job_id, entry)
                error_summary = res.get("error") or "fetch_error"
                if (
                    mode == "auto"
                    and tier == "http"
                    and error_summary != "Response exceeded max_http_response_bytes"
                ):
                    tiers.append("dynamic")
                    continue
                final_state = "failed"
                break

            missing_required = False
            if (
                mode == "auto"
                and tier == "http"
                and html
                and any(sel.get("required") for sel in selectors)
            ):
                missing_required = await asyncio.to_thread(
                    _has_missing_required_selector,
                    html,
                    selectors,
                    item_selector,
                    item_selector_type,
                )

            decision = classify_fetch_outcome(
                current_tier=tier,
                status_code=status_code,
                html=html,
                missing_required_selector=missing_required,
            )
            entry = {
                "attempt_num": attempt_num,
                "tier": tier,
                "status_code": status_code,
                "duration_ms": dur,
                "bytes": len(html.encode("utf-8")),
                "escalation_reason": decision.reason,
                "outcome": decision.outcome,
            }
            trace.append(entry)
            await asyncio.to_thread(self.store.record_attempt, job_id, entry)

            if decision.next_tier and mode == "auto" and decision.next_tier not in tiers:
                tiers.append(decision.next_tier)
                continue

            if decision.outcome == "succeeded":
                final_state = "completed"
                error_summary = None
            elif decision.outcome == "blocked" or decision.reason == "challenge_detected":
                final_state = "blocked"
                error_summary = decision.reason
            else:
                final_state = "failed"
                error_summary = decision.reason
            break

        if await self._is_cancelled(job_id):
            await self.browser_client.cancel(job_id)
            await asyncio.to_thread(
                self.store.finish_job,
                job_id,
                status="cancelled",
                tier_used=final_tier,
                http_status=final_status_code,
                duration_ms=total_ms,
                error_summary=CANCELLED_BY_USER_ERROR,
                worker_id=owner,
            )
            return

        # Offload CPU-bound parsing & Markdown generation to bounded ProcessPoolExecutor
        if final_html:
            has_space = await asyncio.to_thread(
                self.artifacts.has_free_space, self.settings.min_free_disk_bytes
            )
            if not has_space:
                logger.warning(
                    "Disk space below min_free_disk_bytes=%d; sweeping expired artifacts",
                    self.settings.min_free_disk_bytes,
                )
                protected_job_ids = await asyncio.to_thread(
                    self.store.list_protected_job_ids
                )
                await asyncio.to_thread(
                    self.artifacts.sweep_expired,
                    self.settings.artifact_retention_days,
                    protected_job_ids=protected_job_ids,
                )
                has_space = await asyncio.to_thread(
                    self.artifacts.has_free_space, self.settings.min_free_disk_bytes
                )
            if not has_space:
                logger.warning(
                    "Disk space still below min_free_disk_bytes=%d after sweep; failing job %s",
                    self.settings.min_free_disk_bytes,
                    job_id,
                )
                await asyncio.to_thread(
                    self.store.finish_job,
                    job_id,
                    status="failed",
                    tier_used=final_tier,
                    http_status=final_status_code,
                    duration_ms=total_ms,
                    error_summary=DISK_LOW_ERROR,
                    worker_id=owner,
                )
                return
            await asyncio.to_thread(self.artifacts.save_text, job_id, "raw.html", final_html)
            loop = asyncio.get_running_loop()
            if self._pool is not None:
                parsed = await loop.run_in_executor(
                    self._pool,
                    _parse_and_export_sync,
                    job_id,
                    url,
                    final_url,
                    final_state,
                    final_tier,
                    final_status_code,
                    total_ms,
                    final_html,
                    trace,
                    selectors,
                    profile_key,
                    str(self.settings.adaptive_dir),
                    item_selector,
                    item_selector_type,
                    self.settings.max_extract_items,
                )
            else:
                parsed = _parse_and_export_sync(
                    job_id,
                    url,
                    final_url,
                    final_state,
                    final_tier,
                    final_status_code,
                    total_ms,
                    final_html,
                    trace,
                    selectors,
                    profile_key,
                    str(self.settings.adaptive_dir),
                    item_selector,
                    item_selector_type,
                    self.settings.max_extract_items,
                )
            if await self._is_cancelled(job_id):
                await asyncio.to_thread(
                    self.store.finish_job,
                    job_id,
                    status="cancelled",
                    tier_used=final_tier,
                    http_status=final_status_code,
                    duration_ms=total_ms,
                    error_summary=CANCELLED_BY_USER_ERROR,
                    worker_id=owner,
                )
                return
            if final_state == "completed" and parsed.get("fingerprint_updates"):
                async with self._adaptive_write_lock:
                    should_save = (
                        profile is None
                        or await asyncio.to_thread(self.store.get_profile, profile_key) is not None
                    )
                    if should_save:
                        await asyncio.to_thread(
                            merge_and_save_fingerprints,
                            self.settings.adaptive_dir,
                            profile_key,
                            parsed["fingerprint_updates"],
                        )
            await asyncio.to_thread(self.artifacts.save_text, job_id, "content.md", parsed["markdown"])
            await asyncio.to_thread(self.artifacts.save_text, job_id, "result.json", parsed["json_text"])
            await asyncio.to_thread(self.artifacts.save_text, job_id, "result.csv", parsed["csv_text"])
            if parsed.get("records"):
                await asyncio.to_thread(
                    self.store.save_extraction_records,
                    job_id,
                    profile["id"] if profile else None,
                    parsed["records"],
                )

        finished = await asyncio.to_thread(
            self.store.finish_job,
            job_id,
            status=final_state,
            tier_used=final_tier,
            http_status=final_status_code,
            duration_ms=total_ms,
            error_summary=error_summary,
            worker_id=owner,
        )
        watch_id = job.get("watch_id")
        if finished and final_state == "completed" and watch_id:
            try:
                await asyncio.to_thread(
                    _update_watch_after_completion, self.store, str(watch_id), job_id
                )
            except Exception:
                logger.warning(
                    "Watch auto-diff failed for job %s", job_id, exc_info=True
                )
