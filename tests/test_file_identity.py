import hashlib
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from preflop_advisor import file_identity, sqlite_store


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
    assert sqlite_store._range_versions(str(tmp_path), ".rng") == {
        path.name: file_identity.stat_version(path.stat())
    }
