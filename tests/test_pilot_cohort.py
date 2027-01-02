"""Pilot cohorts preserve family isolation and scenario coverage in every arm."""

import json
from datetime import datetime, timezone

import pytest

from preflop_advisor.pilot_cohort import PILOT_SCENARIOS
from preflop_advisor.pilot_export import pilot_scenario_for_item
from preflop_advisor.practice_study import POLICIES, StudyAssignment, StudyCandidate, StudyProgress

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
TARGET = {"Fold": 0.4, "Call": 0.6}


def candidates():
    return tuple(
        StudyCandidate(f"{scenario}-{family}", f"family-{family}", scenario)
        for scenario in sorted(PILOT_SCENARIOS)
        for family in range(8)
    )


@pytest.mark.parametrize("policy", POLICIES)
def test_pilot_covers_scenarios_and_replays(policy):
    pool = candidates()
    plan = StudyAssignment.create_pilot(pool, seed=19, budget=9)
    assert plan == StudyAssignment.create_pilot(pool, seed=19, budget=9)
    by_id = {item.item_id: item for item in pool}
    assert {by_id[item].scenario_id for item in plan.practice_ids} == PILOT_SCENARIOS
    assert {by_id[item].scenario_id for item in plan.holdout_ids} == PILOT_SCENARIOS
    assert not {by_id[item].family for item in plan.practice_ids} & {by_id[item].family for item in plan.holdout_ids}
    progress = StudyProgress.start(plan, policy)
    while (item := progress.next_baseline_item_id()) is not None:
        row = progress.present(item, "baseline", TARGET, NOW)
        progress.record_baseline(item, 0, answered_at=NOW)
        row.answer("Fold", None, NOW)
    selected = []
    for _ in range(plan.budget):
        item = progress.next_item_id()
        assert item is not None
        selected.append(by_id[item].scenario_id)
        row = progress.present(item, "training", TARGET, NOW)
        progress.record(0.5, answered_at=NOW)
        row.answer("Fold", None, NOW)
        progress = StudyProgress.from_json(progress.to_json())
    for offset in range(0, plan.budget, 3):
        assert set(selected[offset : offset + 3]) == PILOT_SCENARIOS


def test_pilot_refuses_missing_scenarios_and_small_budget():
    with pytest.raises(ValueError, match="three training"):
        StudyAssignment.create_pilot(candidates(), seed=0, budget=2)
    with pytest.raises(ValueError, match="all three"):
        StudyAssignment.create_pilot(
            tuple(item for item in candidates() if item.scenario_id != "BTN_FIRST_IN"), seed=0, budget=3
        )


def test_classification_uses_exact_seat_order():
    seats = ["UTG", "MP", "CO", "BU", "SB", "BB"]
    line = [["UTG", "Fold"], ["MP", "Fold"], ["CO", "Fold"], ["BU", "Raise2.5"], ["SB", "Fold"]]
    item = json.dumps({"hero": "BB", "line": line, "hand": "AsKsQsJs"})
    assert pilot_scenario_for_item(item, seats) == "BB_VS_BTN_OPEN"
    line[-1][0] = "CO"
    assert pilot_scenario_for_item(json.dumps({"hero": "BB", "line": line}), seats) is None
