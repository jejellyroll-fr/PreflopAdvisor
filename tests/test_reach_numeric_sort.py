"""Action columns sort numerically for the selected action."""

from dataclasses import replace

from PySide6.QtCore import QItemSelectionModel, Qt

from preflop_advisor.reach_report import load_reach_report
from preflop_advisor.reach_report_dialog import ReachFilter, ReachModel, ReachReportDialog

from .test_reach_report import GOLDEN


def test_frequency_and_ev_sort_use_numeric_values_and_missing_evs(qtbot):
    report = load_reach_report(GOLDEN)
    first, second = report.rows
    rows = (
        first | {"frequencies": [1.0, 0.0], "ev": [100.0, -2.0]},
        second | {"frequencies": [0.2, 0.8], "ev": [20.0, -10.0]},
        first | {"frequencies": [0.8, 0.2], "ev": None},
    )
    dialog = ReachReportDialog(None)
    qtbot.addWidget(dialog)
    model = ReachModel(replace(report, rows=rows), dialog)
    proxy = ReachFilter(dialog)
    proxy.setSourceModel(model)

    def order(column):
        proxy.sort(column, Qt.SortOrder.AscendingOrder)
        return [proxy.mapToSource(proxy.index(i, column)).row() for i in range(3)]

    assert order(5) == [1, 2, 0]
    assert order(10) == [2, 1, 0]
    model.set_sort_action(1)
    assert order(5) == [0, 2, 1]
    assert order(10) == [2, 1, 0]


def test_action_selection_resorts_without_losing_row_identity(qtbot):
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None, timeout=5000)
    dialog.table.sortByColumn(5, Qt.SortOrder.AscendingOrder)
    index = dialog.proxy.index(0, 0)
    dialog.table.selectionModel().select(
        index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    selected = dialog.selected_indices()
    assert selected == [1]
    dialog.sort_action_choice.setCurrentIndex(1)
    assert dialog.selected_indices() == selected
    assert dialog.proxy.mapToSource(dialog.proxy.index(0, 0)).row() == 0
