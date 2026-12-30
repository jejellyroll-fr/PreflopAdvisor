"""Contract and view tests for the poker-eval reach report."""

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt

from preflop_advisor.reach_report import board_changes, load_reach_report
from preflop_advisor.reach_report_dialog import ReachReportDialog
from preflop_advisor.saved_analysis_catalog import saved_from_reach

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"


def document():
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def write_report(tmp_path, data):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_producer_golden_uses_target_weights_and_keeps_context():
    report = load_reach_report(GOLDEN)
    assert report.document["frequencies"][1] == pytest.approx(0.65)
    assert report.document["ev"] is None
    assert {row["identity"]["generation"] for row in report.rows} == {"average-a", "average-b"}
    selection = report.selection([1, 1])
    assert len(selection["rows"]) == 1
    assert selection["rows"][0]["id"] == "b"
    assert selection["source_sha256"] == report.sha256
    assert not selection["certified"]
    assert saved_from_reach(report).kind == "reach report"


@pytest.mark.parametrize("change", ["weight", "aggregate", "action", "duplicate", "blocker", "generation"])
def test_invalid_reports_are_refused(tmp_path, change):
    data = document()
    if change == "weight":
        data["rows"][0]["exposure"] = 2
    elif change == "aggregate":
        data["frequencies"] = [0.5, 0.5]
    elif change == "action":
        data["rows"][1]["identity"]["actions"].reverse()
    elif change == "duplicate":
        data["rows"][1]["identity"]["board"] = data["rows"][0]["identity"]["board"]
    elif change == "blocker":
        data["rows"][0]["identity"]["board"] = [0, 0, 2]
    else:
        data["mode"] = "next_card"
        for index, row in enumerate(data["rows"]):
            row["id"] = index + 3
            row["identity"]["board"] = [0, 1, 2, index + 3]
            row["identity"]["street"] = "turn"
            row["identity"]["tree"] = "same-tree"
    with pytest.raises(ValueError):
        load_reach_report(write_report(tmp_path, data))


def test_censored_and_zero_reach_remain_visible(tmp_path):
    data = document()
    data["rows"][0]["reach"] = 0
    data["rows"][0]["exposure"] = 0
    data["exposure"] = 3
    data["frequencies"] = [0.2, 0.8]
    data["censored_mass"] = 2
    data["expected_mass"] = 6
    data["censored"] = [{"id": "c", "board": [2, 3, 4], "target_mass": 2, "reason": "missing_record"}]
    report = load_reach_report(write_report(tmp_path, data))
    assert report.rows[0]["exposure"] == 0
    assert report.document["censored_mass"] == 2
    assert report.document["ev"] is None


def test_source_replacement_and_cancellation(tmp_path):
    path = write_report(tmp_path, document())
    report = load_reach_report(path)
    path.write_text("{}", encoding="utf-8")
    assert not report.unchanged()
    with pytest.raises(InterruptedError):
        load_reach_report(path, cancelled=lambda: True)


def test_board_change_filters_use_rank_and_suit():
    assert "paired board" in board_changes([0, 1, 13])
    assert "overcard" in board_changes([0, 1, 2, 3])
    assert "flush change" in board_changes([0, 1, 2, 3])
    assert "straight change" in board_changes([0, 1, 3, 4])


def test_view_sort_filter_and_selection_keep_original_identity(qtbot):
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None, timeout=5000)
    assert dialog.proxy is not None
    dialog.table.sortByColumn(7, Qt.SortOrder.AscendingOrder)
    index = dialog.proxy.index(0, 0)
    dialog.table.selectionModel().select(
        index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    indices = dialog.selected_indices()
    assert dialog.report.rows[indices[0]]["id"] == "a"
    dialog.search.setText("tree-b")
    assert dialog.proxy.rowCount() == 0
    dialog.search.setText("check")
    assert dialog.proxy.rowCount() == 2
    assert dialog.detail.isReadOnly()
