"""Find preflop nodes with observed, economically scored errors in one generation."""
from __future__ import annotations

import math
from dataclasses import dataclass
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
    if (history is None or scope.identity_status != "verified" or not scope.simulation_id
            or not scope.strategy_revision or not scope.economic_context_id):
        return {}
    if kind not in ERROR_LABELS or attempt not in ATTEMPT_LABELS:
        raise ValueError("Unknown observed practice filter")
    where, parameters = scope.where()
    rows = history.connection.execute(
        f"""
        WITH ranked AS (
            SELECT a.*, ROW_NUMBER() OVER (
                PARTITION BY a.simulation, a.simulation_id, a.game, a.stack_bb,
                    a.table_size, a.ante_bb, a.chips_per_bb, a.grading_version,
                    a.strategy_revision, a.economic_context_id, a.node_id, a.hand_key
                ORDER BY a.answered_at, a.id
            ) AS attempt
            FROM answers a
            WHERE a.identity_status = 'verified'
              AND a.simulation_id = ? AND a.strategy_revision = ? AND a.economic_context_id = ?
        )
        SELECT a.node_id, a.chosen, a.best, a.ev_loss, a.attempt
        FROM ranked a WHERE {where} AND a.ev_loss > 0
        """,
        [scope.simulation_id, scope.strategy_revision, scope.economic_context_id, *parameters],
    )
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
