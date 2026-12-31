"""Measure isolated published-cache builds, reopens and point lookups."""

from __future__ import annotations

import argparse
import json
import math
import platform
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from preflop_advisor import sqlite_store
from preflop_advisor.strategy_generation import current_generation, publish_generation
from scripts.benchmark_outputs import validate_output_location, write_benchmark_text
from scripts.benchmark_strategy_reads import HAND, code_revision, corpus_fingerprint, cpu_model, summarize


def _publish_copy(source: Path, root: Path, fingerprint: str, files: list[Path]) -> tuple[Path, Path]:
    copied = root / "source"
    copied.mkdir()
    for file in files:
        shutil.copyfile(file, copied / file.name)
    if corpus_fingerprint(copied) != fingerprint or corpus_fingerprint(source) != fingerprint:
        raise RuntimeError("source changed while copying")
    repository = root / "publication"
    publish_generation(
        copied, repository, context={"game": "PLO4"}, provenance={"source": "benchmark-copy", "format": "rng"}
    )
    return repository, current_generation(repository)


def _open_store(generation: Path, samples: dict[str, list[float]], metric: str) -> sqlite_store.TreeStore:
    started = time.perf_counter_ns()
    store = sqlite_store.get_store(str(generation), ".rng")
    samples[metric].append((time.perf_counter_ns() - started) / 1_000_000)
    if store is None or store.lookup_hand("0.rng", HAND) is None:
        raise RuntimeError("published store cannot serve the representative hand")
    return store


def _measure_reads(
    repository: Path, generation: Path, repetitions: int, lookups: int, samples: dict[str, list[float]]
) -> None:
    try:
        for _ in range(repetitions):
            sqlite_store.clear_stores()
            cache = repository / "cache"
            if cache.exists():
                shutil.rmtree(cache)
            _open_store(generation, samples, "cold_build")
            sqlite_store.clear_stores()
            store = _open_store(generation, samples, "warm_reopen")
            for _ in range(lookups):
                started = time.perf_counter_ns()
                row = store.lookup_hand("0.rng", HAND)
                samples["lookup"].append((time.perf_counter_ns() - started) / 1_000_000)
                if row is None:
                    raise RuntimeError("published lookup failed")
    finally:
        sqlite_store.clear_stores()


def measure(source: Path, repetitions: int, lookups: int, host_class: str | None = None) -> dict[str, Any]:
    """Publish a private copy and measure the actual published SQLite reader."""
    if repetitions < 1 or lookups < 1:
        raise ValueError("repetitions and lookups must be positive")
    fingerprint = corpus_fingerprint(source)
    files = sorted(source.glob("*.rng"))
    if not files:
        raise ValueError("source has no range files")
    samples: dict[str, list[float]] = {"cold_build": [], "warm_reopen": [], "lookup": []}
    with tempfile.TemporaryDirectory(prefix="preflop-published-bench-") as temporary:
        repository, generation = _publish_copy(source, Path(temporary), fingerprint, files)
        _measure_reads(repository, generation, repetitions, lookups, samples)
    revision, dirty = code_revision()
    return {
        "schema": "preflopadvisor-published-cache-benchmark/v1",
        "revision": revision,
        "working_tree_dirty": dirty,
        "environment": {
            "os": platform.platform(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "cpu_model": cpu_model(),
            "host_class": host_class,
        },
        "corpus": {
            "fingerprint": fingerprint,
            "range_files": len(files),
            "range_bytes": sum(p.stat().st_size for p in files),
        },
        "settings": {"repetitions": repetitions, "lookups_per_repetition": lookups, "hand": HAND},
        "samples": {key: summarize(values) for key, values in samples.items()},
        "limitations": [
            "Publication and source copying are excluded from timings.",
            "Only the selected corpus and one representative lookup are measured.",
        ],
    }


def _validate_report(report: dict[str, Any]) -> None:
    if (
        not isinstance(report, dict)
        or report.get("schema") != "preflopadvisor-published-cache-benchmark/v1"
        or not _text(report.get("revision"))
        or report.get("working_tree_dirty") is not False
    ):
        raise ValueError("comparison requires clean revisions and identified hosts")
    environment = report.get("environment")
    if not isinstance(environment, dict) or not all(
        _text(environment.get(key)) for key in ("os", "machine", "python", "sqlite", "host_class", "cpu_model")
    ):
        raise ValueError("comparison requires complete host and software identity")
    corpus = report.get("corpus")
    if (
        not isinstance(corpus, dict)
        or not isinstance(corpus.get("fingerprint"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", corpus["fingerprint"])
        or not all(_positive_int(corpus.get(key)) for key in ("range_files", "range_bytes"))
    ):
        raise ValueError("comparison requires a complete corpus identity")
    settings = report.get("settings")
    if (
        not isinstance(settings, dict)
        or not all(_positive_int(settings.get(key)) for key in ("repetitions", "lookups_per_repetition"))
        or not _text(settings.get("hand"))
    ):
        raise ValueError("comparison requires complete measurement settings")
    samples = report.get("samples")
    if not isinstance(samples, dict) or set(samples) != {"cold_build", "warm_reopen", "lookup"}:
        raise ValueError("comparison requires all published-cache metrics")
    for metric, sample in samples.items():
        expected = settings["repetitions"] * (settings["lookups_per_repetition"] if metric == "lookup" else 1)
        if (
            not isinstance(sample, dict)
            or type(sample.get("n")) is not int
            or sample["n"] != expected
            or sample.get("unit") != "ms"
            or not _finite_nonnegative(sample.get("median"))
            or sample["median"] <= 0
            or not _finite_nonnegative(sample.get("mad"))
            or any(
                key not in sample or (sample[key] is not None and not _finite_nonnegative(sample[key]))
                for key in ("p95", "p99")
            )
        ):
            raise ValueError(f"invalid metric {metric}")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _finite_nonnegative(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, float]:
    """Return median percentage changes only for comparable clean runs."""
    for report in (before, after):
        _validate_report(report)
    for key in ("environment", "corpus", "settings"):
        if before[key] != after[key]:
            raise ValueError(f"incomparable {key}")
    changes = {
        metric: (after["samples"][metric]["median"] / before["samples"][metric]["median"] - 1) * 100
        for metric in ("cold_build", "warm_reopen", "lookup")
    }
    if not all(math.isfinite(value) for value in changes.values()):
        raise ValueError("comparison exceeds the supported numeric range")
    return changes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, default=Path("ranges/HU-100bb-with-limp"))
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--lookups", type=int, default=1000)
    parser.add_argument("--host-class", help="Operator-declared comparable host class")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        validate_output_location(args.tree, [args.output] if args.output else [])
    except ValueError as error:
        parser.error(str(error))
    if not 1 <= args.repetitions <= 100 or not 1 <= args.lookups <= 100_000:
        parser.error("repetitions must be 1..100 and lookups 1..100000")
    try:
        if args.compare:
            before, after = (json.loads(path.read_text(encoding="utf-8")) for path in args.compare)
            report = compare(before, after)
        else:
            report = measure(args.tree, args.repetitions, args.lookups, args.host_class)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    result = json.dumps(report, indent=2) + "\n"
    if args.output:
        write_benchmark_text(args.output, result, source=args.tree)
    else:
        print(result, end="")


if __name__ == "__main__":
    main()
