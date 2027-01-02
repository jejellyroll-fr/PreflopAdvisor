"""Selection explanations persist for training without exposing blind references."""

import json
from datetime import datetime, timezone

import pytest

from preflop_advisor.practice_study import POLICIES, StudyAssignment, StudyProgress, study_selection_reason
from preflop_advisor.study_presentations import StudyPresentation

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
TARGET = {"Fold": 0.4, "Call": 0.6}


@pytest.mark.parametrize("policy", POLICIES)
def test_training_reason_survives_restart(policy):
    plan = StudyAssignment(7, 1, ("practice",), ("holdout",), 60)
    progress = StudyProgress.start(plan, policy)
    item = progress.next_item_id()
    assert item is not None
    row = progress.present(item, "training", TARGET, NOW)
    assert row.selection_reason == study_selection_reason(policy)
    assert StudyProgress.from_json(progress.to_json()).presentations[0].selection_reason == row.selection_reason
    old = json.loads(progress.to_json())
    del old["presentations"][0]["selection_reason"]
    assert StudyProgress.from_json(json.dumps(old)).presentations[0].selection_reason is None


@pytest.mark.parametrize("phase", ["baseline", "delayed_assessment"])
def test_blind_presentations_reject_selection_reasons(phase):
    with pytest.raises(ValueError, match="only recorded for training"):
        StudyPresentation.start("holdout", phase, None, TARGET, NOW, selection_reason="prior loss")


def test_adaptive_reason_uses_only_prior_attempts_for_the_selected_item():
    plan = StudyAssignment(7, 2, ("practice",), ("holdout",), 60)
    progress = StudyProgress.start(plan, "adaptive")
    first = progress.next_item_id()
    assert first is not None
    progress.present(first, "training", TARGET, NOW)
    progress.record(0.75, answered_at=NOW)
    second = progress.next_item_id()
    assert second is not None
    row = progress.present(second, "training", TARGET, NOW)
    assert row.selection_reason is not None
    assert "prior attempts: 1, mean loss 0.75 bb" in row.selection_reason
