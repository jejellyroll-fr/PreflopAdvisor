"""Measure publication, verification and rollback on isolated range-tree tiers."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import multiprocessing
import platform
import shutil
import sqlite3
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from preflop_advisor.strategy_generation import (
    _context_id,
    pin_current_generation,
    publish_generation,
    select_generation,
    verify_generation,
)
from scripts.benchmark_outputs import validate_output_location, write_benchmark_text
from scripts.benchmark_strategy_reads import code_revision, corpus_fingerprint, cpu_model, rss_peak_bytes, summarize
from scripts.benchmark_strategy_tiers import copy_tiers


def _timed(function: Any, *args: Any, **kwargs: Any) -> tuple[Any, float, float]:
    wall, cpu = time.perf_counter_ns(), time.process_time_ns()
    result = function(*args, **kwargs)
    return result, (time.perf_counter_ns() - wall) / 1_000_000, (time.process_time_ns() - cpu) / 1_000_000


def _measure_iteration(publish: Any, repository: Path, samples: dict[str, list[float]]) -> None:
    first, wall, cpu = _timed(publish, repository)
    samples["publish"].append(wall)
    samples["publish_cpu"].append(cpu)
    generation = repository / "generations" / first
    _, wall, _ = _timed(verify_generation, generation)
    samples["verify"].append(wall)
    pin, wall, _ = _timed(pin_current_generation, repository)
    samples["pin"].append(wall)
    names = list(pin.node_files.get("", ()))
    if not names:
        raise ValueError("source requires root range files")
    for metric in ("node_check_first", "node_check_cached"):
        valid, wall, _ = _timed(pin.check_node, names)
        if not valid:
            raise RuntimeError("published root node failed verification")
        samples[metric].append(wall)
    publish(repository)
    _, wall, _ = _timed(select_generation, repository, first)
    samples["rollback"].append(wall)
    if pin_current_generation(repository).generation_id != first:
        raise RuntimeError("rollback did not restore the selected generation")


def measure(source: Path, repetitions: int, completion: dict[str, Any] | None = None) -> dict[str, Any]:
    """Measure observed publications without claiming source completion."""
    if not 1 <= repetitions <= 100:
        raise ValueError("repetitions must be 1..100")
    fingerprint = corpus_fingerprint(source)
    samples: dict[str, list[float]] = {
        name: []
        for name in ("publish", "publish_cpu", "verify", "pin", "node_check_first", "node_check_cached", "rollback")
    }

    def publish(repository: Path) -> str:
        return publish_generation(
            source,
            repository,
            context={"game": "PLO4"},
            provenance={"format": "rng", "source": "benchmark-copy"},
            completion=completion,
        )

    with tempfile.TemporaryDirectory(prefix="preflop-publication-bench-") as directory:
        root = Path(directory)
        for index in range(repetitions):
            repository = root / str(index)
            _measure_iteration(publish, repository, samples)
            shutil.rmtree(repository)
        peak_rss = rss_peak_bytes()
        tracemalloc.start()
        try:
            publish(root / "allocation")
            python_peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    if corpus_fingerprint(source) != fingerprint:
        raise RuntimeError("source changed during measurement")
    files = list(source.glob("*.rng"))
    return {
        "corpus": {
            "fingerprint": fingerprint,
            "range_files": len(files),
            "range_bytes": sum(p.stat().st_size for p in files),
        },
        "samples": {name: summarize(values) for name, values in samples.items()},
        "peak_process_rss_bytes": peak_rss,
        "publication_python_peak_bytes": python_peak,
    }


def synthetic_export(source: Path, destination: Path) -> dict[str, Any]:
    """Generate a deterministic producer-owned complete fixture with the same file topology."""
    destination.mkdir()
    files = sorted(source.glob("*.rng"))
    nodes: dict[str, list[str]] = {}
    for path in files:
        nodes.setdefault(path.stem.rpartition(".")[0], []).append(path.name)
    if not nodes:
        raise ValueError("synthetic export requires range filenames")
    hands = [
        "".join(ranks) for ranks in itertools.islice(itertools.combinations_with_replacement("AKQJT98765432", 4), 128)
    ]
    hashes = {}
    for names in nodes.values():
        for name in names:
            data = "".join(f"{hand}\n{1 / len(names):.8f};0\n" for hand in hands).encode("utf-8")
            (destination / name).write_bytes(data)
            hashes[name] = hashlib.sha256(data).hexdigest()
    return {
        "schema": "monker-complete-rng/v1",
        "source": "benchmark-copy",
        "context_id": _context_id({"game": "PLO4"}),
        "export_id": "benchmark-synthetic-v1",
        "status": "complete",
        "ev_policy": "required-for-all-actions",
        "files": hashes,
        "nodes": nodes,
    }


def _worker(source: Path, repetitions: int, mode: str, pipe: Any) -> None:
    try:
        if mode == "observed":
            result = measure(source, repetitions)
        else:
            with tempfile.TemporaryDirectory(prefix="preflop-synthetic-publication-") as directory:
                synthetic = Path(directory) / "source"
                completion = synthetic_export(source, synthetic)
                result = measure(synthetic, repetitions, completion)
        pipe.send((True, result))
    except (OSError, ValueError, RuntimeError) as error:
        pipe.send((False, str(error)))
    finally:
        pipe.close()


def _run_worker(source: Path, repetitions: int, mode: str, label: str) -> dict[str, Any]:
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=_worker, args=(source, repetitions, mode, send))
    process.start()
    send.close()
    try:
        success, result = receive.recv()
    except EOFError as error:
        raise RuntimeError(f"{label} {mode} worker exited without a result") from error
    finally:
        receive.close()
        process.join()
    if process.exitcode != 0 or not success or not isinstance(result, dict):
        raise RuntimeError(f"{label} {mode} benchmark failed: {result}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, default=Path("ranges/HU-100bb-with-limp"))
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--host-class", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        validate_output_location(args.tree, [args.output])
    except ValueError as error:
        parser.error(str(error))
    if not 1 <= args.repetitions <= 100:
        parser.error("repetitions must be 1..100")
    if sys.platform not in {"darwin", "linux"}:
        parser.error("process RSS measurement requires Linux or macOS")
    revision, dirty = code_revision()
    report: dict[str, Any] = {
        "schema": "preflopadvisor-publication-benchmark/v1",
        "revision": revision,
        "working_tree_dirty": dirty,
        "environment": {
            "os": platform.platform(),
            "machine": platform.machine(),
            "cpu_model": cpu_model(),
            "host_class": args.host_class,
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
        },
        "repetitions": args.repetitions,
        "tiers": {},
        "limitations": [
            "Observed publications have no producer completion declaration. Validated runs use 128 synthetic hands per action.",
            "RSS is the isolated worker process high-water mark before allocation tracing.",
            "Python allocation peak is measured in a separate publication and excludes native allocations.",
        ],
    }
    with tempfile.TemporaryDirectory(prefix="preflop-publication-tiers-") as directory:
        for label, source in copy_tiers(args.tree, Path(directory)).items():
            report["tiers"][label] = {}
            for mode in ("observed", "synthetic_validated"):
                report["tiers"][label][mode] = _run_worker(source, args.repetitions, mode, label)
    write_benchmark_text(args.output, json.dumps(report, indent=2) + "\n", source=args.tree)


if __name__ == "__main__":
    main()
