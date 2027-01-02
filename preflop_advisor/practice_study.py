"""Reproducible, equal-budget practice studies with blind delayed holdouts.

This module describes a study; it does not claim that a schedule improves learning.
Each arm gets the same training budget and the same family-level holdout. Fixed and
random schedules are materialized from a seed. Adaptive schedules choose from the
recorded outcomes within that arm, and persist their cursor and outcomes so a stopped
session can resume without changing its future choices.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import permutations
from typing import Literal

from .pilot_cohort import pilot_holdout_families, pilot_practice_pool, validate_pilot_splits
from .practice_scoring import mix_total_variation
from .study_presentations import StudyPhase, StudyPresentation, validate_presentations

StudyPolicy = Literal["fixed", "random", "adaptive"]
POLICIES: tuple[StudyPolicy, ...] = ("fixed", "random", "adaptive")
DEFAULT_HOLDOUT_SHARE = 0.2
DEFAULT_DELAY = timedelta(days=1)
ADAPTIVE_EXPLORATION_WEIGHT = 0.25


@dataclass(frozen=True)
class StudyCandidate:
    """One eligible practice item and the family used to isolate the holdout."""

    item_id: str
    family: str
    scenario_id: str | None = None


@dataclass(frozen=True)
class StudyGenerationContext:
    """The publication and provider used to produce a resumable study."""

    generation_id: str
    manifest_digest: str
    context_id: str
    source: str
    provider_directory: str
    validator_status: str
    source_complete: bool
    economic_context_verified: bool = False

    def __post_init__(self) -> None:
        values = (
            self.generation_id,
            self.manifest_digest,
            self.context_id,
            self.provider_directory,
            self.validator_status,
        )
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("Study generation context is incomplete")
        if (
            not isinstance(self.source, str)
            or type(self.source_complete) is not bool
            or type(self.economic_context_verified) is not bool
        ):
            raise ValueError("Study generation context is invalid")
        if len(self.manifest_digest) != 64 or any(c not in "0123456789abcdef" for c in self.manifest_digest):
            raise ValueError("Study generation manifest digest is invalid")


@dataclass(frozen=True)
class StudyAssignment:
    """The shared cohort split and equal budget for every schedule arm."""

    seed: int
    budget: int
    practice_ids: tuple[str, ...]
    holdout_ids: tuple[str, ...]
    assessment_delay_seconds: int
    baseline_required: bool = False
    scenario_by_item: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        _validate_assignment(self)

    @property
    def arm_order(self) -> tuple[StudyPolicy, ...]:
        """Assign one of the six arm orders from the saved seed."""
        return tuple(permutations(POLICIES))[self.seed % 6]

    @classmethod
    def create(
        cls,
        candidates: tuple[StudyCandidate, ...],
        *,
        seed: int,
        budget: int,
        holdout_share: float = DEFAULT_HOLDOUT_SHARE,
        assessment_delay: timedelta = DEFAULT_DELAY,
        baseline_required: bool = False,
    ) -> StudyAssignment:
        """Split whole families once so every arm uses the same unseen holdout.

        At least two families are required. The split is deterministic for the supplied
        seed and puts at least one family on each side while preserving all candidates.
        """
        families = _validated_families(candidates, budget, holdout_share, assessment_delay)
        count = min(len(families) - 1, max(1, round(len(families) * holdout_share)))
        # B311 is suppressed: this seeded draw is for reproducible study assignment only.
        holdout_families = set(random.Random(seed).sample(families, count))  # nosec B311
        practice_ids = tuple(sorted(item.item_id for item in candidates if item.family not in holdout_families))
        holdout_ids = tuple(sorted(item.item_id for item in candidates if item.family in holdout_families))
        return cls(
            seed=seed,
            budget=budget,
            practice_ids=practice_ids,
            holdout_ids=holdout_ids,
            assessment_delay_seconds=int(assessment_delay.total_seconds()),
            baseline_required=baseline_required,
        )

    @classmethod
    def create_pilot(cls, candidates: tuple[StudyCandidate, ...], *, seed: int, budget: int) -> StudyAssignment:
        """Create a blind, family-isolated assignment covering all pilot scenarios."""
        _validated_families(candidates, budget, DEFAULT_HOLDOUT_SHARE, DEFAULT_DELAY)
        if budget < 3:
            raise ValueError("The pilot requires at least three training items per arm")
        triples = tuple((item.item_id, item.family, item.scenario_id) for item in candidates)
        held = pilot_holdout_families(triples, seed, DEFAULT_HOLDOUT_SHARE)
        practice = tuple(sorted(item.item_id for item in candidates if item.family not in held))
        holdout = tuple(sorted(item.item_id for item in candidates if item.family in held))
        scenarios = tuple(
            sorted((item.item_id, item.scenario_id) for item in candidates if item.scenario_id is not None)
        )
        return cls(seed, budget, practice, holdout, int(DEFAULT_DELAY.total_seconds()), True, scenarios)

    def practice_pool(self, attempt: int) -> tuple[str, ...]:
        if not self.scenario_by_item:
            return self.practice_ids
        return pilot_practice_pool(self.scenario_by_item, self.practice_ids, self.seed, attempt)


@dataclass
class StudyProgress:
    """Restartable state for one policy arm of a study assignment."""

    assignment: StudyAssignment
    policy: StudyPolicy
    scheduled_ids: tuple[str, ...]
    presented_ids: list[str] = field(default_factory=list)
    losses_bb: list[float] = field(default_factory=list)
    frequency_brier_scores: list[float | None] = field(default_factory=list)
    mix_tv_scores: list[float | None] = field(default_factory=list)
    completed_at: str | None = None
    assessment_results: dict[str, tuple[float, float | None, float | None]] = field(default_factory=dict)
    mix_counts_by_item: dict[str, dict[str, int]] = field(default_factory=dict)
    generation_context: StudyGenerationContext | None = None
    presentations: list[StudyPresentation] = field(default_factory=list)
    baseline_results: dict[str, tuple[float, float | None, float | None]] = field(default_factory=dict)

    def next_baseline_item_id(self) -> str | None:
        """Return the next seeded blind holdout, before any training begins."""
        if not self.assignment.baseline_required:
            return None
        return next((item for item in self.baseline_order() if item not in self.baseline_results), None)

    def baseline_order(self) -> tuple[str, ...]:
        ids = list(self.assignment.holdout_ids)
        random.Random(self.assignment.seed ^ 0xB45E).shuffle(ids)  # nosec B311
        return tuple(ids)

    def record_baseline(
        self,
        item_id: str,
        loss_bb: float,
        *,
        frequency_brier: float | None = None,
        answered_at: datetime | None = None,
    ) -> None:
        """Record one blind baseline response without exposing its feedback."""
        _answer_time(answered_at)
        if item_id != self.next_baseline_item_id() or self.presented_ids:
            raise ValueError("Baseline item is unavailable or training has already started")
        _validate_response_scores(loss_bb, frequency_brier, None)
        self.baseline_results[item_id] = (loss_bb, frequency_brier, None)

    def interrupt_presentations(self) -> None:
        """Retain unanswered prompts as interruptions, including after a restart."""
        for row in self.presentations:
            if row.answered_at is None:
                row.interrupted = True

    def present(
        self,
        item_id: str,
        phase: StudyPhase,
        targets: dict[str, float],
        now: datetime,
        reference_evs_bb: dict[str, float] | None = None,
    ) -> StudyPresentation:
        index = self.completed if phase == "training" else None
        self._check_presentation(item_id, phase, now)
        reason = self.selection_reason(item_id) if phase == "training" else None
        row = StudyPresentation.start(item_id, phase, index, targets, now, reference_evs_bb, selection_reason=reason)
        self.interrupt_presentations()
        self.presentations.append(row)
        return row

    def _check_presentation(self, item_id: str, phase: StudyPhase, now: datetime) -> None:
        if phase == "training":
            if self.next_baseline_item_id() is not None:
                raise ValueError("Complete the blind baseline before training")
            if len(self.presented_ids) != self.completed + 1 or self.presented_ids[-1] != item_id:
                raise ValueError("Presentation does not match the pending training item")
        elif phase == "baseline":
            if item_id != self.next_baseline_item_id() or self.presented_ids:
                raise ValueError("Baseline item is unavailable")
        elif item_id not in self.assessment_ids(now) or item_id in self.assessment_results:
            raise ValueError("Presentation is not an available assessment item")

    def selection_reason(self, item_id: str) -> str:
        prior = tuple(loss for selected, loss in zip(self.presented_ids, self.losses_bb) if selected == item_id)
        reason = study_selection_reason(self.policy, prior)
        if self.assignment.scenario_by_item:
            scenario = dict(self.assignment.scenario_by_item)[item_id]
            return f"{reason} Scenario rotation · {scenario}."
        return reason

    def presentation(self, presentation_id: str) -> StudyPresentation:
        for row in reversed(self.presentations):
            if row.presentation_id == presentation_id:
                return row
        raise ValueError("Unknown study presentation")

    @classmethod
    def start(cls, assignment: StudyAssignment, policy: StudyPolicy) -> StudyProgress:
        if policy not in POLICIES:
            raise ValueError(f"Unknown study policy: {policy}")
        scheduled = _initial_schedule(assignment, policy)
        return cls(assignment=assignment, policy=policy, scheduled_ids=scheduled)

    @property
    def completed(self) -> int:
        return len(self.losses_bb)

    @property
    def metric_summary(self) -> dict[str, tuple[int, float | None]]:
        """Eligible denominator and mean for each separately defined study metric."""
        return {
            "economic_loss_bb": (len(self.losses_bb), _mean(self.losses_bb)),
            "frequency_brier": _defined_summary(self.frequency_brier_scores),
            "mix_total_variation": _defined_summary(self.mix_tv_scores),
        }

    def next_item_id(self) -> str | None:
        """Return the next item, keeping an unanswered item stable across restarts."""
        if self.next_baseline_item_id() is not None:
            return None
        if len(self.presented_ids) > self.completed:
            return self.presented_ids[-1]
        if self.completed == self.assignment.budget:
            return None
        if self.policy != "adaptive":
            item_id = self.scheduled_ids[self.completed]
        else:
            item_id = self._adaptive_item_id(self.completed)
        self.presented_ids.append(item_id)
        return item_id

    def assessment_ids(self, now: datetime) -> tuple[str, ...]:
        """Return held-out IDs only after training completion and the blind delay."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Assessment time must include a timezone")
        if self.completed_at is None:
            return ()
        available_at = datetime.fromisoformat(self.completed_at) + timedelta(
            seconds=self.assignment.assessment_delay_seconds
        )
        if now.astimezone(timezone.utc) < available_at:
            return ()
        return self.assignment.holdout_ids

    def next_assessment_item_id(self, now: datetime) -> str | None:
        """Return the next unscored blind item after the holdout becomes available."""
        return next((item_id for item_id in self.assessment_ids(now) if item_id not in self.assessment_results), None)

    @property
    def assessment_summary(self) -> dict[str, tuple[int, float | None]]:
        """Eligible denominator and mean for the separate delayed assessment."""
        rows = list(self.assessment_results.values())
        return {
            "economic_loss_bb": (len(rows), _mean([loss for loss, _, _ in rows])),
            "frequency_brier": _defined_summary([brier for _, brier, _ in rows]),
            "mix_total_variation": _defined_summary([mix for _, _, mix in rows]),
        }

    def record(
        self,
        loss_bb: float,
        *,
        frequency_brier: float | None = None,
        mix_tv: float | None = None,
        item_id: str | None = None,
        chosen_action: str | None = None,
        target_frequencies: Mapping[str, float] | None = None,
        answered_at: datetime | None = None,
    ) -> None:
        """Record one response and any separately eligible frequency/mix scores."""
        if self.next_baseline_item_id() is not None:
            raise ValueError("Complete the blind baseline before training")
        _validate_response_cursor(self)
        _validate_response_scores(loss_bb, frequency_brier, mix_tv)
        moment = _answer_time(answered_at)
        if (chosen_action is None) != (target_frequencies is None):
            raise ValueError("A repeated-choice score needs both an action and target frequencies")
        if chosen_action is not None and target_frequencies is not None:
            selected_id = item_id or self.presented_ids[-1]
            if selected_id != self.presented_ids[-1]:
                raise ValueError("Repeated-choice score must name the current study item")
            counts = self.mix_counts_by_item.get(selected_id, {action: 0 for action in target_frequencies})
            if counts.keys() != target_frequencies.keys():
                raise ValueError("Repeated-choice targets changed for one study item")
            if chosen_action not in counts:
                raise ValueError("Repeated choice must name a legal action")
            next_counts = dict(counts)
            next_counts[chosen_action] += 1
            mix_tv = mix_total_variation(target_frequencies, next_counts)
            self.mix_counts_by_item[selected_id] = next_counts
        self.losses_bb.append(loss_bb)
        self.frequency_brier_scores.append(frequency_brier)
        self.mix_tv_scores.append(mix_tv)
        if self.completed == self.assignment.budget:
            self.completed_at = moment.astimezone(timezone.utc).isoformat(timespec="seconds")

    def record_assessment(
        self,
        item_id: str,
        loss_bb: float,
        *,
        frequency_brier: float | None = None,
        mix_tv: float | None = None,
        answered_at: datetime | None = None,
    ) -> None:
        """Record one delayed response, refusing training or not-yet-blind items."""
        moment = _answer_time(answered_at)
        if item_id not in self.assessment_ids(moment):
            raise ValueError("Assessment item is not available in the blind holdout")
        if item_id in self.assessment_results:
            raise ValueError("Assessment item has already been answered")
        _validate_response_scores(loss_bb, frequency_brier, mix_tv)
        self.assessment_results[item_id] = (loss_bb, frequency_brier, mix_tv)

    def _adaptive_item_id(self, attempt: int) -> str:
        counts = {item_id: 0 for item_id in self.assignment.practice_ids}
        losses = {item_id: 0.0 for item_id in self.assignment.practice_ids}
        for item_id, loss in zip(self.presented_ids, self.losses_bb):
            counts[item_id] += 1
            losses[item_id] += loss
        return _adaptive_draw(self.assignment, attempt, counts, losses)

    def to_json(self) -> str:
        """Serialize complete resumable state in a stable, versioned JSON shape."""
        return json.dumps(
            {
                "version": 1,
                "assignment": {
                    "seed": self.assignment.seed,
                    "budget": self.assignment.budget,
                    "practice_ids": list(self.assignment.practice_ids),
                    "holdout_ids": list(self.assignment.holdout_ids),
                    "assessment_delay_seconds": self.assignment.assessment_delay_seconds,
                    "baseline_required": self.assignment.baseline_required,
                    "scenario_by_item": self.assignment.scenario_by_item,
                },
                "policy": self.policy,
                "scheduled_ids": list(self.scheduled_ids),
                "presented_ids": self.presented_ids,
                "losses_bb": self.losses_bb,
                "frequency_brier_scores": self.frequency_brier_scores,
                "mix_tv_scores": self.mix_tv_scores,
                "completed_at": self.completed_at,
                "assessment_results": {
                    item_id: [loss, brier, mix]
                    for item_id, (loss, brier, mix) in sorted(self.assessment_results.items())
                },
                "mix_counts_by_item": self.mix_counts_by_item,
                "generation_context": asdict(self.generation_context) if self.generation_context else None,
                "presentations": [asdict(row) for row in self.presentations],
                "baseline_results": {key: list(value) for key, value in self.baseline_results.items()},
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, payload: str) -> StudyProgress:
        """Restore a plan and reject malformed or internally inconsistent state."""
        try:
            progress = _parse_study_progress(json.loads(payload))
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError("Study state is malformed") from error
        if progress.policy not in POLICIES:
            raise ValueError("Study state has an unknown policy")
        _validate_progress(progress)
        return progress


@dataclass(frozen=True)
class StudyComparison:
    """Measured per-arm outcomes with explicit metric eligibility denominators."""

    budget: int
    holdout_ids: tuple[str, ...]
    metrics_by_policy: dict[StudyPolicy, dict[str, tuple[int, float | None]]]

    @classmethod
    def from_arms(cls, arms: dict[StudyPolicy, StudyProgress]) -> StudyComparison:
        """Compare only complete arms from one identical, equal-budget assignment."""
        assignment = _comparison_assignment(arms)
        if any(progress.completed != assignment.budget or progress.completed_at is None for progress in arms.values()):
            raise ValueError("Every study arm must complete its equal training budget")
        return cls(
            budget=assignment.budget,
            holdout_ids=assignment.holdout_ids,
            metrics_by_policy={policy: progress.metric_summary for policy, progress in arms.items()},
        )

    @classmethod
    def from_delayed_assessments(cls, arms: dict[StudyPolicy, StudyProgress]) -> StudyComparison:
        """Compare only arms with every shared blind item answered after its delay."""
        assignment = _comparison_assignment(arms)
        if any(progress.completed != assignment.budget for progress in arms.values()):
            raise ValueError("Every study arm must complete its equal training budget")
        if any(set(progress.assessment_results) != set(assignment.holdout_ids) for progress in arms.values()):
            raise ValueError("Every study arm must complete the shared delayed assessment")
        return cls(
            budget=assignment.budget,
            holdout_ids=assignment.holdout_ids,
            metrics_by_policy={policy: progress.assessment_summary for policy, progress in arms.items()},
        )


def _comparison_assignment(arms: dict[StudyPolicy, StudyProgress]) -> StudyAssignment:
    if set(arms) != set(POLICIES):
        raise ValueError("A study comparison needs fixed, random, and adaptive arms")
    if any(progress.policy != policy for policy, progress in arms.items()):
        raise ValueError("Study arm keys must match their policies")
    assignments = {progress.assignment for progress in arms.values()}
    if len(assignments) != 1:
        raise ValueError("Study arms must share one assignment and budget")
    contexts = {progress.generation_context for progress in arms.values()}
    if len(contexts) != 1 or None in contexts:
        raise ValueError("Study arms must share one verified generation context")
    context = next(iter(contexts))
    if context is None or not context.source_complete or not context.economic_context_verified:
        raise ValueError("Study comparison requires a complete published generation")
    return next(iter(assignments))


def _validate_assignment(assignment: StudyAssignment) -> None:
    _validate_assignment_id_types(assignment)
    _validate_assignment_id_sets(assignment)
    _validate_assignment_limits(assignment)
    if assignment.scenario_by_item:
        validate_pilot_splits(assignment.scenario_by_item, assignment.practice_ids, assignment.holdout_ids)
        if not assignment.baseline_required or assignment.budget < 3:
            raise ValueError("Pilot assignments require a blind baseline and at least three training items")


def _validate_assignment_id_types(assignment: StudyAssignment) -> None:
    sides = assignment.practice_ids, assignment.holdout_ids
    if not isinstance(assignment.practice_ids, tuple) or not isinstance(assignment.holdout_ids, tuple):
        raise TypeError("Study assignment IDs must be immutable tuples")
    if any(not isinstance(item_id, str) or not item_id for side in sides for item_id in side):
        raise ValueError("Study assignment IDs must be nonempty strings")


def _validate_assignment_id_sets(assignment: StudyAssignment) -> None:
    if not assignment.practice_ids or not assignment.holdout_ids:
        raise ValueError("A study needs practice items and held-out items")
    if len(set(assignment.practice_ids)) != len(assignment.practice_ids):
        raise ValueError("Practice assignment IDs must be unique")
    if len(set(assignment.holdout_ids)) != len(assignment.holdout_ids):
        raise ValueError("Holdout assignment IDs must be unique")
    if set(assignment.practice_ids) & set(assignment.holdout_ids):
        raise ValueError("Practice and holdout items must be disjoint")


def _validate_assignment_limits(assignment: StudyAssignment) -> None:
    if assignment.budget < 1:
        raise ValueError("A study budget must be positive")
    if not isinstance(assignment.assessment_delay_seconds, int) or assignment.assessment_delay_seconds < 0:
        raise ValueError("The assessment delay cannot be negative")
    if type(assignment.baseline_required) is not bool:
        raise ValueError("The baseline requirement must be a boolean")


def _validated_families(
    candidates: tuple[StudyCandidate, ...], budget: int, holdout_share: float, assessment_delay: timedelta
) -> list[str]:
    _validate_study_parameters(budget, holdout_share, assessment_delay)
    _validate_candidates(candidates)
    families = sorted({item.family for item in candidates})
    if len(families) < 2:
        raise ValueError("A family-level holdout needs at least two families")
    return families


def _validate_study_parameters(budget: int, holdout_share: float, assessment_delay: timedelta) -> None:
    if budget < 1:
        raise ValueError("A study budget must be positive")
    if not math.isfinite(holdout_share) or not 0.0 < holdout_share < 1.0:
        raise ValueError("The holdout share must be between zero and one")
    if assessment_delay.total_seconds() < 0:
        raise ValueError("The assessment delay cannot be negative")


def _validate_candidates(candidates: tuple[StudyCandidate, ...]) -> None:
    if not candidates or any(
        not isinstance(item.item_id, str) or not item.item_id or not isinstance(item.family, str) or not item.family
        for item in candidates
    ):
        raise ValueError("Candidate family and item IDs must be nonempty strings")
    candidate_ids = [item.item_id for item in candidates]
    if len(set(candidate_ids)) != len(candidate_ids):
        raise ValueError("Study candidate IDs must be unique")


def study_selection_reason(policy: StudyPolicy, prior_losses: tuple[float, ...] = ()) -> str:
    """Describe the actual schedule without revealing the strategy reference."""
    if policy == "adaptive":
        detail = (
            f"prior attempts: {len(prior_losses)}, mean loss {sum(prior_losses) / len(prior_losses):.2f} bb"
            if prior_losses
            else "no prior attempts for this item"
        )
        return f"Adaptive schedule · seeded sampling weighted by prior loss and exploration · {detail}."
    if policy == "fixed":
        return "Fixed schedule · seeded rotation through the practice items."
    return "Random schedule · seeded uniform sampling with replacement."


def _initial_schedule(assignment: StudyAssignment, policy: StudyPolicy) -> tuple[str, ...]:
    if policy == "adaptive":
        return ()
    if assignment.scenario_by_item:
        return _pilot_schedule(assignment, policy)
    if policy == "fixed":
        pool = list(assignment.practice_ids)
        offset = random.Random(assignment.seed).randrange(len(pool))  # nosec B311
        pool = pool[offset:] + pool[:offset]
        return tuple(pool[index % len(pool)] for index in range(assignment.budget))
    source = random.Random(assignment.seed)  # nosec B311
    return tuple(source.choice(assignment.practice_ids) for _ in range(assignment.budget))


def _pilot_schedule(assignment: StudyAssignment, policy: StudyPolicy) -> tuple[str, ...]:
    source = random.Random(assignment.seed)  # nosec B311
    schedule = []
    for attempt in range(assignment.budget):
        pool = assignment.practice_pool(attempt)
        if policy == "fixed":
            offset = assignment.seed % len(pool)
            schedule.append(pool[(offset + attempt // 3) % len(pool)])
        else:
            schedule.append(source.choice(pool))
    return tuple(schedule)


def _adaptive_draw(assignment: StudyAssignment, attempt: int, counts: dict[str, int], losses: dict[str, float]) -> str:
    pool = assignment.practice_pool(attempt)
    weights = [ADAPTIVE_EXPLORATION_WEIGHT + losses[item_id] / max(1, counts[item_id]) for item_id in pool]
    # B311 is suppressed: deterministic seeded choices support reproducible studies.
    return random.Random(assignment.seed + attempt).choices(  # nosec B311
        pool, weights=weights, k=1
    )[0]


def _validate_response_cursor(progress: StudyProgress) -> None:
    if len(progress.presented_ids) != progress.completed + 1:
        raise ValueError("Select the next study item before recording its result")


def _validate_response_scores(loss_bb: float, frequency_brier: float | None, mix_tv: float | None) -> None:
    if not math.isfinite(loss_bb) or loss_bb < 0.0:
        raise ValueError("Study loss must be a finite nonnegative number of big blinds")
    if frequency_brier is not None and not _valid_score(frequency_brier, 2.0):
        raise ValueError("Frequency Brier scores must be finite values from zero to two")
    if mix_tv is not None and not _valid_score(mix_tv, 1.0):
        raise ValueError("Mix total variation scores must be finite values from zero to one")


def _answer_time(answered_at: datetime | None) -> datetime:
    moment = answered_at or datetime.now(timezone.utc)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Study answer time must include a timezone")
    return moment.astimezone(timezone.utc)


def _parse_study_progress(raw: object) -> StudyProgress:
    if not isinstance(raw, dict):
        raise TypeError("Study state must be a JSON object")
    if raw["version"] != 1:
        raise ValueError("Unsupported study state version")
    assessments = _parse_score_rows(raw.get("assessment_results", {}))
    baselines = _parse_score_rows(raw.get("baseline_results", {}))
    raw_mix_counts = raw.get("mix_counts_by_item", {})
    if not isinstance(raw_mix_counts, dict):
        raise TypeError("Study assessment and mix counts must be JSON objects")
    mix_counts: dict[str, dict[str, int]] = {}
    for item_id, counts in raw_mix_counts.items():
        if not isinstance(counts, dict):
            raise TypeError("Study choice counts must be JSON objects")
        if any(isinstance(count, bool) or not isinstance(count, int) for count in counts.values()):
            raise TypeError("Study choice counts must be integers")
        mix_counts[str(item_id)] = {str(action): count for action, count in counts.items()}
    source = raw["assignment"]
    assignment = StudyAssignment(
        seed=int(source["seed"]),
        budget=int(source["budget"]),
        practice_ids=tuple(source["practice_ids"]),
        holdout_ids=tuple(source["holdout_ids"]),
        assessment_delay_seconds=int(source["assessment_delay_seconds"]),
        baseline_required=source.get("baseline_required", False),
        scenario_by_item=tuple(tuple(pair) for pair in source.get("scenario_by_item", ())),
    )
    return StudyProgress(
        assignment=assignment,
        policy=raw["policy"],
        scheduled_ids=tuple(raw["scheduled_ids"]),
        presented_ids=list(raw["presented_ids"]),
        losses_bb=list(raw["losses_bb"]),
        frequency_brier_scores=list(raw["frequency_brier_scores"]),
        mix_tv_scores=list(raw["mix_tv_scores"]),
        completed_at=raw["completed_at"],
        assessment_results=assessments,
        mix_counts_by_item=mix_counts,
        generation_context=StudyGenerationContext(**raw["generation_context"])
        if raw.get("generation_context") is not None
        else None,
        presentations=[StudyPresentation(**row) for row in raw.get("presentations", [])],
        baseline_results=baselines,
    )


def _parse_score_rows(raw: object) -> dict[str, tuple[float, float | None, float | None]]:
    if not isinstance(raw, dict):
        raise TypeError("Study assessment scores must be a JSON object")
    result: dict[str, tuple[float, float | None, float | None]] = {}
    for item_id, scores in raw.items():
        if not isinstance(scores, list) or len(scores) != 3:
            raise TypeError("Study assessment scores must be three-value lists")
        loss, brier, mix = scores
        result[str(item_id)] = (
            float(loss),
            None if brier is None else float(brier),
            None if mix is None else float(mix),
        )
    return result


def _validate_progress(progress: StudyProgress) -> None:
    _validate_progress_cursor(progress)
    _validate_progress_metrics(progress)
    _validate_progress_schedule(progress)
    _validate_progress_completion(progress)
    _validate_assessments(progress)
    if (
        not progress.assignment.baseline_required
        and progress.baseline_results
        or not set(progress.baseline_results) <= set(progress.assignment.holdout_ids)
        or progress.assignment.baseline_required
        and progress.presented_ids
        and set(progress.baseline_results) != set(progress.assignment.holdout_ids)
    ):
        raise ValueError("Study baseline is inconsistent with training")
    for scores in progress.baseline_results.values():
        _validate_response_scores(*scores)
    _validate_mix_counts(progress)
    validate_presentations(
        progress.presentations,
        progress.presented_ids,
        progress.completed,
        progress.assignment.holdout_ids,
        progress.assessment_results,
        progress.baseline_results,
    )
    _validate_baseline_presentations(progress)


def _validate_baseline_presentations(progress: StudyProgress) -> None:
    if not progress.assignment.baseline_required:
        if any(row.phase == "baseline" for row in progress.presentations):
            raise ValueError("This study has no baseline")
        return
    expected = progress.baseline_order()[: len(progress.baseline_results)]
    if set(expected) != set(progress.baseline_results):
        raise ValueError("Baseline responses differ from the seeded order")
    _validate_baseline_order(progress, expected)


def _validate_baseline_order(progress: StudyProgress, expected: tuple[str, ...]) -> None:
    answered = [row for row in progress.presentations if row.phase == "baseline" and row.answered_at is not None]
    if tuple(row.item_id for row in answered) != expected:
        raise ValueError("Baseline presentations differ from the seeded order")
    _validate_baseline_chronology(progress, answered)


def _validate_baseline_chronology(progress: StudyProgress, answered: list[StudyPresentation]) -> None:
    if answered:
        latest = max(datetime.fromisoformat(row.answered_at) for row in answered if row.answered_at is not None)
        if any(
            row.phase != "baseline" and datetime.fromisoformat(row.prompted_at) < latest
            for row in progress.presentations
        ):
            raise ValueError("Training or assessment precedes the baseline")


def _validate_assessments(progress: StudyProgress) -> None:
    if not isinstance(progress.assessment_results, dict):
        raise TypeError("Study assessment state must be a mapping")
    if any(item_id not in progress.assignment.holdout_ids for item_id in progress.assessment_results):
        raise ValueError("Study assessment contains a non-holdout item")
    for scores in progress.assessment_results.values():
        if not isinstance(scores, tuple) or len(scores) != 3:
            raise ValueError("Study assessment has malformed metric scores")
        loss_bb, frequency_brier, mix_tv = scores
        _validate_response_scores(loss_bb, frequency_brier, mix_tv)


def _validate_mix_counts(progress: StudyProgress) -> None:
    answered_ids = progress.presented_ids[: progress.completed]
    allowed_counts = {item_id: answered_ids.count(item_id) for item_id in set(answered_ids)}
    for item_id, counts in progress.mix_counts_by_item.items():
        _validate_mix_count_item(item_id, counts, allowed_counts)


def _validate_mix_count_item(item_id: str, counts: dict[str, int], allowed_counts: dict[str, int]) -> None:
    if item_id not in allowed_counts:
        raise ValueError("Study choice counts contain an unanswered item")
    if not counts or any(not action for action in counts):
        raise ValueError("Study choice counts need named legal actions")
    if any(isinstance(count, bool) or not isinstance(count, int) or count < 0 for count in counts.values()):
        raise ValueError("Study choice counts must be nonnegative integers")
    if sum(counts.values()) > allowed_counts[item_id]:
        raise ValueError("Study choice counts exceed the answered item count")


def _validate_progress_cursor(progress: StudyProgress) -> None:
    if len(progress.presented_ids) not in (len(progress.losses_bb), len(progress.losses_bb) + 1):
        raise ValueError("Study state has a mismatched answer cursor")
    if len(progress.presented_ids) > progress.assignment.budget or any(
        item_id not in progress.assignment.practice_ids for item_id in progress.presented_ids
    ):
        raise ValueError("Study state has an invalid practice item")


def _validate_progress_schedule(progress: StudyProgress) -> None:
    if progress.policy == "adaptive" and progress.scheduled_ids:
        raise ValueError("Adaptive study state cannot carry a fixed schedule")
    if progress.policy != "adaptive" and len(progress.scheduled_ids) != progress.assignment.budget:
        raise ValueError("Study state has an incomplete fixed schedule")
    if any(item_id not in progress.assignment.practice_ids for item_id in progress.scheduled_ids):
        raise ValueError("Study schedule contains an item from the holdout")
    if progress.policy == "adaptive":
        _validate_adaptive_replay(progress)
    else:
        expected = _initial_schedule(progress.assignment, progress.policy)
        if (
            progress.scheduled_ids != expected
            or tuple(progress.presented_ids) != expected[: len(progress.presented_ids)]
        ):
            raise ValueError("Study schedule differs from the seeded replay")


def _validate_adaptive_replay(progress: StudyProgress) -> None:
    """Verify each draw using only losses available before that draw."""
    counts = dict.fromkeys(progress.assignment.practice_ids, 0)
    losses = dict.fromkeys(progress.assignment.practice_ids, 0.0)
    for attempt, item_id in enumerate(progress.presented_ids):
        if item_id != _adaptive_draw(progress.assignment, attempt, counts, losses):
            raise ValueError("Study choices differ from the seeded replay")
        if attempt < progress.completed:
            counts[item_id] += 1
            losses[item_id] += progress.losses_bb[attempt]


def _validate_progress_metrics(progress: StudyProgress) -> None:
    _validate_metric_coverage(progress)
    _validate_economic_scores(progress.losses_bb)
    _validate_brier_scores(progress.frequency_brier_scores)
    _validate_mix_scores(progress.mix_tv_scores)


def _validate_metric_coverage(progress: StudyProgress) -> None:
    if len(progress.frequency_brier_scores) != len(progress.losses_bb) or len(progress.mix_tv_scores) != len(
        progress.losses_bb
    ):
        raise ValueError("Study state has mismatched metric coverage")


def _validate_economic_scores(losses: list[float]) -> None:
    if any(not math.isfinite(loss) or loss < 0.0 for loss in losses):
        raise ValueError("Study state has an invalid response score")


def _validate_brier_scores(scores: list[float | None]) -> None:
    if any(value is not None and not _valid_score(value, 2.0) for value in scores):
        raise ValueError("Study state has an invalid frequency Brier score")


def _validate_mix_scores(scores: list[float | None]) -> None:
    if any(value is not None and not _valid_score(value, 1.0) for value in scores):
        raise ValueError("Study state has an invalid frequency or mix score")


def _validate_progress_completion(progress: StudyProgress) -> None:
    if progress.completed_at is not None and progress.completed != progress.assignment.budget:
        raise ValueError("Study state marks an unfinished plan complete")
    if progress.completed == progress.assignment.budget and progress.completed_at is None:
        raise ValueError("Study state is missing its completion time")
    if progress.completed_at is None:
        return
    try:
        completed_at = datetime.fromisoformat(progress.completed_at)
    except (TypeError, ValueError) as error:
        raise ValueError("Study state has an invalid completion time") from error
    if completed_at.tzinfo is None or completed_at.utcoffset() is None:
        raise ValueError("Study state completion time must include a timezone")


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _valid_score(value: float, maximum: float) -> bool:
    return math.isfinite(value) and 0.0 <= value <= maximum


def _defined_summary(values: list[float | None]) -> tuple[int, float | None]:
    eligible = [value for value in values if value is not None]
    return len(eligible), _mean(eligible)
