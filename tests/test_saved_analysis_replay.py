"""Catalog replay is explicit and bound to the indexed artifact across restarts."""

from pathlib import Path

from PySide6.QtWidgets import QFileDialog

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl
from preflop_advisor.poker_eval_replay import ReplayEvidence
from preflop_advisor.saved_analysis_catalog import save_analysis, saved_analyses, saved_from_inspection
from preflop_advisor.saved_analysis_dialog import AnalysisPreviewDialog, SavedAnalysisDialog

from .test_poker_eval_analysis import exact_reach_row, row, write_rows


def test_catalog_replays_only_selected_artifact_after_restart(tmp_path, qtbot, monkeypatch):
    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x000000000000000f", 0.5, [0.2, 0.3, 0.5])]))
    entry = saved_from_inspection(inspect_analysis_jsonl(path))
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    save_analysis(LayeredConfig(preset, user), entry)
    config = LayeredConfig(preset, user)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    assert dialog.verify_replay.isEnabled()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(tmp_path / "trusted-tool"), ""))
    calls, opened = [], []

    def replay(artifact, inputs, *, cancelled):
        calls.append((artifact, inputs))
        inspection = inspect_analysis_jsonl(artifact)
        return ReplayEvidence(
            inspection.artifact_sha256, inspection.source_sha256, inspection.decision_context_hash, "0" * 64
        )

    monkeypatch.setattr("preflop_advisor.saved_analysis_dialog.verify_analysis_replay", replay)
    monkeypatch.setattr(AnalysisPreviewDialog, "exec", lambda preview: opened.append(preview))
    dialog.verify_selected_replay()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert len(calls) == len(opened) == 1
    assert calls[0][0] == path
    assert calls[0][1].tool == tmp_path / "trusted-tool"
    assert opened[0].preview.verified_summary.weighted_status == "replay_verified_exact_reach_over_supplied_rows"
    assert saved_analyses(config)[0].artifact_sha256 == entry.artifact_sha256

    write_rows(tmp_path, [row(0)])
    dialog.verify_selected_replay()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert len(calls) == len(opened) == 1
    assert "differs from the indexed report" in dialog.status.text()


def test_cancelled_selection_does_not_run_replay(tmp_path, qtbot, monkeypatch):
    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x000000000000000f", 1.0, [0.2, 0.3, 0.5])]))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, saved_from_inspection(inspect_analysis_jsonl(path)))
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: ("", ""))
    dialog.verify_selected_replay()
    assert dialog.job is None
