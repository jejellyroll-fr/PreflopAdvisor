"""Fail-closed, read-only inspection of poker-eval strategy-analysis JSONL.

This module deliberately does not implement :class:`StrategyProvider`: one analysis
context is not enough to prove tree topology or to navigate to adjacent decisions.
It also never grades a hand. Rows may expose valid action probabilities while their
reach or conditional EV evidence remains explicitly diagnostic-only.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ANALYSIS_SCHEMA = "pe-strategy-analysis-row/v1"
CONTEXT_SCHEMA = "pe-strategy-context/v1"
MAX_ANALYSIS_BYTES = 64 * 1024 * 1024
MAX_ROW_BYTES = 1024 * 1024
MAX_ANALYSIS_ROWS = 100_000
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MASK = re.compile(r"^0x[0-9a-fA-F]{16}$")
_SIZED_ACTION = re.compile(
    r"^(?:(?:bet|raise_to|raise_by):([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:chips|chip|bb|pot|%pot)"
    r"|all_in_(?:bet|raise_to|raise_by):([0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
    r"(?:chips|chip|bb|pot|%pot):(reopens|no_reopen))$"
)
_CONTEXT_HASHES = (
    "canonical_game",
    "game_tree",
    "frozen_policy",
    "ordered_history",
    "seat_state",
    "pot_commitments_stacks",
    "rules",
    "payoff",
    "rake",
    "antes",
    "legal_actions",
    "range_provenance",
    "chance_provenance",
)
_WEIGHT_KINDS = {
    "range_prior",
    "realization_reach",
    "counterfactual_reach",
    "unit_fallback_unverified",
}
_WEIGHT_SEMANTICS = {
    "exact_traversal_for_supplied_game_and_context_artifacts_verified",
    "synthetic_unverified_fallback",
    "caller_declared_unverified",
}


class AnalysisImportError(ValueError):
    """The JSONL document is malformed, ambiguous, or outside this reader's contract."""

    def __init__(self, message: str, line: int | None = None):
        self.line = line
        prefix = f"line {line}: " if line is not None else ""
        super().__init__(prefix + message)


@dataclass(frozen=True)
class AnalysisAction:
    descriptor: str
    probability: float
    conditional_ev: float | None = None
    standard_error: float | None = None


@dataclass(frozen=True)
class AnalysisRow:
    ordinal: int
    hand_mapping: str
    hand_id: str
    reach_weight: float
    actions: tuple[AnalysisAction, ...]
    reach_usable: bool
    ev_diagnostic_only: bool


@dataclass(frozen=True)
class AnalysisInspection:
    """Validated metadata for a bounded-memory, two-pass inspection."""

    path: Path
    artifact_sha256: str
    decision_context_hash: str
    source_sha256: str
    frozen_policy_hash: str
    context_identity_status: str
    context_artifacts_verified: bool
    hand_mapping: str
    hand_card_count: int | None
    weight_kind: str
    weight_semantics_status: str
    action_descriptors: tuple[str, ...]
    row_count: int
    rows_with_ev: int
    trainer_compatible: bool = False
    scoring_state: str = "diagnostic-only"

    def iter_rows(self) -> Iterator[AnalysisRow]:
        """Stream rows after confirming the validated source file has not changed."""
        if _file_sha256(self.path) != self.artifact_sha256:
            raise AnalysisImportError("source changed after validation; inspect it again")
        with self.path.open("rb") as source:
            for line_number, raw in enumerate(source, start=1):
                if len(raw) > MAX_ROW_BYTES:
                    raise AnalysisImportError("row exceeds the 1 MiB limit", line_number)
                if not raw.strip():
                    raise AnalysisImportError("blank lines are not allowed", line_number)
                try:
                    item = _strict_json_loads(raw.decode("utf-8"))
                    row, _ = _parse_row(item, line_number, line_number - 1)
                except (UnicodeError, json.JSONDecodeError, ValueError) as error:
                    if isinstance(error, AnalysisImportError):
                        raise
                    raise AnalysisImportError(f"invalid UTF-8 JSON: {error}", line_number) from error
                yield row


def inspect_analysis_jsonl(path: str | Path) -> AnalysisInspection:
    """Validate every row while retaining only one context and bounded identity state."""
    source_path = Path(path).expanduser().resolve()
    artifact_hash = hashlib.sha256()
    first_context: dict[str, Any] | None = None
    first_descriptors: tuple[str, ...] | None = None
    first_mapping: str | None = None
    first_hand_card_count: int | None = None
    first_context_status: str | None = None
    first_context_verified = False
    first_weight_kind: str | None = None
    first_weight_semantics: str | None = None
    first_source_sha: str | None = None
    seen_hand_ids: set[str] = set()
    row_count = 0
    rows_with_ev = 0
    total_bytes = 0

    try:
        stream = source_path.open("rb")
    except OSError as error:
        raise AnalysisImportError(f"cannot open source: {error}") from error

    with stream:
        for line_number, raw in enumerate(stream, start=1):
            total_bytes += len(raw)
            if total_bytes > MAX_ANALYSIS_BYTES:
                raise AnalysisImportError("document exceeds the 64 MiB limit", line_number)
            artifact_hash.update(raw)
            if len(raw) > MAX_ROW_BYTES:
                raise AnalysisImportError("row exceeds the 1 MiB limit", line_number)
            if not raw.strip():
                raise AnalysisImportError("blank lines are not allowed", line_number)
            try:
                item = _strict_json_loads(raw.decode("utf-8"))
                row, metadata = _parse_row(item, line_number, row_count)
            except (UnicodeError, json.JSONDecodeError, ValueError) as error:
                if isinstance(error, AnalysisImportError):
                    raise
                raise AnalysisImportError(f"invalid UTF-8 JSON: {error}", line_number) from error

            context = metadata["context"]
            descriptors = tuple(action.descriptor for action in row.actions)
            if first_context is None:
                first_context = context
                first_descriptors = descriptors
                first_mapping = row.hand_mapping
                first_hand_card_count = metadata["hand_card_count"]
                first_context_status = metadata["context_identity_status"]
                first_context_verified = metadata["context_artifacts_verified"]
                first_weight_kind = metadata["weight_kind"]
                first_weight_semantics = metadata["weight_semantics_status"]
                first_source_sha = metadata["source_sha256"]
            else:
                comparable = (
                    (context == first_context, "decision context"),
                    (descriptors == first_descriptors, "ordered action descriptors"),
                    (row.hand_mapping == first_mapping, "hand mapping"),
                    (metadata["hand_card_count"] == first_hand_card_count, "hand card count"),
                    (metadata["context_identity_status"] == first_context_status, "context identity status"),
                    (metadata["context_artifacts_verified"] == first_context_verified, "context artifact identity"),
                    (metadata["weight_kind"] == first_weight_kind, "weight kind"),
                    (metadata["weight_semantics_status"] == first_weight_semantics, "weight semantics"),
                    (metadata["source_sha256"] == first_source_sha, "source identity"),
                )
                for matches, label in comparable:
                    if not matches:
                        raise AnalysisImportError(f"mixed {label} in a single-context stream", line_number)

            if row.hand_id in seen_hand_ids:
                raise AnalysisImportError("duplicate hand ID makes the mapping ambiguous", line_number)
            seen_hand_ids.add(row.hand_id)
            row_count += 1
            if row_count > MAX_ANALYSIS_ROWS:
                raise AnalysisImportError("document exceeds the 100,000 row limit", line_number)
            rows_with_ev += int(row.actions[0].conditional_ev is not None)

    if row_count == 0 or first_context is None or first_descriptors is None:
        raise AnalysisImportError("document contains no analysis rows")

    hashes = first_context["hashes"]
    return AnalysisInspection(
        path=source_path,
        artifact_sha256=artifact_hash.hexdigest(),
        decision_context_hash=first_context["decision_context_hash"],
        source_sha256=first_source_sha or "",
        frozen_policy_hash=hashes["frozen_policy"],
        context_identity_status=first_context_status or "",
        context_artifacts_verified=first_context_verified,
        hand_mapping=first_mapping or "",
        hand_card_count=first_hand_card_count,
        weight_kind=first_weight_kind or "",
        weight_semantics_status=first_weight_semantics or "",
        action_descriptors=first_descriptors,
        row_count=row_count,
        rows_with_ev=rows_with_ev,
    )


def _strict_json_loads(value: str) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in items:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r}")
            result[key] = item
        return result

    def reject_constant(value: str) -> None:
        raise ValueError(f"non-standard numeric constant {value}")

    return json.loads(value, object_pairs_hook=pairs, parse_constant=reject_constant)


def _parse_row(item: Any, line_number: int, expected_ordinal: int) -> tuple[AnalysisRow, dict[str, Any]]:
    if not isinstance(item, dict):
        raise AnalysisImportError("row must be a JSON object", line_number)
    if item.get("schema") != ANALYSIS_SCHEMA:
        raise AnalysisImportError("unsupported or missing row schema", line_number)
    context = item.get("decision_context")
    if not isinstance(context, dict) or context.get("schema") != CONTEXT_SCHEMA:
        raise AnalysisImportError("unsupported or missing decision context", line_number)
    _validate_context(context, line_number)

    for name in ("source_sha256", "hand_mapping_sha256", "weight_provenance_sha256"):
        _require_hash(item.get(name), name, line_number)
    if item.get("decision_context_hash") not in (None, context["decision_context_hash"]):
        raise AnalysisImportError("row and nested decision-context hashes disagree", line_number)
    ordinal = _integer(item.get("ordinal"), "ordinal", line_number, minimum=0)
    if ordinal != expected_ordinal:
        raise AnalysisImportError(f"expected sequential ordinal {expected_ordinal}, got {ordinal}", line_number)

    hand_mapping = item.get("hand_mapping")
    if hand_mapping not in ("concrete_mask", "abstraction_key"):
        raise AnalysisImportError("unsupported hand mapping", line_number)
    hand_card_count = None
    if hand_mapping == "concrete_mask":
        hand_card_count = _integer(item.get("hand_card_count"), "hand_card_count", line_number, 2, 6)
    elif "hand_card_count" in item:
        raise AnalysisImportError("abstraction keys cannot claim a concrete card count", line_number)
    hand_id = item.get("hand_id")
    if not isinstance(hand_id, str) or not re.fullmatch(r"0x[0-9a-fA-F]{16}", hand_id):
        raise AnalysisImportError("hand_id must be a 64-bit hexadecimal identifier", line_number)
    mask = int(hand_id, 16)
    if hand_mapping == "concrete_mask":
        context_mask = int(context["board_mask"], 16)
        deck_count = context["deck_card_count"]
        if mask.bit_count() != hand_card_count:
            raise AnalysisImportError("concrete hand mask has the wrong number of cards", line_number)
        if mask & context_mask:
            raise AnalysisImportError("concrete hand mask overlaps the board", line_number)
        if (mask | context_mask) >> deck_count:
            raise AnalysisImportError("concrete hand mask exceeds the declared deck", line_number)

    weight_kind = item.get("weight_kind")
    if weight_kind not in _WEIGHT_KINDS:
        raise AnalysisImportError("unknown reach-weight semantics", line_number)
    weight_semantics = item.get("weight_semantics_status")
    if weight_semantics not in _WEIGHT_SEMANTICS:
        raise AnalysisImportError("unknown reach-weight verification status", line_number)
    context_status = item.get("context_identity_status")
    context_verified = context_status == "component_artifacts_verified"
    if context_status not in ("component_artifacts_verified", "complete_references_unverified"):
        raise AnalysisImportError("unknown context identity status", line_number)
    manifest = item.get("context_artifact_manifest_sha256")
    if context_verified:
        _require_hash(manifest, "context_artifact_manifest_sha256", line_number)
    elif manifest is not None:
        raise AnalysisImportError("unverified context cannot include a verified manifest digest", line_number)
    if weight_semantics == "exact_traversal_for_supplied_game_and_context_artifacts_verified" and (
        not context_verified or weight_kind != "realization_reach"
    ):
        raise AnalysisImportError(
            "exact reach requires verified context artifacts and realization weights", line_number
        )
    if weight_kind == "unit_fallback_unverified":
        if weight_semantics != "synthetic_unverified_fallback":
            raise AnalysisImportError("unit fallback must be labeled synthetic and unverified", line_number)
    elif weight_semantics == "synthetic_unverified_fallback":
        raise AnalysisImportError("synthetic fallback label requires unit-fallback weights", line_number)

    reach_weight = _finite_number(item.get("reach_weight"), "reach_weight", line_number)
    if reach_weight < 0:
        raise AnalysisImportError("reach_weight cannot be negative", line_number)
    action_rows = item.get("action_probabilities")
    if not isinstance(action_rows, list) or len(action_rows) != context["legal_action_count"]:
        raise AnalysisImportError("action probability count disagrees with legal actions", line_number)
    actions: list[AnalysisAction] = []
    seen_actions: set[str] = set()
    probability_sum = 0.0
    ev_available = item.get("conditional_action_ev_available")
    if not isinstance(ev_available, bool):
        raise AnalysisImportError("conditional_action_ev_available must be boolean", line_number)
    ev_status = item.get("conditional_action_ev_status")
    if ev_available:
        if ev_status not in ("bound_to_source_context_and_actions", "bound_to_solution_context_and_actions"):
            raise AnalysisImportError("conditional EV evidence is not explicitly bound to this context", line_number)
        _require_hash(
            item.get("conditional_action_ev_provenance_sha256"), "conditional_action_ev_provenance_sha256", line_number
        )
        units = item.get("conditional_action_ev_units")
        if not isinstance(units, str) or not units.strip():
            raise AnalysisImportError("conditional EV units are missing", line_number)
        if not isinstance(item.get("ev_source_digest_verified"), bool):
            raise AnalysisImportError("EV source digest status must be explicit", line_number)
    elif ev_status != "not_provided_for_row":
        raise AnalysisImportError("missing conditional EV must be labeled explicitly", line_number)

    for action_row in action_rows:
        if not isinstance(action_row, dict):
            raise AnalysisImportError("action entry must be an object", line_number)
        descriptor = action_row.get("action")
        if not isinstance(descriptor, str) or not _valid_action_descriptor(descriptor):
            raise AnalysisImportError("action descriptor is malformed or has an invalid size", line_number)
        if descriptor in seen_actions:
            raise AnalysisImportError("action descriptors must be unique", line_number)
        seen_actions.add(descriptor)
        probability = _finite_number(action_row.get("probability"), "action probability", line_number)
        if probability < 0 or probability > 1:
            raise AnalysisImportError("action probability must be between zero and one", line_number)
        probability_sum += probability
        conditional_ev = None
        standard_error = None
        if ev_available:
            conditional_ev = _finite_number(
                action_row.get("conditional_action_ev"), "conditional action EV", line_number
            )
            if "standard_error" in action_row:
                standard_error = _finite_number(action_row["standard_error"], "EV standard error", line_number)
                if standard_error < 0:
                    raise AnalysisImportError("EV standard error cannot be negative", line_number)
        elif "conditional_action_ev" in action_row or "standard_error" in action_row:
            raise AnalysisImportError("row contains unannounced EV evidence", line_number)
        actions.append(AnalysisAction(descriptor, probability, conditional_ev, standard_error))
    if not math.isclose(probability_sum, 1.0, rel_tol=0.0, abs_tol=1e-9):
        raise AnalysisImportError("action probabilities do not sum to one", line_number)

    row = AnalysisRow(
        ordinal=ordinal,
        hand_mapping=hand_mapping,
        hand_id=hand_id.lower(),
        reach_weight=reach_weight,
        actions=tuple(actions),
        reach_usable=(
            weight_semantics == "exact_traversal_for_supplied_game_and_context_artifacts_verified"
            and weight_kind == "realization_reach"
            and context_verified
        ),
        ev_diagnostic_only=ev_available,
    )
    return row, {
        "context": context,
        "hand_card_count": hand_card_count,
        "context_identity_status": context_status,
        "context_artifacts_verified": context_verified,
        "weight_kind": weight_kind,
        "weight_semantics_status": weight_semantics,
        "source_sha256": item["source_sha256"],
    }


def _validate_context(context: dict[str, Any], line: int) -> None:
    _require_hash(context.get("decision_context_hash"), "decision_context_hash", line)
    for key in (
        "game_id",
        "variant_id",
        "deck_card_count",
        "street_id",
        "acting_seat",
        "seat_count",
        "board_card_count",
        "legal_action_count",
    ):
        _integer(context.get(key), key, line, minimum=0)
    deck_count = context["deck_card_count"]
    seat_count = context["seat_count"]
    if not 2 <= deck_count <= 64 or not 2 <= seat_count <= 10:
        raise AnalysisImportError("unsupported deck or seat count", line)
    if context["acting_seat"] >= seat_count or context["legal_action_count"] < 1:
        raise AnalysisImportError("acting seat or legal action count is invalid", line)
    if context["board_card_count"] > deck_count:
        raise AnalysisImportError("board card count exceeds the deck", line)
    board_mask = context.get("board_mask")
    if not isinstance(board_mask, str) or not _MASK.fullmatch(board_mask):
        raise AnalysisImportError("board_mask must be a 64-bit hexadecimal mask", line)
    board = int(board_mask, 16)
    if board.bit_count() != context["board_card_count"] or board >> deck_count:
        raise AnalysisImportError("board mask does not match the declared board and deck", line)
    hashes = context.get("hashes")
    if not isinstance(hashes, dict):
        raise AnalysisImportError("context hashes are missing", line)
    for key in _CONTEXT_HASHES:
        _require_hash(hashes.get(key), f"context hashes.{key}", line)


def _require_hash(value: Any, label: str, line: int) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise AnalysisImportError(f"{label} must be a lowercase SHA-256 digest", line)


def _integer(value: Any, label: str, line: int, minimum: int, maximum: int | None = None) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or (maximum is not None and value > maximum)
    ):
        raise AnalysisImportError(f"{label} must be an integer in the supported range", line)
    return value


def _finite_number(value: Any, label: str, line: int) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AnalysisImportError(f"{label} must be finite", line)
    try:
        number = float(value)
    except OverflowError as error:
        raise AnalysisImportError(f"{label} must be finite", line) from error
    if not math.isfinite(number):
        raise AnalysisImportError(f"{label} must be finite", line)
    return number


def _valid_action_descriptor(value: str) -> bool:
    if value in {"fold", "check", "call", "all_in_call"}:
        return True
    match = _SIZED_ACTION.fullmatch(value)
    if match is None:
        return False
    try:
        amount = match.group(1) or match.group(2)
        return math.isfinite(float(amount)) and float(amount) > 0
    except (OverflowError, ValueError):
        return False


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as source:
            total = 0
            for chunk in iter(lambda: source.read(64 * 1024), b""):
                total += len(chunk)
                if total > MAX_ANALYSIS_BYTES:
                    raise AnalysisImportError("document exceeds the 64 MiB limit")
                digest.update(chunk)
    except OSError as error:
        raise AnalysisImportError(f"cannot read source: {error}") from error
    return digest.hexdigest()
