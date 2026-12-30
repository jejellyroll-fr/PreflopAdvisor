#!/usr/bin/env python3
"""Measure deterministic subsets of a public Monker tree at three sizes."""

from __future__ import annotations

import argparse
import shutil
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path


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
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="preflop-benchmark-tiers-") as directory:
        for label, source in copy_tiers(args.tree, Path(directory)).items():
            command = [
                sys.executable,
                str(Path(__file__).with_name("benchmark_strategy_reads.py")),
                "--tree",
                str(source),
                "--output",
                str(args.output_dir / f"{label}.json"),
                "--host-class",
                args.host_class,
                "--repetitions",
                str(args.repetitions),
                "--warm-iterations",
                str(args.warm_iterations),
                "--parallel-iterations",
                str(args.parallel_iterations),
                "--threads",
                str(args.threads),
            ]
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)  # nosec B603
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
