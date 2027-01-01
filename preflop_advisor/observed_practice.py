"""Find preflop nodes with observed, economically scored errors in one generation."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from sqlite3 import Row
from typing import Literal

from .history import HistoryFilter, TrainingHistory
from .simulation_catalog import kind_of_action

ErrorKind = Literal["all", "passive", "aggressive", "sizing"]
AttemptKind = Literal["all", "first", "repeat"]

ERROR_LABELS: dict[ErrorKind, str] = {
    "all": "All scored errors",
    "passive": "Too passive",
    "aggressive": "Too aggressive",
    "sizing": "Sizing errors",
}
ATTEMPT_LABELS: dict[AttemptKind, str] = {
    "all": "All attempts",
    "first": "First answers",
    "repeat": "Repeat answers",
}


def error_kind(chosen: str, best: str) -> ErrorKind | None:
    """Classify a recorded action against its recorded best EV action."""
    if chosen == best:
        return None
    ranks = {"Fold": 0, "Check": 1, "Call": 2, "Raise": 3}
    actual, preferred = kind_of_action(chosen), kind_of_action(best)
    if actual not in ranks or preferred not in ranks:
        return None
    if actual == preferred:
        return "sizing" if actual == "Raise" else None
    return "passive" if ranks[actual] < ranks[preferred] else "aggressive"


@dataclass(frozen=True)
class ObservedNode:
    first_errors: int
    repeat_errors: int
    total_loss: float


def _eligible_scope(scope: HistoryFilter) -> bool:
    return bool(
        scope.identity_status == "verified"
        and scope.simulation_id
        and scope.strategy_revision
        and scope.economic_context_id
    )


def _collect_nodes(rows: Iterable[Row], kind: ErrorKind, attempt: AttemptKind) -> dict[str, ObservedNode]:
    result: dict[str, ObservedNode] = {}
    for row in rows:
        loss = float(row["ev_loss"])
        category = error_kind(row["chosen"], row["best"])
        first = row["attempt"] == 1
        if not math.isfinite(loss) or category is None or (kind != "all" and category != kind):
            continue
        if (attempt == "first" and not first) or (attempt == "repeat" and first):
            continue
        previous = result.get(row["node_id"], ObservedNode(0, 0, 0.0))
        result[row["node_id"]] = ObservedNode(
            previous.first_errors + int(first), previous.repeat_errors + int(not first), previous.total_loss + loss
        )
    return result


def observed_nodes(
    history: TrainingHistory | None,
    scope: HistoryFilter,
    kind: ErrorKind,
    attempt: AttemptKind,
) -> dict[str, ObservedNode]:
    """Return only verified errors from this exact source and economic context.

    Attempt ordering is computed before filtering by error kind so a later mistake
    is never relabeled as a first answer.
    """
    if (
        history is None
        or scope.identity_status != "verified"
        or not scope.simulation_id
        or not scope.strategy_revision
        or not scope.economic_context_id
    ):
        return {}
    if kind not in ERROR_LABELS or attempt not in ATTEMPT_LABELS:
        raise ValueError("Unknown observed practice filter")
    # All values are bound parameters. Attempt ordering precedes the optional filters.
    parameters = {
        "simulation_id": scope.simulation_id,
        "strategy_revision": scope.strategy_revision,
        "economic_context_id": scope.economic_context_id,
        "identity_status": scope.identity_status,
        "since": scope.since,
        "until": scope.until,
        "simulation": scope.simulation,
        "session_id": scope.session_id,
        "verdict": scope.verdict,
        "source": scope.source,
        "game": scope.game,
        "stack_bb": scope.stack_bb,
        "table_size": scope.table_size,
        "ante_bb": scope.ante_bb,
        "grading_version": scope.grading_version,
        "exercise_mode": scope.exercise_mode,
        "source_decision_id": scope.source_decision_id,
        "hand_feature_taxonomy": scope.hand_feature_taxonomy,
    }
    rows = history.connection.execute(
        """
        WITH ranked AS (
            SELECT a.*, ROW_NUMBER() OVER (
                PARTITION BY a.simulation_id, a.game, a.stack_bb,
                    a.table_size, a.ante_bb, a.chips_per_bb, a.grading_version,
                    a.strategy_revision, a.economic_context_id, a.node_id, a.hand_key
                ORDER BY a.answered_at, a.id
            ) AS attempt
            FROM answers a
            WHERE a.identity_status = :identity_status
              AND a.simulation_id = :simulation_id AND a.strategy_revision = :strategy_revision
              AND a.economic_context_id = :economic_context_id
        )
        SELECT a.node_id, a.chosen, a.best, a.ev_loss, a.attempt
        FROM ranked a WHERE a.ev_loss > 0
          AND (:since IS NULL OR a.answered_at >= :since)
          AND (:until IS NULL OR a.answered_at <= :until)
          AND (:simulation IS NULL OR a.simulation = :simulation)
          AND (:session_id IS NULL OR a.session_id = :session_id)
          AND (:verdict IS NULL OR a.verdict = :verdict)
          AND (:source IS NULL OR a.source = :source)
          AND (:game IS NULL OR a.game = :game)
          AND (:stack_bb IS NULL OR a.stack_bb = :stack_bb)
          AND (:table_size IS NULL OR a.table_size = :table_size)
          AND (:ante_bb IS NULL OR a.ante_bb = :ante_bb)
          AND (:grading_version IS NULL OR a.grading_version = :grading_version)
          AND (:exercise_mode IS NULL OR a.exercise_mode = :exercise_mode)
          AND (:source_decision_id IS NULL OR a.source_decision_id = :source_decision_id)
          AND (:hand_feature_taxonomy IS NULL OR a.hand_feature_taxonomy = :hand_feature_taxonomy)
        """,
        parameters,
    )
    return _collect_nodes(rows, kind, attempt)
