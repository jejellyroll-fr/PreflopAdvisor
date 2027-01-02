"""Raw study responses survive restart and remain separate from metric claims."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from preflop_advisor.practice_study import POLICIES, StudyAssignment, StudyProgress
from preflop_advisor.study_export import write_study_presentations

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
TARGET = {"Fold": 0.25, "Call": 0.75}


def plan():
    return StudyAssignment(7, 1, ("practice",), ("holdout",), 60)


def completed_arm(policy):
    progress = StudyProgress.start(plan(), policy)
    item = progress.next_item_id()
    row = progress.present(item, "training", TARGET, NOW, {"Fold": -1, "Call": 2})
    progress.record(0, answered_at=NOW + timedelta(seconds=1))
    row.answer("Call", {"Fold": 0.2, "Call": 0.8}, NOW + timedelta(seconds=1))
    row.feedback(NOW + timedelta(seconds=2))
    delayed = progress.present("holdout", "delayed_assessment", TARGET, NOW + timedelta(seconds=61))
    progress.record_assessment("holdout", 1, answered_at=NOW + timedelta(seconds=62))
    delayed.answer("Fold", None, NOW + timedelta(seconds=62))
    return progress


def test_training_and_delayed_answers_survive_restart():
    progress = completed_arm("fixed")
    restored = StudyProgress.from_json(progress.to_json())
    training, delayed = restored.presentations
    assert training.chosen_action == "Call"
    assert training.chosen_frequencies == {"Fold": 0.2, "Call": 0.8}
    assert training.reference_evs_bb == {"Fold": -1, "Call": 2}
    assert training.feedback_at is not None
    assert delayed.chosen_action == "Fold"
    assert delayed.chosen_frequencies is None and delayed.feedback_at is None
    assert training.presentation_id != delayed.presentation_id


def test_resume_preserves_interrupted_presentation_without_an_answer():
    progress = StudyProgress.start(plan(), "fixed")
    item = progress.next_item_id()
    first = progress.present(item, "training", TARGET, NOW)
    progress = StudyProgress.from_json(progress.to_json())
    assert progress.next_item_id() == item
    second = progress.present(item, "training", TARGET, NOW + timedelta(seconds=10))
    assert progress.presentations[0].interrupted
    assert progress.presentations[0].chosen_action is None
    assert second.presentation_id != first.presentation_id
    assert StudyProgress.from_json(progress.to_json()).presentations == progress.presentations


@pytest.mark.parametrize("change", ["duplicate", "phase", "time", "action", "ev", "feedback"])
def test_corrupt_presentation_evidence_is_rejected(change):
    progress = completed_arm("fixed")
    rows = json.loads(progress.to_json())
    first, delayed = rows["presentations"]
    if change == "duplicate":
        delayed["presentation_id"] = first["presentation_id"]
    elif change == "phase":
        delayed["item_id"] = "practice"
    elif change == "time":
        first["answered_at"] = "2020-01-01T00:00:00+00:00"
    elif change == "action":
        first["chosen_action"] = "Raise"
    elif change == "ev":
        first["reference_evs_bb"] = {"Fold": 0}
    else:
        delayed["feedback_at"] = delayed["answered_at"]
    with pytest.raises(ValueError):
        StudyProgress.from_json(json.dumps(rows))


def test_export_preserves_all_arms_and_protects_history(tmp_path):
    arms = {policy: completed_arm(policy) for policy in POLICIES}
    history = tmp_path / "history.db"
    history.write_bytes(b"history")
    with pytest.raises(ValueError, match="training history"):
        write_study_presentations(history, arms, history_path=history)
    assert history.read_bytes() == b"history"
    output = tmp_path / "study.json"
    write_study_presentations(output, arms, history_path=history)
    document = json.loads(output.read_text())
    assert document["pilot_v2_complete"] is False
    assert set(document["arms"]) == set(POLICIES)
    assert document["arms"]["adaptive"][1]["chosen_action"] == "Fold"
    previous = output.read_bytes()
    arms["random"] = replace(arms["random"], assignment=replace(plan(), seed=9))
    with pytest.raises(ValueError, match="different assignments"):
        write_study_presentations(output, arms, history_path=history)
    assert output.read_bytes() == previous
