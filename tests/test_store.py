"""TDD tests for lease-based SQLite WAL JobStore and 3-scope API keys."""

from __future__ import annotations

import json
import sqlite3
import time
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

    check = sqlite3.connect(db_path)
    try:
        tables = {
            r[0]
            for r in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    finally:
        check.close()
    assert "revoked_sessions" in tables


def test_revoked_sessions_persist_and_sweep_expired(tmp_path: Path):
    db_path = tmp_path / "siftlab.db"
    store = SqliteJobStore(db_path)
    store.initialize()

    now = int(time.time())
    store.revoke_session_jti("jti-live", now + 3600)
    store.revoke_session_jti("jti-expired", now - 10)

    assert store.is_session_jti_revoked("jti-live") is True
    assert store.is_session_jti_revoked("jti-expired") is False
    assert store.is_session_jti_revoked("jti-unknown") is False

    reopened = SqliteJobStore(db_path)
    reopened.initialize()
    assert reopened.is_session_jti_revoked("jti-live") is True

    assert reopened.sweep_expired_revoked_sessions(now_ts=now) == 1
    assert reopened.is_session_jti_revoked("jti-live") is True

    check = sqlite3.connect(db_path)
    try:
        rows = check.execute("SELECT jti FROM revoked_sessions").fetchall()
    finally:
        check.close()
    assert rows == [("jti-live",)]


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


def _age_job(db_path: Path, job_id: str, days: int) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (old, job_id))
        conn.commit()
    finally:
        conn.close()


def test_gate_telemetry_windowed_status_tier_and_client_breakdowns(tmp_path: Path):
    db_path = tmp_path / "siftlab.db"
    store = SqliteJobStore(db_path)
    store.initialize()
    raw, prefix, key_hash = generate_api_key()
    key = store.create_api_key("ci-bot", prefix, key_hash, ["jobs:read", "jobs:write"])

    j1 = store.create_job("https://example.com/a", created_by_key_id=key["id"])
    store.finish_job(j1["id"], status="completed", tier_used="http")
    j2 = store.create_job("https://example.com/b", created_by_key_id=key["id"])
    store.finish_job(j2["id"], status="failed", tier_used="dynamic")
    j3 = store.create_job("https://example.com/c", created_by_key_id=None)
    store.finish_job(j3["id"], status="blocked", tier_used="dynamic")
    j4 = store.create_job("https://example.com/d", created_by_key_id=None)
    old = store.create_job("https://example.com/old", created_by_key_id=key["id"])
    store.finish_job(old["id"], status="completed", tier_used="stealth")
    _age_job(db_path, old["id"], days=8)

    telemetry = store.gate_telemetry(days=7)

    assert telemetry["window_days"] == 7
    assert telemetry["total_jobs"] == 4
    assert telemetry["by_status"] == {
        "completed": 1,
        "failed": 1,
        "blocked": 1,
        "queued": 1,
    }
    assert telemetry["by_tier"]["http"] == 1
    assert telemetry["by_tier"]["dynamic"] == 2
    assert sum(telemetry["by_tier"].values()) == 4
    assert "stealth" not in telemetry["by_tier"]
    assert telemetry["by_client"] == {"ci-bot": 2, "admin_ui": 2}
    assert j4["status"] == "queued"


def test_gate_telemetry_repeated_urls_and_same_domain_burst_normalization(tmp_path: Path):
    db_path = tmp_path / "siftlab.db"
    store = SqliteJobStore(db_path)
    store.initialize()
    today = datetime.now(timezone.utc).date().isoformat()

    for i in range(11):
        store.create_job(f"https://Example.COM:443/items/{i}")
    for i in range(10):
        store.create_job(f"https://ten.example.com/items/{i}")

    store.create_job("http://Dup.Example.ORG:80/dup")
    store.create_job("http://dup.example.org/dup")
    store.create_job("https://dup.example.org/unique")

    for _ in range(11):
        old = store.create_job("https://old.example.net/same")
        _age_job(db_path, old["id"], days=8)

    telemetry = store.gate_telemetry(days=7)

    assert telemetry["total_jobs"] == 24
    assert telemetry["repeated_urls"] == 1
    assert telemetry["same_domain_burst_days"] == [
        {"domain": "example.com", "day": today, "count": 11}
    ]


def test_gate_telemetry_adaptive_totals_and_no_key_secret_leakage(tmp_path: Path):
    db_path = tmp_path / "siftlab.db"
    store = SqliteJobStore(db_path)
    store.initialize()
    raw_key, prefix, key_hash = generate_api_key()
    key = store.create_api_key("adaptive-client", prefix, key_hash, ["jobs:read"])

    current = store.create_job("https://example.com/list", created_by_key_id=key["id"])
    store.save_extraction_records(
        current["id"],
        "prof_1",
        [
            {
                "title": {"value": "A", "match_mode": "adaptive_relocated", "similarity": 0.8},
                "price": {"value": "1", "match_mode": "direct", "similarity": 1.0},
            },
            {
                "title": {"value": "B", "match_mode": "adaptive_relocated", "similarity": 0.9},
                "price": {"value": None, "match_mode": "missing", "similarity": 0.0},
            },
        ],
    )
    old = store.create_job("https://example.com/old-list", created_by_key_id=key["id"])
    store.save_extraction_records(
        old["id"],
        "prof_1",
        [
            {
                "title": {"value": "Old", "match_mode": "adaptive_relocated", "similarity": 0.7},
                "price": {"value": None, "match_mode": "missing", "similarity": 0.0},
            }
        ],
    )
    _age_job(db_path, old["id"], days=8)

    telemetry = store.gate_telemetry(days=7)
    serialized = json.dumps(telemetry)

    assert telemetry["total_jobs"] == 1
    assert telemetry["by_client"] == {"adaptive-client": 1}
    assert telemetry["adaptive_relocations_total"] == 3
    assert telemetry["adaptive_missing_total"] == 2
    assert raw_key not in serialized
    assert key_hash not in serialized
    assert prefix not in serialized
    assert "key_hash" not in serialized


def _age_job_terminal_timestamps(db_path: Path, job_id: str, days: int) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            UPDATE jobs
            SET created_at = ?,
                started_at = CASE WHEN started_at IS NOT NULL THEN ? ELSE NULL END,
                finished_at = CASE WHEN finished_at IS NOT NULL THEN ? ELSE NULL END
            WHERE id = ?
            """,
            (old, old, old, job_id),
        )
        conn.commit()
    finally:
        conn.close()


def test_sweep_expired_jobs_deletes_only_old_terminal_jobs_and_cascades(tmp_path: Path):
    db_path = tmp_path / "siftlab.db"
    store = SqliteJobStore(db_path)
    store.initialize()

    old_running = store.create_job("https://example.com/old-running", mode="http")
    claimed = store.claim_next_job("worker-1", lease_seconds=60)
    assert claimed is not None and claimed["id"] == old_running["id"]
    _age_job_terminal_timestamps(db_path, old_running["id"], days=120)

    old_queued = store.create_job("https://example.com/old-queued", mode="http")
    _age_job_terminal_timestamps(db_path, old_queued["id"], days=120)

    old_terminal_ids: list[str] = []
    for status in ("completed", "failed", "blocked", "cancelled"):
        job = store.create_job(f"https://example.com/old-{status}", mode="http")
        if status == "cancelled":
            assert store.request_cancel(job["id"]) is True
        else:
            assert store.finish_job(job["id"], status=status) is True
        store.record_attempt(
            job["id"],
            {"attempt_num": 1, "tier": "http", "status_code": 200, "outcome": status},
        )
        store.save_extraction_records(
            job["id"],
            None,
            [{"title": {"value": status, "match_mode": "direct", "similarity": 1.0}}],
        )
        _age_job_terminal_timestamps(db_path, job["id"], days=120)
        old_terminal_ids.append(job["id"])

    recent_completed = store.create_job("https://example.com/recent-completed", mode="http")
    assert store.finish_job(recent_completed["id"], status="completed") is True
    store.record_attempt(
        recent_completed["id"],
        {"attempt_num": 1, "tier": "http", "status_code": 200, "outcome": "completed"},
    )
    store.save_extraction_records(
        recent_completed["id"],
        None,
        [{"title": {"value": "recent", "match_mode": "direct", "similarity": 1.0}}],
    )

    removed = store.sweep_expired_jobs(90)

    assert removed == 4
    for job_id in old_terminal_ids:
        assert store.get_job(job_id) is None
        assert store.get_attempts(job_id) == []
        assert store.get_extraction_records(job_id) == []

    assert store.get_job(old_running["id"])["status"] == "running"
    assert store.get_job(old_queued["id"])["status"] == "queued"
    assert store.get_job(recent_completed["id"])["status"] == "completed"
    assert len(store.get_attempts(recent_completed["id"])) == 1
    assert len(store.get_extraction_records(recent_completed["id"])) == 1

    preserved_old_terminal = store.create_job("https://example.com/preserved", mode="http")
    assert store.finish_job(preserved_old_terminal["id"], status="completed") is True
    _age_job_terminal_timestamps(db_path, preserved_old_terminal["id"], days=500)

    assert store.sweep_expired_jobs(0) == 0
    assert store.get_job(preserved_old_terminal["id"]) is not None


def test_settings_job_retention_days_default_and_zero_disable(monkeypatch):
    monkeypatch.delenv("JOB_RETENTION_DAYS", raising=False)
    assert Settings.from_env().job_retention_days == 90

    monkeypatch.setenv("JOB_RETENTION_DAYS", "0")
    assert Settings.from_env().job_retention_days == 0

    monkeypatch.setenv("JOB_RETENTION_DAYS", "-5")
    assert Settings.from_env().job_retention_days == 0
