"""Catalog identities distinguish content and location across restarts."""

import shutil

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl
from preflop_advisor.saved_analysis_catalog import filter_analyses, save_analysis, saved_analyses, saved_from_inspection

from .test_poker_eval_analysis import row, write_rows


def test_same_named_reports_keep_content_and_location_identity_after_restart(tmp_path):
    folders = [tmp_path / name for name in ("first", "copy", "different")]
    for folder in folders:
        folder.mkdir()
    original = write_rows(folders[0], [row(0)])
    shutil.copyfile(original, folders[1] / "analysis.jsonl")
    write_rows(folders[2], [row(0), row(1)])

    entries = [saved_from_inspection(inspect_analysis_jsonl(folder / "analysis.jsonl")) for folder in folders]
    assert entries[0].artifact_sha256 == entries[1].artifact_sha256
    assert entries[0].artifact_sha256 != entries[2].artifact_sha256
    assert len({entry.key for entry in entries}) == 3

    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    for entry in reversed(entries):
        save_analysis(config, entry)
    expected = sorted(entries, key=lambda entry: (entry.context_hash, entry.artifact_sha256, entry.path))
    reopened = LayeredConfig(preset, user)
    assert saved_analyses(reopened) == expected
    assert filter_analyses(saved_analyses(reopened), {}, "analysis.jsonl") == expected

    # Rescanning one location updates its entry without merging its identical copy.
    rescanned = saved_from_inspection(inspect_analysis_jsonl(folders[0] / "analysis.jsonl"))
    save_analysis(reopened, rescanned)
    assert saved_analyses(LayeredConfig(preset, user)) == expected


def test_verified_location_compares_handle_and_path_identity_portably(tmp_path, monkeypatch):
    import hashlib
    import os
    from types import SimpleNamespace

    from preflop_advisor import file_identity
    from preflop_advisor import saved_analysis_catalog as catalog

    path = tmp_path / "report"
    path.write_bytes(b"report")
    original_fstat = os.fstat

    def windows_fstat(fd):
        stat = original_fstat(fd)
        return SimpleNamespace(
            st_dev=stat.st_dev + 1,
            st_ino=stat.st_ino + 1,
            st_size=stat.st_size,
            st_mtime_ns=stat.st_mtime_ns,
            st_ctime_ns=stat.st_ctime_ns,
        )

    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "_open_windows_locked", lambda path: path.open("rb"))
    monkeypatch.setattr(catalog.os, "fstat", windows_fstat)
    result, _ = catalog._verified_location(path, hashlib.sha256(b"report").hexdigest(), 100, None)
    assert catalog._file_version(result) == catalog._file_version(path.stat())
