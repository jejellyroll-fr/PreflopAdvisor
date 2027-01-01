# Vendored from jejellyroll-fr/poker-eval, research/strategy_knowledge/domain.py
# Commit 3308dc51534995a8871fd6b9754f02facedce7f8. BSD-3-Clause; see LICENSE.poker-eval.
"""Pure domain model and invariants for verified strategy knowledge bundles.

This module deliberately has no filesystem, process, network, or renderer
dependencies. Its canonical JSON hashing is part of the versioned domain
contract; adapters project existing solver reports into these values.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
import io
import json
import math
import re
from typing import Any, Mapping, Sequence


BUNDLE_SCHEMA = "pe-strategy-knowledge/v1"
SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ACTION_RE = re.compile(
    r"^(fold|check|call|all_in_call|pot|all_in)$|"
    r"^(bet|raise_to):[0-9]+(?:\.[0-9]+)?(?:bb|chips|chip|pot|%pot)$"
)


class BundleError(ValueError):
    """The bundle or one of its supplied evidence projections is invalid."""


@dataclass(frozen=True)
class Action:
    action_id: int
    descriptor: str


@dataclass(frozen=True)
class Context:
    decision_context_hash: str
    game_id: int
    variant_id: int
    deck_card_count: int
    street_id: int
    acting_seat: int
    seat_count: int
    board_card_count: int
    board_mask: int
    legal_actions: tuple[Action, ...]
    hashes: Mapping[str, str]


@dataclass(frozen=True)
class Observation:
    evidence_id: str
    row_index: int
    hand_mask: int
    reach_weight: float
    action_probabilities: tuple[float, ...]
    conditional_action_ev: tuple[float | None, ...]


@dataclass(frozen=True)
class SourceProfile:
    schema: str
    artifact_sha256: str
    solution_sha256: str
    decision_context_hash: str
    weight_kind: str
    weight_semantics_status: str
    ev_provenance_sha256: str | None
    ev_units: str | None
    rows_expected: int
    rows_read: int
    rows_positive_reach: int
    rows_zero_reach: int
    rows_with_ev: int
    reach_weight_sum: float
    actions: tuple[Action, ...]
    action_weighted_probability: tuple[float | None, ...]
    reported_mean_regret: float | None
    source_truth_claim: str


@dataclass(frozen=True)
class RuleArtifact:
    schema: str
    artifact_sha256: str
    decision_context_hash: str
    status: str
    complete: bool
    action_count: int
    feature_dimensions: int
    rows_read: int
    source_rows_sha256: str | None
    ev_provenance_sha256: str | None
    ev_units: str | None
    rules: tuple[Mapping[str, Any], ...]
    exceptions: tuple[Mapping[str, Any], ...]
    fallback: Mapping[str, Any]
    report_claims: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class EvidenceArtifact:
    artifact_id: str
    kind: str
    schema: str
    sha256: str
    content: Mapping[str, Any]


@dataclass(frozen=True)
class KnowledgeInputs:
    context: Context
    source: SourceProfile
    rules: RuleArtifact
    observations: tuple[Observation, ...]
    artifacts: tuple[EvidenceArtifact, ...]
    feature_schema_revision: str
    holdout_description: str
    guarantee_scope: Mapping[str, Any]


def _finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BundleError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise BundleError(f"{label} must be a finite number")
    return number


def _require_hash(value: str, label: str) -> None:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise BundleError(f"{label} must be a full sha256 reference")


def canonical_bytes(value: Mapping[str, Any]) -> bytes:
    """Return the versioned canonical JSON representation used by this bundle."""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise BundleError("bundle contains a value outside canonical JSON") from error


def canonical_sha256(value: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical_bytes(value)).hexdigest()


def _validate_rule_row_binding(
    artifacts: Sequence[Mapping[str, Any]], normalized_rows: Sequence[Mapping[str, Any]],
    source_rows_sha256: str | None,
) -> None:
    """Bind the rule input CSV to both its raw digest and normalized observations.

    Legacy manifests bind ``source_rows_sha256`` directly to the normalized row
    artifact. Native ingestion keeps the exact CSV bytes so portable verification
    can recompute its digest and confirm it encodes the same observations.
    """
    by_id = {item.get("artifact_id"): item for item in artifacts}
    rows_artifact = by_id.get("strategy_rows")
    if not isinstance(rows_artifact, Mapping):
        raise BundleError("rule rows digest does not match its provenance artifact")
    projected = rows_artifact.get("content")
    if not isinstance(projected, Mapping) or projected.get("observations") != list(normalized_rows):
        raise BundleError("normalized observations differ from the hashed source rows")
    csv_artifact = by_id.get("rule_rows_csv")
    if csv_artifact is None:
        if rows_artifact.get("sha256") != source_rows_sha256:
            raise BundleError("rule rows digest does not match its provenance artifact")
        return
    content = csv_artifact.get("content")
    if not isinstance(content, Mapping) or content.get("schema") != "pe-strategy-rule-source/v1":
        raise BundleError("native rule source artifact has an unsupported schema")
    raw = content.get("raw_utf8")
    if not isinstance(raw, str):
        raise BundleError("native rule source artifact does not preserve its CSV bytes")
    raw_digest = "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if raw_digest != source_rows_sha256 or content.get("source_bytes_sha256") != raw_digest:
        raise BundleError("rule report source rows digest does not match the retained CSV")
    if content.get("normalized_strategy_rows_sha256") != rows_artifact.get("sha256"):
        raise BundleError("rule CSV is not linked to the normalized strategy rows")
    by_mask = {str(row.get("hand_mask")): row for row in normalized_rows}
    if len(by_mask) != len(normalized_rows):
        raise BundleError("normalized strategy rows contain duplicate hand masks")
    try:
        parsed = list(csv.reader(io.StringIO(raw, newline="")))
        if len(parsed) < 3 or parsed[0] != ["schema", "pe-strategy-rule-rows/v1"]:
            raise BundleError("native rule CSV schema header is invalid")
        if parsed[1] != ["hand_mask", "reach_weight", "action_probabilities", "conditional_action_ev"]:
            raise BundleError("native rule CSV columns are invalid")
        seen: set[str] = set()
        for line_number, fields in enumerate(parsed[2:], start=3):
            if not fields or not any(item.strip() for item in fields):
                continue
            if fields[0].lstrip().startswith("#"):
                continue
            fields = [item.strip() for item in fields]
            if len(fields) != 4:
                raise BundleError(f"native rule CSV row {line_number} is malformed")
            mask = f"0x{int(fields[0], 0):016x}"
            row = by_mask.get(mask)
            if row is None or mask in seen:
                raise BundleError("native rule CSV hand masks differ from strategy evidence")
            seen.add(mask)
            probabilities = [float(item) for item in fields[2].split("|")]
            ev = ([None] * len(probabilities) if fields[3] == "" else
                  [None if item == "" else float(item) for item in fields[3].split("|")])
            if (float(fields[1]) != float(row["reach_weight"]) or
                    probabilities != row["action_probabilities"] or
                    ev != row["conditional_action_ev"]):
                raise BundleError("native rule CSV values differ from strategy evidence")
        if seen != set(by_mask):
            raise BundleError("native rule CSV omits strategy evidence rows")
    except (ValueError, OverflowError, TypeError, csv.Error) as error:
        if isinstance(error, BundleError):
            raise
        raise BundleError("native rule CSV contains invalid values") from error


def _seal(bundle: dict[str, Any]) -> dict[str, Any]:
    bundle["bundle_sha256"] = None
    bundle["bundle_sha256"] = canonical_sha256(bundle)
    return bundle


def _validate_inputs(inputs: KnowledgeInputs) -> None:
    context = inputs.context
    source = inputs.source
    rules = inputs.rules
    if not isinstance(inputs.feature_schema_revision, str) or not inputs.feature_schema_revision.strip():
        raise BundleError("feature schema revision must be explicit")
    _require_hash(context.decision_context_hash, "context decision_context_hash")
    _require_hash(source.artifact_sha256, "source report digest")
    _require_hash(source.solution_sha256, "frozen solution digest")
    _require_hash(rules.artifact_sha256, "rule report digest")
    _require_hash(source.decision_context_hash, "source decision_context_hash")
    _require_hash(rules.decision_context_hash, "rules decision_context_hash")
    if source.decision_context_hash != context.decision_context_hash:
        raise BundleError("source report context does not match the supplied context")
    if rules.decision_context_hash != context.decision_context_hash:
        raise BundleError("rule report context does not match the supplied context")
    policy_hash = context.hashes.get("frozen_policy")
    if policy_hash != source.solution_sha256:
        raise BundleError("frozen context policy hash does not match the solution report")
    for role, digest in context.hashes.items():
        _require_hash(digest, f"context hash {role}")
    if context.deck_card_count < 1 or context.deck_card_count > 64:
        raise BundleError("context deck_card_count is outside the 1..64 range")
    if context.variant_id != 4 or context.deck_card_count != 52:
        raise BundleError("this knowledge bundle version is scoped to PLO4 on a 52-card deck")
    if context.board_card_count != context.board_mask.bit_count():
        raise BundleError("context board mask does not match board_card_count")
    if context.deck_card_count < 64 and context.board_mask >> context.deck_card_count:
        raise BundleError("context board mask contains cards outside the declared deck")
    if context.seat_count < 2 or context.acting_seat < 0 or context.acting_seat >= context.seat_count:
        raise BundleError("context acting seat is invalid")
    if context.game_id < 0 or context.street_id < 0:
        raise BundleError("context game and street identifiers must be nonnegative")
    if not context.legal_actions:
        raise BundleError("context has no legal actions")
    action_ids = tuple(action.action_id for action in context.legal_actions)
    if action_ids != tuple(range(len(context.legal_actions))):
        raise BundleError("legal action IDs must be dense and ordered from zero")
    if len({action.descriptor for action in context.legal_actions}) != len(context.legal_actions):
        raise BundleError("legal action descriptors must be unique")
    if any(not ACTION_RE.fullmatch(action.descriptor) for action in context.legal_actions):
        raise BundleError("context contains an unsupported legal action descriptor")
    if tuple(action.descriptor for action in source.actions) != tuple(
        action.descriptor for action in context.legal_actions
    ):
        raise BundleError("source profile actions do not match the frozen context")
    if len(source.actions) != len(context.legal_actions):
        raise BundleError("source action count does not match the frozen context")
    if rules.action_count != len(context.legal_actions):
        raise BundleError("rule action count does not match the frozen context")
    if not rules.complete or rules.status != "complete":
        raise BundleError("incomplete or budget-exhausted rule output cannot be published")
    if rules.rows_read != len(inputs.observations) or source.rows_read != len(inputs.observations):
        raise BundleError("profile, rule artifact, and evidence rows have different row counts")
    if not inputs.observations:
        raise BundleError("a knowledge bundle requires at least one source observation")
    if (len({row.evidence_id for row in inputs.observations}) != len(inputs.observations) or
            len({row.row_index for row in inputs.observations}) != len(inputs.observations) or
            any(not row.evidence_id for row in inputs.observations)):
        raise BundleError("observation evidence IDs and row indices must be unique and present")
    if source.rows_expected != source.rows_read:
        raise BundleError("source report is incomplete")
    if source.rows_positive_reach + source.rows_zero_reach != source.rows_read:
        raise BundleError("source reach coverage counts do not reconcile")
    if len(source.action_weighted_probability) != len(context.legal_actions):
        raise BundleError("source action probability summary has the wrong action count")
    if source.ev_provenance_sha256 != rules.ev_provenance_sha256:
        raise BundleError("source and rule EV provenance do not match")
    if source.ev_units != rules.ev_units:
        raise BundleError("source and rule EV units do not match")
    if rules.source_rows_sha256 is not None:
        _require_hash(rules.source_rows_sha256, "rule source rows digest")
    for artifact in inputs.artifacts:
        if not artifact.artifact_id or not artifact.kind or not artifact.schema:
            raise BundleError("source artifact identity is incomplete")
        _require_hash(artifact.sha256, f"artifact {artifact.artifact_id} digest")
    if len({artifact.artifact_id for artifact in inputs.artifacts}) != len(inputs.artifacts):
        raise BundleError("source artifact IDs must be unique")
    artifacts_by_id = {artifact.artifact_id: artifact for artifact in inputs.artifacts}
    for artifact in inputs.artifacts:
        if canonical_sha256(artifact.content) != artifact.sha256:
            raise BundleError(f"artifact {artifact.artifact_id} content digest mismatch")
    if artifacts_by_id.get("source_profile") is None or artifacts_by_id["source_profile"].sha256 != source.artifact_sha256:
        raise BundleError("source report digest does not match its provenance artifact")
    if artifacts_by_id.get("validated_rule") is None or artifacts_by_id["validated_rule"].sha256 != rules.artifact_sha256:
        raise BundleError("rule report digest does not match its provenance artifact")
    projected_rows = [{
        "evidence_id": row.evidence_id, "row_index": row.row_index,
        "hand_mask": f"0x{row.hand_mask:016x}", "reach_weight": row.reach_weight,
        "action_probabilities": list(row.action_probabilities),
        "conditional_action_ev": list(row.conditional_action_ev),
    } for row in inputs.observations]
    _validate_rule_row_binding(
        [{"artifact_id": item.artifact_id, "sha256": item.sha256,
          "content": item.content} for item in inputs.artifacts],
        projected_rows, rules.source_rows_sha256,
    )
    scope_keys = {"status", "scope", "artifact_id", "artifact_sha256"}
    if set(inputs.guarantee_scope) - scope_keys:
        raise BundleError("independent best-response scope contains unverified claims")
    if inputs.guarantee_scope.get("status") not in {
        "bounded_fixture_only", "not_run", "unsupported", "bounded_certificate",
    }:
        raise BundleError("independent best-response guarantee label is unsupported")
    if any("global" in str(value).lower() or "certif" in str(value).lower()
           for key, value in inputs.guarantee_scope.items() if key != "status"):
        raise BundleError("independent best-response scope overstates its guarantee")
    if "artifact_id" in inputs.guarantee_scope:
        linked_artifact = artifacts_by_id.get(inputs.guarantee_scope["artifact_id"])
        if linked_artifact is None or linked_artifact.sha256 != inputs.guarantee_scope.get("artifact_sha256"):
            raise BundleError("independent best-response artifact reference is invalid")

    total_reach = 0.0
    positive_rows = zero_rows = ev_rows = 0
    action_mass = [0.0] * len(context.legal_actions)
    ev_weight = ev_sum = best_sum = regret_sum = 0.0
    for row in inputs.observations:
        if row.row_index < 0:
            raise BundleError("row indices must be nonnegative")
        if row.hand_mask < 0 or row.hand_mask >> context.deck_card_count:
            raise BundleError("row hand mask contains cards outside the declared deck")
        if row.hand_mask & context.board_mask:
            raise BundleError("row hand overlaps the public board")
        if row.hand_mask.bit_count() != 4:
            raise BundleError("PLO4 evidence rows must contain exactly four private cards")
        reach = _finite(row.reach_weight, f"row {row.row_index} reach_weight")
        if reach < 0.0:
            raise BundleError("reach weights must be nonnegative")
        if len(row.action_probabilities) != len(context.legal_actions):
            raise BundleError("row action probability vector has the wrong action count")
        if len(row.conditional_action_ev) != len(context.legal_actions):
            raise BundleError("row conditional EV vector has the wrong action count")
        probabilities = [
            _finite(value, f"row {row.row_index} action probability")
            for value in row.action_probabilities
        ]
        if any(value < 0.0 or value > 1.0 for value in probabilities):
            raise BundleError("row action probabilities must be in [0, 1]")
        if abs(sum(probabilities) - 1.0) > 1e-9:
            raise BundleError("row action probabilities must sum to one")
        ev = [
            None if value is None else _finite(value, f"row {row.row_index} conditional EV")
            for value in row.conditional_action_ev
        ]
        has_ev = all(value is not None for value in ev)
        if any(value is None for value in ev) and not all(value is None for value in ev):
            raise BundleError("partial action EV vectors must be marked missing as a whole row")
        total_reach += reach
        if reach > 0.0:
            positive_rows += 1
            for action, probability in enumerate(probabilities):
                action_mass[action] += reach * probability
        else:
            zero_rows += 1
        if has_ev:
            ev_rows += 1
            if reach > 0.0:
                row_ev = [float(value) for value in ev]
                policy_value = sum(probabilities[a] * row_ev[a] for a in range(len(ev)))
                best_value = max(row_ev)
                ev_weight += reach
                ev_sum += reach * policy_value
                best_sum += reach * best_value
                regret_sum += reach * (best_value - policy_value)
    if not math.isfinite(total_reach):
        raise BundleError("reach total is not finite")
    if (positive_rows != source.rows_positive_reach or zero_rows != source.rows_zero_reach or
            ev_rows != source.rows_with_ev or abs(total_reach - source.reach_weight_sum) > 1e-9):
        raise BundleError("row evidence does not reconcile with the source report coverage")
    if total_reach > 0.0:
        for action, expected in enumerate(source.action_weighted_probability):
            if expected is None:
                raise BundleError("source action probability is missing despite positive reach")
            actual = action_mass[action] / total_reach
            if abs(actual - _finite(expected, "source weighted action probability")) > 1e-8:
                raise BundleError("row action mix does not reconcile with the source profile")
    if source.reported_mean_regret is not None:
        actual = regret_sum / ev_weight if ev_weight > 0.0 else None
        if actual is None or abs(actual - _finite(source.reported_mean_regret,
                                                   "source mean regret")) > 1e-8:
            raise BundleError("row EVs do not reconcile with the source report regret")


def _examples(inputs: KnowledgeInputs) -> dict[str, Any]:
    rows = list(inputs.observations)
    output: dict[str, Any] = {
        "selection": "deterministic; tie-break by lower row_index then hand_mask",
        "high_reach": [],
        "high_local_loss": [],
        "frequency_vs_ev_counterexample": [],
        "near_indifference": [],
    }
    if not rows:
        return output

    def summary(row: Observation) -> dict[str, Any]:
        ev = row.conditional_action_ev
        has_ev = all(value is not None for value in ev)
        loss = None
        gap = None
        ev_action = None
        if has_ev:
            values = [float(value) for value in ev]
            policy_value = sum(row.action_probabilities[i] * values[i]
                               for i in range(len(values)))
            loss = max(values) - policy_value
            best = max(values)
            ev_action = next(i for i, value in enumerate(values) if value == best)
            gap = sorted(values, reverse=True)[0] - sorted(values, reverse=True)[1] if len(values) > 1 else None
        source_action = next(
            i for i, probability in enumerate(row.action_probabilities)
            if probability == max(row.action_probabilities)
        )
        return {
            "evidence_id": row.evidence_id,
            "row_index": row.row_index,
            "hand_mask": f"0x{row.hand_mask:016x}",
            "reach_weight": row.reach_weight,
            "action_probabilities": list(row.action_probabilities),
            "conditional_action_ev": list(ev),
            "ev_status": "available" if has_ev else "missing",
            "local_loss": loss,
            "best_ev_action_id": ev_action,
            "most_frequent_source_action_id": source_action,
            "near_indifference_gap": gap,
            "included_in_weighted_aggregates": row.reach_weight > 0.0 and has_ev,
        }

    ordered_reach = sorted(rows, key=lambda row: (-row.reach_weight, row.row_index, row.hand_mask))
    output["high_reach"] = [summary(ordered_reach[0])]
    complete_ev = [row for row in rows if all(value is not None for value in row.conditional_action_ev)]
    if complete_ev:
        output["high_local_loss"] = [summary(max(
            complete_ev,
            key=lambda row: (
                max(row.conditional_action_ev) - sum(
                    row.action_probabilities[i] * float(row.conditional_action_ev[i])
                    for i in range(len(row.action_probabilities))
                ), -row.row_index, -row.hand_mask
            ),
        ))]
        output["near_indifference"] = [summary(min(
            complete_ev,
            key=lambda row: (
                sorted((float(value) for value in row.conditional_action_ev), reverse=True)[0] -
                sorted((float(value) for value in row.conditional_action_ev), reverse=True)[1],
                row.row_index, row.hand_mask,
            ),
        ))] if len(inputs.context.legal_actions) > 1 else []
        disagreements = [row for row in complete_ev if
                        summary(row)["best_ev_action_id"] !=
                        summary(row)["most_frequent_source_action_id"]]
        if disagreements:
            output["frequency_vs_ev_counterexample"] = [summary(max(
                disagreements,
                key=lambda row: (row.reach_weight, row.row_index, row.hand_mask),
            ))]
    return output


def build_bundle(inputs: KnowledgeInputs) -> dict[str, Any]:
    """Build an immutable-value bundle from adapter-normalized evidence."""
    _validate_inputs(inputs)
    context = inputs.context
    source = inputs.source
    rules = inputs.rules
    artifact_index = {artifact.artifact_id: artifact for artifact in inputs.artifacts}
    evidence = []
    for row in inputs.observations:
        evidence.append({
            "evidence_id": row.evidence_id,
            "kind": "strategy_row",
            "artifact_id": "strategy_rows",
            "row_index": row.row_index,
            "context_hash": context.decision_context_hash,
            "hand_mask": f"0x{row.hand_mask:016x}",
            "reach_weight": row.reach_weight,
            "action_probabilities": list(row.action_probabilities),
            "conditional_action_ev": list(row.conditional_action_ev),
            "ev_status": ("available" if all(value is not None for value in row.conditional_action_ev)
                          else "missing"),
            "ev_units": source.ev_units,
        })
    metric_values = _metrics_from_rows(evidence)
    metrics = []
    for name, result in metric_values.items():
        metrics.append({**result, "claim_type": "observed_local_metric",
                        "evidence_id": f"E-METRIC-{name}"})
    action_vocabulary = [
        {"action_id": action.action_id, "descriptor": action.descriptor}
        for action in context.legal_actions
    ]
    bundle = {
        "schema": BUNDLE_SCHEMA,
        "canonicalization": "pe-json-canonical/v1",
        "integrity": {
            "digest_algorithm": "sha256",
            "digest_scope": "canonical bundle object with bundle_sha256 omitted",
            "source_hash_semantics": "identifies supplied bytes; does not prove source truth",
        },
        "bundle_sha256": None,
        "context": {
            "decision_context_hash": context.decision_context_hash,
            "game_id": context.game_id,
            "variant_id": context.variant_id,
            "deck_card_count": context.deck_card_count,
            "street_id": context.street_id,
            "acting_seat": context.acting_seat,
            "seat_count": context.seat_count,
            "board_card_count": context.board_card_count,
            "board_mask": f"0x{context.board_mask:016x}",
            "legal_actions": action_vocabulary,
            "hashes": dict(sorted(context.hashes.items())),
        },
        "feature_schema": {
            "revision": inputs.feature_schema_revision,
            "dimension_mask": rules.feature_dimensions,
            "origin": "validated pe-strategy-rules report",
        },
        "source_profile": {
            "schema": source.schema,
            "artifact_id": "source_profile",
            "artifact_sha256": source.artifact_sha256,
            "solution_sha256": source.solution_sha256,
            "weight_kind": source.weight_kind,
            "weight_semantics_status": source.weight_semantics_status,
            "conditional_ev_provenance_sha256": source.ev_provenance_sha256,
            "conditional_ev_units": source.ev_units,
            "source_truth_claim": source.source_truth_claim,
        },
        "validated_rule": {
            "schema": rules.schema,
            "artifact_id": "validated_rule",
            "artifact_sha256": rules.artifact_sha256,
            "status": rules.status,
            "validation_scope": "complete deterministic rule report for this exact context",
            "feature_dimensions": rules.feature_dimensions,
            "source_rows_sha256": rules.source_rows_sha256,
            "conditional_ev_provenance_sha256": rules.ev_provenance_sha256,
            "conditional_ev_units": rules.ev_units,
            "rules": [dict(rule) for rule in rules.rules],
            "exceptions": [dict(exception) for exception in rules.exceptions],
            "fallback": dict(rules.fallback),
            "unsupported_global_certificate": {
                "status": "unsupported",
                "reason": "the supplied artifacts contain no global best-response certificate",
            },
        },
        "metrics": metrics,
        "examples": _examples(inputs),
        "evidence": {
            "artifacts": [
                {
                    "artifact_id": artifact.artifact_id,
                    "kind": artifact.kind,
                    "schema": artifact.schema,
                    "sha256": artifact.sha256,
                    "content": dict(artifact.content),
                }
                for artifact in inputs.artifacts
            ],
            "rows": evidence,
            "metric_contract": {
                "local_regret": "reach-weighted max(action EV) minus source mixed action EV",
                "coverage": "reported separately by row count and positive reach weight",
                "zero_reach": "retained in evidence but excluded from weighted metrics",
                "missing_ev": "excluded from EV metrics and never imputed",
            },
            "claim_ledger": [dict(metric) for metric in metrics],
        },
        "reporting": {
            "profiles": ["one_page_summary", "detailed_study_guide"],
            "default_renderer": "deterministic_template",
            "free_form_narrative_status": "not_requested",
        },
        "scope": {
            "holdout": inputs.holdout_description,
            "independent_best_response": dict(inputs.guarantee_scope),
            "global_exploitability": {"status": "unsupported",
                                      "reason": "no global certificate is supplied"},
            "transfer": "unsupported outside this exact decision context",
            "causal_explanations": "not_inferred_from_observed_strategy_associations",
        },
    }
    if "source_profile" not in artifact_index or "validated_rule" not in artifact_index:
        raise BundleError("source profile and rule evidence artifacts are required")
    return _seal(bundle)


def verify_bundle(bundle: Mapping[str, Any]) -> None:
    """Verify schema-level references and claim/evidence consistency.

    This pure function verifies canonical integrity, artifact links, every
    structured quantitative claim, and the published guarantee boundaries.
    """
    if not isinstance(bundle, Mapping):
        raise BundleError("knowledge bundle root must be an object")
    if bundle.get("schema") != BUNDLE_SCHEMA:
        raise BundleError("unsupported knowledge bundle schema")
    context = bundle.get("context")
    if not isinstance(context, Mapping):
        raise BundleError("bundle context is incomplete")
    context_hash = context.get("decision_context_hash")
    _require_hash(context_hash, "bundle decision_context_hash")
    evidence_section = bundle.get("evidence")
    if not isinstance(evidence_section, Mapping):
        raise BundleError("bundle evidence section is incomplete")
    evidence_rows = evidence_section.get("rows")
    artifacts = evidence_section.get("artifacts")
    claims = evidence_section.get("claim_ledger")
    if not isinstance(evidence_rows, list) or not isinstance(artifacts, list) or not isinstance(claims, list):
        raise BundleError("bundle evidence sections are incomplete")
    evidence_by_id = {row.get("evidence_id"): row for row in evidence_rows
                      if isinstance(row, Mapping) and isinstance(row.get("evidence_id"), str)}
    artifact_by_id = {artifact.get("artifact_id"): artifact for artifact in artifacts
                      if isinstance(artifact, Mapping) and isinstance(artifact.get("artifact_id"), str)}
    if len(evidence_by_id) != len(evidence_rows) or len(artifact_by_id) != len(artifacts):
        raise BundleError("evidence IDs must be present and unique")
    for artifact in artifacts:
        content = artifact.get("content")
        if not isinstance(content, Mapping) or canonical_sha256(content) != artifact.get("sha256"):
            raise BundleError("source artifact content digest does not match")
        _require_hash(artifact.get("sha256"), "source artifact digest")
    source_profile = bundle.get("source_profile")
    validated_rule = bundle.get("validated_rule")
    if not isinstance(source_profile, Mapping) or not isinstance(validated_rule, Mapping):
        raise BundleError("bundle source profile or validated rule is incomplete")
    source_artifact = artifact_by_id.get("source_profile")
    rule_artifact = artifact_by_id.get("validated_rule")
    rows_artifact = artifact_by_id.get("strategy_rows")
    if not all(isinstance(item, Mapping) for item in (source_artifact, rule_artifact, rows_artifact)):
        raise BundleError("required source, rule, and row artifacts are missing")
    if (source_artifact.get("sha256") != source_profile.get("artifact_sha256") or
            rule_artifact.get("sha256") != validated_rule.get("artifact_sha256")):
        raise BundleError("source or rule artifact digest reference does not match")
    normalized_rows = rows_artifact.get("content", {}).get("observations")
    if not isinstance(normalized_rows, list):
        raise BundleError("normalized strategy rows are missing")
    _validate_rule_row_binding(artifacts, normalized_rows,
                               validated_rule.get("source_rows_sha256"))
    if (source_profile.get("solution_sha256") != context.get("hashes", {}).get("frozen_policy") or
            source_profile.get("artifact_sha256") is None or
            validated_rule.get("status") != "complete"):
        raise BundleError("frozen profile or complete validated-rule reference is inconsistent")
    _require_hash(source_profile.get("artifact_sha256"), "source profile digest")
    _require_hash(source_profile.get("solution_sha256"), "frozen solution digest")
    _require_hash(validated_rule.get("artifact_sha256"), "validated rule digest")
    _require_hash(validated_rule.get("source_rows_sha256"), "strategy rows digest")
    metrics_by_id = {
        f"E-METRIC-{metric.get('metric')}": metric
        for metric in bundle.get("metrics", []) if isinstance(metric, Mapping)
    }
    rows = []
    try:
        if context.get("variant_id") != 4 or context.get("deck_card_count") != 52:
            raise BundleError("bundle context is outside the PLO4/52-card scope")
        actions = context.get("legal_actions")
        if not isinstance(actions, list) or not actions:
            raise BundleError("bundle legal actions are incomplete")
        for index, action in enumerate(actions):
            if (not isinstance(action, Mapping) or action.get("action_id") != index or
                    not isinstance(action.get("descriptor"), str) or
                    not ACTION_RE.fullmatch(action["descriptor"])):
                raise BundleError("bundle legal action vocabulary is invalid")
        hashes = context.get("hashes")
        if not isinstance(hashes, Mapping):
            raise BundleError("bundle context hashes are incomplete")
        for role, digest in hashes.items():
            _require_hash(digest, f"bundle context hash {role}")
        board_mask_raw = context.get("board_mask")
        board_mask = int(board_mask_raw, 0) if isinstance(board_mask_raw, str) else int(board_mask_raw)
        if (context.get("board_card_count") != board_mask.bit_count() or board_mask < 0 or
                board_mask >> 52):
            raise BundleError("bundle public board mask is invalid")
    except (TypeError, ValueError) as error:
        if isinstance(error, BundleError):
            raise
        raise BundleError("bundle context values are malformed") from error
    for row in evidence_rows:
        if not isinstance(row, Mapping) or row.get("context_hash") != context_hash:
            raise BundleError("row evidence context does not match bundle context")
        row_evs = row.get("conditional_action_ev")
        expected_ev_status = ("available" if isinstance(row_evs, list) and row_evs and
                              all(value is not None for value in row_evs) else "missing")
        if row.get("ev_status") != expected_ev_status:
            raise BundleError("row evidence EV availability status is inconsistent")
        try:
            hand_mask_raw = row.get("hand_mask")
            hand_mask = int(hand_mask_raw, 0) if isinstance(hand_mask_raw, str) else int(hand_mask_raw)
            board_raw = context.get("board_mask")
            board_mask = int(board_raw, 0) if isinstance(board_raw, str) else int(board_raw)
            deck_count = int(context.get("deck_card_count"))
            action_count = len(context.get("legal_actions", []))
        except (TypeError, ValueError) as error:
            raise BundleError("bundle card/action context is malformed") from error
        if hand_mask < 0 or hand_mask >> deck_count or hand_mask & board_mask or hand_mask.bit_count() != 4:
            raise BundleError("row evidence contains an invalid PLO4 hand mask")
        probabilities = row.get("action_probabilities")
        conditional_ev = row.get("conditional_action_ev")
        if (not isinstance(probabilities, list) or not isinstance(conditional_ev, list) or
                len(probabilities) != action_count or len(conditional_ev) != action_count):
            raise BundleError("row evidence action vector does not match the context")
        rows.append(row)
    raw_row_projection = [{
        "evidence_id": row.get("evidence_id"),
        "row_index": row.get("row_index"),
        "hand_mask": row.get("hand_mask"),
        "reach_weight": row.get("reach_weight"),
        "action_probabilities": row.get("action_probabilities"),
        "conditional_action_ev": row.get("conditional_action_ev"),
    } for row in rows]
    source_row_content = rows_artifact.get("content")
    if not isinstance(source_row_content, Mapping) or source_row_content.get("observations") != raw_row_projection:
        raise BundleError("bundled row evidence differs from its hashed source artifact")
    if not isinstance(bundle.get("metrics"), list):
        raise BundleError("bundle metrics section is incomplete")
    recomputed = _metrics_from_rows(rows)
    _verify_examples(bundle.get("examples"), evidence_by_id)
    if set(metrics_by_id) != {f"E-METRIC-{name}" for name in recomputed}:
        raise BundleError("published metrics do not cover the recomputable row evidence")
    if len(claims) != len(recomputed) or {
        claim.get("metric") for claim in claims if isinstance(claim, Mapping)
    } != set(recomputed):
        raise BundleError("claim ledger does not cover every published metric")
    for claim in claims:
        if not isinstance(claim, Mapping):
            raise BundleError("claim ledger entries must be objects")
        evidence_id = claim.get("evidence_id")
        source_id = claim.get("source_evidence_id")
        evidence = metrics_by_id.get(evidence_id) or evidence_by_id.get(evidence_id)
        if evidence is None and source_id in artifact_by_id:
            evidence = artifact_by_id[source_id]
        if evidence is None:
            raise BundleError("claim references missing evidence")
        if claim.get("context_hash") != context_hash:
            raise BundleError("claim context does not match bundle context")
        if claim.get("claim_type") == "global_exploitability_certificate":
            raise BundleError("global exploitability is unsupported without a certificate artifact")
        if claim.get("claim_type") != "observed_local_metric":
            raise BundleError("claim ledger contains an unsupported claim type")
        if "value" in claim and evidence.get("value") != claim.get("value"):
            raise BundleError("claim value does not match linked evidence")
        if "units" in claim and evidence.get("units") != claim.get("units"):
            raise BundleError("claim units do not match linked evidence")
        if "denominator" in claim and evidence.get("denominator") != claim.get("denominator"):
            raise BundleError("claim denominator does not match linked evidence")
        if claim.get("metric") != evidence.get("metric"):
            raise BundleError("claim metric does not match linked evidence")
        metric_name = claim.get("metric")
        if metric_name in recomputed:
            actual = recomputed[metric_name]
            for key in ("value", "units", "denominator", "context_hash"):
                if claim.get(key) != actual.get(key):
                    raise BundleError(f"claim {metric_name} {key} does not match recomputed row evidence")
    expected_hash = bundle.get("bundle_sha256")
    _require_hash(expected_hash, "bundle_sha256")
    unhashed = dict(bundle)
    unhashed["bundle_sha256"] = None
    if canonical_sha256(unhashed) != expected_hash:
        raise BundleError("bundle digest does not match canonical contents")
    validated_rule = bundle.get("validated_rule")
    if not isinstance(validated_rule, Mapping):
        raise BundleError("validated rule section is incomplete")
    unsupported = validated_rule.get("unsupported_global_certificate")
    if not isinstance(unsupported, Mapping):
        raise BundleError("bundle global certificate scope is malformed")
    if unsupported.get("status") != "unsupported":
        raise BundleError("bundle must preserve the unsupported global certificate scope")
    scope = bundle.get("scope")
    if not isinstance(scope, Mapping):
        raise BundleError("bundle scope section is incomplete")
    global_claim = scope.get("global_exploitability")
    if not isinstance(global_claim, Mapping) or global_claim.get("status") != "unsupported":
        raise BundleError("bundle contains an unsupported global exploitability claim")
    if scope.get("transfer") != "unsupported outside this exact decision context":
        raise BundleError("bundle transfer guarantee exceeds its validated context")
    if scope.get("causal_explanations") != "not_inferred_from_observed_strategy_associations":
        raise BundleError("bundle contains an unsupported causal explanation guarantee")
    independent = scope.get("independent_best_response")
    if not isinstance(independent, Mapping) or set(independent) - {
        "status", "scope", "artifact_id", "artifact_sha256",
    } or independent.get("status") not in {
        "bounded_fixture_only", "not_run", "unsupported", "bounded_certificate",
    }:
        raise BundleError("bundle independent best-response guarantee label is invalid")
    if any("global" in str(value).lower() or "certif" in str(value).lower()
           for key, value in independent.items() if key != "status"):
        raise BundleError("bundle independent best-response scope overstates its guarantee")
    independent_artifact_id = independent.get("artifact_id")
    independent_digest = independent.get("artifact_sha256")
    if independent_artifact_id is not None:
        linked = artifact_by_id.get(independent_artifact_id)
        if not isinstance(linked, Mapping) or linked.get("sha256") != independent_digest:
            raise BundleError("bundle independent best-response evidence link is invalid")
    elif independent_digest is not None:
        raise BundleError("bundle has an independent best-response digest without an artifact")


def _metrics_from_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Recompute every published metric from the bundled row evidence."""
    if not rows:
        return {}
    context_hash = rows[0].get("context_hash")
    units = rows[0].get("ev_units")
    total_weight = positive_rows = zero_rows = ev_row_count = 0.0
    covered_weight = policy_sum = best_sum = regret_sum = 0.0
    for row in rows:
        try:
            reach = _finite(row.get("reach_weight"), "evidence reach_weight")
            probs = [_finite(value, "evidence action probability")
                     for value in row.get("action_probabilities", [])]
            ev_raw = row.get("conditional_action_ev")
            if not isinstance(ev_raw, list) or not probs or len(probs) != len(ev_raw):
                raise BundleError("evidence action vectors are malformed")
            if reach < 0 or any(value < 0 or value > 1 for value in probs) or abs(sum(probs) - 1) > 1e-9:
                raise BundleError("evidence reach or probabilities are invalid")
            total_weight += reach
            positive_rows += reach > 0
            zero_rows += reach == 0
            complete = all(value is not None for value in ev_raw)
            if complete:
                ev = [_finite(value, "evidence conditional EV") for value in ev_raw]
                ev_row_count += 1
                if reach > 0:
                    value = sum(prob * action_ev for prob, action_ev in zip(probs, ev))
                    best = max(ev)
                    covered_weight += reach
                    policy_sum += reach * value
                    best_sum += reach * best
                    regret_sum += reach * (best - value)
            elif any(value is not None for value in ev_raw):
                raise BundleError("evidence partial EV vectors are invalid")
        except (TypeError, ValueError) as error:
            if isinstance(error, BundleError):
                raise
            raise BundleError("row evidence is malformed") from error
    values = {
        "rows_expected": (len(rows), "rows", "all retained strategy rows"),
        "rows_positive_reach": (int(positive_rows), "rows", "all retained strategy rows"),
        "rows_zero_reach": (int(zero_rows), "rows", "all retained strategy rows"),
        "reach_weight_sum": (total_weight, "reach_weight", "all retained strategy rows"),
        "rows_with_conditional_ev": (int(ev_row_count), "rows", "all retained strategy rows"),
        "conditional_ev_row_coverage": (
            ev_row_count / len(rows), "fraction", "all retained strategy rows"),
        "conditional_ev_reach_weight": (
            covered_weight, "reach_weight", "complete conditional EV rows with positive reach"),
        "conditional_ev_reach_coverage": (
            covered_weight / total_weight if total_weight else None, "fraction",
            "total positive reach weight across all retained rows"),
        "mean_policy_value_when_covered": (
            policy_sum / covered_weight if covered_weight else None, units,
            "positive reach weight with complete conditional action EV"),
        "mean_best_action_value_when_covered": (
            best_sum / covered_weight if covered_weight else None, units,
            "positive reach weight with complete conditional action EV"),
        "mean_local_regret_when_covered": (
            regret_sum / covered_weight if covered_weight else None, units,
            "positive reach weight with complete conditional action EV"),
    }
    return {name: {"metric": name, "value": value, "units": unit,
                   "denominator": denominator, "context_hash": context_hash}
            for name, (value, unit, denominator) in values.items()}


def _verify_examples(examples: Any, evidence_by_id: Mapping[str, Mapping[str, Any]]) -> None:
    categories = {"high_reach", "high_local_loss", "frequency_vs_ev_counterexample", "near_indifference"}
    if not isinstance(examples, Mapping) or set(examples) != categories | {"selection"}:
        raise BundleError("bundle deterministic examples are incomplete")
    for category in categories:
        selected = examples.get(category)
        if not isinstance(selected, list) or len(selected) > 1:
            raise BundleError("bundle example selection is malformed")
        for example in selected:
            if not isinstance(example, Mapping):
                raise BundleError("bundle example must be an object")
            source = evidence_by_id.get(example.get("evidence_id"))
            if source is None:
                raise BundleError("bundle example references missing row evidence")
            if (example.get("row_index") != source.get("row_index") or
                    example.get("hand_mask") != source.get("hand_mask") or
                    example.get("reach_weight") != source.get("reach_weight") or
                    example.get("action_probabilities") != source.get("action_probabilities") or
                    example.get("conditional_action_ev") != source.get("conditional_action_ev")):
                raise BundleError("bundle example values differ from their source row")
            probs = source.get("action_probabilities", [])
            ev_raw = source.get("conditional_action_ev", [])
            has_ev = bool(ev_raw) and all(value is not None for value in ev_raw)
            if example.get("ev_status") != ("available" if has_ev else "missing"):
                raise BundleError("bundle example EV status differs from its source row")
            if example.get("included_in_weighted_aggregates") != (
                    source.get("reach_weight", 0) > 0 and has_ev):
                raise BundleError("bundle example weighted-aggregate status is invalid")
            if has_ev:
                ev = [_finite(value, "example conditional EV") for value in ev_raw]
                policy_value = sum(prob * value for prob, value in zip(probs, ev))
                ordered = sorted(ev, reverse=True)
                expected = {
                    "local_loss": max(ev) - policy_value,
                    "best_ev_action_id": next(i for i, value in enumerate(ev) if value == max(ev)),
                    "near_indifference_gap": ordered[0] - ordered[1] if len(ordered) > 1 else None,
                }
            else:
                expected = {"local_loss": None, "best_ev_action_id": None,
                            "near_indifference_gap": None}
            expected["most_frequent_source_action_id"] = next(
                i for i, probability in enumerate(probs) if probability == max(probs)
            )
            for key, value in expected.items():
                if example.get(key) != value:
                    raise BundleError("bundle example derived metric differs from its source row")
