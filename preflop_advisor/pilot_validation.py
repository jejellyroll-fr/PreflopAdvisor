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

SCHEMA = "preflopadvisor-pilot/v1"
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
    if isinstance(value, str):
        if not value.strip():
            return None
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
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
    counts: Counter[str] = Counter()

    if manifest.get("schema") != SCHEMA:
        errors.append(f"manifest schema must be {SCHEMA}")
    if not manifest.get("run_id") or not isinstance(manifest.get("seed"), int):
        errors.append("manifest requires run_id and integer seed")
    if not isinstance(manifest.get("budget"), int) or manifest.get("budget", 0) <= 0:
        errors.append("manifest budget must be a positive integer")
    context = manifest.get("context")
    if not isinstance(context, dict) or not all(context.get(key) for key in ("context_id", "source_id", "source_hash")):
        errors.append("manifest context requires context_id, source_id, and source_hash")
    context = context if isinstance(context, dict) else {}

    raw_items = manifest.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        errors.append("manifest items must be a non-empty list")
        raw_items = []
    items: dict[str, dict[str, Any]] = {}
    for item in raw_items:
        if not isinstance(item, dict) or not item.get("item_id"):
            errors.append("every manifest item requires item_id")
            continue
        item_id = str(item["item_id"])
        if item_id in items:
            errors.append(f"duplicate manifest item_id: {item_id}")
            continue
        items[item_id] = item
        if item.get("scenario_id") not in SCENARIOS:
            errors.append(f"item {item_id} has unknown scenario_id")
        if item.get("split") not in {"practice", "holdout"}:
            errors.append(f"item {item_id} split must be practice or holdout")
        if not item.get("family_id"):
            errors.append(f"item {item_id} requires family_id")
        if not isinstance(item.get("legal_actions"), list) or len(item.get("legal_actions", [])) < 2:
            errors.append(f"item {item_id} requires at least two legal actions")

    families: dict[str, str] = {}
    for item_id, item in items.items():
        family = str(item.get("family_id", ""))
        split = str(item.get("split", ""))
        if family in families and families[family] != split:
            errors.append(f"isomorphic family {family} crosses practice/holdout split")
        families[family] = split
    represented = {item.get("scenario_id") for item in items.values()}
    if represented != SCENARIOS:
        errors.append("manifest must include all three PLO4 pilot scenarios")
    for scenario in SCENARIOS:
        splits = {item.get("split") for item in items.values() if item.get("scenario_id") == scenario}
        if splits != {"practice", "holdout"}:
            errors.append(f"scenario {scenario} requires both practice and holdout items")

    run_id = manifest.get("run_id")
    seen: set[tuple[str, str, str, str]] = set()
    arm_training_counts: Counter[tuple[str, str]] = Counter()
    training_count_by_arm: Counter[str] = Counter()
    answered_training: Counter[tuple[str, str]] = Counter()
    answered_by_training_item: Counter[tuple[str, str, str]] = Counter()
    training_frequency_reference: dict[tuple[str, str, str], tuple[tuple[str, float], ...]] = {}
    inconsistent_frequency_items: set[tuple[str, str, str]] = set()
    for index, row in enumerate(rows, start=2):
        prefix = f"row {index}"
        required_columns = {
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
        }
        missing_columns = sorted(required_columns - row.keys())
        if missing_columns:
            errors.append(f"{prefix}: missing columns {', '.join(missing_columns)}")
            continue
        item_id = str(row.get("item_id", ""))
        item = items.get(item_id)
        if not item:
            errors.append(f"{prefix}: item_id {item_id!r} is absent from manifest")
            continue
        if str(row.get("run_id", "")) != str(run_id):
            errors.append(f"{prefix}: run_id differs from manifest")
        if str(row.get("seed", "")) != str(manifest.get("seed")):
            errors.append(f"{prefix}: seed differs from manifest")
        if str(row.get("budget", "")) != str(manifest.get("budget")):
            errors.append(f"{prefix}: budget differs from manifest")
        phase = str(row.get("phase", ""))
        arm = str(row.get("arm", ""))
        if phase not in PHASES:
            errors.append(f"{prefix}: unknown phase {phase!r}")
        if not arm:
            errors.append(f"{prefix}: arm is required")
        elif phase == "training":
            arm_training_counts[(arm, str(item.get("scenario_id")))] += 1
            training_count_by_arm[arm] += 1
        expected_split = "practice" if phase == "training" else "holdout"
        if phase in PHASES and item.get("split") != expected_split:
            errors.append(f"{prefix}: {phase} item is on the wrong family split")
        if row.get("scenario_id") != item.get("scenario_id") or row.get("family_id") != item.get("family_id"):
            errors.append(f"{prefix}: scenario/family differs from manifest")
        if row.get("source_id") != context.get("source_id") or row.get("source_hash") != context.get("source_hash"):
            errors.append(f"{prefix}: source identity differs from manifest")
        if row.get("context_id") != context.get("context_id"):
            errors.append(f"{prefix}: context_id differs from manifest")

        duplicate_key = (phase, arm, item_id, str(row.get("prompted_at", "")))
        if duplicate_key in seen:
            errors.append(f"{prefix}: duplicate presentation for phase/arm/item")
        seen.add(duplicate_key)
        counts["presented"] += 1
        eligible = _truth(row.get("eligible"))
        answered_at = _timestamp(row.get("answered_at"))
        prompted_at = _timestamp(row.get("prompted_at"))
        feedback_at = _timestamp(row.get("feedback_at"))
        for field, raw_value, parsed in (
            ("prompted_at", row.get("prompted_at"), prompted_at),
            ("answered_at", row.get("answered_at"), answered_at),
            ("feedback_at", row.get("feedback_at"), feedback_at),
        ):
            if raw_value and parsed is None:
                errors.append(f"{prefix}: {field} must be a timezone-aware ISO-8601 timestamp")
        if not eligible and not row.get("exclusion_reason"):
            errors.append(f"{prefix}: ineligible item requires exclusion_reason")
        if eligible and row.get("exclusion_reason"):
            errors.append(f"{prefix}: eligible item cannot have exclusion_reason")
        if answered_at:
            counts["answered"] += 1
            if not row.get("chosen_action"):
                errors.append(f"{prefix}: answered row requires chosen_action")
            elif str(row.get("chosen_action")) not in {str(action) for action in item.get("legal_actions", [])}:
                errors.append(f"{prefix}: chosen_action is not legal for the manifest item")
            if prompted_at and answered_at < prompted_at:
                errors.append(f"{prefix}: answered_at precedes prompted_at")
            if phase == "delayed_assessment" and prompted_at is None:
                errors.append(f"{prefix}: delayed assessment requires prompted_at")
            if phase == "training" and eligible:
                answered_training[(arm, str(item.get("scenario_id")))] += 1
                actions = {str(action) for action in item.get("legal_actions", [])}
                if _truth(row.get("frequency_verified")) and _probabilities(row.get("reference_frequencies"), actions):
                    frequency_reference = _mapping(row.get("reference_frequencies"))
                    reference_key = (arm, str(row.get("context_id", "")), item_id)
                    if frequency_reference is not None:
                        canonical_reference = tuple(sorted(frequency_reference.items()))
                        previous_reference = training_frequency_reference.setdefault(reference_key, canonical_reference)
                        if previous_reference != canonical_reference:
                            inconsistent_frequency_items.add(reference_key)
                            errors.append(
                                f"{prefix}: verified frequency reference contradicts prior responses for this arm/context/item"
                            )
                        else:
                            answered_by_training_item[(arm, str(item.get("scenario_id")), item_id)] += 1
        elif row.get("chosen_action"):
            errors.append(f"{prefix}: chosen_action present without answered_at")
        feedback_shown = _truth(row.get("feedback_shown"))
        if phase in {"baseline", "delayed_assessment"} and (feedback_shown or feedback_at):
            errors.append(f"{prefix}: blind {phase} cannot show feedback")
        if phase == "training" and feedback_shown:
            if not answered_at or not feedback_at or feedback_at <= answered_at:
                errors.append(f"{prefix}: training feedback_at must be strictly after answered_at")
        elif feedback_at:
            errors.append(f"{prefix}: feedback_at requires feedback_shown=true")
        if eligible:
            counts["eligible"] += 1
        if eligible and _truth(row.get("frequency_verified")):
            actions = {str(action) for action in item.get("legal_actions", [])}
            if _probabilities(row.get("reference_frequencies"), actions):
                counts["frequency_reference_verified"] += 1
                if answered_at and _probabilities(row.get("chosen_frequencies"), actions):
                    counts["frequency_scored"] += 1
            else:
                errors.append(f"{prefix}: verified frequency reference is incomplete or invalid")
        if eligible and _truth(row.get("ev_verified")) and _truth(row.get("reach_verified")):
            actions = {str(action) for action in item.get("legal_actions", [])}
            evs = _mapping(row.get("reference_evs"))
            if evs is not None and set(evs) == actions:
                if answered_at:
                    counts["economic_eligible"] += 1
            else:
                errors.append(f"{prefix}: verified EV must cover every legal action")

        if phase == "delayed_assessment":
            completed = _timestamp(manifest.get("training_completed_at"))
            delay = manifest.get("assessment_delay_seconds")
            if completed is None or not isinstance(delay, int) or delay < 0:
                errors.append("manifest requires training_completed_at and non-negative assessment_delay_seconds")
            elif prompted_at is None:
                errors.append(f"{prefix}: delayed assessment requires prompted_at")
            elif prompted_at < completed + timedelta(seconds=delay):
                errors.append(f"{prefix}: delayed assessment began before configured delay")

    if not rows:
        errors.append("response export is empty")
    budget = manifest.get("budget")
    if not training_count_by_arm:
        errors.append("completed study requires training presentations")
    for arm, count in training_count_by_arm.items():
        if isinstance(budget, int) and count != budget:
            errors.append(f"arm {arm} has {count} training presentations; manifest budget is {budget}")
    repeated_contexts = {
        (arm, scenario)
        for arm, scenario, _item_id in answered_by_training_item
        if answered_by_training_item[(arm, scenario, _item_id)] >= 2
    }
    counts["mix_tv_eligible_item_contexts"] = len(
        {
            (arm, scenario, item_id)
            for (arm, scenario, item_id), count in answered_by_training_item.items()
            if count >= 2 and (arm, str(context.get("context_id", "")), item_id) not in inconsistent_frequency_items
        }
    )
    for key in arm_training_counts:
        if key not in repeated_contexts:
            warnings.append(f"arm {key[0]} / {key[1]} has no item repeated twice; mix TV is not interpretable there")
    counts["training_presented"] = sum(arm_training_counts.values())
    counts["training_answered"] = sum(answered_training.values())
    return PilotValidation(tuple(errors), tuple(warnings), dict(counts))
