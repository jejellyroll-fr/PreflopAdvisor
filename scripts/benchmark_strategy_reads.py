#!/usr/bin/env python3
"""Repeatable local benchmark for strategy reads; never writes into source trees."""

from __future__ import annotations

import argparse
import configparser
import json
import os
import platform
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

try:
    import resource
except ImportError:  # pragma: no cover - unavailable on Windows
    resource = None  # type: ignore[assignment]

from preflop_advisor import sqlite_store
from preflop_advisor.tree_reader_helpers import ActionProcessor, clear_cache

HAND = "(3K)(4A)"
USER_HAND = "AhKs4h3s"


class TimedLock:
    """Context-manager proxy that records wait time without changing lock behavior."""

    def __init__(self, lock: Any) -> None:
        self.lock = lock
        self.samples: list[float] = []
        self.samples_lock = threading.Lock()

    def __enter__(self) -> Any:
        started = time.perf_counter_ns()
        self.lock.acquire()
        waited = (time.perf_counter_ns() - started) / 1_000
        with self.samples_lock:
            self.samples.append(waited)
        return self

    def __exit__(self, *_: object) -> None:
        self.lock.release()


def percentile(values: list[float], percentile_value: int) -> float | None:
    if len(values) < 100:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, round((len(ordered) - 1) * percentile_value / 100))
    return round(ordered[index], 4)


def summarize(values: list[float]) -> dict[str, Any]:
    median = statistics.median(values)
    return {
        "n": len(values),
        "median": round(median, 4),
        "mad": round(statistics.median(abs(value - median) for value in values), 4),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "unit": "ms",
    }


def rss_peak_bytes() -> int:
    # ru_maxrss is bytes on macOS and KiB on Linux.
    if resource is None or sys.platform not in {"darwin", "linux"}:
        raise RuntimeError("process RSS high-water measurement requires Linux or macOS")
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == "darwin" else peak * 1024)


def decision_ms(processor: ActionProcessor) -> float:
    started = time.perf_counter_ns()
    result = processor.get_results(USER_HAND, [], "SB", require_complete=True)
    if not result or processor.last_diagnostic is not None:
        raise RuntimeError(f"strategy decision unavailable: {processor.last_diagnostic}")
    return (time.perf_counter_ns() - started) / 1_000_000


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, default=Path("ranges/HU-100bb-with-limp"))
    parser.add_argument("--repetitions", type=int, default=5, help="independent cold/rebuild repetitions")
    parser.add_argument("--warm-iterations", type=int, default=1000)
    parser.add_argument("--parallel-iterations", type=int, default=800)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--output", type=Path, help="write JSON output to this path")
    args = parser.parse_args()
    if min(args.repetitions, args.warm_iterations, args.parallel_iterations, args.threads) < 1:
        parser.error("counts must be positive")
    if args.repetitions > 100 or args.warm_iterations > 100_000 or args.parallel_iterations > 100_000:
        parser.error("repetitions must be <=100 and warm/parallel iterations must be <=100000")
    if args.threads > 64:
        parser.error("threads must be <=64")
    if sys.platform not in {"darwin", "linux"} or resource is None:
        parser.error("RSS high-water measurement requires Linux or macOS")
    source = args.tree.resolve()
    if not source.is_dir():
        parser.error(f"tree directory not found: {source}")

    files = sorted(source.glob("*.rng"))
    corpus_bytes = sum(path.stat().st_size for path in files)
    sizes = {"range_files": len(files), "range_bytes": corpus_bytes}
    config = configparser.ConfigParser()
    config.read(Path("preflop_advisor/config.ini"))
    configs = dict(config["TreeReader"]) | {"usedatabase": "yes"}
    cold_build: list[float] = []
    cold_cpu: list[float] = []
    rebuild: list[float] = []
    invalidation: list[float] = []
    warm_lookup: list[float] = []
    decisions: list[float] = []
    parallel_decisions: list[float] = []
    parallel_latency: list[float] = []
    parallel_throughput: list[float] = []
    parallel_cpu: list[float] = []
    decision_cpu: list[float] = []
    python_peak: list[int] = []
    lock_waits: list[float] = []
    rss_before = rss_peak_bytes()

    with tempfile.TemporaryDirectory(prefix="preflop-strategy-bench-") as temp_dir:
        root = Path(temp_dir)
        for iteration in range(args.repetitions):
            folder = root / f"tree-{iteration}"
            shutil.copytree(source, folder, ignore=shutil.ignore_patterns("preflop.db", "preflop.db-*"))
            sqlite_store.clear_stores()
            clear_cache()
            tracemalloc.start()
            wall = time.perf_counter()
            cpu = time.process_time()
            store = sqlite_store.get_store(str(folder), ".rng")
            cold_build.append((time.perf_counter() - wall) * 1000)
            cold_cpu.append((time.process_time() - cpu) * 1000)
            _, peak = tracemalloc.get_traced_memory()
            python_peak.append(peak)
            tracemalloc.stop()
            if store is None:
                raise RuntimeError(f"SQLite store unavailable for {folder}")
            lock = TimedLock(store._conn_lock)
            cast(Any, store)._conn_lock = lock
            processor = ActionProcessor(
                ["SB", "BB"],
                {"folder": str(folder), "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"},
                configs,
            )

            for _ in range(args.warm_iterations):
                single_start = time.perf_counter_ns()
                if store.lookup_hand("0.rng", HAND) is None:
                    raise RuntimeError("warm lookup returned no hand; refusing to benchmark fail-closed behavior")
                warm_lookup.append((time.perf_counter_ns() - single_start) / 1_000_000)

            start_cpu = time.process_time()
            for _ in range(args.warm_iterations):
                begin = time.perf_counter_ns()
                decision_result = processor.get_results(USER_HAND, [], "SB", require_complete=True)
                if not decision_result or processor.last_diagnostic is not None:
                    raise RuntimeError(f"complete decision unavailable: {processor.last_diagnostic}")
                decisions.append((time.perf_counter_ns() - begin) / 1_000_000)
            decision_cpu.append((time.process_time() - start_cpu) * 1000)

            start = time.perf_counter_ns()
            parallel_cpu_start = time.process_time()
            with ThreadPoolExecutor(max_workers=args.threads) as pool:
                parallel_latency.extend(pool.map(decision_ms, [processor] * args.parallel_iterations))
            parallel_elapsed = (time.perf_counter_ns() - start) / 1_000_000
            parallel_decisions.append(parallel_elapsed / args.parallel_iterations)
            parallel_throughput.append(args.parallel_iterations / (parallel_elapsed / 1000))
            parallel_cpu.append((time.process_time() - parallel_cpu_start) * 1000)
            lock_waits.extend(lock.samples)

            target = folder / "0.rng"
            target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            started = time.perf_counter()
            sqlite_store.forget(str(folder))
            invalidation.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            new_store = sqlite_store.get_store(str(folder), ".rng")
            rebuild.append((time.perf_counter() - started) * 1000)
            if new_store is None:
                raise RuntimeError("rebuild after invalidation failed")
            sqlite_store.clear_stores()
            clear_cache()

    result = {
        "schema": "preflopadvisor-strategy-benchmark/v1",
        "revision": os.environ.get("GITHUB_SHA", "local"),
        "environment": {
            "os": platform.platform(),
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "cpu_count": os.cpu_count(),
            "threads": args.threads,
        },
        "corpus": {"path": str(args.tree), **sizes, "fingerprint": sqlite_store.tree_fingerprint(str(source), ".rng")},
        "samples": {
            "cold_build_ms": summarize(cold_build),
            "cold_build_cpu_ms": summarize(cold_cpu),
            "warm_lookup_ms": summarize(warm_lookup),
            "complete_decision_ms": summarize(decisions),
            "parallel_decision_ms": summarize(parallel_decisions),
            "parallel_latency_ms": summarize(parallel_latency),
            "parallel_throughput_decisions_per_second": summarize(parallel_throughput) | {"unit": "decisions/second"},
            "parallel_cpu_ms_per_repetition": summarize(parallel_cpu),
            "invalidation_ms": summarize(invalidation),
            "rebuild_ms": summarize(rebuild),
            "decision_cpu_ms_per_repetition": summarize(decision_cpu),
            "lock_wait_us": summarize(lock_waits) | {"unit": "microseconds"},
            "python_tracemalloc_peak_bytes": summarize([float(value) for value in python_peak]) | {"unit": "bytes"},
            "process_rss_peak_bytes": {
                "value": rss_peak_bytes(),
                "baseline_bytes": rss_before,
                "delta_bytes": max(0, rss_peak_bytes() - rss_before),
                "unit": "bytes",
                "scope": "whole benchmark process peak; not attributed per phase",
            },
        },
        "limitations": [
            "Only the supplied corpus is measured; unavailable size tiers are not synthesized.",
            "RSS high-water uses resource.getrusage and is supported on Linux/macOS, not Windows.",
            "P95/P99 are omitted for metrics with fewer than 100 samples.",
            "RSS is process-wide peak; tracemalloc excludes native SQLite allocations.",
        ],
    }
    rendered = json.dumps(result, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
