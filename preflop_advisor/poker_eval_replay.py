"""Opt-in replay of exact-reach analysis with a locally trusted poker-eval tool."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess  # nosec B404 - explicit local producer execution
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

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


@dataclass(frozen=True)
class ReplayEvidence:
    analysis_sha256: str
    source_sha256: str
    decision_context_hash: str
    tool_sha256: str
    scope: str = "byte_identical_producer_replay_for_supplied_artifacts"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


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


def _run_producer(command: list[str], timeout: float) -> None:
    # The user explicitly selects the trusted executable. Arguments never go through a shell.
    try:
        with tempfile.TemporaryFile() as errors:
            result = subprocess.run(  # nosec B603  # nosemgrep
                command,  # nosemgrep
                stdout=subprocess.DEVNULL,
                stderr=errors,
                timeout=timeout,
                check=False,
                shell=False,
            )
            if result.returncode:
                errors.seek(0)
                detail = errors.read(4096).decode("utf-8", errors="replace").strip()
                raise AnalysisImportError(f"producer replay failed ({result.returncode}): {detail}")
    except subprocess.TimeoutExpired as error:
        raise AnalysisImportError("producer replay timed out") from error
    except OSError as error:
        raise AnalysisImportError(f"cannot run producer replay: {error}") from error


def verify_analysis_replay(path: Path, inputs: ReplayInputs, *, timeout: float = 60) -> ReplayEvidence:
    """Recompute an exact-reach export with an explicitly selected local binary.

    This verifies reproducibility under the supplied game and context artifacts.
    It does not certify their poker semantics or the producer's algorithm.
    """
    if not 0 < timeout <= 600:
        raise ValueError("replay timeout must be between 0 and 600 seconds")
    if inputs.ev_source is not None and inputs.ev_evidence is None:
        raise ValueError("EV source requires EV evidence")
    original = inspect_analysis_jsonl(path)
    if (
        original.weight_kind != "realization_reach"
        or original.weight_semantics_status != EXACT_REACH
        or not original.context_artifacts_verified
    ):
        raise AnalysisImportError("replay requires exact reach and verified context artifact claims")
    tool_digest = _file_sha256(inputs.tool)
    with tempfile.TemporaryDirectory(prefix="preflop-analysis-replay-") as temporary:
        output = Path(temporary) / "analysis.jsonl"
        _run_producer(_replay_command(inputs, original.decision_context_hash, output), timeout)
        replayed = inspect_analysis_jsonl(output)
        if replayed.artifact_sha256 != original.artifact_sha256:
            raise AnalysisImportError("producer replay differs from the imported analysis")
        if _file_sha256(inputs.tool) != tool_digest:
            raise AnalysisImportError("producer tool changed during replay")
    return ReplayEvidence(original.artifact_sha256, original.source_sha256, original.decision_context_hash, tool_digest)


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
