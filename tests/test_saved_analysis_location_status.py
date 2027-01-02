"""Location indicators must not trust size and modification time alone."""

import json
import os
import time
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl
from preflop_advisor.reach_report import load_reach_report
from preflop_advisor.saved_analysis_catalog import (
    SECTION,
    save_analysis,
    saved_analyses,
    saved_from_inspection,
    saved_from_reach,
)

from .test_poker_eval_analysis import row, write_rows

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"


@pytest.mark.parametrize("kind", ["jsonl", "reach"])
@pytest.mark.parametrize("replacement_mode", ["replace", "rewrite"])
def test_changed_location_with_same_size_and_mtime_is_changed_after_restart(tmp_path, kind, replacement_mode):
    if kind == "jsonl":
        path = Path(write_rows(tmp_path, [row(0)]))
        entry = saved_from_inspection(inspect_analysis_jsonl(path))
    else:
        path = tmp_path / "reach.json"
        path.write_bytes(GOLDEN.read_bytes())
        entry = saved_from_reach(load_reach_report(path))
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    save_analysis(LayeredConfig(preset, user), entry)
    assert entry.location_status == "available"

    original = path.stat()
    data = path.read_bytes()
    replacement = tmp_path / "replacement" if replacement_mode == "replace" else path
    # Some filesystems coalesce ctime updates within one clock tick. The
    # location indicator is a metadata hint, so exercise a distinct version.
    deadline = time.monotonic() + 3
    while True:
        replacement.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
        if replacement_mode == "replace" or replacement.stat().st_ctime_ns != original.st_ctime_ns:
            break
        if time.monotonic() >= deadline:
            pytest.skip("Filesystem does not expose a changing ctime for in-place writes")
        time.sleep(0.01)
    if replacement_mode == "replace":
        replacement.replace(path)
    (restored,) = saved_analyses(LayeredConfig(preset, user))
    assert restored.location_status == "changed"


def test_old_catalog_entries_without_file_identity_require_rescan(tmp_path):
    path = Path(write_rows(tmp_path, [row(0)]))
    entry = saved_from_inspection(inspect_analysis_jsonl(path))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    raw = json.loads(config.section(SECTION)[entry.key])
    for field in ("file_device", "file_inode", "file_ctime_ns"):
        raw.pop(field, None)
    config.set(SECTION, entry.key, json.dumps(raw))
    (restored,) = saved_analyses(config)
    assert restored.location_status == "unverified"


def test_windows_catalog_detects_same_stat_rewrite_and_requires_rescan_for_old_entries(tmp_path, monkeypatch):
    from dataclasses import replace

    from preflop_advisor import file_identity

    path = Path(write_rows(tmp_path, [row(0)]))
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    change_time = [123]
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: change_time[0])
    entry = saved_from_inspection(inspect_analysis_jsonl(path))
    assert entry.file_change_time_ns == 123
    assert entry.location_status == "available"
    assert replace(entry, file_change_time_ns=None).location_status == "unverified"
    change_time[0] = 124
    assert entry.location_status == "changed"
    change_time[0] = None
    assert entry.location_status == "verification required"


def test_windows_catalog_distinguishes_unavailable_files_from_missing_files(tmp_path, monkeypatch):
    from preflop_advisor import file_identity
    from preflop_advisor.saved_analysis_catalog import _change_time_status

    path = tmp_path / "analysis.jsonl"
    path.write_text("data")
    monkeypatch.setattr(file_identity, "WINDOWS", True)

    def denied(_):
        raise PermissionError("File is open for writing")

    monkeypatch.setattr(file_identity, "file_version", denied)
    assert _change_time_status(path, 123) == "unavailable"
    assert _change_time_status(path, 123, "manifest ") == "manifest unavailable"

    def missing(_):
        raise FileNotFoundError(path)

    monkeypatch.setattr(file_identity, "file_version", missing)
    assert _change_time_status(path, 123) == "missing"


def test_fresh_windows_scan_without_change_time_can_verify_publication(tmp_path, monkeypatch):
    from dataclasses import replace

    from preflop_advisor import file_identity
    from preflop_advisor.saved_analysis_catalog import saved_from_publication
    from preflop_advisor.saved_analysis_dialog import _publication_repository
    from preflop_advisor.strategy_generation import GenerationError, pin_saved_generation

    from .publication_fixtures import declaration, publish, setup_source

    source = setup_source(tmp_path)
    repository = tmp_path / "repository"
    publish(source, repository, declaration(source))
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: None)
    entry = saved_from_publication(repository)
    assert entry.file_change_time_ns == -1
    assert entry.location_status == "verification required"
    assert entry.explorer_unavailable_reason is None
    assert _publication_repository(entry) == repository
    assert replace(entry, file_change_time_ns=None).location_status == "unverified"
    generation, _ = pin_saved_generation(entry.path, entry.artifact_sha256)
    assert generation.generation_id == entry.evidence["Generation"]
    manifest = Path(entry.path)
    manifest.write_bytes(manifest.read_bytes() + b" ")
    with pytest.raises(GenerationError, match="differs"):
        pin_saved_generation(entry.path, entry.artifact_sha256)
