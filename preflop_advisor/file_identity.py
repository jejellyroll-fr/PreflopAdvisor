"""Verify streamed file reads across path and descriptor stat implementations."""

from __future__ import annotations

import ctypes
import hashlib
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
def _windows_file_api() -> Any:
    kernel = vars(ctypes)["WinDLL"]("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    reader = kernel.GetFileInformationByHandleEx
    reader.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    reader.restype = ctypes.c_int
    return kernel


def _windows_change_time(path: Path) -> int | None:
    """Probe ChangeTime while denying concurrent writers to the file."""
    try:
        kernel = _windows_file_api()
        # Windows only guarantees timestamps after writing handles close. A read
        # handle that denies writes detects an outstanding writer even if the
        # timestamps have not changed yet. Allow deletion for normal replacement.
        handle = kernel.CreateFileW(str(path), 0x80000000, 0x1 | 0x4, None, 3, 0x80, None)
        if handle == ctypes.c_void_p(-1).value:
            error = vars(ctypes)["get_last_error"]()
            raise PermissionError(f"Cannot verify file while it is in use (Windows error {error}): {path}")
        try:
            info = _FileBasicInfo()
            # FileBasicInfo is 0. FILETIME counts 100 ns ticks since 1601.
            if not kernel.GetFileInformationByHandleEx(
                handle, 0, ctypes.byref(info), ctypes.sizeof(info)
            ):
                return None
            return (info.change - 116444736000000000) * 100 if info.change > 116444736000000000 else None
        finally:
            kernel.CloseHandle(handle)
    except PermissionError:
        raise
    except (AttributeError, KeyError, OSError):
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
    if not WINDOWS:
        return stat_version(descriptor_after) == stat_version(path_after)
    if descriptor_after.st_size != path_after.st_size:
        return False
    # Windows path and descriptor stat can both report the same creation time
    # after a same-size rewrite with restored mtime. Matching stat values do
    # not establish that the bytes read still belong to the current path.
    version = file_version(path)
    return _path_digest_matches(path, path_after, digest, cancelled) and file_version(path) == version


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
