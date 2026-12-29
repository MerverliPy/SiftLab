"""Shared pytest fixtures for SiftLab test isolation."""

from __future__ import annotations

from collections import namedtuple

import pytest

_DiskUsage = namedtuple("_DiskUsage", ("total", "used", "free"))
_DEFAULT_DISK_USAGE = _DiskUsage(
    total=20 * 1024**3,
    used=1 * 1024**3,
    free=19 * 1024**3,
)


@pytest.fixture(autouse=True)
def _default_sufficient_disk_space(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tmp_path tests passing on small /tmp tmpfs mounts (e.g. 512 MiB).

    Patches ``app.artifacts.shutil.disk_usage`` rather than setting
    ``MIN_FREE_DISK_BYTES=0`` globally so production default tests
    (``Settings.from_env().min_free_disk_bytes == 5_368_709_120``) and explicit
    low-disk HTTP 507 tests (which monkeypatch ``has_free_space`` or
    ``disk_usage`` directly) stay unmasked.
    """
    monkeypatch.setattr(
        "app.artifacts.shutil.disk_usage",
        lambda _path: _DEFAULT_DISK_USAGE,
    )
