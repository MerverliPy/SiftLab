"""TDD tests for lease-based SQLite WAL JobStore and 3-scope API keys."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.auth import generate_api_key, has_scope, hash_api_key, verify_api_key
from app.store import SqliteJobStore


def test_store_enables_wal_and_busy_timeout(tmp_path: Path):
    db_path = tmp_path / "siftlab.db"
    store = SqliteJobStore(db_path)
    store.initialize()

    conn = sqlite3.connect(db_path)
    try:
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert journal.lower() == "wal"
        assert timeout >= 5000
    finally:
        conn.close()


def test_claim_next_job_uses_exclusive_lease(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()
    job = store.create_job("https://example.com", mode="auto")

    claimed_a = store.claim_next_job("worker-a", lease_seconds=60)
    claimed_b = store.claim_next_job("worker-b", lease_seconds=60)

    assert claimed_a is not None
    assert claimed_a["id"] == job["id"]
    assert claimed_a["status"] == "running"
    assert claimed_a["locked_by"] == "worker-a"
    assert claimed_a["attempt"] == 1
    assert claimed_a["lease_expires_at"] is not None
    assert claimed_b is None


def test_reclaim_expired_leases_recovers_after_sigkill(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()
    job = store.create_job("https://example.com/slow", mode="dynamic", max_attempts=2)

    claimed = store.claim_next_job("dead-worker", lease_seconds=10)
    assert claimed is not None

    future = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    reclaimed = store.reclaim_expired_leases(now_iso=future)
    assert reclaimed == 1

    after = store.get_job(job["id"])
    assert after is not None
    assert after["status"] == "queued"
    assert after["locked_by"] is None
    assert after["lease_expires_at"] is None

    # Exhaust attempts -> second expiry marks failed
    claimed_2 = store.claim_next_job("dead-worker-2", lease_seconds=10, now_iso=future)
    assert claimed_2 is not None
    assert claimed_2["attempt"] == 2
    future2 = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    store.reclaim_expired_leases(now_iso=future2)
    final = store.get_job(job["id"])
    assert final is not None
    assert final["status"] == "failed"


def test_request_cancel_sets_flag_and_cancels_queued(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()
    queued = store.create_job("https://example.com/q")
    assert store.request_cancel(queued["id"]) is True
    assert store.get_job(queued["id"])["status"] == "cancelled"

    running = store.create_job("https://example.com/r")
    store.claim_next_job("worker-1", lease_seconds=60)
    assert store.request_cancel(running["id"]) is True
    updated = store.get_job(running["id"])
    assert updated["cancel_requested"] == 1


def test_api_key_hashing_and_scopes(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()

    raw_key, prefix, key_hash = generate_api_key()
    assert raw_key.startswith("sfl_")
    assert hash_api_key(raw_key) == key_hash
    assert verify_api_key(raw_key, key_hash) is True

    created = store.create_api_key("ci-bot", prefix, key_hash, ["jobs:read", "jobs:write"])
    record = store.lookup_api_key(key_hash)
    assert record is not None
    assert record["id"] == created["id"]
    assert has_scope(record["scopes"], "jobs:read") is True
    assert has_scope(record["scopes"], "profiles:write") is False

    store.revoke_api_key(created["id"])
    assert store.lookup_api_key(key_hash) is None


def test_profile_crud_single_record(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()

    selectors = [
        {"name": "title", "selector": "h1", "type": "css", "adaptive": True, "required": True},
        {"name": "price", "selector": ".price", "type": "css", "adaptive": True, "required": False},
    ]
    prof = store.create_profile("product-page", "Flat product fields", "example.com", selectors)
    fetched = store.get_profile(prof["id"])
    assert fetched is not None
    assert fetched["name"] == "product-page"
    assert len(fetched["selectors"]) == 2
    assert store.delete_profile(prof["id"]) is True
    assert store.get_profile(prof["id"]) is None
