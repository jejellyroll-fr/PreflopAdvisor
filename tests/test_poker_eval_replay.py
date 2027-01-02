"""Verify replay against explicit local inputs and reject altered evidence."""

import io
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from preflop_advisor import poker_eval_replay
from preflop_advisor.poker_eval_analysis import AnalysisImportError, inspect_analysis_jsonl
from preflop_advisor.poker_eval_replay import ReplayInputs, verify_analysis_replay

from .test_poker_eval_analysis import exact_reach_row, write_rows


def inputs_at(root):
    for name in ("tool", "solution", "metadata", "contexts", "artifacts", "game"):
        (root / name).write_bytes(name.encode())
    return ReplayInputs(*(root / name for name in ("tool", "solution", "metadata", "contexts", "artifacts", "game")))


def test_replay_checks_bytes_and_never_promotes_capabilities(tmp_path, monkeypatch):
    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x0000000000000f00", 0.5, [0.2, 0.3, 0.5])]))
    inputs = inputs_at(tmp_path)
    commands = []

    def replay(command, timeout, cancelled, *, cwd):
        commands.append(command)
        assert timeout == 60 and cancelled is None
        assert cwd == inputs.context_artifacts.resolve().parent
        shutil.copyfile(path, command[command.index("--analysis-jsonl") + 1])

    monkeypatch.setattr(poker_eval_replay, "_run_producer", replay)
    proof = verify_analysis_replay(path, inputs)
    assert proof.scope == "byte_identical_producer_replay_for_supplied_artifacts"
    assert set(dict(proof.input_sha256)) == {"solution", "metadata", "contexts", "context_artifacts", "reach_game"}
    assert all(len(digest) == 64 for _, digest in proof.input_sha256)
    assert "--reach-game" in commands[0] and "--context-artifacts" in commands[0]
    assert "--ev-source" not in commands[0]
    inspection = inspect_analysis_jsonl(path)
    assert inspection.weighted_summary().weighted_action_probabilities is None
    assert inspection.weighted_summary(replay=proof).weighted_action_probabilities is not None
    with pytest.raises(AnalysisImportError, match="does not match"):
        inspection.weighted_summary(replay=replace(proof, analysis_sha256="0" * 64))

    def changed(command, *_args, **_kwargs):
        output = Path(command[command.index("--analysis-jsonl") + 1])
        data = json.loads(path.read_text())
        data["reach_weight"] = 0.4
        output.write_text(json.dumps(data) + "\n")

    monkeypatch.setattr(poker_eval_replay, "_run_producer", changed)
    with pytest.raises(AnalysisImportError, match="differs"):
        verify_analysis_replay(path, inputs)

    def replaced_tool(command, *_args, **_kwargs):
        shutil.copyfile(path, command[command.index("--analysis-jsonl") + 1])
        inputs.tool.write_bytes(b"changed producer")

    monkeypatch.setattr(poker_eval_replay, "_run_producer", replaced_tool)
    with pytest.raises(AnalysisImportError, match="tool changed"):
        verify_analysis_replay(path, inputs)

    def replaced_input(command, *_args, **_kwargs):
        shutil.copyfile(path, command[command.index("--analysis-jsonl") + 1])
        inputs.reach_game.write_bytes(b"changed game")

    inputs.tool.write_bytes(b"mock producer")
    monkeypatch.setattr(poker_eval_replay, "_run_producer", replaced_input)
    with pytest.raises(AnalysisImportError, match="inputs changed"):
        verify_analysis_replay(path, inputs)


def test_hashing_replay_inputs_can_be_cancelled(tmp_path):
    inputs = inputs_at(tmp_path)
    with pytest.raises(InterruptedError, match="cancelled"):
        poker_eval_replay._input_digests(inputs, lambda: True)
    with pytest.raises(InterruptedError, match="cancelled"):
        poker_eval_replay._snapshot_inputs(inputs, tmp_path, lambda: True)


@pytest.mark.skipif(os.name == "nt", reason="Windows may deny replacement of the open source")
@pytest.mark.parametrize("copy", [False, True])
def test_replay_rejects_replaced_input_during_hash_or_copy(tmp_path, copy):
    source, replacement = tmp_path / "source", tmp_path / "replacement"
    source.write_bytes(b"input")
    replacement.write_bytes(b"input")
    checks = 0

    def replace_during_read():
        nonlocal checks
        checks += 1
        if checks == 2:
            os.replace(replacement, source)
        return False

    with pytest.raises(AnalysisImportError, match="changed while reading"):
        poker_eval_replay._verified_digest(source, replace_during_read, io.BytesIO() if copy else None)


def test_replay_unknown_windows_change_time_checks_locked_bytes(tmp_path, monkeypatch):
    from preflop_advisor import file_identity

    source = tmp_path / "source"
    source.write_bytes(b"input")
    opened = []
    locked_open = file_identity._open_windows_locked

    def track_locked(path):
        opened.append(path)
        return locked_open(path)

    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: None)
    monkeypatch.setattr(file_identity, "_open_windows_locked", track_locked)
    output = io.BytesIO()
    digest = poker_eval_replay._verified_digest(source, None, output)
    assert output.getvalue() == b"input"
    assert digest == poker_eval_replay.hashlib.sha256(b"input").hexdigest()
    assert opened == [source]


def test_replay_uses_snapshot_when_original_changes_and_is_restored(tmp_path, monkeypatch):
    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x0000000000000f00", 0.5, [0.2, 0.3, 0.5])]))
    inputs = inputs_at(tmp_path)

    def replay(command, *_args, **_kwargs):
        inputs.reach_game.write_bytes(b"temporary replacement")
        try:
            game = Path(command[command.index("--reach-game") + 1])
            assert game != inputs.reach_game
            assert game.read_bytes() == b"game"
            shutil.copyfile(path, command[command.index("--analysis-jsonl") + 1])
        finally:
            inputs.reach_game.write_bytes(b"game")

    monkeypatch.setattr(poker_eval_replay, "_run_producer", replay)
    proof = verify_analysis_replay(path, inputs)
    assert dict(proof.input_sha256)["reach_game"] == poker_eval_replay._file_sha256(inputs.reach_game)


def test_replay_refuses_unverified_input_and_handles_timeout(tmp_path, monkeypatch):
    from .test_poker_eval_analysis import row

    path = Path(write_rows(tmp_path, [row(0)]))
    with pytest.raises(AnalysisImportError, match="requires exact reach"):
        verify_analysis_replay(path, inputs_at(tmp_path))
    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x0000000000000f00", 0.5, [0.2, 0.3, 0.5])]))

    def timeout(*args, **kwargs):
        raise AnalysisImportError("producer replay timed out")

    monkeypatch.setattr(poker_eval_replay, "_run_producer", timeout)
    with pytest.raises(AnalysisImportError, match="timed out"):
        verify_analysis_replay(path, inputs_at(tmp_path), timeout=1)
    with pytest.raises(ValueError, match="timeout"):
        verify_analysis_replay(path, inputs_at(tmp_path), timeout=0)


def test_native_producer_replay_when_available(tmp_path):
    tool = os.environ.get("POKER_EVAL_SOLUTION_REPORT")
    if not tool:
        pytest.skip("Set POKER_EVAL_SOLUTION_REPORT to the built poker-eval tool")
    from .replay_fixture import make_replay_fixture

    inputs, path, command = make_replay_fixture(tmp_path, Path(tool))
    subprocess.run(command, check=True, capture_output=True)
    proof = verify_analysis_replay(path, inputs)
    assert proof.source_sha256.startswith("sha256:")
    inspection = inspect_analysis_jsonl(path)
    assert inspection.weighted_summary(replay=proof).weighted_action_probabilities is not None
    from preflop_advisor.background_jobs import StrategyAnalysisImportJob

    job = StrategyAnalysisImportJob(
        1, str(path), inspection=inspection, replay_inputs=ReplayInputs.from_directory(tmp_path, Path(tool))
    )
    completed = []
    job.completed.connect(lambda *args: completed.append(args))
    job.run()
    assert completed[0][2].weighted_status == "replay_verified_exact_reach_over_supplied_rows"
    inputs.reach_game.write_text(inputs.reach_game.read_text().replace("0.25|0.75", "0.5|0.5"))
    with pytest.raises(AnalysisImportError, match="differs|producer replay failed"):
        verify_analysis_replay(path, inputs)


def test_running_producer_can_be_cancelled_or_timed_out():
    command = [sys.executable, "-c", "import time; time.sleep(10)"]
    with pytest.raises(InterruptedError, match="cancelled"):
        poker_eval_replay._run_producer(command, 5, lambda: True)
    with pytest.raises(AnalysisImportError, match="timed out"):
        poker_eval_replay._run_producer(command, 0.05, None)


def test_replay_worker_binds_results_to_original_inspection(tmp_path, monkeypatch):
    from preflop_advisor import background_jobs
    from preflop_advisor.poker_eval_replay import ReplayEvidence

    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x0000000000000f00", 0.5, [0.2, 0.3, 0.5])]))
    inspection = inspect_analysis_jsonl(path)
    proof = ReplayEvidence(
        inspection.artifact_sha256, inspection.source_sha256, inspection.decision_context_hash, "0" * 64
    )
    monkeypatch.setattr(background_jobs, "verify_analysis_replay", lambda *args, **kwargs: proof)
    job = background_jobs.StrategyAnalysisImportJob(
        1, str(path), inspection=inspection, replay_inputs=inputs_at(tmp_path)
    )
    completed = []
    job.completed.connect(lambda *args: completed.append(args))
    job.run()
    assert completed[0][2].weighted_status == "replay_verified_exact_reach_over_supplied_rows"
    monkeypatch.setattr(
        background_jobs, "verify_analysis_replay", lambda *args, **kwargs: replace(proof, analysis_sha256="bad")
    )
    failed = []
    job.failed.connect(lambda *args: failed.append(args))
    job.run()
    assert "does not match" in failed[0][1]


def test_replay_button_requires_explicit_bundle_and_executable(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QPushButton

    from preflop_advisor.analytics_panel import AnalyticsPanel

    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x0000000000000f00", 0.5, [0.2, 0.3, 0.5])]))
    inspection = inspect_analysis_jsonl(path)
    panel = AnalyticsPanel(lambda: None, {})
    qtbot.addWidget(panel)
    dialog = panel.show_strategy_analysis(inspection, inspection.weighted_summary(), tuple(inspection.iter_rows()))
    qtbot.addWidget(dialog)
    button = next(b for b in dialog.findChildren(QPushButton) if "Verify exact reach" in b.text())
    calls = []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(tmp_path / "trusted-tool"), ""))
    monkeypatch.setattr(panel, "start_strategy_analysis_import", lambda *args, **kwargs: calls.append((args, kwargs)))
    button.click()
    assert calls[0][1]["inspection"] is inspection
    assert calls[0][1]["replay_inputs"].solution == tmp_path / "solution.pe_sol"
    assert calls[0][1]["replay_inputs"].tool == tmp_path / "trusted-tool"
