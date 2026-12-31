"""Verify replay against explicit local inputs and reject altered evidence."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.poker_eval_analysis import AnalysisImportError
from preflop_advisor.poker_eval_replay import ReplayInputs, verify_analysis_replay

from .test_poker_eval_analysis import exact_reach_row, write_rows


def inputs_at(root):
    (root / "tool").write_bytes(b"mock producer")
    return ReplayInputs(*(root / name for name in ("tool", "solution", "metadata", "contexts", "artifacts", "game")))


def test_replay_checks_bytes_and_never_promotes_capabilities(tmp_path, monkeypatch):
    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x0000000000000f00", 0.5, [0.2, 0.3, 0.5])]))
    inputs = inputs_at(tmp_path)
    commands = []

    def replay(command, **kwargs):
        commands.append(command)
        assert kwargs["timeout"] == 60 and kwargs["shell"] is False
        shutil.copyfile(path, command[command.index("--analysis-jsonl") + 1])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", replay)
    proof = verify_analysis_replay(path, inputs)
    assert proof.scope == "byte_identical_producer_replay_for_supplied_artifacts"
    assert "--reach-game" in commands[0] and "--context-artifacts" in commands[0]
    assert "--ev-source" not in commands[0]

    def changed(command, **kwargs):
        output = Path(command[command.index("--analysis-jsonl") + 1])
        data = json.loads(path.read_text())
        data["reach_weight"] = 0.4
        output.write_text(json.dumps(data) + "\n")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", changed)
    with pytest.raises(AnalysisImportError, match="differs"):
        verify_analysis_replay(path, inputs)

    def replaced_tool(command, **kwargs):
        shutil.copyfile(path, command[command.index("--analysis-jsonl") + 1])
        inputs.tool.write_bytes(b"changed producer")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", replaced_tool)
    with pytest.raises(AnalysisImportError, match="tool changed"):
        verify_analysis_replay(path, inputs)


def test_replay_refuses_unverified_input_and_handles_timeout(tmp_path, monkeypatch):
    from .test_poker_eval_analysis import row

    path = Path(write_rows(tmp_path, [row(0)]))
    with pytest.raises(AnalysisImportError, match="requires exact reach"):
        verify_analysis_replay(path, inputs_at(tmp_path))
    path = Path(write_rows(tmp_path, [exact_reach_row(0, "0x0000000000000f00", 0.5, [0.2, 0.3, 0.5])]))

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("tool", 1)

    monkeypatch.setattr(subprocess, "run", timeout)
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
    inputs.reach_game.write_text(inputs.reach_game.read_text().replace("0.25|0.75", "0.5|0.5"))
    with pytest.raises(AnalysisImportError, match="differs|producer replay failed"):
        verify_analysis_replay(path, inputs)
