"""Presentation identity and phase timestamp bookkeeping."""

from __future__ import annotations

from typing import Any

from preflop_advisor.pilot_validation_contract import PHASES
from preflop_advisor.pilot_validation_metrics import timestamp


def record_presentation(
    row: dict[str, Any],
    prefix: str,
    phase: str,
    arm: str,
    item_id: str,
    state: dict[str, Any],
    errors: list[str],
) -> None:
    state["counts"]["presented"] += 1
    presentation_id = _presentation_id(row.get("presentation_id"), prefix, errors)
    _record_unique_presentation(presentation_id, prefix, phase, arm, item_id, _superseded(row, state), state, errors)
    _record_coverage(row, phase, arm, state)
    if phase in {"baseline", "delayed_assessment"} and row.get("response_status") == "answered":
        state["answered_assessments"].add((phase, arm, item_id))
    _record_training_events(row, phase, arm, state)
    _record_phase_bounds(row, phase, arm, state)


def _presentation_id(value: Any, prefix: str, errors: list[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{prefix}: presentation_id must be a nonblank string")
        return ""
    return value.strip()


def _record_unique_presentation(
    presentation_id: str,
    prefix: str,
    phase: str,
    arm: str,
    item_id: str,
    superseded: bool,
    state: dict[str, Any],
    errors: list[str],
) -> None:
    record_key = (phase, arm, item_id, presentation_id)
    duplicate = record_key in state["seen"] or presentation_id in state["presentation_ids"]
    if phase in {"baseline", "delayed_assessment"} and not superseded:
        assessment_key = (phase, arm, item_id)
        duplicate = duplicate or assessment_key in state["seen"]
        state["seen"].add(assessment_key)
    if duplicate:
        errors.append(f"{prefix}: duplicate presentation_id or record")
    state["seen"].add(record_key)
    state["presentation_ids"].add(presentation_id)


def _record_coverage(row: dict[str, Any], phase: str, arm: str, state: dict[str, Any]) -> None:
    if not _superseded(row, state):
        state["phases_by_arm"].add((arm, phase))
        state["phase_scenarios"].add((arm, phase, str(row.get("scenario_id", ""))))
    if phase == "training" and arm:
        state["arm_training"][(arm, str(row.get("scenario_id")))] += 1
        if not _superseded(row, state):
            state["training_by_arm"][arm] += 1


def _superseded(row: dict[str, Any], state: dict[str, Any]) -> bool:
    identifier = row.get("presentation_id")
    return isinstance(identifier, str) and identifier in state["superseded"]


def _record_training_events(row: dict[str, Any], phase: str, arm: str, state: dict[str, Any]) -> None:
    if phase != "training" or not arm:
        return
    for field in ("prompted_at", "answered_at", "feedback_at"):
        observed = timestamp(row.get(field))
        latest = state["latest_training_event"]
        if observed is not None and (latest is None or observed > latest):
            state["latest_training_event"] = observed


def _record_phase_bounds(row: dict[str, Any], phase: str, arm: str, state: dict[str, Any]) -> None:
    if not arm or phase not in PHASES:
        return
    observed_times = [
        parsed
        for field in ("prompted_at", "answered_at", "feedback_at")
        if (parsed := timestamp(row.get(field))) is not None
    ]
    if not observed_times:
        return
    key = (arm, phase)
    bounds = state["phase_bounds"].setdefault(key, [min(observed_times), max(observed_times)])
    bounds[0] = min(bounds[0], min(observed_times))
    bounds[1] = max(bounds[1], max(observed_times))


def superseded_presentations(rows: list[dict[str, Any]]) -> set[str]:
    """Identify interrupted prompts followed by an answer to the same item."""
    groups: dict[tuple[str, str, str], list[tuple[Any, dict[str, Any]]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = (str(row.get("phase", "")), str(row.get("arm", "")), str(row.get("item_id", "")))
        moment = timestamp(row.get("prompted_at"))
        if moment is not None:
            groups.setdefault(key, []).append((moment, row))
    superseded: set[str] = set()
    for group in groups.values():
        pending: list[str] = []
        for _, row in sorted(group, key=lambda pair: pair[0]):
            identifier = row.get("presentation_id")
            if row.get("response_status") == "interrupted" and isinstance(identifier, str):
                pending.append(identifier)
            elif row.get("response_status") == "answered":
                superseded.update(pending)
                pending.clear()
    return superseded
