#!/usr/bin/env python3
"""Repeatable local benchmark for strategy reads; never writes into source trees."""

from __future__ import annotations

import argparse
import configparser
import csv
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import statistics
import subprocess  # nosec B404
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


def validate_run_settings(args: argparse.Namespace) -> None:
    """Apply the same runtime limits to single-tree and tiered runs."""
    if min(args.repetitions, args.warm_iterations, args.parallel_iterations, args.threads) < 1:
        raise ValueError("counts must be positive")
    if args.repetitions > 100 or args.warm_iterations > 100_000 or args.parallel_iterations > 100_000:
        raise ValueError("repetitions must be <=100 and warm/parallel iterations must be <=100000")
    if args.threads > 64:
        raise ValueError("threads must be <=64")


def validate_output_location(source: Path, outputs: list[Path]) -> None:
    """Keep generated reports outside the source range tree, including via symlinks."""
    source = source.resolve()
    if any(path.resolve().is_relative_to(source) for path in outputs):
        raise ValueError("benchmark output must be outside the source tree")


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, default=Path("ranges/HU-100bb-with-limp"))
    parser.add_argument("--repetitions", type=int, default=5, help="independent cold/rebuild repetitions")
    parser.add_argument("--warm-iterations", type=int, default=1000)
    parser.add_argument("--parallel-iterations", type=int, default=800)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--host-class", help="Operator-declared comparable host class for later comparisons")
    parser.add_argument("--output", type=Path, help="write JSON output to this path")
    parser.add_argument("--csv-output", type=Path, help="write a metric summary CSV to this path")
    args = parser.parse_args()
    try:
        validate_run_settings(args)
    except ValueError as error:
        parser.error(str(error))
    if sys.platform not in {"darwin", "linux"} or resource is None:
        parser.error("RSS high-water measurement requires Linux or macOS")
    source = args.tree.resolve()
    if not source.is_dir():
        parser.error(f"tree directory not found: {source}")
    if args.output and args.csv_output and args.output.resolve() == args.csv_output.resolve():
        parser.error("JSON and CSV output paths must differ")
    try:
        validate_output_location(source, [path for path in (args.output, args.csv_output) if path])
    except ValueError as error:
        parser.error(str(error))
    return args


def _measure_cold_start(folder: Path, configs: dict[str, Any]) -> tuple[Any, ActionProcessor, float, float, TimedLock]:
    sqlite_store.clear_stores()
    clear_cache()
    wall, cpu = time.perf_counter(), time.process_time()
    store = sqlite_store.get_store(str(folder), ".rng")
    cold_ms = (time.perf_counter() - wall) * 1000
    cpu_ms = (time.process_time() - cpu) * 1000
    if store is None:
        raise RuntimeError(f"SQLite store unavailable for {folder}")
    lock = TimedLock(store._conn_lock)
    cast(Any, store)._conn_lock = lock
    processor = ActionProcessor(
        ["SB", "BB"],
        {"folder": str(folder), "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"},
        configs,
    )
    return store, processor, cold_ms, cpu_ms, lock


def _measure_allocation_peak(source: Path, destination: Path) -> int:
    """Measure allocations on a separate cold build, outside the timed runs."""
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("preflop.db", "preflop.db-*"))
    sqlite_store.clear_stores()
    tracemalloc.start()
    try:
        if sqlite_store.get_store(str(destination), ".rng") is None:
            raise RuntimeError("allocation measurement could not build SQLite store")
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        sqlite_store.clear_stores()


def corpus_fingerprint(source: Path) -> str:
    """Hash the names and bytes of the range files used by the store."""
    digest = hashlib.sha256()
    for path in sorted(source.glob("*.rng")):
        name = path.name.encode("utf-8")
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(path.stat().st_size.to_bytes(8, "big"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def code_revision() -> tuple[str | None, bool | None]:
    root = Path(__file__).resolve().parents[1]
    git = shutil.which("git")
    if git is None:
        return os.environ.get("GITHUB_SHA"), None
    git = str(Path(git).resolve())
    try:
        # Fixed commands use the resolved executable without a shell.
        revision = subprocess.check_output(  # nosec B603 B607
            ["git", "rev-parse", "HEAD"], executable=git, cwd=root, text=True, stderr=subprocess.DEVNULL
        )
        status = subprocess.check_output(  # nosec B603 B607
            ["git", "status", "--porcelain"], executable=git, cwd=root, text=True, stderr=subprocess.DEVNULL
        )
    except (OSError, subprocess.CalledProcessError):
        return os.environ.get("GITHUB_SHA"), None
    return revision.strip(), bool(status.strip())


def cpu_model() -> str | None:
    """Identify the CPU class without recording a hostname."""
    if sys.platform == "linux":
        try:
            with Path("/proc/cpuinfo").open(encoding="utf-8") as source:
                for line in source:
                    if line.startswith(("model name", "Hardware", "Model")):
                        return line.partition(":")[2].strip() or None
        except OSError:
            return None
    elif sys.platform == "darwin":
        try:
            return (
                subprocess.check_output(  # nosec B603
                    ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=2
                ).strip()
                or None
            )
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def _measure_serial(store: Any, processor: ActionProcessor, iterations: int) -> tuple[list[float], list[float], float]:
    lookups, decisions = [], []
    for _ in range(iterations):
        started = time.perf_counter_ns()
        if store.lookup_hand("0.rng", HAND) is None:
            raise RuntimeError("warm lookup returned no hand; refusing to benchmark fail-closed behavior")
        lookups.append((time.perf_counter_ns() - started) / 1_000_000)
    started_cpu = time.process_time()
    for _ in range(iterations):
        decisions.append(decision_ms(processor))
    cpu_ms = (time.process_time() - started_cpu) * 1000
    return lookups, decisions, cpu_ms


def _measure_parallel(
    processor: ActionProcessor, lock: TimedLock, iterations: int, threads: int
) -> tuple[float, float, float, list[float], list[float]]:
    with lock.samples_lock:
        lock.samples.clear()
    started, cpu_started = time.perf_counter_ns(), time.process_time()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        latencies = list(pool.map(decision_ms, [processor] * iterations))
    elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
    cpu_ms = (time.process_time() - cpu_started) * 1000
    avg_ms = elapsed_ms / iterations
    throughput = iterations / (elapsed_ms / 1000)
    return avg_ms, throughput, cpu_ms, latencies, list(lock.samples)


def _measure_file_fallback(folder: Path, configs: dict[str, Any], iterations: int) -> dict[str, list[float]]:
    """Measure snapshot verification and file reads separately from complete decisions."""
    processor = ActionProcessor(
        ["SB", "BB"],
        {"folder": str(folder), "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"},
        configs | {"usedatabase": "no"},
    )
    sequences = processor.action_sequences_at([], "SB")
    if not sequences:
        raise RuntimeError("file fallback has no action sequences")
    samples: dict[str, list[float]] = {"file_fingerprint": [], "file_reads": [], "file_decisions": []}
    for _ in range(iterations):
        started = time.perf_counter_ns()
        sqlite_store.tree_fingerprint(str(folder), ".rng")
        sqlite_store.tree_fingerprint(str(folder), ".rng")
        samples["file_fingerprint"].append((time.perf_counter_ns() - started) / 1_000_000)
        started = time.perf_counter_ns()
        for sequence in sequences:
            processor.read_hand_from_files(HAND, sequence)
        samples["file_reads"].append((time.perf_counter_ns() - started) / 1_000_000)
        samples["file_decisions"].append(decision_ms(processor))
    return samples


def _invalidate_and_rebuild(folder: Path, configs: dict[str, Any]) -> tuple[float, float]:
    target = folder / "0.rng"
    target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    started = time.perf_counter()
    sqlite_store.forget(str(folder))
    invalidation_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    rebuilt = sqlite_store.get_store(str(folder), ".rng")
    rebuild_ms = (time.perf_counter() - started) * 1000
    if rebuilt is None:
        raise RuntimeError("rebuild after invalidation failed")
    if rebuilt.lookup_hand("0.rng", HAND) is None:
        raise RuntimeError("rebuilt store cannot serve the representative hand")
    processor = ActionProcessor(
        ["SB", "BB"],
        {"folder": str(folder), "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"},
        configs,
    )
    result = processor.get_results(USER_HAND, [], "SB", require_complete=True)
    if not result or processor.last_diagnostic is not None:
        raise RuntimeError(f"rebuilt strategy decision unavailable: {processor.last_diagnostic}")
    return invalidation_ms, rebuild_ms


def _new_samples() -> dict[str, list[float]]:
    return {
        name: []
        for name in (
            "cold_build",
            "cold_cpu",
            "rebuild",
            "invalidation",
            "warm_lookup",
            "decisions",
            "parallel_decisions",
            "parallel_latency",
            "parallel_throughput",
            "parallel_cpu",
            "decision_cpu",
            "python_peak",
            "lock_wait",
            "serial_lock_wait",
            "file_fingerprint",
            "file_reads",
            "file_decisions",
        )
    }


def _collect_samples(args: argparse.Namespace, source: Path, configs: dict[str, Any]) -> dict[str, list[float]]:
    samples = _new_samples()
    fingerprint = corpus_fingerprint(source)
    with tempfile.TemporaryDirectory(prefix="preflop-strategy-bench-") as temp_dir:
        for iteration in range(args.repetitions):
            folder = Path(temp_dir) / f"tree-{iteration}"
            shutil.copytree(source, folder, ignore=shutil.ignore_patterns("preflop.db", "preflop.db-*"))
            if corpus_fingerprint(folder) != fingerprint:
                raise RuntimeError("benchmark corpus changed while copying")
            store, processor, cold, cpu, lock = _measure_cold_start(folder, configs)
            samples["cold_build"].append(cold)
            samples["cold_cpu"].append(cpu)
            lookups, decisions, decision_cpu = _measure_serial(store, processor, args.warm_iterations)
            samples["warm_lookup"].extend(lookups)
            samples["decisions"].extend(decisions)
            samples["decision_cpu"].append(decision_cpu)
            samples["serial_lock_wait"].extend(lock.samples)
            avg, throughput, parallel_cpu, latencies, lock_samples = _measure_parallel(
                processor, lock, args.parallel_iterations, args.threads
            )
            samples["parallel_decisions"].append(avg)
            samples["parallel_throughput"].append(throughput)
            samples["parallel_cpu"].append(parallel_cpu)
            samples["parallel_latency"].extend(latencies)
            samples["lock_wait"].extend(lock_samples)
            for name, values in _measure_file_fallback(folder, configs, args.warm_iterations).items():
                samples[name].extend(values)
            invalidated, rebuilt = _invalidate_and_rebuild(folder, configs)
            samples["invalidation"].append(invalidated)
            samples["rebuild"].append(rebuilt)
            sqlite_store.clear_stores()
            clear_cache()
            allocation = Path(temp_dir) / f"allocation-{iteration}"
            peak = _measure_allocation_peak(source, allocation)
            samples["python_peak"].append(float(peak))
            # Release each repetition's source copies and SQLite databases before
            # the next one. Large corpora otherwise multiply peak disk usage by
            # the repetition count, even after the stores have been closed.
            shutil.rmtree(allocation)
            shutil.rmtree(folder)
    if corpus_fingerprint(source) != fingerprint:
        raise RuntimeError("benchmark corpus changed during measurement")
    return samples


def _result_payload(
    args: argparse.Namespace, source: Path, samples: dict[str, list[float]], rss_before: int
) -> dict[str, Any]:
    source_files = sorted(source.glob("*.rng"))
    range_bytes = sum(path.stat().st_size for path in source_files)
    revision, dirty = code_revision()
    return {
        "schema": "preflopadvisor-strategy-benchmark/v1",
        "revision": revision,
        "working_tree_dirty": dirty,
        "environment": {
            "os": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "cpu_model": cpu_model(),
            "host_class": args.host_class,
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "cpu_count": os.cpu_count(),
            "threads": args.threads,
        },
        "settings": {
            "repetitions": args.repetitions,
            "warm_iterations": args.warm_iterations,
            "parallel_iterations": args.parallel_iterations,
            "threads": args.threads,
            "cache_state": "isolated-cold-and-warm",
            "hand": USER_HAND,
        },
        "corpus": {
            "path": str(args.tree),
            "range_files": len(source_files),
            "range_bytes": range_bytes,
            "fingerprint": corpus_fingerprint(source),
        },
        "samples": _summarize_samples(samples, rss_before),
        "limitations": [
            "Only the supplied corpus is measured; unavailable size tiers are not synthesized.",
            "RSS high-water uses resource.getrusage and is supported on Linux/macOS, not Windows.",
            "P95/P99 are omitted for metrics with fewer than 100 samples.",
            "RSS is process-wide peak; tracemalloc excludes native SQLite allocations.",
        ],
    }


def _summarize_samples(samples: dict[str, list[float]], rss_before: int) -> dict[str, Any]:
    rss_after = rss_peak_bytes()
    return {
        "cold_build_ms": summarize(samples["cold_build"]),
        "cold_build_cpu_ms": summarize(samples["cold_cpu"]),
        "warm_lookup_ms": summarize(samples["warm_lookup"]),
        "complete_decision_ms": summarize(samples["decisions"]),
        "parallel_decision_ms": summarize(samples["parallel_decisions"]),
        "parallel_latency_ms": summarize(samples["parallel_latency"]),
        "parallel_throughput_decisions_per_second": summarize(samples["parallel_throughput"])
        | {"unit": "decisions/second"},
        "parallel_cpu_ms_per_repetition": summarize(samples["parallel_cpu"]),
        "invalidation_ms": summarize(samples["invalidation"]),
        "rebuild_ms": summarize(samples["rebuild"]),
        "decision_cpu_ms_per_repetition": summarize(samples["decision_cpu"]),
        "parallel_lock_wait_us": summarize(samples["lock_wait"]) | {"unit": "microseconds"},
        "serial_lock_wait_us": summarize(samples["serial_lock_wait"]) | {"unit": "microseconds"},
        "file_fallback_two_fingerprints_ms": summarize(samples["file_fingerprint"]),
        "file_fallback_reads_ms": summarize(samples["file_reads"]),
        "file_fallback_decision_ms": summarize(samples["file_decisions"]),
        "python_tracemalloc_peak_bytes": summarize(samples["python_peak"]) | {"unit": "bytes"},
        "process_rss_peak_bytes": {
            "value": rss_after,
            "baseline_bytes": rss_before,
            "delta_bytes": max(0, rss_after - rss_before),
            "unit": "bytes",
            "scope": "whole benchmark process peak; not attributed per phase",
        },
    }


def main() -> int:
    return run_benchmark(_arguments())


def write_csv_report(path: Path, report: dict[str, Any]) -> None:
    """Export the same summary statistics as JSON, with comparison identity on every row."""
    fields = (
        "revision",
        "host_class",
        "corpus_fingerprint",
        "range_files",
        "range_bytes",
        "metric",
        "unit",
        "n",
        "median",
        "mad",
        "p95",
        "p99",
        "value",
        "baseline_bytes",
        "delta_bytes",
    )
    identity = {
        "revision": report["revision"],
        "host_class": report["environment"]["host_class"],
        "corpus_fingerprint": report["corpus"]["fingerprint"],
        "range_files": report["corpus"]["range_files"],
        "range_bytes": report["corpus"]["range_bytes"],
    }
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for name, metric in sorted(report["samples"].items()):
            writer.writerow(identity | {"metric": name} | {key: metric.get(key) for key in fields if key in metric})


def run_benchmark(args: argparse.Namespace) -> int:
    validate_run_settings(args)
    config = configparser.ConfigParser()
    config.read(Path("preflop_advisor/config.ini"))
    configs = dict(config["TreeReader"]) | {"usedatabase": "yes"}
    source = args.tree.resolve()
    rss_before = rss_peak_bytes()
    samples = _collect_samples(args, source, configs)
    result = _result_payload(args, source, samples, rss_before)
    rendered = json.dumps(result, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    if csv_output := getattr(args, "csv_output", None):
        write_csv_report(csv_output, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
