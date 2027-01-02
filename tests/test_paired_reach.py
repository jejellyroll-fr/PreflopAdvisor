"""Compatibility and safety checks for upstream paired reach reports."""

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import QDialog, QTextEdit

from preflop_advisor.paired_reach import load_paired_reach, paired_policy_deltas, paired_policy_distance
from preflop_advisor.paired_reach_dialog import (
    PairedReachDialog,
    _family_key,
    paired_decision_detail,
    write_paired_selection,
)

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/paired-reach-upstream/output.json"


def test_upstream_paired_report_preserves_separate_exposures():
    report = load_paired_reach(GOLDEN)
    assert len(report.rows) == 2
    assert report.document["baseline"]["frequencies"] == pytest.approx([0.8, 0.2, 0])
    assert report.document["scenario"]["enforced_lock_exposure"] == pytest.approx(0.5)
    assert report.document["certified"] is False


def test_upstream_missing_policy_preserves_independent_reach_and_locks():
    report = load_paired_reach(GOLDEN.with_name("output-missing-policy.json"))
    baseline, scenario = report.document["baseline"], report.document["scenario"]
    assert baseline["root_ev"] == -0.25
    assert baseline["root_ev_source"] == "synthetic-root-evaluation"
    assert baseline["exposure"] == pytest.approx(0.5)
    assert scenario["exposure"] == pytest.approx(0.586)
    assert scenario["policy_exposure"] == pytest.approx(0.01)
    assert scenario["excluded_lock_exposure"] == pytest.approx(0.01)
    assert scenario["enforced_lock_exposure"] == pytest.approx(0.576)
    assert report.document["warnings"] == ["missing_policy"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["baseline"].update(exposure=0),
        lambda d: d["scenario"].update(frequencies=[1, 0, 0]),
        lambda d: d["scenario"].update(root_ev=2),
        lambda d: d["rows"][0]["scenario"].update(chance=0.1),
        lambda d: d["rows"][0]["baseline"].update(frequencies=[0.1, 0.1, 0]),
        lambda d: d["rows"][0]["scenario"]["key"].update(actor=1),
        lambda d: d["rows"].append(d["rows"][0]),
        lambda d: d.update(missing_pairs=[d["rows"][0]["key"]]),
        lambda d: d["scenario"].update(tree="another-tree"),
        lambda d: d.update(certified=True),
        lambda d: d["scenario"].update(enforced_lock_exposure=0),
    ],
)
def test_rejects_inconsistent_paired_evidence(tmp_path, change):
    data = json.loads(GOLDEN.read_text(encoding="utf-8"))
    change(data)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_paired_reach(path)


def test_selection_is_atomic_and_bound_to_source(tmp_path):
    source = tmp_path / "source.json"
    source.write_bytes(GOLDEN.read_bytes())
    report = load_paired_reach(source)
    destination = tmp_path / "selection.json"
    write_paired_selection(report, str(destination), [1, 1], lambda: False)
    result = json.loads(destination.read_text(encoding="utf-8"))
    assert result["source_sha256"] == report.sha256
    assert result["rows"] == [report.rows[1]]
    assert result["certified"] is False
    previous = destination.read_bytes()
    with pytest.raises(InterruptedError):
        write_paired_selection(report, str(destination), [0], lambda: True)
    with pytest.raises(ValueError, match="destination"):
        write_paired_selection(report, str(source), [0], lambda: False)
    source.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="Source changed"):
        write_paired_selection(report, str(destination), [0], lambda: False)
    assert destination.read_bytes() == previous


def test_dialog_filters_and_inspects_paired_rows(qtbot):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(GOLDEN))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.report is not None, dialog.status.text()
    assert "Baseline" in dialog.summary.text() and "Scenario" in dialog.summary.text()
    assert "Conditional action EVs Unavailable" in dialog.summary.text()
    assert dialog.proxy is not None
    dialog.search.setText("enforced")
    assert dialog.proxy.rowCount() == 2
    dialog.table.sortByColumn(4, __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.SortOrder.DescendingOrder)
    index = dialog.proxy.index(0, 0)
    dialog.table.selectionModel().select(
        index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    assert dialog.export.isEnabled()
    assert "Baseline" in dialog.detail.toPlainText()
    assert "Scenario" in dialog.detail.toPlainText()
    assert "conditional EV Unavailable" in dialog.detail.toPlainText()
    dialog.raw_detail.setChecked(True)
    assert '"baseline"' in dialog.detail.toPlainText()
    dialog.raw_detail.setChecked(False)
    assert "frequency" in dialog.detail.toPlainText()
    dialog.search.setText("no such board")
    assert dialog.proxy.rowCount() == 0


def test_inspection_verifies_source_and_preserves_selection(tmp_path, qtbot, monkeypatch):
    source = tmp_path / "source.json"
    source.write_bytes(GOLDEN.read_bytes())
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(source))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.proxy is not None
    dialog.table.sortByColumn(4, __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.SortOrder.DescendingOrder)
    index = dialog.proxy.index(0, 0)
    dialog.table.selectionModel().select(
        index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    selected = dialog.selected_indices()
    opened = []

    def show_inspection(window):
        opened.append(window.findChild(QTextEdit).toPlainText())

    monkeypatch.setattr(QDialog, "exec", show_inspection)
    dialog.inspect_selected()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert len(opened) == 1
    assert opened[0] == paired_decision_detail(dialog.report, selected[0])
    assert dialog.selected_indices() == selected

    source.write_text("changed", encoding="utf-8")
    dialog.inspect_selected()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert len(opened) == 1
    assert "Source changed" in dialog.status.text()
    assert dialog.selected_indices() == selected


def test_keyboard_activation_verifies_sorted_paired_row(tmp_path, qtbot, monkeypatch):
    source = tmp_path / "source.json"
    source.write_bytes(GOLDEN.read_bytes())
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.load(str(source))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.proxy is not None and dialog.report is not None
    dialog.search.setText("enforced")
    dialog.table.sortByColumn(4, Qt.SortOrder.DescendingOrder)
    index = dialog.proxy.index(0, 0)
    expected = dialog.proxy.mapToSource(index).row()
    dialog.table.setCurrentIndex(index)
    dialog.table.setFocus()
    opened = []
    monkeypatch.setattr(QDialog, "exec", lambda window: opened.append(window.findChild(QTextEdit).toPlainText()))
    qtbot.keyClick(dialog.table, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert opened == [paired_decision_detail(dialog.report, expected)]

    source.write_text("changed", encoding="utf-8")
    qtbot.keyClick(dialog.table, Qt.Key.Key_Enter)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert len(opened) == 1
    assert "Source changed" in dialog.status.text()


def test_paired_source_verification_tracks_symlinks_and_cancellation(tmp_path):
    original = tmp_path / "original.json"
    other = tmp_path / "other.json"
    selected = tmp_path / "selected.json"
    original.write_bytes(GOLDEN.read_bytes())
    other.write_bytes(GOLDEN.read_bytes())
    try:
        selected.symlink_to(original)
    except OSError:
        pytest.skip("Symlinks unavailable")
    report = load_paired_reach(selected)
    assert report.unchanged()
    with pytest.raises(InterruptedError):
        report.unchanged(lambda: True)
    selected.unlink()
    selected.symlink_to(other)
    assert not report.unchanged()
    with pytest.raises(ValueError, match="Source changed"):
        write_paired_selection(report, str(tmp_path / "export.json"), [0], lambda: False)


def test_paired_export_rejects_source_changed_during_verification(tmp_path, monkeypatch):
    from preflop_advisor import reach_report

    source = tmp_path / "source.json"
    source.write_bytes(GOLDEN.read_bytes())
    report = load_paired_reach(source)
    validate = reach_report.read_is_current

    def replace_before_validation(path, *args, **kwargs):
        replacement = tmp_path / "replacement.json"
        replacement.write_bytes(source.read_bytes())
        replacement.replace(path)
        return validate(path, *args, **kwargs)

    monkeypatch.setattr(reach_report, "read_is_current", replace_before_validation)
    assert not report.unchanged()
    destination = tmp_path / "export.json"
    with pytest.raises(ValueError, match="Source changed"):
        write_paired_selection(report, str(destination), [0], lambda: False)
    assert not destination.exists()


def test_cancelled_load_and_invalid_replacement_clear_previous_report(qtbot, tmp_path):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(GOLDEN))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{}", encoding="utf-8")
    dialog.load(str(invalid))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.report is None
    assert not dialog.export.isEnabled()
    assert "unsupported" in dialog.status.text()


def test_family_focus_preserves_context_and_restores_filters(qtbot):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(GOLDEN))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.report is not None
    assert dialog.proxy is not None
    first, second = (row["key"] for row in dialog.report.rows)
    assert _family_key(first) == _family_key(second)
    assert _family_key(first) != _family_key({**first, "actor": 1})
    assert _family_key(first) != _family_key({**first, "board": [0, 1, 2, 6, 4]})
    assert _family_key(first) != _family_key({**first, "prefix": []})
    dialog.actor.setCurrentIndex(2)
    assert dialog.proxy.rowCount() == 0
    dialog.actor.setCurrentIndex(1)
    dialog.change.setCurrentIndex(dialog.change.findData("overcard"))
    assert dialog.proxy.rowCount() == 2
    dialog.search.setText("enforced")
    dialog.table.selectRow(0)
    assert dialog.focus.isEnabled()
    original = dialog.selected_indices()
    dialog.focus_family()
    assert dialog.proxy.rowCount() == 2
    assert dialog.back.isEnabled()
    assert dialog.selected_indices() == original
    dialog.leave_family()
    assert dialog.search.text() == "enforced"
    assert dialog.actor.currentData() == 0
    assert dialog.change.currentData() == "overcard"
    assert dialog.selected_indices() == original
    assert not dialog.back.isEnabled()


def test_return_to_family_reenables_focus_without_selection_change(qtbot):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(GOLDEN))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    dialog.table.selectRow(0)
    assert dialog.focus.isEnabled()
    dialog.focus_family()
    assert not dialog.focus.isEnabled()
    dialog.leave_family()
    assert dialog.focus.isEnabled()
    dialog.focus_family()
    assert dialog.back.isEnabled()


def test_decision_details_preserve_missing_policy_and_lock_reason():
    report = load_paired_reach(GOLDEN.with_name("output-missing-policy.json"))
    first = paired_decision_detail(report, 0)
    second = paired_decision_detail(report, 1)
    assert "unsupported-lock" in first
    assert "decision reach 0.1" in first
    assert "exact bet probability 0.5" in first
    assert "frequency Unavailable" in second
    assert "decision reach 0.9" in second
    assert "Sampling status is not supplied" in second


def test_policy_distance_uses_conditional_vectors_and_preserves_missing():
    report = load_paired_reach(GOLDEN)
    row = report.rows[0]
    assert paired_policy_distance(row) == pytest.approx(0)
    changed = {**row, "scenario": {**row["scenario"], "frequencies": [0.1, 0.6, 0.3]}}
    assert paired_policy_deltas(changed) == pytest.approx((-0.3, 0, 0.3))
    assert paired_policy_distance(changed) == pytest.approx(0.3)
    changed["scenario"]["reach"] = 0.01
    assert paired_policy_distance(changed) == pytest.approx(0.3)
    missing = load_paired_reach(GOLDEN.with_name("output-missing-policy.json")).rows[1]
    assert paired_policy_distance(missing) is None
    assert paired_policy_deltas({**row, "baseline": None}) is None


def test_policy_filter_sort_and_family_restore(qtbot):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(GOLDEN.with_name("output-missing-policy.json")))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.proxy is not None
    dialog.distance.setCurrentIndex(dialog.distance.findData(-1.0))
    assert dialog.proxy.rowCount() == 1
    dialog.table.selectRow(0)
    assert "Policy comparison unavailable" in dialog.detail.toPlainText()
    dialog.focus_family()
    assert dialog.proxy.rowCount() == 2
    dialog.leave_family()
    assert dialog.distance.currentData() == -1.0
    assert dialog.proxy.rowCount() == 1
    dialog.distance.setCurrentIndex(dialog.distance.findData(0.1))
    assert dialog.proxy.rowCount() == 0
    dialog.distance.setCurrentIndex(0)
    dialog.table.sortByColumn(7, __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.SortOrder.DescendingOrder)
    assert dialog.proxy.rowCount() == 2
    dialog.table.selectRow(0)
    assert "Policy total variation" in dialog.detail.toPlainText()
