#!/usr/bin/env python3
"""Opt-in baseline soak/burst checker for SiftLab (never runs in CI).

Reads SIFTLAB_BASE_URL and SIFTLAB_API_KEY strictly from environment variables.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import Counter
from typing import Any

import httpx


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[idx], 1)


def _poll_job(
    client: httpx.Client,
    job_id: str,
    poll_timeout_s: float,
    submitted_at: float | None = None,
) -> tuple[dict[str, Any], float]:
    poll_start = time.monotonic()
    origin = submitted_at if submitted_at is not None else poll_start
    deadline = poll_start + poll_timeout_s
    delay = 0.25
    last: dict[str, Any] = {}
    while True:
        resp = client.get(f"/api/v1/jobs/{job_id}")
        resp.raise_for_status()
        last = resp.json()
        if last.get("status") in {"completed", "failed", "blocked", "cancelled"}:
            return last, (time.monotonic() - origin) * 1000.0
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"status": "timeout", "id": job_id}, (time.monotonic() - origin) * 1000.0
        time.sleep(min(delay, remaining))
        delay = min(delay * 2.0, 2.0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a bounded soak burst against SiftLab.")
    parser.add_argument("--count", type=int, default=20, help="Number of jobs to submit (default: 20)")
    parser.add_argument("--target-url", required=True, help="Target URL for synthetic jobs")
    parser.add_argument("--mode", choices=("http", "mixed"), default="http", help="Job mode mix")
    parser.add_argument("--poll-timeout", type=float, default=60.0, help="Per-job poll timeout in seconds")
    args = parser.parse_args()

    base_url = (os.getenv("SIFTLAB_BASE_URL") or "").rstrip("/")
    api_key = (os.getenv("SIFTLAB_API_KEY") or "").strip()
    if not base_url or not api_key:
        print("Error: SIFTLAB_BASE_URL and SIFTLAB_API_KEY must be set in environment.", file=sys.stderr)
        return 2

    headers = {"Authorization": f"Bearer {api_key}"}
    outcomes: Counter[str] = Counter()
    latencies_ms: list[float] = []
    submitted_jobs: list[tuple[str, float]] = []

    with httpx.Client(base_url=base_url, headers=headers, timeout=30.0) as client:
        for i in range(max(1, args.count)):
            mode = "dynamic" if (args.mode == "mixed" and i % 5 == 0) else "http"
            submitted_at = time.monotonic()
            resp = client.post("/api/v1/jobs", json={"url": args.target_url, "mode": mode})
            if resp.status_code != 201:
                outcomes[f"create_http_{resp.status_code}"] += 1
                continue
            submitted_jobs.append((resp.json()["id"], submitted_at))

        for job_id, submitted_at in submitted_jobs:
            job, elapsed_ms = _poll_job(client, job_id, args.poll_timeout, submitted_at=submitted_at)
            outcomes[str(job.get("status", "unknown"))] += 1
            latencies_ms.append(elapsed_ms)

        stats_resp = client.get("/api/v1/stats")
        stats_after = stats_resp.json() if stats_resp.status_code == 200 else {"error_status": stats_resp.status_code}

    summary = {
        "count_requested": args.count,
        "count_created": len(submitted_jobs),
        "mode": args.mode,
        "target_url": args.target_url,
        "outcomes": dict(sorted(outcomes.items())),
        "p95_ms": _p95(latencies_ms),
        "stats_after": stats_after,
    }
    print(json.dumps(summary, indent=2))
    non_completed = sum(count for status, count in outcomes.items() if status != "completed")
    return 0 if non_completed == 0 and len(submitted_jobs) == args.count else 1


if __name__ == "__main__":
    raise SystemExit(main())
