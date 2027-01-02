"""Cancellable, thread-owned readers for large offline review jobs."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from itertools import islice
from pathlib import Path
from time import perf_counter
from typing import Any

from PySide6.QtCore import QThread, Signal

from .analytics import StrategySurvey
from .hand_review import (
    NodeMatcher,
    Review,
    check_review_generations,
    generations_of,
    load_document,
    ranked_by_loss,
    review_generation_confidence,
    review_hands,
)
from .node_explorer import NodeExplorer
from .observed_opportunities import load_opportunities
from .poker_eval_analysis import AnalysisInspection, inspect_analysis_jsonl
from .poker_eval_replay import ReplayInputs, verify_analysis_replay
from .preflop_ev_diagnostics import inspect_preflop_ev, is_preflop_ev
from .sampler import TrackRecord
from .settings import ConfigSource
from .simulation_catalog import Rake, candidates_of, catalog_of
from .strategy import provider_for
from .strategy_generation import pin_monker_tree


class HandReviewJob(QThread):
    """Read and review a document with providers owned by this worker thread."""

    progress = Signal(int, int)
    batch = Signal(int, object, object, object)
    stage = Signal(int, str, float)
    completed = Signal(int, object, object)
    failed = Signal(int, str)
    cancelled = Signal(int)

    def __init__(
        self,
        request_id: int,
        path: str,
        trees: Sequence[Mapping[str, Any]],
        configs: ConfigSource,
        profiles: Mapping[str, Rake],
        manual: str | None,
        chunk_size: int = 100,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.path = path
        self.trees = deepcopy(list(trees))
        self.configs = deepcopy(configs)
        self.profiles = dict(profiles)
        self.manual = manual
        self.chunk_size = max(1, chunk_size)

    def run(self) -> None:
        try:
            started = perf_counter()
            hands, report = load_document(self.path)
            self.stage.emit(self.request_id, "file_read_and_parse", perf_counter() - started)
            catalog_started = perf_counter()
            candidates = candidates_of(self.trees, self.configs)
            catalog = catalog_of(candidates, profiles=self.profiles)
            matcher = NodeMatcher(candidates, catalog=catalog, manual=self.manual)
            generations = generations_of(matcher)
            check_review_generations(generations)
            self.stage.emit(self.request_id, "catalog_setup", perf_counter() - catalog_started)
            reviewed = []
            pending = []
            candidate_labels = [(candidate.name, candidate.title) for candidate in candidates]
            total = len(hands)
            matching_started = perf_counter()
            if not total:
                self.progress.emit(0, 0)
            for start in range(0, total, self.chunk_size):
                if self.isInterruptionRequested():
                    self.cancelled.emit(self.request_id)
                    return
                chunk = review_hands(hands[start : start + self.chunk_size], matcher)
                reviewed.extend(chunk)
                # Pinned results become usable only after the final generation
                # check. A later retirement must not expose an actionable partial
                # review. Legacy sources retain their existing preview behavior.
                if not generations:
                    pending.extend(chunk)
                    while len(pending) >= 100:
                        self.batch.emit(self.request_id, pending[:100], report, candidate_labels)
                        del pending[:100]
                self.progress.emit(min(start + self.chunk_size, total), total)
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            check_review_generations(generations)
            if pending:
                self.batch.emit(self.request_id, pending, report, candidate_labels)
            self.stage.emit(self.request_id, "matching", perf_counter() - matching_started)
            self.completed.emit(
                self.request_id,
                Review(
                    decisions=ranked_by_loss(reviewed),
                    report=report,
                    path=self.path,
                    generation_ids=tuple(generation.identity for generation in generations),
                    generation_confidence=review_generation_confidence(matcher),
                ),
                candidate_labels,
            )
        except Exception as error:  # noqa: BLE001 - delivered to the owning panel
            self.failed.emit(self.request_id, str(error))


class OpportunityImportJob(QThread):
    """Verify, match and price an FPDB opportunity export away from the GUI thread."""

    progress = Signal(int, int)
    completed = Signal(int, object)
    failed = Signal(int, str)
    cancelled = Signal(int)

    def __init__(self, request_id: int, path: str, matcher_source: Callable[[], NodeMatcher]) -> None:
        super().__init__()
        self.request_id = request_id
        self.path = path
        self.matcher_source = matcher_source

    def run(self) -> None:
        try:
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            matcher = self.matcher_source()
            report = load_opportunities(
                self.path,
                matcher,
                cancelled=self.isInterruptionRequested,
                progress=self.progress.emit,
            )
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            self.completed.emit(self.request_id, report)
        except InterruptedError:
            self.cancelled.emit(self.request_id)
        except Exception as error:  # noqa: BLE001 - delivered to the owning panel
            self.failed.emit(self.request_id, str(error))


class StrategyAnalysisImportJob(QThread):
    """Validate and summarize a poker-eval JSONL artifact without blocking Qt."""

    stage = Signal(int, str)
    completed = Signal(int, object, object, object)
    preflop_completed = Signal(int, object)
    failed = Signal(int, str)
    cancelled = Signal(int)

    def __init__(
        self,
        request_id: int,
        path: str,
        *,
        inspection: AnalysisInspection | None = None,
        replay_inputs: ReplayInputs | None = None,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.path = path
        self.inspection = inspection
        self.replay_inputs = replay_inputs

    def run(self) -> None:
        try:
            self.stage.emit(self.request_id, "Reading and validating strategy rows…")
            if self.inspection is None and is_preflop_ev(self.path):
                report = inspect_preflop_ev(self.path, cancelled=self.isInterruptionRequested)
                if self.isInterruptionRequested():
                    self.cancelled.emit(self.request_id)
                else:
                    self.preflop_completed.emit(self.request_id, report)
                return
            inspection = self.inspection or inspect_analysis_jsonl(self.path, cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            replay = None
            if self.replay_inputs is not None:
                self.stage.emit(self.request_id, "Replaying local producer evidence…")
                replay = verify_analysis_replay(
                    Path(self.path), self.replay_inputs, cancelled=self.isInterruptionRequested
                )
            self.stage.emit(self.request_id, "Summarizing supplied rows…")
            summary = inspection.weighted_summary(replay=replay, cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            preview = tuple(islice(inspection.iter_rows(cancelled=self.isInterruptionRequested), 100))
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            self.completed.emit(self.request_id, inspection, summary, preview)
        except InterruptedError:
            self.cancelled.emit(self.request_id)
        except Exception as error:  # noqa: BLE001 - delivered to the owning panel
            self.failed.emit(self.request_id, str(error))


class StrategySurveyJob(QThread):
    """Build a provider and survey its tree away from the GUI thread."""

    progress = Signal(int, int)
    pinned = Signal(int, object)
    completed = Signal(int, object)
    failed = Signal(int, str)
    cancelled = Signal(int)

    def __init__(
        self,
        request_id: int,
        tree: Mapping[str, Any],
        configs: ConfigSource,
        record: TrackRecord | None,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.tree = deepcopy(dict(tree))
        self.configs = deepcopy(configs)
        self.record = record

    def run(self) -> None:
        try:
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            tree, _ = pin_monker_tree(self.tree, cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            self.pinned.emit(self.request_id, tree)
            provider = provider_for(tree, self.configs)
            explorer = NodeExplorer(provider)
            survey = StrategySurvey(explorer, record=self.record).run(
                cancelled=self.isInterruptionRequested,
                progress=self.progress.emit,
            )
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
                return
            self.completed.emit(self.request_id, survey)
        except InterruptedError as error:
            if self.isInterruptionRequested():
                self.cancelled.emit(self.request_id)
            else:
                self.failed.emit(self.request_id, str(error))
        except Exception as error:  # noqa: BLE001 - delivered to the owning panel
            self.failed.emit(self.request_id, str(error))
