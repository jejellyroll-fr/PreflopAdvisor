"""Blind baseline ordering and restart behavior."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from preflop_advisor.practice_study import StudyAssignment, StudyProgress

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
TARGET = {"Fold": 0.4, "Call": 0.6}


def baseline_study():
    assignment = StudyAssignment(21, 1, ("practice",), ("holdout-a", "holdout-b"), 60, True)
    return StudyProgress.start(assignment, "fixed")


def test_six_seed_classes_cover_all_arm_orders():
    orders = {StudyAssignment(seed, 1, ("practice",), ("holdout",), 60, True).arm_order for seed in range(6)}
    assert len(orders) == 6
    assert all(set(order) == {"fixed", "random", "adaptive"} for order in orders)


def test_baseline_is_seeded_blind_and_required_before_training():
    study = baseline_study()
    assert study.next_item_id() is None
    order = []
    for index in range(2):
        item = study.next_baseline_item_id()
        assert item is not None
        order.append(item)
        row = study.present(item, "baseline", TARGET, NOW + timedelta(seconds=index * 2))
        with pytest.raises(ValueError, match="only recorded"):
            row.feedback(NOW)
        study.record_baseline(item, 0.2, answered_at=NOW + timedelta(seconds=index * 2 + 1))
        row.answer("Call", TARGET, NOW + timedelta(seconds=index * 2 + 1))
        study = StudyProgress.from_json(study.to_json())
    assert set(order) == set(study.assignment.holdout_ids)
    assert study.next_baseline_item_id() is None
    assert study.next_item_id() == "practice"
    assert all(row.feedback_at is None for row in study.presentations)
    assert study.baseline_results.keys() == set(order)
    with pytest.raises(ValueError, match="unavailable"):
        study.record_baseline(order[0], 0)


def test_incomplete_or_corrupt_baseline_cannot_resume_training():
    study = baseline_study()
    item = study.next_baseline_item_id()
    assert item is not None
    with pytest.raises(ValueError, match="baseline"):
        study.present("practice", "training", TARGET, NOW)
    raw = json.loads(study.to_json())
    raw["presented_ids"] = ["practice"]
    with pytest.raises(ValueError, match="baseline"):
        StudyProgress.from_json(json.dumps(raw))
    raw = json.loads(study.to_json())
    raw["assignment"]["baseline_required"] = "true"
    with pytest.raises(ValueError, match="boolean"):
        StudyProgress.from_json(json.dumps(raw))


def test_baseline_interruption_keeps_the_same_item():
    study = baseline_study()
    item = study.next_baseline_item_id()
    assert item is not None
    first = study.present(item, "baseline", TARGET, NOW)
    study = StudyProgress.from_json(study.to_json())
    assert study.next_baseline_item_id() == item
    study.present(item, "baseline", TARGET, NOW + timedelta(seconds=5))
    assert study.presentations[0].presentation_id == first.presentation_id
    assert study.presentations[0].interrupted
