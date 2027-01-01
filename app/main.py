"""SiftLab FastAPI application (REST API + dark-slate HTMX Web UI)."""

from __future__ import annotations

import asyncio
import hmac
import html as html_lib
import ipaddress
import json
import sqlite3
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from app import __version__
from app.artifacts import DISK_LOW_ERROR, FileArtifactStore
from app.auth import (
    VALID_SCOPES,
    create_session_token,
    extract_session_jti,
    generate_api_key,
    has_scope,
    hash_api_key,
)
from app.browser_client import HttpBrowserClient
from app.config import Settings
from app.error_text import RESOLUTION_PREFIXES, plain_error_summary
from app.parser import (
    ATTR_NAME_RE,
    InvalidSelectorError,
    delete_fingerprints,
    extract_embedded_metadata,
    extract_records_with_updates,
    merge_and_save_fingerprints,
    validate_profile_key,
)
from app.runner import JobRunner
from app.ssrf_proxy import SSRFBlockedError, SSRFEgressProxy, async_validate_and_pin_host
from app.starter_patterns import STARTER_PATTERNS
from app.store import SqliteJobStore, compute_extraction_diff, match_profile_by_url

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"
SESSION_COOKIE = "siftlab_session"
VALID_MODES = frozenset({"auto", "http", "dynamic", "stealth"})
UNSAFE_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOGIN_RATE_LIMIT_MAX_FAILURES = 10
LOGIN_RATE_LIMIT_WINDOW_S = 300.0
LOGIN_RATE_LIMIT_MAX_BUCKETS = 1024
CROSS_ORIGIN_ERROR = "Cross-origin request blocked"
PROFILE_NOT_FOUND_ERROR = "Profile not found"
PER_KEY_QUEUE_LIMIT_ERROR = "Per-key queued job limit exceeded"
API_KEY_TOUCH_INTERVAL_S = 60.0
LAB_JOB_PICKER_LIMIT = 100
MAX_BATCH_URLS = 25
JOBS_PAGE_SIZE = 50
AUTO_PROFILE_ID = "auto"


class JobCreateRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=4096)
    mode: str = Field(default="auto", pattern="^(auto|http|dynamic|stealth)$")
    profile_id: str | None = None
    wait_for_selector: str | None = None
    max_age_s: int | None = Field(default=None, ge=0, le=604800)


class JobBatchCreateRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=MAX_BATCH_URLS)
    mode: str = Field(default="auto", pattern="^(auto|http|dynamic|stealth)$")
    profile_id: str | None = None
    wait_for_selector: str | None = None
    max_age_s: int | None = Field(default=None, ge=0, le=604800)


class WatchCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    url: str = Field(..., min_length=1, max_length=4096)
    mode: str = Field(default="auto", pattern="^(auto|http|dynamic|stealth)$")
    profile_id: str | None = None
    wait_for_selector: str | None = None


class WatchDiffRequest(BaseModel):
    current_job_id: str = Field(..., min_length=1, max_length=128)


class SelectorSpec(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    selector: str = Field(..., min_length=1, max_length=512)
    type: str = Field(default="css", pattern="^(css|xpath|text)$")
    attr: str | None = Field(default=None, max_length=64)
    adaptive: bool = True
    required: bool = False

    @field_validator("attr")
    @classmethod
    def _check_attr(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not ATTR_NAME_RE.match(cleaned):
            raise ValueError(f"Invalid HTML attribute name: {value!r}")
        return cleaned


class ProfileCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = ""
    target_url_pattern: str = ""
    selectors: list[SelectorSpec] = Field(default_factory=list)
    item_selector: str | None = Field(default=None, max_length=512)
    item_selector_type: str = Field(default="css", pattern="^(css|xpath)$")


class ProfilePatchRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    target_url_pattern: str | None = None
    selectors: list[SelectorSpec] | None = None
    item_selector: str | None = Field(default=None, max_length=512)
    item_selector_type: str | None = Field(default=None, pattern="^(css|xpath)$")


class LabTestRequest(BaseModel):
    job_id: str
    selectors: list[SelectorSpec]
    profile_key: str = "lab_preview"
    auto_save: bool = False
    item_selector: str | None = Field(default=None, max_length=512)
    item_selector_type: str = Field(default="css", pattern="^(css|xpath)$")

    @field_validator("profile_key")
    @classmethod
    def _check_profile_key(cls, value: str) -> str:
        return validate_profile_key(value)


def create_app(settings: Settings | None = None, start_background: bool = True) -> FastAPI:
    cfg = settings or Settings.from_env()
    cfg.ensure_dirs()

    store = SqliteJobStore(cfg.db_path)
    store.initialize()
    artifacts = FileArtifactStore(cfg.artifacts_dir)
    browser_client = HttpBrowserClient(
        base_url=cfg.browser_worker_url,
        worker_token=cfg.internal_worker_token,
        app_http_timeout_s=cfg.app_http_timeout_s,
        worker_hard_deadline_s=cfg.worker_hard_deadline_s,
    )
    proxy = SSRFEgressProxy(
        host=cfg.ssrf_proxy_host,
        port=cfg.ssrf_proxy_port,
        allow_private=cfg.allow_private_networks,
        idle_timeout_s=cfg.ssrf_pipe_idle_timeout_s,
        max_connections=cfg.ssrf_proxy_max_connections,
        max_conns_per_host=cfg.ssrf_proxy_max_conns_per_host,
        max_headers=cfg.ssrf_proxy_max_headers,
        max_header_bytes=cfg.ssrf_proxy_max_header_bytes,
        allowed_ports=cfg.ssrf_allowed_ports,
        proxy_token=cfg.ssrf_proxy_token,
    )
    adaptive_write_lock = asyncio.Lock()
    runner = JobRunner(
        settings=cfg,
        store=store,
        artifacts=artifacts,
        browser_client=browser_client,
        proxy_url=None,
        adaptive_write_lock=adaptive_write_lock,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_background:
            await proxy.start()
            if cfg.ssrf_proxy_token:
                encoded_token = quote(cfg.ssrf_proxy_token, safe="")
                runner.proxy_url = (
                    f"http://siftlab:{encoded_token}@127.0.0.1:{proxy.port}"
                )
            else:
                runner.proxy_url = f"http://127.0.0.1:{proxy.port}"
            await runner.start()
        try:
            yield
        finally:
            if start_background:
                await runner.stop()
                await proxy.stop()

    app = FastAPI(title="SiftLab", version=__version__, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    deny_networks = []
    for raw_cidr in cfg.internal_deny_cidrs:
        try:
            deny_networks.append(ipaddress.ip_network(raw_cidr, strict=False))
        except ValueError as exc:
            raise ValueError(
                f"Invalid SIFTLAB_INTERNAL_DENY_CIDRS entry: {raw_cidr!r}"
            ) from exc

    @app.middleware("http")
    async def internal_deny_middleware(request: Request, call_next: Any) -> Response:
        if deny_networks and request.client:
            try:
                peer = ipaddress.ip_address(request.client.host)
            except ValueError:
                peer = None
            if peer is not None and any(peer in network for network in deny_networks):
                return JSONResponse({"detail": "Forbidden"}, status_code=403)
        return await call_next(request)

    login_failures: dict[str, deque[float]] = defaultdict(deque)
    app.state.login_failures = login_failures
    api_key_touch_times: dict[str, float] = {}

    def _is_trusted_proxy(request: Request) -> bool:
        peer = request.client.host if request.client else ""
        if not peer:
            return False
        for entry in cfg.trusted_proxies:
            if entry == "*" or entry == peer:
                return True
            try:
                network = ipaddress.ip_network(entry, strict=False)
                address = ipaddress.ip_address(peer)
            except ValueError:
                continue
            if address in network:
                return True
        return False

    def _client_ip(request: Request) -> str:
        if _is_trusted_proxy(request):
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return forwarded.split(",", 1)[0].strip() or "unknown"
        return request.client.host if request.client else "unknown"

    def _is_https_request(request: Request) -> bool:
        if cfg.cookie_secure or request.url.scheme == "https":
            return True
        if not _is_trusted_proxy(request):
            return False
        proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        return proto == "https"

    def _check_csrf_origin(request: Request) -> None:
        if request.method.upper() not in UNSAFE_HTTP_METHODS:
            return
        forwarded_host = (
            request.headers.get("x-forwarded-host", "")
            if _is_trusted_proxy(request)
            else ""
        )
        host = (forwarded_host or request.headers.get("host") or "").split(",", 1)[0].strip().lower()
        if not host:
            raise HTTPException(status_code=403, detail=CROSS_ORIGIN_ERROR)
        expected_scheme = "https" if _is_https_request(request) else "http"
        sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
            raise HTTPException(status_code=403, detail=CROSS_ORIGIN_ERROR)
        evidence = bool(sec_fetch_site)
        origin = request.headers.get("origin")
        if origin:
            parsed_origin = urlsplit(origin)
            if (
                parsed_origin.scheme.lower() != expected_scheme
                or parsed_origin.netloc.lower() != host
            ):
                raise HTTPException(status_code=403, detail=CROSS_ORIGIN_ERROR)
            evidence = True
        referer = request.headers.get("referer")
        if referer:
            parsed_referer = urlsplit(referer)
            if (
                parsed_referer.scheme.lower() != expected_scheme
                or parsed_referer.netloc.lower() != host
            ):
                raise HTTPException(status_code=403, detail=CROSS_ORIGIN_ERROR)
            evidence = True
        if not evidence:
            raise HTTPException(status_code=403, detail=CROSS_ORIGIN_ERROR)

    async def is_admin(request: Request) -> bool:
        parsed = extract_session_jti(request.cookies.get(SESSION_COOKIE), cfg.session_secret)
        if parsed is None:
            return False
        jti, _expires = parsed
        return not await asyncio.to_thread(store.is_session_jti_revoked, jti)

    async def require_admin_ui(request: Request) -> None:
        if not await is_admin(request):
            raise HTTPException(status_code=401, detail="Admin session required")
        _check_csrf_origin(request)

    async def require_auth(
        request: Request,
        required_scope: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if await is_admin(request):
            _check_csrf_origin(request)
            return {"role": "admin", "scopes": list(VALID_SCOPES)}
        if authorization and authorization.lower().startswith("bearer "):
            raw_key = authorization.split(" ", 1)[1].strip()
            rec = (
                await asyncio.to_thread(store.lookup_api_key, hash_api_key(raw_key))
                if raw_key
                else None
            )
            if rec is None:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or revoked API key",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if not has_scope(rec["scopes"], required_scope):
                raise HTTPException(status_code=403, detail=f"Missing required scope: {required_scope}")
            now = time.monotonic()
            last_touch = api_key_touch_times.get(rec["id"])
            if last_touch is None or now - last_touch >= API_KEY_TOUCH_INTERVAL_S:
                api_key_touch_times[rec["id"]] = now
                await asyncio.to_thread(store.touch_api_key, rec["id"])
            return {"role": "api_key", "id": rec["id"], "scopes": rec["scopes"]}
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    def scope_dep(scope: str):
        async def _dep(
            request: Request,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            return await require_auth(request, scope, authorization)

        return _dep

    # --- Health ---
    @app.get("/health")
    async def health() -> dict[str, Any]:
        bw = await browser_client.health()
        return {
            "status": "ok",
            "version": __version__,
            "browser_worker": bw.get("status", "unavailable"),
            "browser_worker_detail": bw,
            "allow_private_networks": cfg.allow_private_networks,
        }

    # --- Auth Web Routes ---
    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request) -> Response:
        if await is_admin(request):
            return RedirectResponse("/", status_code=303)
        return templates.TemplateResponse(request, "login.html", {"error": None})

    @app.post("/login", response_class=HTMLResponse)
    async def login_submit(request: Request, password: str = Form(...)) -> Response:
        client_ip = _client_ip(request)
        now = time.monotonic()
        attempts = login_failures.get(client_ip)
        if attempts is None:
            attempts = deque()
        else:
            while attempts and now - attempts[0] > LOGIN_RATE_LIMIT_WINDOW_S:
                attempts.popleft()
        if len(attempts) >= LOGIN_RATE_LIMIT_MAX_FAILURES:
            return templates.TemplateResponse(
                request,
                "login.html",
                {"error": "Too many failed login attempts. Try again later."},
                status_code=429,
            )
        if not hmac.compare_digest(password, cfg.admin_password):
            for ip, entries in list(login_failures.items()):
                if not entries or now - entries[-1] > LOGIN_RATE_LIMIT_WINDOW_S:
                    login_failures.pop(ip, None)
            if client_ip not in login_failures:
                if len(login_failures) >= LOGIN_RATE_LIMIT_MAX_BUCKETS:
                    oldest = next(iter(login_failures), None)
                    if oldest is not None:
                        login_failures.pop(oldest, None)
                login_failures[client_ip] = attempts
            attempts.append(now)
            return templates.TemplateResponse(request, "login.html", {"error": "Invalid password"}, status_code=401)
        login_failures.pop(client_ip, None)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(
            SESSION_COOKIE,
            create_session_token(cfg.session_secret),
            httponly=True,
            secure=_is_https_request(request),
            samesite="lax",
            max_age=86400 * 7,
        )
        return resp

    @app.post("/logout")
    async def logout(request: Request) -> RedirectResponse:
        if await is_admin(request):
            _check_csrf_origin(request)
            token_jti = extract_session_jti(request.cookies.get(SESSION_COOKIE), cfg.session_secret)
            if token_jti is not None:
                jti, expires = token_jti
                await asyncio.to_thread(store.revoke_session_jti, jti, expires)
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    async def _resolve_profile(
        url: str, requested_profile_id: str | None
    ) -> tuple[str | None, dict[str, Any] | None]:
        if not requested_profile_id:
            return None, None
        if requested_profile_id == AUTO_PROFILE_ID:
            profiles = await asyncio.to_thread(store.list_profiles)
            matched = match_profile_by_url(url, profiles)
            if matched is None:
                return None, None
            return str(matched["id"]), matched
        profile = await asyncio.to_thread(store.get_profile, requested_profile_id)
        if profile is None:
            raise HTTPException(status_code=404, detail=PROFILE_NOT_FOUND_ERROR)
        return requested_profile_id, profile

    async def _enforce_key_queue_cap(key_id: str | None) -> None:
        """Best-effort per-key queued-job cap shared by job and watch-check routes.

        A quota, not a concurrency-guaranteed flood shield: the count-then-insert
        window matches the batch endpoint's existing semantics.
        """
        if key_id is None:
            return
        active = await asyncio.to_thread(store.count_active_jobs_for_key, key_id)
        if active >= cfg.max_queued_jobs_per_key:
            raise HTTPException(status_code=429, detail=PER_KEY_QUEUE_LIMIT_ERROR)

    # --- REST API v1 ---
    @app.post("/api/v1/jobs", status_code=201)
    async def api_create_job(
        body: JobCreateRequest,
        auth: dict[str, Any] = Depends(scope_dep("jobs:write")),
    ) -> Any:
        if not await asyncio.to_thread(artifacts.has_free_space, cfg.min_free_disk_bytes):
            raise HTTPException(status_code=507, detail=DISK_LOW_ERROR)
        resolved_profile_id, profile = await _resolve_profile(body.url, body.profile_id)
        key_id = auth["id"] if auth["role"] == "api_key" else None
        try:
            await async_validate_and_pin_host(
                body.url,
                allow_private=cfg.allow_private_networks,
                allowed_ports=cfg.ssrf_allowed_ports,
            )
        except SSRFBlockedError as exc:
            raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc
        if body.max_age_s and body.max_age_s > 0:
            cached = await asyncio.to_thread(
                store.find_fresh_completed_job,
                url=body.url,
                mode=body.mode,
                profile_id=resolved_profile_id,
                wait_for_selector=body.wait_for_selector,
                max_age_s=body.max_age_s,
                created_by_key_id=key_id,
                profile_updated_at=profile.get("updated_at") if profile else None,
            )
            if cached is not None:
                return JSONResponse(
                    status_code=200,
                    content={**cached, "cache_hit": True},
                    headers={"X-SiftLab-Cache": "hit"},
                )
        await _enforce_key_queue_cap(key_id)
        return await asyncio.to_thread(
            store.create_job,
            url=body.url,
            mode=body.mode,
            profile_id=resolved_profile_id,
            wait_for_selector=body.wait_for_selector,
            created_by_key_id=key_id,
        )

    @app.post("/api/v1/jobs/batch", status_code=201)
    async def api_create_batch_jobs(
        body: JobBatchCreateRequest,
        auth: dict[str, Any] = Depends(scope_dep("jobs:write")),
    ) -> dict[str, Any]:
        if not await asyncio.to_thread(artifacts.has_free_space, cfg.min_free_disk_bytes):
            raise HTTPException(status_code=507, detail=DISK_LOW_ERROR)
        key_id = auth["id"] if auth["role"] == "api_key" else None
        # Validate every URL and profile before any cache lookup or insert.
        resolved_targets: list[tuple[str, str | None, dict[str, Any] | None]] = []
        for raw_url in body.urls:
            url = raw_url.strip()
            if not url:
                raise HTTPException(status_code=400, detail="Batch URL must not be empty")
            try:
                await async_validate_and_pin_host(
                    url,
                    allow_private=cfg.allow_private_networks,
                    allowed_ports=cfg.ssrf_allowed_ports,
                )
            except SSRFBlockedError as exc:
                raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc
            resolved_pid, profile = await _resolve_profile(url, body.profile_id)
            resolved_targets.append((url, resolved_pid, profile))
        parent_job_id = f"batch_{uuid.uuid4().hex[:16]}"
        created: list[dict[str, Any] | None] = [None] * len(resolved_targets)
        to_create: list[tuple[int, dict[str, Any]]] = []
        for idx, (url, resolved_pid, profile) in enumerate(resolved_targets):
            if body.max_age_s and body.max_age_s > 0:
                cached = await asyncio.to_thread(
                    store.find_fresh_completed_job,
                    url=url,
                    mode=body.mode,
                    profile_id=resolved_pid,
                    wait_for_selector=body.wait_for_selector,
                    max_age_s=body.max_age_s,
                    created_by_key_id=key_id,
                    profile_updated_at=profile.get("updated_at") if profile else None,
                )
                if cached is not None:
                    created[idx] = {**cached, "cache_hit": True}
                    continue
            to_create.append(
                (
                    idx,
                    {
                        "url": url,
                        "mode": body.mode,
                        "profile_id": resolved_pid,
                        "wait_for_selector": body.wait_for_selector,
                        "created_by_key_id": key_id,
                        "parent_job_id": parent_job_id,
                    },
                )
            )
        if key_id is not None:
            active = await asyncio.to_thread(store.count_active_jobs_for_key, key_id)
            if active + len(to_create) > cfg.max_queued_jobs_per_key:
                raise HTTPException(
                    status_code=429,
                    detail=PER_KEY_QUEUE_LIMIT_ERROR,
                )
        if to_create:
            inserted = await asyncio.to_thread(
                store.create_jobs_batch, [spec for _, spec in to_create]
            )
            for (pos, _), job in zip(to_create, inserted, strict=True):
                created[pos] = job
        jobs = [job for job in created if job is not None]
        return {
            "parent_job_id": parent_job_id,
            "count": len(jobs),
            "jobs": jobs,
        }

    @app.get("/api/v1/jobs", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_list_jobs(
        limit: int = 50,
        status: str | None = None,
        search: str | None = None,
        offset: int = 0,
        parent_job_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if limit < 1:
            raise HTTPException(status_code=400, detail="limit must be positive")
        if offset < 0:
            raise HTTPException(status_code=400, detail="offset must be non-negative")
        kwargs: dict[str, Any] = {"limit": min(limit, 200), "status": status}
        if search is not None:
            kwargs["search"] = search
        if offset:
            kwargs["offset"] = offset
        if parent_job_id is not None:
            kwargs["parent_job_id"] = parent_job_id
        return await asyncio.to_thread(store.list_jobs, **kwargs)

    @app.get("/api/v1/stats", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_stats() -> dict[str, Any]:
        telemetry = await asyncio.to_thread(store.gate_telemetry)
        disk = await asyncio.to_thread(artifacts.disk_usage)
        return {
            **telemetry,
            "disk": disk,
            "disk_low": disk["free_bytes"] < cfg.min_free_disk_bytes,
            "ssrf_proxy": proxy.stats(),
        }

    @app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_get_job(job_id: str) -> dict[str, Any]:
        job = await asyncio.to_thread(store.get_job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        attempts, fields, items = await asyncio.gather(
            asyncio.to_thread(store.get_attempts, job_id),
            asyncio.to_thread(store.get_extraction_results, job_id),
            asyncio.to_thread(store.get_extraction_records, job_id),
        )
        job["attempts"] = attempts
        job["fields"] = fields
        job["items"] = items
        return job

    @app.post("/api/v1/jobs/{job_id}/cancel", dependencies=[Depends(scope_dep("jobs:write"))])
    async def api_cancel_job(job_id: str) -> dict[str, Any]:
        ok = await asyncio.to_thread(store.request_cancel, job_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Job not found or already finished")
        await browser_client.cancel(job_id)
        return {"cancelled": True, "job_id": job_id}

    @app.get("/api/v1/jobs/{job_id}/artifacts/{artifact_name}", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_get_artifact(
        job_id: str,
        artifact_name: str,
        max_bytes: int | None = None,
        offset: int = 0,
    ) -> Response:
        if offset < 0 or (max_bytes is not None and max_bytes < 0):
            raise HTTPException(status_code=400, detail="offset and max_bytes must be non-negative")
        mapping = {
            "html": ("raw.html", "text/plain; charset=utf-8"),
            "markdown": ("content.md", "text/markdown; charset=utf-8"),
            "json": ("result.json", "application/json; charset=utf-8"),
            "csv": ("result.csv", "text/csv; charset=utf-8"),
        }
        if artifact_name not in mapping:
            raise HTTPException(status_code=404, detail="Unknown artifact type")
        filename, media_type = mapping[artifact_name]
        try:
            sliced = await asyncio.to_thread(
                artifacts.read_slice, job_id, filename, offset, max_bytes
            )
        except ValueError:
            raise HTTPException(status_code=404, detail="Artifact not found") from None
        if sliced is None:
            raise HTTPException(status_code=404, detail="Artifact not found")
        chunk, total_bytes, truncated = sliced
        resp = PlainTextResponse(
            content=chunk.decode("utf-8", errors="replace"),
            media_type=media_type,
        )
        resp.headers["X-SiftLab-Truncated"] = "true" if truncated else "false"
        resp.headers["X-SiftLab-Total-Bytes"] = str(total_bytes)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        if artifact_name == "html":
            resp.headers["Content-Disposition"] = 'attachment; filename="raw.html"'
            resp.headers["Content-Security-Policy"] = "sandbox"
        return resp

    @app.post("/api/v1/lab/test")
    async def api_lab_test(
        body: LabTestRequest,
        auth: dict[str, Any] = Depends(scope_dep("jobs:write")),
    ) -> dict[str, Any]:
        if (
            body.auto_save
            and auth["role"] == "api_key"
            and not has_scope(auth["scopes"], "profiles:write")
        ):
            raise HTTPException(
                status_code=403,
                detail="Missing required scope: profiles:write",
            )
        try:
            html = await asyncio.to_thread(artifacts.read_text, body.job_id, "raw.html")
        except ValueError:
            html = None
        if html is None:
            raise HTTPException(status_code=404, detail="Snapshot raw.html not found for job")
        try:
            records, fp_updates = await asyncio.to_thread(
                extract_records_with_updates,
                html=html,
                selectors=[s.model_dump(exclude_none=True) for s in body.selectors],
                item_selector=body.item_selector,
                item_selector_type=body.item_selector_type,
                max_items=cfg.max_extract_items,
                profile_key=body.profile_key,
                adaptive_dir=cfg.adaptive_dir,
                auto_save=body.auto_save,
            )
        except InvalidSelectorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        metadata = await asyncio.to_thread(extract_embedded_metadata, html)
        if body.auto_save and fp_updates:
            async with adaptive_write_lock:
                await asyncio.to_thread(
                    merge_and_save_fingerprints,
                    cfg.adaptive_dir,
                    body.profile_key,
                    fp_updates,
                )
        items = [{"row_index": idx, "fields": rec} for idx, rec in enumerate(records)]
        return {
            "job_id": body.job_id,
            "fields": records[0] if records else {},
            "items": items,
            "item_count": len(items),
            "item_selector": body.item_selector,
            "metadata": metadata,
        }

    @app.get("/api/v1/profiles", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_list_profiles() -> list[dict[str, Any]]:
        return await asyncio.to_thread(store.list_profiles)

    @app.get("/api/v1/profiles/{profile_id}", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_get_profile(profile_id: str) -> dict[str, Any]:
        profile = await asyncio.to_thread(store.get_profile, profile_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="Profile not found")
        return profile

    @app.post("/api/v1/profiles", status_code=201, dependencies=[Depends(scope_dep("profiles:write"))])
    async def api_create_profile(body: ProfileCreateRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                store.create_profile,
                name=body.name,
                description=body.description,
                target_url_pattern=body.target_url_pattern,
                selectors=[s.model_dump(exclude_none=True) for s in body.selectors],
                item_selector=body.item_selector,
                item_selector_type=body.item_selector_type,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.patch("/api/v1/profiles/{profile_id}", dependencies=[Depends(scope_dep("profiles:write"))])
    async def api_patch_profile(profile_id: str, body: ProfilePatchRequest) -> dict[str, Any]:
        existing = await asyncio.to_thread(store.get_profile, profile_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Profile not found")
        updates = body.model_dump(exclude_unset=True)
        for non_nullable in (
            "name",
            "description",
            "target_url_pattern",
            "selectors",
            "item_selector_type",
        ):
            if non_nullable in updates and updates[non_nullable] is None:
                raise HTTPException(
                    status_code=422, detail=f"{non_nullable} cannot be null"
                )

        name = updates.get("name", existing["name"])
        description = updates.get("description", existing["description"])
        target_url_pattern = updates.get(
            "target_url_pattern", existing["target_url_pattern"]
        )
        selectors = (
            [s.model_dump(exclude_none=True) for s in body.selectors]
            if body.selectors is not None
            else existing["selectors"]
        )
        item_selector = updates.get("item_selector", existing.get("item_selector"))
        item_selector_type = updates.get(
            "item_selector_type", existing.get("item_selector_type") or "css"
        )

        try:
            updated = await asyncio.to_thread(
                store.update_profile,
                profile_id=profile_id,
                name=name,
                description=description,
                target_url_pattern=target_url_pattern,
                selectors=selectors,
                item_selector=item_selector,
                item_selector_type=item_selector_type,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="Profile not found")
        return updated

    @app.delete("/api/v1/profiles/{profile_id}", dependencies=[Depends(scope_dep("profiles:write"))])
    async def api_delete_profile(profile_id: str) -> dict[str, Any]:
        if not await asyncio.to_thread(store.delete_profile, profile_id):
            raise HTTPException(status_code=404, detail="Profile not found")
        async with adaptive_write_lock:
            await asyncio.to_thread(delete_fingerprints, cfg.adaptive_dir, profile_id)
        return {"deleted": True, "id": profile_id}

    # --- Admin-only API Keys ---
    @app.post("/api/v1/keys", status_code=201, dependencies=[Depends(require_admin_ui)])
    async def api_create_key(name: str = Form(...), scopes: list[str] = Form(default=["jobs:read"])) -> dict[str, Any]:
        clean_scopes = [s for s in scopes if s in VALID_SCOPES]
        if not clean_scopes:
            raise HTTPException(status_code=400, detail="Select at least one valid scope")
        raw, prefix, key_hash = generate_api_key()
        rec = await asyncio.to_thread(
            store.create_api_key,
            name=name,
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=clean_scopes,
        )
        return {**rec, "raw_key": raw}

    @app.delete("/api/v1/keys/{key_id}", dependencies=[Depends(require_admin_ui)])
    async def api_revoke_key(key_id: str) -> dict[str, Any]:
        if not await asyncio.to_thread(store.revoke_api_key, key_id):
            raise HTTPException(status_code=404, detail="Key not found")
        return {"revoked": True, "id": key_id}

    # --- Pull-Only Watches & Structured Diffing ---
    @app.get("/api/v1/watches", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_list_watches() -> list[dict[str, Any]]:
        return await asyncio.to_thread(store.list_watches)

    @app.post("/api/v1/watches", status_code=201, dependencies=[Depends(scope_dep("profiles:write"))])
    async def api_create_watch(body: WatchCreateRequest) -> dict[str, Any]:
        resolved_profile_id, _ = await _resolve_profile(body.url, body.profile_id)
        try:
            await async_validate_and_pin_host(
                body.url,
                allow_private=cfg.allow_private_networks,
                allowed_ports=cfg.ssrf_allowed_ports,
            )
        except SSRFBlockedError as exc:
            raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc
        return await asyncio.to_thread(
            store.create_watch,
            name=body.name,
            url=body.url,
            mode=body.mode,
            profile_id=resolved_profile_id,
            wait_for_selector=body.wait_for_selector,
        )

    @app.delete("/api/v1/watches/{watch_id}", dependencies=[Depends(scope_dep("profiles:write"))])
    async def api_delete_watch(watch_id: str) -> dict[str, Any]:
        if not await asyncio.to_thread(store.delete_watch, watch_id):
            raise HTTPException(status_code=404, detail="Watch not found")
        return {"deleted": True, "id": watch_id}

    @app.post("/api/v1/watches/{watch_id}/check", status_code=201)
    async def api_check_watch(
        watch_id: str,
        auth: dict[str, Any] = Depends(scope_dep("jobs:write")),
    ) -> dict[str, Any]:
        watch = await asyncio.to_thread(store.get_watch, watch_id)
        if not watch:
            raise HTTPException(status_code=404, detail="Watch not found")
        if not await asyncio.to_thread(artifacts.has_free_space, cfg.min_free_disk_bytes):
            raise HTTPException(status_code=507, detail=DISK_LOW_ERROR)
        try:
            await async_validate_and_pin_host(
                watch["url"],
                allow_private=cfg.allow_private_networks,
                allowed_ports=cfg.ssrf_allowed_ports,
            )
        except SSRFBlockedError as exc:
            raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc
        key_id = auth["id"] if auth["role"] == "api_key" else None
        # Same best-effort per-key cap as POST /api/v1/jobs: watch checks must
        # not offer an uncapped route into the queue.
        await _enforce_key_queue_cap(key_id)
        job = await asyncio.to_thread(
            store.create_job,
            url=watch["url"],
            mode=watch["mode"],
            profile_id=watch["profile_id"],
            wait_for_selector=watch["wait_for_selector"],
            created_by_key_id=key_id,
            watch_id=watch_id,
        )
        return {"watch_id": watch_id, "job": job}

    @app.post("/api/v1/watches/{watch_id}/diff", dependencies=[Depends(scope_dep("jobs:write"))])
    async def api_diff_watch(watch_id: str, body: WatchDiffRequest) -> dict[str, Any]:
        watch = await asyncio.to_thread(store.get_watch, watch_id)
        if not watch:
            raise HTTPException(status_code=404, detail="Watch not found")
        curr_job = await asyncio.to_thread(store.get_job, body.current_job_id)
        if not curr_job or curr_job["status"] != "completed":
            raise HTTPException(status_code=400, detail="current_job_id must be a completed job")
        prev_job_id = watch.get("last_job_id")
        if not prev_job_id:
            updated = await asyncio.to_thread(
                store.update_watch_jobs, watch_id, curr_job["id"], curr_job["id"]
            )
            return {"changed": False, "baseline_set": True, "diff": [], "watch": updated}
        prev_fields, curr_fields = await asyncio.gather(
            asyncio.to_thread(store.get_extraction_results, prev_job_id),
            asyncio.to_thread(store.get_extraction_results, curr_job["id"]),
        )
        diff = compute_extraction_diff(prev_fields, curr_fields)
        change = None
        if diff:
            change = await asyncio.to_thread(
                store.record_watch_change, watch_id, prev_job_id, curr_job["id"], diff
            )
        updated = await asyncio.to_thread(store.update_watch_jobs, watch_id, curr_job["id"])
        return {"changed": bool(diff), "diff": diff, "change": change, "watch": updated}

    @app.get("/api/v1/changes", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_list_changes(limit: int = 50, watch_id: str | None = None) -> list[dict[str, Any]]:
        if limit < 1:
            raise HTTPException(status_code=400, detail="limit must be positive")
        return await asyncio.to_thread(
            store.list_watch_changes, limit=min(limit, 200), watch_id=watch_id
        )

    @app.get("/api/v1/changes/feed.atom", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_changes_atom(limit: int = 50) -> Response:
        changes = await asyncio.to_thread(store.list_watch_changes, limit=min(max(limit, 1), 100))
        updated = html_lib.escape(changes[0]["created_at"]) if changes else "1970-01-01T00:00:00+00:00"
        entries: list[str] = []
        for ch in changes:
            title = html_lib.escape(f"{ch['watch_name']} ({len(ch['diff'])} field change(s))")
            link = html_lib.escape(f"/jobs/{ch['current_job_id']}")
            summary = html_lib.escape(json.dumps(ch["diff"]))
            entries.append(
                f"  <entry><id>urn:siftlab:change:{ch['id']}</id>"
                f"<title>{title}</title><updated>{html_lib.escape(ch['created_at'])}</updated>"
                f"<link href=\"{link}\"/><summary>{summary}</summary></entry>"
            )
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<feed xmlns="http://www.w3.org/2005/Atom">\n'
            '  <id>urn:siftlab:changes</id>\n'
            '  <title>SiftLab Watch Changes</title>\n'
            f'  <updated>{updated}</updated>\n'
            + "\n".join(entries)
            + "\n</feed>\n"
        )
        return Response(content=xml, media_type="application/atom+xml; charset=utf-8")

    # --- Dark-Slate HTMX Web UI ---
    def ui_submission_error(exc: SSRFBlockedError) -> str:
        """Frame an SSRF rejection for the UI without mislabeling resolution failures.

        A typo'd or unreachable domain is not a security block; genuine policy
        rejections keep the Blocked framing. The API keeps its own wording
        (``SSRF blocked: ...``), which the release smoke test asserts.
        """
        detail = str(exc)
        if detail.startswith(RESOLUTION_PREFIXES):
            return (
                "Couldn't resolve the domain name - check the URL for typos. "
                f"Technical detail: {detail}"
            )
        return f"Blocked: {detail}"

    async def render_jobs_page(
        request: Request,
        *,
        status: str = "",
        search: str = "",
        page: int = 1,
        error: str | None = None,
        error_status: int = 200,
    ) -> Response:
        """Render the jobs list, optionally carrying an inline error message."""
        safe_page = max(1, page)
        offset = (safe_page - 1) * JOBS_PAGE_SIZE
        status_filter = status.strip() or None
        search_filter = search.strip() or None
        bw = await browser_client.health()
        stats, jobs, total_jobs, profiles = await asyncio.gather(
            asyncio.to_thread(store.job_stats),
            asyncio.to_thread(
                store.list_jobs,
                limit=JOBS_PAGE_SIZE,
                status=status_filter,
                search=search_filter,
                offset=offset,
            ),
            asyncio.to_thread(
                store.count_jobs, status=status_filter, search=search_filter
            ),
            asyncio.to_thread(store.list_profiles),
        )
        total_pages = max(1, (total_jobs + JOBS_PAGE_SIZE - 1) // JOBS_PAGE_SIZE)
        return templates.TemplateResponse(
            request,
            "jobs.html",
            {
                "active_nav": "jobs",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "stats": stats,
                "jobs": jobs,
                "profiles": profiles,
                "filter_status": status.strip(),
                "filter_search": search.strip(),
                "page": safe_page,
                "total_pages": total_pages,
                "total_jobs": total_jobs,
                "error": error,
            },
            status_code=error_status,
        )

    @app.get("/", response_class=HTMLResponse)
    @app.get("/jobs", response_class=HTMLResponse)
    async def ui_jobs(
        request: Request,
        status: str = "",
        search: str = "",
        page: int = 1,
    ) -> Response:
        if not await is_admin(request):
            return RedirectResponse("/login", status_code=303)
        return await render_jobs_page(request, status=status, search=search, page=page)

    @app.post("/ui/jobs", response_class=HTMLResponse)
    async def ui_create_job(
        request: Request,
        url: str = Form(...),
        mode: str = Form("auto"),
        profile_id: str = Form(""),
        wait_for_selector: str = Form(""),
    ) -> Response:
        if not await is_admin(request):
            return RedirectResponse("/login", status_code=303)
        _check_csrf_origin(request)
        if mode not in VALID_MODES:
            return await render_jobs_page(
                request, error="Invalid fetch mode.", error_status=400
            )
        resolved_profile_id: str | None = None
        if profile_id == AUTO_PROFILE_ID:
            profiles = await asyncio.to_thread(store.list_profiles)
            matched = match_profile_by_url(url, profiles)
            resolved_profile_id = str(matched["id"]) if matched else None
        elif profile_id:
            if await asyncio.to_thread(store.get_profile, profile_id) is None:
                return await render_jobs_page(
                    request, error=PROFILE_NOT_FOUND_ERROR, error_status=404
                )
            resolved_profile_id = profile_id
        if not await asyncio.to_thread(artifacts.has_free_space, cfg.min_free_disk_bytes):
            return await render_jobs_page(
                request, error=DISK_LOW_ERROR, error_status=507
            )
        try:
            await async_validate_and_pin_host(
                url,
                allow_private=cfg.allow_private_networks,
                allowed_ports=cfg.ssrf_allowed_ports,
            )
        except SSRFBlockedError as exc:
            # Jinja escapes the message when rendering the error region.
            return await render_jobs_page(
                request,
                error=ui_submission_error(exc),
                error_status=400,
            )
        job = await asyncio.to_thread(
            store.create_job,
            url=url,
            mode=mode,
            profile_id=resolved_profile_id,
            wait_for_selector=wait_for_selector.strip() or None,
        )
        return RedirectResponse(f"/jobs/{job['id']}", status_code=303)

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    async def ui_job_detail(request: Request, job_id: str) -> Response:
        if not await is_admin(request):
            return RedirectResponse("/login", status_code=303)
        job = await asyncio.to_thread(store.get_job, job_id)
        if not job:
            bw_health = await browser_client.health()
            return templates.TemplateResponse(
                request,
                "job_missing.html",
                {
                    "active_nav": "jobs",
                    "version": __version__,
                    "bw_status": bw_health.get("status", "unavailable"),
                    "job_id": job_id,
                    "retention_days": cfg.artifact_retention_days,
                },
                status_code=404,
            )
        bw = await browser_client.health()
        markdown, json_text, csv_text, raw_slice, attempts, fields, items = (
            await asyncio.gather(
                asyncio.to_thread(artifacts.read_text, job_id, "content.md"),
                asyncio.to_thread(artifacts.read_text, job_id, "result.json"),
                asyncio.to_thread(artifacts.read_text, job_id, "result.csv"),
                asyncio.to_thread(artifacts.read_slice, job_id, "raw.html", 0, 20000),
                asyncio.to_thread(store.get_attempts, job_id),
                asyncio.to_thread(store.get_extraction_results, job_id),
                asyncio.to_thread(store.get_extraction_records, job_id),
            )
        )
        raw_html_slice = cast(tuple[bytes, int, bool] | None, raw_slice)
        raw_html = raw_html_slice[0].decode("utf-8", errors="replace") if raw_html_slice else ""
        json_text_str = cast(str | None, json_text)
        error_summary = str(job.get("error_summary") or "")
        artifacts_pruned = bool(
            job.get("status") == "completed"
            and not (markdown or json_text_str or csv_text or raw_html)
        )
        metadata: dict[str, Any] | None = None
        if json_text_str:
            try:
                parsed_json = json.loads(json_text_str)
                if isinstance(parsed_json, dict) and isinstance(parsed_json.get("metadata"), dict):
                    metadata = parsed_json["metadata"]
            except ValueError:
                metadata = None
        return templates.TemplateResponse(
            request,
            "job_detail.html",
            {
                "active_nav": "jobs",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "job": job,
                "attempts": attempts,
                "fields": fields,
                "items": items,
                "metadata": metadata,
                "markdown": markdown or "",
                "json_text": json_text_str or "",
                "csv_text": csv_text or "",
                "raw_html": raw_html,
                "artifacts_pruned": artifacts_pruned,
                "retention_days": cfg.artifact_retention_days,
                "error_summary": error_summary,
                "error_plain": plain_error_summary(error_summary),
            },
        )

    @app.get("/lab", response_class=HTMLResponse)
    async def ui_lab(request: Request, job_id: str = "") -> Response:
        if not await is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw = await browser_client.health()
        jobs, profiles = await asyncio.gather(
            asyncio.to_thread(store.list_jobs, limit=LAB_JOB_PICKER_LIMIT),
            asyncio.to_thread(store.list_profiles),
        )
        selected_job = (
            await asyncio.to_thread(store.get_job, job_id)
            if job_id
            else (jobs[0] if jobs else None)
        )
        if selected_job is not None and all(j["id"] != selected_job["id"] for j in jobs):
            jobs = [selected_job, *jobs]
        return templates.TemplateResponse(
            request,
            "lab.html",
            {
                "active_nav": "lab",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "jobs": jobs,
                "selected_job": selected_job,
                "profiles": profiles,
                "starter_patterns": list(STARTER_PATTERNS),
            },
        )

    @app.get("/changes", response_class=HTMLResponse)
    async def ui_changes(request: Request) -> Response:
        if not await is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw = await browser_client.health()
        watches, changes, profiles = await asyncio.gather(
            asyncio.to_thread(store.list_watches),
            asyncio.to_thread(store.list_watch_changes, limit=50),
            asyncio.to_thread(store.list_profiles),
        )
        referenced = {
            str(w[key])
            for w in watches
            for key in ("baseline_job_id", "last_job_id")
            if w.get(key)
        }
        existing_job_ids: set[str] = set()
        if referenced:
            rows = await asyncio.gather(
                *(asyncio.to_thread(store.get_job, jid) for jid in referenced)
            )
            existing_job_ids = {
                jid for jid, row in zip(referenced, rows) if row is not None
            }
        return templates.TemplateResponse(
            request,
            "changes.html",
            {
                "active_nav": "changes",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "watches": watches,
                "changes": changes,
                "profiles": profiles,
                "existing_job_ids": existing_job_ids,
            },
        )

    @app.get("/profiles", response_class=HTMLResponse)
    async def ui_profiles(request: Request) -> Response:
        if not await is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw = await browser_client.health()
        profiles = await asyncio.to_thread(store.list_profiles)
        return templates.TemplateResponse(
            request,
            "profiles.html",
            {
                "active_nav": "profiles",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "profiles": profiles,
            },
        )

    @app.get("/settings", response_class=HTMLResponse)
    async def ui_settings(request: Request) -> Response:
        if not await is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw, keys, disk = await asyncio.gather(
            browser_client.health(),
            asyncio.to_thread(store.list_api_keys),
            asyncio.to_thread(artifacts.disk_usage),
        )
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "active_nav": "settings",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "bw_detail": bw,
                "keys": keys,
                "allow_private": cfg.allow_private_networks,
                "retention_days": cfg.artifact_retention_days,
                "job_retention_days": cfg.job_retention_days,
                "trusted_proxies": cfg.trusted_proxies,
                "ssrf_proxy_token_configured": bool(cfg.ssrf_proxy_token),
                "ssrf_proxy": proxy.stats(),
                "disk": disk,
                "disk_low": disk["free_bytes"] < cfg.min_free_disk_bytes,
                "valid_scopes": sorted(VALID_SCOPES),
            },
        )

    return app
