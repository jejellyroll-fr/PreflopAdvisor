"""Read-only inspection of poker-eval's incomplete preflop EV context."""

from __future__ import annotations

# JSON contract violations are reported as ValueError.
# ruff: noqa: TRY004
import hashlib
import json
import math
import re
import tempfile
import threading
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

SCHEMA = "pe-preflop-action-ev/v1"
MAX_BYTES = 64 * 1024 * 1024
MAX_LINE = 1024 * 1024
MAX_ROWS = 100_000
PREVIEW_ROWS = 100


@dataclass(frozen=True)
class PreflopEVDiagnostics:
    sha256: str
    manifest: dict[str, Any]
    summary: dict[str, Any]
    row_count: int
    rows_with_ev: int
    preview: tuple[dict[str, Any], ...]
    _snapshot: _DecisionSnapshot | None = field(default=None, repr=False, compare=False)

    def read_page(self, start: int, limit: int = PREVIEW_ROWS) -> tuple[dict[str, Any], ...]:
        """Read validated decisions from the original artifact snapshot."""
        if not 0 <= start <= self.row_count or not 1 <= limit <= PREVIEW_ROWS:
            raise ValueError("Invalid preflop EV page")
        if self._snapshot is None:
            raise ValueError("Preflop EV snapshot is unavailable")
        return self._snapshot.read_page(start, limit)


class _DecisionSnapshot:
    """Disk-backed decision rows with bounded page reads and independent cursors."""

    def __init__(self, source: BinaryIO, offsets: list[int]):
        self._source = source
        self._offsets = offsets
        self._lock = threading.Lock()
        self._close = weakref.finalize(self, source.close)

    def read_page(self, start: int, limit: int) -> tuple[dict[str, Any], ...]:
        rows = []
        for offset in self._offsets[start : start + limit]:
            with self._lock:
                self._source.seek(offset)
                raw = self._source.readline(MAX_LINE + 1)
            rows.append(_decode(raw))
        return tuple(rows)


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> Any:
    raise ValueError(f"Invalid JSON number {value}")


def _decode(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def is_preflop_ev(path: str | Path) -> bool:
    """Identify the format without loading the report."""
    with Path(path).open("rb") as source:
        raw = source.readline(MAX_LINE + 1)
    if len(raw) > MAX_LINE:
        return False
    try:
        first = _decode(raw)
    except (ValueError, UnicodeError):
        return False
    return first.get("record") == "manifest" and first.get("schema") == SCHEMA


def _number(value: Any, name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Invalid {name}")
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError(f"Invalid {name}") from error
    if not math.isfinite(number) or (minimum is not None and number < minimum):
        raise ValueError(f"Invalid {name}")
    return number


def _manifest(record: dict[str, Any]) -> None:
    expected = {
        "schema": SCHEMA,
        "source_kind": "in-memory-pe-preflop-solve",
        "context_identity_kind": "game_fingerprint",
        "units": "big_blinds",
        "policy": "average_strategy",
        "ev_kind": "empirical conditional action value",
    }
    if any(record.get(key) != value for key, value in expected.items()) or not _diagnostic_only(record):
        raise ValueError("Unsupported preflop EV manifest or capability declaration")
    if (
        type(record.get("players")) is not int
        or record["players"] < 2
        or not isinstance(record.get("game"), str)
        or not re.fullmatch(r"0x[0-9a-fA-F]{16}", str(record.get("context_identity", "")))
        or record.get("scope") not in ("strategy-report", "complete-board-query")
        or type(record.get("solver_infosets")) is not int
        or record["solver_infosets"] < 0
        or type(record.get("report_row_limit")) is not int
        or record["report_row_limit"] < 0
    ):
        raise ValueError("Unsupported preflop EV manifest or capability declaration")


def _diagnostic_only(record: dict[str, Any]) -> bool:
    return record.get("trainer_compatible") is False and record.get("context_identity_complete") is False


def _decision_subject(record: dict[str, Any], players: int) -> None:
    if (
        not re.fullmatch(r"0x[0-9a-fA-F]{16}", str(record.get("infoset_key", "")))
        or not isinstance(record.get("hand"), str)
        or not record["hand"]
        or type(record.get("actor")) is not int
        or not 0 <= record["actor"] < players
    ):
        raise ValueError("Invalid preflop EV decision identity")


def _decision_identity(record: dict[str, Any], players: int) -> None:
    _decision_subject(record, players)
    if (
        (record.get("board") is not None and not isinstance(record["board"], str))
        or type(record.get("tree_node_index")) is not int
        or record.get("context_identity") is not None
        or record.get("status") not in ("estimated", "unavailable")
    ):
        raise ValueError("Invalid preflop EV decision identity")
    _number(record.get("pot_bb"), "pot_bb", minimum=0)
    _number(record.get("to_call_bb"), "to_call_bb", minimum=0)


def _action_evidence(action: Any, descriptors: set[str], estimated: bool) -> float:
    if not isinstance(action, dict):
        raise ValueError("Invalid preflop EV action")
    descriptor = action.get("descriptor")
    if not isinstance(descriptor, str) or not descriptor or descriptor in descriptors:
        raise ValueError("Duplicate or missing action descriptor")
    descriptors.add(descriptor)
    probability = _number(action.get("probability"), "probability", minimum=0)
    if probability > 1:
        raise ValueError("Invalid probability")
    _ev_samples(action, estimated)
    return probability


def _ev_samples(action: dict[str, Any], estimated: bool) -> None:
    samples = action.get("samples")
    if type(samples) is not int or samples < (1 if estimated else 0):
        raise ValueError("Invalid EV sample count")
    if estimated:
        _number(action.get("ev_bb"), "ev_bb")
        _number(action.get("standard_error_bb"), "standard_error_bb", minimum=0)
    elif action.get("ev_bb") is not None or action.get("standard_error_bb") is not None or samples != 0:
        raise ValueError("Unavailable EV has inconsistent evidence")


def _decision(record: dict[str, Any], players: int) -> bool:
    _decision_identity(record, players)
    actions = record.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 64:
        raise ValueError("Invalid preflop EV actions")
    descriptors: set[str] = set()
    estimated = bool(record["status"] == "estimated")
    probabilities = [_action_evidence(action, descriptors, estimated) for action in actions]
    if abs(math.fsum(probabilities) - 1) > 1e-6:
        raise ValueError("Incomplete action probabilities")
    return estimated


def _summary(record: dict[str, Any], count: int, manifest: dict[str, Any]) -> None:
    if type(record.get("emitted_rows")) is not int or record["emitted_rows"] != count:
        raise ValueError("Preflop EV summary count differs")
    if type(record.get("scope_complete")) is not bool:
        raise ValueError("Invalid preflop EV coverage status")
    if count > manifest["solver_infosets"]:
        raise ValueError("Preflop EV rows exceed solver infosets")
    if manifest["scope"] == "strategy-report":
        limit = manifest["report_row_limit"]
        if limit and count > limit:
            raise ValueError("Preflop EV rows exceed report limit")
        if record["scope_complete"] and count != manifest["solver_infosets"]:
            raise ValueError("Complete preflop EV report omits solver infosets")


def _decision_key(record: dict[str, Any], seen: set[str]) -> None:
    key = record["infoset_key"].lower()
    if key in seen or len(seen) >= MAX_ROWS:
        raise ValueError("Duplicate infoset or too many preflop EV rows")
    seen.add(key)


@dataclass
class _InspectionState:
    manifest: dict[str, Any] | None = None
    summary: dict[str, Any] | None = None
    preview: list[dict[str, Any]] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    count: int = 0
    with_ev: int = 0

    def consume(self, record: dict[str, Any]) -> None:
        kind = record.get("record")
        if self.manifest is None:
            if kind != "manifest":
                raise ValueError("Missing preflop EV manifest")
            _manifest(record)
            self.manifest = record
            return
        if self.summary is not None:
            raise ValueError("Records after preflop EV summary")
        if kind == "decision":
            self._add_decision(record)
        elif kind == "summary":
            _summary(record, self.count, self.manifest)
            self.summary = record
        else:
            raise ValueError("Unexpected preflop EV record")

    def _add_decision(self, record: dict[str, Any]) -> None:
        if self.manifest is None:
            raise ValueError("Missing preflop EV manifest")
        self.with_ev += _decision(record, self.manifest["players"])
        _decision_key(record, self.seen)
        self.count += 1
        if len(self.preview) < PREVIEW_ROWS:
            self.preview.append(record)


def _records(path: str | Path, cancelled: Callable[[], bool]) -> Iterator[bytes]:
    total = 0
    with Path(path).open("rb") as source:
        while raw := source.readline(MAX_LINE + 1):
            if cancelled():
                raise InterruptedError("Preflop EV inspection cancelled")
            total += len(raw)
            if len(raw) > MAX_LINE or total > MAX_BYTES:
                raise ValueError("Preflop EV report exceeds size limits")
            yield raw


def _consume_records(
    path: str | Path, cancelled: Callable[[], bool], source: BinaryIO | None
) -> tuple[_InspectionState, str, list[int]]:
    digest = hashlib.sha256()
    state = _InspectionState()
    offsets: list[int] = []
    for raw in _records(path, cancelled):
        digest.update(raw)
        record = _decode(raw)
        state.consume(record)
        if source is not None and record.get("record") == "decision":
            offsets.append(source.tell())
            source.write(raw if raw.endswith(b"\n") else raw + b"\n")
    return state, digest.hexdigest(), offsets


def inspect_preflop_ev(
    path: str | Path, *, cancelled: Callable[[], bool] = lambda: False, snapshot: bool = True
) -> PreflopEVDiagnostics:
    """Validate the stream and retain a disk snapshot for diagnostic paging."""
    # Ownership transfers to the report after validation succeeds.
    source = tempfile.TemporaryFile(mode="w+b") if snapshot else None  # noqa: SIM115
    try:
        state, digest, offsets = _consume_records(path, cancelled, source)
        if cancelled():
            raise InterruptedError("Preflop EV inspection cancelled")
        if state.manifest is None or state.summary is None:
            raise ValueError("Incomplete preflop EV report")
        if source is not None:
            source.flush()
    except BaseException:
        if source is not None:
            source.close()
        raise
    return PreflopEVDiagnostics(
        digest,
        state.manifest,
        state.summary,
        state.count,
        state.with_ev,
        tuple(state.preview),
        _DecisionSnapshot(source, offsets) if source is not None else None,
    )
