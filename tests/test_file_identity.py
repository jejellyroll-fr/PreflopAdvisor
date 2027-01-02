import hashlib
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from preflop_advisor import file_identity, sqlite_store


def test_windows_change_time_reads_basic_info_and_falls_back(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    closed = []

    def read_info(handle, kind, output, size):
        assert handle >= 0 and kind == 0 and size == file_identity.ctypes.sizeof(file_identity._FileBasicInfo)
        output._obj.change = 116444736000000123
        return 1

    kernel = SimpleNamespace(CreateFileW=lambda *_: 42, CloseHandle=closed.append, GetFileInformationByHandleEx=read_info)
    monkeypatch.setattr(file_identity, "_windows_file_api", lambda: kernel)
    assert file_identity._windows_change_time(path) == 12300
    assert closed == [42]
    kernel.GetFileInformationByHandleEx = lambda *_: 0
    assert file_identity._windows_change_time(path) is None
    assert closed == [42, 42]


def test_windows_open_writer_fails_closed_even_with_unchanged_timestamps(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    calls = []

    def create_file(*args):
        calls.append(args)
        return file_identity.ctypes.c_void_p(-1).value

    kernel = SimpleNamespace(CreateFileW=create_file)
    monkeypatch.setattr(file_identity, "_windows_file_api", lambda: kernel)
    monkeypatch.setattr(file_identity.ctypes, "get_last_error", lambda: 32, raising=False)
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    with pytest.raises(PermissionError, match="Windows error 32"):
        file_identity.file_version(path)
    assert calls[0][2] & 0x2 == 0  # FILE_SHARE_WRITE is deliberately absent.


def test_windows_file_version_requires_stable_path_stat(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    monkeypatch.setattr(file_identity, "WINDOWS", True)

    def change_during_probe(_):
        path.write_bytes(b"longer content")
        return 123

    monkeypatch.setattr(file_identity, "_windows_change_time", change_during_probe)
    assert file_identity.file_version(path)[4] == -1


@pytest.mark.skipif(os.name != "nt", reason="Windows file metadata API")
def test_native_windows_rejects_an_open_writer(tmp_path):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    with path.open("r+b") as writer:
        writer.write(b"other")
        writer.flush()
        with pytest.raises(PermissionError):
            file_identity.file_version(path)
    assert file_identity.file_version(path)[2] == 5


@pytest.mark.skipif(os.name != "nt", reason="Windows file metadata API")
def test_native_windows_change_time_detects_restored_mtime(tmp_path):
    import time

    path = tmp_path / "source"
    path.write_bytes(b"first")
    original = path.stat()
    before = file_identity.file_version(path)
    if before[4] == -1:
        pytest.skip("Filesystem does not expose Windows ChangeTime")
    time.sleep(0.05)
    path.write_bytes(b"other")
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    after = file_identity.file_version(path)
    assert before[2:4] == after[2:4]
    assert before[4] != after[4]


def different_handle_stat(stat):
    return SimpleNamespace(
        st_dev=stat.st_dev + 1,
        st_ino=stat.st_ino + 1,
        st_size=stat.st_size,
        st_mtime_ns=stat.st_mtime_ns,
        st_ctime_ns=stat.st_ctime_ns,
    )


def test_windows_stat_disagreement_requires_matching_bytes(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    stat = path.stat()
    handle = different_handle_stat(stat)
    digest = hashlib.sha256(b"first").hexdigest()
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    assert file_identity.read_is_current(path, stat, handle, handle, digest)
    assert not file_identity.read_is_current(path, stat, handle, handle, hashlib.sha256(b"other").hexdigest())
    with pytest.raises(InterruptedError):
        file_identity.read_is_current(path, stat, handle, handle, digest, lambda: True)
    monkeypatch.setattr(file_identity, "WINDOWS", False)
    assert not file_identity.read_is_current(path, stat, handle, handle, digest)


def test_windows_fallback_rejects_replaced_path_and_changed_handle(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    stat = path.stat()
    handle = different_handle_stat(stat)
    digest = hashlib.sha256(b"first").hexdigest()
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    assert not file_identity.read_is_current(path, stat, handle, stat, digest)
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"first")
    os.replace(replacement, path)
    assert not file_identity.read_is_current(path, stat, handle, handle, digest)


def test_range_inventory_uses_path_stat_instead_of_cached_directory_entry(tmp_path, monkeypatch):
    path = tmp_path / "0.rng"
    path.write_bytes(b"range")
    entry = SimpleNamespace(
        name=path.name,
        path=str(path),
        is_file=lambda: True,
        stat=lambda: different_handle_stat(path.stat()),
    )
    monkeypatch.setattr(sqlite_store.os, "scandir", lambda _: nullcontext([entry]))
    assert sqlite_store._range_versions(str(tmp_path), ".rng") == {path.name: file_identity.stat_version(path.stat())}


def test_windows_matching_stats_do_not_bypass_content_verification(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    original = path.stat()
    digest = hashlib.sha256(b"first").hexdigest()
    path.write_bytes(b"other")
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    # Simulate Windows reporting identical path and descriptor metadata.
    reported = path.stat()
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    assert not file_identity.read_is_current(path, reported, reported, reported, digest)
    assert file_identity.read_is_current(path, reported, reported, reported, hashlib.sha256(b"other").hexdigest())


def test_windows_rejects_change_time_transition_during_content_verification(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    reported = path.stat()
    digest = hashlib.sha256(b"first").hexdigest()
    versions = iter([(1, 2, 5, 6, 7), (1, 2, 5, 6, 8)])
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "file_version", lambda _: next(versions))
    assert not file_identity.read_is_current(path, reported, reported, reported, digest)


@pytest.mark.skipif(os.name != "nt", reason="Windows file metadata API")
def test_native_windows_read_rejects_rewrite_with_restored_mtime(tmp_path):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    before = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_bytes(b"other")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    reported = path.stat()
    assert not file_identity.read_is_current(path, reported, reported, reported, digest)
