"""Thin stateless stdio MCP adapter for SiftLab.

Speaks newline-delimited JSON-RPC 2.0 over stdin/stdout and forwards every
operation to the SiftLab `/api/v1/*` REST API. Logs are written to stderr only.
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Callable, TextIO

import httpx

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "siftlab"
SERVER_VERSION = "0.5.3"
LOG_PREFIX = "[siftlab-mcp]"

TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "blocked", "cancelled"})
VALID_JOB_STATUSES = frozenset({"queued", "running", "completed", "failed", "blocked", "cancelled"})
POLL_BACKOFF_SECONDS = (0.5, 1.0, 2.0)
DEFAULT_POLL_TIMEOUT_S = 60
DEFAULT_MODE = "auto"
VALID_JOB_MODES = ("auto", "http", "dynamic", "stealth")
MAX_BATCH_URLS = 25
MAX_CACHE_AGE_S = 604800
TOOL_LIST_CHANGES = "siftlab_list_changes"
TOOL_GET_STATS = "siftlab_get_stats"
DEFAULT_ARTIFACT = "markdown"
DEFAULT_ARTIFACT_MAX_BYTES = 32768
DEFAULT_ITEM_SELECTOR_TYPE = "css"
DEFAULT_SELECTOR_TYPE = "css"
DEFAULT_LAB_PROFILE_KEY = "lab_preview"
DEFAULT_LIST_JOBS_LIMIT = 20
MAX_LIST_JOBS_LIMIT = 200
MARKDOWN_PREVIEW_MAX_BYTES = 4096
MAX_MARKDOWN_PREVIEW_BYTES = 32768
ARTIFACT_NAMES = frozenset({"html", "markdown", "json", "csv"})
MISSING_REQUIRED_ARGUMENT_ERROR = "Missing or invalid required argument"
INVALID_JSON_RESPONSE_ERROR = "Invalid JSON response from SiftLab API"

TOOL_SCRAPE = "siftlab_scrape"
TOOL_SCRAPE_BATCH = "siftlab_scrape_batch"
TOOL_LIST_WATCHES = "siftlab_list_watches"
TOOL_CREATE_WATCH = "siftlab_create_watch"
TOOL_DELETE_WATCH = "siftlab_delete_watch"
TOOL_CHECK_WATCH = "siftlab_check_watch"
TOOL_DIFF_WATCH = "siftlab_diff_watch"
TOOL_GET_JOB = "siftlab_get_job"
TOOL_LIST_JOBS = "siftlab_list_jobs"
TOOL_CANCEL_JOB = "siftlab_cancel_job"
TOOL_GET_ARTIFACT = "siftlab_get_artifact"
TOOL_LAB_TEST = "siftlab_lab_test"
TOOL_LIST_PROFILES = "siftlab_list_profiles"
TOOL_GET_PROFILE = "siftlab_get_profile"
TOOL_SAVE_PROFILE = "siftlab_save_profile"
TOOL_DELETE_PROFILE = "siftlab_delete_profile"

TOOL_HANDLER_NAMES = {
    TOOL_SCRAPE: "_tool_scrape",
    TOOL_SCRAPE_BATCH: "_tool_scrape_batch",
    TOOL_LIST_WATCHES: "_tool_list_watches",
    TOOL_CREATE_WATCH: "_tool_create_watch",
    TOOL_DELETE_WATCH: "_tool_delete_watch",
    TOOL_CHECK_WATCH: "_tool_check_watch",
    TOOL_DIFF_WATCH: "_tool_diff_watch",
    TOOL_GET_JOB: "_tool_get_job",
    TOOL_LIST_JOBS: "_tool_list_jobs",
    TOOL_CANCEL_JOB: "_tool_cancel_job",
    TOOL_GET_ARTIFACT: "_tool_get_artifact",
    TOOL_LAB_TEST: "_tool_lab_test",
    TOOL_LIST_PROFILES: "_tool_list_profiles",
    TOOL_GET_PROFILE: "_tool_get_profile",
    TOOL_SAVE_PROFILE: "_tool_save_profile",
    TOOL_DELETE_PROFILE: "_tool_delete_profile",
    TOOL_LIST_CHANGES: "_tool_list_changes",
    TOOL_GET_STATS: "_tool_get_stats",
}

SELECTOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Field name"},
        "selector": {"type": "string", "description": "CSS, XPath, or text selector"},
        "type": {
            "type": "string",
            "enum": ["css", "xpath", "text"],
            "default": DEFAULT_SELECTOR_TYPE,
        },
        "attr": {
            "type": ["string", "null"],
            "description": "Optional HTML attribute to extract (e.g. href, src, content, datetime)",
        },
        "adaptive": {"type": "boolean", "default": True},
        "required": {"type": "boolean", "default": False},
    },
    "required": ["name", "selector"],
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": TOOL_SCRAPE,
        "description": (
            "Create a SiftLab scrape job, poll until it reaches a terminal status, "
            "and return the job summary plus a truncated markdown preview."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to scrape"},
                "mode": {
                    "type": "string",
                    "enum": ["auto", "http", "dynamic", "stealth"],
                    "default": DEFAULT_MODE,
                },
                "profile_id": {"type": ["string", "null"]},
                "wait_for_selector": {"type": ["string", "null"]},
                "max_age_s": {
                    "type": ["integer", "null"],
                    "minimum": 0,
                    "maximum": 604800,
                },
                "poll_timeout_s": {
                    "type": "number",
                    "default": DEFAULT_POLL_TIMEOUT_S,
                },
                "preview_max_bytes": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": MAX_MARKDOWN_PREVIEW_BYTES,
                    "default": MARKDOWN_PREVIEW_MAX_BYTES,
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": TOOL_SCRAPE_BATCH,
        "description": (
            "Submit a batch of URLs to SiftLab as child jobs without polling. "
            "Returns the parent_job_id, count, and child job summaries; poll with "
            "siftlab_list_jobs(parent_job_id=...) or siftlab_get_job."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": MAX_BATCH_URLS,
                    "description": "URLs to scrape",
                },
                "mode": {
                    "type": "string",
                    "enum": list(VALID_JOB_MODES),
                    "default": DEFAULT_MODE,
                },
                "profile_id": {"type": ["string", "null"]},
                "wait_for_selector": {"type": ["string", "null"]},
                "max_age_s": {
                    "type": ["integer", "null"],
                    "minimum": 0,
                    "maximum": MAX_CACHE_AGE_S,
                },
            },
            "required": ["urls"],
        },
    },
    {
        "name": TOOL_LIST_WATCHES,
        "description": "List all SiftLab watches.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": TOOL_CREATE_WATCH,
        "description": "Create a SiftLab watch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 120},
                "url": {"type": "string", "minLength": 1, "maxLength": 4096},
                "mode": {
                    "type": "string",
                    "enum": list(VALID_JOB_MODES),
                    "default": DEFAULT_MODE,
                },
                "profile_id": {"type": ["string", "null"]},
                "wait_for_selector": {"type": ["string", "null"]},
            },
            "required": ["name", "url"],
        },
    },
    {
        "name": TOOL_DELETE_WATCH,
        "description": "Delete a SiftLab watch by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "watch_id": {"type": "string"},
            },
            "required": ["watch_id"],
        },
    },
    {
        "name": TOOL_CHECK_WATCH,
        "description": "Check a SiftLab watch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "watch_id": {"type": "string"},
            },
            "required": ["watch_id"],
        },
    },
    {
        "name": TOOL_DIFF_WATCH,
        "description": "Diff a SiftLab watch against a current job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "watch_id": {"type": "string"},
                "current_job_id": {"type": "string"},
            },
            "required": ["watch_id", "current_job_id"],
        },
    },
    {
        "name": TOOL_GET_JOB,
        "description": (
            "Fetch a SiftLab job including status, escalation attempts, "
            "extracted fields, and ordered repeating items."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": TOOL_LIST_JOBS,
        "description": "List recent SiftLab scrape jobs with optional status filtering.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_LIST_JOBS_LIMIT,
                    "default": DEFAULT_LIST_JOBS_LIMIT,
                },
                "status": {
                    "type": ["string", "null"],
                    "enum": [*sorted(VALID_JOB_STATUSES), None],
                },
                "search": {"type": ["string", "null"]},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "parent_job_id": {"type": ["string", "null"]},
            },
        },
    },
    {
        "name": TOOL_CANCEL_JOB,
        "description": "Request cancellation of a queued or running SiftLab scrape job.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": TOOL_LAB_TEST,
        "description": (
            "Test CSS, XPath, or text selectors against a captured job's raw.html snapshot "
            "without re-fetching the target URL, returning fields, items, and embedded metadata."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "selectors": {"type": "array", "items": SELECTOR_SCHEMA},
                "item_selector": {"type": ["string", "null"]},
                "item_selector_type": {
                    "type": "string",
                    "enum": ["css", "xpath"],
                    "default": DEFAULT_ITEM_SELECTOR_TYPE,
                },
                "profile_key": {
                    "type": "string",
                    "default": DEFAULT_LAB_PROFILE_KEY,
                },
                "auto_save": {
                    "type": "boolean",
                    "default": False,
                },
            },
            "required": ["job_id", "selectors"],
        },
    },
    {
        "name": TOOL_GET_ARTIFACT,
        "description": (
            "Read a bounded slice of a job artifact (markdown, html, json, or csv) "
            "with truncation metadata."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "artifact": {
                    "type": "string",
                    "enum": sorted(ARTIFACT_NAMES),
                    "default": DEFAULT_ARTIFACT,
                },
                "max_bytes": {
                    "type": "integer",
                    "minimum": 0,
                    "default": DEFAULT_ARTIFACT_MAX_BYTES,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "required": ["job_id"],
        },
    },
    {
        "name": TOOL_LIST_PROFILES,
        "description": "List all saved SiftLab extraction profiles.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": TOOL_GET_PROFILE,
        "description": "Fetch a single SiftLab extraction profile by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {"profile_id": {"type": "string"}},
            "required": ["profile_id"],
        },
    },
    {
        "name": TOOL_SAVE_PROFILE,
        "description": (
            "Create a SiftLab extraction profile when profile_id is omitted, "
            "or update it (PATCH) when profile_id is provided."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "description": {"type": ["string", "null"]},
                "target_url_pattern": {"type": ["string", "null"]},
                "selectors": {"type": "array", "items": SELECTOR_SCHEMA},
                "item_selector": {"type": ["string", "null"]},
                "item_selector_type": {
                    "type": "string",
                    "enum": ["css", "xpath"],
                    "default": DEFAULT_ITEM_SELECTOR_TYPE,
                },
                "profile_id": {"type": ["string", "null"]},
            },
            "required": ["name", "selectors"],
        },
    },
    {
        "name": TOOL_DELETE_PROFILE,
        "description": "Delete a SiftLab extraction profile by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {"profile_id": {"type": "string"}},
            "required": ["profile_id"],
        },
    },
    {
        "name": TOOL_LIST_CHANGES,
        "description": "List recent SiftLab watch changes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "watch_id": {"type": ["string", "null"]},
            },
        },
    },
    {
        "name": TOOL_GET_STATS,
        "description": "Get SiftLab statistics.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class ToolError(Exception):
    """Error raised by a tool handler and surfaced as an MCP tool error result."""

    def __init__(
        self,
        detail: str,
        *,
        status: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status = status
        self.extra = extra or {}


class SiftLabMcpServer:
    """Stateless JSON-RPC request handler plus stdio loop."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self._sleep = sleep
        self._monotonic = monotonic
        self._stderr: TextIO | None = None

    # --- JSON-RPC framing ---

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return self._error_response(None, -32600, "Invalid Request")
        message_id = message.get("id")
        method = message.get("method")
        if not isinstance(method, str):
            return self._error_response(message_id, -32600, "Invalid Request")
        if "id" not in message:
            return None
        if method == "initialize":
            return self._success_response(message_id, self._initialize_result())
        if method == "tools/list":
            return self._success_response(message_id, {"tools": TOOL_DEFINITIONS})
        if method == "tools/call":
            return self._handle_tools_call(message_id, message.get("params"))
        return self._error_response(
            message_id, -32601, f"Method not found: {method}"
        )

    def run(self, stdin: TextIO, stdout: TextIO, stderr: TextIO) -> None:
        self._stderr = stderr
        self._log(stderr, "starting stdio server")
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                self._log(stderr, f"parse error: {exc}")
                self._write(stdout, self._error_response(None, -32700, "Parse error"))
                continue
            try:
                response = self.handle_message(message)
            except Exception as exc:  # noqa: BLE001 - keep stdio loop alive
                self._log(
                    stderr, f"internal error: {type(exc).__name__}: {exc}"
                )
                response = self._error_response(None, -32603, "Internal error")
            if response is not None:
                self._write(stdout, response)
        self._log(stderr, "stdin closed; exiting")

    def _handle_tools_call(
        self, message_id: Any, params: Any
    ) -> dict[str, Any]:
        if not isinstance(params, dict):
            return self._error_response(message_id, -32602, "Invalid params")
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return self._error_response(message_id, -32602, "Invalid params")
        handler_name = TOOL_HANDLER_NAMES.get(name)
        if handler_name is None:
            return self._error_response(
                message_id, -32602, f"Unknown tool: {name}"
            )
        if self._stderr is not None:
            self._log(self._stderr, f"tool call: {name}")
        try:
            payload = getattr(self, handler_name)(arguments)
            result = self._tool_result(payload)
        except ToolError as exc:
            result = self._tool_error_result(exc)
        return self._success_response(message_id, result)

    def _initialize_result(self) -> dict[str, Any]:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }

    @staticmethod
    def _success_response(message_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message_id, "result": result}

    @staticmethod
    def _error_response(
        message_id: Any, code: int, message: str
    ) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": message_id,
            "error": {"code": code, "message": message},
        }

    @staticmethod
    def _tool_result(payload: Any) -> dict[str, Any]:
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, ensure_ascii=False),
                }
            ],
            "isError": False,
        }

    @staticmethod
    def _tool_error_result(exc: ToolError) -> dict[str, Any]:
        if exc.status is not None:
            text = f"HTTP {exc.status}: {exc.detail}"
        else:
            text = exc.detail
        result: dict[str, Any] = {
            "content": [{"type": "text", "text": text}],
            "isError": True,
            "detail": exc.detail,
        }
        if exc.status is not None:
            result["status"] = exc.status
        result.update(exc.extra)
        return result

    # --- HTTP access ---

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            response = self.client.request(
                method, path, params=params, json=json_body
            )
        except httpx.HTTPError as exc:
            raise ToolError(f"HTTP request failed: {exc}") from exc
        if response.status_code >= 400:
            raise ToolError(
                self._response_detail(response), status=response.status_code
            )
        return response

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        response = self._request(
            method, path, params=params, json_body=json_body
        )
        try:
            return response.json()
        except ValueError as exc:
            raise ToolError(INVALID_JSON_RESPONSE_ERROR) from exc

    @staticmethod
    def _response_detail(response: httpx.Response) -> str:
        try:
            data = response.json()
        except ValueError:
            return (
                response.text.strip()
                or response.reason_phrase
                or f"HTTP {response.status_code}"
            )
        if isinstance(data, dict) and "detail" in data:
            detail = data["detail"]
            if isinstance(detail, str):
                return detail
            return json.dumps(detail, ensure_ascii=False)
        return json.dumps(data, ensure_ascii=False)

    # --- Tools ---

    def _tool_scrape(self, arguments: dict[str, Any]) -> dict[str, Any]:
        url = self._require_string(arguments, "url")
        mode = arguments.get("mode") or DEFAULT_MODE
        profile_id = arguments.get("profile_id")
        wait_for_selector = arguments.get("wait_for_selector")
        max_age_s = arguments.get("max_age_s")
        poll_timeout_s = arguments.get("poll_timeout_s", DEFAULT_POLL_TIMEOUT_S)
        if (
            isinstance(poll_timeout_s, bool)
            or not isinstance(poll_timeout_s, (int, float))
            or poll_timeout_s < 0
        ):
            raise ToolError("Invalid poll_timeout_s; must be a non-negative number")
        preview_max_bytes = self._require_int(
            arguments, "preview_max_bytes", MARKDOWN_PREVIEW_MAX_BYTES
        )
        if preview_max_bytes > MAX_MARKDOWN_PREVIEW_BYTES:
            raise ToolError(
                f"Invalid preview_max_bytes; must be <= {MAX_MARKDOWN_PREVIEW_BYTES}"
            )

        job_request: dict[str, Any] = {"url": url, "mode": mode}
        if profile_id is not None:
            job_request["profile_id"] = profile_id
        if wait_for_selector is not None:
            job_request["wait_for_selector"] = wait_for_selector
        if max_age_s is not None:
            if isinstance(max_age_s, bool) or not isinstance(max_age_s, int) or max_age_s < 0:
                raise ToolError("Invalid max_age_s; must be a non-negative integer")
            job_request["max_age_s"] = max_age_s

        create_response = self._request(
            "POST", "/api/v1/jobs", json_body=job_request
        )
        try:
            created = create_response.json()
        except ValueError as exc:
            raise ToolError(INVALID_JSON_RESPONSE_ERROR) from exc
        job_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(job_id, str) or not job_id:
            raise ToolError("Job creation response missing job id")
        cache_hit = (
            create_response.headers.get("X-SiftLab-Cache", "").strip().lower()
            == "hit"
        )
        if isinstance(created, dict) and created.get("cache_hit") is True:
            cache_hit = True

        job, timed_out = self._poll_job(job_id, float(poll_timeout_s))
        summary = self._job_summary(
            job,
            fallback_job_id=job_id,
            fallback_url=url,
            fallback_mode=mode,
            cache_hit=cache_hit,
        )
        if timed_out:
            raise ToolError(
                f"Timed out after {poll_timeout_s}s waiting for job {job_id}",
                extra={"job": summary, "timed_out": True},
            )
        if summary["status"] == "completed":
            if preview_max_bytes == 0:
                summary["markdown_preview"] = ""
                summary["markdown_truncated"] = False
            else:
                try:
                    preview = self._fetch_artifact(
                        job_id, DEFAULT_ARTIFACT, preview_max_bytes, 0
                    )
                except ToolError as exc:
                    summary["markdown_preview"] = None
                    summary["markdown_error"] = exc.detail
                else:
                    summary["markdown_preview"] = preview["text"]
                    summary["markdown_truncated"] = preview["truncated"]
                    summary["markdown_total_bytes"] = preview["total_bytes"]
        return summary

    def _poll_job(
        self, job_id: str, poll_timeout_s: float
    ) -> tuple[dict[str, Any], bool]:
        deadline = self._monotonic() + poll_timeout_s
        attempt = 0
        job: dict[str, Any] = {}
        while True:
            if attempt > 0:
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    return job, True
            job = self._request_json("GET", f"/api/v1/jobs/{job_id}")
            if job.get("status") in TERMINAL_JOB_STATUSES:
                return job, False
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return job, True
            delay = POLL_BACKOFF_SECONDS[
                min(attempt, len(POLL_BACKOFF_SECONDS) - 1)
            ]
            self._sleep(min(delay, remaining))
            attempt += 1

    @staticmethod
    def _job_summary(
        job: dict[str, Any],
        *,
        fallback_job_id: str,
        fallback_url: str,
        fallback_mode: str,
        cache_hit: bool = False,
    ) -> dict[str, Any]:
        items = job.get("items") or []
        return {
            "job_id": job.get("id", fallback_job_id),
            "url": job.get("url", fallback_url),
            "mode": job.get("mode", fallback_mode),
            "status": job.get("status"),
            "cache_hit": cache_hit,
            "profile_id": job.get("profile_id"),
            "tier_used": job.get("tier_used"),
            "http_status": job.get("http_status"),
            "error_summary": job.get("error_summary"),
            "fields": job.get("fields") or {},
            "items": items,
            "item_count": len(items),
            "attempts": job.get("attempts") or [],
        }

    def _tool_scrape_batch(self, arguments: dict[str, Any]) -> dict[str, Any]:
        urls = arguments.get("urls")
        if (
            not isinstance(urls, list)
            or not (1 <= len(urls) <= MAX_BATCH_URLS)
        ):
            raise ToolError(
                f"Invalid argument urls; must be a list of 1 to {MAX_BATCH_URLS} URLs"
            )
        normalized_urls: list[str] = []
        for url in urls:
            if not isinstance(url, str) or not url.strip():
                raise ToolError(f"{MISSING_REQUIRED_ARGUMENT_ERROR}: urls")
            normalized_urls.append(url.strip())
        mode = arguments.get("mode")
        if mode is None:
            mode = DEFAULT_MODE
        if not isinstance(mode, str) or mode not in VALID_JOB_MODES:
            raise ToolError(
                f"Invalid argument mode; expected one of {', '.join(VALID_JOB_MODES)}"
            )
        profile_id = arguments.get("profile_id")
        if profile_id is not None and not isinstance(profile_id, str):
            raise ToolError("Invalid profile_id; must be a string")
        wait_for_selector = arguments.get("wait_for_selector")
        if wait_for_selector is not None and not isinstance(wait_for_selector, str):
            raise ToolError("Invalid wait_for_selector; must be a string")
        max_age_s = arguments.get("max_age_s")
        if max_age_s is not None and (
            isinstance(max_age_s, bool)
            or not isinstance(max_age_s, int)
            or max_age_s < 0
            or max_age_s > MAX_CACHE_AGE_S
        ):
            raise ToolError(
                f"Invalid max_age_s; must be an integer between 0 and {MAX_CACHE_AGE_S}"
            )

        body: dict[str, Any] = {"urls": normalized_urls, "mode": mode}
        if profile_id is not None:
            body["profile_id"] = profile_id
        if wait_for_selector is not None:
            body["wait_for_selector"] = wait_for_selector
        if max_age_s is not None:
            body["max_age_s"] = max_age_s
        result = self._request_json("POST", "/api/v1/jobs/batch", json_body=body)
        if not isinstance(result, dict):
            raise ToolError(INVALID_JSON_RESPONSE_ERROR)
        parent_job_id = result.get("parent_job_id")
        if not isinstance(parent_job_id, str) or not parent_job_id:
            raise ToolError("Batch creation response missing parent_job_id")
        raw_jobs = result.get("jobs")
        if not isinstance(raw_jobs, list):
            raise ToolError(INVALID_JSON_RESPONSE_ERROR)
        summaries: list[dict[str, Any]] = []
        for index, raw_job in enumerate(raw_jobs):
            job = raw_job if isinstance(raw_job, dict) else {}
            fallback_job_id = job.get("id")
            if not isinstance(fallback_job_id, str):
                fallback_job_id = ""
            fallback_url = (
                normalized_urls[index] if index < len(normalized_urls) else ""
            )
            summaries.append(
                self._job_summary(
                    job,
                    fallback_job_id=fallback_job_id,
                    fallback_url=fallback_url,
                    fallback_mode=mode,
                    cache_hit=job.get("cache_hit") is True,
                )
            )
        count = result.get("count")  # API-assigned; must be int per contract
        return {"parent_job_id": parent_job_id, "count": count, "jobs": summaries}

    # --- Watch tools ---

    def _tool_list_watches(self, arguments: dict[str, Any]) -> Any:
        return self._request_json("GET", "/api/v1/watches")

    def _tool_create_watch(self, arguments: dict[str, Any]) -> dict[str, Any]:
        name = self._require_string(arguments, "name")
        url = self._require_string(arguments, "url")
        mode = arguments.get("mode", DEFAULT_MODE)
        if not isinstance(mode, str) or mode not in VALID_JOB_MODES:
            raise ToolError(
                f"Invalid argument mode; expected one of {', '.join(VALID_JOB_MODES)}"
            )
        profile_id = arguments.get("profile_id")
        if profile_id is not None and not isinstance(profile_id, str):
            raise ToolError("Invalid profile_id; must be a string")
        wait_for_selector = arguments.get("wait_for_selector")
        if wait_for_selector is not None and not isinstance(wait_for_selector, str):
            raise ToolError("Invalid wait_for_selector; must be a string")
        body: dict[str, Any] = {"name": name, "url": url, "mode": mode}
        if profile_id is not None:
            body["profile_id"] = profile_id
        if wait_for_selector is not None:
            body["wait_for_selector"] = wait_for_selector
        result = self._request_json("POST", "/api/v1/watches", json_body=body)
        if not isinstance(result, dict):
            raise ToolError(INVALID_JSON_RESPONSE_ERROR)
        return result

    def _tool_delete_watch(self, arguments: dict[str, Any]) -> dict[str, Any]:
        watch_id = self._require_string(arguments, "watch_id")
        return self._request_json("DELETE", f"/api/v1/watches/{watch_id}")

    def _tool_check_watch(self, arguments: dict[str, Any]) -> dict[str, Any]:
        watch_id = self._require_string(arguments, "watch_id")
        return self._request_json("POST", f"/api/v1/watches/{watch_id}/check")

    def _tool_diff_watch(self, arguments: dict[str, Any]) -> dict[str, Any]:
        watch_id = self._require_string(arguments, "watch_id")
        current_job_id = self._require_string(arguments, "current_job_id")
        body: dict[str, Any] = {"current_job_id": current_job_id}
        result = self._request_json("POST", f"/api/v1/watches/{watch_id}/diff", json_body=body)
        if not isinstance(result, dict):
            raise ToolError(INVALID_JSON_RESPONSE_ERROR)
        return result

    def _tool_get_job(self, arguments: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_string(arguments, "job_id")
        return self._request_json("GET", f"/api/v1/jobs/{job_id}")

    def _tool_list_jobs(self, arguments: dict[str, Any]) -> Any:
        limit = self._require_int(arguments, "limit", DEFAULT_LIST_JOBS_LIMIT)
        if limit < 1 or limit > MAX_LIST_JOBS_LIMIT:
            raise ToolError(
                f"Invalid argument limit; must be between 1 and {MAX_LIST_JOBS_LIMIT}"
            )
        params: dict[str, Any] = {"limit": limit}
        status = arguments.get("status")
        if status is not None:
            if not isinstance(status, str) or status not in VALID_JOB_STATUSES:
                raise ToolError(
                    f"Invalid argument status; expected one of {', '.join(sorted(VALID_JOB_STATUSES))}"
                )
            params["status"] = status
        if "search" in arguments and arguments["search"] is not None:
            search = arguments["search"]
            if not isinstance(search, str):
                raise ToolError("Invalid argument search; must be a string")
            params["search"] = search
        if "offset" in arguments and arguments["offset"] is not None:
            params["offset"] = self._require_int(arguments, "offset", 0)
        if (
            "parent_job_id" in arguments
            and arguments["parent_job_id"] is not None
        ):
            parent_job_id = arguments["parent_job_id"]
            if not isinstance(parent_job_id, str):
                raise ToolError(
                    "Invalid argument parent_job_id; must be a string"
                )
            params["parent_job_id"] = parent_job_id
        return self._request_json("GET", "/api/v1/jobs", params=params)

    def _tool_cancel_job(self, arguments: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_string(arguments, "job_id")
        return self._request_json("POST", f"/api/v1/jobs/{job_id}/cancel")

    def _tool_lab_test(self, arguments: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_string(arguments, "job_id")
        selectors = arguments.get("selectors")
        if not isinstance(selectors, list):
            raise ToolError(f"{MISSING_REQUIRED_ARGUMENT_ERROR}: selectors")
        profile_key = arguments.get("profile_key") or DEFAULT_LAB_PROFILE_KEY
        if not isinstance(profile_key, str):
            raise ToolError("Invalid profile_key; must be a string")
        auto_save = arguments.get("auto_save", False)
        if not isinstance(auto_save, bool):
            raise ToolError("Invalid auto_save; must be a boolean")
        body: dict[str, Any] = {
            "job_id": job_id,
            "selectors": selectors,
            "item_selector": arguments.get("item_selector"),
            "item_selector_type": (
                arguments.get("item_selector_type") or DEFAULT_ITEM_SELECTOR_TYPE
            ),
            "profile_key": profile_key,
            "auto_save": auto_save,
        }
        return self._request_json("POST", "/api/v1/lab/test", json_body=body)

    def _tool_get_artifact(self, arguments: dict[str, Any]) -> dict[str, Any]:
        job_id = self._require_string(arguments, "job_id")
        artifact = arguments.get("artifact", DEFAULT_ARTIFACT)
        if not isinstance(artifact, str) or artifact not in ARTIFACT_NAMES:
            raise ToolError(
                f"Unknown artifact: {artifact}; expected one of "
                f"{', '.join(sorted(ARTIFACT_NAMES))}"
            )
        max_bytes = self._require_int(
            arguments, "max_bytes", DEFAULT_ARTIFACT_MAX_BYTES
        )
        offset = self._require_int(arguments, "offset", 0)
        return self._fetch_artifact(job_id, artifact, max_bytes, offset)

    def _fetch_artifact(
        self, job_id: str, artifact: str, max_bytes: int, offset: int
    ) -> dict[str, Any]:
        response = self._request(
            "GET",
            f"/api/v1/jobs/{job_id}/artifacts/{artifact}",
            params={"max_bytes": max_bytes, "offset": offset},
        )
        truncated = (
            response.headers.get("X-SiftLab-Truncated", "").lower() == "true"
        )
        total_header = response.headers.get("X-SiftLab-Total-Bytes")
        try:
            total_bytes = (
                int(total_header)
                if total_header is not None
                else len(response.content)
            )
        except ValueError:
            total_bytes = len(response.content)
        return {
            "job_id": job_id,
            "artifact": artifact,
            "offset": offset,
            "max_bytes": max_bytes,
            "text": response.text,
            "truncated": truncated,
            "total_bytes": total_bytes,
        }

    def _tool_list_profiles(self, arguments: dict[str, Any]) -> Any:
        return self._request_json("GET", "/api/v1/profiles")

    def _tool_get_profile(self, arguments: dict[str, Any]) -> dict[str, Any]:
        profile_id = self._require_string(arguments, "profile_id")
        return self._request_json("GET", f"/api/v1/profiles/{profile_id}")

    def _tool_list_changes(self, arguments: dict[str, Any]) -> Any:
        limit = self._require_int(arguments, "limit", 50)
        if limit < 1 or limit > 200:
            raise ToolError("Invalid argument limit; must be between 1 and 200")
        watch_id = arguments.get("watch_id")
        if watch_id is not None and not isinstance(watch_id, str):
            raise ToolError("Invalid watch_id; must be a string")
        params: dict[str, Any] = {"limit": limit}
        if watch_id is not None:
            params["watch_id"] = watch_id
        return self._request_json("GET", "/api/v1/changes", params=params)

    def _tool_get_stats(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._request_json("GET", "/api/v1/stats")

    def _tool_save_profile(self, arguments: dict[str, Any]) -> dict[str, Any]:
        name = self._require_string(arguments, "name")
        selectors = arguments.get("selectors")
        if not isinstance(selectors, list):
            raise ToolError(f"{MISSING_REQUIRED_ARGUMENT_ERROR}: selectors")
        profile_id = arguments.get("profile_id")
        if profile_id is not None and not isinstance(profile_id, str):
            raise ToolError("Invalid profile_id; must be a string")
        body: dict[str, Any] = {"name": name, "selectors": selectors}
        # Nullable schema fields treat null as "omit" (create defaults / PATCH unchanged)
        # because the API rejects explicit null for these columns.
        for key in ("description", "target_url_pattern"):
            if key in arguments:
                value = arguments[key]
                if value is None:
                    continue
                if not isinstance(value, str):
                    raise ToolError(f"Invalid {key}; must be a string")
                body[key] = value
        if profile_id is None:
            body["item_selector"] = arguments.get("item_selector")
            body["item_selector_type"] = (
                arguments.get("item_selector_type")
                or DEFAULT_ITEM_SELECTOR_TYPE
            )
            return self._request_json(
                "POST", "/api/v1/profiles", json_body=body
            )
        if "item_selector" in arguments:
            body["item_selector"] = arguments["item_selector"]
        if "item_selector_type" in arguments:
            body["item_selector_type"] = arguments["item_selector_type"]
        return self._request_json(
            "PATCH", f"/api/v1/profiles/{profile_id}", json_body=body
        )

    def _tool_delete_profile(self, arguments: dict[str, Any]) -> dict[str, Any]:
        profile_id = self._require_string(arguments, "profile_id")
        return self._request_json("DELETE", f"/api/v1/profiles/{profile_id}")

    @staticmethod
    def _require_string(arguments: dict[str, Any], key: str) -> str:
        value = arguments.get(key)
        if not isinstance(value, str) or not value:
            raise ToolError(f"{MISSING_REQUIRED_ARGUMENT_ERROR}: {key}")
        return value

    @staticmethod
    def _require_int(
        arguments: dict[str, Any], key: str, default: int
    ) -> int:
        value = arguments.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ToolError(f"Invalid argument {key}; must be a non-negative integer")
        return value

    # --- stdio helpers ---

    @staticmethod
    def _write(stdout: TextIO, response: dict[str, Any]) -> None:
        stdout.write(
            json.dumps(response, ensure_ascii=False, separators=(",", ":"))
            + "\n"
        )
        stdout.flush()

    @staticmethod
    def _log(stderr: TextIO, message: str) -> None:
        print(f"{LOG_PREFIX} {message}", file=stderr, flush=True)


def create_client(
    base_url: str,
    api_key: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 30.0,
) -> httpx.Client:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return httpx.Client(
        base_url=base_url.rstrip("/"),
        headers=headers,
        timeout=timeout,
        transport=transport,
    )


def main() -> int:
    base_url = os.environ.get("SIFTLAB_BASE_URL", "").strip()
    api_key = os.environ.get("SIFTLAB_API_KEY", "").strip()
    if not base_url or not api_key:
        print(
            f"{LOG_PREFIX} SIFTLAB_BASE_URL and SIFTLAB_API_KEY are required",
            file=sys.stderr,
            flush=True,
        )
        return 2
    with create_client(base_url, api_key) as client:
        server = SiftLabMcpServer(client)
        server.run(sys.stdin, sys.stdout, sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
