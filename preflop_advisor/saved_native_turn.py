"""Index a manifest-bound native turn export in the existing saved analysis catalog."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from os import stat_result
from pathlib import Path

from .native_turn_policy import MAX_MANIFEST_BYTES, MAX_POLICY_BYTES, NativeTurnInspection
from .saved_analysis_catalog import NATIVE_TURN_KIND, SavedAnalysis, _verified_location


def _in_blinds(value: float, blind: float) -> float:
    result = value / blind
    if not math.isfinite(result):
        raise ValueError("native amount cannot be represented in big blinds")
    return result


def saved_from_native_turn(
    policy_path: Path,
    manifest_path: Path,
    inspection: NativeTurnInspection,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> SavedAnalysis:
    """Record the verified file pair and its limited, frequency-only evidence."""
    policy_path, manifest_path = policy_path.resolve(), manifest_path.resolve()
    stat, change = _verified_location(policy_path, inspection.export_sha256, MAX_POLICY_BYTES, cancelled)
    manifest_stat, manifest_change = _verified_location(
        manifest_path, inspection.manifest_sha256, MAX_MANIFEST_BYTES, cancelled
    )
    contexts = [
        {"actor": str(actor), "line": "Facing bet" if facing else "No bet faced"}
        for actor, facing in sorted({(row.actor, row.facing_bet) for row in inspection.decisions})
    ]
    return SavedAnalysis(
        path=str(policy_path),
        artifact_sha256=inspection.export_sha256,
        source_sha256="",
        policy_hash=inspection.export_sha256,
        context_hash=inspection.manifest_sha256,
        dimensions={
            "game": "PLO4",
            "seat_count": 2,
            "street": "turn",
            "board": inspection.board,
            "pot": f"{_in_blinds(inspection.pot, inspection.big_blind):g} bb",
            "stacks": json.dumps([_in_blinds(v, inspection.big_blind) for v in inspection.stacks]),
            "sizing_profile": f"Fixed bet {_in_blinds(inspection.bet_size, inspection.big_blind):g} bb",
        },
        rows=len(inspection.decisions),
        rows_with_ev=0,
        context_status="manifest-bound diagnostic",
        file_mtime_ns=stat.st_mtime_ns,
        file_size=stat.st_size,
        file_device=stat.st_dev,
        file_inode=stat.st_ino,
        file_ctime_ns=stat.st_ctime_ns,
        file_change_time_ns=change,
        kind=NATIVE_TURN_KIND,
        evidence=_native_evidence(inspection, manifest_path, manifest_stat, manifest_change),
        contexts=contexts,
    )


def _native_evidence(
    inspection: NativeTurnInspection, manifest_path: Path, manifest_stat: stat_result, manifest_change: int | None
) -> dict[str, str | int | float]:
    available = sum(row.probabilities is not None for row in inspection.decisions)
    return {
        "Native manifest path": str(manifest_path),
        "Trusted manifest SHA-256": inspection.manifest_sha256,
        "Manifest file size": manifest_stat.st_size,
        "Manifest file mtime ns": manifest_stat.st_mtime_ns,
        "Manifest file device": manifest_stat.st_dev,
        "Manifest file inode": manifest_stat.st_ino,
        "Manifest file ctime ns": manifest_stat.st_ctime_ns,
        **({"Manifest change time ns": manifest_change} if manifest_change is not None else {}),
        "Policy rows present": f"{available}/{len(inspection.decisions)}",
        "Compatible private pairs": inspection.compatible_pairs,
        "Solver": inspection.algorithm,
        "Iterations": inspection.iterations,
        "Iteration budget": inspection.iteration_budget,
        "Producer target reached": str(inspection.target_reached),
        "Economic grading": "Unavailable",
        "Tree navigation": "Unavailable",
        "Practice": "Unavailable",
    }
