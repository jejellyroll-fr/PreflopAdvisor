"""Validation for versioned, item-level human pilot exports.

This module checks provenance, assignment boundaries, answer capture, and whether
metrics are eligible. It does not manufacture references or grade a participant.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from preflop_advisor.pilot_validation_chronology import record_presentation, superseded_presentations
from preflop_advisor.pilot_validation_contract import (
    PHASES,
    SCENARIOS,
    SCHEMA,
    missing_response_columns,
    validate_manifest_header,
    validate_manifest_items,
    validate_row_identity,
)
from preflop_advisor.pilot_validation_metrics import (
    validate_boolean_fields,
    validate_delayed_phase,
    validate_economic_metrics,
    validate_feedback,
    validate_reference_consistency,
    validate_response_state,
    validate_row_timestamps,
)
from preflop_advisor.pilot_validation_report import finalize_denominators

__all__ = ["PHASES", "SCENARIOS", "SCHEMA", "PilotValidation", "validate_pilot_data"]


@dataclass(frozen=True)
class PilotValidation:
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    counts: dict[str, int]

    @property
    def valid(self) -> bool:
        return not self.errors


def validate_pilot_data(manifest: dict[str, Any], rows: list[dict[str, Any]]) -> PilotValidation:
    """Validate an item-level CSV export against its versioned input manifest.

    EV counts remain zero unless per-item EVs cover every legal action and both
    `ev_verified` and `reach_verified` are true. This function never computes EV loss.
    """
    errors: list[str] = []
    warnings: list[str] = []
    context = validate_manifest_header(manifest, errors)
    items = validate_manifest_items(manifest, errors)
    state = _new_row_state()
    state["superseded"] = superseded_presentations(rows)
    for index, row in enumerate(rows, start=2):
        _validate_response_row(row, index, manifest, context, items, errors, state)
    if not rows:
        errors.append("response export is empty")
    finalize_denominators(manifest, context, state, errors, warnings)
    return PilotValidation(tuple(errors), tuple(warnings), dict(state["counts"]))


def _new_row_state() -> dict[str, Any]:
    return {
        "counts": Counter(),
        "seen": set(),
        "answered_assessments": set(),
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
        "all_references": {},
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
    if missing_response_columns(row, prefix, errors):
        return
    validate_boolean_fields(row, prefix, errors)
    item_id = str(row.get("item_id", ""))
    item = items.get(item_id)
    if item is None:
        errors.append(f"{prefix}: item_id {item_id!r} is absent from manifest")
        return
    phase, arm = validate_row_identity(row, prefix, manifest, context, item, errors)
    record_presentation(row, prefix, phase, arm, item_id, state, errors)
    times = validate_row_timestamps(row, prefix, errors)
    eligible = validate_response_state(row, prefix, phase, item, times, state, errors)
    validate_feedback(row, prefix, phase, times, errors)
    validate_economic_metrics(
        row, prefix, item, eligible and bool(times["answered"]), times["answered"], state["counts"], errors
    )
    validate_reference_consistency(row, prefix, item, state, errors)
    validate_delayed_phase(manifest, prefix, phase, times["prompted"], errors)
