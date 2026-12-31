"""Atomic filesystem ArtifactStore (tmp -> os.replace, never SQLite BLOBs)."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

DISK_LOW_ERROR = "Insufficient free disk space under /data"


class FileArtifactStore:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def disk_usage(self) -> dict[str, int]:
        usage = shutil.disk_usage(self.base_dir)
        return {
            "used_bytes": int(usage.used),
            "free_bytes": int(usage.free),
            "total_bytes": int(usage.total),
        }

    def has_free_space(self, min_free_bytes: int) -> bool:
        return self.disk_usage()["free_bytes"] >= min_free_bytes

    def _job_dir(self, job_id: str) -> Path:
        safe = "".join(ch for ch in job_id if ch.isalnum() or ch in {"_", "-"})
        if not safe:
            raise ValueError(f"Invalid job_id: {job_id!r}")
        return self.base_dir / safe

    def save_text(self, job_id: str, filename: str, content: str) -> str:
        target_dir = self._job_dir(job_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / Path(filename).name
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=target_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(content)
            os.replace(tmp_name, target_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return str(target_path)

    def read_text(self, job_id: str, filename: str) -> str | None:
        path = self._job_dir(job_id) / Path(filename).name
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    def read_slice(
        self,
        job_id: str,
        filename: str,
        offset: int = 0,
        max_bytes: int | None = None,
    ) -> tuple[bytes, int, bool] | None:
        path = self._job_dir(job_id) / Path(filename).name
        if not path.is_file():
            return None
        total_bytes = path.stat().st_size
        start = min(max(0, offset), total_bytes)
        with path.open("rb") as fh:
            fh.seek(start)
            chunk = fh.read() if max_bytes is None else fh.read(max(0, max_bytes))
        end = total_bytes if max_bytes is None else offset + max_bytes
        truncated = end < total_bytes
        return chunk, total_bytes, truncated

    def sweep_expired(
        self,
        retention_days: int,
        protected_job_ids: set[str] | None = None,
    ) -> int:
        cutoff = time.time() - (retention_days * 86400)
        protected = protected_job_ids or set()
        removed = 0
        if not self.base_dir.exists():
            return 0
        for entry in self.base_dir.iterdir():
            if not entry.is_dir():
                continue
            if entry.name in protected:
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry)
                    removed += 1
            except OSError:
                continue
        return removed
