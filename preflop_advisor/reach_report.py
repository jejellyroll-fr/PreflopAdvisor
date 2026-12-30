"""Read the descriptive poker-eval reach report without inferring missing decisions."""

from __future__ import annotations

# JSON field type errors are reported as invalid documents.
# ruff: noqa: TRY004
import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = "pe-reach-report/v1"
SELECTION_SCHEMA = "preflop-reach-selection/v1"
MAX_BYTES = 128 * 1024 * 1024
STREET_CARDS = {"flop": 3, "turn": 4, "river": 5}


@dataclass(frozen=True)
class ReachReport:
    path: Path
    sha256: str
    document: dict[str, Any]
    rows: tuple[dict[str, Any], ...]

    def unchanged(self) -> bool:
        try:
            digest = hashlib.sha256()
            with self.path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest() == self.sha256
        except OSError:
            return False

    def selection(self, indices: list[int]) -> dict[str, Any]:
        """Preserve producer assumptions and original identities in a local selection."""
        return {
            "schema": SELECTION_SCHEMA,
            "source_sha256": self.sha256,
            "source_schema": SCHEMA,
            "assumptions": {k: v for k, v in self.document.items() if k != "rows"},
            "rows": [self.rows[i] for i in dict.fromkeys(indices)],
            "certified": False,
        }


def _number(value: Any, label: str, *, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number) or number < 0 or (maximum is not None and number > maximum):
        raise ValueError(f"{label} is outside its allowed range")
    return number


def _cards(value: Any) -> list[int]:
    if not isinstance(value, list) or any(type(c) is not int or not 0 <= c < 52 for c in value):
        raise ValueError("invalid board cards")
    if len(set(value)) != len(value):
        raise ValueError("duplicate board card")
    return value


def _identity(value: Any) -> tuple[Any, ...]:
    if not isinstance(value, dict):
        raise ValueError("missing decision identity")
    for key in ("tree", "tree_family", "game", "generation", "utility", "averaging"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise ValueError(f"missing identity {key}")
    actor, street = value.get("actor"), value.get("street")
    if type(actor) is not int or actor not in (0, 1) or street not in STREET_CARDS:
        raise ValueError("invalid actor or street")
    board = _cards(value.get("board"))
    if len(board) != STREET_CARDS[street]:
        raise ValueError("board does not match street")
    prefix = value.get("prefix")
    if not isinstance(prefix, list) or any(
        not isinstance(p, list)
        or len(p) != 2
        or type(p[0]) is not int
        or p[0] not in (0, 1)
        or not isinstance(p[1], str)
        or not p[1]
        for p in prefix
    ):
        raise ValueError("invalid ordered action prefix")
    actions = value.get("actions")
    if not isinstance(actions, list) or not actions or any(not isinstance(a, str) or not a for a in actions):
        raise ValueError("invalid action IDs")
    if len(set(actions)) != len(actions):
        raise ValueError("duplicate action IDs")
    return (
        value["game"],
        value["tree_family"],
        tuple(tuple(p) for p in prefix),
        actor,
        street,
        tuple(actions),
        value["utility"],
        value["averaging"],
    )


def _target_parent(key: Any, board: list[int], mode: str) -> list[int] | None:
    """Validate target identity consistently for completed and coverage records."""
    if mode == "next_card":
        if type(key) is not int or len(board) not in (4, 5) or key != board[-1]:
            raise ValueError("next card does not match ordered board")
        return board[:-1]
    if mode == "ordered_runout":
        if (
            not isinstance(key, list)
            or len(key) != 2
            or any(type(card) is not int for card in key)
            or len(board) != 5
            or key != board[-2:]
        ):
            raise ValueError("ordered runout does not match board")
        return board[:-2]
    if not isinstance(key, str) or not key or len(board) != 3:
        raise ValueError("invalid independent flop job")
    return None


def _row(row: Any, mode: str) -> tuple[tuple[Any, ...], Any, Any]:
    if not isinstance(row, dict):
        raise ValueError("invalid report row")
    identity = row.get("identity")
    if not isinstance(identity, dict):
        raise ValueError("missing decision identity")
    semantics = _identity(identity)
    board = identity["board"]
    key = row.get("id")
    prefix_board = _target_parent(key, board, mode)
    target = _number(row.get("target_mass"), "target mass")
    reach = _number(row.get("reach"), "conditional reach", maximum=1)
    exposure = _number(row.get("exposure"), "exposure")
    if not math.isclose(target * reach, exposure, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("exposure does not match target mass times reach")
    frequencies = row.get("frequencies")
    actions = identity["actions"]
    if not isinstance(frequencies, list) or len(frequencies) != len(actions):
        raise ValueError("frequency vector does not match actions")
    if abs(math.fsum(_number(f, "frequency", maximum=1) for f in frequencies) - 1) > 1e-9:
        raise ValueError("frequencies do not sum to one")
    ev = row.get("ev")
    if ev is not None and (
        not isinstance(ev, list)
        or len(ev) != len(actions)
        or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in ev)
    ):
        raise ValueError("invalid conditional EV vector")
    if row.get("sampled") is not None and type(row["sampled"]) is not bool:
        raise ValueError("invalid sampling status")
    for field in ("textures", "quality"):
        if not isinstance(row.get(field), list) or any(not isinstance(v, str) for v in row[field]):
            raise ValueError(f"invalid {field} labels")
    return semantics, key, prefix_board


def board_changes(board: list[int]) -> tuple[str, ...]:
    """Describe the last public card using clubs-first rank and suit indices."""
    tags = ["paired board"] if len({card % 13 for card in board}) < len(board) else []
    if len(board) < 4:
        return tuple(tags)
    before, last = board[:-1], board[-1]
    ranks = [card % 13 for card in before]
    if last % 13 in ranks:
        tags.append("paired")
    if last % 13 > max(ranks):
        tags.append("overcard")
    suit_count = sum(card // 13 == last // 13 for card in before) + 1
    if suit_count >= 3:
        tags.append("flush change")

    def straight_count(cards: list[int]) -> int:
        values = {card % 13 for card in cards}
        if 12 in values:
            values.add(-1)
        return max(len(values.intersection(range(start, start + 5))) for start in range(-1, 9))

    if straight_count(board) >= 3 and straight_count(board) > straight_count(before):
        tags.append("straight change")
    return tuple(tags)


def load_reach_report(path: str | Path, cancelled: Callable[[], bool] = lambda: False) -> ReachReport:
    """Validate a producer report. Missing and excluded records remain visible."""
    path = Path(path).resolve()
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("report exceeds the supported size")
    if cancelled():
        raise InterruptedError()

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key {key}")
            result[key] = value
        return result

    def invalid_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON value {value}")

    document = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ValueError("unsupported reach report schema")
    mode = document.get("mode")
    if mode not in ("next_card", "ordered_runout", "flop_jobs"):
        raise ValueError("unsupported reach report mode")
    if document.get("weight_definition") != "target_mass * conditional_reach" or document.get("certified") is not False:
        raise ValueError("unsupported weight or certification convention")
    if document.get("chance_model") not in ("uniform_given_dead", "declared_conditional", "declared_target_weights"):
        raise ValueError("unsupported chance model")
    rows = document.get("rows")
    if not isinstance(rows, list):
        raise ValueError("missing report rows")
    seen: set[Any] = set()
    boards: set[Any] = set()
    first_semantics: tuple[Any, ...] | None = None
    first_context: Any = None
    for row in rows:
        if cancelled():
            raise InterruptedError()
        semantics, key, parent = _row(row, mode)
        identity = row["identity"]
        if first_semantics is None:
            first_semantics = semantics
        if semantics != first_semantics:
            raise ValueError("conflicting action or decision semantics")
        context = (identity["tree"], identity["generation"], parent)
        if first_context is None:
            first_context = context
        if mode != "flop_jobs" and context != first_context:
            raise ValueError("cross-generation or parent context mismatch")
        if isinstance(key, list):
            key = tuple(key)
        board_key = tuple(sorted(identity["board"])) if mode == "flop_jobs" else tuple(identity["board"])
        if key in seen or board_key in boards:
            raise ValueError("duplicate report target or board")
        seen.add(key)
        boards.add(board_key)
    expected = _number(document.get("expected_mass"), "expected mass")
    completed = _number(document.get("completed_mass"), "completed mass")
    censored = _number(document.get("censored_mass"), "censored mass")
    excluded = document.get("excluded_mass")
    if not isinstance(excluded, dict):
        raise ValueError("invalid excluded mass")
    excluded_mass = math.fsum(_number(v, "excluded mass") for v in excluded.values())
    if not math.isclose(expected, completed + censored + excluded_mass, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("coverage mass does not reconcile")
    if not math.isclose(completed, math.fsum(row["target_mass"] for row in rows), rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("completed mass does not match rows")
    exposure = _number(document.get("exposure"), "total exposure")
    if not math.isclose(exposure, math.fsum(row["exposure"] for row in rows), rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("total exposure does not match rows")
    for field in ("frequencies", "ev"):
        reported = document.get(field)
        positive = [row for row in rows if row["exposure"] > 0]
        available = exposure > 0 and (field == "frequencies" or all(row["ev"] is not None for row in positive))
        if not available:
            if reported is not None:
                raise ValueError(f"{field} must be unavailable without exposure or evidence")
            continue
        size = len(positive[0]["identity"]["actions"])
        if not isinstance(reported, list) or len(reported) != size:
            raise ValueError(f"invalid aggregate {field}")
        for i, value in enumerate(reported):
            expected_value = math.fsum(row["exposure"] * row[field][i] for row in positive) / exposure
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not math.isclose(value, expected_value, rel_tol=1e-9, abs_tol=1e-12)
            ):
                raise ValueError(f"aggregate {field} does not match weighted rows")
    for field in ("excluded", "censored", "warnings"):
        if not isinstance(document.get(field), list):
            raise ValueError(f"missing {field}")
    rejected_mass: dict[str, float] = {}
    coverage_parent = first_context[2] if first_context is not None else None
    missing_mass = 0.0
    for field in ("excluded", "censored"):
        for record in document[field]:
            if not isinstance(record, dict) or not isinstance(record.get("reason"), str):
                raise ValueError("invalid coverage record")
            board = _cards(record.get("board"))
            key = record.get("id")
            parent = _target_parent(key, board, mode)
            if mode != "flop_jobs":
                if coverage_parent is None:
                    coverage_parent = parent
                elif parent != coverage_parent:
                    raise ValueError("coverage parent context mismatch")
            if isinstance(key, list):
                key = tuple(key)
            if key in seen:
                raise ValueError("duplicate coverage target")
            board_key = tuple(sorted(board)) if mode == "flop_jobs" else tuple(board)
            if board_key in boards:
                raise ValueError("duplicate coverage board")
            seen.add(key)
            boards.add(board_key)
            mass = _number(record.get("target_mass"), "coverage target mass")
            if field == "excluded":
                reason = record["reason"]
                rejected_mass[reason] = rejected_mass.get(reason, 0) + mass
            else:
                missing_mass += mass
    if not math.isclose(missing_mass, censored, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("censored mass does not match records")
    if set(rejected_mass) != set(excluded) or any(
        not math.isclose(mass, excluded[reason], rel_tol=1e-9, abs_tol=1e-12) for reason, mass in rejected_mass.items()
    ):
        raise ValueError("excluded mass does not match records")
    return ReachReport(path, hashlib.sha256(raw).hexdigest(), document, tuple(rows))
