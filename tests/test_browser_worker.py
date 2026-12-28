"""TDD tests for isolated browser-worker auth, 429 backpressure, deadline, and cancel."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.browser_client import HttpBrowserClient
from browser_worker.server import create_worker_app
from browser_worker.worker_proc import compute_child_timeouts


def test_worker_rejects_missing_or_wrong_token():
    app = create_worker_app(worker_token="secret-tok", max_browsers=2)
    client = TestClient(app)

    assert client.get("/internal/health").status_code == 401
    assert client.get("/internal/health", headers={"X-Worker-Token": "wrong"}).status_code == 401
    ok = client.get("/internal/health", headers={"X-Worker-Token": "secret-tok"})
    assert ok.status_code == 200
    assert ok.json()["max_browsers"] == 2


def test_worker_returns_429_when_concurrency_saturated():
    async def slow_runner(**kwargs):
        await asyncio.sleep(0.4)
        return {
            "ok": True,
            "status_code": 200,
            "final_url": kwargs["url"],
            "html": "<html><body>ok</body></html>",
            "duration_ms": 400,
        }

    app = create_worker_app(worker_token="secret-tok", max_browsers=1, fetch_runner=slow_runner)
    client = TestClient(app)
    headers = {"X-Worker-Token": "secret-tok"}

    import threading

    results = []

    def fire(job_id: str):
        resp = client.post(
            "/internal/fetch",
            headers=headers,
            json={"job_id": job_id, "url": "https://example.com", "tier": "dynamic", "deadline_ms": 2000},
        )
        results.append(resp)

    t1 = threading.Thread(target=fire, args=("j1",))
    t2 = threading.Thread(target=fire, args=("j2",))
    t1.start()
    import time
    time.sleep(0.05)
    t2.start()
    t1.join()
    t2.join()

    statuses = sorted(r.status_code for r in results)
    assert statuses == [200, 429]
    too_many = next(r for r in results if r.status_code == 429)
    assert "Retry-After" in too_many.headers


def test_worker_cancel_endpoint_returns_json():
    app = create_worker_app(worker_token="secret-tok", max_browsers=2)
    client = TestClient(app)
    resp = client.delete("/internal/fetch/missing-job", headers={"X-Worker-Token": "secret-tok"})
    assert resp.status_code == 200
    assert resp.json() == {"cancelled": False, "job_id": "missing-job"}


def test_compute_child_timeouts_scales_with_deadline_ms():
    assert compute_child_timeouts(10000) == (7000, 3000)

    goto_45s, selector_45s = compute_child_timeouts(45000)
    assert (goto_45s, selector_45s) == (31500, 13500)
    assert goto_45s <= 35000
    assert selector_45s <= 15000

    for deadline_ms in (2000, 3000, 5000, 10000, 25000, 45000, 60000):
        goto_ms, selector_ms = compute_child_timeouts(deadline_ms)
        assert goto_ms > 0
        assert selector_ms > 0
        assert goto_ms + selector_ms <= deadline_ms


@pytest.mark.asyncio
async def test_browser_client_enforces_deadline_margin():
    client = HttpBrowserClient(
        base_url="http://browser-worker:8001",
        worker_token="secret-tok",
        app_http_timeout_s=55,
        worker_hard_deadline_s=45,
    )
    assert client.worker_hard_deadline_s < client.app_http_timeout_s
