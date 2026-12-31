import json
from dataclasses import asdict, replace

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl
from preflop_advisor.saved_analysis_catalog import SECTION, save_analysis, saved_analyses, saved_from_inspection
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

from .test_poker_eval_analysis import row, write_rows


@pytest.mark.parametrize(
    "corruption",
    [
        {"context_hash": None},
        {"path": []},
        {"path": "bad\0path"},
        {"path": "bad\ud800path"},
        {"dimensions": None},
        {"dimensions": {"board": []}},
        {"evidence": []},
        {"evidence": {"quality": float("nan")}},
        {"contexts": [None]},
        {"contexts": [{"board": 12}]},
        {"rows": "1"},
        {"rows_with_ev": -1},
        {"file_size": -1},
        {"file_mtime_ns": 10**400},
        {"kind": "published strategy generation"},
    ],
)
def test_corrupt_catalog_records_do_not_break_valid_entries_or_the_dialog(tmp_path, qtbot, corruption):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    save_analysis(config, entry)
    other = replace(entry, path=str(tmp_path / "other.jsonl"))
    damaged = {**asdict(other), **corruption}
    try:
        corrupt_key = replace(other, **corruption).key
    except (AttributeError, TypeError, UnicodeEncodeError):
        corrupt_key = "corrupt"
    config.set(SECTION, corrupt_key, json.dumps(damaged))
    config.save()

    restored = LayeredConfig(preset, user)
    assert saved_analyses(restored) == [entry]
    assert restored.section(SECTION)[corrupt_key.lower()]
    dialog = SavedAnalysisDialog(restored, None)
    qtbot.addWidget(dialog)
    assert dialog.table.rowCount() == 1


def test_noncanonical_key_cannot_replace_a_valid_selection(tmp_path):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    config.set(SECTION, "other-key", json.dumps(asdict(replace(entry, rows=entry.rows + 1))))
    assert saved_analyses(config) == [entry]
    assert config.section(SECTION)["other-key"]


def test_evidence_cannot_override_report_facts(tmp_path):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    altered = replace(entry, evidence={"Rows with EV": "999/999", "File modified (UTC)": "wrong"})
    details = altered.details().splitlines()
    assert f"Rows with EV: {entry.rows_with_ev}/{entry.rows}" in details
    assert f"File modified (UTC): {entry.file_date}" in details
    assert "Evidence Rows with EV: 999/999" in details


def test_missing_but_well_formed_location_remains_discoverable(tmp_path):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    missing = replace(entry, path=str(tmp_path / "missing.jsonl"))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, missing)
    assert saved_analyses(config) == [missing]
    assert missing.location_status == "missing"
