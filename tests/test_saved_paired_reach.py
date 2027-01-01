"""Catalog integration for paired river reach reports."""

import json
import shutil
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.paired_reach import load_paired_reach
from preflop_advisor.paired_reach_dialog import PairedReachDialog
from preflop_advisor.saved_analysis_catalog import (
    filter_analyses,
    save_analysis,
    saved_analyses,
    saved_from_paired_reach,
)
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/paired-reach-upstream/output.json"
MISSING = GOLDEN.with_name("output-missing-policy.json")


def test_catalog_indexes_reopens_and_rejects_changed_paired_report(qtbot, tmp_path, monkeypatch):
    path = tmp_path / "report.json"
    shutil.copyfile(GOLDEN, path)
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    dialog = SavedAnalysisDialog(LayeredConfig(preset, user), None)
    qtbot.addWidget(dialog)
    dialog.start_scan(str(path), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    (entry,) = saved_analyses(LayeredConfig(preset, user))
    assert entry.kind == "paired reach report"
    assert entry.rows == 2 and len(entry.contexts) == 4
    assert entry.evidence["Economic grading"] == "Unavailable"
    assert entry.evidence["Baseline generation"] != entry.evidence["Scenario generation"]
    dialog.table.selectRow(0)
    assert not dialog.explore.isEnabled()
    opened = []

    def inspect(view):
        qtbot.waitUntil(lambda: view.job is None, timeout=10000)
        opened.append((view.report, view.status.text()))

    monkeypatch.setattr(PairedReachDialog, "exec", inspect)
    dialog.inspect_selected()
    assert opened[-1][0].sha256 == entry.artifact_sha256
    shutil.copyfile(MISSING, path)
    dialog.inspect_selected()
    assert opened[-1][0] is None
    assert "Source changed" in opened[-1][1]
    dialog.start_scan(str(path), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    revisions = saved_analyses(LayeredConfig(preset, user))
    assert len(revisions) == 2
    assert any(item.artifact_sha256 == entry.artifact_sha256 for item in revisions)
    assert any(item.evidence["Warnings"] == "missing_policy" for item in revisions)


def test_paired_index_cancellation_and_changed_source(tmp_path):
    path = tmp_path / "report.json"
    shutil.copyfile(GOLDEN, path)
    report = load_paired_reach(path)
    with pytest.raises(InterruptedError):
        saved_from_paired_reach(report, cancelled=lambda: True)
    shutil.copyfile(MISSING, path)
    with pytest.raises(ValueError, match="changed"):
        saved_from_paired_reach(report)


def test_catalog_preserves_common_reference_coverage_without_inventing_values(tmp_path):
    folder = GOLDEN.parent
    partial = saved_from_paired_reach(load_paired_reach(folder / "output-common-scenario-missing.json"))
    legacy = saved_from_paired_reach(load_paired_reach(GOLDEN))
    assert partial.evidence["Common reference"] == "scenario"
    assert partial.evidence["Common completeness"] == "Matched subset only"
    assert partial.evidence["Matched exposure"] == pytest.approx(0.01)
    assert legacy.evidence["Common reference"] == "Unavailable"
    assert "Matched exposure" not in legacy.evidence
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, partial)
    save_analysis(config, legacy)
    restored = saved_analyses(config)
    assert filter_analyses(restored, {"evidence:Common completeness": "Matched subset only"}) == [partial]
    assert filter_analyses(restored, {"evidence:Common reference": "Unavailable"}) == [legacy]


def test_paired_catalog_filters_bind_generation_to_study_and_board(tmp_path, qtbot):
    report = load_paired_reach(GOLDEN)
    entry = saved_from_paired_reach(report)
    baseline = report.document["baseline"]["generation"]
    scenario = report.document["scenario"]["generation"]
    board = entry.contexts[0]["board"]
    assert entry.filter_values("dimension:generation") == {baseline, scenario}
    assert filter_analyses(
        [entry], {"dimension:study": "baseline", "dimension:generation": baseline, "dimension:board": board}
    ) == [entry]
    assert (
        filter_analyses(
            [entry], {"dimension:study": "baseline", "dimension:generation": scenario, "dimension:board": board}
        )
        == []
    )
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.filter_field.setCurrentIndex(dialog.filter_field.findData("dimension:generation"))
    assert dialog.filter_value.findData(baseline) >= 0
    assert dialog.filter_value.findData(scenario) >= 0
    dialog.filter_value.setCurrentIndex(dialog.filter_value.findData(scenario))
    dialog.apply_filter()
    assert dialog.table.rowCount() == 1


@pytest.mark.parametrize("change", ["generation", "utility"])
def test_paired_context_hash_includes_study_and_utility_identity(tmp_path, change):
    original = saved_from_paired_reach(load_paired_reach(GOLDEN))
    document = json.loads(GOLDEN.read_text(encoding="utf-8"))
    if change == "generation":
        document["baseline"]["generation"] = "another-generation"
    else:
        document["utility"] = "another-utility"
    path = tmp_path / "changed.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    changed = saved_from_paired_reach(load_paired_reach(path))
    assert changed.context_hash != original.context_hash


def test_missing_study_does_not_match_an_uncovered_board():
    report = load_paired_reach(GOLDEN.with_name("output-missing-pair.json"))
    entry = saved_from_paired_reach(report)
    baseline_only = next(
        c["board"]
        for c in entry.contexts
        if c["study"] == "baseline"
        and not any(other["board"] == c["board"] and other["study"] == "scenario" for other in entry.contexts)
    )
    assert filter_analyses([entry], {"dimension:board": baseline_only, "dimension:study": "baseline"}) == [entry]
    assert filter_analyses([entry], {"dimension:board": baseline_only, "dimension:study": "scenario"}) == []
    assert (
        filter_analyses(
            [entry],
            {"dimension:board": baseline_only, "dimension:generation": report.document["scenario"]["generation"]},
        )
        == []
    )
