"""Verify streamed file reads across path and descriptor stat implementations."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from pathlib import Path

WINDOWS = os.name == "nt"
FileVersion = tuple[int, int, int, int, int]


def stat_version(stat: os.stat_result) -> FileVersion:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def read_is_current(
    path: Path,
    path_before: os.stat_result,
    descriptor_before: os.stat_result,
    descriptor_after: os.stat_result,
    digest: str,
    cancelled: Callable[[], bool] | None = None,
) -> bool:
    """Check both observations and verify bytes if Windows stat APIs disagree.

    The path and handle APIs can expose different file identifiers or timestamps.
    Compare each API with itself, then independently hash the path if their
    results disagree. Never accept a path replacement or changed bytes.
    """
    path_after = path.stat()
    if stat_version(path_before) != stat_version(path_after):
        return False
    if stat_version(descriptor_before) != stat_version(descriptor_after):
        return False
    if stat_version(descriptor_after) == stat_version(path_after):
        return True
    if not WINDOWS or descriptor_after.st_size != path_after.st_size:
        return False
    return _path_digest_matches(path, path_after, digest, cancelled)


def _path_digest_matches(
    path: Path, path_after: os.stat_result, digest: str, cancelled: Callable[[], bool] | None
) -> bool:
    """Verify bytes when Windows path and descriptor identities differ."""
    actual = hashlib.sha256()
    remaining = path_after.st_size
    with path.open("rb") as source:
        while True:
            if cancelled is not None and cancelled():
                raise InterruptedError("File verification cancelled")
            chunk = source.read(min(1024 * 1024, remaining + 1))
            if not chunk:
                break
            remaining -= len(chunk)
            if remaining < 0:
                return False
            actual.update(chunk)
    return remaining == 0 and actual.hexdigest() == digest and stat_version(path.stat()) == stat_version(path_after)
