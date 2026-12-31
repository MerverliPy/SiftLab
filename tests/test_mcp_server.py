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
    "siftlab_list_changes",
    "siftlab_get_stats",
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


@pytest.mark.parametrize("mode", ["", False, 0, [], "invalid"])
def test_create_watch_rejects_invalid_mode_without_request(mode):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    server = _make_server(handler)
    result = _call_tool(
        server,
        "siftlab_create_watch",
        {"name": "watch", "url": "https://example.com/", "mode": mode},
    )
    assert result["result"]["isError"] is True
    assert requests == []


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



def test_list_changes_omits_missing_watch_filter_and_stats_passes_through():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/v1/changes":
            return httpx.Response(200, json=[{"id": "change_1"}])
        return httpx.Response(200, json={"jobs": 7})

    server = _make_server(handler)
    assert _tool_payload(_call_tool(server, "siftlab_list_changes")) == [{"id": "change_1"}]
    assert requests[0].method == "GET"
    assert dict(requests[0].url.params) == {"limit": "50"}
    assert _tool_payload(_call_tool(server, "siftlab_get_stats")) == {"jobs": 7}
    assert requests[1].method == "GET"
    assert requests[1].url.path == "/api/v1/stats"


def test_list_changes_forwards_filter_and_validates_inputs():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[])

    server = _make_server(handler)
    _tool_payload(_call_tool(server, "siftlab_list_changes", {"limit": 9, "watch_id": "watch_1"}))
    assert dict(requests[0].url.params) == {"limit": "9", "watch_id": "watch_1"}
    _tool_payload(_call_tool(server, "siftlab_list_changes", {"watch_id": None}))
    assert dict(requests[1].url.params) == {"limit": "50"}
    for arguments in ({"limit": 0}, {"limit": 201}, {"limit": True}, {"watch_id": 7}):
        assert _call_tool(server, "siftlab_list_changes", arguments)["result"]["isError"] is True
    assert len(requests) == 2


def test_stdio_tool_call_log_excludes_arguments():
    server = _make_server(lambda request: httpx.Response(200, json={"id": "job_1"}))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "siftlab_get_job", "arguments": {"job_id": "private-marker"}},
    }
    stdout, stderr = io.StringIO(), io.StringIO()
    server.run(io.StringIO(json.dumps(message) + "\n"), stdout, stderr)
    assert "siftlab_get_job" in stderr.getvalue()
    assert "private-marker" not in stderr.getvalue()
    assert json.loads(stdout.getvalue())["id"] == 1


def test_stdio_parse_error_does_not_log_input():
    server = _make_server(lambda request: httpx.Response(500))
    stdout, stderr = io.StringIO(), io.StringIO()
    server.run(io.StringIO('{"secret":"private-marker"\n'), stdout, stderr)
    assert json.loads(stdout.getvalue())["error"]["code"] == -32700
    assert "parse error" in stderr.getvalue()
    assert "private-marker" not in stderr.getvalue()


@pytest.mark.parametrize("artifact", [["html"], [], False, 0, None, ""])
def test_get_artifact_rejects_invalid_artifact_as_tool_error(artifact):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    server = _make_server(handler)
    result = _call_tool(server, "siftlab_get_artifact", {"job_id": "job_1", "artifact": artifact})
    assert result["result"]["isError"] is True
    assert requests == []


def test_get_job_returns_status_trace_and_extracted_data():
    requests: list[httpx.Request] = []
    job = {
        "id": "job_42",
        "status": "failed",
        "url": "https://example.com/job",
        "mode": "auto",
        "error_summary": "boom",
        "attempts": [{"attempt_num": 1, "tier": "http", "status_code": 500}],
        "fields": {"title": {"value": "X", "match_mode": "direct", "similarity": 1.0}},
        "items": [
            {
                "row_index": 0,
                "fields": {
                    "title": {"value": "X", "match_mode": "direct", "similarity": 1.0}
                },
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert request.url.path == "/api/v1/jobs/job_42"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        return httpx.Response(200, json=job)

    server = _make_server(handler)
    payload = _tool_payload(_call_tool(server, "siftlab_get_job", {"job_id": "job_42"}))
    assert payload == job
    assert len(requests) == 1


def test_get_artifact_defaults_to_32768_bytes_and_surfaces_truncation_headers():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        if request.url.path == "/api/v1/jobs/job_1/artifacts/markdown":
            assert request.url.params["max_bytes"] == "32768"
            assert request.url.params["offset"] == "0"
            return httpx.Response(
                200,
                text="first chunk",
                headers={
                    "X-SiftLab-Truncated": "true",
                    "X-SiftLab-Total-Bytes": "99999",
                },
            )
        if request.url.path == "/api/v1/jobs/job_1/artifacts/html":
            assert request.url.params["max_bytes"] == "128"
            assert request.url.params["offset"] == "64"
            return httpx.Response(
                200,
                text="<html>",
                headers={
                    "X-SiftLab-Truncated": "false",
                    "X-SiftLab-Total-Bytes": "71",
                },
            )
        raise AssertionError(f"Unexpected request: {request.url}")

    server = _make_server(handler)

    default_payload = _tool_payload(
        _call_tool(server, "siftlab_get_artifact", {"job_id": "job_1"})
    )
    assert default_payload == {
        "job_id": "job_1",
        "artifact": "markdown",
        "offset": 0,
        "max_bytes": 32768,
        "text": "first chunk",
        "truncated": True,
        "total_bytes": 99999,
    }

    explicit_payload = _tool_payload(
        _call_tool(
            server,
            "siftlab_get_artifact",
            {
                "job_id": "job_1",
                "artifact": "html",
                "max_bytes": 128,
                "offset": 64,
            },
        )
    )
    assert explicit_payload["artifact"] == "html"
    assert explicit_payload["offset"] == 64
    assert explicit_payload["max_bytes"] == 128
    assert explicit_payload["truncated"] is False
    assert explicit_payload["total_bytes"] == 71
    assert len(requests) == 2


def test_profile_read_and_save_create_and_patch():
    requests: list[httpx.Request] = []
    selectors = [
        {
            "name": "title",
            "selector": "h3",
            "type": "css",
            "adaptive": True,
            "required": False,
        }
    ]
    stored_profile = {
        "id": "prof_1",
        "name": "listing",
        "description": "",
        "target_url_pattern": "",
        "selectors": selectors,
        "item_selector": ".card",
        "item_selector_type": "css",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        if request.method == "GET" and request.url.path == "/api/v1/profiles":
            return httpx.Response(200, json=[stored_profile])
        if request.method == "GET" and request.url.path == "/api/v1/profiles/prof_1":
            return httpx.Response(200, json=stored_profile)
        if request.method == "POST" and request.url.path == "/api/v1/profiles":
            return httpx.Response(201, json=stored_profile)
        if request.method == "PATCH" and request.url.path == "/api/v1/profiles/prof_1":
            return httpx.Response(200, json=stored_profile)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    server = _make_server(handler)

    listed = _tool_payload(_call_tool(server, "siftlab_list_profiles"))
    assert listed == [stored_profile]

    fetched = _tool_payload(
        _call_tool(server, "siftlab_get_profile", {"profile_id": "prof_1"})
    )
    assert fetched == stored_profile

    created = _tool_payload(
        _call_tool(
            server,
            "siftlab_save_profile",
            {
                "name": "listing",
                "description": "Product listings",
                "target_url_pattern": "https://shop.example.com/*",
                "selectors": selectors,
                "item_selector": ".card",
            },
        )
    )
    assert created == stored_profile
    post_request = requests[2]
    assert post_request.method == "POST"
    assert json.loads(post_request.content.decode()) == {
        "name": "listing",
        "description": "Product listings",
        "target_url_pattern": "https://shop.example.com/*",
        "selectors": selectors,
        "item_selector": ".card",
        "item_selector_type": "css",
    }

    updated = _tool_payload(
        _call_tool(
            server,
            "siftlab_save_profile",
            {
                "name": "listing",
                "description": "Updated listings",
                "target_url_pattern": "https://shop.example.com/v2/*",
                "selectors": selectors,
                "item_selector": ".card",
                "item_selector_type": "xpath",
                "profile_id": "prof_1",
            },
        )
    )
    assert updated == stored_profile
    patch_request = requests[3]
    assert patch_request.method == "PATCH"
    assert patch_request.url.path == "/api/v1/profiles/prof_1"
    assert json.loads(patch_request.content.decode()) == {
        "name": "listing",
        "description": "Updated listings",
        "target_url_pattern": "https://shop.example.com/v2/*",
        "selectors": selectors,
        "item_selector": ".card",
        "item_selector_type": "xpath",
    }

    omitted = _tool_payload(
        _call_tool(
            server,
            "siftlab_save_profile",
            {
                "name": "listing",
                "selectors": selectors,
                "profile_id": "prof_1",
            },
        )
    )
    assert omitted == stored_profile
    omitted_request = requests[4]
    assert omitted_request.method == "PATCH"
    assert json.loads(omitted_request.content.decode()) == {
        "name": "listing",
        "selectors": selectors,
    }

    cleared = _tool_payload(
        _call_tool(
            server,
            "siftlab_save_profile",
            {
                "name": "listing",
                "selectors": selectors,
                "item_selector": None,
                "profile_id": "prof_1",
            },
        )
    )
    assert cleared == stored_profile
    cleared_request = requests[5]
    assert cleared_request.method == "PATCH"
    assert json.loads(cleared_request.content.decode()) == {
        "name": "listing",
        "selectors": selectors,
        "item_selector": None,
    }

    null_optional = _tool_payload(
        _call_tool(
            server,
            "siftlab_save_profile",
            {
                "name": "listing",
                "description": None,
                "target_url_pattern": None,
                "selectors": selectors,
                "profile_id": "prof_1",
            },
        )
    )
    assert null_optional == stored_profile
    null_request = requests[6]
    assert json.loads(null_request.content.decode()) == {
        "name": "listing",
        "selectors": selectors,
    }


def test_siftlab_delete_profile_calls_delete_endpoint():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "DELETE" and request.url.path == "/api/v1/profiles/prof_1":
            return httpx.Response(200, json={"deleted": True, "id": "prof_1"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    server = _make_server(handler)
    payload = _tool_payload(
        _call_tool(server, "siftlab_delete_profile", {"profile_id": "prof_1"})
    )
    assert payload == {"deleted": True, "id": "prof_1"}
    assert len(requests) == 1

    missing = _call_tool(server, "siftlab_delete_profile", {})
    assert missing["result"]["isError"] is True
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("status_code", "detail"),
    [
        (401, "Invalid or revoked API key"),
        (403, "Missing required scope: jobs:write"),
        (429, "Per-key queued job limit exceeded"),
    ],
)
def test_auth_and_rate_limit_errors_pass_through_as_tool_errors(
    status_code: int, detail: str
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"detail": detail})

    server = _make_server(handler)
    response = _call_tool(
        server,
        "siftlab_scrape",
        {"url": "https://example.com/page"},
    )
    assert "error" not in response
    result = response["result"]
    assert result["isError"] is True
    assert result["status"] == status_code
    assert result["detail"] == detail
    text = result["content"][0]["text"]
    assert str(status_code) in text
    assert detail in text


def test_stdio_loop_keeps_stdout_json_only_and_logs_to_stderr():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "Invalid or revoked API key"})

    server = _make_server(handler)
    lines = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {},
            }
        ),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "this is not valid json",
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "siftlab_get_job",
                    "arguments": {"job_id": "job_x"},
                },
            }
        ),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
    ]
    stdin = io.StringIO("\n".join(lines) + "\n")
    stdout = io.StringIO()
    stderr = io.StringIO()

    server.run(stdin, stdout, stderr)

    stderr_text = stderr.getvalue()
    assert stderr_text.strip()
    assert "parse error" in stderr_text.lower()

    stdout_text = stdout.getvalue()
    output_lines = [line for line in stdout_text.splitlines() if line]
    assert len(output_lines) == 4
    assert "[siftlab-mcp]" not in stdout_text
    decoded = [json.loads(line) for line in output_lines]
    assert [message.get("id") for message in decoded] == [1, None, 2, 3]
    for message in decoded:
        assert message["jsonrpc"] == "2.0"
    parse_error = decoded[1]
    assert parse_error["error"]["code"] == -32700
    tool_error = decoded[2]["result"]
    assert tool_error["isError"] is True
    assert tool_error["status"] == 401
    assert decoded[3]["result"]["tools"]


def test_create_client_sets_base_url_and_bearer_authorization():
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("Authorization", "")
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[])

    with create_client(
        BASE_URL + "/",
        API_KEY,
        transport=httpx.MockTransport(handler),
    ) as client:
        response = client.get("/api/v1/profiles")
        assert response.status_code == 200

    assert seen["authorization"] == f"Bearer {API_KEY}"
    assert seen["url"] == f"{BASE_URL}/api/v1/profiles"


def test_tools_list_includes_v030_parity_tools_and_attr_schema():
    server = _make_server(lambda req: httpx.Response(500))
    listed = server.handle_message({"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
    assert listed is not None
    by_name = {tool["name"]: tool for tool in listed["result"]["tools"]}
    assert EXPECTED_TOOLS.issubset(by_name.keys())
    save_props = by_name["siftlab_save_profile"]["inputSchema"]["properties"]
    save_sel_props = save_props["selectors"]["items"]["properties"]
    lab_sel_props = by_name["siftlab_lab_test"]["inputSchema"]["properties"]["selectors"]["items"]["properties"]
    assert "attr" in save_sel_props
    assert "attr" in lab_sel_props
    assert "preview_max_bytes" in by_name["siftlab_scrape"]["inputSchema"]["properties"]
    assert "description" in save_props
    assert "target_url_pattern" in save_props
    list_props = by_name["siftlab_list_jobs"]["inputSchema"]["properties"]
    assert {"search", "offset", "parent_job_id"}.issubset(list_props)
    assert "siftlab_delete_profile" in by_name
    assert "profile_id" in by_name["siftlab_delete_profile"]["inputSchema"]["properties"]


def test_siftlab_lab_test_posts_to_lab_endpoint_with_attr_and_auto_save_false_default():
    captured: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append((request.method, request.url.path, body))
        if body.get("auto_save"):
            return httpx.Response(403, json={"detail": "Missing required scope: profiles:write"})
        return httpx.Response(
            200,
            json={
                "job_id": body["job_id"],
                "fields": {"link": {"value": "/item/1", "match_mode": "direct", "similarity": 1.0}},
                "items": [],
                "item_count": 0,
                "item_selector": body.get("item_selector"),
                "metadata": {"json_ld": [], "open_graph": {}, "canonical_url": None, "truncated": False},
            },
        )

    server = _make_server(handler)
    selectors = [{"name": "link", "selector": "a.p", "type": "css", "attr": "href"}]
    payload = _tool_payload(
        _call_tool(
            server,
            "siftlab_lab_test",
            {
                "job_id": "job_99",
                "selectors": selectors,
                "item_selector": ".card",
                "profile_key": "prof_1",
            },
        )
    )
    assert payload["fields"]["link"]["value"] == "/item/1"
    assert captured[0] == (
        "POST",
        "/api/v1/lab/test",
        {
            "job_id": "job_99",
            "selectors": selectors,
            "item_selector": ".card",
            "item_selector_type": "css",
            "profile_key": "prof_1",
            "auto_save": False,
        },
    )

    err_resp = _call_tool(
        server,
        "siftlab_lab_test",
        {"job_id": "job_99", "selectors": selectors, "auto_save": True},
    )
    assert err_resp["result"]["isError"] is True
    assert err_resp["result"]["status"] == 403


def test_siftlab_list_jobs_and_cancel_job():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET" and request.url.path == "/api/v1/jobs":
            return httpx.Response(200, json=[{"id": "job_1", "status": "completed"}])
        if request.method == "POST" and request.url.path == "/api/v1/jobs/job_1/cancel":
            return httpx.Response(200, json={"cancelled": True, "id": "job_1"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    server = _make_server(handler)
    listed = _tool_payload(
        _call_tool(
            server,
            "siftlab_list_jobs",
            {
                "limit": 10,
                "status": "completed",
                "search": "alpha",
                "offset": 5,
                "parent_job_id": "batch_1",
            },
        )
    )
    assert listed == [{"id": "job_1", "status": "completed"}]
    assert requests[0].url.params["limit"] == "10"
    assert requests[0].url.params["status"] == "completed"
    assert requests[0].url.params["search"] == "alpha"
    assert requests[0].url.params["offset"] == "5"
    assert requests[0].url.params["parent_job_id"] == "batch_1"

    cancelled = _tool_payload(_call_tool(server, "siftlab_cancel_job", {"job_id": "job_1"}))
    assert cancelled == {"cancelled": True, "id": "job_1"}

    for bad_args in (
        {"limit": 0},
        {"limit": 201},
        {"status": "bogus"},
        {"offset": -1},
        {"search": 123},
        {"parent_job_id": 123},
    ):
        bad = _call_tool(server, "siftlab_list_jobs", bad_args)
        assert bad["result"]["isError"] is True


def test_siftlab_scrape_respects_preview_max_bytes_and_rejects_out_of_range():
    artifact_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            return httpx.Response(201, json={"id": "job_p"})
        if request.method == "GET" and request.url.path == "/api/v1/jobs/job_p":
            return httpx.Response(
                200,
                json={"id": "job_p", "url": "https://example.com", "mode": "auto", "status": "completed"},
            )
        if request.method == "GET" and request.url.path == "/api/v1/jobs/job_p/artifacts/markdown":
            artifact_calls.append(request.url.params["max_bytes"])
            return httpx.Response(
                200,
                text="full markdown preview",
                headers={"X-SiftLab-Truncated": "false", "X-SiftLab-Total-Bytes": "21"},
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    _, fake_sleep, fake_mono = _make_fake_clock()
    server = _make_server(handler, sleep=fake_sleep, monotonic=fake_mono)

    large = _tool_payload(
        _call_tool(server, "siftlab_scrape", {"url": "https://example.com", "preview_max_bytes": 16384})
    )
    assert large["markdown_preview"] == "full markdown preview"
    assert artifact_calls == ["16384"]

    zero = _tool_payload(
        _call_tool(server, "siftlab_scrape", {"url": "https://example.com", "preview_max_bytes": 0})
    )
    assert zero["markdown_preview"] == ""
    assert artifact_calls == ["16384"]

    too_big = _call_tool(server, "siftlab_scrape", {"url": "https://example.com", "preview_max_bytes": 65536})
    assert too_big["result"]["isError"] is True

