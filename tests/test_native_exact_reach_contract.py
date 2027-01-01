"""Real producer replay of a bounded synthetic PLO4 native-format contract."""
import os
import shutil
from pathlib import Path

import pytest

from preflop_advisor.poker_eval_analysis import AnalysisImportError, inspect_analysis_jsonl
from preflop_advisor.poker_eval_replay import ReplayInputs, verify_analysis_replay

ROOT = Path(__file__).parent / "fixtures" / "poker-eval" / "exact-reach-contract"


def test_synthetic_plo4_reach_rows_and_missing_ev_remain_distinct():
    inspection = inspect_analysis_jsonl(ROOT / "analysis.jsonl")
    rows = list(inspection.iter_rows())
    root_call = 32767 / 65535
    assert inspection.context_artifacts_verified
    assert [int(row.hand_id, 16).bit_count() for row in rows] == [4, 4]
    assert [row.reach_weight for row in rows] == pytest.approx([0.25 * root_call, 0.75 * root_call])
    assert [{a.descriptor: a.probability for a in row.actions}["call"] for row in rows] == pytest.approx(
        [0, root_call]
    )
    summary = inspection.weighted_summary()
    assert summary.weighted_action_probabilities is None
    assert summary.weighted_ev_coverage is None
    assert summary.conditional_ev_status == "diagnostic-only"
    assert inspection.producer_eligibility is not None
    assert not inspection.producer_eligibility.economic_grading
    assert not inspection.producer_eligibility.full_tree_navigation


def test_real_producer_rejects_modified_context_artifact(tmp_path):
    tool = os.environ.get("POKER_EVAL_REPORT_TOOL")
    if not tool:
        pytest.skip("Set POKER_EVAL_REPORT_TOOL to a trusted pe-solution-report executable")
    bundle = tmp_path / "bundle"
    shutil.copytree(ROOT, bundle)
    (bundle / "context-rules.bin").write_bytes(b"modified rules")
    with pytest.raises(AnalysisImportError, match="producer replay failed"):
        verify_analysis_replay(bundle / "analysis.jsonl", ReplayInputs.from_directory(bundle, Path(tool)))


def test_real_producer_replay_of_synthetic_plo4_contract():
    tool = os.environ.get("POKER_EVAL_REPORT_TOOL")
    if not tool:
        pytest.skip("Set POKER_EVAL_REPORT_TOOL to a trusted pe-solution-report executable")
    inspection = inspect_analysis_jsonl(ROOT / "analysis.jsonl")
    proof = verify_analysis_replay(ROOT / "analysis.jsonl", ReplayInputs.from_directory(ROOT, Path(tool)))
    summary = inspection.weighted_summary(replay=proof)
    assert summary.weighted_status == "replay_verified_exact_reach_over_supplied_rows"
    assert dict(summary.weighted_action_probabilities or ()) == pytest.approx(
        {"call": 0.75 * 32767 / 65535, "fold": 1 - 0.75 * 32767 / 65535}
    )
    assert summary.weighted_ev_coverage == 0
    assert summary.conditional_ev_status == "diagnostic-only"
