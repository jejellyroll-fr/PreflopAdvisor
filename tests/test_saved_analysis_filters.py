"""Exact catalog filters preserve unknown identities and stable ordering."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl
from preflop_advisor.reach_report import load_reach_report
from preflop_advisor.saved_analysis_catalog import (
    analysis_filter_fields,
    filter_analyses,
    save_analysis,
    saved_analyses,
    saved_from_inspection,
    saved_from_reach,
)
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

from .test_poker_eval_analysis import row, write_rows
from .test_reach_report import GOLDEN


def test_modified_period_is_inclusive_utc_and_combines_with_filters(tmp_path, qtbot):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    first = replace(entry, file_mtime_ns=1_704_067_200_000_000_000)
    second = replace(entry, path=str(tmp_path / "second.jsonl"), file_mtime_ns=1_704_153_600_000_000_000)
    entries = [first, second]
    assert filter_analyses(entries, {}, modified_from=date(2024, 1, 1), modified_to=date(2024, 1, 1)) == [first]
    assert filter_analyses(entries, {}, modified_from=date(2024, 1, 2)) == [second]
    assert filter_analyses(entries, {}, "second.jsonl", modified_to=date(2024, 1, 1)) == []
    last_nanosecond = replace(first, file_mtime_ns=second.file_mtime_ns - 1)
    assert last_nanosecond.file_date.startswith("2024-01-01T23:59:59")
    assert filter_analyses([last_nanosecond], {}, modified_to=date(2024, 1, 1)) == [last_nanosecond]
    with pytest.raises(ValueError):
        filter_analyses(entries, {}, modified_from=date(2024, 1, 2), modified_to=date(2024, 1, 1))

    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    for item in entries:
        save_analysis(config, item)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=10000)
    dialog.modified_start.setText("2024-01-02")
    dialog.apply_period()
    assert dialog.table.rowCount() == 1
    dialog.modified_end.setText("2024-01-01")
    dialog.apply_period()
    assert dialog.period_error.text()
    assert dialog.table.rowCount() == 1
    dialog.modified_end.setText("invalid")
    dialog.apply_period()
    assert "YYYY-MM-DD" in dialog.period_error.text()
    dialog.clear_filters()
    assert dialog.table.rowCount() == 2
    assert not dialog.period_error.text()


def test_refresh_preserves_selected_artifact_or_clears_it_when_filtered(tmp_path, qtbot):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    other = replace(entry, path=str(tmp_path / "other.jsonl"))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    save_analysis(config, other)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.sortItems(5)
    for index in range(dialog.table.rowCount()):
        dialog.table.selectRow(index)
        if dialog.selected().key == other.key:
            break
    assert dialog.selected().key == other.key

    save_analysis(config, replace(entry, path=str(tmp_path / "another.jsonl")))
    dialog.refresh()
    assert dialog.selected().key == other.key
    assert dialog.details.toPlainText() == dialog.selected().details()

    dialog.search.setText("another.jsonl")
    assert dialog.selected() is None
    assert not dialog.details.toPlainText()
    assert not dialog.explore.isEnabled()


def test_reach_filters_match_one_context_and_survive_restart(tmp_path, qtbot):
    entry = saved_from_reach(load_reach_report(GOLDEN))
    first, second = entry.contexts
    assert first["board"] != second["board"]
    assert first["generation"] != second["generation"]
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    restored = saved_analyses(LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini"))
    assert restored == [entry]
    assert (
        filter_analyses(restored, {"dimension:board": first["board"], "dimension:generation": first["generation"]})
        == restored
    )
    assert (
        filter_analyses(restored, {"dimension:board": first["board"], "dimension:generation": second["generation"]})
        == []
    )
    assert filter_analyses(restored, {}, second["board"]) == restored
    assert "Covered contexts: 2" in entry.details()
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.filter_field.setCurrentIndex(dialog.filter_field.findData("dimension:board"))
    assert dialog.filter_value.findData(first["board"]) >= 0
    assert dialog.filter_value.findData(second["board"]) >= 0
    dialog.filter_value.setCurrentIndex(dialog.filter_value.findData(second["board"]))
    dialog.apply_filter()
    assert dialog.table.rowCount() == 1


def test_context_hashes_and_combined_filters_survive_restart(tmp_path):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    assert entry.dimensions["rake_hash"]
    assert entry.dimensions["pot_commitments_stacks_hash"]
    assert entry.dimensions["range_provenance_hash"]
    second = replace(entry, path=str(tmp_path / "other.jsonl"), dimensions={**entry.dimensions, "variant_id": 2})
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    save_analysis(config, second)
    restored = saved_analyses(LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini"))
    assert filter_analyses(
        restored, {"dimension:variant_id": "1", "dimension:rake_hash": entry.dimensions["rake_hash"]}
    ) == [entry]
    assert filter_analyses(restored, {"dimension:sizing_profile": None}) == restored
    assert filter_analyses(restored, {"dimension:sizing_profile": "invented"}) == []
    assert filter_analyses(restored, {}, "other.jsonl") == [second]
    assert "evidence:Hand mapping" in analysis_filter_fields(restored)
    assert "rake_hash" in entry.details()


def test_dialog_applies_and_removes_exact_filters(tmp_path, qtbot):
    entry = saved_from_inspection(inspect_analysis_jsonl(write_rows(tmp_path, [row(0)])))
    other = replace(entry, path=str(tmp_path / "other.jsonl"), dimensions={**entry.dimensions, "variant_id": 2})
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    save_analysis(config, other)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.filter_field.setCurrentIndex(dialog.filter_field.findData("dimension:variant_id"))
    dialog.filter_value.setCurrentIndex(dialog.filter_value.findData("2"))
    dialog.apply_filter()
    assert dialog.table.rowCount() == 1
    assert "Variant ID = 2" in dialog.active_filters.text()
    dialog.filter_field.setCurrentIndex(dialog.filter_field.findData("dimension:sizing_profile"))
    dialog.apply_filter()
    assert dialog.table.rowCount() == 1
    dialog.remove_filter()
    assert len(dialog.filters) == 1
    dialog.clear_filters()
    assert dialog.table.rowCount() == 2


def test_location_status_filters_live_locations_after_restart(tmp_path, qtbot):
    source = Path(write_rows(tmp_path, [row(0)]))
    available = saved_from_inspection(inspect_analysis_jsonl(source))
    missing_path = tmp_path / "missing.jsonl"
    changed_path = tmp_path / "changed.jsonl"
    missing_path.write_bytes(source.read_bytes())
    changed_path.write_bytes(source.read_bytes())
    missing = saved_from_inspection(inspect_analysis_jsonl(missing_path))
    changed = saved_from_inspection(inspect_analysis_jsonl(changed_path))
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    for entry in (available, missing, changed):
        save_analysis(config, entry)
    missing_path.unlink()
    changed_path.write_bytes(b"changed")

    config = LayeredConfig(preset, user)
    entries = saved_analyses(config)
    assert filter_analyses(entries, {"location_status": "available"}) == [available]
    assert filter_analyses(entries, {"location_status": "missing"}) == [missing]
    assert filter_analyses(entries, {"location_status": "changed"}) == [changed]
    assert filter_analyses(entries, {}, "missing") == [missing]

    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.filter_field.setCurrentIndex(dialog.filter_field.findData("location_status"))
    dialog.filter_value.setCurrentIndex(dialog.filter_value.findData("missing"))
    dialog.apply_filter()
    assert dialog.table.rowCount() == 1
    assert "Location status = missing" in dialog.active_filters.text()


def test_catalog_search_reuses_background_location_hints(tmp_path, qtbot, monkeypatch):
    from threading import Event, get_ident

    from preflop_advisor.saved_analysis_catalog import SavedAnalysis

    source = Path(write_rows(tmp_path, [row(0)]))
    entry = saved_from_inspection(inspect_analysis_jsonl(source))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    entered, release = Event(), Event()
    calls = []
    main_thread = get_ident()
    live = SavedAnalysis.live_location_status

    def slow_probe(self):
        calls.append(get_ident())
        entered.set()
        assert release.wait(5)
        return live(self)

    monkeypatch.setattr(SavedAnalysis, "live_location_status", slow_probe)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    try:
        qtbot.waitUntil(entered.is_set, timeout=3000)
        dialog.search.setText("context source")
        dialog.search.setText("")
        assert calls == [calls[0]] and calls[0] != main_thread
    finally:
        release.set()
        qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.search.setText("available source")
    dialog.search.setText("")
    assert len(calls) == 1
