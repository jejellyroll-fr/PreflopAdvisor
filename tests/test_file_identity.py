import hashlib
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from preflop_advisor import file_identity, sqlite_store


def test_windows_change_time_reads_basic_info_and_falls_back(tmp_path, monkeypatch):
    path = tmp_path / "source"
    path.write_bytes(b"first")
    monkeypatch.setattr(
        file_identity,
        "importlib",
        SimpleNamespace(import_module=lambda _: SimpleNamespace(get_osfhandle=lambda fd: fd)),
    )

    def read_info(handle, kind, output, size):
        assert handle >= 0 and kind == 0 and size == file_identity.ctypes.sizeof(file_identity._FileBasicInfo)
        output._obj.change = 116444736000000123
        return 1

    monkeypatch.setattr(file_identity, "_windows_basic_info_reader", lambda: read_info)
    assert file_identity._windows_change_time(path) == 12300
    monkeypatch.setattr(file_identity, "_windows_basic_info_reader", lambda: lambda *_: 0)
    assert file_identity._windows_change_time(path) is None
    assert file_identity._windows_change_time(tmp_path / "missing") is None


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
