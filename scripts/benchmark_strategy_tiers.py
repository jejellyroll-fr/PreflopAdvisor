#!/usr/bin/env python3
"""Measure deterministic subsets of a public Monker tree at three sizes."""

from __future__ import annotations

import argparse
import contextlib
import multiprocessing
import os
import shutil
import tempfile
from importlib import import_module
from pathlib import Path

benchmark_strategy_reads = (
    import_module(".benchmark_strategy_reads", __package__)
    if __package__
    else import_module("benchmark_strategy_reads")
)


def copy_tiers(source: Path, destination: Path) -> dict[str, Path]:
    """Copy root-first subsets without writing to the original tree."""
    files = sorted(source.glob("*.rng"), key=lambda p: (len(p.stem.split(".")), p.name))
    if len(files) < 13 or not (source / "0.rng").is_file():
        raise ValueError("three distinct tiers require at least 13 range files including 0.rng")
    if len(files) > 512 or sum(path.stat().st_size for path in files) > 128 * 1024 * 1024:
        raise ValueError("tier generation is limited to 512 files and 128 MiB")
    tiers = {}
    for label, count in (("small", 3), ("medium", 12), ("full", len(files))):
        folder = destination / label
        folder.mkdir(parents=True)
        for path in files[:count]:
            shutil.copyfile(path, folder / path.name)
        tiers[label] = folder
    return tiers


def _run_tier(args: argparse.Namespace) -> None:
    with open(os.devnull, "w", encoding="utf-8") as output, contextlib.redirect_stdout(output):
        if benchmark_strategy_reads.run_benchmark(args):
            raise RuntimeError("benchmark failed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, default=Path("ranges/HU-100bb-with-limp"))
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--host-class", required=True)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--warm-iterations", type=int, default=1000)
    parser.add_argument("--parallel-iterations", type=int, default=800)
    parser.add_argument("--threads", type=int, default=8)
    args = parser.parse_args()
    try:
        benchmark_strategy_reads.validate_run_settings(args)
        benchmark_strategy_reads.validate_output_location(args.tree, [args.output_dir])
        benchmark_strategy_reads.validate_output_location(
            args.tree,
            [
                args.output_dir / f"{tier}.{extension}"
                for tier in ("small", "medium", "full")
                for extension in ("json", "csv")
            ],
        )
    except ValueError as error:
        parser.error(str(error))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="preflop-benchmark-tiers-") as directory:
        for label, source in copy_tiers(args.tree, Path(directory)).items():
            tier_args = argparse.Namespace(**vars(args))
            tier_args.tree = source
            tier_args.output = args.output_dir / f"{label}.json"
            tier_args.csv_output = args.output_dir / f"{label}.csv"
            process = multiprocessing.get_context("spawn").Process(target=_run_tier, args=(tier_args,))
            process.start()
            process.join()
            if process.exitcode != 0:
                raise RuntimeError(f"{label} benchmark failed with exit code {process.exitcode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
