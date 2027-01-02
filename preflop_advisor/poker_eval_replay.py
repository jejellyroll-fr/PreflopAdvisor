"""Opt-in replay of exact-reach analysis with a locally trusted poker-eval tool."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess  # nosec B404 - explicit local producer execution
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

from .file_identity import read_is_current, read_version
from .poker_eval_analysis import AnalysisImportError, inspect_analysis_jsonl

EXACT_REACH = "exact_traversal_for_supplied_game_and_context_artifacts_verified"


@dataclass(frozen=True)
class ReplayInputs:
    tool: Path
    solution: Path
    metadata: Path
    contexts: Path
    context_artifacts: Path
    reach_game: Path
    ev_evidence: Path | None = None
    ev_source: Path | None = None

    @classmethod
    def from_directory(cls, directory: Path, tool: Path) -> ReplayInputs:
        """Select a local bundle without executing anything from its contents."""
        ev = directory / "ev-evidence.tsv"
        source = directory / "ev-source.bin"
        return cls(
            tool,
            directory / "solution.pe_sol",
            directory / "metadata.csv",
            directory / "contexts.csv",
            directory / "context-artifacts.tsv",
            directory / "reach-game.tsv",
            ev if ev.is_file() else None,
            source if source.is_file() else None,
        )


@dataclass(frozen=True)
class ReplayEvidence:
    analysis_sha256: str
    source_sha256: str
    decision_context_hash: str
    tool_sha256: str
    scope: str = "byte_identical_producer_replay_for_supplied_artifacts"
    input_sha256: tuple[tuple[str, str], ...] = ()


def _verified_digest(path: Path, cancelled: Callable[[], bool] | None, output: BinaryIO | None = None) -> str:
    """Hash the same stable bytes that are optionally copied for replay."""
    if cancelled is not None and cancelled():
        raise InterruptedError("producer replay cancelled")
    path_before = path.stat()
    version_before = read_version(path)
    digest = hashlib.sha256()
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        for block in iter(lambda: source.read(1024 * 1024), b""):
            if cancelled is not None and cancelled():
                raise InterruptedError("producer replay cancelled")
            digest.update(block)
            if output is not None:
                output.write(block)
        after = os.fstat(source.fileno())
    if not read_is_current(
        path, path_before, before, after, digest.hexdigest(), cancelled, version_before=version_before
    ):
        raise AnalysisImportError(f"producer input changed while reading: {path}")
    return digest.hexdigest()


def _file_sha256(path: Path, cancelled: Callable[[], bool] | None = None) -> str:
    return _verified_digest(path, cancelled)


def _input_digests(inputs: ReplayInputs, cancelled: Callable[[], bool] | None) -> tuple[tuple[str, str], ...]:
    return tuple((name, _file_sha256(path, cancelled)) for name, path in _input_files(inputs) if path is not None)


def _input_files(inputs: ReplayInputs) -> tuple[tuple[str, Path | None], ...]:
    return (
        ("solution", inputs.solution),
        ("metadata", inputs.metadata),
        ("contexts", inputs.contexts),
        ("context_artifacts", inputs.context_artifacts),
        ("reach_game", inputs.reach_game),
        ("ev_evidence", inputs.ev_evidence),
        ("ev_source", inputs.ev_source),
    )


def _snapshot_inputs(
    inputs: ReplayInputs, directory: Path, cancelled: Callable[[], bool] | None
) -> tuple[ReplayInputs, tuple[tuple[str, str], ...]]:
    """Copy producer inputs while hashing the exact bytes that will be replayed."""
    copies: dict[str, Path] = {}
    digests = []
    for name, source in _input_files(inputs):
        if source is None:
            continue
        if cancelled is not None and cancelled():
            raise InterruptedError("producer replay cancelled")
        destination = directory / name
        if source.resolve() == destination.resolve():
            raise AnalysisImportError("replay snapshot must be separate from its source")
        with destination.open("wb") as writer:
            digest = _verified_digest(source, cancelled, writer)
        copies[name] = destination
        digests.append((name, digest))
    return ReplayInputs(
        inputs.tool,
        copies["solution"],
        copies["metadata"],
        copies["contexts"],
        copies["context_artifacts"],
        copies["reach_game"],
        copies.get("ev_evidence"),
        copies.get("ev_source"),
    ), tuple(digests)


def _run_producer(
    command: list[str], timeout: float, cancelled: Callable[[], bool] | None, *, cwd: Path | None = None
) -> None:
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as errors:
        # The user selects the trusted executable. No shell is used.
        discard = subprocess.DEVNULL
        process = subprocess.Popen(command, stdout=discard, stderr=errors, cwd=cwd, shell=False)  # nosec B603  # nosemgrep
        try:
            while True:
                if cancelled is not None and cancelled():
                    raise InterruptedError("producer replay cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AnalysisImportError("producer replay timed out")
                try:
                    result = process.wait(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if result:
                errors.seek(0)
                detail = errors.read(4096).decode("utf-8", errors="replace").strip()
                raise AnalysisImportError(f"producer replay failed ({result}): {detail}")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def _validate_replay_inputs(inputs: ReplayInputs, timeout: float) -> None:
    if not 0 < timeout <= 600:
        raise ValueError("replay timeout must be between 0 and 600 seconds")
    if inputs.ev_source is not None and inputs.ev_evidence is None:
        raise ValueError("EV source requires EV evidence")


def _replay_command(inputs: ReplayInputs, context: str, output: Path) -> list[str]:
    command = [
        str(inputs.tool.resolve()),
        "--solution",
        str(inputs.solution.resolve()),
        "--metadata",
        str(inputs.metadata.resolve()),
        "--contexts",
        str(inputs.contexts.resolve()),
        "--context-artifacts",
        str(inputs.context_artifacts.resolve()),
        "--reach-game",
        str(inputs.reach_game.resolve()),
        "--analysis-context",
        context,
        "--analysis-jsonl",
        str(output),
    ]
    if inputs.ev_evidence is not None:
        command.extend(("--ev-evidence", str(inputs.ev_evidence.resolve())))
    if inputs.ev_source is not None:
        command.extend(("--ev-source", str(inputs.ev_source.resolve())))
    return command


def verify_analysis_replay(
    path: Path, inputs: ReplayInputs, *, timeout: float = 60, cancelled: Callable[[], bool] | None = None
) -> ReplayEvidence:
    """Recompute exact reach with a user-selected trusted local binary.


    Replay does not certify poker semantics or the producer's algorithm.
    """
    _validate_replay_inputs(inputs, timeout)
    original = inspect_analysis_jsonl(path, cancelled=cancelled)
    if (
        original.weight_kind != "realization_reach"
        or original.weight_semantics_status != EXACT_REACH
        or not original.context_artifacts_verified
    ):
        raise AnalysisImportError("replay requires exact reach and verified context artifact claims")
    tool_digest = _file_sha256(inputs.tool, cancelled)
    with tempfile.TemporaryDirectory(prefix="preflop-analysis-replay-") as temporary:
        directory = Path(temporary)
        snapshot, input_digests = _snapshot_inputs(inputs, directory, cancelled)
        output = directory / "analysis.jsonl"
        command = _replay_command(snapshot, original.decision_context_hash, output)
        try:
            # Manifest artifact paths are interpreted relative to the original working directory.
            # The producer verifies each artifact against the hashes in the copied contexts.
            _run_producer(command, timeout, cancelled, cwd=inputs.context_artifacts.resolve().parent)
        except InterruptedError:
            raise
        except OSError as error:
            raise AnalysisImportError(f"cannot run producer replay: {error}") from error
        replayed = inspect_analysis_jsonl(output, cancelled=cancelled)
        if replayed.artifact_sha256 != original.artifact_sha256:
            raise AnalysisImportError("producer replay differs from the imported analysis")
        if _file_sha256(inputs.tool, cancelled) != tool_digest:
            raise AnalysisImportError("producer tool changed during replay")
        if _input_digests(inputs, cancelled) != input_digests:
            raise AnalysisImportError("producer inputs changed during replay")
    return ReplayEvidence(
        original.artifact_sha256,
        original.source_sha256,
        original.decision_context_hash,
        tool_digest,
        input_sha256=input_digests,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", type=Path)
    for name in ("tool", "solution", "metadata", "contexts", "context-artifacts", "reach-game"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--ev-evidence", type=Path)
    parser.add_argument("--ev-source", type=Path)
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    inputs = ReplayInputs(
        args.tool,
        args.solution,
        args.metadata,
        args.contexts,
        args.context_artifacts,
        args.reach_game,
        args.ev_evidence,
        args.ev_source,
    )
    try:
        evidence = verify_analysis_replay(args.analysis, inputs, timeout=args.timeout)
    except (ValueError, OSError) as error:
        parser.exit(1, f"replay failed: {error}\n")
    print(json.dumps(asdict(evidence), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
