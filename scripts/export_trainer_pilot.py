#!/usr/bin/env python3
"""Convert a captured study and operator manifest to a validated pilot export."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

from preflop_advisor.pilot_export import build_pilot_export
from preflop_advisor.strategy_generation import require_output_outside_publications


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list, bool)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return "" if value is None else value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True, help="Operator-prepared v2 manifest")
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--complete", action="store_true", help="Require complete-study validation")
    args = parser.parse_args()
    try:
        study = json.loads(args.study.read_text(encoding="utf-8"))
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        result, rows = build_pilot_export(study, manifest, complete=args.complete)
        require_output_outside_publications(args.output)
        args.output.mkdir(parents=False, exist_ok=False)
        try:
            (args.output / "manifest.json").write_text(
                json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
            )
            with (args.output / "responses.csv").open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows({key: _csv_value(value) for key, value in row.items()} for row in rows)
        except BaseException:
            for name in ("manifest.json", "responses.csv"):
                (args.output / name).unlink(missing_ok=True)
            args.output.rmdir()
            raise
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"Export failed: {error}\n")


if __name__ == "__main__":
    main()
