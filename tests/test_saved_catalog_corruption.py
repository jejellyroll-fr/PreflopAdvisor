import json
from dataclasses import asdict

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
    ],
)
def test_corrupt_catalog_records_do_not_break_valid_entries_or_the_dialog(tmp_path, qtbot, corruption):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    save_analysis(config, entry)
    config.set(SECTION, "corrupt", json.dumps({**asdict(entry), **corruption}))
    config.save()

    restored = LayeredConfig(preset, user)
    assert saved_analyses(restored) == [entry]
    assert restored.section(SECTION)["corrupt"]
    dialog = SavedAnalysisDialog(restored, None)
    qtbot.addWidget(dialog)
    assert dialog.table.rowCount() == 1
