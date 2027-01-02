"""Completion, denominator, and partial-export reporting checks."""

from __future__ import annotations

from typing import Any

from preflop_advisor.pilot_validation_contract import declared_string_set
from preflop_advisor.pilot_validation_metrics import timestamp


def finalize_denominators(
    manifest: dict[str, Any],
    context: dict[str, Any],
    state: dict[str, Any],
    errors: list[str],
    warnings: list[str],
) -> None:
    if manifest.get("export_state") == "partial":
        _validate_completion_chronology(manifest, state, errors, partial=True)
        _suppress_partial_metrics(state, warnings)
        return
    _validate_completion_coverage(manifest, state, errors)
    _validate_completion_chronology(manifest, state, errors)
    _finalize_training_budget(manifest, state, errors)
    _finalize_mix_eligibility(context, state, warnings)


def _suppress_partial_metrics(state: dict[str, Any], warnings: list[str]) -> None:
    warnings.append("export is explicitly partial; completed-study metrics are unavailable")
    metrics = (
        "frequency_reference_claimed_with_evidence_ref",
        "frequency_score_claimed",
        "economic_claimed_with_evidence_refs",
    )
    for metric in metrics:
        state["counts"].pop(metric, None)
    state["counts"]["mix_tv_eligible_item_contexts"] = 0


def _validate_completion_coverage(manifest: dict[str, Any], state: dict[str, Any], errors: list[str]) -> None:
    arms = declared_string_set(manifest.get("expected_arms"))
    phases = declared_string_set(manifest.get("expected_phases"))
    scenarios = declared_string_set(manifest.get("expected_scenarios"))
    phase_coverage = {(arm, phase) for arm in arms for phase in phases}
    if state["phases_by_arm"] != phase_coverage:
        errors.append("complete export is missing an expected arm or phase")
    scenario_coverage = {(arm, phase, scenario) for arm in arms for phase in phases for scenario in scenarios}
    if state["phase_scenarios"] != scenario_coverage:
        errors.append("complete export is missing an expected arm/phase/scenario")
    _validate_assessment_coverage(manifest, state, arms, errors)


def _validate_assessment_coverage(
    manifest: dict[str, Any], state: dict[str, Any], arms: set[str], errors: list[str]
) -> None:
    items = manifest.get("items")
    if not isinstance(items, list):
        return
    holdouts = {
        item["item_id"]
        for item in items
        if isinstance(item, dict) and item.get("split") == "holdout" and isinstance(item.get("item_id"), str)
    }
    required = {
        (phase, arm, item_id) for arm in arms for phase in ("baseline", "delayed_assessment") for item_id in holdouts
    }
    if not required.issubset(state["answered_assessments"]):
        errors.append("complete export is missing a held-out item assessment")


def _validate_completion_chronology(
    manifest: dict[str, Any], state: dict[str, Any], errors: list[str], *, partial: bool = False
) -> None:
    for arm in declared_string_set(manifest.get("expected_arms")):
        baseline = state["phase_bounds"].get((arm, "baseline"))
        training_bounds = state["phase_bounds"].get((arm, "training"))
        if baseline and training_bounds and baseline[1] > training_bounds[0]:
            errors.append(f"arm {arm} training began before baseline assessment completed")
    _validate_declared_completion(manifest, state, errors, partial=partial)


def _validate_declared_completion(
    manifest: dict[str, Any], state: dict[str, Any], errors: list[str], *, partial: bool
) -> None:
    completed = timestamp(manifest.get("training_completed_at"))
    latest = state["latest_training_event"]
    if (completed is None and (not partial or manifest.get("training_completed_at"))) or (
        completed is not None and latest is not None and completed < latest
    ):
        errors.append("training_completed_at must be timezone-aware and no earlier than the latest training event")


def _finalize_training_budget(manifest: dict[str, Any], state: dict[str, Any], errors: list[str]) -> None:
    training = state["training_by_arm"]
    expected_arms = declared_string_set(manifest.get("expected_arms"))
    budget = manifest.get("budget")
    if set(training) != expected_arms:
        errors.append("complete export training arms differ from expected_arms")
    if not training:
        errors.append("completed study requires training presentations")
    for arm, count in training.items():
        if isinstance(budget, int) and not isinstance(budget, bool) and count != budget:
            errors.append(f"arm {arm} has {count} training presentations; manifest budget is {budget}")
    state["counts"]["training_presented"] = sum(state["arm_training"].values())
    state["counts"]["training_answered"] = sum(state["answered_training"].values())


def _finalize_mix_eligibility(context: dict[str, Any], state: dict[str, Any], warnings: list[str]) -> None:
    repeated = {
        (arm, scenario, item_id)
        for (arm, scenario, item_id), count in state["answered_item"].items()
        if count >= 2 and (arm, str(context.get("context_id", "")), item_id) not in state["inconsistent"]
    }
    state["counts"]["mix_tv_eligible_item_contexts"] = len(repeated)
    repeated_contexts = {(arm, scenario) for arm, scenario, _item_id in repeated}
    for key in state["arm_training"]:
        if key not in repeated_contexts:
            warnings.append(f"arm {key[0]} / {key[1]} has no item repeated twice; mix TV is not interpretable there")
