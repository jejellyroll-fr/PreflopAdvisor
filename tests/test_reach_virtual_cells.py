"""Qt must not format unrelated cells while painting or sorting large reports."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import QWidget

from preflop_advisor import reach_report_dialog as view
from preflop_advisor.reach_report import load_reach_report


def test_virtual_cell_readers_preserve_all_columns():
    golden = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"
    row = dict(load_reach_report(golden).rows[0], sampled=True, ev=[-1.0, 2.0])
    identity = row["identity"]
    expected = (
        str(row["id"]),
        view._board(identity["board"]),
        identity["actor"],
        identity["street"],
        view._line(identity),
        " / ".join(f"{a} {f:.1%}" for a, f in zip(identity["actions"], row["frequencies"], strict=True)),
        row["reach"],
        row["exposure"],
        "Sampled",
        identity["generation"],
        f"{identity['actions'][0]} -1 / {identity['actions'][1]} 2",
        identity["utility"],
    )
    assert tuple(view._cell_value(row, column) for column in range(len(expected))) == expected
    assert view._cell_value(row, -1) is None
    assert view._cell_value(row, len(expected)) is None
    assert view._coverage_label(dict(row, sampled=False)) == "Exact"
    assert view._coverage_label(dict(row, sampled=None)) == "Unknown"
    assert view._action_evs(dict(row, ev=None)) == "Unavailable"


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
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == f"{large.rows[last]['exposure']:.6g}"
    assert proxy.filterAcceptsRow(last, QModelIndex())
    proxy.actor = "not the actor"
    assert not proxy.filterAcceptsRow(last, QModelIndex())
