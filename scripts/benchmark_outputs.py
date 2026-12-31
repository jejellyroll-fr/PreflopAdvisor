"""Safe destinations for local benchmark reports."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO, cast

from preflop_advisor.strategy_generation import require_output_outside_publications


def validate_output_location(source: Path | None, outputs: list[Path]) -> None:
    """Reject source trees and published generations, including through aliases."""
    root = source.resolve() if source is not None else None
    for path in outputs:
        if root is not None and path.resolve().is_relative_to(root):
            raise ValueError("benchmark output must be outside the source tree")
        require_output_outside_publications(path)
        # Also protect an output directory that is itself a generation.
        require_output_outside_publications(path / ".benchmark-output")


@contextmanager
def benchmark_output(path: Path, *, source: Path | None = None, newline: str | None = None) -> Iterator[TextIO]:
    """Replace the destination atomically so hard links cannot modify source files."""
    validate_output_location(source, [path])
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline=newline, dir=path.parent, delete=False
        ) as out:
            temporary = Path(out.name)
            yield cast(TextIO, out)
        validate_output_location(source, [path])
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_benchmark_text(path: Path, text: str, *, source: Path | None = None) -> None:
    with benchmark_output(path, source=source) as output:
        output.write(text)
