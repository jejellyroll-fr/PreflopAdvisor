"""Browse validated analysis snapshots beyond the initial preview."""

import threading

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.poker_eval_analysis import AnalysisImportError, AnalysisInspection, inspect_analysis_jsonl
from preflop_advisor.saved_analysis_catalog import saved_analyses
from preflop_advisor.saved_analysis_dialog import (
    PREVIEW_ROWS,
    AnalysisPreview,
    AnalysisPreviewDialog,
    SavedAnalysisDialog,
)

from .test_poker_eval_analysis import exact_reach_row, row, write_rows


def test_pages_preserve_ordinals_and_snapshot_after_source_replacement(tmp_path):
    path = write_rows(tmp_path, [row(i) for i in range(205)])
    inspection = inspect_analysis_jsonl(path)
    first = inspection.read_page(0, 0, 100)
    write_rows(tmp_path, [row(0)])
    second = inspection.read_page(100, first.next_offset, 100)
    last = inspection.read_page(200, second.next_offset, 100)
    assert [r.ordinal for r in first.rows + second.rows + last.rows] == list(range(205))
    assert len(last.rows) == 5
    assert inspection.read_page(100, first.next_offset, 100) == second
    with pytest.raises(InterruptedError):
        inspection.read_page(100, first.next_offset, 100, cancelled=lambda: True)
    with pytest.raises(AnalysisImportError):
        inspection.read_page(100, 0, 100)
    with pytest.raises(ValueError):
        inspection.read_page(0, 0, 1001)


def test_diagnostics_page_forward_back_and_keep_snapshot(qtbot, tmp_path, monkeypatch):
    path = write_rows(tmp_path, [row(i) for i in range(PREVIEW_ROWS * 2 + 5)])
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    catalog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(catalog)
    opened = []
    monkeypatch.setattr(AnalysisPreviewDialog, "exec", lambda dialog: opened.append(dialog))
    catalog.start_scan(path, "index", None)
    qtbot.waitUntil(lambda: catalog.job is None, timeout=10000)
    catalog.table.selectRow(0)
    catalog.inspect_selected()
    qtbot.waitUntil(lambda: catalog.job is None, timeout=10000)
    (dialog,) = opened
    write_rows(tmp_path, [row(0)])
    assert dialog.next.isEnabled() and not dialog.previous.isEnabled()
    dialog.next_page()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.table.item(0, 0).text() == "100"
    assert "Row 100 · abstraction_key" in dialog.row_evidence.toPlainText()
    assert "unverified or unavailable" in dialog.row_evidence.toPlainText()
    dialog.next_page()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.table.rowCount() == 5
    assert not dialog.next.isEnabled()
    dialog.previous_page()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.table.item(0, 0).text() == "100"
    dialog.previous_page()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.table.item(0, 0).text() == "0"


def test_cancel_page_keeps_current_rows(qtbot, tmp_path, monkeypatch):
    path = write_rows(tmp_path, [row(i) for i in range(PREVIEW_ROWS + 1)])
    inspection = inspect_analysis_jsonl(path)
    first = inspection.read_page(0, 0, PREVIEW_ROWS)
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    catalog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(catalog)
    catalog.start_scan(path, "index", None)
    qtbot.waitUntil(lambda: catalog.job is None, timeout=10000)
    (entry,) = saved_analyses(config)
    preview = AnalysisPreview(
        first.rows,
        inspection.hand_mapping,
        inspection.weight_semantics_status,
        inspection.conditional_ev_units,
        inspection,
        first.next_offset,
    )
    dialog = AnalysisPreviewDialog(entry, preview, catalog)
    started, release = threading.Event(), threading.Event()
    original = AnalysisInspection.read_page

    def blocked(self, *args, **kwargs):
        started.set()
        assert release.wait(5)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(AnalysisInspection, "read_page", blocked)
    dialog.next_page()
    qtbot.waitUntil(started.is_set, timeout=5000)
    dialog.cancel_page()
    release.set()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert dialog.table.item(0, 0).text() == "0"
    assert "cancelled" in dialog.page_status.text()


def test_selected_row_exposes_reach_mapping_and_conditional_ev(qtbot, tmp_path, monkeypatch):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 0.25, [0.1, 0.2, 0.7], with_ev=True),
        exact_reach_row(1, "0x00000000000000f0", 0, [0.5, 0.2, 0.3], with_ev=True),
    ]
    path = write_rows(tmp_path, rows)
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    catalog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(catalog)
    opened = []
    monkeypatch.setattr(AnalysisPreviewDialog, "exec", lambda dialog: opened.append(dialog))
    catalog.start_scan(path, "index", None)
    qtbot.waitUntil(lambda: catalog.job is None, timeout=10000)
    catalog.table.selectRow(0)
    catalog.inspect_selected()
    qtbot.waitUntil(lambda: catalog.job is None, timeout=10000)
    (dialog,) = opened
    dialog.table.setCurrentCell(1, 0)
    detail = dialog.row_evidence.toPlainText()
    assert "Row 1 · concrete_mask · 0x00000000000000f0" in detail
    assert "Reach 0 · producer-declared usable" in detail
    assert "fold · 50.00% · EV 1 bb" in detail
    assert "Economic grading and tree navigation are unavailable" in detail
