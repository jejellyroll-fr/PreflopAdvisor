"""Saved report relocation preserves identity and retains revisions."""

import shutil
from pathlib import Path

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import saved_analyses
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

from .test_poker_eval_analysis import producer_eligibility, row, write_rows

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"


def test_relocation_requires_the_same_artifact_and_survives_restart(tmp_path, qtbot):
    original = tmp_path / "original.json"
    moved = tmp_path / "moved.json"
    changed = tmp_path / "changed.json"
    shutil.copyfile(GOLDEN, original)
    shutil.copyfile(GOLDEN, moved)
    changed.write_bytes(GOLDEN.read_bytes() + b"\n")
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)

    dialog.start_scan(str(original), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (entry,) = saved_analyses(config)
    original.unlink()
    assert entry.location_status == "missing"

    dialog.start_scan(str(changed), "relocate", entry)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert "differs" in dialog.status.text()
    assert saved_analyses(config) == [entry]

    dialog.start_scan(str(moved), "relocate", entry)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (relocated,) = saved_analyses(LayeredConfig(preset, user))
    assert relocated.path == str(moved)
    assert relocated.artifact_sha256 == entry.artifact_sha256
    assert relocated.key != entry.key

    moved.write_bytes(changed.read_bytes())
    dialog.start_scan(str(moved), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    revisions = saved_analyses(LayeredConfig(preset, user))
    assert len(revisions) == 2
    assert {revision.artifact_sha256 for revision in revisions} == {
        relocated.artifact_sha256,
        next(revision.artifact_sha256 for revision in revisions if revision.key != relocated.key),
    }


def test_inspect_opens_bounded_readonly_rows_from_the_indexed_artifact(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QTableWidget

    from preflop_advisor.saved_analysis_dialog import PREVIEW_ROWS, AnalysisPreviewDialog

    path = write_rows(tmp_path, [row(i) for i in range(PREVIEW_ROWS + 5)])
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    opened = []
    monkeypatch.setattr(AnalysisPreviewDialog, "exec", lambda preview: opened.append(preview))
    dialog.start_scan(path, "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    dialog.table.selectRow(0)
    dialog.inspect_selected()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)

    assert len(opened) == 1
    preview = opened[0]
    assert preview.table.rowCount() == PREVIEW_ROWS
    assert preview.table.item(0, 1).text() == "0x0000000000000001"
    assert "fold 10.00%" in preview.table.item(0, 2).text()
    assert preview.table.item(0, 3).text() == "Unavailable"
    assert preview.table.editTriggers() == QTableWidget.EditTrigger.NoEditTriggers

    write_rows(tmp_path, [row(0)])
    dialog.table.selectRow(0)
    dialog.inspect_selected()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert len(opened) == 1
    assert "differs" in dialog.status.text()


def test_saved_report_does_not_display_rows_when_producer_refuses(tmp_path, qtbot, monkeypatch):
    from preflop_advisor.saved_analysis_dialog import AnalysisPreviewDialog

    path = write_rows(tmp_path, [row(0, eligibility=producer_eligibility(display=False))])
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    opened = []
    monkeypatch.setattr(AnalysisPreviewDialog, "exec", lambda preview: opened.append(preview))
    dialog.start_scan(path, "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    dialog.table.selectRow(0)
    dialog.inspect_selected()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)

    assert not opened
    assert "does not permit display" in dialog.status.text()
