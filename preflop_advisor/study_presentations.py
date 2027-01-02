"""Persist raw study presentations without claiming independent evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Literal
from uuid import uuid4

from .practice_scoring import brier_loss

StudyPhase = Literal["baseline", "training", "delayed_assessment"]


def _time(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Presentation times must include a timezone")
    return moment.astimezone(timezone.utc).isoformat()


@dataclass
class StudyPresentation:
    presentation_id: str
    item_id: str
    phase: StudyPhase
    training_index: int | None
    prompted_at: str
    target_frequencies: dict[str, float]
    reference_evs_bb: dict[str, float] | None = None
    chosen_action: str | None = None
    chosen_frequencies: dict[str, float] | None = None
    answered_at: str | None = None
    feedback_at: str | None = None
    interrupted: bool = False
    selection_reason: str | None = None

    @classmethod
    def start(
        cls,
        item_id: str,
        phase: StudyPhase,
        training_index: int | None,
        targets: dict[str, float],
        now: datetime,
        reference_evs_bb: dict[str, float] | None = None,
        *,
        selection_reason: str | None = None,
    ) -> StudyPresentation:
        if not item_id or phase not in ("baseline", "training", "delayed_assessment"):
            raise ValueError("Invalid study presentation")
        brier_loss(targets, targets)
        _validate_evs(reference_evs_bb, targets)
        _validate_selection_reason(phase, selection_reason)
        return cls(
            str(uuid4()),
            item_id,
            phase,
            training_index,
            _time(now),
            dict(targets),
            dict(reference_evs_bb) if reference_evs_bb is not None else None,
            selection_reason=selection_reason,
        )

    def answer(self, action: str, frequencies: dict[str, float] | None, now: datetime) -> None:
        if self.interrupted or self.answered_at is not None or action not in self.target_frequencies:
            raise ValueError("Presentation cannot accept this answer")
        if frequencies is not None:
            brier_loss(frequencies, self.target_frequencies)
        answered_at = _time(now)
        if datetime.fromisoformat(answered_at) < datetime.fromisoformat(self.prompted_at):
            raise ValueError("Answer precedes presentation")
        self.chosen_action = action
        self.chosen_frequencies = dict(frequencies) if frequencies is not None else None
        self.answered_at = answered_at

    def feedback(self, now: datetime) -> None:
        if self.phase != "training" or self.answered_at is None:
            raise ValueError("Feedback is only recorded for answered training presentations")
        timestamp = _time(now)
        if datetime.fromisoformat(timestamp) < datetime.fromisoformat(self.answered_at):
            raise ValueError("Feedback precedes answer")
        self.feedback_at = timestamp


def validate_presentations(
    presentations: list[StudyPresentation],
    practice: list[str],
    completed: int,
    holdouts: tuple[str, ...],
    assessments: dict[str, tuple[float, float | None, float | None]],
    baselines: dict[str, tuple[float, float | None, float | None]],
) -> None:
    """Reject inconsistent saved evidence while allowing older studies without it."""
    identifiers: set[str] = set()
    answered_training: set[int] = set()
    answered_assessments: set[str] = set()
    answered_baselines: set[str] = set()
    pending = 0
    for row in presentations:
        if (
            not isinstance(row.presentation_id, str)
            or not row.presentation_id.strip()
            or row.presentation_id in identifiers
        ):
            raise ValueError("Invalid or duplicate study presentation")
        identifiers.add(row.presentation_id)
        if type(row.interrupted) is not bool:
            raise ValueError("Invalid study presentation status")
        results, seen = (
            (baselines, answered_baselines) if row.phase == "baseline" else (assessments, answered_assessments)
        )
        _validate_phase(row, practice, completed, holdouts, results, answered_training, seen)
        brier_loss(row.target_frequencies, row.target_frequencies)
        _validate_evs(row.reference_evs_bb, row.target_frequencies)
        _validate_selection_reason(row.phase, row.selection_reason)
        _validate_response(row)
        if row.answered_at is None:
            pending += not row.interrupted
    if pending > 1:
        raise ValueError("Multiple pending study presentations")


def _validate_phase(
    row: StudyPresentation,
    practice: list[str],
    completed: int,
    holdouts: tuple[str, ...],
    assessments: dict[str, tuple[float, float | None, float | None]],
    answered_training: set[int],
    answered_assessments: set[str],
) -> None:
    if row.phase == "training":
        _validate_training_phase(row, practice, completed, answered_training)
    elif row.phase in ("baseline", "delayed_assessment"):
        _validate_holdout_phase(row, holdouts, assessments, answered_assessments)
    else:
        raise ValueError("Unknown study presentation phase")


def _validate_training_phase(row: StudyPresentation, practice: list[str], completed: int, seen: set[int]) -> None:
    index = row.training_index
    if type(index) is not int or not 0 <= index < len(practice) or practice[index] != row.item_id:
        raise ValueError("Study presentation does not match the training cursor")
    if row.answered_at is not None:
        if index >= completed or index in seen:
            raise ValueError("Duplicate or unrecorded training presentation")
        seen.add(index)


def _validate_holdout_phase(
    row: StudyPresentation,
    holdouts: tuple[str, ...],
    results: dict[str, tuple[float, float | None, float | None]],
    seen: set[str],
) -> None:
    if row.training_index is not None or row.item_id not in holdouts:
        raise ValueError("Study presentation is not a holdout")
    if row.answered_at is not None:
        if row.item_id not in results or row.item_id in seen:
            raise ValueError("Duplicate or unrecorded assessment presentation")
        seen.add(row.item_id)


def _validate_response(row: StudyPresentation) -> None:
    prompted = _parse_time(row.prompted_at)
    if row.answered_at is None:
        if row.chosen_action is not None or row.chosen_frequencies is not None or row.feedback_at is not None:
            raise ValueError("Unanswered presentation contains a response")
        return
    if row.interrupted or row.chosen_action not in row.target_frequencies:
        raise ValueError("Invalid study presentation answer")
    answered = _parse_time(row.answered_at)
    if answered < prompted:
        raise ValueError("Answer precedes presentation")
    if row.chosen_frequencies is not None:
        brier_loss(row.chosen_frequencies, row.target_frequencies)
    _validate_feedback_time(row, answered)


def _validate_feedback_time(row: StudyPresentation, answered: datetime) -> None:
    if row.feedback_at is not None and (row.phase != "training" or _parse_time(row.feedback_at) < answered):
        raise ValueError("Invalid study presentation feedback")


def _validate_selection_reason(phase: StudyPhase, reason: str | None) -> None:
    if reason is not None and (phase != "training" or not isinstance(reason, str) or not reason.strip()):
        raise ValueError("Selection reasons are only recorded for training presentations")


def _parse_time(value: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
        _time(moment)
        return moment
    except (TypeError, ValueError) as error:
        raise ValueError("Invalid study presentation timestamp") from error


def _validate_evs(evs: dict[str, float] | None, targets: dict[str, float]) -> None:
    if evs is not None and (
        not isinstance(evs, dict)
        or evs.keys() != targets.keys()
        or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value)
            for value in evs.values()
        )
    ):
        raise ValueError("Study reference EVs must cover all actions with finite values")
