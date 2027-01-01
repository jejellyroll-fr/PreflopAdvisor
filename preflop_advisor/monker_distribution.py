"""Validate a producer's complete Monker export declaration before publication.

The declaration is a producer assertion. Validation binds it to the copied bytes
and checks every distribution. It does not independently certify solver accuracy.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from .hand_convert_helper import normalize_monker_hand
from .rng_format import parse_values
from .strategy import DISTRIBUTION_TOLERANCE

SCHEMA = "monker-complete-rng/v1"
_FILE = re.compile(r"[0-9]+(?:\.[0-9]+)*\.rng")
_HAND = re.compile(r"(?:[AKQJT98765432]|\([AKQJT98765432]{2,5}\))+")
_SUITED = re.compile(r"\(([AKQJT98765432]+)\)")
_HAND_COUNTS = {"PLO": 4, "PLO4": 4, "PLO8": 4, "PLO5": 5}


class DistributionError(ValueError):
    """The producer declaration or a distribution is invalid."""


def declared_hand_card_count(context: dict[str, Any]) -> int:
    """Return the supported Monker hand size for the declared game."""
    game = context.get("game")
    count = _HAND_COUNTS.get(game.strip().upper()) if isinstance(game, str) else None
    if count is None:
        raise DistributionError(f"complete Monker validation does not support game {game!r}")
    return count


def validate_declaration(
    declaration: Any, inventory: list[dict[str, Any]], context_id: str, source: str
) -> dict[str, Any]:
    """Check the producer's declared inventory and node partition."""
    actual = _validate_inventory(declaration, inventory, context_id, source)
    _validate_nodes(declaration.get("nodes"), actual)
    return cast(dict[str, Any], declaration)


def _validate_inventory(
    declaration: Any, inventory: list[dict[str, Any]], context_id: str, source: str
) -> dict[str, str]:
    _validate_header(declaration, context_id, source)
    actual = {row["path"]: row["sha256"] for row in inventory if row["path"].lower().endswith(".rng")}
    files = declaration.get("files")
    if not actual or not isinstance(files, dict) or files != actual:
        raise DistributionError("completion declaration does not match the root .rng inventory")
    if any(not _FILE.fullmatch(name) for name in actual):
        raise DistributionError("completion declaration does not match the root .rng inventory")
    return actual


def _validate_header(declaration: Any, context_id: str, source: str) -> None:
    if not isinstance(declaration, dict):
        raise DistributionError("completion declaration must be an object")
    required = {
        "schema": SCHEMA,
        "source": source,
        "context_id": context_id,
        "status": "complete",
        "ev_policy": "required-for-all-actions",
    }
    if any(declaration.get(key) != value for key, value in required.items()):
        raise DistributionError("completion declaration does not match schema, source or context")
    if not isinstance(declaration.get("export_id"), str) or not declaration["export_id"].strip():
        raise DistributionError("completion declaration requires an export_id")


def _validate_nodes(nodes: Any, actual: dict[str, str]) -> None:
    if not isinstance(nodes, dict) or not nodes:
        raise DistributionError("completion declaration requires nodes")
    seen: set[str] = set()
    for prefix, names in nodes.items():
        _validate_node(prefix, names, actual, seen)
    if seen != set(actual):
        raise DistributionError("completion declaration omits action files")


def _validate_node(prefix: Any, names: Any, actual: dict[str, str], seen: set[str]) -> None:
    if not isinstance(prefix, str) or (prefix and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", prefix)):
        raise DistributionError("invalid node prefix")
    if not isinstance(names, list) or not names:
        raise DistributionError(f"node {prefix!r} has no actions")
    for name in names:
        _validate_action_file(name, prefix, actual, seen)


def _validate_action_file(name: Any, prefix: str, actual: dict[str, str], seen: set[str]) -> None:
    if not isinstance(name, str) or name not in actual or name in seen:
        raise DistributionError(f"unknown or duplicate action file at node {prefix!r}")
    if name[:-4].rpartition(".")[0] != prefix:
        raise DistributionError(f"file {name} does not belong to node {prefix!r}")
    seen.add(name)


def _valid_hand(hand: str) -> bool:
    """Check that each suit group can represent distinct physical cards."""
    if not _HAND.fullmatch(hand):
        return False
    groups = _SUITED.findall(hand)
    singles = _SUITED.sub("", hand)
    return (
        len(singles) + sum(map(len, groups)) in (4, 5)
        and len(singles) + len(groups) <= 4
        and all(len(set(group)) == len(group) for group in groups)
    )


def _parse_distribution_row(path: Path, line_number: int, hand: str, value_line: str) -> tuple[str, float]:
    if not _valid_hand(hand):
        raise DistributionError(f"{path.name}:{line_number}: invalid hand")
    try:
        key = normalize_monker_hand(hand)
    except (IndexError, KeyError, ValueError) as error:
        raise DistributionError(f"{path.name}:{line_number}: invalid hand {hand}") from error
    values = parse_values(value_line, reject_non_finite=True)
    if values is None or values[1] is None or not 0 <= values[0] <= 1:
        raise DistributionError(f"{path.name}:{line_number + 1}: invalid frequency or missing EV for {hand}")
    return key, values[0]


def _rows(path: Path, expected_digest: str, cancelled: Callable[[], bool] | None) -> Iterator[tuple[str, float]]:
    digest = hashlib.sha256()
    # Preserve line endings and the optional BOM when hashing the exact bytes
    # that are validated, including on platforms with newline translation.
    with path.open(encoding="utf-8", newline="") as source:
        line_number = 0
        while True:
            if cancelled and cancelled():
                raise InterruptedError("Generation verification cancelled")
            hand_line = source.readline()
            if not hand_line:
                break
            digest.update(hand_line.encode("utf-8"))
            line_number += 1
            hand = (hand_line.removeprefix("\ufeff") if line_number == 1 else hand_line).strip()
            value_line = source.readline()
            digest.update(value_line.encode("utf-8"))
            line_number += 1
            yield _parse_distribution_row(path, line_number - 1, hand, value_line)
    if digest.hexdigest() != expected_digest:
        raise DistributionError(f"{path.name}: action bytes differ from the declared digest")


@contextmanager
def _cancellable_sql(connection: sqlite3.Connection, cancelled: Callable[[], bool] | None) -> Iterator[None]:
    """Interrupt long SQLite statements when the caller cancels."""
    if cancelled:
        connection.set_progress_handler(lambda: int(cancelled()), 1000)
    try:
        if cancelled and cancelled():
            raise InterruptedError("Generation verification cancelled")
        yield
        if cancelled and cancelled():
            raise InterruptedError("Generation verification cancelled")
    except sqlite3.OperationalError as error:
        if cancelled and cancelled():
            raise InterruptedError("Generation verification cancelled") from error
        raise
    finally:
        connection.set_progress_handler(None, 0)


def validate_distributions(
    root: Path, declaration: dict[str, Any], hand_size: int, cancelled: Callable[[], bool] | None = None
) -> None:
    """Check complete hand sets and frequency sums using a bounded-memory disk index."""
    with tempfile.TemporaryDirectory(prefix="monker-validation-") as directory:
        connection = sqlite3.connect(str(Path(directory) / "validation.sqlite"))
        try:
            with _cancellable_sql(connection, cancelled):
                _validate_index(connection, root, declaration, hand_size, cancelled)
        finally:
            connection.close()


def _validate_index(
    connection: sqlite3.Connection,
    root: Path,
    declaration: dict[str, Any],
    hand_size: int,
    cancelled: Callable[[], bool] | None,
) -> None:
    connection.execute(
        "CREATE TABLE rows (hand TEXT, action INTEGER, frequency REAL, PRIMARY KEY(hand, action)) WITHOUT ROWID"
    )
    for prefix, names in declaration["nodes"].items():
        connection.execute("DELETE FROM rows")
        for action, name in enumerate(names):
            _index_action(connection, root / name, action, hand_size, declaration["files"][name], cancelled)
        bad = connection.execute(
            "SELECT hand, COUNT(*), SUM(frequency) FROM rows GROUP BY hand "
            "HAVING COUNT(*) != ? OR SUM(frequency) < ? OR SUM(frequency) > ? LIMIT 1",
            (len(names), 1 - DISTRIBUTION_TOLERANCE, 1 + DISTRIBUTION_TOLERANCE),
        ).fetchone()
        if bad:
            raise DistributionError(
                f"node {prefix!r}, hand {bad[0]}: {bad[1]} of {len(names)} actions, frequency sum {bad[2]}"
                f" (files={','.join(names)})"
            )


def _index_action(
    connection: sqlite3.Connection,
    path: Path,
    action: int,
    hand_size: int,
    expected_digest: str,
    cancelled: Callable[[], bool] | None,
) -> None:
    count = 0
    name = path.name
    try:
        for hand, frequency in _rows(path, expected_digest, cancelled):
            size = sum(char in "AKQJT98765432" for char in hand)
            if size != hand_size:
                raise DistributionError(f"{name}: expected {hand_size}-card hands, got {size}")
            connection.execute("INSERT INTO rows VALUES (?, ?, ?)", (hand, action, frequency))
            count += 1
    except InterruptedError:
        raise
    except sqlite3.IntegrityError as error:
        raise DistributionError(f"{name}: duplicate canonical hand {hand}") from error
    except (OSError, UnicodeError) as error:
        raise DistributionError(f"{name}: cannot read distribution: {error}") from error
    if not count:
        raise DistributionError(f"{name}: empty action file")
