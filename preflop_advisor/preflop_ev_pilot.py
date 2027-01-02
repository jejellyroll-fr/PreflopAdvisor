"""Scoped independent evidence for the pinned native PLO4 diagnostic sample."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .preflop_ev_diagnostics import PreflopEVDiagnostics

ARTIFACT_SHA256 = "509c742aac96a6837738db77fe9ddd34c31baf07d6579c8000fff12187735ef9"
# Exact counts from native_showdown for AsAhKdQd against QcQhJsJh.
WINS, TIES, LOSSES = 735418, 1333, 349257
EQUITY = (WINS + TIES / 2) / (WINS + TIES + LOSSES)


@dataclass(frozen=True)
class PilotComparison:
    action: str
    expected_bb: float
    observed_bb: float
    tolerance_bb: float


@dataclass(frozen=True)
class PreflopPilotEvidence:
    comparisons: tuple[PilotComparison, ...]

    @property
    def description(self) -> str:
        return "Exact fixed-holding showdown reference · 1,086,008 boards · diagnostic only"


def _comparison(action: dict[str, Any], expected: float, scale: float) -> PilotComparison | None:
    observed = action.get("ev_bb")
    error = action.get("standard_error_bb")
    if (
        not isinstance(observed, (int, float))
        or isinstance(observed, bool)
        or not isinstance(error, (int, float))
        or isinstance(error, bool)
        or not math.isfinite(observed)
        or not math.isfinite(error)
        or error < 0
    ):
        return None
    # The producer also estimates equity from 4096 boards. Use its conservative
    # binomial bound alongside the reported continuation standard error.
    tolerance = 4 * math.sqrt(scale**2 * 0.25 / 4096 + error**2)
    if not math.isfinite(tolerance) or abs(observed - expected) >= tolerance:
        return None
    return PilotComparison(action["descriptor"], expected, float(observed), tolerance)


def _matches_manifest(report: PreflopEVDiagnostics) -> bool:
    if report.manifest.get("game") != "plo4" or report.manifest.get("players") != 2:
        return False
    return (
        report.manifest.get("trainer_compatible") is False and report.manifest.get("context_identity_complete") is False
    )


def _matches_sample(report: PreflopEVDiagnostics) -> bool:
    if report.sha256 != ARTIFACT_SHA256 or report.row_count != 2 or len(report.preview) != 2:
        return False
    if not _matches_manifest(report):
        return False
    root, facing = report.preview
    if root.get("actor") != 0 or facing.get("actor") != 1:
        return False
    expected_rows = (
        (root, "QdKdAhAs", ("fold", "all-in"), (1.5, 1.0)),
        (facing, "QcJhQhJs", ("fold", "call"), (51.0, 50.0)),
    )
    if not all(_matches_row(*expected) for expected in expected_rows):
        return False
    return bool(root["actions"][0].get("ev_bb") == -0.5 and facing["actions"][0].get("ev_bb") == -1)


def _matches_row(row: dict[str, Any], hand: str, actions: tuple[str, str], pot: tuple[float, float]) -> bool:
    actual = row["actions"]
    return bool(
        row.get("hand") == hand
        and row.get("context_identity") is None
        and (row.get("pot_bb"), row.get("to_call_bb")) == pot
        and tuple(action.get("descriptor") for action in actual) == actions
        and tuple(action.get("probability") for action in actual) == (0.5, 0.5)
        and all(action.get("samples") == 128 for action in actual)
    )


def preflop_pilot_evidence(report: PreflopEVDiagnostics) -> PreflopPilotEvidence | None:
    """Compare only the byte-identical sample with its independently enumerated game.

    The known game has two fixed holdings, 50 bb stacks and a 50/50
    fold/call response to the shove. This evidence does not verify general
    decision identity, solver convergence or realization reach.
    """
    if not _matches_sample(report):
        return None
    root, facing = report.preview
    expected = (
        (root["actions"][1], (1 + 100 * EQUITY - 50) / 2, 50),
        (facing["actions"][1], 100 * (1 - EQUITY) - 50, 100),
    )
    comparisons = tuple(_comparison(action, value, scale) for action, value, scale in expected)
    if any(item is None for item in comparisons):
        return None
    return PreflopPilotEvidence(tuple(item for item in comparisons if item is not None))
