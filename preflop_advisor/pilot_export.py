"""Convert captured study rows using an operator-prepared pilot manifest.

The operator supplies scenario metadata and evidence attestations. This module
checks bindings and captured values, but cannot independently certify a source.
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime
from typing import Any

from .history import canonical_hand_key
from .pilot_validation import validate_pilot_data
from .pilot_validation_contract import GAME_FIELDS, ITEM_FIELDS, SCENARIOS
from .pilot_validation_metrics import timestamp
from .practice_study import POLICIES, StudyAssignment
from .simulation_catalog import kind_of_action


def build_pilot_export(
    study: dict[str, Any], manifest: dict[str, Any], *, complete: bool = False
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build a validated v2 export without modifying either input.

    A manifest must bind the exact publication and explicitly describe every
    captured item. Evidence claims are opt-in and must match captured vectors.
    """
    plan, arms = _study_assignment(study)
    output = deepcopy(manifest)
    context, seats = _pilot_context(study, output, complete)
    output.update(
        seed=plan.seed,
        budget=plan.budget,
        assessment_delay_seconds=plan.assessment_delay_seconds,
        export_state="complete" if complete else "partial",
        arm_order=study.get("arm_order"),
    )
    items = _index_items(output.get("items"))
    _check_splits(items, plan)
    _check_scenario_assignment(items, plan)
    for item in items.values():
        _check_item(item, None, seats)
    if complete:
        _check_node_metadata(items, context)
    rows = _collect_rows(arms, output, context, items, seats)
    _check_baseline_order(rows)
    output["training_completed_at"] = _training_completion(rows, plan.budget)
    result = validate_pilot_data(output, rows)
    if not result.valid:
        raise ValueError("Invalid pilot export: " + "; ".join(result.errors[:8]))
    return output, rows


def _study_assignment(study: dict[str, Any]) -> tuple[StudyAssignment, dict[str, Any]]:
    if study.get("schema") != "preflopadvisor-study-presentations/v1":
        raise ValueError("Unsupported study presentation schema")
    assignment = study.get("assignment")
    generation = study.get("generation_context")
    arms = study.get("arms")
    if not isinstance(assignment, dict) or not isinstance(generation, dict) or not isinstance(arms, dict):
        raise TypeError("Study assignment, pinned generation and arms are required")
    if set(arms) != set(POLICIES) or not assignment.get("baseline_required"):
        raise ValueError("A study with all arms and a blind baseline is required")
    plan = _assignment(assignment)
    if study.get("arm_order") not in (list(plan.arm_order), plan.arm_order):
        raise ValueError("Study arm order differs from the seeded assignment")
    return plan, arms


def _pilot_context(study: dict[str, Any], output: dict[str, Any], complete: bool) -> tuple[dict[str, Any], list[str]]:
    if complete:
        environment = output.get("environment")
        if not isinstance(environment, dict) or any(
            not isinstance(environment.get(key), str) or not environment[key].strip()
            for key in ("app_commit", "os", "python", "qt")
        ):
            raise ValueError("Complete exports require application and environment metadata")
    context = output.get("context")
    if not isinstance(context, dict):
        raise TypeError("Pilot context is required")
    _check_generation(study["generation_context"], context)
    seats = _check_seats(context, context.get("seat_order"))
    return context, seats


def _check_seats(context: dict[str, Any], seats: Any) -> list[str]:
    if not _valid_seat_order(seats):
        raise ValueError("Pilot context requires PLO4 and an explicit six-seat action order")
    if context.get("variant") != "PLO4" or str(context.get("players")) != "6":
        raise ValueError("Pilot context requires PLO4 and an explicit six-seat action order")
    return list(seats)


def _valid_seat_order(seats: Any) -> bool:
    if not isinstance(seats, list) or len(seats) != 6:
        return False
    if any(not isinstance(seat, str) or not seat.strip() for seat in seats):
        return False
    return len(set(seats)) == 6 and seats[3] in {"BU", "BTN"} and seats[4:] == ["SB", "BB"]


def _collect_rows(
    arms: dict[str, Any],
    manifest: dict[str, Any],
    context: dict[str, Any],
    items: dict[str, dict[str, Any]],
    seats: list[str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    references: dict[str, tuple[Any, Any]] = {}
    for arm in POLICIES:
        rows.extend(_arm_rows(arms[arm], manifest, context, items, seats, arm, references))
    return rows


def _arm_rows(
    presentations: Any,
    manifest: dict[str, Any],
    context: dict[str, Any],
    items: dict[str, dict[str, Any]],
    seats: list[str],
    arm: str,
    references: dict[str, tuple[Any, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(presentations, list):
        raise TypeError("Invalid study presentations")
    return [_convert_row(row, manifest, context, items, seats, arm, references) for row in presentations]


def _convert_row(
    row: Any,
    manifest: dict[str, Any],
    context: dict[str, Any],
    items: dict[str, dict[str, Any]],
    seats: list[str],
    arm: str,
    references: dict[str, tuple[Any, Any]],
) -> dict[str, Any]:
    if not isinstance(row, dict) or not isinstance(row.get("item_id"), str):
        raise TypeError("Invalid study presentation or item ID")
    item_id = row["item_id"]
    item = items.get(item_id)
    if item is None:
        raise ValueError("A captured item is absent from the pilot manifest")
    _check_item(item, row, seats)
    reason = row.get("selection_reason")
    if reason is not None and (row.get("phase") != "training" or not isinstance(reason, str) or not reason.strip()):
        raise ValueError("Selection reasons are only recorded for training presentations")
    reference = (row.get("target_frequencies"), row.get("reference_evs_bb"))
    if references.setdefault(item_id, reference) != reference:
        raise ValueError("Captured references differ for the same pinned item")
    if row.get("interrupted") and row.get("answered_at"):
        raise ValueError("An interrupted presentation cannot contain an answer")
    return _response(manifest, context, item, row, arm)


def _training_completion(rows: list[dict[str, Any]], budget: int) -> str | None:
    if not all(_arm_training_finished(rows, arm, budget) for arm in POLICIES):
        return None
    times = _training_event_times(rows)
    return max(times).isoformat() if times else None


def _arm_training_finished(rows: list[dict[str, Any]], arm: str, budget: int) -> bool:
    training = (row for row in rows if row["arm"] == arm and row["phase"] == "training")
    return sum(1 for row in training if row["response_status"] == "answered") == budget


def _training_event_times(rows: list[dict[str, Any]]) -> list[datetime]:
    return [
        _event_time(row[field])
        for row in rows
        if row["phase"] == "training"
        for field in ("prompted_at", "answered_at", "feedback_at")
        if row[field]
    ]


def _event_time(value: Any) -> datetime:
    moment = timestamp(value)
    if moment is None:
        raise ValueError("Invalid study timestamp")
    return moment


def _assignment(raw: dict[str, Any]) -> StudyAssignment:
    try:
        return StudyAssignment(
            seed=raw["seed"],
            budget=raw["budget"],
            practice_ids=tuple(raw["practice_ids"]),
            holdout_ids=tuple(raw["holdout_ids"]),
            assessment_delay_seconds=raw["assessment_delay_seconds"],
            baseline_required=raw["baseline_required"],
            scenario_by_item=tuple((item, scenario) for item, scenario in raw.get("scenario_by_item", ())),
        )
    except (KeyError, TypeError) as error:
        raise ValueError("Invalid study assignment") from error


def _check_splits(items: dict[str, dict[str, Any]], plan: StudyAssignment) -> None:
    if set(items) != set(plan.practice_ids) | set(plan.holdout_ids):
        raise ValueError("Pilot items differ from the saved assignment")
    for split, ids in (("practice", plan.practice_ids), ("holdout", plan.holdout_ids)):
        if any(item_id not in items or items[item_id].get("split") != split for item_id in ids):
            raise ValueError("Pilot item splits differ from the saved assignment")


def _check_scenario_assignment(items: dict[str, dict[str, Any]], plan: StudyAssignment) -> None:
    for item_id, scenario in plan.scenario_by_item:
        if items[item_id].get("scenario_id") != scenario:
            raise ValueError("Pilot scenario differs from the saved assignment")


def _check_node_metadata(items: dict[str, dict[str, Any]], context: dict[str, Any]) -> None:
    stack = context.get("effective_stack")
    if not _has_metadata(stack):
        raise ValueError("Complete pilot context requires effective_stack")
    for item in items.values():
        if item.get("effective_stack") != stack:
            raise ValueError("Pilot item effective stack differs from the declared context")
        fields = ["source_node_id", "pot"]
        if item.get("scenario_id") == "BB_VS_BTN_OPEN":
            fields.append("open_size")
        for field in fields:
            value = item.get(field)
            if not _has_metadata(value):
                raise ValueError(f"Complete pilot items require {field}")


def _has_metadata(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (str, int, float)) and bool(str(value).strip())


def _check_baseline_order(rows: list[dict[str, Any]]) -> None:
    baseline = [_event_time(row["answered_at"]) for row in rows if row["phase"] == "baseline" and row["answered_at"]]
    training = [_event_time(row["prompted_at"]) for row in rows if row["phase"] == "training"]
    if baseline and training and max(baseline) > min(training):
        raise ValueError("Training began before all blind baselines finished")


def _check_generation(generation: dict[str, Any], context: dict[str, Any]) -> None:
    bindings = {
        "artifact_id": "generation_id",
        "source_hash": "manifest_digest",
        "source_id": "source",
        "context_id": "context_id",
    }
    for field, source in bindings.items():
        if not generation.get(source) or context.get(field) != generation[source]:
            raise ValueError(f"Pilot {field} differs from the pinned study generation")


def _index_items(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, list):
        raise TypeError("Pilot items are required")
    result = {}
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("item_id"), str):
            raise TypeError("Invalid pilot item")
        key = item["item_id"]
        if key in result:
            raise ValueError("Duplicate pilot item")
        result[key] = item
    return result


def _check_item(item: dict[str, Any], presentation: dict[str, Any] | None, seats: list[str]) -> None:
    try:
        identity = json.loads(item["item_id"])
        hand, hero, line = identity["hand"], identity["hero"], identity["line"]
        legal = set(item["legal_actions"])
        actions = set(presentation["target_frequencies"]) if presentation is not None else legal
        matches = (
            item["hero_hand"] == hand
            and item["position"] == hero
            and item["action_prefix"] == json.dumps(line, separators=(",", ":"))
            and item["family_id"] == canonical_hand_key(hand)
            and actions == legal
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Invalid pilot item identity or actions") from error
    if not matches:
        raise ValueError("Pilot item differs from the captured hand, line, family or actions")
    if not _scenario_matches(item.get("scenario_id"), hero, line, seats):
        raise ValueError("Pilot scenario differs from the captured action prefix")


def _scenario_matches(scenario: Any, hero: str, line: Any, seats: list[str]) -> bool:
    if not _valid_line(line):
        return False
    if scenario in {"BTN_FIRST_IN", "BTN_VS_LIMPERS"}:
        return _button_scenario(scenario, hero, line, seats)
    if scenario == "BB_VS_BTN_OPEN":
        return _blind_scenario(hero, line, seats)
    return False


def pilot_scenario_for_item(item_id: str, seats: list[str]) -> str | None:
    """Classify an exact saved node by its ordered action prefix."""
    if len(seats) != 6:
        return None
    try:
        identity = json.loads(item_id)
        return pilot_scenario_for_node(identity["hero"], identity["line"], seats)
    except (KeyError, TypeError, ValueError):
        return None


def pilot_scenario_for_node(hero: str, line: Any, seats: list[str]) -> str | None:
    """Classify an explicit provider path using the same rules as export."""
    if len(seats) != 6:
        return None
    for scenario in sorted(SCENARIOS):
        if _scenario_matches(scenario, hero, line, seats):
            return scenario
    return None


def _valid_line(line: Any) -> bool:
    return isinstance(line, list) and all(
        isinstance(step, list) and len(step) == 2 and all(isinstance(part, str) for part in step) for step in line
    )


def _button_scenario(scenario: str, hero: str, line: list[list[str]], seats: list[str]) -> bool:
    if hero != seats[3] or [step[0] for step in line] != seats[:3]:
        return False
    kinds = [kind_of_action(step[1]) for step in line]
    if scenario == "BTN_FIRST_IN":
        return kinds == ["Fold"] * 3
    return "Call" in kinds and all(kind in {"Fold", "Call"} for kind in kinds)


def _blind_scenario(hero: str, line: list[list[str]], seats: list[str]) -> bool:
    if hero != seats[5] or [step[0] for step in line] != seats[:5]:
        return False
    kinds = [kind_of_action(step[1]) for step in line]
    return kinds[:3] == ["Fold"] * 3 and kinds[3] == "Raise" and kinds[4] in {"Fold", "Call", "Raise"}


def _response(
    manifest: dict[str, Any], context: dict[str, Any], item: dict[str, Any], row: dict[str, Any], arm: str
) -> dict[str, Any]:
    phase = row.get("phase")
    answered = bool(row.get("answered_at"))
    feedback = row.get("feedback_at")
    evidence = item.get("evidence", {})
    if not isinstance(evidence, dict):
        raise TypeError("Invalid item evidence")
    frequency = _evidence(evidence, "frequency", row.get("target_frequencies"))
    ev = _evidence(evidence, "ev", row.get("reference_evs_bb"))
    reach = evidence.get("reach_id", "")
    if reach and (not isinstance(reach, str) or not reach.strip()):
        raise ValueError("Invalid reach evidence reference")
    return {
        **{key: manifest[key] for key in ("run_id", "participant_id", "seed", "budget")},
        **{key: context[key] for key in (*GAME_FIELDS, "context_id", "source_id", "source_hash", "artifact_id")},
        **{key: item[key] for key in (*ITEM_FIELDS, "item_id", "scenario_id", "family_id")},
        "presentation_id": row["presentation_id"],
        "arm": arm,
        "phase": phase,
        "eligible": answered,
        "exclusion_reason": _exclusion_reason(row),
        "response_status": _response_status(row),
        "prompted_at": row["prompted_at"],
        "answered_at": row.get("answered_at"),
        "feedback_at": feedback,
        "feedback_shown": bool(feedback),
        "chosen_action": row.get("chosen_action"),
        "chosen_frequencies": row.get("chosen_frequencies"),
        "reference_frequencies": row.get("target_frequencies"),
        "frequency_verified": bool(frequency),
        "frequency_evidence_id": frequency,
        "reference_evs": row.get("reference_evs_bb"),
        "selection_reason": row.get("selection_reason"),
        "ev_verified": bool(ev),
        "ev_evidence_id": ev,
        "reach_verified": bool(reach),
        "reach_evidence_id": reach,
    }


def _response_status(row: dict[str, Any]) -> str:
    if row.get("answered_at"):
        return "answered"
    return "interrupted" if row.get("interrupted") else "missing"


def _exclusion_reason(row: dict[str, Any]) -> str:
    status = _response_status(row)
    return {"answered": "", "interrupted": "interrupted", "missing": "missing response"}[status]


def _evidence(evidence: dict[str, Any], kind: str, captured: Any) -> str:
    reference = evidence.get(f"{kind}_id", "")
    if not reference:
        return ""
    if not isinstance(reference, str) or not reference.strip() or captured is None or evidence.get(kind) != captured:
        raise ValueError(f"{kind} evidence does not match the captured reference")
    return reference
