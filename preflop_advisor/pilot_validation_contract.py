"""Manifest and row identity checks for human pilot exports."""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from preflop_advisor.pilot_cohort import PILOT_SCENARIOS
from preflop_advisor.practice_study import POLICIES

SCHEMA = "preflopadvisor-pilot/v2"
SCENARIOS = set(PILOT_SCENARIOS)
PHASES = {"baseline", "training", "delayed_assessment"}
GAME_FIELDS = ("variant", "players", "blinds", "antes", "rake")
ITEM_FIELDS = ("position", "hero_hand", "action_prefix", "effective_stack")
_AMOUNT = re.compile(r"\+?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


def validate_manifest_header(manifest: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    _validate_manifest_identity(manifest, errors)
    _validate_manifest_assignment(manifest, errors)
    return _validate_manifest_context(manifest, errors)


def _validate_manifest_identity(manifest: dict[str, Any], errors: list[str]) -> None:
    if manifest.get("schema") != SCHEMA:
        errors.append(f"manifest schema must be {SCHEMA}")
    seed = manifest.get("seed")
    if not manifest.get("run_id") or isinstance(seed, bool) or not isinstance(seed, int):
        errors.append("manifest requires run_id and integer seed")
    participant = manifest.get("participant_id")
    if not isinstance(participant, str) or not participant.strip():
        errors.append("manifest requires a pseudonymous participant_id")


def _validate_manifest_assignment(manifest: dict[str, Any], errors: list[str]) -> None:
    _validate_expected_arms(manifest.get("expected_arms"), errors)
    _validate_expected_phases(manifest.get("expected_phases"), errors)
    _validate_expected_scenarios(manifest.get("expected_scenarios"), errors)
    _validate_export_state(manifest.get("export_state"), errors)
    _validate_budget(manifest.get("budget"), errors)


def _validate_expected_arms(arms: Any, errors: list[str]) -> None:
    if not isinstance(arms, list) or not arms or any(not isinstance(arm, str) or not arm.strip() for arm in arms):
        errors.append("manifest expected_arms must be a non-empty list of arm IDs")
    elif len(set(arms)) != len(arms) or set(arms) != set(POLICIES):
        errors.append("manifest expected_arms must declare fixed, random, and adaptive once each")


def _validate_expected_phases(phases: Any, errors: list[str]) -> None:
    if not isinstance(phases, list) or any(not isinstance(phase, str) for phase in phases) or set(phases) != PHASES:
        errors.append("manifest expected_phases must declare all required phases")


def _validate_expected_scenarios(scenarios: Any, errors: list[str]) -> None:
    if (
        not isinstance(scenarios, list)
        or any(not isinstance(scenario, str) for scenario in scenarios)
        or set(scenarios) != SCENARIOS
    ):
        errors.append("manifest expected_scenarios must declare all three pilot scenarios")


def _validate_export_state(value: Any, errors: list[str]) -> None:
    if not isinstance(value, str) or value not in {"partial", "complete"}:
        errors.append("manifest export_state must be partial or complete")


def _validate_budget(value: Any, errors: list[str]) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        errors.append("manifest budget must be a positive integer")


def declared_string_set(value: Any) -> set[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return set()
    return set(value)


def _validate_manifest_context(manifest: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    context = manifest.get("context")
    required = ("context_id", "source_id", "source_hash", "artifact_id")
    if not isinstance(context, dict) or any(
        not isinstance(context.get(key), str) or not context[key].strip() for key in required
    ):
        errors.append("manifest context requires context_id, source_id, source_hash, and artifact_id")
        return {}
    _validate_declared_fields(context, GAME_FIELDS, "manifest context", errors)
    return context


def _validate_declared_fields(data: dict[str, Any], fields: tuple[str, ...], prefix: str, errors: list[str]) -> None:
    for field in fields:
        value = data.get(field)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)) or not str(value).strip():
            errors.append(f"{prefix} requires {field}")


def validate_manifest_items(manifest: dict[str, Any], errors: list[str]) -> dict[str, dict[str, Any]]:
    raw_items = manifest.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        errors.append("manifest items must be a non-empty list")
        return {}
    items: dict[str, dict[str, Any]] = {}
    for item in raw_items:
        _validate_item(item, items, errors)
    if manifest.get("export_state") == "complete":
        _validate_complete_node_metadata(manifest.get("context"), items, errors)
    _validate_family_isolation(items, errors)
    _validate_scenario_coverage(items, errors)
    return items


def _positive_amount(value: Any) -> bool:
    """Accept finite positive amounts, optionally labeled in BB or chips."""
    return _amount_with_unit(value) is not None


def _amount_text_and_unit(value: str) -> tuple[str, str] | None:
    value = value.strip()
    unit = ""
    for suffix, normalized in (("chips", "chips"), ("chip", "chips"), ("bb", "bb")):
        if value.lower().endswith(suffix):
            value = value[: -len(suffix)].rstrip()
            unit = normalized
            break
    return (value, unit) if _AMOUNT.fullmatch(value) else None


def _amount_with_unit(value: Any) -> tuple[Decimal, str] | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    unit = ""
    if isinstance(value, str):
        parsed = _amount_text_and_unit(value)
        if parsed is None:
            return None
        value, unit = parsed
    try:
        amount = Decimal(str(value))
        finite_float = math.isfinite(float(amount))
    except (InvalidOperation, ValueError, OverflowError):
        return None
    return (amount, unit) if amount.is_finite() and finite_float and amount > 0 else None


def _validate_complete_node_metadata(context: Any, items: dict[str, dict[str, Any]], errors: list[str]) -> None:
    stack = context.get("effective_stack") if isinstance(context, dict) else None
    if not _positive_amount(stack):
        errors.append("complete pilot context requires a positive finite effective_stack")
    for item_id, item in items.items():
        _validate_node_amounts(item_id, item, stack, errors)


def _validate_node_amounts(item_id: str, item: dict[str, Any], stack: Any, errors: list[str]) -> None:
    node = item.get("source_node_id")
    if isinstance(node, bool) or not (isinstance(node, int) or isinstance(node, str) and node.strip()):
        errors.append(f"item {item_id} requires source_node_id")
    if _amount_with_unit(item.get("effective_stack")) != _amount_with_unit(stack):
        errors.append(f"item {item_id} effective_stack differs from manifest context")
    fields = ("pot", "open_size") if item.get("scenario_id") == "BB_VS_BTN_OPEN" else ("pot",)
    for field in fields:
        if not _positive_amount(item.get(field)):
            errors.append(f"item {item_id} requires a positive finite {field}")


def _validate_item(item: Any, items: dict[str, dict[str, Any]], errors: list[str]) -> None:
    if not isinstance(item, dict) or not item.get("item_id"):
        errors.append("every manifest item requires item_id")
        return
    item_id = str(item["item_id"])
    if item_id in items:
        errors.append(f"duplicate manifest item_id: {item_id}")
        return
    items[item_id] = item
    _validate_item_scenario_split(item, item_id, errors)
    _validate_item_actions(item.get("legal_actions"), item_id, errors)
    _validate_declared_fields(item, ITEM_FIELDS, f"item {item_id}", errors)


def _validate_item_scenario_split(item: dict[str, Any], item_id: str, errors: list[str]) -> None:
    scenario = item.get("scenario_id")
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        errors.append(f"item {item_id} has unknown scenario_id")
    split = item.get("split")
    if not isinstance(split, str) or split not in {"practice", "holdout"}:
        errors.append(f"item {item_id} split must be practice or holdout")
    if not item.get("family_id"):
        errors.append(f"item {item_id} requires family_id")


def _validate_item_actions(actions: Any, item_id: str, errors: list[str]) -> None:
    if (
        not isinstance(actions, list)
        or len(actions) < 2
        or any(not isinstance(action, str) or not action.strip() for action in actions)
        or len(set(actions)) != len(actions)
    ):
        errors.append(f"item {item_id} requires at least two unique legal actions")


def _validate_family_isolation(items: dict[str, dict[str, Any]], errors: list[str]) -> None:
    families: dict[str, str] = {}
    for item in items.values():
        family, split = str(item.get("family_id", "")), str(item.get("split", ""))
        if family in families and families[family] != split:
            errors.append(f"isomorphic family {family} crosses practice/holdout split")
        families[family] = split


def _validate_scenario_coverage(items: dict[str, dict[str, Any]], errors: list[str]) -> None:
    represented = {scenario for item in items.values() if isinstance((scenario := item.get("scenario_id")), str)}
    if represented != SCENARIOS:
        errors.append("manifest must include all three PLO4 pilot scenarios")
    for scenario in SCENARIOS:
        splits = {
            split
            for item in items.values()
            if item.get("scenario_id") == scenario and isinstance((split := item.get("split")), str)
        }
        if splits != {"practice", "holdout"}:
            errors.append(f"scenario {scenario} requires both practice and holdout items")


def missing_response_columns(row: dict[str, Any], prefix: str, errors: list[str]) -> bool:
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
        *GAME_FIELDS,
        *ITEM_FIELDS,
    }
    missing = sorted(required - row.keys())
    if not missing:
        return False
    errors.append(f"{prefix}: missing columns {', '.join(missing)}")
    return True


def validate_row_identity(
    row: dict[str, Any],
    prefix: str,
    manifest: dict[str, Any],
    context: dict[str, Any],
    item: dict[str, Any],
    errors: list[str],
) -> tuple[str, str]:
    phase, arm = _validate_row_assignment(row, prefix, manifest, item, errors)
    _validate_row_context(row, prefix, context, item, errors)
    return phase, arm


def _validate_row_assignment(
    row: dict[str, Any], prefix: str, manifest: dict[str, Any], item: dict[str, Any], errors: list[str]
) -> tuple[str, str]:
    _validate_row_run_participant(row, prefix, manifest, errors)
    phase, arm = _validate_row_arm_phase(row, prefix, manifest, item, errors)
    _validate_row_budget(row, prefix, manifest, errors)
    return phase, arm


def _validate_row_run_participant(
    row: dict[str, Any], prefix: str, manifest: dict[str, Any], errors: list[str]
) -> None:
    if str(row.get("run_id", "")) != str(manifest.get("run_id")):
        errors.append(f"{prefix}: run_id differs from manifest")
    if str(row.get("seed", "")) != str(manifest.get("seed")):
        errors.append(f"{prefix}: seed differs from manifest")
    if row.get("participant_id") != manifest.get("participant_id"):
        errors.append(f"{prefix}: participant_id differs from manifest")


def _validate_row_arm_phase(
    row: dict[str, Any], prefix: str, manifest: dict[str, Any], item: dict[str, Any], errors: list[str]
) -> tuple[str, str]:
    arm = str(row.get("arm", ""))
    phase = str(row.get("phase", ""))
    if arm not in declared_string_set(manifest.get("expected_arms")):
        errors.append(f"{prefix}: arm is not in expected_arms")
    if phase not in PHASES:
        errors.append(f"{prefix}: unknown phase {phase!r}")
    if not arm:
        errors.append(f"{prefix}: arm is required")
    expected_split = "practice" if phase == "training" else "holdout"
    if phase in PHASES and item.get("split") != expected_split:
        errors.append(f"{prefix}: {phase} item is on the wrong family split")
    return phase, arm


def _validate_row_budget(row: dict[str, Any], prefix: str, manifest: dict[str, Any], errors: list[str]) -> None:
    if str(row.get("budget", "")) != str(manifest.get("budget")):
        errors.append(f"{prefix}: budget differs from manifest")


def _validate_row_context(
    row: dict[str, Any], prefix: str, context: dict[str, Any], item: dict[str, Any], errors: list[str]
) -> None:
    _validate_row_scenario_family(row, prefix, item, errors)
    _validate_row_source(row, prefix, context, errors)
    _validate_row_context_id(row, prefix, context, errors)
    for fields, declaration in ((GAME_FIELDS, context), (ITEM_FIELDS, item)):
        for field in fields:
            if field not in declaration or str(row.get(field, "")) != str(declaration[field]):
                errors.append(f"{prefix}: {field} differs from manifest")


def _validate_row_scenario_family(row: dict[str, Any], prefix: str, item: dict[str, Any], errors: list[str]) -> None:
    if row.get("scenario_id") != item.get("scenario_id") or row.get("family_id") != item.get("family_id"):
        errors.append(f"{prefix}: scenario/family differs from manifest")


def _validate_row_source(row: dict[str, Any], prefix: str, context: dict[str, Any], errors: list[str]) -> None:
    if row.get("source_id") != context.get("source_id") or row.get("source_hash") != context.get("source_hash"):
        errors.append(f"{prefix}: source identity differs from manifest")


def _validate_row_context_id(row: dict[str, Any], prefix: str, context: dict[str, Any], errors: list[str]) -> None:
    if row.get("context_id") != context.get("context_id"):
        errors.append(f"{prefix}: context_id differs from manifest")
    if row.get("artifact_id") != context.get("artifact_id"):
        errors.append(f"{prefix}: artifact_id differs from manifest")
