"""Lease-based SQLite WAL JobStore with BEGIN IMMEDIATE transactions."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit


def _normalize_url(url: str) -> str:
    """Canonicalize scheme/host casing, default ports, and empty paths."""
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        hostname = (parts.hostname or "").lower()
        if not scheme and not hostname:
            return url
        try:
            port = parts.port
        except ValueError:
            port = None
        is_default_port = (scheme == "http" and port == 80) or (
            scheme == "https" and port == 443
        )
        host = f"[{hostname}]" if ":" in hostname else hostname
        netloc = host if port is None or is_default_port else f"{host}:{port}"
        path = parts.path or "/"
        query = f"?{parts.query}" if parts.query else ""
        return f"{scheme}://{netloc}{path}{query}"
    except ValueError:
        return url


def _normalize_hostname(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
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
CREATE INDEX IF NOT EXISTS idx_jobs_status_run_after ON jobs(status, run_after, created_at);

CREATE TABLE IF NOT EXISTS job_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    attempt_num INTEGER NOT NULL,
    tier TEXT NOT NULL,
    status_code INTEGER,
    duration_ms INTEGER,
    bytes INTEGER,
    escalation_reason TEXT,
    outcome TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_attempts_job_id ON job_attempts(job_id);

CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    target_url_pattern TEXT NOT NULL DEFAULT '',
    selectors_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extraction_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    profile_id TEXT,
    field_name TEXT NOT NULL,
    value TEXT,
    match_mode TEXT NOT NULL,
    similarity REAL NOT NULL DEFAULT 0.0,
    FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_results_job_id ON extraction_results(job_id);

CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    scopes_json TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class SqliteJobStore:
    """Single-writer SQLite WAL store designed for uvicorn --workers 1."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA wal_autocheckpoint=1000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
            self._migrate_v020(conn)
        finally:
            conn.close()

    @staticmethod
    def _migrate_v020(conn: sqlite3.Connection) -> None:
        migrations: dict[str, list[tuple[str, str]]] = {
            "profiles": [
                ("item_selector", "TEXT DEFAULT NULL"),
                ("item_selector_type", "TEXT NOT NULL DEFAULT 'css'"),
            ],
            "extraction_results": [
                ("row_index", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "jobs": [
                ("parent_job_id", "TEXT DEFAULT NULL"),
                ("created_by_key_id", "TEXT DEFAULT NULL"),
            ],
        }
        for table, columns in migrations.items():
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col_name, col_def in columns:
                if col_name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_results_job_row ON extraction_results(job_id, row_index)"
        )

    def create_job(
        self,
        url: str,
        mode: str = "auto",
        profile_id: str | None = None,
        wait_for_selector: str | None = None,
        max_attempts: int = 3,
        created_by_key_id: str | None = None,
    ) -> dict[str, Any]:
        job_id = _new_id("job")
        now = _utc_now()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO jobs (id, url, mode, profile_id, wait_for_selector, status, max_attempts, run_after, created_at, created_by_key_id)
                VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)
                """,
                (job_id, url, mode, profile_id, wait_for_selector, max_attempts, now, now, created_by_key_id),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row)

    def count_active_jobs_for_key(self, key_id: str) -> int:
        with self._read_conn() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE created_by_key_id = ? AND status IN ('queued', 'running')",
                    (key_id,),
                ).fetchone()[0]
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            return dict(row)

    def list_jobs(self, limit: int = 50, status: str | None = None) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def job_stats(self) -> dict[str, Any]:
        with self._read_conn() as conn:
            active = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')"
            ).fetchone()[0]
            completed = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'completed'"
            ).fetchone()[0]
            blocked = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'blocked'"
            ).fetchone()[0]
            http_done = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'completed' AND tier_used = 'http'"
            ).fetchone()[0]
            http_pct = round((http_done / completed) * 100) if completed else 0
            return {
                "active": active,
                "completed": completed,
                "blocked": blocked,
                "http_pct": http_pct,
            }

    def gate_telemetry(self, days: int = 7) -> dict[str, Any]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT j.status, j.tier_used, j.url, j.created_at,
                       COALESCE(k.name, 'admin_ui') AS client_name
                FROM jobs j
                LEFT JOIN api_keys k ON k.id = j.created_by_key_id
                WHERE j.created_at >= ?
                """,
                (cutoff,),
            ).fetchall()
            adaptive_relocations = conn.execute(
                "SELECT COUNT(*) FROM extraction_results WHERE match_mode = 'adaptive_relocated'"
            ).fetchone()[0]
            adaptive_missing = conn.execute(
                "SELECT COUNT(*) FROM extraction_results WHERE match_mode = 'missing'"
            ).fetchone()[0]

        by_status: Counter[str] = Counter()
        by_tier: Counter[str] = Counter()
        by_client: Counter[str] = Counter()
        url_counts: Counter[str] = Counter()
        burst_counts: Counter[tuple[str, str]] = Counter()

        for row in rows:
            by_status[row["status"]] += 1
            by_tier[row["tier_used"] or "none"] += 1
            by_client[row["client_name"]] += 1
            url_counts[_normalize_url(row["url"])] += 1

            hostname = _normalize_hostname(row["url"])
            if hostname:
                created_at = row["created_at"]
                try:
                    parsed = datetime.fromisoformat(created_at)
                    if parsed.tzinfo is not None:
                        parsed = parsed.astimezone(timezone.utc)
                    day = parsed.date().isoformat()
                except (TypeError, ValueError):
                    day = str(created_at)[:10]
                burst_counts[(hostname, day)] += 1

        return {
            "window_days": days,
            "total_jobs": len(rows),
            "by_status": dict(sorted(by_status.items())),
            "by_tier": dict(sorted(by_tier.items())),
            "by_client": dict(sorted(by_client.items())),
            "repeated_urls": sum(1 for count in url_counts.values() if count >= 2),
            "same_domain_burst_days": [
                {"domain": domain, "day": day, "count": count}
                for (domain, day), count in sorted(
                    burst_counts.items(), key=lambda item: (item[0][1], item[0][0])
                )
                if count > 10
            ],
            "adaptive_relocations_total": int(adaptive_relocations),
            "adaptive_missing_total": int(adaptive_missing),
        }

    def claim_next_job(
        self, worker_id: str, lease_seconds: int = 90, now_iso: str | None = None
    ) -> dict[str, Any] | None:
        now_dt = datetime.fromisoformat(now_iso) if now_iso else datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_exp = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._write_tx() as conn:
            row = conn.execute(
                """
                SELECT id FROM jobs
                WHERE status = 'queued' AND (run_after IS NULL OR run_after <= ?)
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if row is None:
                return None
            job_id = row["id"]
            conn.execute(
                """
                UPDATE jobs
                SET status = 'running',
                    locked_by = ?,
                    lease_expires_at = ?,
                    attempt = attempt + 1,
                    started_at = COALESCE(started_at, ?)
                WHERE id = ? AND status = 'queued'
                """,
                (worker_id, lease_exp, now, job_id),
            )
            claimed = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(claimed) if claimed else None

    def renew_lease(
        self,
        job_id: str,
        worker_id: str,
        lease_seconds: int = 90,
        now_iso: str | None = None,
    ) -> bool:
        now_dt = datetime.fromisoformat(now_iso) if now_iso else datetime.now(timezone.utc)
        lease_exp = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._write_tx() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET lease_expires_at = ?
                WHERE id = ? AND status = 'running' AND locked_by = ?
                """,
                (lease_exp, job_id, worker_id),
            )
            return cur.rowcount > 0

    def reclaim_expired_leases(self, now_iso: str | None = None) -> int:
        now = now_iso or _utc_now()
        with self._write_tx() as conn:
            cur_failed = conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    locked_by = NULL,
                    lease_expires_at = NULL,
                    error_summary = COALESCE(error_summary, 'Lease expired after max attempts'),
                    finished_at = ?
                WHERE status = 'running' AND lease_expires_at IS NOT NULL
                  AND lease_expires_at <= ? AND attempt >= max_attempts
                """,
                (now, now),
            )
            cur_requeued = conn.execute(
                """
                UPDATE jobs
                SET status = 'queued',
                    locked_by = NULL,
                    lease_expires_at = NULL,
                    run_after = ?,
                    error_summary = 'Reclaimed expired lease after crash/timeout'
                WHERE status = 'running' AND lease_expires_at IS NOT NULL
                  AND lease_expires_at <= ? AND attempt < max_attempts
                """,
                (now, now),
            )
            return cur_failed.rowcount + cur_requeued.rowcount

    def request_cancel(self, job_id: str) -> bool:
        now = _utc_now()
        with self._write_tx() as conn:
            row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return False
            if row["status"] == "queued":
                conn.execute(
                    "UPDATE jobs SET status = 'cancelled', cancel_requested = 1, finished_at = ? WHERE id = ?",
                    (now, job_id),
                )
                return True
            if row["status"] == "running":
                conn.execute(
                    "UPDATE jobs SET cancel_requested = 1 WHERE id = ?",
                    (job_id,),
                )
                return True
            return False

    def record_attempt(self, job_id: str, attempt_data: dict[str, Any]) -> None:
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO job_attempts (
                    job_id, attempt_num, tier, status_code, duration_ms, bytes, escalation_reason, outcome, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    attempt_data.get("attempt_num", 1),
                    attempt_data["tier"],
                    attempt_data.get("status_code"),
                    attempt_data.get("duration_ms"),
                    attempt_data.get("bytes"),
                    attempt_data.get("escalation_reason"),
                    attempt_data.get("outcome", "succeeded"),
                    _utc_now(),
                ),
            )

    def get_attempts(self, job_id: str) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM job_attempts WHERE job_id = ? ORDER BY attempt_num ASC, id ASC",
                (job_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_extraction_results(
        self, job_id: str, profile_id: str | None, fields: dict[str, dict[str, Any]]
    ) -> None:
        self.save_extraction_records(job_id, profile_id, [fields])

    def save_extraction_records(
        self,
        job_id: str,
        profile_id: str | None,
        records: list[dict[str, dict[str, Any]]],
    ) -> None:
        with self._write_tx() as conn:
            conn.execute("DELETE FROM extraction_results WHERE job_id = ?", (job_id,))
            for row_index, fields in enumerate(records):
                for name, info in fields.items():
                    conn.execute(
                        """
                        INSERT INTO extraction_results (
                            job_id, profile_id, row_index, field_name, value, match_mode, similarity
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            job_id,
                            profile_id,
                            row_index,
                            name,
                            info.get("value"),
                            info.get("match_mode", "missing"),
                            float(info.get("similarity", 0.0)),
                        ),
                    )

    def get_extraction_records(self, job_id: str) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT row_index, field_name, value, match_mode, similarity
                FROM extraction_results
                WHERE job_id = ?
                ORDER BY row_index ASC, id ASC
                """,
                (job_id,),
            ).fetchall()
        grouped: dict[int, dict[str, dict[str, Any]]] = {}
        for r in rows:
            idx = int(r["row_index"])
            grouped.setdefault(idx, {})[r["field_name"]] = {
                "value": r["value"],
                "match_mode": r["match_mode"],
                "similarity": r["similarity"],
            }
        return [{"row_index": idx, "fields": grouped[idx]} for idx in sorted(grouped)]

    def get_extraction_results(self, job_id: str) -> dict[str, dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT field_name, value, match_mode, similarity
                FROM extraction_results
                WHERE job_id = ? AND row_index = 0
                """,
                (job_id,),
            ).fetchall()
            return {
                r["field_name"]: {
                    "value": r["value"],
                    "match_mode": r["match_mode"],
                    "similarity": r["similarity"],
                }
                for r in rows
            }

    def finish_job(
        self,
        job_id: str,
        status: str,
        tier_used: str | None = None,
        http_status: int | None = None,
        duration_ms: int | None = None,
        error_summary: str | None = None,
        worker_id: str | None = None,
    ) -> bool:
        with self._write_tx() as conn:
            if worker_id is not None:
                cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?,
                        locked_by = NULL,
                        lease_expires_at = NULL,
                        tier_used = COALESCE(?, tier_used),
                        http_status = COALESCE(?, http_status),
                        duration_ms = COALESCE(?, duration_ms),
                        error_summary = ?,
                        finished_at = ?
                    WHERE id = ? AND locked_by = ?
                    """,
                    (status, tier_used, http_status, duration_ms, error_summary, _utc_now(), job_id, worker_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?,
                        locked_by = NULL,
                        lease_expires_at = NULL,
                        tier_used = COALESCE(?, tier_used),
                        http_status = COALESCE(?, http_status),
                        duration_ms = COALESCE(?, duration_ms),
                        error_summary = ?,
                        finished_at = ?
                    WHERE id = ?
                    """,
                    (status, tier_used, http_status, duration_ms, error_summary, _utc_now(), job_id),
                )
            return cur.rowcount > 0

    def requeue_job(
        self,
        job_id: str,
        delay_seconds: float,
        error_summary: str | None = None,
        worker_id: str | None = None,
        respect_max_attempts: bool = False,
    ) -> bool:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        run_after = (now_dt + timedelta(seconds=delay_seconds)).isoformat()
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT attempt, max_attempts, locked_by FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return False
            if worker_id is not None and row["locked_by"] != worker_id:
                return False
            if respect_max_attempts and int(row["attempt"]) >= int(row["max_attempts"]):
                summary = f"{error_summary or 'Requeue limit'} (max attempts exceeded)"
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        locked_by = NULL,
                        lease_expires_at = NULL,
                        error_summary = ?,
                        finished_at = ?
                    WHERE id = ?
                    """,
                    (summary, now, job_id),
                )
                return False
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'queued',
                    locked_by = NULL,
                    lease_expires_at = NULL,
                    run_after = ?,
                    error_summary = ?
                WHERE id = ?
                """,
                (run_after, error_summary, job_id),
            )
            return cur.rowcount > 0

    def sweep_expired_jobs(self, retention_days: int, now_iso: str | None = None) -> int:
        if retention_days <= 0:
            return 0
        now_dt = (
            datetime.fromisoformat(now_iso)
            if now_iso is not None
            else datetime.now(timezone.utc)
        )
        cutoff = (now_dt - timedelta(days=retention_days)).isoformat()
        statuses = ("completed", "failed", "blocked", "cancelled")
        placeholders = ",".join("?" for _ in statuses)
        where_sql = (
            f"status IN ({placeholders}) AND COALESCE(finished_at, created_at) < ?"
        )
        params = (*statuses, cutoff)
        with self._write_tx() as conn:
            conn.execute(
                f"DELETE FROM job_attempts WHERE job_id IN "
                f"(SELECT id FROM jobs WHERE {where_sql})",
                params,
            )
            conn.execute(
                f"DELETE FROM extraction_results WHERE job_id IN "
                f"(SELECT id FROM jobs WHERE {where_sql})",
                params,
            )
            cur = conn.execute(
                f"DELETE FROM jobs WHERE {where_sql}",
                params,
            )
            return cur.rowcount

    # --- Profiles (single-record flat fields in v0.1.0) ---
    def create_profile(
        self,
        name: str,
        description: str,
        target_url_pattern: str,
        selectors: list[dict[str, Any]],
        item_selector: str | None = None,
        item_selector_type: str = "css",
    ) -> dict[str, Any]:
        profile_id = _new_id("prof")
        now = _utc_now()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO profiles (
                    id, name, description, target_url_pattern, selectors_json,
                    item_selector, item_selector_type, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    name,
                    description,
                    target_url_pattern,
                    json.dumps(selectors),
                    item_selector,
                    item_selector_type,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
            return self._deserialize_profile(row)

    def update_profile(
        self,
        profile_id: str,
        name: str,
        description: str,
        target_url_pattern: str,
        selectors: list[dict[str, Any]],
        item_selector: str | None = None,
        item_selector_type: str = "css",
    ) -> dict[str, Any] | None:
        now = _utc_now()
        with self._write_tx() as conn:
            cur = conn.execute(
                """
                UPDATE profiles
                SET name = ?, description = ?, target_url_pattern = ?, selectors_json = ?,
                    item_selector = ?, item_selector_type = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    description,
                    target_url_pattern,
                    json.dumps(selectors),
                    item_selector,
                    item_selector_type,
                    now,
                    profile_id,
                ),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
            return self._deserialize_profile(row)

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
            return self._deserialize_profile(row) if row else None

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute("SELECT * FROM profiles ORDER BY updated_at DESC").fetchall()
            return [self._deserialize_profile(r) for r in rows]

    def delete_profile(self, profile_id: str) -> bool:
        with self._write_tx() as conn:
            cur = conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            return cur.rowcount > 0

    @staticmethod
    def _deserialize_profile(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["selectors"] = json.loads(data.pop("selectors_json"))
        return data

    # --- API keys (SHA-256 hashed, 3 scopes) ---
    def create_api_key(
        self, name: str, key_prefix: str, key_hash: str, scopes: list[str]
    ) -> dict[str, Any]:
        key_id = _new_id("key")
        now = _utc_now()
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO api_keys (id, name, key_prefix, key_hash, scopes_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (key_id, name, key_prefix, key_hash, json.dumps(scopes), now),
            )
            row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
            data = dict(row)
            data["scopes"] = json.loads(data.pop("scopes_json"))
            data.pop("key_hash", None)
            return data

    def lookup_api_key(self, key_hash: str) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM api_keys WHERE key_hash = ? AND revoked_at IS NULL",
                (key_hash,),
            ).fetchone()
            if row is None:
                return None
            data = dict(row)
            data["scopes"] = json.loads(data.pop("scopes_json"))
            return data

    def touch_api_key(self, key_id: str) -> None:
        with self._write_tx() as conn:
            conn.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (_utc_now(), key_id))

    def list_api_keys(self) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT id, name, key_prefix, scopes_json, last_used_at, revoked_at, created_at "
                "FROM api_keys ORDER BY created_at DESC"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["scopes"] = json.loads(d.pop("scopes_json"))
                out.append(d)
            return out

    def revoke_api_key(self, key_id: str) -> bool:
        with self._write_tx() as conn:
            cur = conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (_utc_now(), key_id),
            )
            return cur.rowcount > 0

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._read_conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, _utc_now()),
            )
