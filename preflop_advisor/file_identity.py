"""Verify streamed file reads across path and descriptor stat implementations."""

from __future__ import annotations

import ctypes
import hashlib
import importlib
import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

WINDOWS = os.name == "nt"
FileVersion = tuple[int, int, int, int, int]


class _FileBasicInfo(ctypes.Structure):
    _fields_ = [
        ("creation", ctypes.c_int64),
        ("access", ctypes.c_int64),
        ("write", ctypes.c_int64),
        ("change", ctypes.c_int64),
        ("attributes", ctypes.c_uint32),
    ]


@lru_cache(maxsize=1)
def _windows_basic_info_reader() -> Any:
    kernel = vars(ctypes)["WinDLL"]("kernel32", use_last_error=True)
    reader = kernel.GetFileInformationByHandleEx
    reader.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    reader.restype = ctypes.c_int
    return reader


def _windows_change_time(path: Path) -> int | None:
    """Read Windows ChangeTime, which Python's Windows ctime may not expose."""
    try:
        get_handle = importlib.import_module("msvcrt").get_osfhandle
        with path.open("rb") as source:
            info = _FileBasicInfo()
            # FileBasicInfo is 0. FILETIME counts 100 ns ticks since 1601.
            if not _windows_basic_info_reader()(
                get_handle(source.fileno()), 0, ctypes.byref(info), ctypes.sizeof(info)
            ):
                return None
            return (info.change - 116444736000000000) * 100 if info.change > 116444736000000000 else None
    except (AttributeError, ImportError, KeyError, OSError):
        return None


def file_version(path: Path) -> FileVersion:
    """Use Windows ChangeTime when available, otherwise require content checks."""
    before = stat_version(path.stat())
    if not WINDOWS:
        return before
    change = _windows_change_time(path)
    after = stat_version(path.stat())
    # -1 means the filesystem could not provide a trustworthy change time.
    return (*after[:4], change if change is not None and before == after else -1)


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
