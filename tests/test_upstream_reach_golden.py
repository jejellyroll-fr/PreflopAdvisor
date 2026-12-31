"""Read the actual poker-eval CLI output for independent and ordered boards."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.reach_report import load_reach_report

FIXTURES = Path(__file__).parent / "fixtures/poker-eval/reach-upstream"


def test_upstream_flop_report_matches_independent_weighted_oracle():
    report = load_reach_report(FIXTURES / "flop-jobs.json")
    assert [row["id"] for row in report.rows] == ["a", "b"]
    assert [row["target_mass"] for row in report.rows] == [1, 3]
    assert report.document["frequencies"][1] == pytest.approx((0.2 + 3 * 0.8) / 4)
    assert report.document["ev"] is None and report.document["certified"] is False


def test_upstream_ordered_report_preserves_order_and_conditional_reach():
    report = load_reach_report(FIXTURES / "ordered-runout.json")
    assert [row["id"] for row in report.rows] == [[3, 4], [4, 3]]
    assert [row["identity"]["board"] for row in report.rows] == [[0, 1, 2, 3, 4], [0, 1, 2, 4, 3]]
    assert report.document["exposure"] == pytest.approx(0.75)
    assert report.document["frequencies"][1] == pytest.approx((0.25 * 0.2 + 0.5 * 0.8) / 0.75)
    assert report.selection([1])["rows"][0]["id"] == [4, 3]


@pytest.mark.parametrize(
    "input_name,output_name", [("flop-input.json", "flop-jobs.json"), ("ordered-input.json", "ordered-runout.json")]
)
def test_regenerate_with_upstream_cli(input_name, output_name):
    source = os.environ.get("POKER_EVAL_SOURCE")
    if not source:
        pytest.skip("Set POKER_EVAL_SOURCE to a prepared poker-eval checkout")
    import sys

    output = subprocess.check_output(
        [sys.executable, "-m", "research.runout_strategy_reports", str((FIXTURES / input_name).resolve())],
        cwd=source,
        # The producer is a separate repository and is outside Advisor coverage.
        env={key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))},
    )
    assert json.loads(output) == json.loads((FIXTURES / output_name).read_bytes())
    assert output == (FIXTURES / output_name).read_bytes()
