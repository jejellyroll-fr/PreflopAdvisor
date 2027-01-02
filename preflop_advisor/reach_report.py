"""Read the descriptive poker-eval reach report without inferring missing decisions."""

from __future__ import annotations

# JSON field type errors are reported as invalid documents.
# ruff: noqa: TRY004
import hashlib
import json
import math
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fractions import Fraction
from functools import cached_property, lru_cache
from pathlib import Path
from sys import float_info
from typing import Any

from .file_identity import read_is_current, read_version

SCHEMA = "pe-reach-report/v1"
SELECTION_SCHEMA = "preflop-reach-selection/v1"
MAX_BYTES = 128 * 1024 * 1024
STREET_CARDS = {"flop": 3, "turn": 4, "river": 5}


@dataclass(frozen=True)
class ReachSummary:
    """Exposure-weighted evidence for the supplied rows only."""

    exposure: float
    frequencies: tuple[tuple[str, float], ...] | None
    ev_coverage: float | None
    conditional_evs: tuple[tuple[str, float], ...] | None


def _source_index(index: int, count: int) -> int:
    """Reject invalid identities before indexing, including Python's negative indices."""
    if type(index) is not int or not 0 <= index < count:
        raise ValueError("selection contains an invalid source row index")
    return index


@dataclass(frozen=True)
class ReachReport:
    path: Path
    sha256: str
    document: dict[str, Any]
    rows: tuple[dict[str, Any], ...]
    selected_path: Path | None = None

    @cached_property
    def full_summary(self) -> ReachSummary:
        return _summarize_rows(self.rows)

    def prepare_summary(self, cancelled: Callable[[], bool]) -> None:
        """Populate the cached summary in a cancellable background job."""
        if cancelled():
            raise InterruptedError()
        if "full_summary" not in self.__dict__:
            self.__dict__["full_summary"] = _summarize_rows(self.rows, cancelled)

    def summary(self, indices: list[int] | None = None, cancelled: Callable[[], bool] = lambda: False) -> ReachSummary:
        """Summarize selected rows using exposure, retaining partial EV coverage."""
        if indices is None:
            self.prepare_summary(cancelled)
            return self.full_summary
        selected = dict.fromkeys(_source_index(i, len(self.rows)) for i in _checked_rows(indices, cancelled))
        return _summarize_rows(tuple(self.rows[i] for i in _checked_rows(selected, cancelled)), cancelled)

    def deviation_pp(self, index: int) -> float | None:
        """Maximum action-frequency difference from the report's weighted mean."""
        row = self.rows[_source_index(index, len(self.rows))]
        baseline = self.document.get("frequencies")
        if row["exposure"] <= 0 or baseline is None:
            return None
        return float(100 * max(abs(value - mean) for value, mean in zip(row["frequencies"], baseline, strict=True)))

    def coverage_by_reason(self) -> dict[str, dict[str, float]]:
        """Return reconciled missing and excluded target mass, without treating it as reach."""
        return self._coverage_reasons

    @cached_property
    def _coverage_reasons(self) -> dict[str, dict[str, float]]:
        return _coverage_breakdown(self.document, lambda: False)

    def reference_deltas(self, index: int, reference: int) -> tuple[tuple[str, float], ...] | None:
        """Return signed percentage-point changes against one supplied decision."""
        row = self.rows[_source_index(index, len(self.rows))]
        baseline = self.rows[_source_index(reference, len(self.rows))]
        if row["exposure"] <= 0 or baseline["exposure"] <= 0:
            return None
        return tuple(
            (action, 100 * (value - previous))
            for action, value, previous in zip(
                row["identity"]["actions"], row["frequencies"], baseline["frequencies"], strict=True
            )
        )

    def unchanged(self, cancelled: Callable[[], bool] = lambda: False) -> bool:
        try:
            selected = self.selected_path or self.path
            if selected.resolve(strict=True) != self.path:
                return False
            _, digest = _read_report_bytes(self.path, cancelled, collect=False)
            if cancelled():
                raise InterruptedError()
            return digest == self.sha256 and selected.resolve(strict=True) == self.path
        except InterruptedError:
            raise
        except (OSError, ValueError):
            return False

    def selection(
        self, indices: list[int], cancelled: Callable[[], bool] = lambda: False, *, reference: int | None = None
    ) -> dict[str, Any]:
        """Preserve producer assumptions and original identities in a local selection."""
        selected = list(
            dict.fromkeys(_source_index(index, len(self.rows)) for index in _checked_rows(indices, cancelled))
        )
        summary = self.summary(selected, cancelled)
        document = {
            "schema": SELECTION_SCHEMA,
            "source_sha256": self.sha256,
            "source_schema": SCHEMA,
            "assumptions": {k: v for k, v in self.document.items() if k != "rows"},
            "rows": [self.rows[i] for i in _checked_rows(selected, cancelled)],
            "selected_summary": {
                "scope": "selected_rows",
                "exposure": summary.exposure,
                "frequencies": dict(summary.frequencies) if summary.frequencies is not None else None,
                "ev_coverage": summary.ev_coverage,
                "conditional_evs": dict(summary.conditional_evs) if summary.conditional_evs is not None else None,
            },
            "certified": False,
        }
        if reference is not None:
            document["comparison"] = self._selection_comparison(selected, reference, cancelled)

        return document

    def _selection_comparison(
        self, selected: list[int], reference: int, cancelled: Callable[[], bool]
    ) -> dict[str, Any]:
        baseline = self.rows[_source_index(reference, len(self.rows))]
        if baseline["exposure"] <= 0:
            raise ValueError("comparison reference must have positive exposure")
        changes = []
        for index in _checked_rows(selected, cancelled):
            deltas = self.reference_deltas(index, reference)
            changes.append({"id": self.rows[index]["id"], "action_deltas_pp": dict(deltas) if deltas else None})
        return {"reference_row": baseline, "selected_changes": changes}


def _weighted_frequencies(
    rows: list[dict[str, Any]], actions: list[str], exposure: float, cancelled: Callable[[], bool]
) -> tuple[tuple[str, float], ...]:
    return tuple(
        (
            action,
            _finite_sum(row["exposure"] / exposure * row["frequencies"][i] for row in _checked_rows(rows, cancelled)),
        )
        for i, action in enumerate(actions)
    )


def _summarize_rows(rows: tuple[dict[str, Any], ...], cancelled: Callable[[], bool] = lambda: False) -> ReachSummary:
    positive = [row for row in _checked_rows(rows, cancelled) if row["exposure"] > 0]
    exposure = _finite_sum(row["exposure"] for row in _checked_rows(positive, cancelled))
    if not exposure:
        return ReachSummary(0.0, None, None, None)
    actions = positive[0]["identity"]["actions"]
    frequencies = _weighted_frequencies(positive, actions, exposure, cancelled)
    ev_mass, evs = _weighted_evs(positive, actions, cancelled)
    return ReachSummary(exposure, frequencies, ev_mass / exposure, evs)


def _weighted_evs(
    rows: list[dict[str, Any]], actions: list[str], cancelled: Callable[[], bool]
) -> tuple[float, tuple[tuple[str, float], ...] | None]:
    priced = [row for row in _checked_rows(rows, cancelled) if row.get("ev") is not None]
    ev_mass = _finite_sum(row["exposure"] for row in _checked_rows(priced, cancelled))
    if not ev_mass:
        return 0.0, None
    evs = tuple((action, _weighted_ev(priced, i, ev_mass, cancelled)) for i, action in enumerate(actions))
    return ev_mass, evs


def _weighted_ev(rows: list[dict[str, Any]], index: int, exposure: float, cancelled: Callable[[], bool]) -> float:
    """Use exact arithmetic when cancellation or float limits threaten the mean."""
    scale = max(abs(row["ev"][index]) for row in _checked_rows(rows, cancelled))
    if not scale:
        return 0.0
    try:
        mean = _finite_sum(row["exposure"] / exposure * row["ev"][index] for row in _checked_rows(rows, cancelled))
    except ValueError:
        return _exact_weighted_ev(rows, index, cancelled)
    if abs(mean) <= scale * 1e-5 or scale >= float_info.max / 2:
        return _exact_weighted_ev(rows, index, cancelled)
    return mean


def _exact_weighted_ev(rows: list[dict[str, Any]], index: int, cancelled: Callable[[], bool] = lambda: False) -> float:
    numerator = sum(
        (Fraction(row["exposure"]) * Fraction(row["ev"][index]) for row in _checked_rows(rows, cancelled)), Fraction()
    )
    denominator = sum((Fraction(row["exposure"]) for row in _checked_rows(rows, cancelled)), Fraction())
    return float(numerator / denominator)


def _number(value: Any, label: str, *, maximum: float | None = None) -> float:
    if not _is_finite_number(value):
        raise ValueError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number) or number < 0 or (maximum is not None and number > maximum):
        raise ValueError(f"{label} is outside its allowed range")
    return number


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _is_probability(value: Any) -> bool:
    return _is_finite_number(value) and 0 <= value <= 1


def _finite_sum(values: Iterable[float]) -> float:
    try:
        total = math.fsum(values)
    except OverflowError as error:
        raise ValueError("report numeric sum exceeds the supported range") from error
    if not math.isfinite(total):
        raise ValueError("report numeric sum exceeds the supported range")
    return total


def _cards(value: Any) -> list[int]:
    if not isinstance(value, list) or any(type(c) is not int or not 0 <= c < 52 for c in value):
        raise ValueError("invalid board cards")
    if len(set(value)) != len(value):
        raise ValueError("duplicate board card")
    return value


def _identity(value: Any) -> tuple[Any, ...]:
    _identity_fields(value)
    actor, street = value.get("actor"), value.get("street")
    prefix = value.get("prefix")
    actions = value.get("actions")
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


def _identity_fields(value: Any) -> None:
    if not isinstance(value, dict):
        raise ValueError("missing decision identity")
    for key in ("tree", "tree_family", "game", "generation", "utility", "averaging"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise ValueError(f"missing identity {key}")
    actor, street = value.get("actor"), value.get("street")
    if type(actor) is not int or actor not in (0, 1) or not isinstance(street, str) or street not in STREET_CARDS:
        raise ValueError("invalid actor or street")
    board = _cards(value.get("board"))
    if len(board) != STREET_CARDS[street]:
        raise ValueError("board does not match street")
    _identity_actions(value)


def _identity_actions(value: dict[str, Any]) -> None:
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
    _action_ids(value)


def _action_ids(value: dict[str, Any]) -> None:
    actions = value.get("actions")
    if not isinstance(actions, list) or not actions or any(not isinstance(a, str) or not a for a in actions):
        raise ValueError("invalid action IDs")
    if len(set(actions)) != len(actions):
        raise ValueError("duplicate action IDs")


def _target_parent(key: Any, board: list[int], mode: str) -> list[int] | None:
    """Validate target identity consistently for completed and coverage records."""
    if mode == "next_card":
        if type(key) is not int or len(board) not in (4, 5) or key != board[-1]:
            raise ValueError("next card does not match ordered board")
        return board[:-1]
    if mode == "ordered_runout":
        if not _valid_runout(key, board):
            raise ValueError("ordered runout does not match board")
        return board[:-2]
    if not isinstance(key, str) or not key or len(board) != 3:
        raise ValueError("invalid independent flop job")
    return None


def _valid_runout(key: Any, board: list[int]) -> bool:
    return (
        isinstance(key, list)
        and len(key) == 2
        and all(type(card) is int for card in key)
        and len(board) == 5
        and key == board[-2:]
    )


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
    _row_values(row, identity)
    return semantics, key, prefix_board


def _row_values(row: dict[str, Any], identity: dict[str, Any]) -> None:
    target = _number(row.get("target_mass"), "target mass")
    reach = _number(row.get("reach"), "conditional reach", maximum=1)
    exposure = _number(row.get("exposure"), "exposure")
    expected_exposure = target * reach
    if target > 0 and reach > 0 and expected_exposure == 0:
        raise ValueError("exposure underflows the supported numeric range")
    if not _same_mass(expected_exposure, exposure):
        raise ValueError("exposure does not match target mass times reach")
    frequencies = row.get("frequencies")
    actions = identity["actions"]
    if not isinstance(frequencies, list) or len(frequencies) != len(actions):
        raise ValueError("frequency vector does not match actions")
    if abs(_finite_sum(_number(f, "frequency", maximum=1) for f in frequencies) - 1) > 1e-9:
        raise ValueError("frequencies do not sum to one")
    _row_evidence(row, actions)


def _row_evidence(row: dict[str, Any], actions: list[str]) -> None:
    _validate_ev(row.get("ev"), actions)
    if row.get("sampled") is not None and type(row["sampled"]) is not bool:
        raise ValueError("invalid sampling status")
    for field in ("textures", "quality"):
        if not isinstance(row.get(field), list) or any(not isinstance(v, str) for v in row[field]):
            raise ValueError(f"invalid {field} labels")


def _validate_ev(ev: Any, actions: list[str]) -> None:
    if ev is None:
        return
    if not isinstance(ev, list) or len(ev) != len(actions):
        raise ValueError("invalid conditional EV vector")
    if any(not _is_finite_number(v) for v in ev):
        raise ValueError("invalid conditional EV vector")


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

    return _with_straight_change(tags, board, before)


@lru_cache(maxsize=4096)
def _flop_family(board: tuple[int, ...]) -> str:
    ranks = "23456789TJQKA"
    suits = [tuple(sorted((card % 13 for card in board if card // 13 == suit), reverse=True)) for suit in range(4)]
    return " / ".join("".join(ranks[rank] for rank in suit) or "–" for suit in sorted(suits, reverse=True) if suit)


def flop_family(board: list[int]) -> str:
    """Identify a flop up to card order and suit permutation. Later streets are ignored."""
    return _flop_family(tuple(sorted(board[:3])))


def _with_straight_change(tags: list[str], board: list[int], before: list[int]) -> tuple[str, ...]:
    # A new card can create another three-rank straight window even when a
    # different window already contains just as many ranks.
    ranks = {card % 13 for card in before}
    last = board[-1] % 13
    if last in ranks:
        return tuple(tags)
    if 12 in ranks:
        ranks.add(-1)
    added = {-1, 12} if last == 12 else {last}
    windows = (range(start, start + 5) for start in range(-1, 9))
    if any(added.intersection(window) and len(ranks.intersection(window)) >= 2 for window in windows):
        tags.append("straight change")
    return tuple(tags)


def _read_report_bytes(path: Path, cancelled: Callable[[], bool], *, collect: bool = True) -> tuple[bytearray, str]:
    raw = bytearray()
    digest = hashlib.sha256()
    path_before = path.stat()
    version_before = read_version(path)
    total = 0
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        while True:
            if cancelled():
                raise InterruptedError()
            chunk = source.read(min(1024 * 1024, MAX_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BYTES:
                raise ValueError("report exceeds the supported size")
            if collect:
                raw.extend(chunk)
            digest.update(chunk)
        after = os.fstat(source.fileno())
    if cancelled():
        raise InterruptedError()
    if not read_is_current(
        path, path_before, before, after, digest.hexdigest(), cancelled, version_before=version_before
    ):
        raise ValueError("Report changed while reading.")
    return raw, digest.hexdigest()


def _read_document(path: str | Path, cancelled: Callable[[], bool]) -> tuple[Path, str, dict[str, Any], str]:
    path = Path(path).resolve()
    raw, digest = _read_report_bytes(path, cancelled)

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
    chance_model = document.get("chance_model")
    supported_models = {"uniform_given_dead", "declared_conditional", "declared_target_weights"}
    if mode in {"next_card", "ordered_runout"}:
        supported_models.add("joint_private_deals_uniform_remaining_deck")
    if not isinstance(chance_model, str) or chance_model not in supported_models:
        raise ValueError("unsupported chance model")
    rows = document.get("rows")
    if not isinstance(rows, list):
        raise ValueError("missing report rows")
    return path, digest, document, mode


def _validate_rows(rows: list[Any], mode: str, cancelled: Callable[[], bool]) -> tuple[set[Any], set[Any], Any]:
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
        _register_target(key, identity["board"], mode, seen, boards)
    return seen, boards, first_context


def _register_target(
    key: Any, board: list[int], mode: str, seen: set[Any], boards: set[Any], *, coverage: bool = False
) -> None:
    if isinstance(key, list):
        key = tuple(key)
    board_key = tuple(sorted(board)) if mode == "flop_jobs" else tuple(board)
    if coverage and key in seen:
        raise ValueError("duplicate coverage target")
    if coverage and board_key in boards:
        raise ValueError("duplicate coverage board")
    if key in seen or board_key in boards:
        raise ValueError("duplicate report target or board")
    seen.add(key)
    boards.add(board_key)


def _checked_rows(rows: Iterable[Any], cancelled: Callable[[], bool]) -> Iterable[Any]:
    for row in rows:
        if cancelled():
            raise InterruptedError()
        yield row


def _validate_totals(
    document: dict[str, Any], rows: list[Any], cancelled: Callable[[], bool]
) -> tuple[float, dict[str, Any]]:
    if cancelled():
        raise InterruptedError()
    expected = _number(document.get("expected_mass"), "expected mass")
    completed = _number(document.get("completed_mass"), "completed mass")
    censored = _number(document.get("censored_mass"), "censored mass")
    excluded = document.get("excluded_mass")
    if not isinstance(excluded, dict):
        raise ValueError("invalid excluded mass")
    excluded_mass = _finite_sum(_number(v, "excluded mass") for v in _checked_rows(excluded.values(), cancelled))
    if not _same_mass(expected, _finite_sum((completed, censored, excluded_mass))):
        raise ValueError("coverage mass does not reconcile")
    if not _same_mass(completed, _finite_sum(row["target_mass"] for row in _checked_rows(rows, cancelled))):
        raise ValueError("completed mass does not match rows")
    exposure = _number(document.get("exposure"), "total exposure")
    if not _same_mass(exposure, _finite_sum(row["exposure"] for row in _checked_rows(rows, cancelled))):
        raise ValueError("total exposure does not match rows")
    _validate_aggregates(document, rows, exposure, cancelled)
    return censored, excluded


def _same_mass(left: float, right: float) -> bool:
    """Never treat a positive mass as zero, regardless of its magnitude."""
    return math.isclose(left, right, rel_tol=1e-9, abs_tol=0.0)


def _validate_aggregates(
    document: dict[str, Any], rows: list[Any], exposure: float, cancelled: Callable[[], bool]
) -> None:
    for field in ("frequencies", "ev"):
        _validate_aggregate(document, rows, exposure, field, cancelled)


def _validate_aggregate(
    document: dict[str, Any], rows: list[Any], exposure: float, field: str, cancelled: Callable[[], bool]
) -> None:
    reported = document.get(field)
    positive = [row for row in _checked_rows(rows, cancelled) if row["exposure"] > 0]
    available = exposure > 0 and (
        field == "frequencies" or all(row.get("ev") is not None for row in _checked_rows(positive, cancelled))
    )
    if not available:
        if reported is not None:
            raise ValueError(f"{field} must be unavailable without exposure or evidence")
        return
    _aggregate_values(reported, positive, exposure, field, cancelled)


def _aggregate_values(
    reported: Any, positive: list[Any], exposure: float, field: str, cancelled: Callable[[], bool]
) -> None:
    size = len(positive[0]["identity"]["actions"])
    if not isinstance(reported, list) or len(reported) != size:
        raise ValueError(f"invalid aggregate {field}")
    exposure = _finite_sum(row["exposure"] for row in _checked_rows(positive, cancelled))
    for i, value in enumerate(reported):
        if field == "frequencies" and not _is_probability(value):
            raise ValueError(f"invalid aggregate {field}")
        expected_value = (
            _producer_weighted_ev(positive, i, exposure, cancelled)
            if field == "ev"
            else _finite_sum(row["exposure"] / exposure * row[field][i] for row in _checked_rows(positive, cancelled))
        )
        if not _matches_number(value, expected_value):
            raise ValueError(f"aggregate {field} does not match weighted rows")


def _producer_weighted_ev(
    rows: list[dict[str, Any]], index: int, exposure: float, cancelled: Callable[[], bool] = lambda: False
) -> float:
    """Match the producer's sum of products when the products are representable."""
    products = [float(row["exposure"]) * float(row["ev"][index]) for row in _checked_rows(rows, cancelled)]
    if any(
        not math.isfinite(product) or product == 0 and row["ev"][index] != 0
        for row, product in zip(_checked_rows(rows, cancelled), products, strict=True)
    ):
        return _exact_weighted_ev(rows, index, cancelled)
    try:
        mean = _finite_sum(products) / exposure
    except ValueError:
        return _exact_weighted_ev(rows, index, cancelled)
    if not math.isfinite(mean):
        return _exact_weighted_ev(rows, index, cancelled)
    return mean


def _matches_number(value: Any, expected: float) -> bool:
    if not _is_finite_number(value):
        return False
    # An absolute tolerance would allow a reported zero to erase a rare
    # action or a small EV, and could also invent evidence where none exists.
    return math.isclose(value, expected, rel_tol=1e-9, abs_tol=0.0)


def _validate_coverage(
    document: dict[str, Any],
    mode: str,
    seen: set[Any],
    boards: set[Any],
    first_context: Any,
    censored: float,
    excluded: dict[str, Any],
    cancelled: Callable[[], bool],
) -> dict[str, dict[str, float]]:
    if cancelled():
        raise InterruptedError()
    for field in ("excluded", "censored", "warnings"):
        if not isinstance(document.get(field), list):
            raise ValueError(f"missing {field}")
    coverage_parent = first_context[2] if first_context is not None else None
    for field in ("excluded", "censored"):
        for record in _checked_rows(document[field], cancelled):
            parent, _ = _coverage_target(record, mode, seen, boards)
            coverage_parent = _coverage_parent(mode, coverage_parent, parent)
    breakdown = _coverage_breakdown(document, cancelled)
    rejected_mass = breakdown["excluded"]
    missing_mass = _finite_sum(record["target_mass"] for record in _checked_rows(document["censored"], cancelled))
    _validate_censored_reasons(document, breakdown["censored"], cancelled)
    _coverage_mass(missing_mass, censored, rejected_mass, excluded)
    return breakdown


def _coverage_breakdown(document: dict[str, Any], cancelled: Callable[[], bool]) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {}
    for field in ("censored", "excluded"):
        grouped: dict[str, list[float]] = {}
        for record in _checked_rows(document[field], cancelled):
            grouped.setdefault(record["reason"], []).append(record["target_mass"])
        result[field] = {reason: _finite_sum(masses) for reason, masses in sorted(grouped.items())}
    return result


def _validate_censored_reasons(
    document: dict[str, Any], masses: dict[str, float], cancelled: Callable[[], bool]
) -> None:
    """Check the optional producer breakdown against the individual records."""
    if "censored_mass_by_reason" not in document:
        return
    reported = document["censored_mass_by_reason"]
    if not isinstance(reported, dict) or any(not isinstance(key, str) or not key for key in reported):
        raise ValueError("invalid censored mass by reason")
    for reason in set(reported) | set(masses):
        if cancelled():
            raise InterruptedError()
        actual = masses.get(reason, 0)
        claimed = _number(reported.get(reason, 0), "censored mass by reason")
        if not _same_mass(actual, claimed):
            raise ValueError("censored mass by reason does not match records")


def _coverage_parent(mode: str, previous: Any, parent: Any) -> Any:
    if mode == "flop_jobs" or previous is not None and parent == previous:
        return previous
    if previous is None:
        return parent
    raise ValueError("coverage parent context mismatch")


def _coverage_mass(
    missing_mass: float, censored: float, rejected_mass: dict[str, float], excluded: dict[str, Any]
) -> None:
    if not _same_mass(missing_mass, censored):
        raise ValueError("censored mass does not match records")
    if set(rejected_mass) != set(excluded) or any(
        not _same_mass(mass, excluded[reason]) for reason, mass in rejected_mass.items()
    ):
        raise ValueError("excluded mass does not match records")


def _coverage_target(record: Any, mode: str, seen: set[Any], boards: set[Any]) -> tuple[Any, float]:
    if not isinstance(record, dict) or not isinstance(record.get("reason"), str):
        raise ValueError("invalid coverage record")
    board = _cards(record.get("board"))
    key = record.get("id")
    parent = _target_parent(key, board, mode)
    _register_target(key, board, mode, seen, boards, coverage=True)
    return parent, _number(record.get("target_mass"), "coverage target mass")


def load_reach_report(path: str | Path, cancelled: Callable[[], bool] = lambda: False) -> ReachReport:
    """Validate a producer report. Missing and excluded records remain visible."""
    selected = Path(path).absolute()
    resolved, digest, document, mode = _read_document(selected, cancelled)
    if selected.resolve(strict=True) != resolved:
        raise ValueError("Report location changed while loading.")
    rows = document["rows"]
    seen, boards, context = _validate_rows(rows, mode, cancelled)
    censored, excluded = _validate_totals(document, rows, cancelled)
    breakdown = _validate_coverage(document, mode, seen, boards, context, censored, excluded, cancelled)
    report = ReachReport(resolved, digest, document, tuple(rows), selected)
    report.__dict__["_coverage_reasons"] = breakdown
    return report
