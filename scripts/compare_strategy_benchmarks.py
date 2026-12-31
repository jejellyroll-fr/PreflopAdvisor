#!/usr/bin/env python3
"""Compare benchmark reports only when their measurement conditions match."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA = "preflopadvisor-strategy-benchmark/v1"
REQUIRED_METRICS = frozenset(
    (
        "cold_build_ms",
        "cold_build_cpu_ms",
        "warm_lookup_ms",
        "complete_decision_ms",
        "parallel_decision_ms",
        "parallel_latency_ms",
        "parallel_throughput_decisions_per_second",
        "parallel_cpu_ms_per_repetition",
        "invalidation_ms",
        "rebuild_ms",
        "decision_cpu_ms_per_repetition",
        "parallel_lock_wait_us",
        "serial_lock_wait_us",
        "file_fallback_two_fingerprints_ms",
        "file_fallback_reads_ms",
        "file_fallback_decision_ms",
        "python_tracemalloc_peak_bytes",
        "process_rss_peak_bytes",
    )
)


def _number(value: Any) -> float:
    try:
        finite = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value < 0:
        raise ValueError("metric must be finite and nonnegative")
    return float(value)


def _validate_report(report: dict[str, Any]) -> None:
    if (
        not isinstance(report, dict)
        or report.get("schema") != SCHEMA
        or not _text(report.get("revision"))
        or report.get("working_tree_dirty") is not False
    ):
        raise ValueError("reports require a supported schema and clean revision")
    env, settings, corpus = report.get("environment"), report.get("settings"), report.get("corpus")
    _validate_metadata(env, settings, corpus)
    if not isinstance(report.get("samples"), dict) or not REQUIRED_METRICS.issubset(report["samples"]):
        raise ValueError("reports lack required benchmark metrics")


def _validate_metadata(env: Any, settings: Any, corpus: Any) -> None:
    if not isinstance(env, dict) or not all(
        _text(env.get(key)) for key in ("host_class", "machine", "cpu_model", "os", "python", "sqlite")
    ):
        raise ValueError("reports require an explicit host class and machine identity")
    if (
        not isinstance(settings, dict)
        or not all(
            _positive_int(settings.get(key))
            for key in ("repetitions", "warm_iterations", "parallel_iterations", "threads")
        )
        or not all(_text(settings.get(key)) for key in ("cache_state", "hand"))
    ):
        raise ValueError("reports lack measurement settings")
    if (
        not isinstance(corpus, dict)
        or not _text(corpus.get("fingerprint"))
        or not re.fullmatch(r"[0-9a-f]{64}", corpus["fingerprint"])
        or not all(_positive_int(corpus.get(key)) for key in ("range_files", "range_bytes"))
    ):
        raise ValueError("reports lack a corpus fingerprint")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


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
        delta = new - old
        percent = None if old == 0 else delta / old * 100
        if not math.isfinite(delta) or (percent is not None and not math.isfinite(percent)):
            raise ValueError(f"{name} comparison exceeds the supported numeric range")
        metrics[key] = {
            "before": old,
            "after": new,
            "delta": delta,
            "percent_change": percent,
        }
    if not metrics:
        raise ValueError(f"{name} has no comparable statistics")
    return metrics


def _compare_metric(name: str, a: Any, b: Any) -> dict[str, Any]:
    if not isinstance(a, dict) or not isinstance(b, dict) or not _text(a.get("unit")) or a.get("unit") != b.get("unit"):
        raise ValueError(f"{name} units differ")
    expected_unit = (
        "decisions/second"
        if name.endswith("decisions_per_second")
        else "microseconds"
        if name.endswith("_us")
        else "bytes"
        if name.endswith("_bytes")
        else "ms"
        if name.endswith("_ms") or "_ms_" in name
        else None
    )
    if expected_unit is not None and a["unit"] != expected_unit:
        raise ValueError(f"{name} has an unexpected unit")
    if ("n" in a or "n" in b) and (
        type(a.get("n")) is not int or type(b.get("n")) is not int or a["n"] < 1 or a["n"] != b["n"]
    ):
        raise ValueError(f"{name} sample counts differ")
    required = (
        ("n", "median", "mad", "p95", "p99")
        if name != "process_rss_peak_bytes"
        else ("value", "baseline_bytes", "delta_bytes")
    )
    if any(
        key not in sample or (sample[key] is None and key not in ("p95", "p99"))
        for sample in (a, b)
        for key in required
    ):
        raise ValueError(f"{name} lacks required statistics")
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
