"""SiftLab v0.1.0 FastAPI application (REST API + dark-slate HTMX Web UI)."""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import __version__
from app.artifacts import FileArtifactStore
from app.auth import (
    VALID_SCOPES,
    create_session_token,
    generate_api_key,
    has_scope,
    hash_api_key,
    verify_session_token,
)
from app.browser_client import HttpBrowserClient
from app.config import Settings
from app.parser import extract_fields
from app.runner import JobRunner
from app.ssrf_proxy import SSRFBlockedError, SSRFEgressProxy, async_validate_and_pin_host
from app.store import SqliteJobStore

TEMPLATES_DIR = Path(__file__).parent / "templates"
SESSION_COOKIE = "siftlab_session"


class JobCreateRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=4096)
    mode: str = Field(default="auto", pattern="^(auto|http|dynamic|stealth)$")
    profile_id: str | None = None
    wait_for_selector: str | None = None


class SelectorSpec(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    selector: str = Field(..., min_length=1, max_length=512)
    type: str = Field(default="css", pattern="^(css|xpath|text)$")
    adaptive: bool = True
    required: bool = False


class ProfileCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = ""
    target_url_pattern: str = ""
    selectors: list[SelectorSpec] = Field(default_factory=list)


class LabTestRequest(BaseModel):
    job_id: str
    selectors: list[SelectorSpec]
    profile_key: str = "lab_preview"
    auto_save: bool = False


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
    )
    runner = JobRunner(
        settings=cfg,
        store=store,
        artifacts=artifacts,
        browser_client=browser_client,
        proxy_url=None,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_background:
            await proxy.start()
            runner.proxy_url = f"http://127.0.0.1:{proxy.port}"
            await runner.start()
        try:
            yield
        finally:
            if start_background:
                await runner.stop()
                await proxy.stop()

    app = FastAPI(title="SiftLab", version=__version__, lifespan=lifespan)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    def is_admin(request: Request) -> bool:
        return verify_session_token(request.cookies.get(SESSION_COOKIE), cfg.session_secret)

    def require_admin_ui(request: Request) -> None:
        if not is_admin(request):
            raise HTTPException(status_code=401, detail="Admin session required")

    def require_auth(
        request: Request,
        required_scope: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if is_admin(request):
            return {"role": "admin", "scopes": list(VALID_SCOPES)}
        if authorization and authorization.lower().startswith("bearer "):
            raw_key = authorization.split(" ", 1)[1].strip()
            rec = store.lookup_api_key(hash_api_key(raw_key))
            if rec and has_scope(rec["scopes"], required_scope):
                store.touch_api_key(rec["id"])
                return {"role": "api_key", "id": rec["id"], "scopes": rec["scopes"]}
            raise HTTPException(status_code=403, detail=f"Missing required scope: {required_scope}")
        raise HTTPException(status_code=401, detail="Authentication required")

    def scope_dep(scope: str):
        def _dep(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any]:
            return require_auth(request, scope, authorization)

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
        if is_admin(request):
            return RedirectResponse("/", status_code=303)
        return templates.TemplateResponse(request, "login.html", {"error": None})

    @app.post("/login", response_class=HTMLResponse)
    async def login_submit(request: Request, password: str = Form(...)) -> Response:
        if not hmac.compare_digest(password, cfg.admin_password):
            return templates.TemplateResponse(request, "login.html", {"error": "Invalid password"}, status_code=401)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(
            SESSION_COOKIE,
            create_session_token(cfg.session_secret),
            httponly=True,
            samesite="lax",
            max_age=86400 * 7,
        )
        return resp

    @app.post("/logout")
    async def logout() -> RedirectResponse:
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    # --- REST API v1 ---
    @app.post("/api/v1/jobs", status_code=201, dependencies=[Depends(scope_dep("jobs:write"))])
    async def api_create_job(body: JobCreateRequest) -> dict[str, Any]:
        try:
            await async_validate_and_pin_host(body.url, allow_private=cfg.allow_private_networks)
        except SSRFBlockedError as exc:
            raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc
        return store.create_job(
            url=body.url,
            mode=body.mode,
            profile_id=body.profile_id,
            wait_for_selector=body.wait_for_selector,
        )

    @app.get("/api/v1/jobs", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_list_jobs(limit: int = 50, status: str | None = None) -> list[dict[str, Any]]:
        return store.list_jobs(limit=min(limit, 200), status=status)

    @app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_get_job(job_id: str) -> dict[str, Any]:
        job = store.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        job["attempts"] = store.get_attempts(job_id)
        job["fields"] = store.get_extraction_results(job_id)
        return job

    @app.post("/api/v1/jobs/{job_id}/cancel", dependencies=[Depends(scope_dep("jobs:write"))])
    async def api_cancel_job(job_id: str) -> dict[str, Any]:
        ok = store.request_cancel(job_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Job not found or already finished")
        await browser_client.cancel(job_id)
        return {"cancelled": True, "job_id": job_id}

    @app.get("/api/v1/jobs/{job_id}/artifacts/{artifact_name}", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_get_artifact(job_id: str, artifact_name: str) -> Response:
        mapping = {
            "html": ("raw.html", "text/html; charset=utf-8"),
            "markdown": ("content.md", "text/markdown; charset=utf-8"),
            "json": ("result.json", "application/json; charset=utf-8"),
            "csv": ("result.csv", "text/csv; charset=utf-8"),
        }
        if artifact_name not in mapping:
            raise HTTPException(status_code=404, detail="Unknown artifact type")
        filename, media_type = mapping[artifact_name]
        content = artifacts.read_text(job_id, filename)
        if content is None:
            raise HTTPException(status_code=404, detail="Artifact not found")
        return PlainTextResponse(content=content, media_type=media_type)

    @app.post("/api/v1/lab/test", dependencies=[Depends(scope_dep("jobs:write"))])
    async def api_lab_test(body: LabTestRequest) -> dict[str, Any]:
        html = artifacts.read_text(body.job_id, "raw.html")
        if html is None:
            raise HTTPException(status_code=404, detail="Snapshot raw.html not found for job")
        results = extract_fields(
            html=html,
            selectors=[s.model_dump() for s in body.selectors],
            profile_key=body.profile_key,
            adaptive_dir=cfg.adaptive_dir,
            auto_save=body.auto_save,
        )
        return {"job_id": body.job_id, "fields": results}

    @app.get("/api/v1/profiles", dependencies=[Depends(scope_dep("jobs:read"))])
    async def api_list_profiles() -> list[dict[str, Any]]:
        return store.list_profiles()

    @app.post("/api/v1/profiles", status_code=201, dependencies=[Depends(scope_dep("profiles:write"))])
    async def api_create_profile(body: ProfileCreateRequest) -> dict[str, Any]:
        try:
            return store.create_profile(
                name=body.name,
                description=body.description,
                target_url_pattern=body.target_url_pattern,
                selectors=[s.model_dump() for s in body.selectors],
            )
        except Exception as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.delete("/api/v1/profiles/{profile_id}", dependencies=[Depends(scope_dep("profiles:write"))])
    async def api_delete_profile(profile_id: str) -> dict[str, Any]:
        if not store.delete_profile(profile_id):
            raise HTTPException(status_code=404, detail="Profile not found")
        return {"deleted": True, "id": profile_id}

    # --- Admin-only API Keys ---
    @app.post("/api/v1/keys", status_code=201, dependencies=[Depends(require_admin_ui)])
    async def api_create_key(name: str = Form(...), scopes: list[str] = Form(default=["jobs:read"])) -> dict[str, Any]:
        clean_scopes = [s for s in scopes if s in VALID_SCOPES]
        if not clean_scopes:
            raise HTTPException(status_code=400, detail="Select at least one valid scope")
        raw, prefix, key_hash = generate_api_key()
        rec = store.create_api_key(name=name, key_prefix=prefix, key_hash=key_hash, scopes=clean_scopes)
        return {**rec, "raw_key": raw}

    @app.delete("/api/v1/keys/{key_id}", dependencies=[Depends(require_admin_ui)])
    async def api_revoke_key(key_id: str) -> dict[str, Any]:
        if not store.revoke_api_key(key_id):
            raise HTTPException(status_code=404, detail="Key not found")
        return {"revoked": True, "id": key_id}

    # --- Dark-Slate HTMX Web UI ---
    @app.get("/", response_class=HTMLResponse)
    @app.get("/jobs", response_class=HTMLResponse)
    async def ui_jobs(request: Request) -> Response:
        if not is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw = await browser_client.health()
        return templates.TemplateResponse(
            request,
            "jobs.html",
            {
                "active_nav": "jobs",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "stats": store.job_stats(),
                "jobs": store.list_jobs(limit=50),
                "profiles": store.list_profiles(),
            },
        )

    @app.post("/ui/jobs", response_class=HTMLResponse)
    async def ui_create_job(
        request: Request,
        url: str = Form(...),
        mode: str = Form("auto"),
        profile_id: str = Form(""),
    ) -> Response:
        if not is_admin(request):
            return RedirectResponse("/login", status_code=303)
        try:
            await async_validate_and_pin_host(url, allow_private=cfg.allow_private_networks)
        except SSRFBlockedError as exc:
            return HTMLResponse(f"<div class='text-rose-400 text-sm p-2'>Blocked: {exc}</div>", status_code=400)
        job = store.create_job(url=url, mode=mode, profile_id=profile_id or None)
        return RedirectResponse(f"/jobs/{job['id']}", status_code=303)

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    async def ui_job_detail(request: Request, job_id: str) -> Response:
        if not is_admin(request):
            return RedirectResponse("/login", status_code=303)
        job = store.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        bw = await browser_client.health()
        return templates.TemplateResponse(
            request,
            "job_detail.html",
            {
                "active_nav": "jobs",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "job": job,
                "attempts": store.get_attempts(job_id),
                "fields": store.get_extraction_results(job_id),
                "markdown": artifacts.read_text(job_id, "content.md") or "",
                "json_text": artifacts.read_text(job_id, "result.json") or "",
                "csv_text": artifacts.read_text(job_id, "result.csv") or "",
                "raw_html": (artifacts.read_text(job_id, "raw.html") or "")[:20000],
            },
        )

    @app.get("/lab", response_class=HTMLResponse)
    async def ui_lab(request: Request, job_id: str = "") -> Response:
        if not is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw = await browser_client.health()
        jobs = store.list_jobs(limit=25)
        selected_job = store.get_job(job_id) if job_id else (jobs[0] if jobs else None)
        return templates.TemplateResponse(
            request,
            "lab.html",
            {
                "active_nav": "lab",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "jobs": jobs,
                "selected_job": selected_job,
                "profiles": store.list_profiles(),
            },
        )

    @app.get("/profiles", response_class=HTMLResponse)
    async def ui_profiles(request: Request) -> Response:
        if not is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw = await browser_client.health()
        return templates.TemplateResponse(
            request,
            "profiles.html",
            {
                "active_nav": "profiles",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "profiles": store.list_profiles(),
            },
        )

    @app.get("/settings", response_class=HTMLResponse)
    async def ui_settings(request: Request) -> Response:
        if not is_admin(request):
            return RedirectResponse("/login", status_code=303)
        bw = await browser_client.health()
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "active_nav": "settings",
                "version": __version__,
                "bw_status": bw.get("status", "unavailable"),
                "bw_detail": bw,
                "keys": store.list_api_keys(),
                "allow_private": cfg.allow_private_networks,
                "retention_days": cfg.artifact_retention_days,
                "valid_scopes": sorted(VALID_SCOPES),
            },
        )

    return app


app = create_app(start_background=True)
