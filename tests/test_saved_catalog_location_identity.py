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
