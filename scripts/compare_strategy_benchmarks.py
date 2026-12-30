#!/usr/bin/env python3
"""Compare benchmark reports only when their measurement conditions match."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

SCHEMA = "preflopadvisor-strategy-benchmark/v1"


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("metric must be finite")
    return float(value)


def _validate_report(report: dict[str, Any]) -> None:
    if report.get("schema") != SCHEMA or not report.get("revision") or report.get("working_tree_dirty") is not False:
        raise ValueError("reports require a supported schema and clean revision")
    env, settings, corpus = report.get("environment"), report.get("settings"), report.get("corpus")
    _validate_metadata(env, settings, corpus)
    if not isinstance(report.get("samples"), dict) or not report["samples"]:
        raise ValueError("reports lack samples")


def _validate_metadata(env: Any, settings: Any, corpus: Any) -> None:
    if not isinstance(env, dict) or not all(env.get(key) for key in ("host_class", "machine", "cpu_model")):
        raise ValueError("reports require an explicit host class and machine identity")
    if not isinstance(settings, dict) or not all(
        key in settings
        for key in ("repetitions", "warm_iterations", "parallel_iterations", "threads", "cache_state", "hand")
    ):
        raise ValueError("reports lack measurement settings")
    if not isinstance(corpus, dict) or not corpus.get("fingerprint"):
        raise ValueError("reports lack a corpus fingerprint")


def _check_conditions(before: dict[str, Any], after: dict[str, Any]) -> None:
    if before["environment"] != after["environment"] or before["settings"] != after["settings"]:
        raise ValueError("host, software or measurement settings differ")
    for key in ("fingerprint", "range_files", "range_bytes"):
        if key not in before["corpus"] or before["corpus"][key] != after["corpus"].get(key):
            raise ValueError("corpus identity differs")


def _statistics(name: str, a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    metrics = {}
    for key in ("median", "mad", "p95", "p99", "value", "baseline_bytes", "delta_bytes"):
        if (key in a) != (key in b) or (a.get(key) is None) != (b.get(key) is None):
            raise ValueError(f"{name} statistic availability differs")
        if a.get(key) is None:
            continue
        old, new = _number(a[key]), _number(b[key])
        metrics[key] = {
            "before": old,
            "after": new,
            "delta": new - old,
            "percent_change": None if old == 0 else (new - old) / old * 100,
        }
    if not metrics:
        raise ValueError(f"{name} has no comparable statistics")
    return metrics


def _compare_metric(name: str, a: Any, b: Any) -> dict[str, Any]:
    if not isinstance(a, dict) or not isinstance(b, dict) or a.get("unit") != b.get("unit"):
        raise ValueError(f"{name} units differ")
    if ("n" in a or "n" in b) and (type(a.get("n")) is not int or a["n"] < 1 or a["n"] != b.get("n")):
        raise ValueError(f"{name} sample counts differ")
    return {"unit": a.get("unit"), "statistics": _statistics(name, a, b)}


def compare_reports(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Reject missing or different conditions before calculating any deltas."""
    for report in (before, after):
        _validate_report(report)
    _check_conditions(before, after)
    left, right = before["samples"], after["samples"]
    if set(left) != set(right):
        raise ValueError("metric sets differ")
    deltas = {name: _compare_metric(name, left[name], right[name]) for name in sorted(left)}
    return {
        "schema": "preflopadvisor-strategy-benchmark-comparison/v1",
        "before_revision": before["revision"],
        "after_revision": after["revision"],
        "metrics": deltas,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    try:
        before = json.loads(args.before.read_text(encoding="utf-8"))
        after = json.loads(args.after.read_text(encoding="utf-8"))
        print(json.dumps(compare_reports(before, after), indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"Comparison refused: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
