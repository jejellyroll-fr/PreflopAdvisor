"""Catalog integration for paired river reach reports."""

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
    assert entry.rows == 2 and len(entry.contexts) == 2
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
