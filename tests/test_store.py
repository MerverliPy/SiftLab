"""TDD tests for lease-based SQLite WAL JobStore and 3-scope API keys."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.auth import generate_api_key, has_scope, hash_api_key, verify_api_key
from app.config import Settings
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


def test_v020_settings_defaults(monkeypatch):
    for var in (
        "MAX_HTTP_RESPONSE_BYTES",
        "MAX_QUEUED_JOBS_PER_KEY",
        "SSRF_PIPE_IDLE_TIMEOUT_S",
        "MAX_EXTRACT_ITEMS",
    ):
        monkeypatch.delenv(var, raising=False)

    settings = Settings.from_env()
    assert settings.max_http_response_bytes == 10_485_760
    assert settings.max_queued_jobs_per_key == 50
    assert settings.ssrf_pipe_idle_timeout_s == 60.0
    assert settings.max_extract_items == 500


def test_migrate_v020_is_idempotent_on_legacy_db(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'auto',
                profile_id TEXT,
                wait_for_selector TEXT,
                status TEXT NOT NULL DEFAULT 'queued',
                locked_by TEXT,
                lease_expires_at TEXT,
                attempt INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                run_after TEXT,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                tier_used TEXT,
                http_status INTEGER,
                duration_ms INTEGER,
                error_summary TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT
            );
            CREATE TABLE job_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                attempt_num INTEGER NOT NULL,
                tier TEXT NOT NULL,
                status_code INTEGER,
                duration_ms INTEGER,
                bytes INTEGER,
                escalation_reason TEXT,
                outcome TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                target_url_pattern TEXT NOT NULL DEFAULT '',
                selectors_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE extraction_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                profile_id TEXT,
                field_name TEXT NOT NULL,
                value TEXT,
                match_mode TEXT NOT NULL,
                similarity REAL NOT NULL DEFAULT 0.0
            );
            CREATE TABLE api_keys (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                scopes_json TEXT NOT NULL,
                last_used_at TEXT,
                revoked_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO jobs (id, url, status, created_at)
            VALUES ('job_legacy', 'https://example.com', 'completed', '2026-12-24T00:00:00+00:00');
            INSERT INTO profiles (id, name, selectors_json, created_at, updated_at)
            VALUES ('prof_legacy', 'legacy', '[]', '2026-12-24T00:00:00+00:00', '2026-12-24T00:00:00+00:00');
            INSERT INTO extraction_results (job_id, profile_id, field_name, value, match_mode, similarity)
            VALUES ('job_legacy', 'prof_legacy', 'title', 'Hello', 'direct', 1.0);
            """
        )
        conn.commit()
    finally:
        conn.close()

    store = SqliteJobStore(db_path)
    store.initialize()
    store.initialize()

    check = sqlite3.connect(db_path)
    try:
        profile_cols = {r[1] for r in check.execute("PRAGMA table_info(profiles)").fetchall()}
        result_cols = {r[1] for r in check.execute("PRAGMA table_info(extraction_results)").fetchall()}
        job_cols = {r[1] for r in check.execute("PRAGMA table_info(jobs)").fetchall()}
        indexes = {r[1] for r in check.execute("PRAGMA index_list(extraction_results)").fetchall()}
        legacy_row = check.execute(
            "SELECT row_index, value FROM extraction_results WHERE job_id = 'job_legacy'"
        ).fetchone()
        legacy_prof = check.execute(
            "SELECT item_selector, item_selector_type FROM profiles WHERE id = 'prof_legacy'"
        ).fetchone()
    finally:
        check.close()

    assert {"item_selector", "item_selector_type"}.issubset(profile_cols)
    assert "row_index" in result_cols
    assert {"parent_job_id", "created_by_key_id"}.issubset(job_cols)
    assert "idx_results_job_row" in indexes
    assert legacy_row == (0, "Hello")
    assert legacy_prof == (None, "css")


def test_save_and_get_extraction_records_repeating_rows(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()
    job = store.create_job("https://example.com/list", mode="http")

    records = [
        {"title": {"value": "Item 0", "match_mode": "direct", "similarity": 1.0}},
        {"title": {"value": "Item 1", "match_mode": "direct", "similarity": 1.0}},
        {"title": {"value": "Item 2", "match_mode": "adaptive_relocated", "similarity": 0.91}},
    ]
    store.save_extraction_records(job["id"], "prof_1", records)

    loaded = store.get_extraction_records(job["id"])
    assert len(loaded) == 3
    assert [r["row_index"] for r in loaded] == [0, 1, 2]
    assert loaded[0]["fields"]["title"]["value"] == "Item 0"
    assert loaded[1]["fields"]["title"]["value"] == "Item 1"
    assert loaded[2]["fields"]["title"]["value"] == "Item 2"
    assert loaded[2]["fields"]["title"]["match_mode"] == "adaptive_relocated"
    assert loaded[2]["fields"]["title"]["similarity"] == 0.91


def test_get_extraction_results_returns_row_zero_only(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()
    job = store.create_job("https://example.com/list", mode="http")

    records = [
        {"title": {"value": "First", "match_mode": "direct", "similarity": 1.0}},
        {"title": {"value": "Second", "match_mode": "direct", "similarity": 1.0}},
        {"title": {"value": "Third", "match_mode": "direct", "similarity": 1.0}},
    ]
    store.save_extraction_records(job["id"], "prof_1", records)

    row0 = store.get_extraction_results(job["id"])
    assert row0 == {"title": {"value": "First", "match_mode": "direct", "similarity": 1.0}}


def test_count_active_jobs_for_key_counts_only_queued_and_running(tmp_path: Path):
    store = SqliteJobStore(tmp_path / "siftlab.db")
    store.initialize()

    j_queued = store.create_job("https://example.com/1", created_by_key_id="key_a")
    j_running = store.create_job("https://example.com/2", created_by_key_id="key_a")
    j_completed = store.create_job("https://example.com/3", created_by_key_id="key_a")
    j_failed = store.create_job("https://example.com/4", created_by_key_id="key_a")
    j_cancelled = store.create_job("https://example.com/5", created_by_key_id="key_a")
    store.create_job("https://example.com/other", created_by_key_id="key_b")
    store.create_job("https://example.com/admin", created_by_key_id=None)

    store.claim_next_job("w1", lease_seconds=60)  # claims j_queued -> running
    store.finish_job(j_completed["id"], status="completed")
    store.finish_job(j_failed["id"], status="failed")
    store.request_cancel(j_cancelled["id"])

    assert store.get_job(j_queued["id"])["status"] == "running"
    assert store.get_job(j_running["id"])["status"] == "queued"
    assert store.count_active_jobs_for_key("key_a") == 2
    assert store.count_active_jobs_for_key("key_b") == 1
    assert store.count_active_jobs_for_key("key_missing") == 0
