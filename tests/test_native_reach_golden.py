"""Check a pinned native export against the independently specified toy game."""

import os
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl
from preflop_advisor.poker_eval_replay import ReplayEvidence, verify_analysis_replay

from .replay_fixture import make_replay_fixture

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/replay/plo4-exact-reach.jsonl"


def test_native_reach_golden_matches_toy_game_arithmetic():
    inspection = inspect_analysis_jsonl(GOLDEN)
    rows = tuple(inspection.iter_rows())
    assert [row.hand_id for row in rows] == ["0x0000000000000f00", "0x000000000000f000"]
    assert [row.reach_weight for row in rows] == [0.25, 0.75]
    assert inspection.action_descriptors == ("call", "fold")
    # The game branches with weights 1:3. The first policy uses uint16
    # frequencies 32768 and 32767; the second always folds.
    call = Fraction(32767, 65535)
    assert rows[0].actions[0].probability == pytest.approx(float(call))
    assert rows[1].actions[0].probability == 0
    assert inspection.weighted_summary().weighted_action_probabilities is None
    proof = ReplayEvidence(
        inspection.artifact_sha256, inspection.source_sha256, inspection.decision_context_hash, "0" * 64
    )
    weighted = inspection.weighted_summary(replay=proof).weighted_action_probabilities
    assert weighted is not None
    assert dict(weighted)["call"] == pytest.approx(float(call / 4))
    assert dict(weighted)["fold"] == pytest.approx(float(1 - call / 4))


def test_native_reach_golden_regenerates_when_producer_available(tmp_path, monkeypatch):
    tool = os.environ.get("POKER_EVAL_SOLUTION_REPORT")
    if not tool:
        pytest.skip("Set POKER_EVAL_SOLUTION_REPORT to the built poker-eval tool")
    inputs, output, command = make_replay_fixture(tmp_path, Path(tool).resolve(), portable=True)
    subprocess.run(command, cwd=tmp_path, check=True, capture_output=True)
    assert output.read_bytes() == GOLDEN.read_bytes()
    monkeypatch.chdir(tmp_path.parent)
    proof = verify_analysis_replay(output, inputs)
    weighted = inspect_analysis_jsonl(output).weighted_summary(replay=proof).weighted_action_probabilities
    assert weighted is not None
    assert dict(weighted)["call"] == pytest.approx(32767 / (65535 * 4))
