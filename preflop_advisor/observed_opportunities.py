"""Verified import and row-level scoring for FPDB observed preflop opportunities."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .file_identity import read_is_current, read_version
from .hand_review import (
    PAYLOAD_SCHEMA,
    PAYLOAD_VERSION,
    NodeMatcher,
    RealDecision,
    RealHand,
    ReviewedDecision,
    generations_of,
    parse_document,
    review,
)
from .reference_export import ReferenceSnapshot, ReferenceSource, reference_snapshot

SCHEMA = "fpdb-3.preflop-opportunities"
KIND = "observed_preflop_opportunities"
VERSION = 1
SUPPORTED_SPOTS = frozenset({"bu_unopened", "bu_facing_limpers", "bb_vs_bu_open"})
MAX_EXPORT_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class SpotOutcome:
    """Observed and comparable decision counts for one exported spot."""

    spot: str
    exported: int
    matched: int
    priced: int
    errors: int

    @property
    def match_rate(self) -> float | None:
        return self.matched / self.exported if self.exported else None

    @property
    def ev_coverage(self) -> float | None:
        return self.priced / self.exported if self.exported else None

    @property
    def error_rate(self) -> float | None:
        return self.errors / self.priced if self.priced else None


@dataclass(frozen=True)
class OpportunityReport:
    """FPDB's selection coverage alongside this installation's matching results."""

    candidate_hands: int
    eligible_hands: int
    eligible_decisions: int
    exported_decisions: int
    unavailable: int
    exclusions: tuple[tuple[str, int], ...]
    decisions: tuple[ReviewedDecision, ...]
    decision_spots: tuple[str, ...]
    by_spot: tuple[SpotOutcome, ...]
    reference: ReferenceSnapshot | None = None

    @property
    def matched(self) -> int:
        return sum(entry.match.matched for entry in self.decisions)

    @property
    def priced(self) -> int:
        return sum(entry.ev_loss_bb is not None for entry in self.decisions)

    @property
    def errors(self) -> int:
        return sum(entry.ev_loss_bb is not None and entry.ev_loss_bb > 1e-9 for entry in self.decisions)

    @property
    def match_rate(self) -> float | None:
        return self.matched / self.exported_decisions if self.exported_decisions else None

    @property
    def ev_coverage(self) -> float | None:
        return self.priced / self.exported_decisions if self.exported_decisions else None

    @property
    def error_rate(self) -> float | None:
        return self.errors / self.priced if self.priced else None


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number {value!r} is not allowed")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _read_bounded_bytes(path: Path, cancelled: Callable[[], bool] | None) -> bytearray:
    raw = bytearray()
    path_before = path.stat()
    version_before = read_version(path)
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        if before.st_size > MAX_EXPORT_BYTES:
            raise ValueError(f"{path.name} exceeds the {MAX_EXPORT_BYTES} byte import limit")
        while True:
            if cancelled is not None and cancelled():
                raise InterruptedError("opportunity import cancelled")
            chunk = source.read(min(1024 * 1024, MAX_EXPORT_BYTES + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > MAX_EXPORT_BYTES:
                raise ValueError(f"{path.name} exceeds the {MAX_EXPORT_BYTES} byte import limit")
        after = os.fstat(source.fileno())
    if not read_is_current(
        path, path_before, before, after, hashlib.sha256(raw).hexdigest(), cancelled, version_before=version_before
    ):
        raise ValueError(f"{path.name} changed during import; reopen the export")
    return raw


def _read_json(path: Path, cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    value, _ = _read_json_with_source(path, cancelled)
    return value


def _read_json_with_source(path: Path, cancelled: Callable[[], bool] | None) -> tuple[dict[str, Any], ReferenceSource]:
    raw = _read_bounded_bytes(path, cancelled)
    try:
        value = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{path.name} is not valid UTF-8 JSON: {error}") from error
    if not isinstance(value, dict):
        raise TypeError(f"{path.name} must contain a JSON object")
    return value, ReferenceSource(path.absolute(), len(raw), hashlib.sha256(raw).hexdigest())


def _nonnegative_int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"coverage.{name} must be a non-negative integer")
    return value


def _spot_of(decision: RealDecision) -> str | None:
    """Recheck FPDB's three v1 predicates against the pinned review payload."""
    line = decision.line
    hero = decision.hand.hero
    raises = [(seat, kind) for seat, kind in line if kind == "Raise"]
    calls = any(kind == "Call" for _, kind in line)
    if hero == "BU" and not raises:
        return "bu_facing_limpers" if calls else "bu_unopened"
    if hero == "BB" and _button_opened(raises):
        return "bb_vs_bu_open"
    return None


def _button_opened(raises: list[tuple[str, str]]) -> bool:
    """Whether the only prior raise was the button's opening raise."""
    return len(raises) == 1 and raises[0][0] == "BU"


def _validate_selection(document: Mapping[str, Any]) -> tuple[Mapping[str, Any], tuple[str, ...]]:
    selection = document.get("selection")
    if not isinstance(selection, Mapping) or selection.get("method") != "all_eligible":
        raise ValueError("only the all_eligible observed-opportunity selection is supported")
    spots = selection.get("spots")
    if (
        not isinstance(spots, list)
        or not spots
        or any(not isinstance(spot, str) or spot not in SUPPORTED_SPOTS for spot in spots)
    ):
        raise ValueError("the export contains no supported spots or names an unsupported spot")
    if len(set(spots)) != len(spots):
        raise ValueError("selection.spots must not contain duplicates")
    scope = selection.get("scope")
    if scope != {"game": "PLO", "table_size": 6, "game_type": "ring"}:
        raise ValueError("only the PLO4 cash 6-max opportunity scope is supported")
    return selection, tuple(spots)


def _validate_coverage(document: Mapping[str, Any]) -> tuple[Mapping[str, Any], dict[str, int], list[Any]]:
    coverage = document.get("coverage")
    if not isinstance(coverage, Mapping):
        raise TypeError("coverage must be an object")
    counts = _coverage_counts(coverage)
    if counts["eligible_hands"] > counts["candidate_hands"]:
        raise ValueError("eligible_hands cannot exceed candidate_hands")
    if counts["exported_decisions"] > counts["eligible_decisions"]:
        raise ValueError("exported_decisions cannot exceed eligible_decisions")
    _validate_exclusions(coverage)
    rows = _coverage_decisions(document, counts)
    return coverage, counts, rows


def _coverage_counts(coverage: Mapping[str, Any]) -> dict[str, int]:
    names = ("candidate_hands", "eligible_hands", "eligible_decisions", "exported_decisions", "unavailable")
    return {name: _nonnegative_int(coverage.get(name), name) for name in names}


def _validate_exclusions(coverage: Mapping[str, Any]) -> None:
    exclusions = coverage.get("exclusions")
    valid = isinstance(exclusions, Mapping) and all(
        isinstance(key, str) and _is_nonnegative_int(value) for key, value in exclusions.items()
    )
    if not valid:
        raise ValueError("coverage.exclusions must map reason names to non-negative counts")


def _is_nonnegative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _coverage_decisions(document: Mapping[str, Any], counts: Mapping[str, int]) -> list[Any]:
    rows = document.get("decisions")
    if not isinstance(rows, list) or len(rows) != counts["exported_decisions"]:
        raise ValueError("decisions length must equal coverage.exported_decisions")
    return rows


def _manifest_matches(
    document: Mapping[str, Any], manifest: Mapping[str, Any], selection: Mapping[str, Any], coverage: Mapping[str, Any]
) -> bool:
    return (
        manifest.get("schema") == SCHEMA
        and manifest.get("schema_version") == VERSION
        and manifest.get("kind") == KIND
        and manifest.get("generator") == document.get("generator")
        and manifest.get("selection") == selection
        and manifest.get("coverage") == coverage
        and manifest.get("config") == document.get("disclosure")
        and manifest.get("redactions") == document.get("redactions")
    )


def _validate_manifest(
    document: Mapping[str, Any],
    manifest: Mapping[str, Any],
    selection: Mapping[str, Any],
    coverage: Mapping[str, Any],
    counts: Mapping[str, int],
) -> Mapping[str, Any]:
    if type(manifest.get("schema_version")) is not int:
        raise ValueError("unsupported FPDB opportunity manifest version")
    manifest_hash = manifest.get("content_hash")
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    expected_hash = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if manifest_hash != expected_hash:
        raise ValueError("manifest content_hash does not match opportunities.json")
    if not _manifest_matches(document, manifest, selection, coverage):
        raise ValueError("manifest metadata does not match the opportunity export")
    manifest_counts = manifest.get("counts")
    if not isinstance(manifest_counts, Mapping):
        raise TypeError("manifest.counts must be an object")
    if manifest_counts.get("decisions") != counts["exported_decisions"]:
        raise ValueError("manifest decision count does not match the exported rows")
    return manifest_counts


def _row_identity(
    raw: Any, row_number: int, spots: tuple[str, ...], seen: set[tuple[str, int]]
) -> tuple[str, int, str, Mapping[str, Any]]:
    if not isinstance(raw, Mapping):
        raise TypeError(f"decision {row_number} must be an object")
    hand_id = _decision_hand_id(raw.get("hand_id"), row_number)
    action_index = _decision_action_index(raw.get("action_index"), row_number)
    spot = _decision_spot(raw.get("spot"), row_number, spots)
    key = (hand_id, action_index)
    if key in seen:
        raise ValueError(f"duplicate observed decision id {hand_id!r}/{action_index}")
    seen.add(key)
    payload = raw.get("review")
    if not isinstance(payload, Mapping):
        raise TypeError(f"decision {row_number} has no hand-review payload")
    return hand_id, action_index, spot, payload


def _decision_hand_id(value: Any, row_number: int) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value):
        raise ValueError(f"decision {row_number} has no hand_id")
    return str(value)


def _decision_action_index(value: Any, row_number: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"decision {row_number} has an invalid action_index")
    return value


def _decision_spot(value: Any, row_number: int, spots: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in spots:
        raise ValueError(f"decision {row_number} uses a spot not selected by the export")
    return value


def _payload_decision(
    payload: Mapping[str, Any],
    hand_id: str,
    action_index: int,
    row_number: int,
    signatures: dict[str, str],
) -> RealDecision:
    # FPDB's opportunity row carries one v1 hand entry. Standalone review
    # exports carry the same entry inside the review document envelope.
    if "hands" not in payload:
        if not (
            ("hand_id" in payload or "id" in payload)
            and all(key in payload for key in ("actions", "selected_decision"))
        ):
            raise ValueError(f"decision {row_number} has no hand-review entry")
        payload = {
            "schema": payload.get("schema", PAYLOAD_SCHEMA),
            "version": payload.get("version", PAYLOAD_VERSION),
            "hands": [dict(payload)],
        }
    hands, report = parse_document(payload, path=f"decision {row_number}")
    hand = _validate_review_hand(hands, report.problems, hand_id, action_index, row_number)
    decision = _review_decision(hand, action_index, row_number)
    _record_hand_signature(payload, hand_id, signatures)
    return decision


def _validate_review_hand(
    hands: list[RealHand], problems: tuple[str, ...], hand_id: str, action_index: int, row: int
) -> RealHand:
    if problems or len(hands) != 1:
        raise ValueError(f"decision {row} must contain exactly one valid hand-review payload")
    hand = hands[0]
    in_scope = (
        hand.game.upper() == "PLO"
        and hand.table_size == 6
        and hand.game_type.lower() == "ring"
        and hand.tournament_context is not True
        and hand.table_size_stated
    )
    if not in_scope:
        raise ValueError(f"decision {row} hand metadata conflicts with the PLO4 cash 6-max selection")
    if hand.hand_id != hand_id or hand.selected_decision != action_index:
        raise ValueError(f"decision {row} identifiers disagree with its hand-review payload")
    return hand


def _review_decision(hand: RealHand, action_index: int, row_number: int) -> RealDecision:
    decision = next((entry for entry in hand.decisions() if entry.index == action_index), None)
    if decision is None:
        raise ValueError(f"decision {row_number} does not identify a hero action")
    return decision


def _record_hand_signature(payload: Mapping[str, Any], hand_id: str, signatures: dict[str, str]) -> None:
    normalized = dict(payload)
    payload_hands = [dict(item) for item in payload["hands"]]
    payload_hands[0]["selected_decision"] = None
    normalized["hands"] = payload_hands
    signature = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    prior = signatures.setdefault(hand_id, signature)
    if prior != signature:
        raise ValueError(f"hand {hand_id!r} has inconsistent payloads across its decisions")


def _validate_rows(
    rows: list[Any],
    spots: tuple[str, ...],
    cancelled: Callable[[], bool] | None,
    progress: Callable[[int, int], None] | None,
) -> tuple[dict[str, Any], ...]:
    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    signatures: dict[str, str] = {}
    for row_number, raw in enumerate(rows, start=1):
        if cancelled is not None and row_number % 100 == 1 and cancelled():
            raise InterruptedError("opportunity import cancelled")
        hand_id, action_index, spot, payload = _row_identity(raw, row_number, spots, seen)
        decision = _payload_decision(payload, hand_id, action_index, row_number, signatures)
        if _spot_of(decision) != spot:
            raise ValueError(f"decision {row_number} spot does not match its observed action line")
        cleaned.append({"spot": str(spot), "decision": decision})
        if progress is not None and (row_number % 100 == 0 or row_number == len(rows)):
            progress(row_number, max(1, len(rows) * 2))
    return tuple(cleaned)


def _validate(
    document: Mapping[str, Any],
    manifest: Mapping[str, Any],
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, Any], ...]:
    if (
        document.get("schema") != SCHEMA
        or document.get("kind") != KIND
        or type(document.get("schema_version")) is not int
        or document.get("schema_version") != VERSION
    ):
        raise ValueError("unsupported FPDB opportunity export schema, kind or version")
    selection, spots = _validate_selection(document)
    coverage, counts, rows = _validate_coverage(document)
    manifest_counts = _validate_manifest(document, manifest, selection, coverage, counts)
    cleaned = _validate_rows(rows, spots, cancelled, progress)
    hands_count = manifest_counts.get("hands")
    if not _is_nonnegative_int(hands_count) or hands_count != counts["eligible_hands"]:
        raise ValueError("manifest hand count does not match the selection coverage")
    exported_hands = {row["decision"].hand.hand_id for row in cleaned}
    if len(exported_hands) > counts["eligible_hands"]:
        raise ValueError("exported hands exceed coverage.eligible_hands")
    unmatched = coverage["exclusions"].get("spot_not_matched", 0)
    if counts["eligible_decisions"] - counts["exported_decisions"] != unmatched:
        raise ValueError("coverage decision counts disagree with spot_not_matched exclusions")
    return cleaned


def load_opportunities(
    path: str | Path,
    matcher: NodeMatcher,
    *,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> OpportunityReport:
    """Verify the paired FPDB files, then match and price only their exact observed rows."""
    document_path = Path(path)
    manifest_path = document_path.with_name("manifest.json")
    if document_path.name != "opportunities.json":
        raise ValueError("choose the FPDB opportunities.json file; manifest.json must be beside it")
    document, document_source = _read_json_with_source(document_path, cancelled)
    manifest, manifest_source = _read_json_with_source(manifest_path, cancelled)
    total = len(document.get("decisions", []))
    rows = _validate(document, manifest, cancelled, progress)
    for generation in generations_of(matcher):
        generation.check_available()
    reviewed, spots = _review_rows(rows, matcher, total, cancelled, progress)
    source_hand_ids = {(str(row["hand_id"]), row["action_index"]): row["hand_id"] for row in document["decisions"]}
    reference = reference_snapshot(
        manifest,
        reviewed,
        matcher,
        source_hand_ids=source_hand_ids,
        source_paths=(document_path, manifest_path),
        source_files=(document_source, manifest_source),
        cancelled=cancelled,
    )
    if cancelled is not None and cancelled():
        raise InterruptedError("opportunity import cancelled")
    return replace(_opportunity_report(document, reviewed, spots), reference=reference)


def _review_rows(
    rows: tuple[dict[str, Any], ...],
    matcher: NodeMatcher,
    total: int,
    cancelled: Callable[[], bool] | None,
    progress: Callable[[int, int], None] | None,
) -> tuple[list[ReviewedDecision], list[str]]:
    reviewed: list[ReviewedDecision] = []
    spots: list[str] = []
    for index, row in enumerate(rows, start=1):
        if cancelled is not None and index % 100 == 1 and cancelled():
            raise InterruptedError("opportunity import cancelled")
        spots.append(row["spot"])
        reviewed.extend(review([row["decision"]], matcher))
        if progress is not None and (index % 100 == 0 or index == len(rows)):
            progress(total + index, max(1, total * 2))
    return reviewed, spots


def _opportunity_report(
    document: Mapping[str, Any], reviewed: list[ReviewedDecision], spots: list[str]
) -> OpportunityReport:
    outcomes: list[SpotOutcome] = []
    for spot in document["selection"]["spots"]:
        entries = [entry for entry, name in zip(reviewed, spots) if name == spot]
        priced = [entry for entry in entries if entry.ev_loss_bb is not None]
        outcomes.append(
            SpotOutcome(
                spot=spot,
                exported=len(entries),
                matched=sum(entry.match.matched for entry in entries),
                priced=len(priced),
                errors=sum(entry.ev_loss_bb is not None and entry.ev_loss_bb > 1e-9 for entry in priced),
            )
        )
    return _report_from_parts(document["coverage"], reviewed, spots, outcomes)


def _report_from_parts(
    coverage: Mapping[str, Any], reviewed: list[ReviewedDecision], spots: list[str], outcomes: list[SpotOutcome]
) -> OpportunityReport:
    return OpportunityReport(
        candidate_hands=coverage["candidate_hands"],
        eligible_hands=coverage["eligible_hands"],
        eligible_decisions=coverage["eligible_decisions"],
        exported_decisions=coverage["exported_decisions"],
        unavailable=coverage["unavailable"],
        exclusions=tuple(sorted((str(key), value) for key, value in coverage["exclusions"].items())),
        decisions=tuple(reviewed),
        decision_spots=tuple(spots),
        by_spot=tuple(outcomes),
    )
