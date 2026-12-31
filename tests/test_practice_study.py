import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from preflop_advisor.practice_study import (
    StudyAssignment,
    StudyCandidate,
    StudyComparison,
    StudyGenerationContext,
    StudyProgress,
)


def generation_context() -> StudyGenerationContext:
    return StudyGenerationContext(
        "generation-a", "a" * 64, "context", "producer", "/published/a", "verified", True, True
    )


def candidates() -> tuple[StudyCandidate, ...]:
    return (
        StudyCandidate("bu-open-a", "bu-open"),
        StudyCandidate("bu-open-b", "bu-open"),
        StudyCandidate("bu-limp-a", "bu-limp"),
        StudyCandidate("bu-limp-b", "bu-limp"),
        StudyCandidate("bb-defend-a", "bb-defend"),
        StudyCandidate("bb-defend-b", "bb-defend"),
    )


def assignment() -> StudyAssignment:
    return StudyAssignment.create(candidates(), seed=71, budget=9)


def test_family_split_is_seeded_disjoint_and_shared_by_all_arms():
    first = assignment()
    second = assignment()

    assert first == second
    assert set(first.practice_ids).isdisjoint(first.holdout_ids)
    assert set(first.practice_ids) | set(first.holdout_ids) == {item.item_id for item in candidates()}
    practice_families = {item.family for item in candidates() if item.item_id in first.practice_ids}
    holdout_families = {item.family for item in candidates() if item.item_id in first.holdout_ids}
    assert practice_families.isdisjoint(holdout_families)
    assert {StudyProgress.start(first, policy).assignment for policy in ("fixed", "random", "adaptive")} == {first}


def test_assessment_is_hidden_until_the_configured_delay():
    plan = StudyAssignment.create(
        candidates(),
        seed=8,
        budget=1,
        assessment_delay=timedelta(days=2),
    )
    progress = StudyProgress.start(plan, "fixed")
    assert progress.next_item_id() in plan.practice_ids

    assert progress.assessment_ids(datetime(2026, 12, 23, tzinfo=timezone.utc)) == ()
    progress.record(0.0, answered_at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    assert progress.assessment_ids(datetime(2026, 12, 21, tzinfo=timezone.utc)) == ()
    assert progress.assessment_ids(datetime(2026, 12, 22, tzinfo=timezone.utc)) == plan.holdout_ids


@pytest.mark.parametrize("policy", ["fixed", "random", "adaptive"])
def test_every_policy_has_the_same_training_budget_and_stops(policy: str):
    progress = StudyProgress.start(assignment(), policy)  # type: ignore[arg-type]
    selected = []

    for step in range(progress.assignment.budget):
        item_id = progress.next_item_id()
        assert item_id in progress.assignment.practice_ids
        selected.append(item_id)
        progress.record(float(step % 3))

    assert len(selected) == progress.assignment.budget
    assert progress.completed == progress.assignment.budget
    assert progress.next_item_id() is None


def test_fixed_and_random_schedules_reproduce_from_the_same_seed():
    plan = assignment()

    for policy in ("fixed", "random"):
        left = StudyProgress.start(plan, policy)  # type: ignore[arg-type]
        right = StudyProgress.start(plan, policy)  # type: ignore[arg-type]
        left_ids = []
        right_ids = []
        for _ in range(plan.budget):
            left_ids.append(left.next_item_id())
            right_ids.append(right.next_item_id())
            left.record(0.0)
            right.record(0.0)
        assert left_ids == right_ids
        if policy == "random":
            assert len(set(left_ids)) > 1


def test_adaptive_schedule_resumes_pending_item_and_future_draws():
    progress = StudyProgress.start(assignment(), "adaptive")
    first_item = progress.next_item_id()
    assert first_item is not None
    assert progress.next_item_id() == first_item

    restored = StudyProgress.from_json(progress.to_json())
    assert restored.next_item_id() == first_item
    restored.record(4.0, frequency_brier=0.1)
    progress.record(4.0, frequency_brier=0.1)

    assert restored.next_item_id() == progress.next_item_id()
    assert StudyProgress.from_json(restored.to_json()).to_json() == restored.to_json()
    assert restored.metric_summary["frequency_brier"] == (1, 0.1)
    assert restored.metric_summary["mix_total_variation"] == (0, None)


@pytest.mark.parametrize("policy", ["fixed", "random", "adaptive"])
def test_final_pending_item_survives_restart_before_budget_completion(policy: str):
    progress = StudyProgress.start(assignment(), policy)  # type: ignore[arg-type]
    for _ in range(progress.assignment.budget - 1):
        assert progress.next_item_id() is not None
        progress.record(0.0)

    final_item = progress.next_item_id()
    assert final_item is not None
    restored = StudyProgress.from_json(progress.to_json())
    assert restored.next_item_id() == final_item

    restored.record(0.0)
    assert restored.completed == progress.assignment.budget
    assert restored.next_item_id() is None


def test_study_summary_keeps_metric_eligibility_denominators_separate():
    progress = StudyProgress.start(assignment(), "fixed")
    progress.next_item_id()
    progress.record(0.5, frequency_brier=1.5)
    progress.next_item_id()
    progress.record(0.0, mix_tv=0.75)

    assert progress.metric_summary == {
        "economic_loss_bb": (2, 0.25),
        "frequency_brier": (1, 1.5),
        "mix_total_variation": (1, 0.75),
    }


def test_study_scores_keep_brier_and_total_variation_ranges_distinct():
    progress = StudyProgress.start(assignment(), "fixed")
    progress.next_item_id()
    with pytest.raises(ValueError, match="Brier scores"):
        progress.record(0.0, frequency_brier=2.01)
    with pytest.raises(ValueError, match="total variation"):
        progress.record(0.0, mix_tv=1.01)


def test_restored_fixed_schedule_cannot_draw_a_holdout_item():
    progress = StudyProgress.start(assignment(), "fixed")
    progress.scheduled_ids = (progress.assignment.holdout_ids[0], *progress.scheduled_ids[1:])

    with pytest.raises(ValueError, match="contains an item from the holdout"):
        StudyProgress.from_json(progress.to_json())


@pytest.mark.parametrize(
    ("policy", "tamper"),
    [
        ("fixed", "presented"),
        ("fixed", "schedule"),
        ("random", "presented"),
        ("random", "schedule"),
        ("adaptive", "presented"),
    ],
)
def test_restored_study_rejects_changed_seeded_choices(policy, tamper):
    progress = StudyProgress.start(assignment(), policy)
    for loss in (0.25, 2.0, 0.5):
        progress.next_item_id()
        progress.record(loss)
    progress.next_item_id()
    state = json.loads(progress.to_json())
    if tamper == "schedule":
        key = "scheduled_ids"
    else:
        key = "presented_ids"
    original = state[key][0]
    state[key][0] = next(item for item in progress.assignment.practice_ids if item != original)
    with pytest.raises(ValueError, match="seed|replay|schedule"):
        StudyProgress.from_json(json.dumps(state))


def test_adaptive_replay_uses_only_prior_losses():
    plan = StudyAssignment(71, 9, ("a", "b", "c", "d"), ("holdout",), 0)
    progress = StudyProgress.start(plan, "adaptive")
    for _ in range(8):
        progress.next_item_id()
        progress.record(0.0)
        assert StudyProgress.from_json(progress.to_json()).to_json() == progress.to_json()
    state = json.loads(progress.to_json())
    state["losses_bb"][0] = 100.0
    with pytest.raises(ValueError, match="seeded replay"):
        StudyProgress.from_json(json.dumps(state))


def test_comparison_requires_complete_arms_with_the_same_equal_budget():
    plan = assignment()
    arms = {policy: StudyProgress.start(plan, policy) for policy in ("fixed", "random", "adaptive")}
    for progress in arms.values():
        progress.generation_context = generation_context()

    with pytest.raises(ValueError, match="complete its equal training budget"):
        StudyComparison.from_arms(arms)

    for progress in arms.values():
        for index in range(plan.budget):
            progress.next_item_id()
            progress.record(0.5, frequency_brier=1.5 if index % 2 == 0 else None)

    report = StudyComparison.from_arms(arms)
    assert report.budget == plan.budget
    assert report.holdout_ids == plan.holdout_ids
    assert set(report.metrics_by_policy) == {"fixed", "random", "adaptive"}
    assert report.metrics_by_policy["fixed"]["frequency_brier"] == (5, 1.5)


def test_delayed_comparison_requires_the_shared_holdout_for_each_completed_arm():
    plan = StudyAssignment.create(candidates(), seed=99, budget=1, assessment_delay=timedelta(0))
    arms = {policy: StudyProgress.start(plan, policy) for policy in ("fixed", "random", "adaptive")}
    for progress in arms.values():
        progress.generation_context = generation_context()
    moment = datetime(2026, 12, 20, tzinfo=timezone.utc)
    for progress in arms.values():
        progress.next_item_id()
        progress.record(0.25, answered_at=moment)

    with pytest.raises(ValueError, match="delayed assessment"):
        StudyComparison.from_delayed_assessments(arms)

    for progress in arms.values():
        assert progress.assessment_ids(moment) == plan.holdout_ids
        for item_id in plan.holdout_ids:
            progress.record_assessment(item_id, 0.5, frequency_brier=0.25, answered_at=moment)

    comparison = StudyComparison.from_delayed_assessments(arms)
    assert comparison.holdout_ids == plan.holdout_ids
    assert comparison.metrics_by_policy["fixed"]["economic_loss_bb"] == (len(plan.holdout_ids), 0.5)
    assert comparison.metrics_by_policy["random"]["frequency_brier"] == (len(plan.holdout_ids), 0.25)


@pytest.mark.parametrize("context", [None, "different", "incomplete", "unknown-context"])
def test_comparison_refuses_mixed_or_unverified_generations(context):
    plan = assignment()
    arms = {policy: StudyProgress.start(plan, policy) for policy in ("fixed", "random", "adaptive")}
    for progress in arms.values():
        progress.generation_context = generation_context()
    variants = {
        None: None,
        "different": replace(generation_context(), manifest_digest="b" * 64),
        "incomplete": replace(generation_context(), source_complete=False),
        "unknown-context": replace(generation_context(), economic_context_verified=False),
    }
    arms["random"].generation_context = variants[context]
    for compare in (StudyComparison.from_arms, StudyComparison.from_delayed_assessments):
        with pytest.raises(ValueError, match="generation context"):
            compare(arms)


def test_comparison_refuses_legacy_or_incomplete_publications():
    arms = {policy: StudyProgress.start(assignment(), policy) for policy in ("fixed", "random", "adaptive")}
    for compare in (StudyComparison.from_arms, StudyComparison.from_delayed_assessments):
        with pytest.raises(ValueError, match="generation context"):
            compare(arms)
    for progress in arms.values():
        progress.generation_context = replace(generation_context(), source_complete=False)
    for compare in (StudyComparison.from_arms, StudyComparison.from_delayed_assessments):
        with pytest.raises(ValueError, match="complete published generation"):
            compare(arms)
    for progress in arms.values():
        progress.generation_context = replace(generation_context(), economic_context_verified=False)
    for compare in (StudyComparison.from_arms, StudyComparison.from_delayed_assessments):
        with pytest.raises(ValueError, match="complete published generation"):
            compare(arms)


def test_older_study_context_does_not_claim_verified_economic_dimensions():
    progress = StudyProgress.start(assignment(), "fixed")
    progress.generation_context = generation_context()
    payload = json.loads(progress.to_json())
    del payload["generation_context"]["economic_context_verified"]
    restored = StudyProgress.from_json(json.dumps(payload))
    assert restored.generation_context is not None
    assert not restored.generation_context.economic_context_verified


def test_assessment_items_cannot_be_used_before_delay_or_scored_twice():
    plan = StudyAssignment.create(candidates(), seed=13, budget=1, assessment_delay=timedelta(days=1))
    progress = StudyProgress.start(plan, "fixed")
    progress.next_item_id()
    completed = datetime(2026, 12, 20, tzinfo=timezone.utc)
    progress.record(0.0, answered_at=completed)
    item_id = plan.holdout_ids[0]

    with pytest.raises(ValueError, match="not available"):
        progress.record_assessment(item_id, 0.2, answered_at=completed)
    progress.record_assessment(item_id, 0.2, answered_at=completed + timedelta(days=1))
    with pytest.raises(ValueError, match="already been answered"):
        progress.record_assessment(item_id, 0.1, answered_at=completed + timedelta(days=1))


def test_repeated_choice_fidelity_counts_only_eligible_repeated_items_and_survives_restart():
    plan = assignment()
    item_id = plan.practice_ids[0]
    plan = replace(plan, practice_ids=(item_id,))
    progress = StudyProgress.start(plan, "fixed")
    target = {"Call": 0.5, "Fold": 0.5}

    for _ in range(plan.budget):
        assert progress.next_item_id() == item_id
        progress.record(0.0, item_id=item_id, chosen_action="Call", target_frequencies=target)

    assert progress.mix_tv_scores[0] is None
    assert progress.mix_tv_scores[1:] == [0.5] * (plan.budget - 1)
    assert progress.metric_summary["mix_total_variation"] == (plan.budget - 1, 0.5)
    restored = StudyProgress.from_json(progress.to_json())
    assert restored.mix_counts_by_item == {item_id: {"Call": plan.budget, "Fold": 0}}


def test_invalid_study_inputs_fail_closed():
    with pytest.raises(ValueError, match="at least two families"):
        StudyAssignment.create((StudyCandidate("only", "one"),), seed=1, budget=2)
    with pytest.raises(ValueError, match="unique"):
        StudyAssignment.create((StudyCandidate("same", "one"), StudyCandidate("same", "two")), seed=1, budget=2)
    with pytest.raises(ValueError, match="nonempty strings"):
        StudyAssignment.create((StudyCandidate("", "one"), StudyCandidate("other", "two")), seed=1, budget=2)
    with pytest.raises(ValueError, match="nonnegative"):
        progress = StudyProgress.start(assignment(), "fixed")
        progress.next_item_id()
        progress.record(float("nan"))


def test_progress_rejects_malformed_or_out_of_budget_state():
    progress = StudyProgress.start(assignment(), "random")
    state = progress.to_json().replace('"budget":9', '"budget":0')

    with pytest.raises(ValueError, match="budget must be positive"):
        StudyProgress.from_json(state)


@pytest.mark.parametrize(
    "case,reason",
    [
        ("practice_in_assessment", "non-holdout"),
        ("negative_loss", "nonnegative"),
        ("invalid_brier", "Brier"),
        ("invalid_mix", "total variation"),
        ("invalid_cursor", "invalid practice item"),
        ("adaptive_schedule", "fixed schedule"),
        ("holdout_schedule", "holdout"),
    ],
)
def test_restored_study_rejects_leaked_or_invalid_evidence(case, reason):
    plan = assignment()
    policy = "adaptive" if case == "adaptive_schedule" else "random"
    state = json.loads(StudyProgress.start(plan, policy).to_json())
    if case == "practice_in_assessment":
        state["assessment_results"] = {plan.practice_ids[0]: [0.0, None, None]}
    elif case in {"negative_loss", "invalid_brier", "invalid_mix"}:
        scores = {
            "negative_loss": [-1.0, None, None],
            "invalid_brier": [0.0, 3.0, None],
            "invalid_mix": [0.0, None, 2.0],
        }
        state["assessment_results"] = {plan.holdout_ids[0]: scores[case]}
    elif case == "invalid_cursor":
        state["presented_ids"] = [plan.holdout_ids[0]]
    elif case == "adaptive_schedule":
        state["scheduled_ids"] = [plan.practice_ids[0]]
    else:
        state["scheduled_ids"][0] = plan.holdout_ids[0]
    with pytest.raises(ValueError, match=reason):
        StudyProgress.from_json(json.dumps(state))


@pytest.mark.parametrize("completed_at", [None, "invalid", "2026-01-01T00:00:00"])
def test_restored_completed_study_requires_a_valid_timezone(completed_at):
    progress = StudyProgress.start(assignment(), "fixed")
    for _ in range(progress.assignment.budget):
        progress.next_item_id()
        progress.record(0.0)
    state = json.loads(progress.to_json())
    state["completed_at"] = completed_at
    with pytest.raises(ValueError, match="completion time"):
        StudyProgress.from_json(json.dumps(state))
