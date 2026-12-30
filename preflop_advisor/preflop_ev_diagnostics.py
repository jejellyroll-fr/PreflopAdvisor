"""Read-only inspection of poker-eval's incomplete preflop EV context."""

from __future__ import annotations

# JSON contract violations are reported as ValueError.
# ruff: noqa: TRY004
import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    if (
        record.get("schema") != SCHEMA
        or record.get("source_kind") != "in-memory-pe-preflop-solve"
        or record.get("trainer_compatible") is not False
        or record.get("context_identity_complete") is not False
        or record.get("context_identity_kind") != "game_fingerprint"
        or record.get("units") != "big_blinds"
        or record.get("policy") != "average_strategy"
        or record.get("ev_kind") != "empirical conditional action value"
        or type(record.get("players")) is not int
        or record["players"] < 2
        or not isinstance(record.get("game"), str)
        or not re.fullmatch(r"0x[0-9a-fA-F]{16}", str(record.get("context_identity", "")))
    ):
        raise ValueError("Unsupported preflop EV manifest or capability declaration")


def _decision(record: dict[str, Any], players: int) -> bool:
    if (
        not re.fullmatch(r"0x[0-9a-fA-F]{16}", str(record.get("infoset_key", "")))
        or not isinstance(record.get("hand"), str)
        or not record["hand"]
        or type(record.get("actor")) is not int
        or not 0 <= record["actor"] < players
        or (record.get("board") is not None and not isinstance(record["board"], str))
        or type(record.get("tree_node_index")) is not int
        or record.get("context_identity") is not None
        or record.get("status") not in ("estimated", "unavailable")
    ):
        raise ValueError("Invalid preflop EV decision identity")
    _number(record.get("pot_bb"), "pot_bb", minimum=0)
    _number(record.get("to_call_bb"), "to_call_bb", minimum=0)
    actions = record.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 64:
        raise ValueError("Invalid preflop EV actions")
    descriptors: set[str] = set()
    probabilities = []
    estimated = bool(record["status"] == "estimated")
    for action in actions:
        if not isinstance(action, dict):
            raise ValueError("Invalid preflop EV action")
        descriptor = action.get("descriptor")
        if not isinstance(descriptor, str) or not descriptor or descriptor in descriptors:
            raise ValueError("Duplicate or missing action descriptor")
        descriptors.add(descriptor)
        probability = _number(action.get("probability"), "probability", minimum=0)
        if probability > 1:
            raise ValueError("Invalid probability")
        probabilities.append(probability)
        samples = action.get("samples")
        if type(samples) is not int or samples < (1 if estimated else 0):
            raise ValueError("Invalid EV sample count")
        if estimated:
            _number(action.get("ev_bb"), "ev_bb")
            _number(action.get("standard_error_bb"), "standard_error_bb", minimum=0)
        elif action.get("ev_bb") is not None or action.get("standard_error_bb") is not None or samples != 0:
            raise ValueError("Unavailable EV has inconsistent evidence")
    if abs(math.fsum(probabilities) - 1) > 1e-6:
        raise ValueError("Incomplete action probabilities")
    return estimated


def inspect_preflop_ev(path: str | Path, *, cancelled: Callable[[], bool] = lambda: False) -> PreflopEVDiagnostics:
    """Validate the stream and retain a bounded preview. No economic grade is possible."""
    digest = hashlib.sha256()
    manifest = summary = None
    preview: list[dict[str, Any]] = []
    seen: set[str] = set()
    total = count = with_ev = 0
    with Path(path).open("rb") as source:
        while raw := source.readline(MAX_LINE + 1):
            if cancelled():
                raise InterruptedError("Preflop EV inspection cancelled")
            total += len(raw)
            if len(raw) > MAX_LINE or total > MAX_BYTES:
                raise ValueError("Preflop EV report exceeds size limits")
            digest.update(raw)
            record = _decode(raw)
            kind = record.get("record")
            if manifest is None:
                if kind != "manifest":
                    raise ValueError("Missing preflop EV manifest")
                _manifest(record)
                manifest = record
            elif summary is not None:
                raise ValueError("Records after preflop EV summary")
            elif kind == "decision":
                with_ev += _decision(record, manifest["players"])
                key = record["infoset_key"].lower()
                if key in seen or count >= MAX_ROWS:
                    raise ValueError("Duplicate infoset or too many preflop EV rows")
                seen.add(key)
                count += 1
                if len(preview) < PREVIEW_ROWS:
                    preview.append(record)
            elif kind == "summary":
                if type(record.get("emitted_rows")) is not int or record["emitted_rows"] != count:
                    raise ValueError("Preflop EV summary count differs")
                if type(record.get("scope_complete")) is not bool:
                    raise ValueError("Invalid preflop EV coverage status")
                summary = record
            else:
                raise ValueError("Unexpected preflop EV record")
    if cancelled():
        raise InterruptedError("Preflop EV inspection cancelled")
    if manifest is None or summary is None:
        raise ValueError("Incomplete preflop EV report")
    return PreflopEVDiagnostics(digest.hexdigest(), manifest, summary, count, with_ev, tuple(preview))
