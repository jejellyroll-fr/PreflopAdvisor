#!/usr/bin/env python3
"""Compare warm decisions across two clean worktrees in alternating order."""

from __future__ import annotations

import argparse
import configparser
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
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run_order(pairs: int) -> list[str]:
    """Alternate the order of each pair to reduce ordering effects."""
    return [label for pair in range(pairs) for label in (("before", "after") if pair % 2 == 0 else ("after", "before"))]


def summarize(samples: list[dict[str, Any]]) -> dict[str, float]:
    """Report the median of independent process measurements."""
    return {
        key: statistics.median(sample[key] for sample in samples)
        for key in ("median_latency_ms", "p95_latency_ms", "cpu_ms_per_decision")
    }


def revision(root: Path) -> str:
    """Require a clean Git worktree so results identify the measured code."""
    git = shutil.which("git")
    if git is None:
        raise ValueError("git is required")
    git = str(Path(git).resolve())
    try:
        # Fixed Git commands run without a shell in the selected worktree.
        top = subprocess.run(  # nosec B603
            [git, "rev-parse", "--show-toplevel"], cwd=root, check=True, capture_output=True, text=True
        ).stdout.strip()
        status = subprocess.run(  # nosec B603
            [git, "status", "--porcelain"], cwd=root, check=True, capture_output=True, text=True
        ).stdout.strip()
        head = subprocess.run(  # nosec B603
            [git, "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"not a Git worktree: {root}") from error
    if Path(top).resolve() != root.resolve():
        raise ValueError(f"not a worktree root: {root}")
    if status:
        raise ValueError(f"worktree is dirty: {root}")
    return head


def sqlite_reader(processor: Any) -> Callable[[], list[Any]]:
    """Require a stable, complete SQLite decision on every measured read."""
    store = processor.store
    if store is None or not store.is_open:
        raise RuntimeError("SQLite store unavailable")
    original = processor._read_store_decision
    used = False
    expected: list[Any] | None = None

    def checked(*args: Any, **kwargs: Any) -> Any:
        nonlocal used
        available, results = original(*args, **kwargs)
        if not available:
            raise RuntimeError("SQLite decision fell back to files")
        used = True
        return available, results

    processor._read_store_decision = checked

    def read() -> list[Any]:
        nonlocal used, expected
        used = False
        result = processor.get_results("AhKs4h3s", [], "SB", require_complete=True)
        if not used or processor.store is not store or not store.is_open:
            raise RuntimeError("SQLite decision fell back to files")
        _require_decision(result, processor.last_diagnostic)
        if expected is None:
            expected = result
        elif result != expected:
            raise RuntimeError("decision changed during measurement")
        return cast(list[Any], result)

    return read


def _require_decision(result: list[Any], diagnostic: str | None) -> None:
    if not result or diagnostic or any(not row or not row[0] for row in result):
        raise RuntimeError(f"decision unavailable: {diagnostic}")


def _sample(root: Path, tree: Path, iterations: int, warmup: int) -> dict[str, Any]:
    # The interpreter and script are fixed by this process; all paths are separate arguments.
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "_worker",
        str(root),
        str(tree),
        str(iterations),
        str(warmup),
    ]
    env = dict(os.environ, PYTHONPATH=str(root))
    output = subprocess.check_output(command, cwd=root, env=env, text=True)  # nosec B603  # nosemgrep
    return cast(dict[str, Any], json.loads(output))


def _validate_samples(samples: list[dict[str, Any]]) -> None:
    if len({sample["settings_digest"] for sample in samples}) != 1:
        raise ValueError("reader settings differ between worktrees")
    if any(sample["decision"] != samples[0]["decision"] for sample in samples):
        raise ValueError("decisions differ between worktrees")


def worker(root: Path, tree: Path, iterations: int, warmup: int) -> dict[str, Any]:
    """Measure one isolated process using the selected worktree's reader."""
    sys.path.insert(0, str(root))
    from preflop_advisor.tree_reader_helpers import ActionProcessor

    config = configparser.ConfigParser()
    if not config.read(root / "preflop_advisor/config.ini"):
        raise ValueError("missing reader configuration")
    settings = dict(config["TreeReader"]) | {"usedatabase": "yes"}
    processor = ActionProcessor(
        ["SB", "BB"], {"folder": str(tree), "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"}, settings
    )

    read = sqlite_reader(processor)
    for _ in range(warmup):
        read()
    latencies = []
    started = time.process_time_ns()
    for _ in range(iterations):
        start = time.perf_counter_ns()
        read()
        latencies.append((time.perf_counter_ns() - start) / 1_000_000)
    cpu = (time.process_time_ns() - started) / 1_000_000
    latencies.sort()
    return {
        "median_latency_ms": statistics.median(latencies),
        "p95_latency_ms": latencies[round((len(latencies) - 1) * 0.95)],
        "cpu_ms_per_decision": cpu / iterations,
        "decision": read(),
        "settings_digest": hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest(),
    }


def compare(before: Path, after: Path, tree: Path, pairs: int, iterations: int, warmup: int) -> dict[str, Any]:
    """Run each reader with its own copy and SQLite database."""
    from scripts.benchmark_strategy_reads import corpus_fingerprint, cpu_model

    if min(pairs, iterations, warmup) < 1:
        raise ValueError("pairs, iterations and warmup must be positive")
    roots = {"before": before.resolve(), "after": after.resolve()}
    revisions = {label: revision(root) for label, root in roots.items()}
    fingerprint = corpus_fingerprint(tree)
    samples = []
    with tempfile.TemporaryDirectory(prefix="preflop-interleaved-") as directory:
        copied = Path(directory) / "tree"
        shutil.copytree(tree, copied, ignore=shutil.ignore_patterns("preflop.db", "preflop.db-*"))
        if corpus_fingerprint(copied) != fingerprint:
            raise ValueError("corpus changed during copy")
        for label in run_order(pairs):
            root = roots[label]
            with tempfile.TemporaryDirectory(dir=directory) as worker_directory:
                worker_tree = Path(worker_directory) / "tree"
                shutil.copytree(copied, worker_tree)
                sample = _sample(root, worker_tree, iterations, warmup)
            samples.append({"label": label, **sample})
    _validate_samples(samples)
    if any(revision(root) != revisions[label] for label, root in roots.items()):
        raise ValueError("a worktree changed during measurement")
    return {
        "schema": "preflopadvisor-interleaved-decisions/v1",
        "revisions": revisions,
        "environment": {
            "os": platform.platform(),
            "machine": platform.machine(),
            "cpu_model": cpu_model(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
        },
        "corpus_fingerprint": fingerprint,
        "settings": {
            "pairs": pairs,
            "iterations": iterations,
            "warmup": warmup,
            "hand": "AhKs4h3s",
            "cache_state": "isolated-warm-sqlite",
        },
        "samples": samples,
        "summary": {label: summarize([sample for sample in samples if sample["label"] == label]) for label in roots},
    }


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "_worker":
        _, _, root, tree, iterations, warmup = sys.argv
        print(json.dumps(worker(Path(root), Path(tree), int(iterations), int(warmup))))
        return
    # Importing output helpers also imports the harness package. Workers must
    # first load preflop_advisor from the selected worktree.
    from scripts.benchmark_outputs import validate_output_location, write_benchmark_text

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--tree", type=Path, default=Path("ranges/HU-100bb-with-limp"))
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--iterations", type=int, default=2000)
    parser.add_argument("--warmup", type=int, default=50)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        validate_output_location(args.tree, [args.output] if args.output else [])
    except ValueError as error:
        parser.error(str(error))
    report = compare(args.before, args.after, args.tree, args.pairs, args.iterations, args.warmup)
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        write_benchmark_text(args.output, rendered, source=args.tree)
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
