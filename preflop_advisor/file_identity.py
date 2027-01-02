"""Verify streamed file reads across path and descriptor stat implementations."""

from __future__ import annotations

import ctypes
import hashlib
import importlib
import os
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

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
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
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
            if not kernel.GetFileInformationByHandleEx(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):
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


def read_version(path: Path) -> FileVersion | None:
    """Capture a settled Windows version before reading the file."""
    if not WINDOWS:
        return None
    version = file_version(path)
    if version[4] <= 0 or time.time_ns() - max(version[3:]) < 3_000_000_000:
        return None
    return version


def _open_windows_locked(path: Path) -> BinaryIO:
    """Open a Windows file while denying writes and deletion until close."""
    kernel = _windows_file_api()
    handle = kernel.CreateFileW(str(path), 0x80000000, 0x1, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        error = vars(ctypes)["get_last_error"]()
        raise PermissionError(f"Cannot lock file for verification (Windows error {error}): {path}")
    try:
        msvcrt = importlib.import_module("msvcrt")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb")


def read_is_current(
    path: Path,
    path_before: os.stat_result,
    descriptor_before: os.stat_result,
    descriptor_after: os.stat_result,
    digest: str,
    cancelled: Callable[[], bool] | None = None,
    *,
    version_before: FileVersion | None = None,
) -> bool:
    """Check both observations and verify bytes when Windows versions are uncertain.

    Compare each stat API with itself. On Windows, hold a read-only sharing
    lock while checking a settled version or hashing the current bytes.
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
    # A settled ChangeTime captured before the original read avoids a second
    # scan. Check the descriptor identity through the same stat API as well.
    if version_before is not None and version_before[4] > 0:
        with _open_windows_locked(path) as current:
            if (
                stat_version(os.fstat(current.fileno())) == stat_version(descriptor_after)
                and file_version(path) == version_before
                and stat_version(path.stat()) == stat_version(path_after)
            ):
                return True
    # Unknown ChangeTime cannot establish stability. Deny writers and deletion
    # for the entire fallback scan, including the final path check.
    return _path_digest_matches(path, path_after, digest, cancelled)


def _path_digest_matches(
    path: Path, path_after: os.stat_result, digest: str, cancelled: Callable[[], bool] | None
) -> bool:
    """Verify bytes when Windows path and descriptor identities differ."""
    actual = hashlib.sha256()
    remaining = path_after.st_size
    with _open_windows_locked(path) as source:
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
