"""Independent, scoped native PLO4 fixture evidence."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from preflop_advisor.native_pilot import compare_pilot_row, native_pilot_evidence
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/plo4_profile_native_v1.jsonl"


def test_native_fixture_matches_independent_omaha_enumeration():
    inspection = inspect_analysis_jsonl(FIXTURE)
    evidence = native_pilot_evidence(inspection)
    assert evidence is not None
    assert {action: ev for action, _, ev in evidence.reference} == {"check": 1.8125, "bet:5chips": 6.25}
    assert evidence.weighted_aggregation.startswith("unsupported")
    assert evidence.economic_grading.startswith("unsupported")
    assert evidence.full_tree_navigation.startswith("unsupported")
    assert not inspection.trainer_compatible


def test_pilot_rejects_missing_ev_abstraction_and_changed_action_mapping():
    row = next(inspect_analysis_jsonl(FIXTURE).iter_rows())
    with pytest.raises(ValueError, match="identity"):
        compare_pilot_row(replace(row, hand_mapping="abstraction_key"))
    missing = replace(row.actions[0], conditional_ev=None)
    with pytest.raises(ValueError, match="mismatch"):
        compare_pilot_row(replace(row, actions=(missing, row.actions[1])))
    swapped = replace(row.actions[0], descriptor=row.actions[1].descriptor)
    other = replace(row.actions[1], descriptor=row.actions[0].descriptor)
    with pytest.raises(ValueError, match="mismatch"):
        compare_pilot_row(replace(row, actions=(swapped, other)))


def test_pilot_does_not_promote_a_modified_or_frequency_only_artifact(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["conditional_action_ev_available"] = False
    data["conditional_action_ev_status"] = "not_provided_for_row"
    data["conditional_action_ev_units"] = None
    data["conditional_action_ev_provenance_sha256"] = None
    for action in data["action_probabilities"]:
        action.pop("conditional_action_ev")
    path = tmp_path / "frequency-only.jsonl"
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    inspection = inspect_analysis_jsonl(path)
    assert inspection.rows_with_ev == 0
    assert native_pilot_evidence(inspection) is None


@pytest.mark.parametrize(
    ("name", "mapping", "rows_with_ev", "reason"),
    [
        ("plo4_frequency_only_synthetic_v1.jsonl", "concrete_mask", 0, "units"),
        ("plo4_abstraction_synthetic_v1.jsonl", "abstraction_key", 1, "identity"),
    ],
)
def test_capability_examples_remain_diagnostic(name, mapping, rows_with_ev, reason):
    inspection = inspect_analysis_jsonl(FIXTURE.parent / name)
    assert inspection.hand_mapping == mapping
    assert inspection.rows_with_ev == rows_with_ev
    assert inspection.producer_eligibility is not None
    assert inspection.producer_eligibility.display
    assert not inspection.producer_eligibility.weighted_aggregation
    assert not inspection.producer_eligibility.economic_grading
    assert not inspection.producer_eligibility.full_tree_navigation
    assert inspection.weighted_summary().weighted_action_probabilities is None
    assert not inspection.trainer_compatible
    assert native_pilot_evidence(inspection) is None
    with pytest.raises(ValueError, match=reason):
        compare_pilot_row(next(inspection.iter_rows()))
