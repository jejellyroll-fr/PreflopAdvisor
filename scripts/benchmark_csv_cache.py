"""Measure CSV cache builds, reopens and checksum cost using an isolated synthetic table."""

from __future__ import annotations

import argparse
import csv
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from preflop_advisor.csv_provider import CsvIndex, csv_index_digest


def measure(rows: int, repetitions: int) -> dict[str, Any]:
    """Measure real index operations without touching a user's source or cache."""
    if rows < 2 or rows % 2 or repetitions < 1:
        raise ValueError("rows must be positive and even, and repetitions must be positive")
    with tempfile.TemporaryDirectory(prefix="preflop-csv-benchmark-") as directory:
        folder = Path(directory)
        source = folder / "solution.csv"
        with source.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(("Line", "Hero", "Hand", "Action", "Freq", "EV (bb)", "Pot"))
            for _ in range(rows // 2):
                writer.writerow(("", "SB", "AhKs4h3s", "call", "60%", "1", "1"))
                writer.writerow(("", "SB", "AhKs4h3s", "fold", "40%", "0", "1"))

        def open_index() -> tuple[float, Path, bool]:
            index = CsvIndex(str(folder), chips_per_bb=100, ev_unit="bb")
            try:
                started = time.perf_counter()
                report = index.ready()
                return time.perf_counter() - started, Path(index.db_path), report.built
            finally:
                index.close()

        cold, index_path, built = open_index()
        if not built:
            raise RuntimeError("cold index was unexpectedly reused")
        warm: list[float] = []
        checksums: list[float] = []
        for _ in range(repetitions):
            elapsed, path, rebuilt = open_index()
            if rebuilt or path != index_path:
                raise RuntimeError("warm index was unexpectedly rebuilt")
            warm.append(elapsed)
            started = time.perf_counter()
            csv_index_digest(index_path)
            checksums.append(time.perf_counter() - started)
        return {
            "schema": "preflop-csv-cache-benchmark/v1",
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "rows": rows,
            "repetitions": repetitions,
            "source_bytes": source.stat().st_size,
            "index_bytes": index_path.stat().st_size,
            "cold_seconds": cold,
            "warm_seconds": warm,
            "warm_median_seconds": statistics.median(warm),
            "checksum_seconds": checksums,
            "checksum_median_seconds": statistics.median(checksums),
            "workload": "repeated two-action rows, synthetic; not a representative hand distribution",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    print(json.dumps(measure(args.rows, args.repetitions), indent=2))


if __name__ == "__main__":
    main()
