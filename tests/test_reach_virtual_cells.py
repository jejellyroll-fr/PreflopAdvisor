"""Qt must not format unrelated cells while painting or sorting large reports."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import QWidget

from preflop_advisor import reach_report_dialog as view
from preflop_advisor.reach_report import load_reach_report


def test_virtual_cells_and_unfiltered_rows_do_not_compute_board_details(qtbot, monkeypatch):
    golden = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"
    report = load_reach_report(golden)
    large = replace(report, rows=report.rows * 10_000)
    parent = QWidget()
    qtbot.addWidget(parent)
    model = view.ReachModel(large, parent)
    proxy = view.ReachFilter(parent)
    proxy.setSourceModel(model)

    def unexpected(*args):
        raise AssertionError("Unrequested board or line details were computed")

    for name in ("_board", "_line", "board_changes", "_search_text"):
        monkeypatch.setattr(view, name, unexpected)

    last = len(large.rows) - 1
    index = model.index(last, 7)
    assert model.data(index, Qt.ItemDataRole.UserRole) == large.rows[last]["exposure"]
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == f'{large.rows[last]["exposure"]:.6g}'
    assert proxy.filterAcceptsRow(last, QModelIndex())
    proxy.actor = "not the actor"
    assert not proxy.filterAcceptsRow(last, QModelIndex())
