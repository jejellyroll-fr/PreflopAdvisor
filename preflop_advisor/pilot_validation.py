"""Validation for versioned, item-level human pilot exports.

This module checks provenance, assignment boundaries, answer capture, and whether
metrics are eligible. It does not manufacture references or grade a participant.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

SCHEMA = "preflopadvisor-pilot/v2"
SCENARIOS = {"BTN_FIRST_IN", "BTN_VS_LIMPERS", "BB_VS_BTN_OPEN"}
PHASES = {"baseline", "training", "delayed_assessment"}


@dataclass(frozen=True)
class PilotValidation:
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    counts: dict[str, int]

    @property
    def valid(self) -> bool:
        return not self.errors


def _truth(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes"}


def _validate_boolean_fields(row: dict[str, Any], prefix: str, errors: list[str]) -> None:
    accepted = {"true", "false", "1", "0", "yes", "no"}
    for field in ("eligible", "frequency_verified", "ev_verified", "reach_verified", "feedback_shown"):
        value = row.get(field)
        if isinstance(value, bool):
            continue
        if str(value).strip().lower() not in accepted:
            errors.append(f"{prefix}: {field} must be a boolean value")


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _mapping(value: Any) -> dict[str, float] | None:
    value = _decode_mapping(value)
    if not isinstance(value, dict):
        return None
    if any(isinstance(number, bool) for number in value.values()):
        return None
    try:
        result = {str(key): float(number) for key, number in value.items()}
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(number) for number in result.values()):
        return None
    return result


def _decode_mapping(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if not value.strip():
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _probabilities(value: Any, actions: set[str]) -> bool:
    distribution = _mapping(value)
    return bool(
        distribution is not None
        and set(distribution) == actions
        and all(0 <= number <= 1 for number in distribution.values())
        and math.isclose(sum(distribution.values()), 1.0, abs_tol=1e-6)
    )


def validate_pilot_data(manifest: dict[str, Any], rows: list[dict[str, Any]]) -> PilotValidation:
    """Validate an item-level CSV export against its versioned input manifest.

    EV counts remain zero unless per-item EVs cover every legal action and both
    `ev_verified` and `reach_verified` are true. This function never computes EV loss.
    """
    errors: list[str] = []
    warnings: list[str] = []
    context = _validate_manifest_header(manifest, errors)
    items = _validate_manifest_items(manifest, errors)
    state = _new_row_state()
    for index, row in enumerate(rows, start=2):
        _validate_response_row(row, index, manifest, context, items, errors, state)
    if not rows:
        errors.append("response export is empty")
    _finalize_denominators(manifest, context, state, errors, warnings)
    return PilotValidation(tuple(errors), tuple(warnings), dict(state["counts"]))


def _validate_manifest_header(manifest: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    _validate_manifest_identity(manifest, errors)
    _validate_manifest_assignment(manifest, errors)
    return _validate_manifest_context(manifest, errors)


def _validate_manifest_identity(manifest: dict[str, Any], errors: list[str]) -> None:
    if manifest.get("schema") != SCHEMA:
        errors.append(f"manifest schema must be {SCHEMA}")
    if (
        not manifest.get("run_id")
        or isinstance(manifest.get("seed"), bool)
        or not isinstance(manifest.get("seed"), int)
    ):
        errors.append("manifest requires run_id and integer seed")
    participant = manifest.get("participant_id")
    if not isinstance(participant, str) or not participant.strip():
        errors.append("manifest requires a pseudonymous participant_id")


def _validate_manifest_assignment(manifest: dict[str, Any], errors: list[str]) -> None:
    arms = manifest.get("expected_arms")
    if not isinstance(arms, list) or not arms or any(not isinstance(arm, str) or not arm for arm in arms):
        errors.append("manifest expected_arms must be a non-empty list of arm IDs")
    elif len(set(arms)) != len(arms):
        errors.append("manifest expected_arms must be unique")
    phases = manifest.get("expected_phases")
    if not isinstance(phases, list) or any(not isinstance(phase, str) for phase in phases) or set(phases) != PHASES:
        errors.append("manifest expected_phases must declare all required phases")
    expected_scenarios = manifest.get("expected_scenarios")
    if (
        not isinstance(expected_scenarios, list)
        or any(not isinstance(scenario, str) for scenario in expected_scenarios)
        or set(expected_scenarios) != SCENARIOS
    ):
        errors.append("manifest expected_scenarios must declare all three pilot scenarios")
    if manifest.get("export_state") not in {"partial", "complete"}:
        errors.append("manifest export_state must be partial or complete")
    if (
        isinstance(manifest.get("budget"), bool)
        or not isinstance(manifest.get("budget"), int)
        or manifest.get("budget", 0) <= 0
    ):
        errors.append("manifest budget must be a positive integer")


def _declared_string_set(value: Any) -> set[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return set()
    return set(value)


def _validate_manifest_context(manifest: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    context = manifest.get("context")
    if not isinstance(context, dict) or not all(
        context.get(key) for key in ("context_id", "source_id", "source_hash", "artifact_id")
    ):
        errors.append("manifest context requires context_id, source_id, source_hash, and artifact_id")
        return {}
    return context


def _validate_manifest_items(manifest: dict[str, Any], errors: list[str]) -> dict[str, dict[str, Any]]:
    raw_items = manifest.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        errors.append("manifest items must be a non-empty list")
        return {}
    items: dict[str, dict[str, Any]] = {}
    for item in raw_items:
        _validate_item(item, items, errors)
    _validate_family_isolation(items, errors)
    _validate_scenario_coverage(items, errors)
    return items


def _validate_item(item: Any, items: dict[str, dict[str, Any]], errors: list[str]) -> None:
    if not isinstance(item, dict) or not item.get("item_id"):
        errors.append("every manifest item requires item_id")
        return
    item_id = str(item["item_id"])
    if item_id in items:
        errors.append(f"duplicate manifest item_id: {item_id}")
        return
    items[item_id] = item
    if item.get("scenario_id") not in SCENARIOS:
        errors.append(f"item {item_id} has unknown scenario_id")
    if item.get("split") not in {"practice", "holdout"}:
        errors.append(f"item {item_id} split must be practice or holdout")
    if not item.get("family_id"):
        errors.append(f"item {item_id} requires family_id")
    actions = item.get("legal_actions")
    if not isinstance(actions, list) or len(actions) < 2 or len(set(map(str, actions))) != len(actions):
        errors.append(f"item {item_id} requires at least two unique legal actions")


def _validate_family_isolation(items: dict[str, dict[str, Any]], errors: list[str]) -> None:
    families: dict[str, str] = {}
    for item in items.values():
        family, split = str(item.get("family_id", "")), str(item.get("split", ""))
        if family in families and families[family] != split:
            errors.append(f"isomorphic family {family} crosses practice/holdout split")
        families[family] = split


def _validate_scenario_coverage(items: dict[str, dict[str, Any]], errors: list[str]) -> None:
    represented = {item.get("scenario_id") for item in items.values()}
    if represented != SCENARIOS:
        errors.append("manifest must include all three PLO4 pilot scenarios")
    for scenario in SCENARIOS:
        splits = {item.get("split") for item in items.values() if item.get("scenario_id") == scenario}
        if splits != {"practice", "holdout"}:
            errors.append(f"scenario {scenario} requires both practice and holdout items")


def _new_row_state() -> dict[str, Any]:
    return {
        "counts": Counter(),
        "seen": set(),
        "presentation_ids": set(),
        "phases_by_arm": set(),
        "phase_scenarios": set(),
        "latest_training_event": None,
        "phase_bounds": {},
        "arm_training": Counter(),
        "training_by_arm": Counter(),
        "answered_training": Counter(),
        "answered_item": Counter(),
        "references": {},
        "inconsistent": set(),
    }


def _validate_response_row(
    row: dict[str, Any],
    index: int,
    manifest: dict[str, Any],
    context: dict[str, Any],
    items: dict[str, dict[str, Any]],
    errors: list[str],
    state: dict[str, Any],
) -> None:
    prefix = f"row {index}"
    if _missing_response_columns(row, prefix, errors):
        return
    _validate_boolean_fields(row, prefix, errors)
    item_id = str(row.get("item_id", ""))
    item = items.get(item_id)
    if item is None:
        errors.append(f"{prefix}: item_id {item_id!r} is absent from manifest")
        return
    phase, arm = _validate_row_identity(row, prefix, manifest, context, item, errors)
    _record_presentation(row, prefix, phase, arm, item_id, state, errors)
    times = _validate_row_timestamps(row, prefix, errors)
    eligible = _validate_response_state(row, prefix, phase, item, times, state, errors)
    _validate_feedback(row, prefix, phase, times, errors)
    _validate_economic_metrics(
        row, prefix, item, eligible and bool(times["answered"]), times["answered"], state["counts"], errors
    )
    _validate_delayed_phase(manifest, prefix, phase, times["prompted"], errors)


def _missing_response_columns(row: dict[str, Any], prefix: str, errors: list[str]) -> bool:
    required = {
        "run_id",
        "seed",
        "arm",
        "phase",
        "item_id",
        "scenario_id",
        "family_id",
        "source_id",
        "source_hash",
        "context_id",
        "budget",
        "eligible",
        "exclusion_reason",
        "prompted_at",
        "answered_at",
        "feedback_at",
        "chosen_action",
        "chosen_frequencies",
        "reference_frequencies",
        "frequency_verified",
        "reference_evs",
        "ev_verified",
        "reach_verified",
        "feedback_shown",
        "response_status",
        "participant_id",
        "presentation_id",
        "artifact_id",
        "frequency_evidence_id",
        "ev_evidence_id",
        "reach_evidence_id",
    }
    missing = sorted(required - row.keys())
    if not missing:
        return False
    errors.append(f"{prefix}: missing columns {', '.join(missing)}")
    return True


def _validate_row_identity(
    row: dict[str, Any],
    prefix: str,
    manifest: dict[str, Any],
    context: dict[str, Any],
    item: dict[str, Any],
    errors: list[str],
) -> tuple[str, str]:
    phase, arm = _validate_row_assignment(row, prefix, manifest, item, errors)
    _validate_row_item_context(row, prefix, context, item, errors)
    return phase, arm


def _validate_row_assignment(
    row: dict[str, Any], prefix: str, manifest: dict[str, Any], item: dict[str, Any], errors: list[str]
) -> tuple[str, str]:
    if str(row.get("run_id", "")) != str(manifest.get("run_id")):
        errors.append(f"{prefix}: run_id differs from manifest")
    if str(row.get("seed", "")) != str(manifest.get("seed")):
        errors.append(f"{prefix}: seed differs from manifest")
    if row.get("participant_id") != manifest.get("participant_id"):
        errors.append(f"{prefix}: participant_id differs from manifest")
    if row.get("arm") not in manifest.get("expected_arms", []):
        errors.append(f"{prefix}: arm is not in expected_arms")
    if str(row.get("budget", "")) != str(manifest.get("budget")):
        errors.append(f"{prefix}: budget differs from manifest")
    phase, arm = str(row.get("phase", "")), str(row.get("arm", ""))
    if phase not in PHASES:
        errors.append(f"{prefix}: unknown phase {phase!r}")
    if not arm:
        errors.append(f"{prefix}: arm is required")
    expected_split = "practice" if phase == "training" else "holdout"
    if phase in PHASES and item.get("split") != expected_split:
        errors.append(f"{prefix}: {phase} item is on the wrong family split")
    return phase, arm


def _validate_row_item_context(
    row: dict[str, Any], prefix: str, context: dict[str, Any], item: dict[str, Any], errors: list[str]
) -> None:
    if row.get("scenario_id") != item.get("scenario_id") or row.get("family_id") != item.get("family_id"):
        errors.append(f"{prefix}: scenario/family differs from manifest")
    if row.get("source_id") != context.get("source_id") or row.get("source_hash") != context.get("source_hash"):
        errors.append(f"{prefix}: source identity differs from manifest")
    if row.get("context_id") != context.get("context_id"):
        errors.append(f"{prefix}: context_id differs from manifest")
    if row.get("artifact_id") != context.get("artifact_id"):
        errors.append(f"{prefix}: artifact_id differs from manifest")


def _record_presentation(
    row: dict[str, Any],
    prefix: str,
    phase: str,
    arm: str,
    item_id: str,
    state: dict[str, Any],
    errors: list[str],
) -> None:
    counts = state["counts"]
    counts["presented"] += 1
    raw_presentation_id = row.get("presentation_id")
    presentation_id = raw_presentation_id.strip() if isinstance(raw_presentation_id, str) else ""
    duplicate = (phase, arm, item_id, presentation_id)
    if not presentation_id:
        errors.append(f"{prefix}: presentation_id must be a nonblank string")
    if duplicate in state["seen"] or presentation_id in state["presentation_ids"]:
        errors.append(f"{prefix}: duplicate presentation_id or record")
    state["seen"].add(duplicate)
    state["presentation_ids"].add(presentation_id)
    state["phases_by_arm"].add((arm, phase))
    state["phase_scenarios"].add((arm, phase, str(row.get("scenario_id", ""))))
    if phase == "training" and arm:
        state["arm_training"][(arm, str(row.get("scenario_id")))] += 1
        state["training_by_arm"][arm] += 1
        for field in ("prompted_at", "answered_at", "feedback_at"):
            observed = _timestamp(row.get(field))
            latest = state["latest_training_event"]
            if observed is not None and (latest is None or observed > latest):
                state["latest_training_event"] = observed
    observed_times = [
        value for field in ("prompted_at", "answered_at", "feedback_at") if (value := _timestamp(row.get(field)))
    ]
    if arm and phase in PHASES and observed_times:
        key = (arm, phase)
        bounds = state["phase_bounds"].setdefault(key, [min(observed_times), max(observed_times)])
        bounds[0] = min(bounds[0], min(observed_times))
        bounds[1] = max(bounds[1], max(observed_times))


def _validate_row_timestamps(row: dict[str, Any], prefix: str, errors: list[str]) -> dict[str, datetime | None]:
    fields = {"prompted": "prompted_at", "answered": "answered_at", "feedback": "feedback_at"}
    values = {key: _timestamp(row.get(field)) for key, field in fields.items()}
    for name, parsed in values.items():
        field = fields[name]
        if name == "prompted" and not row.get(field):
            errors.append(f"{prefix}: {field} is required")
        elif row.get(field) and parsed is None:
            errors.append(f"{prefix}: {field} must be a timezone-aware ISO-8601 timestamp")
    return values


def _validate_response_state(
    row: dict[str, Any],
    prefix: str,
    phase: str,
    item: dict[str, Any],
    times: dict[str, datetime | None],
    state: dict[str, Any],
    errors: list[str],
) -> bool:
    eligible = _truth(row.get("eligible"))
    if not eligible and not row.get("exclusion_reason"):
        errors.append(f"{prefix}: ineligible item requires exclusion_reason")
    if eligible and row.get("exclusion_reason"):
        errors.append(f"{prefix}: eligible item cannot have exclusion_reason")
    answered = times["answered"]
    if answered:
        _validate_answered_state(row, prefix, phase, item, times, state, eligible, errors)
    else:
        _validate_unanswered_state(row, prefix, times, errors)
    if eligible and answered:
        state["counts"]["eligible"] += 1
    _validate_frequency_metrics(row, prefix, item, eligible and bool(answered), answered, state, errors)
    return eligible


def _validate_answered_state(
    row: dict[str, Any],
    prefix: str,
    phase: str,
    item: dict[str, Any],
    times: dict[str, datetime | None],
    state: dict[str, Any],
    eligible: bool,
    errors: list[str],
) -> None:
    answered = times["answered"]
    if row.get("response_status") != "answered":
        errors.append(f"{prefix}: answered_at requires response_status=answered")
    state["counts"]["answered"] += 1
    _validate_chosen_action(row, prefix, item, errors)
    if times["prompted"] and answered and answered < times["prompted"]:
        errors.append(f"{prefix}: answered_at precedes prompted_at")
    if phase == "delayed_assessment" and times["prompted"] is None:
        errors.append(f"{prefix}: delayed assessment requires prompted_at")
    if phase == "training" and eligible:
        _record_training_answer(row, item, state, errors, prefix)


def _validate_unanswered_state(
    row: dict[str, Any], prefix: str, times: dict[str, datetime | None], errors: list[str]
) -> None:
    if row.get("response_status") not in {"missing", "interrupted"}:
        errors.append(f"{prefix}: missing answered_at requires missing or interrupted response_status")
    has_answer = bool(row.get("chosen_action") or row.get("chosen_frequencies"))
    has_feedback = bool(times["feedback"] or _truth(row.get("feedback_shown")))
    if has_answer or has_feedback:
        errors.append(f"{prefix}: unanswered presentation cannot include answer or feedback data")


def _validate_chosen_action(row: dict[str, Any], prefix: str, item: dict[str, Any], errors: list[str]) -> None:
    if not row.get("chosen_action"):
        errors.append(f"{prefix}: answered row requires chosen_action")
    elif str(row["chosen_action"]) not in {str(action) for action in item.get("legal_actions", [])}:
        errors.append(f"{prefix}: chosen_action is not legal for the manifest item")


def _record_training_answer(
    row: dict[str, Any],
    item: dict[str, Any],
    state: dict[str, Any],
    errors: list[str],
    prefix: str,
) -> None:
    arm, scenario, item_id = str(row.get("arm", "")), str(item.get("scenario_id")), str(row.get("item_id", ""))
    state["answered_training"][(arm, scenario)] += 1
    actions = {str(action) for action in item.get("legal_actions", [])}
    if (
        not _truth(row.get("frequency_verified"))
        or not row.get("frequency_evidence_id")
        or not _probabilities(row.get("reference_frequencies"), actions)
    ):
        return
    frequency_reference = _mapping(row.get("reference_frequencies"))
    if frequency_reference is None:
        return
    key = (arm, str(row.get("context_id", "")), item_id)
    canonical = tuple(sorted(frequency_reference.items()))
    previous = state["references"].setdefault(key, canonical)
    if previous != canonical:
        state["inconsistent"].add(key)
        errors.append(f"{prefix}: verified frequency reference contradicts prior responses for this arm/context/item")
        return
    state["answered_item"][(arm, scenario, item_id)] += 1


def _validate_feedback(
    row: dict[str, Any], prefix: str, phase: str, times: dict[str, datetime | None], errors: list[str]
) -> None:
    shown, feedback, answered = _truth(row.get("feedback_shown")), times["feedback"], times["answered"]
    if phase in {"baseline", "delayed_assessment"} and (shown or feedback):
        errors.append(f"{prefix}: blind {phase} cannot show feedback")
    if phase == "training" and shown:
        if not answered or not feedback or feedback <= answered:
            errors.append(f"{prefix}: training feedback_at must be strictly after answered_at")
    elif feedback:
        errors.append(f"{prefix}: feedback_at requires feedback_shown=true")


def _validate_frequency_metrics(
    row: dict[str, Any],
    prefix: str,
    item: dict[str, Any],
    eligible: bool,
    answered: datetime | None,
    state: dict[str, Any],
    errors: list[str],
) -> None:
    if not eligible or not _truth(row.get("frequency_verified")):
        return
    if not row.get("frequency_evidence_id"):
        errors.append(f"{prefix}: frequency verification requires an evidence reference")
        return
    actions = {str(action) for action in item.get("legal_actions", [])}
    if not _probabilities(row.get("reference_frequencies"), actions):
        errors.append(f"{prefix}: verified frequency reference is incomplete or invalid")
        return
    state["counts"]["frequency_reference_claimed_with_evidence_ref"] += 1
    if answered and _probabilities(row.get("chosen_frequencies"), actions):
        state["counts"]["frequency_score_claimed"] += 1


def _validate_economic_metrics(
    row: dict[str, Any],
    prefix: str,
    item: dict[str, Any],
    eligible: bool,
    answered: datetime | None,
    counts: Counter[str],
    errors: list[str],
) -> None:
    if not eligible or not _truth(row.get("ev_verified")) or not _truth(row.get("reach_verified")):
        return
    if not row.get("ev_evidence_id") or not row.get("reach_evidence_id"):
        errors.append(f"{prefix}: EV/reach claims require evidence references")
        return
    actions = {str(action) for action in item.get("legal_actions", [])}
    evs = _mapping(row.get("reference_evs"))
    if evs is None or set(evs) != actions:
        errors.append(f"{prefix}: verified EV must cover every legal action")
    elif answered:
        counts["economic_claimed_with_evidence_refs"] += 1


def _validate_delayed_phase(
    manifest: dict[str, Any],
    prefix: str,
    phase: str,
    prompted: datetime | None,
    errors: list[str],
) -> None:
    if phase != "delayed_assessment":
        return
    completed = _timestamp(manifest.get("training_completed_at"))
    delay = manifest.get("assessment_delay_seconds")
    if completed is None or isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
        errors.append("manifest requires training_completed_at and non-negative assessment_delay_seconds")
    elif prompted is None:
        errors.append(f"{prefix}: delayed assessment requires prompted_at")
    elif prompted < completed + timedelta(seconds=delay):
        errors.append(f"{prefix}: delayed assessment began before configured delay")


def _finalize_denominators(
    manifest: dict[str, Any],
    context: dict[str, Any],
    state: dict[str, Any],
    errors: list[str],
    warnings: list[str],
) -> None:
    if manifest.get("export_state") == "partial":
        _suppress_partial_metrics(state, warnings)
        return
    _validate_completion_coverage(manifest, state, errors)
    _validate_completion_chronology(manifest, state, errors)
    _finalize_training_budget(manifest, state, errors)
    _finalize_mix_eligibility(context, state, warnings)


def _suppress_partial_metrics(state: dict[str, Any], warnings: list[str]) -> None:
    warnings.append("export is explicitly partial; completed-study metrics are unavailable")
    for metric in (
        "frequency_reference_claimed_with_evidence_ref",
        "frequency_score_claimed",
        "economic_claimed_with_evidence_refs",
    ):
        state["counts"].pop(metric, None)
    state["counts"]["mix_tv_eligible_item_contexts"] = 0


def _validate_completion_coverage(manifest: dict[str, Any], state: dict[str, Any], errors: list[str]) -> None:
    expected_arms = _declared_string_set(manifest.get("expected_arms"))
    expected_phases = _declared_string_set(manifest.get("expected_phases"))
    expected_scenarios = _declared_string_set(manifest.get("expected_scenarios"))
    phase_coverage = {(arm, phase) for arm in expected_arms for phase in expected_phases}
    if state["phases_by_arm"] != phase_coverage:
        errors.append("complete export is missing an expected arm or phase")
    scenario_coverage = {
        (arm, phase, scenario) for arm in expected_arms for phase in expected_phases for scenario in expected_scenarios
    }
    if state["phase_scenarios"] != scenario_coverage:
        errors.append("complete export is missing an expected arm/phase/scenario")


def _validate_completion_chronology(manifest: dict[str, Any], state: dict[str, Any], errors: list[str]) -> None:
    for arm in _declared_string_set(manifest.get("expected_arms")):
        baseline = state["phase_bounds"].get((arm, "baseline"))
        training_bounds = state["phase_bounds"].get((arm, "training"))
        if baseline and training_bounds and baseline[1] > training_bounds[0]:
            errors.append(f"arm {arm} training began before baseline assessment completed")
    completed = _timestamp(manifest.get("training_completed_at"))
    latest = state["latest_training_event"]
    if completed is None or (latest is not None and completed < latest):
        errors.append("training_completed_at must be timezone-aware and no earlier than the latest training event")


def _finalize_training_budget(manifest: dict[str, Any], state: dict[str, Any], errors: list[str]) -> None:
    training = state["training_by_arm"]
    expected_arms = _declared_string_set(manifest.get("expected_arms"))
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
