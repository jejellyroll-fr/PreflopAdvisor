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
import os
import re
import sqlite3
import sys
import tempfile
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from .file_identity import read_is_current, read_version

if TYPE_CHECKING:
    from .poker_eval_replay import ReplayEvidence

ANALYSIS_SCHEMA = "pe-strategy-analysis-row/v1"
CONTEXT_SCHEMA = "pe-strategy-context/v1"
MAX_ANALYSIS_BYTES = 64 * 1024 * 1024
MAX_ROW_BYTES = 1024 * 1024
MAX_ANALYSIS_ROWS = 100_000
MAX_PAGE_ROWS = 1000
# poker-eval 6fab91d77d10ce24851cacc0efa8d2af98551376
# https://github.com/jejellyroll-fr/poker-eval/blob/6fab91d77d10ce24851cacc0efa8d2af98551376/src/solver/domain/strategy_analysis.c
# pe_strategy_context_v1_is_complete; action cap from include/poker_eval/solver/pe_strategy_analysis.h.
_NATIVE_UINT32_MAX = (1 << 32) - 1
_NATIVE_MAX_DECK_CARDS = 64
_NATIVE_MAX_SEATS = 8
_NATIVE_MAX_BOARD_CARDS = 7
_NATIVE_MAX_ACTIONS = 256
_NATIVE_PROBABILITY_SUM_TOLERANCE = 1e-6  # valid_analysis_row in the pinned source above
_SHA256 = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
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
    conditional_ev_units: str | None
    reach_usable: bool
    ev_diagnostic_only: bool
    conditional_ev_status: str | None = None
    ev_source_digest_verified: bool | None = None


@dataclass(frozen=True)
class WeightedAnalysisSummary:
    """Row and reach-weighted aggregates over the rows present in one artifact.

    Weighted values require producer-declared exact realization reach. Conditional
    action EVs remain descriptive diagnostics and never make an artifact trainer-compatible.
    The import does not claim that its rows exhaust the full range or population.
    """

    source_sha256: str
    weight_kind: str
    weight_semantics_status: str
    context_identity_status: str
    row_count: int
    coverage_scope: str
    positive_reach_rows: int
    zero_reach_rows: int
    row_mean_action_probabilities: tuple[tuple[str, float], ...]
    weighted_action_probabilities: tuple[tuple[str, float], ...] | None
    weighted_ev_coverage: float | None
    weighted_conditional_action_evs: tuple[tuple[str, float | None], ...] | None
    weighted_status: str
    conditional_ev_status: str = "diagnostic-only"


@dataclass(frozen=True)
class AnalysisEligibility:
    """Capabilities asserted by the versioned poker-eval producer contract."""

    display: bool
    weighted_aggregation: bool
    economic_grading: bool
    full_tree_navigation: bool
    refusal_reasons: tuple[str, ...]


class _AnalysisSnapshot:
    """Private disk snapshot with independent, bounded line iterators."""

    def __init__(self, source: BinaryIO, digest: str):
        self._source = source
        self.digest = digest
        self._lock = threading.Lock()
        self._close = weakref.finalize(self, source.close)

    def close(self) -> None:
        self._close()

    def positioned_lines(self, position: int = 0) -> Iterator[tuple[bytes, int]]:
        while True:
            with self._lock:
                self._source.seek(position)
                raw = self._source.readline(MAX_ROW_BYTES + 1)
                position = self._source.tell()
            if not raw:
                return
            yield raw, position

    def lines(self) -> Iterator[bytes]:
        for raw, _ in self.positioned_lines():
            yield raw


@dataclass(frozen=True)
class AnalysisPage:
    """A bounded page and the byte position of the next row in the same snapshot."""

    start: int
    rows: tuple[AnalysisRow, ...]
    next_offset: int


def _snapshot_row(raw: bytes, line_number: int) -> AnalysisRow:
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
    return row


def _read_analysis_page(
    snapshot: _AnalysisSnapshot,
    start: int,
    offset: int,
    limit: int,
    total: int,
    cancelled: Callable[[], bool] | None,
) -> AnalysisPage:
    rows: list[AnalysisRow] = []
    position = offset
    for raw, position in snapshot.positioned_lines(offset):
        if cancelled and cancelled():
            raise InterruptedError("strategy analysis import cancelled")
        rows.append(_snapshot_row(raw, start + len(rows) + 1))
        if len(rows) == limit or start + len(rows) == total:
            break
    if len(rows) != min(limit, total - start):
        raise AnalysisImportError("analysis page cursor is outside the snapshot")
    return AnalysisPage(start, tuple(rows), position)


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
    conditional_ev_units: str | None
    context_dimensions: tuple[tuple[str, int | str], ...] = ()
    producer_eligibility: AnalysisEligibility | None = None
    trainer_compatible: bool = False
    scoring_state: str = "diagnostic-only"
    conditional_ev_status: str | None = None
    conditional_ev_provenance_sha256: str | None = None
    ev_source_digest_verified: bool | None = None
    _snapshot: _AnalysisSnapshot | None = field(repr=False, compare=False, default=None)

    def read_page(
        self, start: int, offset: int, limit: int, *, cancelled: Callable[[], bool] | None = None
    ) -> AnalysisPage:
        """Read from a cursor returned by the preceding page of this snapshot."""
        if self._snapshot is None:
            raise AnalysisImportError("validated snapshot is unavailable")
        if start < 0 or start > self.row_count or offset < 0 or not 0 < limit <= MAX_PAGE_ROWS:
            raise ValueError("Invalid analysis page cursor")
        if start == self.row_count:
            return AnalysisPage(start, (), offset)
        return _read_analysis_page(self._snapshot, start, offset, limit, self.row_count, cancelled)

    def iter_rows(self, *, cancelled: Callable[[], bool] | None = None) -> Iterator[AnalysisRow]:
        """Stream the immutable byte snapshot that was fully validated."""
        if self._snapshot is None:
            raise AnalysisImportError("validated snapshot is unavailable")
        for line_number, raw in enumerate(self._snapshot.lines(), start=1):
            if cancelled is not None and line_number % 100 == 1 and cancelled():
                raise InterruptedError("strategy analysis import cancelled")
            yield _snapshot_row(raw, line_number)

    def weighted_summary(
        self, *, replay: ReplayEvidence | None = None, cancelled: Callable[[], bool] | None = None
    ) -> WeightedAnalysisSummary:
        """Aggregate hand-row means and, when verified, realization-reach weights.

        Class or abstraction rows are never expanded into physical combinations. Unit
        fallback, prior and counterfactual weights are kept out of the verified weighted
        result. The ordinary row mean is labeled separately as a descriptive fallback.
        """
        rows = _summarize_rows(self, cancelled)
        if not _has_verified_reach(self, rows):
            return _unweighted_summary(self, rows)
        if self.producer_eligibility is not None and not self.producer_eligibility.weighted_aggregation:
            return _unweighted_summary(self, rows, weighted_status="producer_marks_weighted_aggregation_unsupported")
        if replay is None:
            return _unweighted_summary(self, rows, weighted_status="unavailable_local_replay_required")
        if (
            replay.analysis_sha256 != self.artifact_sha256
            or replay.source_sha256 != self.source_sha256
            or replay.decision_context_hash != self.decision_context_hash
        ):
            raise AnalysisImportError("replay evidence does not match the inspected analysis")
        return _weighted_summary(self, rows, cancelled)


@dataclass(frozen=True)
class _RowSummary:
    row_mean_action_probabilities: tuple[tuple[str, float], ...]
    positive_reach_rows: int
    zero_reach_rows: int
    max_reach_weight: float
    max_ev_reach_weight: float
    all_rows_reach_usable: bool


def _summarize_rows(inspection: AnalysisInspection, cancelled: Callable[[], bool] | None) -> _RowSummary:
    sums = [0.0] * len(inspection.action_descriptors)
    positive = zero = 0
    max_weight = max_ev_weight = 0.0
    usable = True
    for row in inspection.iter_rows(cancelled=cancelled):
        for index, action in enumerate(row.actions):
            sums[index] += action.probability
        if row.reach_weight == 0:
            zero += 1
        else:
            positive += 1
            max_weight = max(max_weight, row.reach_weight)
            if row.actions[0].conditional_ev is not None:
                max_ev_weight = max(max_ev_weight, row.reach_weight)
        usable = usable and row.reach_usable
    means = tuple((name, sums[i] / inspection.row_count) for i, name in enumerate(inspection.action_descriptors))
    return _RowSummary(means, positive, zero, max_weight, max_ev_weight, usable)


def _has_verified_reach(inspection: AnalysisInspection, rows: _RowSummary) -> bool:
    return (
        rows.all_rows_reach_usable
        and inspection.weight_semantics_status == "exact_traversal_for_supplied_game_and_context_artifacts_verified"
        and inspection.weight_kind == "realization_reach"
        and inspection.context_artifacts_verified
    )


def _unweighted_summary(
    inspection: AnalysisInspection,
    rows: _RowSummary,
    *,
    weighted_status: str = "unavailable_unverified_reach",
) -> WeightedAnalysisSummary:
    return WeightedAnalysisSummary(
        source_sha256=inspection.source_sha256,
        weight_kind=inspection.weight_kind,
        weight_semantics_status=inspection.weight_semantics_status,
        context_identity_status=inspection.context_identity_status,
        row_count=inspection.row_count,
        coverage_scope="supplied_rows_only",
        positive_reach_rows=rows.positive_reach_rows,
        zero_reach_rows=rows.zero_reach_rows,
        row_mean_action_probabilities=rows.row_mean_action_probabilities,
        weighted_action_probabilities=None,
        weighted_ev_coverage=None,
        weighted_conditional_action_evs=None,
        weighted_status=weighted_status,
    )


def _weighted_summary(
    inspection: AnalysisInspection, rows: _RowSummary, cancelled: Callable[[], bool] | None
) -> WeightedAnalysisSummary:
    mass, probabilities, ev_mass, ev_means = _accumulate_weighted_rows(
        inspection, rows.max_reach_weight, rows.max_ev_reach_weight, cancelled
    )
    weighted_probabilities = _normalize(probabilities, mass, inspection.action_descriptors)
    weighted_evs = _label_evs(ev_means, ev_mass, inspection.action_descriptors) if mass else None
    status = "zero_reach_mass" if not mass else "replay_verified_exact_reach_over_supplied_rows"
    return WeightedAnalysisSummary(
        source_sha256=inspection.source_sha256,
        weight_kind=inspection.weight_kind,
        weight_semantics_status=inspection.weight_semantics_status,
        context_identity_status=inspection.context_identity_status,
        row_count=inspection.row_count,
        coverage_scope="supplied_rows_only",
        positive_reach_rows=rows.positive_reach_rows,
        zero_reach_rows=rows.zero_reach_rows,
        row_mean_action_probabilities=rows.row_mean_action_probabilities,
        weighted_action_probabilities=weighted_probabilities,
        weighted_ev_coverage=_ev_coverage(mass, ev_mass, rows.max_reach_weight, rows.max_ev_reach_weight),
        weighted_conditional_action_evs=weighted_evs,
        weighted_status=status,
    )


def _ev_coverage(mass: float, ev_mass: float, max_weight: float, max_ev_weight: float) -> float | None:
    if not mass:
        return None
    if not ev_mass:
        return 0.0
    ratio = max_ev_weight / max_weight
    if ratio < sys.float_info.min:
        # A subnormal ratio can lose precision before the row counts are applied.
        return float(Fraction(ev_mass) * Fraction(max_ev_weight) / (Fraction(mass) * Fraction(max_weight)))
    return (ev_mass / mass) * ratio


def _accumulate_weighted_rows(
    inspection: AnalysisInspection, max_weight: float, max_ev_weight: float, cancelled: Callable[[], bool] | None
) -> tuple[float, list[float], float, list[float]]:
    count = len(inspection.action_descriptors)
    mass = ev_mass = 0.0
    probabilities = [0.0] * count
    ev_means = [0.0] * count
    for row in inspection.iter_rows(cancelled=cancelled):
        weight = row.reach_weight / max_weight if max_weight else 0.0
        mass += weight
        for index, action in enumerate(row.actions):
            probabilities[index] += weight * action.probability
        if row.actions[0].conditional_ev is not None:
            # Scale priced rows separately so tiny but positive EV evidence is
            # retained even when its share of total reach underflows.
            ev_weight = row.reach_weight / max_ev_weight if max_ev_weight else 0.0
            next_ev_mass = ev_mass + ev_weight
            for index, action in enumerate(row.actions):
                if action.conditional_ev is None:
                    raise AnalysisImportError("row contains an incomplete conditional-EV vector")
                if next_ev_mass:
                    old_share = ev_mass / next_ev_mass
                    new_share = ev_weight / next_ev_mass
                    ev_means[index] = ev_means[index] * old_share + action.conditional_ev * new_share
            ev_mass = next_ev_mass
    return mass, probabilities, ev_mass, ev_means


def _normalize(
    values: list[float], mass: float, action_descriptors: tuple[str, ...]
) -> tuple[tuple[str, float], ...] | None:
    if not mass:
        return None
    return tuple((name, values[index] / mass) for index, name in enumerate(action_descriptors))


def _label_evs(
    values: list[float], mass: float, action_descriptors: tuple[str, ...]
) -> tuple[tuple[str, float | None], ...]:
    return tuple((name, values[index] if mass else None) for index, name in enumerate(action_descriptors))


def inspect_analysis_jsonl(path: str | Path, *, cancelled: Callable[[], bool] | None = None) -> AnalysisInspection:
    """Validate a size-bounded snapshot while retaining only one context and row IDs."""
    _raise_if_cancelled(cancelled)
    source_path = Path(path).expanduser().resolve()
    snapshot = _read_analysis_snapshot(source_path, cancelled)
    try:
        _raise_if_cancelled(cancelled)
        artifact_digest = snapshot.digest
        state = _validate_analysis_snapshot(snapshot, cancelled)
        if state.context is None or state.descriptors is None:
            raise AnalysisImportError("document contains no analysis rows")
    except BaseException:
        snapshot.close()
        raise
    hashes = state.context["hashes"]
    return AnalysisInspection(
        path=source_path,
        artifact_sha256=artifact_digest,
        decision_context_hash=state.context["decision_context_hash"],
        source_sha256=state.source_sha or "",
        frozen_policy_hash=hashes["frozen_policy"],
        context_identity_status=state.context_status or "",
        context_artifacts_verified=state.context_verified,
        hand_mapping=state.hand_mapping or "",
        hand_card_count=state.hand_card_count,
        weight_kind=state.weight_kind or "",
        weight_semantics_status=state.weight_semantics or "",
        action_descriptors=state.descriptors,
        row_count=state.row_count,
        rows_with_ev=state.rows_with_ev,
        conditional_ev_units=state.ev_units,
        context_dimensions=tuple(
            (key, state.context[key])
            for key in (
                "game_id",
                "variant_id",
                "street_id",
                "seat_count",
                "acting_seat",
                "board_mask",
                "deck_card_count",
                "board_card_count",
                "legal_action_count",
            )
        )
        + tuple((f"{key}_hash", hashes[key]) for key in _CONTEXT_HASHES),
        producer_eligibility=state.eligibility,
        conditional_ev_status=state.ev_status,
        conditional_ev_provenance_sha256=state.ev_provenance_sha,
        ev_source_digest_verified=state.ev_source_verified,
        _snapshot=snapshot,
    )


def _raise_if_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise InterruptedError("strategy analysis import cancelled")


def _read_analysis_snapshot(path: Path, cancelled: Callable[[], bool] | None = None) -> _AnalysisSnapshot:
    snapshot = None
    try:
        # Ownership transfers to _AnalysisSnapshot on success.
        snapshot = tempfile.TemporaryFile(mode="w+b")  # noqa: SIM115
        digest = hashlib.sha256()
        size = 0
        path_before = path.stat()
        version_before = read_version(path)
        with path.open("rb") as source:
            before = os.fstat(source.fileno())
            while True:
                _raise_if_cancelled(cancelled)
                block = source.read(min(1024 * 1024, MAX_ANALYSIS_BYTES + 1 - size))
                if not block:
                    break
                size += len(block)
                if size > MAX_ANALYSIS_BYTES:
                    raise AnalysisImportError("document exceeds the 64 MiB limit")
                digest.update(block)
                snapshot.write(block)
            after = os.fstat(source.fileno())
        if not read_is_current(
            path, path_before, before, after, digest.hexdigest(), cancelled, version_before=version_before
        ):
            raise AnalysisImportError("source changed while creating the analysis snapshot")
        snapshot.flush()
        return _AnalysisSnapshot(snapshot, digest.hexdigest())
    except InterruptedError:
        if snapshot is not None:
            snapshot.close()
        raise
    except OSError as error:
        if snapshot is not None:
            snapshot.close()
        raise AnalysisImportError(f"cannot read or snapshot source: {error}") from error
    except BaseException:
        if snapshot is not None:
            snapshot.close()
        raise


@dataclass
class _InspectionState:
    context: dict[str, Any] | None = None
    descriptors: tuple[str, ...] | None = None
    hand_mapping: str | None = None
    hand_card_count: int | None = None
    context_status: str | None = None
    context_verified: bool = False
    hand_mapping_sha: str | None = None
    context_manifest_sha: str | None = None
    weight_provenance_sha: str | None = None
    ev_provenance_sha: str | None = None
    ev_status: str | None = None
    ev_source_verified: bool | None = None
    weight_kind: str | None = None
    weight_semantics: str | None = None
    source_sha: str | None = None
    ev_units: str | None = None
    eligibility: AnalysisEligibility | None = None
    row_count: int = 0
    rows_with_ev: int = 0
    exact_reach_mass: float = 0.0

    def accept(self, row: AnalysisRow, metadata: dict[str, Any], line: int) -> None:
        descriptors = tuple(action.descriptor for action in row.actions)
        if self.context is None:
            self._remember_first(row, metadata, descriptors)
        else:
            self._check_consistency(row, metadata, descriptors, line)
        if row.reach_usable:
            if row.reach_weight > 1 + 1e-9:
                raise AnalysisImportError("exact joint reach mass exceeds one for this context", line)
            self.exact_reach_mass = math.fsum((self.exact_reach_mass, row.reach_weight))
            if self.exact_reach_mass > 1 + 1e-9:
                raise AnalysisImportError("exact joint reach mass exceeds one for this context", line)
        self.row_count += 1
        if self.row_count > MAX_ANALYSIS_ROWS:
            raise AnalysisImportError("document exceeds the 100,000 row limit", line)
        self.rows_with_ev += int(row.actions[0].conditional_ev is not None)

    def _remember_first(self, row: AnalysisRow, metadata: dict[str, Any], descriptors: tuple[str, ...]) -> None:
        self.context = metadata["context"]
        self.descriptors = descriptors
        self.hand_mapping = row.hand_mapping
        self.hand_card_count = metadata["hand_card_count"]
        self.context_status = metadata["context_identity_status"]
        self.context_verified = metadata["context_artifacts_verified"]
        self.hand_mapping_sha = metadata["hand_mapping_sha256"]
        self.context_manifest_sha = metadata["context_artifact_manifest_sha256"]
        self.weight_provenance_sha = metadata["weight_provenance_sha256"]
        self.ev_provenance_sha = metadata["ev_provenance_sha256"]
        self.ev_status = row.conditional_ev_status
        self.ev_source_verified = row.ev_source_digest_verified
        self.weight_kind = metadata["weight_kind"]
        self.weight_semantics = metadata["weight_semantics_status"]
        self.source_sha = metadata["source_sha256"]
        self.ev_units = row.conditional_ev_units
        self.eligibility = metadata["producer_eligibility"]

    def _check_consistency(
        self, row: AnalysisRow, metadata: dict[str, Any], descriptors: tuple[str, ...], line: int
    ) -> None:
        checks = (
            (metadata["context"] == self.context, "decision context"),
            (descriptors == self.descriptors, "ordered action descriptors"),
            (row.hand_mapping == self.hand_mapping, "hand mapping"),
            (metadata["hand_card_count"] == self.hand_card_count, "hand card count"),
            (metadata["hand_mapping_sha256"] == self.hand_mapping_sha, "hand mapping identity"),
            (metadata["context_artifact_manifest_sha256"] == self.context_manifest_sha, "context artifact manifest"),
            (metadata["weight_provenance_sha256"] == self.weight_provenance_sha, "weight provenance"),
            (metadata["context_identity_status"] == self.context_status, "context identity status"),
            (metadata["context_artifacts_verified"] == self.context_verified, "context artifact identity"),
            (metadata["weight_kind"] == self.weight_kind, "weight kind"),
            (metadata["weight_semantics_status"] == self.weight_semantics, "weight semantics"),
            (metadata["source_sha256"] == self.source_sha, "source identity"),
            (metadata["producer_eligibility"] == self.eligibility, "scoring eligibility"),
        )
        for matches, label in checks:
            if not matches:
                raise AnalysisImportError(f"mixed {label} in a single-context stream", line)
        if row.conditional_ev_units is not None:
            if self.ev_units is not None and row.conditional_ev_units != self.ev_units:
                raise AnalysisImportError("mixed conditional-EV units in a single-context stream", line)
            if self.ev_provenance_sha is not None and metadata["ev_provenance_sha256"] != self.ev_provenance_sha:
                raise AnalysisImportError("mixed conditional EV provenance in a single-context stream", line)
            if self.ev_status is not None and row.conditional_ev_status != self.ev_status:
                raise AnalysisImportError("mixed conditional EV binding status in a single-context stream", line)
            if self.ev_source_verified is not None and row.ev_source_digest_verified != self.ev_source_verified:
                raise AnalysisImportError("mixed EV source digest status in a single-context stream", line)
            self.ev_status = row.conditional_ev_status
            self.ev_source_verified = row.ev_source_digest_verified
            self.ev_units = row.conditional_ev_units
            self.ev_provenance_sha = metadata["ev_provenance_sha256"]


@contextmanager
def _hand_id_index() -> Iterator[sqlite3.Connection]:
    """Keep exact duplicate detection on disk with a bounded SQLite page cache."""
    try:
        with (
            tempfile.TemporaryDirectory(prefix="analysis-hand-index-") as directory,
            closing(sqlite3.connect(str(Path(directory) / "hands.sqlite"))) as index,
        ):
            # The index is private, disposable and never reused after validation.
            index.execute("PRAGMA journal_mode=OFF")
            index.execute("PRAGMA synchronous=OFF")
            index.execute("PRAGMA cache_size=-2048")
            index.execute("PRAGMA mmap_size=0")
            index.execute("CREATE TABLE hands (id TEXT PRIMARY KEY) WITHOUT ROWID")
            yield index
    except sqlite3.Error as error:
        raise AnalysisImportError(f"cannot validate hand identities: {error}") from error


def _record_hand_id(index: sqlite3.Connection, hand_id: str, line: int) -> None:
    try:
        index.execute("INSERT INTO hands VALUES (?)", (hand_id,))
    except sqlite3.IntegrityError as error:
        raise AnalysisImportError("duplicate hand ID makes the mapping ambiguous", line) from error


def _validate_analysis_snapshot(
    snapshot: _AnalysisSnapshot, cancelled: Callable[[], bool] | None = None
) -> _InspectionState:
    state = _InspectionState()
    with _hand_id_index() as index:
        for line, raw in enumerate(snapshot.lines(), start=1):
            if cancelled is not None and line % 100 == 1 and cancelled():
                raise InterruptedError("strategy analysis import cancelled")
            row, metadata = _parse_analysis_line(raw, line, state.row_count)
            state.accept(row, metadata, line)
            _record_hand_id(index, row.hand_id, line)
    return state


def _parse_analysis_line(raw: bytes, line: int, expected_ordinal: int) -> tuple[AnalysisRow, dict[str, Any]]:
    if len(raw) > MAX_ROW_BYTES:
        raise AnalysisImportError("row exceeds the 1 MiB limit", line)
    if not raw.strip():
        raise AnalysisImportError("blank lines are not allowed", line)
    try:
        return _parse_row(_strict_json_loads(raw.decode("utf-8")), line, expected_ordinal)
    except (UnicodeError, json.JSONDecodeError, ValueError) as error:
        if isinstance(error, AnalysisImportError):
            raise
        raise AnalysisImportError(f"invalid UTF-8 JSON: {error}", line) from error


def is_analysis_jsonl(path: str | Path) -> bool:
    """Recognize a bounded first analysis row independently of the filename."""
    try:
        with Path(path).open("rb") as source:
            raw = source.readline(MAX_ROW_BYTES + 1)
        if len(raw) > MAX_ROW_BYTES:
            return False
        record = _strict_json_loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeError):
        return False
    return isinstance(record, dict) and record.get("schema") == ANALYSIS_SCHEMA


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
    _validate_row_hashes(item, context, line_number)
    ordinal = _parse_ordinal(item, expected_ordinal, line_number)
    hand_mapping, hand_card_count, hand_id = _parse_hand_identity(item, context, line_number)
    weight_kind, weight_semantics, context_status, context_verified, reach_weight = _parse_weight(item, line_number)
    actions, ev_units, ev_available = _parse_actions(item, context, line_number)
    eligibility = _parse_eligibility(item, line_number)
    row = AnalysisRow(
        ordinal=ordinal,
        hand_mapping=hand_mapping,
        hand_id=hand_id.lower(),
        reach_weight=reach_weight,
        actions=tuple(actions),
        conditional_ev_units=ev_units,
        reach_usable=(
            weight_semantics == "exact_traversal_for_supplied_game_and_context_artifacts_verified"
            and weight_kind == "realization_reach"
            and context_verified
        ),
        ev_diagnostic_only=ev_available,
        conditional_ev_status=item["conditional_action_ev_status"] if ev_available else None,
        ev_source_digest_verified=item["ev_source_digest_verified"] if ev_available else None,
    )
    return row, {
        "context": context,
        "hand_card_count": hand_card_count,
        "context_identity_status": context_status,
        "context_artifacts_verified": context_verified,
        "weight_kind": weight_kind,
        "weight_semantics_status": weight_semantics,
        "source_sha256": item["source_sha256"],
        "hand_mapping_sha256": item["hand_mapping_sha256"],
        "context_artifact_manifest_sha256": item.get("context_artifact_manifest_sha256"),
        "weight_provenance_sha256": item["weight_provenance_sha256"],
        "ev_provenance_sha256": item.get("conditional_action_ev_provenance_sha256") if ev_available else None,
        "producer_eligibility": eligibility,
    }


def _parse_eligibility(item: dict[str, Any], line: int) -> AnalysisEligibility | None:
    value = item.get("eligibility")
    if value is None:
        return None
    return _parse_eligibility_record(value, line)


def _parse_eligibility_record(value: Any, line: int) -> AnalysisEligibility:
    if not isinstance(value, dict) or value.get("schema") != "pe-strategy-analysis-eligibility/v1":
        raise AnalysisImportError("unsupported or malformed scoring eligibility", line)
    capability_names = ("display", "weighted_aggregation", "economic_grading", "full_tree_navigation")
    if any(not isinstance(value.get(name), bool) for name in capability_names):
        raise AnalysisImportError("scoring eligibility capabilities must be booleans", line)
    reasons = _parse_eligibility_refusal_reasons(value.get("refusal_reasons"), line)
    return AnalysisEligibility(
        display=value["display"],
        weighted_aggregation=value["weighted_aggregation"],
        economic_grading=value["economic_grading"],
        full_tree_navigation=value["full_tree_navigation"],
        refusal_reasons=reasons,
    )


def _parse_eligibility_refusal_reasons(value: Any, line: int) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise AnalysisImportError("scoring eligibility refusal reasons are invalid", line)
    if any(not isinstance(reason, str) or not reason.strip() for reason in value):
        raise AnalysisImportError("scoring eligibility refusal reasons are invalid", line)
    if len(set(value)) != len(value):
        raise AnalysisImportError("scoring eligibility refusal reasons are invalid", line)
    return tuple(value)


def _validate_row_hashes(item: dict[str, Any], context: dict[str, Any], line: int) -> None:
    for name in ("source_sha256", "hand_mapping_sha256", "weight_provenance_sha256"):
        _require_hash(item.get(name), name, line)
    if item.get("decision_context_hash") not in (None, context["decision_context_hash"]):
        raise AnalysisImportError("row and nested decision-context hashes disagree", line)


def _parse_ordinal(item: dict[str, Any], expected: int, line: int) -> int:
    ordinal = _integer(item.get("ordinal"), "ordinal", line, minimum=0)
    if ordinal != expected:
        raise AnalysisImportError(f"expected sequential ordinal {expected}, got {ordinal}", line)
    return ordinal


def _parse_hand_identity(item: dict[str, Any], context: dict[str, Any], line: int) -> tuple[str, int | None, str]:
    mapping = item.get("hand_mapping")
    if mapping not in ("concrete_mask", "abstraction_key"):
        raise AnalysisImportError("unsupported hand mapping", line)
    card_count = _hand_card_count(item, mapping, line)
    hand_id = item.get("hand_id")
    if not isinstance(hand_id, str) or not _MASK.fullmatch(hand_id):
        raise AnalysisImportError("hand_id must be a 64-bit hexadecimal identifier", line)
    _validate_concrete_hand(int(hand_id, 16), card_count, context, mapping, line)
    return mapping, card_count, hand_id


def _hand_card_count(item: dict[str, Any], mapping: str, line: int) -> int | None:
    if mapping == "concrete_mask":
        return _integer(item.get("hand_card_count"), "hand_card_count", line, 2, 6)
    if "hand_card_count" in item:
        raise AnalysisImportError("abstraction keys cannot claim a concrete card count", line)
    return None


def _validate_concrete_hand(
    mask: int, card_count: int | None, context: dict[str, Any], mapping: str, line: int
) -> None:
    if mapping != "concrete_mask":
        return
    board_mask = int(context["board_mask"], 16)
    deck_count = context["deck_card_count"]
    if mask.bit_count() != card_count:
        raise AnalysisImportError("concrete hand mask has the wrong number of cards", line)
    if mask & board_mask:
        raise AnalysisImportError("concrete hand mask overlaps the board", line)
    if (mask | board_mask) >> deck_count:
        raise AnalysisImportError("concrete hand mask exceeds the declared deck", line)


def _parse_weight(item: dict[str, Any], line: int) -> tuple[str, str, str, bool, float]:
    weight_kind = item.get("weight_kind")
    semantics = item.get("weight_semantics_status")
    context_status = item.get("context_identity_status")
    if not isinstance(weight_kind, str) or weight_kind not in _WEIGHT_KINDS:
        raise AnalysisImportError("unknown reach-weight semantics", line)
    if not isinstance(semantics, str) or semantics not in _WEIGHT_SEMANTICS:
        raise AnalysisImportError("unknown reach-weight verification status", line)
    verified = context_status == "component_artifacts_verified"
    if context_status not in ("component_artifacts_verified", "complete_references_unverified"):
        raise AnalysisImportError("unknown context identity status", line)
    _validate_weight_manifest(item, verified, line)
    _validate_weight_semantics(weight_kind, semantics, verified, line)
    reach_weight = _finite_number(item.get("reach_weight"), "reach_weight", line)
    if reach_weight < 0:
        raise AnalysisImportError("reach_weight cannot be negative", line)
    return weight_kind, semantics, context_status, verified, reach_weight


def _validate_weight_manifest(item: dict[str, Any], verified: bool, line: int) -> None:
    manifest = item.get("context_artifact_manifest_sha256")
    if verified:
        _require_hash(manifest, "context_artifact_manifest_sha256", line)
    elif manifest is not None:
        raise AnalysisImportError("unverified context cannot include a verified manifest digest", line)


def _validate_weight_semantics(weight_kind: str, semantics: str, verified: bool, line: int) -> None:
    exact = "exact_traversal_for_supplied_game_and_context_artifacts_verified"
    synthetic = "synthetic_unverified_fallback"
    if semantics == exact and (not verified or weight_kind != "realization_reach"):
        raise AnalysisImportError("exact reach requires verified context artifacts and realization weights", line)
    if weight_kind == "unit_fallback_unverified" and semantics != synthetic:
        raise AnalysisImportError("unit fallback must be labeled synthetic and unverified", line)
    if semantics == synthetic and weight_kind != "unit_fallback_unverified":
        raise AnalysisImportError("synthetic fallback label requires unit-fallback weights", line)


def _parse_actions(
    item: dict[str, Any], context: dict[str, Any], line: int
) -> tuple[list[AnalysisAction], str | None, bool]:
    action_rows = item.get("action_probabilities")
    if not isinstance(action_rows, list) or len(action_rows) != context["legal_action_count"]:
        raise AnalysisImportError("action probability count disagrees with legal actions", line)
    ev_available, ev_units = _parse_ev_declaration(item, line)
    actions = [_parse_action(row, ev_available, line) for row in action_rows]
    if len({_action_identity(action.descriptor) for action in actions}) != len(actions):
        raise AnalysisImportError("action descriptors must be semantically unique", line)
    if not math.isclose(
        sum(action.probability for action in actions), 1.0, rel_tol=0.0, abs_tol=_NATIVE_PROBABILITY_SUM_TOLERANCE
    ):
        raise AnalysisImportError("action probabilities do not sum to one", line)
    return actions, ev_units, ev_available


def _action_identity(descriptor: str) -> tuple[str, Decimal | None, str, str]:
    """Compare validated descriptors by exact size while retaining action and reopening semantics."""
    match = _SIZED_ACTION.fullmatch(descriptor)
    if match is None:
        return descriptor, None, "", ""
    parts = descriptor.split(":")
    amount = match.group(1) or match.group(2)
    unit = parts[1][len(amount) :]
    value = Decimal(amount)
    if unit == "%pot":
        # Match the producer's exact decimal normalization without rounding
        # long values through the current Decimal context.
        digits = value.as_tuple()
        value = Decimal((digits.sign, digits.digits, int(digits.exponent) - 2))
        unit = "pot"
    return parts[0], value, "chips" if unit == "chip" else unit, parts[2] if len(parts) > 2 else ""


def _parse_ev_declaration(item: dict[str, Any], line: int) -> tuple[bool, str | None]:
    available = item.get("conditional_action_ev_available")
    status = item.get("conditional_action_ev_status")
    if not isinstance(available, bool):
        raise AnalysisImportError("conditional_action_ev_available must be boolean", line)
    if not available:
        if status != "not_provided_for_row":
            raise AnalysisImportError("missing conditional EV must be labeled explicitly", line)
        return False, None
    if status not in ("bound_to_source_context_and_actions", "bound_to_solution_context_and_actions"):
        raise AnalysisImportError("conditional EV evidence is not explicitly bound to this context", line)
    _require_hash(item.get("conditional_action_ev_provenance_sha256"), "conditional_action_ev_provenance_sha256", line)
    units = item.get("conditional_action_ev_units")
    if not isinstance(units, str) or not units.strip():
        raise AnalysisImportError("conditional EV units are missing", line)
    if not isinstance(item.get("ev_source_digest_verified"), bool):
        raise AnalysisImportError("EV source digest status must be explicit", line)
    return True, units


def _parse_action(item: Any, ev_available: bool, line: int) -> AnalysisAction:
    if not isinstance(item, dict):
        raise AnalysisImportError("action entry must be an object", line)
    descriptor = item.get("action")
    if not isinstance(descriptor, str) or not _valid_action_descriptor(descriptor):
        raise AnalysisImportError("action descriptor is malformed or has an invalid size", line)
    probability = _finite_number(item.get("probability"), "action probability", line)
    if probability < 0 or probability > 1:
        raise AnalysisImportError("action probability must be between zero and one", line)
    conditional_ev, standard_error = _parse_action_ev(item, ev_available, line)
    return AnalysisAction(descriptor, probability, conditional_ev, standard_error)


def _parse_action_ev(item: dict[str, Any], available: bool, line: int) -> tuple[float | None, float | None]:
    if not available:
        if "conditional_action_ev" in item or "standard_error" in item:
            raise AnalysisImportError("row contains unannounced EV evidence", line)
        return None, None
    ev = _finite_number(item.get("conditional_action_ev"), "conditional action EV", line)
    if "standard_error" not in item:
        return ev, None
    error = _finite_number(item["standard_error"], "EV standard error", line)
    if error < 0:
        raise AnalysisImportError("EV standard error cannot be negative", line)
    return ev, error


def _validate_context(context: dict[str, Any], line: int) -> None:
    _require_hash(context.get("decision_context_hash"), "decision_context_hash", line)
    _validate_context_dimensions(context, line)
    _validate_board(context, line)
    _validate_context_hashes(context, line)


def _validate_context_dimensions(context: dict[str, Any], line: int) -> None:
    fields = (
        "game_id",
        "variant_id",
        "deck_card_count",
        "street_id",
        "acting_seat",
        "seat_count",
        "board_card_count",
        "legal_action_count",
    )
    for key in fields:
        _integer(context.get(key), key, line, minimum=0, maximum=_NATIVE_UINT32_MAX)
    deck_count = context["deck_card_count"]
    seat_count = context["seat_count"]
    if context["game_id"] == 0:
        raise AnalysisImportError("game_id must be nonzero", line)
    # The native context contract permits a one-card deck. Concrete hands
    # still have to fit in the deck and cannot overlap the board.
    if not 1 <= deck_count <= _NATIVE_MAX_DECK_CARDS or not 2 <= seat_count <= _NATIVE_MAX_SEATS:
        raise AnalysisImportError("unsupported deck or seat count", line)
    if context["acting_seat"] >= seat_count or not 1 <= context["legal_action_count"] <= _NATIVE_MAX_ACTIONS:
        raise AnalysisImportError("acting seat or legal action count is invalid", line)
    if context["board_card_count"] > _NATIVE_MAX_BOARD_CARDS:
        raise AnalysisImportError("board card count exceeds the producer limit", line)
    if context["board_card_count"] > deck_count:
        raise AnalysisImportError("board card count exceeds the deck", line)


def _validate_board(context: dict[str, Any], line: int) -> None:
    board_mask = context.get("board_mask")
    if not isinstance(board_mask, str) or not _MASK.fullmatch(board_mask):
        raise AnalysisImportError("board_mask must be a 64-bit hexadecimal mask", line)
    board = int(board_mask, 16)
    if board.bit_count() != context["board_card_count"] or board >> context["deck_card_count"]:
        raise AnalysisImportError("board mask does not match the declared board and deck", line)


def _validate_context_hashes(context: dict[str, Any], line: int) -> None:
    hashes = context.get("hashes")
    if not isinstance(hashes, dict):
        raise AnalysisImportError("context hashes are missing", line)
    for key in _CONTEXT_HASHES:
        _require_hash(hashes.get(key), f"context hashes.{key}", line)


def _require_hash(value: Any, label: str, line: int) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise AnalysisImportError(
            f"{label} must be a lowercase SHA-256 digest, optionally prefixed with 'sha256:'",
            line,
        )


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
    if len(value) >= 64:  # Native descriptor storage includes the terminating NUL.
        return False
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
