"""Common-reference comparisons from the pinned upstream paired reporter."""

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel

from preflop_advisor.paired_reach import (
    _check_paired_chance,
    _common_weights,
    load_paired_reach,
    paired_selection_summary,
)
from preflop_advisor.paired_reach_dialog import PairedReachDialog, write_paired_selection

FIXTURES = Path(__file__).parent / "fixtures/poker-eval/paired-reach-upstream"
BASELINE = FIXTURES / "output-common-baseline-ev.json"
SCENARIO = FIXTURES / "output-common-scenario-ev.json"
MISSING = FIXTURES / "output-common-scenario-missing.json"


def test_selected_summary_recomputes_each_study_and_common_reference():
    report = load_paired_reach(BASELINE)
    summary = paired_selection_summary(report, [0, 1, 0])
    assert summary["rows"] == 2
    for name in ("baseline", "scenario"):
        assert summary[name]["frequencies"] == pytest.approx(report.document[name]["frequencies"])
        assert summary[name]["exposure"] == pytest.approx(report.document[name]["exposure"])
    common = summary["common_reference"]
    assert common["complete"]
    assert common["scenario"]["frequencies"] == pytest.approx([0.12, 0.88, 0])
    assert common["scenario"]["conditional_action_ev"] == pytest.approx([2.8, 4.8, 6.8])
    one = paired_selection_summary(report, [0])
    assert one["baseline"]["exposure"] == pytest.approx(0.1)
    assert one["scenario"]["exposure"] == pytest.approx(0.02)
    assert one["common_reference"]["scenario"]["frequencies"] == pytest.approx([0.2, 0.8, 0])


def test_selected_summary_preserves_missing_evidence_and_cancellation():
    report = load_paired_reach(MISSING)
    summary = paired_selection_summary(report, [0, 1])
    assert not summary["common_reference"]["complete"]
    assert summary["common_reference"]["matched_exposure"] == pytest.approx(0.01)
    assert paired_selection_summary(report, [])["baseline"]["frequencies"] is None
    with pytest.raises(ValueError, match="Invalid selected row"):
        paired_selection_summary(report, [True])
    with pytest.raises(InterruptedError):
        paired_selection_summary(report, [0], lambda: True)


def test_dialog_summarizes_selected_rows_with_separate_denominators(qtbot):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(BASELINE))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.proxy is not None
    dialog.table.selectionModel().select(
        dialog.proxy.index(0, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    dialog.summarize_selected()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    text = dialog.selection_summary.text()
    assert "Selected rows · 1 decisions" in text
    assert "each study uses its own exposure" in text
    assert "Common reference baseline" in text
    dialog.table.clearSelection()
    assert not dialog.selection_summary.text()


def test_common_reference_matches_upstream_with_distinct_weights_and_evs():
    baseline = load_paired_reach(BASELINE).document["common_reference"]
    scenario = load_paired_reach(SCENARIO).document["common_reference"]
    assert baseline["complete"] and scenario["complete"]
    assert baseline["reference_exposure"] == pytest.approx(0.5)
    assert scenario["reference_exposure"] == pytest.approx(0.74)
    assert baseline["scenario"]["frequencies"] == pytest.approx([0.12, 0.88, 0])
    assert scenario["baseline"]["frequencies"] == pytest.approx([0.8864864864864865, 0.11351351351351349, 0])
    assert baseline["scenario"]["conditional_action_ev"] == pytest.approx([2.8, 4.8, 6.8])
    assert scenario["baseline"]["conditional_action_ev"][0] == pytest.approx(-0.02702702702702703)


def test_missing_policy_is_a_matched_subset_and_export_retains_assumptions(tmp_path):
    report = load_paired_reach(MISSING)
    common = report.document["common_reference"]
    assert not common["complete"]
    assert common["matched_exposure"] == pytest.approx(0.01)
    assert common["reference_exposure"] == pytest.approx(0.586)
    target = tmp_path / "selection.json"
    write_paired_selection(report, str(target), [0], lambda: False)
    assert json.loads(target.read_text())["assumptions"]["common_reference"] == common


@pytest.mark.parametrize(
    "change",
    [
        lambda c: c.update(reference="other"),
        lambda c: c.update(reference_exposure=0),
        lambda c: c.update(matched_exposure=0),
        lambda c: c.update(complete=False),
        lambda c: c.update(scope="all policies"),
        lambda c: c["baseline"].update(frequencies=[0.1, 0.9, 0]),
        lambda c: c["scenario"].update(conditional_action_ev=[0, 0, 0]),
    ],
)
def test_rejects_inconsistent_common_reference(tmp_path, change):
    data = json.loads(BASELINE.read_text())
    change(data["common_reference"])
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_paired_reach(path)


def test_missing_reference_and_zero_weight_are_distinct():
    zero = {"chance": 0.2, "reach": 0, "bet_probability": 1, "frequencies": [1]}
    rows = [{"baseline": zero, "scenario": None}]
    total, matched, complete = _common_weights(rows, "baseline", lambda: False)
    assert (total, matched, complete) == (0, [], True)
    total, matched, complete = _common_weights(rows, "scenario", lambda: False)
    assert (total, matched, complete) == (0, [], False)
    with pytest.raises(InterruptedError):
        _common_weights(rows, "baseline", lambda: True)


def test_rare_chance_mismatch_cannot_be_hidden_by_absolute_tolerance():
    with pytest.raises(ValueError, match="chance weights differ"):
        _check_paired_chance({"baseline": {"chance": 1e-14}, "scenario": {"chance": 2e-14}})
    _check_paired_chance({"baseline": {"chance": 0}, "scenario": {"chance": 0}})


def test_common_summary_labels_partial_and_legacy_reports(qtbot):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(MISSING))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert "Common reference scenario" in dialog.summary.text()
    assert "matched subset only" in dialog.summary.text()
    dialog.load(str(FIXTURES / "output.json"))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert "Common-reference comparison unavailable" in dialog.summary.text()
