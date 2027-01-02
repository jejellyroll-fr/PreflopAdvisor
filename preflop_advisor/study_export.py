"""Export raw study presentations for local review. This is not a pilot certificate."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path

from .practice_study import POLICIES, StudyPolicy, StudyProgress
from .strategy_generation import require_output_outside_publications


def write_study_presentations(
    destination: str | Path, arms: Mapping[StudyPolicy, StudyProgress], *, history_path: str | Path
) -> None:
    """Write all arms atomically without overwriting the history or a publication."""
    path = Path(destination).resolve()
    history = Path(history_path).resolve()
    if path in {history, *(Path(str(history) + suffix) for suffix in ("-wal", "-shm", "-journal"))}:
        raise ValueError("The export cannot replace the training history")
    require_output_outside_publications(path)
    first = _validate_arms(arms)
    document = _study_document(arms, first)
    _write_document(path, document)


def _validate_arms(arms: Mapping[StudyPolicy, StudyProgress]) -> StudyProgress:
    if set(arms) != set(POLICIES):
        raise ValueError("All study arms are required")
    if not any(arm.presentations for arm in arms.values()):
        raise ValueError("This study has no captured presentations")
    first = arms[POLICIES[0]]
    for policy in POLICIES:
        arm = arms[policy]
        # Validate persisted state before exporting, including presentation links.
        StudyProgress.from_json(arm.to_json())
        if (
            arm.policy != policy
            or arm.assignment != first.assignment
            or arm.generation_context != first.generation_context
        ):
            raise ValueError("Study arms have different assignments or generations")
    return first


def _study_document(arms: Mapping[StudyPolicy, StudyProgress], first: StudyProgress) -> dict[str, object]:
    return {
        "schema": "preflopadvisor-study-presentations/v1",
        "pilot_v2_complete": False,
        "limitations": [
            "Participant and scenario metadata are not captured",
            "Evidence references are not independently certified",
            *([] if first.assignment.baseline_required else ["Baseline presentations are not captured"]),
        ],
        "assignment": asdict(first.assignment),
        "arm_order": first.assignment.arm_order,
        "generation_context": asdict(first.generation_context) if first.generation_context else None,
        "arms": {policy: [asdict(row) for row in arms[policy].presentations] for policy in POLICIES},
    }


def _write_document(path: Path, document: dict[str, object]) -> None:
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
            temporary = output.name
            json.dump(document, output, ensure_ascii=False, allow_nan=False, indent=2)
            output.write("\n")
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
