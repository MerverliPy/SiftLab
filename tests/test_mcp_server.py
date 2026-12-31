"""Tests for the thin stdio JSON-RPC 2.0 MCP adapter."""

from __future__ import annotations

import io
import json
from typing import Any, Callable

import httpx
import pytest

from mcp_server.server import SiftLabMcpServer, create_client

BASE_URL = "https://siftlab.example.test"
API_KEY = "sfl_test_key_123"
EXPECTED_TOOLS = {
    "siftlab_scrape",
    "siftlab_scrape_batch",
    "siftlab_list_watches",
    "siftlab_create_watch",
    "siftlab_delete_watch",
    "siftlab_check_watch",
    "siftlab_diff_watch",
    "siftlab_get_job",
    "siftlab_get_artifact",
    "siftlab_list_profiles",
    "siftlab_get_profile",
    "siftlab_save_profile",
    "siftlab_delete_profile",
    "siftlab_lab_test",
    "siftlab_list_jobs",
    "siftlab_cancel_job",
}


def _make_server(
    handler,
    *,
    sleep=None,
    monotonic=None,
) -> SiftLabMcpServer:
    client = httpx.Client(
        base_url=BASE_URL,
        headers={"Authorization": f"Bearer {API_KEY}"},
        transport=httpx.MockTransport(handler),
    )
    kwargs: dict[str, Any] = {}
    if sleep is not None:
        kwargs["sleep"] = sleep
    if monotonic is not None:
        kwargs["monotonic"] = monotonic
    return SiftLabMcpServer(client, **kwargs)


def _make_fake_clock() -> tuple[
    list[float], Callable[[float], None], Callable[[], float]
]:
    sleeps: list[float] = []
    now = [0.0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    return sleeps, fake_sleep, lambda: now[0]


def _call_tool(
    server: SiftLabMcpServer,
    name: str,
    arguments: dict[str, Any] | None = None,
    request_id: int = 1,
) -> dict[str, Any]:
    response = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert response is not None
    return response


def _tool_payload(response: dict[str, Any]) -> Any:
    result = response["result"]
    assert result["isError"] is False
    return json.loads(result["content"][0]["text"])


def test_jsonrpc_handshake_and_tools_list():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, json={"detail": "unexpected"})

    server = _make_server(handler)

    init = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        }
    )
    assert init is not None
    assert init["jsonrpc"] == "2.0"
    assert init["id"] == 1
    result = init["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert "tools" in result["capabilities"]
    assert result["serverInfo"]["name"] == "siftlab"

    note = server.handle_message(
        {"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert note is None

    listed = server.handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )
    assert listed is not None
    tools = listed["result"]["tools"]
    assert {tool["name"] for tool in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"
    assert requests == []


def test_scrape_creates_job_polls_with_bounded_backoff_and_returns_preview():
    requests: list[httpx.Request] = []
    sleeps, fake_sleep, fake_monotonic = _make_fake_clock()
    poll_count = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            return httpx.Response(
                201,
                json={
                    "id": "job_1",
                    "status": "queued",
                    "url": "https://example.com/page",
                    "mode": "auto",
                    "profile_id": None,
                },
            )
        if request.method == "GET" and request.url.path == "/api/v1/jobs/job_1":
            statuses = ["running", "running", "running", "completed"]
            status = statuses[min(poll_count[0], len(statuses) - 1)]
            poll_count[0] += 1
            return httpx.Response(
                200,
                json={
                    "id": "job_1",
                    "status": status,
                    "url": "https://example.com/page",
                    "mode": "auto",
                    "tier_used": "http" if status == "completed" else None,
                    "http_status": 200 if status == "completed" else None,
                    "error_summary": None,
                    "fields": {
                        "title": {
                            "value": "Hello",
                            "match_mode": "direct",
                            "similarity": 1.0,
                        }
                    },
                    "items": [
                        {
                            "row_index": 0,
                            "fields": {
                                "title": {
                                    "value": "Hello",
                                    "match_mode": "direct",
                                    "similarity": 1.0,
                                }
                            },
                        }
                    ],
                    "attempts": [],
                },
            )
        if (
            request.method == "GET"
            and request.url.path == "/api/v1/jobs/job_1/artifacts/markdown"
        ):
            assert int(request.url.params["max_bytes"]) > 0
            assert request.url.params["offset"] == "0"
            return httpx.Response(
                200,
                text="# Hello\n\nBody",
                headers={
                    "X-SiftLab-Truncated": "true",
                    "X-SiftLab-Total-Bytes": "9999",
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    server = _make_server(
        handler, sleep=fake_sleep, monotonic=fake_monotonic
    )
    response = _call_tool(
        server,
        "siftlab_scrape",
        {"url": "https://example.com/page"},
    )
    payload = _tool_payload(response)

    post_request = requests[0]
    assert post_request.method == "POST"
    assert post_request.url.path == "/api/v1/jobs"
    assert json.loads(post_request.content.decode()) == {
        "url": "https://example.com/page",
        "mode": "auto",
    }
    assert sleeps == [0.5, 1.0, 2.0]
    assert poll_count[0] == 4
    assert payload["job_id"] == "job_1"
    assert payload["status"] == "completed"
    assert payload["fields"]["title"]["value"] == "Hello"
    assert payload["items"][0]["row_index"] == 0
    assert payload["markdown_preview"] == "# Hello\n\nBody"
    assert payload["markdown_truncated"] is True
    assert payload["markdown_total_bytes"] == 9999
    assert payload["cache_hit"] is False


def test_scrape_forwards_cache_hit_from_response_body_or_header():
    calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            calls[0] += 1
            if calls[0] == 1:
                return httpx.Response(
                    200,
                    json={"id": "job_cached_body", "status": "completed", "cache_hit": True},
                )
            return httpx.Response(
                200,
                json={"id": "job_cached_header", "status": "completed"},
                headers={"X-SiftLab-Cache": "hit"},
            )
        if request.method == "GET" and request.url.path.startswith("/api/v1/jobs/job_cached_"):
            job_id = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "id": job_id,
                    "url": "https://example.com/cached",
                    "mode": "http",
                    "status": "completed",
                    "fields": {},
                    "items": [],
                    "attempts": [],
                },
            )
        if request.method == "GET" and request.url.path.endswith("/artifacts/markdown"):
            return httpx.Response(
                200,
                text="# cached",
                headers={"X-SiftLab-Truncated": "false", "X-SiftLab-Total-Bytes": "8"},
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    _, fake_sleep, fake_mono = _make_fake_clock()
    server = _make_server(handler, sleep=fake_sleep, monotonic=fake_mono)
    body_hit = _tool_payload(
        _call_tool(server, "siftlab_scrape", {"url": "https://example.com/cached"})
    )
    header_hit = _tool_payload(
        _call_tool(server, "siftlab_scrape", {"url": "https://example.com/cached"})
    )
    assert body_hit["cache_hit"] is True
    assert header_hit["cache_hit"] is True


def test_scrape_forwards_optional_mode_profile_and_selector():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(201, json={"id": "job_2", "status": "queued"})
        if request.url.path == "/api/v1/jobs/job_2":
            return httpx.Response(
                200,
                json={
                    "id": "job_2",
                    "status": "failed",
                    "url": "https://example.com/list",
                    "mode": "dynamic",
                    "error_summary": "blocked",
                    "fields": {},
                    "items": [],
                    "attempts": [],
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_scrape",
        {
            "url": "https://example.com/list",
            "mode": "dynamic",
            "profile_id": "prof_9",
            "wait_for_selector": ".results",
        },
    )
    payload = _tool_payload(response)
    assert json.loads(requests[0].content.decode()) == {
        "url": "https://example.com/list",
        "mode": "dynamic",
        "profile_id": "prof_9",
        "wait_for_selector": ".results",
    }
    assert payload["status"] == "failed"
    assert payload["error_summary"] == "blocked"


def test_scrape_poll_timeout_returns_clean_tool_error_with_job_context():
    sleeps, fake_sleep, fake_monotonic = _make_fake_clock()
    get_count = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(201, json={"id": "job_slow", "status": "queued"})
        get_count[0] += 1
        return httpx.Response(
            200,
            json={
                "id": "job_slow",
                "status": "running",
                "url": "https://example.com/slow",
                "mode": "auto",
                "fields": {},
                "items": [],
                "attempts": [],
            },
        )

    server = _make_server(
        handler, sleep=fake_sleep, monotonic=fake_monotonic
    )
    response = _call_tool(
        server,
        "siftlab_scrape",
        {"url": "https://example.com/slow", "poll_timeout_s": 1.5},
    )
    result = response["result"]
    assert result["isError"] is True
    assert "timed out" in result["detail"].lower()
    assert result["timed_out"] is True
    assert result["job"]["job_id"] == "job_slow"
    assert result["job"]["status"] == "running"
    assert sleeps == [0.5, 1.0]
    assert get_count[0] == 2


def test_siftlab_scrape_batch_forwards_options_and_returns_summaries_without_polling():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/api/v1/jobs/batch"
        return httpx.Response(
            201,
            json={
                "parent_job_id": "batch_abc",
                "count": 2,
                "jobs": [
                    {
                        "id": "job_cached",
                        "url": "https://example.com/a",
                        "mode": "dynamic",
                        "status": "completed",
                        "cache_hit": True,
                        "fields": {},
                        "items": [],
                        "attempts": [],
                    },
                    {"id": "job_new", "status": "queued"},
                ],
            },
        )

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_scrape_batch",
        {
            "urls": ["https://example.com/a", "https://example.com/b"],
            "mode": "dynamic",
            "profile_id": "prof_1",
            "wait_for_selector": ".item",
            "max_age_s": 120,
        },
    )
    payload = _tool_payload(response)

    assert len(requests) == 1
    assert json.loads(requests[0].content.decode()) == {
        "urls": ["https://example.com/a", "https://example.com/b"],
        "mode": "dynamic",
        "profile_id": "prof_1",
        "wait_for_selector": ".item",
        "max_age_s": 120,
    }
    assert payload["parent_job_id"] == "batch_abc"
    assert payload["count"] == 2
    assert [job["job_id"] for job in payload["jobs"]] == ["job_cached", "job_new"]
    assert payload["jobs"][0]["cache_hit"] is True
    assert payload["jobs"][0]["status"] == "completed"
    assert payload["jobs"][1]["cache_hit"] is False
    assert payload["jobs"][1]["status"] == "queued"
    assert payload["jobs"][1]["url"] == "https://example.com/b"
    assert payload["jobs"][1]["mode"] == "dynamic"


def test_siftlab_scrape_batch_forwards_only_requested_fields():
    """Assert that only non-null optional fields are forwarded; absent ones are omitted."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content.decode())
        # profile_id, wait_for_selector, max_age_s set to None -> should all be omitted
        assert body == {"urls": ["https://example.com/a", "https://example.com/b"], "mode": "auto"}
        return httpx.Response(
            201,
            json={
                "parent_job_id": "batch_x",
                "count": 1,
                "jobs": [
                    {
                        "id": "job_x",
                        "url": "https://example.com/a",
                        "mode": "auto",
                        "status": "queued",
                        "cache_hit": False,
                        "fields": {},
                        "items": [],
                        "attempts": [],
                    }
                ],
            },
        )

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_scrape_batch",
        {
            "urls": ["https://example.com/a", "https://example.com/b"],
            "mode": "auto",
            "profile_id": None,  # omitted when None
            "wait_for_selector": None,  # omitted when None
            "max_age_s": None,  # omitted when None
        },
    )
    payload = _tool_payload(response)
    assert payload["count"] == 1


def test_siftlab_scrape_batch_validates_inputs_locally():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, json={"detail": "unexpected"})

    server = _make_server(handler)
    invalid_cases: list[dict[str, Any]] = [
        {},
        {"urls": []},
        {"urls": ["https://example.com/x"] * 26},
        {"urls": [""]},
        {"urls": ["   "]},
        {"urls": "https://example.com/x"},
        {"urls": ["https://example.com/x"], "mode": "bogus"},
        {"urls": ["https://example.com/x"], "mode": 7},
        {"urls": ["https://example.com/x"], "profile_id": 123},
        {"urls": ["https://example.com/x"], "wait_for_selector": 5},
        {"urls": ["https://example.com/x"], "max_age_s": -1},
        {"urls": ["https://example.com/x"], "max_age_s": 604801},
        {"urls": ["https://example.com/x"], "max_age_s": True},
        {"urls": ["https://example.com/x"], "max_age_s": "120"},
    ]
    for arguments in invalid_cases:
        response = _call_tool(server, "siftlab_scrape_batch", arguments)
        assert response["result"]["isError"] is True, arguments
    assert requests == []


def test_siftlab_list_watches_returns_json():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=[
                {"id": "watch_1", "name": "watch_1", "url": "https://example.com/a", "mode": "auto"},
                {"id": "watch_2", "name": "watch_2", "url": "https://example.com/b", "mode": "dynamic"},
            ],
        )

    server = _make_server(handler)
    response = _call_tool(server, "siftlab_list_watches")
    payload = _tool_payload(response)
    assert payload == [
        {"id": "watch_1", "name": "watch_1", "url": "https://example.com/a", "mode": "auto"},
        {"id": "watch_2", "name": "watch_2", "url": "https://example.com/b", "mode": "dynamic"},
    ]
    assert len(requests) == 1


def test_siftlab_create_watch_returns_json():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            201,
            json={"id": "watch_1", "name": "watch_1", "url": "https://example.com/a", "mode": "auto", "profile_id": None, "wait_for_selector": None},
        )

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_create_watch",
        {"name": "watch_1", "url": "https://example.com/a", "mode": "auto"},
    )
    payload = _tool_payload(response)
    assert payload["id"] == "watch_1"
    assert payload["name"] == "watch_1"
    assert payload["url"] == "https://example.com/a"
    assert payload["mode"] == "auto"
    assert payload["profile_id"] is None
    assert payload["wait_for_selector"] is None
    assert len(requests) == 1


def test_siftlab_delete_watch_returns_json():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"deleted": True, "id": "watch_1"})

    server = _make_server(handler)
    response = _call_tool(server, "siftlab_delete_watch", {"watch_id": "watch_1"})
    payload = _tool_payload(response)
    assert payload["deleted"] is True
    assert payload["id"] == "watch_1"
    assert len(requests) == 1


def test_siftlab_check_watch_returns_json():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            201,
            json={"watch_id": "watch_1", "job": {"id": "job_1", "status": "queued"}},
        )

    server = _make_server(handler)
    response = _call_tool(server, "siftlab_check_watch", {"watch_id": "watch_1"})
    payload = _tool_payload(response)
    assert payload["watch_id"] == "watch_1"
    assert payload["job"]["status"] == "queued"
    assert len(requests) == 1


def test_siftlab_diff_watch_returns_json():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"changed": True, "diff": [{"field": "title", "old": "old", "new": "new"}], "watch": {"id": "watch_1"}},
        )

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_diff_watch",
        {"watch_id": "watch_1", "current_job_id": "job_1"},
    )
    payload = _tool_payload(response)
    assert payload["changed"] is True
    assert payload["diff"] == [{"field": "title", "old": "old", "new": "new"}]
    assert payload["watch"]["id"] == "watch_1"
    assert len(requests) == 1




    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=[
                {"id": "watch_1", "name": "watch_1", "url": "https://example.com/a", "mode": "auto"},
                {"id": "watch_2", "name": "watch_2", "url": "https://example.com/b", "mode": "dynamic"},
            ],
        )

    server = _make_server(handler)
    response = _call_tool(server, "siftlab_list_watches")
    payload = _tool_payload(response)
    assert payload == [
        {"id": "watch_1", "name": "watch_1", "url": "https://example.com/a", "mode": "auto"},
        {"id": "watch_2", "name": "watch_2", "url": "https://example.com/b", "mode": "dynamic"},
    ]
    assert len(requests) == 1


    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            201,
            json={"id": "watch_1", "name": "watch_1", "url": "https://example.com/a", "mode": "auto", "profile_id": None, "wait_for_selector": None},
        )

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_create_watch",
        {"name": "watch_1", "url": "https://example.com/a", "mode": "auto"},
    )
    payload = _tool_payload(response)
    assert payload["id"] == "watch_1"
    assert payload["name"] == "watch_1"
    assert payload["url"] == "https://example.com/a"
    assert payload["mode"] == "auto"
    assert payload["profile_id"] is None
    assert payload["wait_for_selector"] is None
    assert len(requests) == 1


    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"deleted": True, "id": "watch_1"})

    server = _make_server(handler)
    response = _call_tool(server, "siftlab_delete_watch", {"watch_id": "watch_1"})
    payload = _tool_payload(response)
    assert payload["deleted"] is True
    assert payload["id"] == "watch_1"
    assert len(requests) == 1


    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            201,
            json={"watch_id": "watch_1", "job": {"id": "job_1", "status": "queued"}},
        )

    server = _make_server(handler)
    response = _call_tool(server, "siftlab_check_watch", {"watch_id": "watch_1"})
    payload = _tool_payload(response)
    assert payload["watch_id"] == "watch_1"
    assert payload["job"]["status"] == "queued"
    assert len(requests) == 1


    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"changed": True, "diff": [{"field": "title", "old": "old", "new": "new"}], "watch": {"id": "watch_1"}},
        )

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_diff_watch",
        {"watch_id": "watch_1", "current_job_id": "job_1"},
    )
    payload = _tool_payload(response)
    assert payload["changed"] is True
    assert payload["diff"] == [{"field": "title", "old": "old", "new": "new"}]
    assert payload["watch"]["id"] == "watch_1"
    assert len(requests) == 1



