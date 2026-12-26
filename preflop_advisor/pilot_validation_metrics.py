"""Response state, chronology, and claimed-metric gates for pilot exports."""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime, timezone
from typing import Any


def truth(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes"}


def has_nonblank_identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_boolean_fields(row: dict[str, Any], prefix: str, errors: list[str]) -> None:
    accepted = {"true", "false", "1", "0", "yes", "no"}
    for field in ("eligible", "frequency_verified", "ev_verified", "reach_verified", "feedback_shown"):
        value = row.get(field)
        if not isinstance(value, bool) and str(value).strip().lower() not in accepted:
            errors.append(f"{prefix}: {field} must be a boolean value")


def timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def mapping(value: Any) -> dict[str, float] | None:
    value = _decode_mapping(value)
    if not isinstance(value, dict) or any(isinstance(number, bool) for number in value.values()):
        return None
    try:
        result = {str(key): float(number) for key, number in value.items()}
    except (TypeError, ValueError, OverflowError):
        return None
    return result if all(math.isfinite(number) for number in result.values()) else None


def _decode_mapping(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if not value.strip():
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def probabilities(value: Any, actions: set[str]) -> bool:
    distribution = mapping(value)
    return bool(
        distribution is not None
        and set(distribution) == actions
        and all(0 <= number <= 1 for number in distribution.values())
        and math.isclose(sum(distribution.values()), 1.0, abs_tol=1e-6)
    )


def validate_row_timestamps(row: dict[str, Any], prefix: str, errors: list[str]) -> dict[str, datetime | None]:
    fields = {"prompted": "prompted_at", "answered": "answered_at", "feedback": "feedback_at"}
    values = {key: timestamp(row.get(field)) for key, field in fields.items()}
    for name, parsed in values.items():
        field = fields[name]
        if name == "prompted" and not row.get(field):
            errors.append(f"{prefix}: {field} is required")
        elif row.get(field) and parsed is None:
            errors.append(f"{prefix}: {field} must be a timezone-aware ISO-8601 timestamp")
    return values


def validate_response_state(
    row: dict[str, Any],
    prefix: str,
    phase: str,
    item: dict[str, Any],
    times: dict[str, datetime | None],
    state: dict[str, Any],
    errors: list[str],
) -> bool:
    eligible = truth(row.get("eligible"))
    _validate_eligibility(row, prefix, eligible, errors)
    answered = times["answered"]
    if answered:
        _validate_answered_state(row, prefix, phase, item, times, state, eligible, errors)
    else:
        _validate_unanswered_state(row, prefix, times, errors)
    if eligible and answered:
        state["counts"]["eligible"] += 1
    validate_frequency_metrics(row, prefix, item, eligible and bool(answered), answered, state, errors)
    return eligible


def _validate_eligibility(row: dict[str, Any], prefix: str, eligible: bool, errors: list[str]) -> None:
    if not eligible and not row.get("exclusion_reason"):
        errors.append(f"{prefix}: ineligible item requires exclusion_reason")
    if eligible and row.get("exclusion_reason"):
        errors.append(f"{prefix}: eligible item cannot have exclusion_reason")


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
    prompted = times["prompted"]
    if prompted and answered and answered < prompted:
        errors.append(f"{prefix}: answered_at precedes prompted_at")
    if phase == "delayed_assessment" and prompted is None:
        errors.append(f"{prefix}: delayed assessment requires prompted_at")
    if phase == "training" and eligible:
        _record_training_answer(row, item, state, errors, prefix)


def _validate_unanswered_state(
    row: dict[str, Any], prefix: str, times: dict[str, datetime | None], errors: list[str]
) -> None:
    status = row.get("response_status")
    if not isinstance(status, str) or status not in {"missing", "interrupted"}:
        errors.append(f"{prefix}: missing answered_at requires missing or interrupted response_status")
    has_answer = bool(row.get("chosen_action") or row.get("chosen_frequencies"))
    has_feedback = bool(times["feedback"] or truth(row.get("feedback_shown")))
    if has_answer or has_feedback:
        errors.append(f"{prefix}: unanswered presentation cannot include answer or feedback data")


def _validate_chosen_action(row: dict[str, Any], prefix: str, item: dict[str, Any], errors: list[str]) -> None:
    actions = legal_action_set(item)
    if not row.get("chosen_action"):
        errors.append(f"{prefix}: answered row requires chosen_action")
    elif str(row["chosen_action"]) not in actions:
        errors.append(f"{prefix}: chosen_action is not legal for the manifest item")


def legal_action_set(item: dict[str, Any]) -> set[str]:
    actions = item.get("legal_actions")
    return {action for action in actions if isinstance(action, str)} if isinstance(actions, list) else set()


def _record_training_answer(
    row: dict[str, Any], item: dict[str, Any], state: dict[str, Any], errors: list[str], prefix: str
) -> None:
    arm, scenario, item_id = str(row.get("arm", "")), str(item.get("scenario_id")), str(row.get("item_id", ""))
    state["answered_training"][(arm, scenario)] += 1
    actions = legal_action_set(item)
    if not truth(row.get("frequency_verified")) or not has_nonblank_identifier(row.get("frequency_evidence_id")):
        return
    if not probabilities(row.get("reference_frequencies"), actions):
        return
    frequency_reference = mapping(row.get("reference_frequencies"))
    if frequency_reference is None:
        return
    _record_reference_target(row, prefix, arm, scenario, item_id, frequency_reference, state, errors)


def _record_reference_target(
    row: dict[str, Any],
    prefix: str,
    arm: str,
    scenario: str,
    item_id: str,
    reference: dict[str, float],
    state: dict[str, Any],
    errors: list[str],
) -> None:
    key = (arm, str(row.get("context_id", "")), item_id)
    canonical = tuple(sorted(reference.items()))
    previous = state["references"].setdefault(key, canonical)
    if previous != canonical:
        state["inconsistent"].add(key)
        errors.append(f"{prefix}: verified frequency reference contradicts prior responses for this arm/context/item")
        return
    state["answered_item"][(arm, scenario, item_id)] += 1


def validate_feedback(
    row: dict[str, Any], prefix: str, phase: str, times: dict[str, datetime | None], errors: list[str]
) -> None:
    shown, feedback, answered = truth(row.get("feedback_shown")), times["feedback"], times["answered"]
    if phase in {"baseline", "delayed_assessment"} and (shown or feedback):
        errors.append(f"{prefix}: blind {phase} cannot show feedback")
    if phase == "training" and shown:
        if not answered or not feedback or feedback <= answered:
            errors.append(f"{prefix}: training feedback_at must be strictly after answered_at")
    elif feedback:
        errors.append(f"{prefix}: feedback_at requires feedback_shown=true")


def validate_frequency_metrics(
    row: dict[str, Any],
    prefix: str,
    item: dict[str, Any],
    eligible: bool,
    answered: datetime | None,
    state: dict[str, Any],
    errors: list[str],
) -> None:
    if not eligible or not truth(row.get("frequency_verified")):
        return
    if not has_nonblank_identifier(row.get("frequency_evidence_id")):
        errors.append(f"{prefix}: frequency verification requires an evidence reference")
        return
    actions = legal_action_set(item)
    if not probabilities(row.get("reference_frequencies"), actions):
        errors.append(f"{prefix}: verified frequency reference is incomplete or invalid")
        return
    state["counts"]["frequency_reference_claimed_with_evidence_ref"] += 1
    if answered and probabilities(row.get("chosen_frequencies"), actions):
        state["counts"]["frequency_score_claimed"] += 1


def validate_economic_metrics(
    row: dict[str, Any],
    prefix: str,
    item: dict[str, Any],
    eligible: bool,
    answered: datetime | None,
    counts: Counter[str],
    errors: list[str],
) -> None:
    if not eligible or not truth(row.get("ev_verified")) or not truth(row.get("reach_verified")):
        return
    if not has_nonblank_identifier(row.get("ev_evidence_id")) or not has_nonblank_identifier(
        row.get("reach_evidence_id")
    ):
        errors.append(f"{prefix}: EV/reach claims require evidence references")
        return
    actions = legal_action_set(item)
    evs = mapping(row.get("reference_evs"))
    if evs is None or set(evs) != actions:
        errors.append(f"{prefix}: verified EV must cover every legal action")
    elif answered:
        counts["economic_claimed_with_evidence_refs"] += 1


def validate_reference_consistency(
    row: dict[str, Any], prefix: str, item: dict[str, Any], state: dict[str, Any], errors: list[str]
) -> None:
    """Compare verified references for the same artifact/item across all phases and arms."""
    actions = legal_action_set(item)
    for kind in ("frequency", "ev"):
        field = "reference_frequencies" if kind == "frequency" else "reference_evs"
        if not truth(row.get(f"{kind}_verified")) or not has_nonblank_identifier(row.get(f"{kind}_evidence_id")):
            continue
        reference = mapping(row.get(field))
        if reference is None or set(reference) != actions:
            continue
        if kind == "frequency" and not probabilities(reference, actions):
            continue
        key = (kind, str(row.get("artifact_id")), str(row.get("context_id")), str(row.get("item_id")))
        previous = state["all_references"].setdefault(key, reference)
        if previous != reference:
            errors.append(f"{prefix}: verified {kind} reference contradicts prior responses for this item/context")


def validate_delayed_phase(
    manifest: dict[str, Any], prefix: str, phase: str, prompted: datetime | None, errors: list[str]
) -> None:
    if phase != "delayed_assessment":
        return
    completed = timestamp(manifest.get("training_completed_at"))
    delay = manifest.get("assessment_delay_seconds")
    if completed is None or isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
        errors.append("manifest requires training_completed_at and non-negative assessment_delay_seconds")
    elif prompted is None:
        errors.append(f"{prefix}: delayed assessment requires prompted_at")
    elif (prompted - completed).total_seconds() < delay:
        errors.append(f"{prefix}: delayed assessment began before configured delay")
