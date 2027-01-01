"""Read verified PLO4 knowledge bundles for offline, evidence-linked study."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._vendor.strategy_knowledge import verify_bundle


@dataclass(frozen=True)
class StudyExample:
    category: str
    evidence_id: str
    row_index: int
    hand_mask: str
    reach_weight: float
    probabilities: tuple[float, ...]
    conditional_ev: tuple[float | None, ...]
    ev_units: str | None
    local_loss: float | None
    best_ev_action: int | None
    most_frequent_action: int
    gap: float | None


@dataclass(frozen=True)
class ExamplePair:
    first: StudyExample
    second: StudyExample


@dataclass(frozen=True)
class KnowledgeStudy:
    bundle_digest: str
    context_hash: str
    board_mask: str
    street_id: int
    acting_seat: int
    actions: tuple[str, ...]
    pairs: tuple[ExamplePair, ...]


def _unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _check_units(bundle: dict[str, Any]) -> None:
    profile, rule = bundle["source_profile"], bundle["validated_rule"]
    units = profile.get("conditional_ev_units")
    if units != rule.get("conditional_ev_units") or any(
        row.get("ev_units") != units for row in bundle["evidence"]["rows"]
    ):
        raise ValueError("Conditional EV units differ between profile, rule and evidence")
    if profile.get("conditional_ev_provenance_sha256") != rule.get("conditional_ev_provenance_sha256"):
        raise ValueError("Conditional EV provenance differs between profile and rule")


def _row_order(row: dict[str, Any]) -> tuple[int, int]:
    return int(row["row_index"]), int(row["hand_mask"], 0)


def _loss_order(row: dict[str, Any]) -> tuple[float, int, int]:
    values = row["conditional_action_ev"]
    loss = max(values) - sum(p * ev for p, ev in zip(row["action_probabilities"], values))
    return -float(loss), *_row_order(row)


def _gap_order(row: dict[str, Any]) -> tuple[float, int, int]:
    values = sorted(row["conditional_action_ev"], reverse=True)
    return float(values[0] - values[1]), *_row_order(row)


def _disagrees(row: dict[str, Any]) -> bool:
    values, probs = row["conditional_action_ev"], row["action_probabilities"]
    return bool(values.index(max(values)) != probs.index(max(probs)))


def _expected_examples(bundle: dict[str, Any]) -> dict[str, Any]:
    rows = bundle["evidence"]["rows"]
    complete = [row for row in rows if row["ev_status"] == "available"]
    different = [row for row in complete if _disagrees(row)]
    return {
        "high_reach": min(rows, key=lambda row: (-row["reach_weight"], *_row_order(row)), default=None),
        "high_local_loss": min(complete, key=_loss_order, default=None),
        "near_indifference": min(complete, key=_gap_order, default=None)
        if len(bundle["context"]["legal_actions"]) > 1
        else None,
        "frequency_vs_ev_counterexample": max(
            different, key=lambda row: (row["reach_weight"], *_row_order(row)), default=None
        ),
    }


def _validate_study_projection(bundle: dict[str, Any]) -> None:
    """Check the labels and units that the study will display."""
    _check_units(bundle)
    for category, row in _expected_examples(bundle).items():
        selected = bundle["examples"][category]
        expected_ids = [row["evidence_id"]] if row is not None else []
        if [example["evidence_id"] for example in selected] != expected_ids:
            raise ValueError(f"Incorrect deterministic example category: {category}")


def _study_examples(bundle: dict[str, Any]) -> list[StudyExample]:
    evidence = {row["evidence_id"]: row for row in bundle["evidence"]["rows"]}
    units = bundle["source_profile"].get("conditional_ev_units")
    examples: list[StudyExample] = []
    for category in ("high_local_loss", "frequency_vs_ev_counterexample", "near_indifference", "high_reach"):
        for selected in bundle["examples"][category]:
            row = evidence[selected["evidence_id"]]
            if row["ev_status"] != "available" or row["reach_weight"] <= 0:
                continue
            examples.append(
                StudyExample(
                    category,
                    row["evidence_id"],
                    row["row_index"],
                    row["hand_mask"],
                    row["reach_weight"],
                    tuple(row["action_probabilities"]),
                    tuple(row["conditional_action_ev"]),
                    units,
                    selected["local_loss"],
                    selected["best_ev_action_id"],
                    selected["most_frequent_source_action_id"],
                    selected["near_indifference_gap"],
                )
            )
    return examples


def load_knowledge_study(path: Path) -> KnowledgeStudy:
    """Verify the complete bundle before exposing any of its selected examples."""
    try:
        bundle = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        verify_bundle(bundle)
        context = bundle["context"]
        _validate_study_projection(bundle)
        examples = _study_examples(bundle)
        pairs = tuple(
            ExamplePair(first, second)
            for i, first in enumerate(examples)
            for second in examples[i + 1 :]
            if first.evidence_id != second.evidence_id
        )
        return KnowledgeStudy(
            bundle["bundle_sha256"],
            context["decision_context_hash"],
            context["board_mask"],
            context["street_id"],
            context["acting_seat"],
            tuple(action["descriptor"] for action in context["legal_actions"]),
            pairs,
        )
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, StopIteration) as error:
        raise ValueError(f"Invalid strategy knowledge bundle: {error}") from error


def describe_example(example: StudyExample, actions: tuple[str, ...]) -> str:
    """Format observed evidence without inferring causes or grading a new hand."""
    lines = [
        f"Evidence {example.evidence_id} · row {example.row_index}",
        f"Hand mask {example.hand_mask} · reach {example.reach_weight:g}",
        "",
    ]
    for action, probability, ev in zip(actions, example.probabilities, example.conditional_ev):
        value = "unavailable" if ev is None else f"{ev:g} {example.ev_units or '(units unspecified)'}"
        lines.append(f"{action}  ·  {probability:.1%}  ·  EV {value}")
    lines.extend(
        (
            "",
            f"Most frequent action: {actions[example.most_frequent_action]}",
            f"Highest observed EV: {actions[example.best_ev_action]}"
            if example.best_ev_action is not None
            else "Highest observed EV: unavailable",
            f"Local loss: {example.local_loss:g} {example.ev_units or ''}"
            if example.local_loss is not None
            else "Local loss: unavailable",
            f"Top-two EV gap: {example.gap:g} {example.ev_units or ''}"
            if example.gap is not None
            else "Top-two EV gap: unavailable",
        )
    )
    return "\n".join(lines)
