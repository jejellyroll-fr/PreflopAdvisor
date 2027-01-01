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
from .pilot_validation_contract import GAME_FIELDS, ITEM_FIELDS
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
    output = deepcopy(manifest)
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
    _check_generation(generation, context)
    seats = context.get("seat_order")
    if (
        context.get("variant") != "PLO4"
        or str(context.get("players")) != "6"
        or not isinstance(seats, list)
        or len(seats) != 6
        or any(not isinstance(seat, str) or not seat.strip() for seat in seats)
        or len(set(seats)) != 6
        or seats[3] not in {"BU", "BTN"}
        or seats[4:] != ["SB", "BB"]
    ):
        raise ValueError("Pilot context requires PLO4 and an explicit six-seat action order")
    output["seed"] = plan.seed
    output["budget"] = plan.budget
    output["assessment_delay_seconds"] = plan.assessment_delay_seconds
    output["export_state"] = "complete" if complete else "partial"
    output["arm_order"] = study.get("arm_order")
    items = _index_items(output.get("items"))
    _check_splits(items, plan)
    for declared_item in items.values():
        _check_item(declared_item, None, seats)
    if complete:
        _check_node_metadata(items, context)
    rows: list[dict[str, Any]] = []
    training_times: list[datetime] = []
    references: dict[str, tuple[Any, Any]] = {}
    for arm in POLICIES:
        presentations = arms[arm]
        if not isinstance(presentations, list):
            raise TypeError("Invalid study presentations")
        for presentation in presentations:
            if not isinstance(presentation, dict):
                raise TypeError("Invalid study presentation")
            item_id = presentation.get("item_id")
            if not isinstance(item_id, str):
                raise TypeError("Invalid captured item ID")
            item = items.get(item_id)
            if item is None:
                raise ValueError("A captured item is absent from the pilot manifest")
            _check_item(item, presentation, seats)
            reference = (presentation.get("target_frequencies"), presentation.get("reference_evs_bb"))
            if references.setdefault(item_id, reference) != reference:
                raise ValueError("Captured references differ for the same pinned item")
            if presentation.get("interrupted") and presentation.get("answered_at"):
                raise ValueError("An interrupted presentation cannot contain an answer")
            row = _response(output, context, item, presentation, arm)
            rows.append(row)
            if row["phase"] == "training":
                for field in ("prompted_at", "answered_at", "feedback_at"):
                    if row[field]:
                        moment = timestamp(row[field])
                        if moment is None:
                            raise ValueError("Invalid training timestamp")
                        training_times.append(moment)
    _check_baseline_order(rows)
    training_finished = all(
        sum(row["arm"] == arm and row["phase"] == "training" and row["response_status"] == "answered" for row in rows)
        == plan.budget
        for arm in POLICIES
    )
    output["training_completed_at"] = max(training_times).isoformat() if training_finished and training_times else None
    result = validate_pilot_data(output, rows)
    if not result.valid:
        raise ValueError("Invalid pilot export: " + "; ".join(result.errors[:8]))
    return output, rows


def _assignment(raw: dict[str, Any]) -> StudyAssignment:
    try:
        return StudyAssignment(
            seed=raw["seed"],
            budget=raw["budget"],
            practice_ids=tuple(raw["practice_ids"]),
            holdout_ids=tuple(raw["holdout_ids"]),
            assessment_delay_seconds=raw["assessment_delay_seconds"],
            baseline_required=raw["baseline_required"],
        )
    except (KeyError, TypeError) as error:
        raise ValueError("Invalid study assignment") from error


def _check_splits(items: dict[str, dict[str, Any]], plan: StudyAssignment) -> None:
    if set(items) != set(plan.practice_ids) | set(plan.holdout_ids):
        raise ValueError("Pilot items differ from the saved assignment")
    for split, ids in (("practice", plan.practice_ids), ("holdout", plan.holdout_ids)):
        if any(item_id not in items or items[item_id].get("split") != split for item_id in ids):
            raise ValueError("Pilot item splits differ from the saved assignment")


def _check_node_metadata(items: dict[str, dict[str, Any]], context: dict[str, Any]) -> None:
    stack = context.get("effective_stack")
    if isinstance(stack, bool) or not isinstance(stack, (str, int, float)) or not str(stack).strip():
        raise ValueError("Complete pilot context requires effective_stack")
    for item in items.values():
        if item.get("effective_stack") != stack:
            raise ValueError("Pilot item effective stack differs from the declared context")
        fields = ["source_node_id", "pot"]
        if item.get("scenario_id") == "BB_VS_BTN_OPEN":
            fields.append("open_size")
        for field in fields:
            value = item.get(field)
            if isinstance(value, bool) or not isinstance(value, (str, int, float)) or not str(value).strip():
                raise ValueError(f"Complete pilot items require {field}")


def _check_baseline_order(rows: list[dict[str, Any]]) -> None:
    baseline = [timestamp(row["answered_at"]) for row in rows if row["phase"] == "baseline" and row["answered_at"]]
    training = [timestamp(row["prompted_at"]) for row in rows if row["phase"] == "training"]
    if baseline and training and any(time is None for time in (*baseline, *training)):
        raise ValueError("Invalid study timestamp")
    if baseline and training:
        valid_baseline = [time for time in baseline if time is not None]
        valid_training = [time for time in training if time is not None]
        if max(valid_baseline) > min(valid_training):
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
    if not isinstance(line, list) or any(
        not isinstance(step, list) or len(step) != 2 or not all(isinstance(part, str) for part in step) for step in line
    ):
        return False
    if scenario in {"BTN_FIRST_IN", "BTN_VS_LIMPERS"}:
        if hero != seats[3] or [step[0] for step in line] != seats[:3]:
            return False
        kinds = [kind_of_action(step[1]) for step in line]
        return (
            kinds == ["Fold"] * 3
            if scenario == "BTN_FIRST_IN"
            else ("Call" in kinds and all(kind in {"Fold", "Call"} for kind in kinds))
        )
    if scenario == "BB_VS_BTN_OPEN":
        if hero != seats[5] or [step[0] for step in line] != seats[:5]:
            return False
        kinds = [kind_of_action(step[1]) for step in line]
        return kinds[:3] == ["Fold"] * 3 and kinds[3] == "Raise" and kinds[4] in {"Fold", "Call", "Raise"}
    return False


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
        "exclusion_reason": "" if answered else "interrupted" if row.get("interrupted") else "missing response",
        "response_status": "answered" if answered else "interrupted" if row.get("interrupted") else "missing",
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
        "ev_verified": bool(ev),
        "ev_evidence_id": ev,
        "reach_verified": bool(reach),
        "reach_evidence_id": reach,
    }


def _evidence(evidence: dict[str, Any], kind: str, captured: Any) -> str:
    reference = evidence.get(f"{kind}_id", "")
    if not reference:
        return ""
    if not isinstance(reference, str) or not reference.strip() or captured is None or evidence.get(kind) != captured:
        raise ValueError(f"{kind} evidence does not match the captured reference")
    return reference
