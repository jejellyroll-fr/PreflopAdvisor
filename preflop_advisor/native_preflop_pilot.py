"""Scoped independent showdown checks for the pinned native preflop fixture.

The exact counts can be reproduced with native_showdown and the fixture README.
They do not certify the solver's continuation policy or its incomplete identity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .native_showdown import ShowdownCounts
from .preflop_ev_diagnostics import PreflopEVDiagnostics

ARTIFACT_SHA256 = "509c742aac96a6837738db77fe9ddd34c31baf07d6579c8000fff12187735ef9"
COUNTS = ShowdownCounts(735418, 1333, 349257)


@dataclass(frozen=True)
class PreflopPilotCheck:
    equity: float
    boards: int
    reference_evs_bb: tuple[float, float]


def native_preflop_check(report: PreflopEVDiagnostics) -> PreflopPilotCheck | None:
    """Return the fixed-holding reference only for the byte-identical fixture."""
    if report.sha256 != ARTIFACT_SHA256:
        return None
    if (
        report.manifest["context_identity"] != "0x18762551908d5573"
        or report.manifest["game"] != "plo4"
        or report.row_count != 2
        or len(report.preview) != 2
    ):
        raise ValueError("Native preflop pilot context differs")
    expected = (("AsAhKdQd", 0, ("fold", "all-in"), 1.5, 1), ("QcQhJsJh", 1, ("fold", "call"), 51, 50))
    for row, (hand, actor, actions, pot, call) in zip(report.preview, expected, strict=True):
        cards = {hand[i : i + 2] for i in range(0, 8, 2)}
        actual = {row["hand"][i : i + 2] for i in range(0, 8, 2)}
        if (
            actual != cards
            or row["actor"] != actor
            or row["context_identity"] is not None
            or tuple(a["descriptor"] for a in row["actions"]) != actions
            or row["pot_bb"] != pot
            or row["to_call_bb"] != call
            or any(a["probability"] != 0.5 for a in row["actions"])
        ):
            raise ValueError("Native preflop pilot decision differs")
    equity = COUNTS.equity
    # Fixed opponent policy folds half the time to the shove. Calling commits
    # 50 bb per player. Values are net of each player's posted blind.
    references = ((1 + 100 * equity - 50) / 2, 100 * (1 - equity) - 50)
    for row, fold, reference, scale in zip(report.preview, (-0.5, -1), references, (50, 100), strict=True):
        fold_action, played = row["actions"]
        if fold_action["ev_bb"] != fold or played["samples"] != 128:
            raise ValueError("Native preflop pilot evidence differs")
        # Include the producer's 4096-board equity estimate and continuation
        # sampling error. This is a conservative diagnostic tolerance.
        error = math.sqrt(scale**2 * 0.25 / 4096 + played["standard_error_bb"] ** 2)
        if abs(played["ev_bb"] - reference) > 4 * error:
            raise ValueError("Native preflop pilot differs from the fixed-holding reference")
    return PreflopPilotCheck(equity, COUNTS.boards, references)
