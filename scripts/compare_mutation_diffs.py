"""Compare archived mutmut diffs by mutant ID, ignoring hunk line offsets."""

from __future__ import annotations

import argparse
import gzip
import json
import re
from pathlib import Path

HEADER = re.compile(r"^# (preflop_[^:]+): (\S+)[ \t]*$", re.MULTILINE)


def _diff_body(text: str, matches: list[re.Match[str]], index: int) -> str:
    match = matches[index]
    end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
    body = text[match.end() : end]
    if "\n--- " not in body or "\n+++ " not in body or "\n@@ " not in body:
        raise ValueError(f"Incomplete diff for {match.group(1)}")
    return "\n".join(line for line in body.splitlines() if not line.startswith("@@ "))


def read_diffs(path: Path) -> dict[str, str]:
    """Read plain or gzip mutmut survivor diffs without interpreting their code."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as source:
        text = source.read()
    matches = list(HEADER.finditer(text))
    if not matches and text.strip():
        raise ValueError(f"No mutmut diff headers in {path}")
    result = {}
    for index, match in enumerate(matches):
        name, status = match.groups()
        if name in result or status != "survived":
            raise ValueError(f"Duplicate or non-surviving mutant: {name}")
        result[name] = _diff_body(text, matches, index)
    return result


def compare_diffs(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    """Classify matching IDs without claiming equivalent runtime behavior."""
    shared = before.keys() & after.keys()
    return {
        "same_diff": sorted(key for key in shared if before[key] == after[key]),
        "changed_diff": sorted(key for key in shared if before[key] != after[key]),
        "only_before": sorted(before.keys() - after.keys()),
        "only_after": sorted(after.keys() - before.keys()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare_diffs(read_diffs(args.before), read_diffs(args.after)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
