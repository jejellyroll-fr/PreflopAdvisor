#!/usr/bin/env python3
"""The training screen: a spot, a hand, and what the answer cost.

Deliberately thin. Everything that decides anything lives in :mod:`trainer`, which has no
Qt in it and is tested on its own; this is the part that shows a question and reports an
answer.
"""

import hashlib
import json
import logging
import random
import sqlite3
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, cast

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import sampler, theme
from .errors import PreflopAdvisorError
from .frequency_estimate_dialog import FrequencyEstimateDialog
from .hand_convert_helper import looks_like_cards
from .hand_features import HAND_FEATURES_TAXONOMY, PLO4_FILTERS, hand_features_status
from .hand_review import Match, RealDecision, ReviewedDecision, ReviewedTrainingSource
from .history import HistoryFilter, TrainingAnswer, TrainingHistory, canonical_hand_key
from .history_dialog import HistoryDialog
from .observed_practice import ATTEMPT_LABELS, ERROR_LABELS, AttemptKind, ErrorKind, ObservedNode, observed_nodes
from .outputframe import CHIPS_PER_BB, ActionTile, short_action_label
from .paths import SOURCE_CSV, SOURCE_MKR, SOURCE_MONKER, names_simulation_file
from .pilot_cohort import PILOT_SCENARIOS
from .pilot_export import pilot_scenario_for_item, pilot_scenario_for_node
from .pilot_spots import pilot_spots
from .practice_scoring import brier_loss
from .practice_study import (
    POLICIES,
    StudyAssignment,
    StudyCandidate,
    StudyComparison,
    StudyGenerationContext,
    StudyPolicy,
    StudyProgress,
)
from .scoring import SCORING_VERSION, distribution_issue
from .settings import ConfigSource, get
from .sizings import Sizing
from .strategy import (
    Node,
    StrategyProvider,
    StrategyResult,
    node_for,
    node_identity,
    provider_for,
    read_strategy,
    review_source_identity,
)
from .strategy_generation import GenerationError, PinnedGeneration, pin_monker_tree, verified_publication_identity
from .strategy_knowledge_dialog import open_strategy_knowledge
from .study_export import write_study_presentations
from .study_presentations import StudyPhase
from .table_state import table_state
from .trainer import Question, Session, Spot, Verdict, deal, gradable, grade, hand_for_key
from .trainer_filters import FilterOptions, TrainerFilter, filtered_spots
from .trainer_table import TrainerTable
from .types import ActionSequence

logger = logging.getLogger(__name__)

#: Cards per hand, by the game a tree declares. Matches what the card selector offers.
CARDS_PER_GAME = {"NL": 2, "PLO": 4, "PLO8": 4, "PLO5": 5}
#: Height of the revealed strategy tiles. They read at a glance; they do not need the
#: whole panel, and the room below is where the tally sits.
TILE_HEIGHT = 120

EMPTY_STATE = "Pick a tree in the Advisor tab, then deal a hand."


def study_generation_context(generation: PinnedGeneration | None, status: str) -> StudyGenerationContext | None:
    """Record the exact publication and provider used by a study."""
    if generation is None:
        return None
    return StudyGenerationContext(
        generation.generation_id,
        generation.manifest_digest,
        generation.context_id,
        generation.source,
        str(generation.directory),
        status,
        generation.source_complete,
        generation.economic_eligible,
    )


def same_study_publication(recorded: StudyGenerationContext | None, current: StudyGenerationContext | None) -> bool:
    """A relocated copy is compatible only when all publication evidence still matches."""
    if recorded is None or current is None:
        return recorded is current
    return replace(recorded, provider_directory=current.provider_directory) == current


#: Chooser entry standing for the whole catalogue.
ANY_SPOT = "Any situation"
#: Labels of the filter bar's list entries that stand for "no restriction".
ANY_SEAT = "Any seat"
ANY_VILLAIN = "Any opponent"
ANY_FAMILY = "Any line"
ANY_CLASS = "Any hand"


def _apply_study_key_identity(
    context: dict[str, Any], recorded: StudyGenerationContext | None, logical: bool, published: bool
) -> None:
    """Apply recorded provenance or retain only the logical request identity."""
    if recorded is not None:
        identity = f"{recorded.generation_id}:{recorded.manifest_digest}"
        context.update(
            generation=identity,
            strategy_revision=identity,
            economic_context_id=recorded.context_id,
            identity_status=recorded.validator_status,
            provider_directory=recorded.provider_directory,
            source=recorded.source,
        )
    if logical:
        for field in ("strategy_revision", "economic_context_id", "identity_status", "provider_directory", "source"):
            context.pop(field, None)
        if published:
            context["generation"] = "published"


class TrainerPanel(QWidget):
    """One question at a time, with the session's running tally beside it."""

    def __init__(
        self,
        tree_source: Callable[[], dict[str, Any] | None],
        tree_reader_configs: ConfigSource,
        output_configs: ConfigSource,
        history: TrainingHistory | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        # The tree is whichever one the Advisor tab has selected, read when a hand is
        # dealt rather than held: one selector, one answer to "which tree am I on".
        self.tree_source = tree_source
        self.tree_reader_configs = tree_reader_configs
        self.chips_per_bb = float(get(output_configs, "ChipsPerBB", CHIPS_PER_BB))
        self.session = Session()
        self.question: Question | None = None
        self.rng = random.Random()
        #: Where an answer is written down, when the application has somewhere to keep it.
        #: ``None`` on a machine whose configuration directory is not writable, in which
        #: case the trainer remembers nothing and behaves exactly as it did before.
        self.history = history
        #: Which simulation the last hand came from, as the history records it. Read off
        #: the tree being drilled, so an answer is filed under what it was answered on.
        self.simulation = ""
        self.simulation_id = ""
        self.strategy_revision: str | None = None
        self.economic_context_id: str | None = None
        self.identity_status = "unverified"
        #: One decision to drill, when the Explorer asked for it. Set instead of the
        #: catalogue, and dropped as soon as the user picks a situation for themselves.
        self.pinned_spot: Spot | None = None
        #: Spots the chooser offers that the catalogue has no family for, by their label:
        #: a drilled node, which stays selectable after its pin is released.
        self.extra_spots: dict[str, Spot] = {}
        #: True while the chooser is being rebuilt, so its own rebuild does not look like
        #: the user choosing something.
        self._filling_choice = False
        #: What the session is restricted to. Everything, until the bar says otherwise.
        self.filter = TrainerFilter()
        #: What the bar was last filled with, so it is only rebuilt when it changed.
        self._filter_options: FilterOptions | None = None
        self._filling_filters = False
        #: How the next question is chosen out of what the filters leave.
        self.sampling = sampler.MODES[0]
        self.selection_reason = ""
        self.observed_empty_reason = ""
        self.observed_skip_reasons: Counter[str] = Counter()
        #: The reviewed hand this session was started from, when it was started from one.
        self.source = ""
        self.exercise_mode = "node-practice"
        self.source_decision_id: str | None = None
        self.question_source = ""
        self.question_exercise_mode = "node-practice"
        self.question_source_decision_id: str | None = None
        self.question_hand_feature_taxonomy: str | None = None
        #: The decisions a session made of several nodes works through, in order. Empty for
        #: every ordinary session, where the spots come from the catalogue and the filter.
        self.session_spots: list[Spot] = []
        self.session_source_decision_ids: list[str | None] = []
        self.reviewed_training_source_tree: dict[str, Any] | None = None
        self.reviewed_training_tree: dict[str, Any] | None = None
        self.reviewed_training_identity: str | None = None
        self.reviewed_training_legacy_identity: str | None = None
        self.reviewed_legacy_provider: StrategyProvider | None = None
        self.study_progress: StudyProgress | None = None
        self.study_key: str | None = None
        self.study_generation: PinnedGeneration | None = None
        self.question_provider: StrategyProvider | None = None
        self.study_source_tree: dict[str, Any] | None = None
        self.study_tree: dict[str, Any] | None = None
        self.legacy_study_session = uuid.uuid4().hex
        self.study_question_phase: str = "training"
        self.pending_study_item_id: str | None = None
        self.question_study_item_id: str | None = None
        self.question_presentation_id: str | None = None

        # What the table is worth, replaced by whichever tree the next hand comes from.
        # Held from the start rather than only once a hand has been dealt: a panel whose
        # attributes appear halfway through its first draw is one method call from an
        # AttributeError, and these have honest empty values.
        self.sizings: dict[str, Sizing] = {}
        self.seats: list[str] = []
        self.stack = 100.0
        self.game = "PLO"
        self.ante: float | None = 0.0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        chooser = QHBoxLayout()
        chooser.setSpacing(8)
        chooser.addWidget(QLabel("Situation:"))
        self.spot_choice = QComboBox()
        self.spot_choice.setMinimumWidth(220)
        self.spot_choice.addItem(ANY_SPOT)
        self.spot_choice.currentTextChanged.connect(self.on_spot_choice_changed)
        chooser.addWidget(self.spot_choice)
        chooser.addStretch(1)
        chooser.addWidget(QLabel("Sampling:"))
        self.sampling_choice = QComboBox()
        for mode in sampler.MODES:
            self.sampling_choice.addItem(sampler.MODE_LABELS[mode], mode)
        self.sampling_choice.addItem("Observed errors · preflop", "observed-errors")
        self.sampling_choice.setToolTip(
            "Random draws whatever comes; the other modes weigh the candidates by how close\n"
            "the decision is, how mixed it is, or what the history says about it.\n"
            "For frequency recall, use Estimate action mix before answering."
        )
        self.sampling_choice.currentIndexChanged.connect(self.on_sampling_changed)
        chooser.addWidget(self.sampling_choice)
        layout.addLayout(chooser)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.hero_filter = QComboBox()
        self.villain_filter = QComboBox()
        self.family_filter = QComboBox()
        self.class_filter = QComboBox()
        self.native_feature_filter = QComboBox()
        self.native_feature_filter.setToolTip(
            "Optional poker-eval PLO4 filters; they require concrete cards and the compatible native engine."
        )
        self.native_feature_status = QLabel("")
        self.native_feature_status.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        self.mixed_filter = QCheckBox("Mixed only")
        self.mixed_filter.setToolTip("Ask only decisions the solver plays two ways or more.")
        self.frequency_filter = QDoubleSpinBox()
        self.frequency_filter.setRange(0.0, 1.0)
        self.frequency_filter.setSingleStep(0.05)
        self.frequency_filter.setDecimals(2)
        self.frequency_filter.setToolTip("Skip hands whose most played action is taken less often than this.")
        for widget, width in ((self.hero_filter, 110), (self.villain_filter, 130), (self.family_filter, 110)):
            widget.setMinimumWidth(width)
            filters.addWidget(widget)
        filters.addWidget(self.class_filter)
        filters.addWidget(self.native_feature_filter)
        filters.addWidget(self.native_feature_status)
        self.error_filter = QComboBox()
        for error_value, error_label in ERROR_LABELS.items():
            self.error_filter.addItem(error_label, error_value)
        self.attempt_filter = QComboBox()
        for attempt_value, attempt_label in ATTEMPT_LABELS.items():
            self.attempt_filter.addItem(attempt_label, attempt_value)
        self.error_filter.setToolTip("Restrict to recorded EV errors in the selected source generation.")
        self.attempt_filter.setToolTip("First and repeat answers are counted separately for each hand and node.")
        self.error_filter.hide()
        self.attempt_filter.hide()
        filters.addWidget(self.error_filter)
        filters.addWidget(self.attempt_filter)
        filters.addWidget(self.mixed_filter)
        filters.addWidget(QLabel("Min freq:"))
        filters.addWidget(self.frequency_filter)
        filters.addStretch(1)
        self.filter_label = QLabel("")
        self.filter_label.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        filters.addWidget(self.filter_label)
        layout.addLayout(filters)
        for widget in (
            self.hero_filter,
            self.villain_filter,
            self.family_filter,
            self.class_filter,
            self.native_feature_filter,
        ):
            widget.currentIndexChanged.connect(self.on_filter_changed)
        self.mixed_filter.toggled.connect(self.on_filter_changed)
        self.frequency_filter.valueChanged.connect(self.on_filter_changed)

        self.spot_label = QLabel(EMPTY_STATE)
        self.spot_label.setFont(QFont(theme.FONT_FAMILY, 15, QFont.Weight.Bold))
        self.spot_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.spot_label)
        self.selection_reason_label = QLabel("")
        self.selection_reason_label.setWordWrap(True)
        self.selection_reason_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.selection_reason_label.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        self.selection_reason_label.hide()
        layout.addWidget(self.selection_reason_label)

        self.table = TrainerTable(self)
        layout.addWidget(self.table, stretch=1)

        self.answers = QHBoxLayout()
        self.answers.setSpacing(8)
        layout.addLayout(self.answers)

        self.frequency_button = QPushButton("Estimate action mix…")
        self.frequency_button.setEnabled(False)
        self.frequency_button.setToolTip(
            "Before revealing the solver strategy, allocate 100 percentage points across the legal actions."
        )
        self.frequency_button.clicked.connect(self.estimate_frequencies)

        self.strategy = QHBoxLayout()
        self.strategy.setSpacing(6)
        layout.addLayout(self.strategy)

        self.verdict_label = QLabel("")
        self.verdict_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.verdict_label.setFont(QFont(theme.FONT_FAMILY, 14, QFont.Weight.Bold))
        layout.addWidget(self.verdict_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.history_button = QPushButton("History...")
        self.history_button.setToolTip("What has been answered so far, and what it cost.")
        self.history_button.setMinimumHeight(38)
        self.history_button.clicked.connect(self.show_history)
        actions.addWidget(self.history_button)
        actions.addWidget(self.frequency_button)
        self.study_button = QPushButton("Study…")
        self.study_button.setToolTip("Create or resume a seeded, equal-budget practice study.")
        self.study_button.clicked.connect(self.show_study_dialog)
        actions.addWidget(self.study_button)
        self.next_button = QPushButton("Deal a hand")
        self.next_button.setStyleSheet(theme.position_button_qss(selected=True, font_size=14))
        self.next_button.setMinimumHeight(38)
        self.next_button.clicked.connect(self.next_hand)
        actions.addWidget(self.next_button, stretch=1)
        layout.addLayout(actions)

        self.study_dialog = QDialog(self)
        self.study_dialog.setWindowTitle("Trainer study")
        self.study_dialog.setMinimumWidth(420)
        study_controls = QVBoxLayout(self.study_dialog)
        study_controls.addWidget(QLabel("Choose a schedule arm. The three arms share one seeded family holdout."))
        settings_row = QHBoxLayout()
        settings_row.addWidget(QLabel("Arm:"))
        self.study_policy_choice = QComboBox()
        for policy, label in (("fixed", "Fixed"), ("random", "Random"), ("adaptive", "Adaptive")):
            self.study_policy_choice.addItem(label, policy)
        settings_row.addWidget(self.study_policy_choice)
        settings_row.addWidget(QLabel("Budget:"))
        self.study_budget = QSpinBox()
        self.study_budget.setRange(1, 10000)
        self.study_budget.setValue(30)
        self.study_budget.setToolTip("Questions in each equally budgeted schedule arm.")
        settings_row.addWidget(self.study_budget)
        settings_row.addWidget(QLabel("Seed:"))
        self.study_seed = QSpinBox()
        self.study_seed.setRange(0, 2_147_483_647)
        self.study_seed.setValue(61)
        settings_row.addWidget(self.study_seed)
        study_controls.addLayout(settings_row)
        self.study_baseline_check = QCheckBox("Record a blind baseline before training")
        study_controls.addWidget(self.study_baseline_check)
        self.study_pilot_check = QCheckBox("Balance the three PLO4 pilot scenarios")
        self.study_pilot_check.setToolTip("Requires a verified six-max PLO4 publication and a blind baseline.")
        self.study_pilot_check.toggled.connect(
            lambda checked: self.study_baseline_check.setChecked(True) if checked else None
        )
        study_controls.addWidget(self.study_pilot_check)
        self.start_study_button = QPushButton("Start / resume selected arm")
        self.start_study_button.clicked.connect(self.start_study)
        study_controls.addWidget(self.start_study_button)
        self.export_study_button = QPushButton("Export study presentations…")
        self.export_study_button.setToolTip("Export raw local study evidence for all arms.")
        self.export_study_button.clicked.connect(self.export_study_presentations)
        study_controls.addWidget(self.export_study_button)
        self.knowledge_button = QPushButton("Open strategy knowledge examples…")
        self.knowledge_button.setToolTip("Verify a local PLO4 bundle and compare its evidence-linked examples.")
        self.knowledge_button.clicked.connect(lambda: open_strategy_knowledge(self.study_dialog))
        study_controls.addWidget(self.knowledge_button)
        self.study_status_label = QLabel("")
        self.study_status_label.setWordWrap(True)
        study_controls.addWidget(self.study_status_label, stretch=1)

        self.stats = QGridLayout()
        layout.addLayout(self.stats)
        self.stat_labels: dict[str, QLabel] = {}
        for column, name in enumerate(
            ("Hands", "Accuracy", "EV lost (bb)", "EV lost / pot", "Frequency Brier", "Mix TV")
        ):
            caption = QLabel(name)
            caption.setStyleSheet(f"color: {theme.TEXT_SECONDARY};")
            value = QLabel("—" if name in {"Frequency Brier", "Mix TV"} else "0")
            value.setFont(QFont(theme.FONT_FAMILY, 14, QFont.Weight.Bold))
            self.stats.addWidget(caption, 0, column)
            self.stats.addWidget(value, 1, column)
            self.stat_labels[name] = value

        self.tiles: list[ActionTile] = []
        self.buttons: list[QPushButton] = []
        self.frequency_estimate: dict[str, float] | None = None
        self.update_stats()

    # ------------------------------------------------------------------
    # Asking
    # ------------------------------------------------------------------

    def showEvent(self, event: QShowEvent) -> None:
        """Fill the chooser when the tab is opened.

        Left to the first deal, the list held nothing but "any situation" until a hand had
        been played -- so choosing what to drill was only possible after drilling something
        else.
        """
        super().showEvent(event)
        self.refresh_spots()

    def refresh_spots(self) -> None:
        """Offer the situations the selected tree's table size has."""
        tree = self.tree_source()
        if tree is None:
            return
        try:
            legacy_provider = self.reviewed_legacy_provider if tree == self.reviewed_training_source_tree else None
            provider = legacy_provider or provider_for(tree, self.tree_reader_configs)
        except PreflopAdvisorError as error:
            logger.debug("No situations to offer: %s", error)
            return
        self.offer_spots(list(provider.metadata().seats))

    def on_sampling_changed(self, _index: int) -> None:
        """Read the chosen mode. The next deal already uses it."""
        self.sampling = self.sampling_choice.currentData() or sampler.MODES[0]
        self.error_filter.setVisible(self.sampling == "observed-errors")
        self.attempt_filter.setVisible(self.sampling == "observed-errors")
        if self.exercise_mode == "observed-error-practice" and self.sampling != "observed-errors":
            self.exercise_mode = "node-practice"

    def pool_size(self) -> int:
        """How many candidates to gather before choosing one.

        The random mode takes the first question it finds -- exactly what the trainer
        always did, and the cheapest thing to do. A mode that weighs candidates has to see
        more than one, and the pool is what bounds that: one look per candidate, never one
        per spot in the catalogue.
        """
        return 1 if self.sampling == "random" else sampler.DEFAULT_POOL

    def clear_reviewed_training(self) -> None:
        self.reviewed_training_source_tree = None
        self.reviewed_training_tree = None
        self.reviewed_training_identity = None
        self.reviewed_training_legacy_identity = None
        self.reviewed_legacy_provider = None

    def reject_reviewed_training(self, reason: str) -> bool:
        """Clear any previous queue so a failed start cannot resume with stale provenance."""
        self.clear_reviewed_training()
        self.pinned_spot = None
        self.session_spots = []
        self.session_source_decision_ids = []
        self.source = ""
        self.source_decision_id = None
        self.exercise_mode = "node-practice"
        self.filter = replace(self.filter, exact_line=())
        self.question = None
        self.question_provider = None
        self.clear_answer()
        self.table.show_state(None)
        self.spot_label.setText(f"Reviewed training unavailable: {reason}")
        return False

    def prepare_reviewed_training(self, source: ReviewedTrainingSource | None) -> bool:
        """Pin the reviewed publication for the lifetime of a retraining queue."""
        self.clear_reviewed_training()
        if source is None:
            return True
        tree = self.tree_source()
        if tree is None:
            return self.reject_reviewed_training("no simulation is selected.")
        try:
            pinned, generation = pin_monker_tree(tree)
        except PreflopAdvisorError as error:
            return self.reject_reviewed_training(str(error))
        identity = generation.identity if generation is not None else None
        if identity != source.generation_identity:
            return self.reject_reviewed_training("the publication changed. Review the hands again.")
        kind = str(tree.get("kind", "")).strip().lower()
        legacy_file = kind in (SOURCE_CSV, SOURCE_MKR) or (
            not kind and names_simulation_file(str(tree.get("folder", "")))
        )
        legacy_monker = generation is None and not legacy_file and kind in ("", SOURCE_MONKER)
        if source.legacy_source_identity is not None or legacy_file or legacy_monker:
            try:
                provider = provider_for(pinned, self.tree_reader_configs)
                legacy_identity = review_source_identity(provider)
            except PreflopAdvisorError as error:
                return self.reject_reviewed_training(str(error))
            if not source.legacy_source_identity or legacy_identity != source.legacy_source_identity:
                return self.reject_reviewed_training("the source changed or was not recorded. Review the hands again.")
            # Native saves are materialized and CSV indexes are opened read-only.
            # Retain this reader for the queue instead of revalidating the source
            # on every hand. Starting a new queue verifies the source again.
            self.reviewed_legacy_provider = provider
        self.reviewed_training_source_tree = dict(tree)
        self.reviewed_training_tree = dict(pinned)
        self.reviewed_training_identity = identity
        self.reviewed_training_legacy_identity = source.legacy_source_identity
        return True

    def train_spot(
        self, spot: Spot, source_decision_id: str | None = None, reviewed_source: ReviewedTrainingSource | None = None
    ) -> None:
        """Drill one exact decision, asked for from the node explorer or a reviewed hand.

        The spot carries the node's own line of play, already explicit, so the provider
        resolves it to the decision that was shown -- and dealing again asks that node
        another hand, which is the point of drilling it: the real hand the mistake was made
        with is one instance of the decision, not the decision. The filter records the same
        line, so a session pinned to a node says so if it ever finds nothing.

        The chooser is left to say so as well; see :meth:`offer_spots`. Hiding the pin
        behind a chooser that reads "Any situation" leaves no way out of it: the entry it
        already displays emits nothing when picked again.

        :param source_decision_id: Opaque source-decision ID, kept with each resulting answer.
        """
        if not self.prepare_reviewed_training(reviewed_source):
            return
        self.pause_study("A different training spot was selected.")
        self.pinned_spot = spot
        self.session_spots = []
        self.session_source_decision_ids = []
        self.source = "reviewed" if source_decision_id else ""
        self.exercise_mode = "source-retraining" if source_decision_id else "node-practice"
        self.source_decision_id = source_decision_id
        self.filter = replace(self.filter, exact_line=tuple(spot.line))
        # Remembered by its label, so the entry the chooser shows keeps meaning the same
        # decision after the pin is released and the catalogue is asked for again.
        self.extra_spots[spot.label] = spot
        self.next_hand()

    def train_spots(
        self,
        spots: Sequence[Spot],
        source: str = "",
        source_decision_ids: Sequence[str | None] | None = None,
        reviewed_source: ReviewedTrainingSource | None = None,
    ) -> None:
        """Drill several decisions in turn -- what "train my mistakes" asks for.

        Deliberately not a second trainer: the queue only decides *which* decision the next
        hand is asked about, and every deal behind it is the pinned-spot path that already
        exists. Each spot is asked once per pass and then put back at the end of the queue,
        so a session of five mistakes keeps working on the five rather than exhausting them.

        The filter keeps no exact line: the queue is what narrows the session, and a filter
        pinned to one node would refuse the other four.
        """
        if not self.prepare_reviewed_training(reviewed_source):
            return
        self.pause_study("A different training queue was selected.")
        self.session_spots = list(spots)
        ids = list(source_decision_ids or ())
        self.session_source_decision_ids = (ids + [None] * len(spots))[: len(spots)]
        self.pinned_spot = None
        has_provenance = bool(source) or any(self.session_source_decision_ids)
        self.source = "reviewed" if has_provenance else ""
        self.exercise_mode = "source-retraining" if has_provenance else "node-practice"
        self.source_decision_id = None
        self.filter = replace(self.filter, exact_line=(), mixed_only=False, min_frequency=0.0)
        self.next_hand()

    # ------------------------------------------------------------------
    # The filters
    # ------------------------------------------------------------------

    def on_filter_changed(self, _value: object = None) -> None:
        """Read the bar into the filter, and re-offer the situations it leaves."""
        if self._filling_filters:
            return
        self.filter = TrainerFilter(
            hero=self.hero_filter.currentData(),
            villain=self.villain_filter.currentData(),
            family=self.family_filter.currentData(),
            hand_class=self.class_filter.currentData(),
            native_feature=self.native_feature_filter.currentData(),
            mixed_only=self.mixed_filter.isChecked(),
            min_frequency=self.frequency_filter.value(),
            exact_line=tuple(self.pinned_spot.line) if self.pinned_spot else (),
            game=self.game,
        )
        self.show_filter()
        self.refresh_spots()

    def show_filter(self) -> None:
        """Say what the session is restricted to, so an empty session can be explained."""
        self.filter_label.setText(f"Filtered to {self.filter.describe()}" if self.filter.active() else "")

    def update_filter_options(self, seats: list[str], game: str) -> None:
        """Fill the bar with what this table and this game can be filtered on.

        Only when the options actually changed: rebuilding a combo box on every deal would
        take the choice away from under the user's cursor, and the seats and the game are
        the only things that decide what may be offered.
        """
        options = FilterOptions.of(seats, game)
        if options == self._filter_options:
            return
        self._filter_options = options
        self._filling_filters = True
        try:
            for combo, entries in (
                (self.hero_filter, [(ANY_SEAT, None), *((seat, seat) for seat in options.seats)]),
                (self.villain_filter, [(ANY_VILLAIN, None), *((seat, seat) for seat in options.seats)]),
                (self.family_filter, [(ANY_FAMILY, None), *((name, name) for name in options.families)]),
                (self.class_filter, [(ANY_CLASS, None), *((name, name) for name in options.classes)]),
                (
                    self.native_feature_filter,
                    [("Any PLO4 feature", None), *((label, value) for value, label in PLO4_FILTERS)],
                ),
            ):
                chosen = combo.currentData()
                combo.clear()
                for label, data in entries:
                    combo.addItem(label, data)
                index = combo.findData(chosen)
                combo.setCurrentIndex(max(index, 0))
        finally:
            self._filling_filters = False
        is_plo4 = game.upper() == "PLO"
        status = hand_features_status()
        native_filter_enabled = is_plo4 and status.available
        self.native_feature_filter.setEnabled(native_filter_enabled)
        self.native_feature_status.setText(
            ""
            if not is_plo4
            else (
                f"{HAND_FEATURES_TAXONOMY} available"
                if status.available
                else f"Native features {status.state}: {status.reason}"
            )
        )
        if not native_filter_enabled and self.native_feature_filter.currentData() is not None:
            self._filling_filters = True
            try:
                self.native_feature_filter.setCurrentIndex(0)
            finally:
                self._filling_filters = False
        # The bar just changed under the filter: a selection this table or this game does
        # not offer has been reset to "any", and suppressing the change signal left the
        # filter holding the value the bar no longer shows -- a PLO hand class applied to
        # a hold'em tree, which matches nothing while the label claims there is no filter.
        self.on_filter_changed()

    def on_spot_choice_changed(self, _label: str) -> None:
        """A situation the user chose for themselves abandons whatever was being drilled.

        Left pinned, the trainer would go on asking the node while the chooser said
        something else -- and the chooser is how a user says they are done with it. The
        pinned line leaves the filter with it: kept, it would narrow the very catalogue
        the user is choosing from to the one node they just walked away from.

        A review session is the same thing wearing the queue instead of the pin: the user
        choosing a situation is done with the session, which is what stops the next deals
        from going on rotating through spots they did not ask for.
        """
        if self._filling_choice or (self.pinned_spot is None and not self.session_spots):
            return
        self.pause_study("The selected situation changed.")
        self.clear_reviewed_training()
        self.pinned_spot = None
        self.session_spots = []
        self.session_source_decision_ids = []
        # Nothing is being drilled *for* any more: the session is the user's own choice, and
        # a reviewed hand left attached would claim the answers came from it.
        self.source = ""
        self.exercise_mode = "node-practice"
        self.source_decision_id = None
        self.filter = replace(self.filter, exact_line=())
        self.show_filter()

    def next_hand(self) -> None:
        """Deal a new spot and hand, or say why it could not be done."""
        if self.exercise_mode == "exact-replay":
            self.exercise_mode = "node-practice"
            self.source_decision_id = None
        self.clear_answer()
        # Held until a question actually comes back: a panel that failed to draw must not
        # go on offering the previous hand to grade, and asking whether there is a question
        # is how everything else in here -- and in the tests -- reads the panel's state.
        self.question = None
        self.question_provider = None
        self.question_study_item_id = None
        self.pending_study_item_id = None
        self.selection_reason = ""
        self._range_diagnostic: str | None = None
        self.selection_reason_label.clear()
        self.selection_reason_label.hide()
        tree = self.tree_source()
        if tree is None:
            self.spot_label.setText(EMPTY_STATE)
            self.table.show_state(None)
            return

        try:
            if self.reviewed_training_tree is not None:
                if tree != self.reviewed_training_source_tree:
                    self.spot_label.setText("Reviewed training paused: the selected simulation changed.")
                    self.table.show_state(None)
                    return
                tree, generation = pin_monker_tree(dict(self.reviewed_training_tree))
                identity = generation.identity if generation is not None else None
                if identity != self.reviewed_training_identity:
                    raise GenerationError("Reviewed training paused: the publication changed. Review the hands again.")
            if self.study_progress is not None and self.study_generation is not None:
                if tree != self.study_source_tree:
                    self.pause_study("Study paused because the selected tree changed.")
                    self.spot_label.setText("Resume the study from its original tree.")
                    self.table.show_state(None)
                    return
                self.study_generation.check_available()
                if self.study_tree is not None:
                    tree = dict(self.study_tree)
            question = self.draw(tree)
        except GenerationError as error:
            self.pause_study(str(error))
            self.spot_label.setText(str(error))
            self.table.show_state(None)
            return
        except PreflopAdvisorError as error:
            self.spot_label.setText(str(error))
            self.table.show_state(None)
            return

        if question is None:
            diagnostic = getattr(self, "_range_diagnostic", None)
            self.spot_label.setText(f"Strategy unavailable: {diagnostic}" if diagnostic else self.nothing_to_ask())
            self.table.show_state(None)
            return

        self.question = question
        self.question_study_item_id = self.pending_study_item_id
        self.pending_study_item_id = None
        self.question_presentation_id = None
        if self.study_progress is not None and self.question_study_item_id is not None and self.history is not None:
            targets = self.target_frequencies(question)
            if targets:
                phase = self.study_presentation_phase()
                evs = None
                if (
                    self.study_generation is not None
                    and self.study_generation.economic_eligible
                    and self.chips_per_bb > 0
                ):
                    values = {
                        result.action: result.ev / self.chips_per_bb
                        for result in question.results
                        if result.ev is not None
                    }
                    if values.keys() == targets.keys():
                        evs = values
                presentation = self.study_progress.present(
                    self.question_study_item_id, phase, targets, datetime.now(timezone.utc), evs
                )
                if phase == "training":
                    self.selection_reason = presentation.selection_reason or ""
                self.question_presentation_id = presentation.presentation_id
                self.history.save_study(f"{self.study_key}:{self.study_progress.policy}", self.study_progress)
        self.question_source = self.source
        self.question_exercise_mode = self.exercise_mode
        self.question_source_decision_id = self.source_decision_id
        self.question_hand_feature_taxonomy = HAND_FEATURES_TAXONOMY if self.filter.native_feature is not None else None
        frequency_only = not self.gradable(question.results, question.legal_actions)
        self.spot_label.setText(
            question.spot.label + (" · Frequency practice, EV grading unavailable" if frequency_only else "")
        )
        self.selection_reason_label.setText(self.selection_reason)
        self.selection_reason_label.setVisible(bool(self.selection_reason))
        self.table.show_state(question.table, question.hand)
        self.show_answers(question)
        self.next_button.setText("Deal a hand")

    def replay_decision(self, reviewed: ReviewedDecision) -> bool:
        """Ask one matched decision with its original cards and pre-action context."""
        self.clear_reviewed_training()
        self.pause_study("Exact replay opened.")
        self.clear_answer()
        self.question = None
        decision = reviewed.decision
        match = reviewed.match
        reason = self.exact_replay_context_error(decision, match)
        if reason:
            return self.exact_replay_unavailable(reason)
        hand = str(decision.hand.hero_cards).replace(" ", "")
        if not decision.hand.hand_key or not looks_like_cards(decision.hand.hero_cards):
            return self.exact_replay_unavailable("the source cards are absent or invalid")
        tree = self.tree_source()
        if tree is None:
            return self.exact_replay_unavailable("no compatible simulation is selected")
        try:
            question, spot, reason = self.build_exact_replay_question(reviewed, decision, match, hand, tree)
        except (PreflopAdvisorError, ValueError) as error:
            return self.exact_replay_unavailable(str(error))
        if reason:
            return self.exact_replay_unavailable(reason)
        return self.present_exact_replay(question, spot, decision)

    def present_exact_replay(self, question: Question | None, spot: Spot | None, decision: RealDecision) -> bool:
        """Display one validated replay and attach its provenance to the next answer."""
        self.pause_study("Exact replay opened.")
        if question is None or spot is None or question.table is None:
            return self.exact_replay_unavailable("the source table state cannot be displayed")
        if decision.pot_bb is None or decision.taken.to_call_bb is None:
            return self.exact_replay_unavailable("the source pot or amount owed is unknown")
        context_error = self.exact_replay_table_facts_error(question, decision)
        if context_error:
            return self.exact_replay_unavailable(context_error)
        question = replace(
            question,
            table=replace(
                question.table,
                pot=float(decision.pot_bb),
                to_call=float(decision.taken.to_call_bb),
            ),
        )
        self.source_decision_id = decision.source_decision_id
        self.source = ""
        self.exercise_mode = "exact-replay"
        self.pinned_spot = spot
        self.session_spots = []
        self.session_source_decision_ids = []
        self.extra_spots[spot.label] = spot
        self.offer_spots(self.seats)
        self.filter = replace(self.filter, exact_line=tuple(spot.line))
        self.question = question
        self.question_study_item_id = None
        self.pending_study_item_id = None
        self.question_source = ""
        self.question_exercise_mode = "exact-replay"
        self.question_source_decision_id = self.source_decision_id
        self.question_hand_feature_taxonomy = None
        self.spot_label.setText(f"Exact replay — {spot.label}")
        self.selection_reason_label.setText(
            "Exact replay: the original cards and decision are fixed; no sampling was used."
        )
        self.selection_reason_label.show()
        self.table.show_state(question.table, question.hand)
        self.show_answers(question)
        self.next_button.setText("Train another hand at this node")
        return True

    @staticmethod
    def exact_replay_table_facts_error(question: Question, decision: RealDecision) -> str:
        """Require the chosen provider to reconstruct the source pot and amount owed."""
        table = question.table
        if table is None or table.pot is None:
            return "the selected simulation cannot establish the source pot"
        if decision.pot_bb is None or round(table.pot, 2) != round(decision.pot_bb, 2):
            return "the source pot does not match the selected simulation"
        if table.to_call is None or decision.taken.to_call_bb is None:
            return "the selected simulation cannot establish the amount owed"
        if round(table.to_call, 2) != round(decision.taken.to_call_bb, 2):
            return "the source amount owed does not match the selected simulation"
        return ""

    @staticmethod
    def exact_replay_context_error(decision: RealDecision | None, match: Match | None) -> str:
        """Validate the source facts that must be known before a provider is read."""
        for reason in (
            TrainerPanel.replay_match_error(match),
            TrainerPanel.replay_source_error(decision),
            TrainerPanel.replay_reconstruction_error(decision),
        ):
            if reason:
                return reason
        return ""

    @staticmethod
    def replay_match_error(match: Match | None) -> str:
        """Explain why a source decision is not backed by a matched reference."""
        if match is None or match.status != "exact":
            return "the selected source decision is not an exact match"
        if not match.comparable or match.node is None:
            return "the matched strategy or node is unavailable"
        return ""

    @staticmethod
    def replay_source_error(decision: RealDecision | None) -> str:
        """Explain which source decision facts are missing."""
        if decision is None or decision.pot_bb is None or decision.taken.to_call_bb is None:
            return "the source pot, amount owed or effective stack is unknown"
        return ""

    @staticmethod
    def replay_reconstruction_error(decision: RealDecision | None) -> str:
        """Reject disagreements between recorded and independently rebuilt source facts."""
        if decision is None:
            return "the selected source decision is unavailable"
        if decision.pot_discrepancy_bb is not None and abs(decision.pot_discrepancy_bb) > 1e-6:
            return "the source pot does not match the reconstructed pot"
        if decision.effective_stack_discrepancy_bb is not None and abs(decision.effective_stack_discrepancy_bb) > 1e-6:
            return "the source effective stack does not match the reconstructed stack"
        return ""

    def exact_replay_unavailable(self, reason: str) -> bool:
        """Clear the stale answer and explain why exact replay cannot be shown."""
        self.selection_reason_label.clear()
        self.selection_reason_label.hide()
        self.spot_label.setText(f"Exact replay is unavailable: {reason}")
        self.table.show_state(None)
        return False

    def build_exact_replay_question(
        self, reviewed: ReviewedDecision, decision: RealDecision, match: Match, hand: str, tree: dict[str, Any]
    ) -> tuple[Question | None, Spot | None, str]:
        """Read the selected provider and validate a replay against its current strategy."""
        tree, generation = pin_monker_tree(tree)
        identity = generation.identity if generation is not None else None
        if identity != reviewed.generation_identity:
            return None, None, "the selected publication changed since this hand was reviewed"
        provider = provider_for(tree, self.tree_reader_configs)
        if review_source_identity(provider) != reviewed.legacy_source_identity:
            return None, None, "the source changed or was not recorded. Review the hands again."
        metadata = provider.metadata()
        context_error = self.replay_economic_context_error(decision, metadata)
        if context_error:
            return None, None, context_error
        self.note_simulation(tree)
        TrainerPanel.note_provider_identity(self, provider)
        self.chips_per_bb = metadata.chips_per_bb
        self.stack = metadata.stack_bb
        self.game = metadata.game
        self.ante = metadata.ante_bb
        self.seats = list(metadata.seats)
        self.sizings = provider.sizings()
        source_stack, stack_reconstructed, reason = self.exact_replay_stack(decision, metadata.stack_bb)
        if reason:
            return None, None, reason
        node_ref = match.node
        if node_ref is None:
            return None, None, "the matched strategy or node is unavailable"
        spot = decision.spot(node_ref)
        node = provider.resolve(node_for(spot.hero, spot.line))
        if node is None or node_identity(node) != node_identity(node_ref):
            return None, None, "the selected simulation no longer holds the source decision"
        question, reason = self.question_from_exact_node(provider, node, reviewed, hand, spot)
        if reason:
            return None, None, reason
        if question is None:
            return None, None, "the source table state cannot be displayed"
        if source_stack is None:
            return None, None, "the source effective stack is unknown for this action"
        reason = self.replay_stack_mismatch(question, decision, source_stack, stack_reconstructed)
        return (None, spot, reason) if reason else (question, spot, "")

    @staticmethod
    def exact_replay_stack(decision: RealDecision, simulation_stack: float) -> tuple[float | None, bool, str]:
        """Find a source effective stack and require an unstated reconstruction to match depth."""
        source_stack = decision.reconstructed_effective_stack_bb
        reconstructed = source_stack is not None
        if source_stack is None and decision.hand.stack_stated:
            prior = decision.hand.actions[: decision.index]
            if all(action.betting_kind == "Fold" for action in prior):
                source_stack = decision.hand.stack_bb
        if source_stack is None:
            return None, reconstructed, "the source effective stack is unknown for this action"
        if not reconstructed and abs(decision.hand.stack_bb - simulation_stack) > 1e-6:
            return None, reconstructed, "the source starting stack does not match the selected simulation"
        return source_stack, reconstructed, ""

    def question_from_exact_node(
        self, provider: StrategyProvider, node: Any, reviewed: ReviewedDecision, hand: str, spot: Spot
    ) -> tuple[Question | None, str]:
        """Build a question only when the current node still has the reviewed strategy."""
        legal_actions = provider.legal_actions(node)
        reading = read_strategy(provider, node, hand)
        if reading.diagnostic:
            return None, f"strategy unavailable: {reading.diagnostic}"
        results = reading.results
        if not gradable(results, self.chips_per_bb, legal_actions):
            return None, "the selected simulation has no complete priced action set for these cards"
        reviewed_results = reviewed.mix
        if not reviewed_results or results != reviewed_results:
            return None, "the selected strategy changed since this hand was reviewed"
        question = self.question_for(provider, spot, hand, results, legal_actions)
        if question.table is None:
            return None, "the source table state cannot be displayed"
        return question, ""

    @staticmethod
    def replay_economic_context_error(decision: RealDecision, metadata: Any) -> str:
        """Require the current provider to retain the hand's stated economic assumptions."""
        hand = decision.hand
        if not hand.game_stated or hand.game.upper() != metadata.game.upper():
            return "the source game context does not match the selected simulation"
        if not hand.table_size_stated or hand.table_size != len(metadata.seats):
            return "the source table size does not match the selected simulation"
        if not hand.stack_stated or abs(hand.stack_bb - metadata.stack_bb) > 1e-6:
            return "the source starting stack does not match the selected simulation"
        if not hand.ante_stated or metadata.ante_bb is None:
            return "the source ante context is unknown for the selected simulation"
        if abs(hand.ante_bb - metadata.ante_bb) > 1e-6:
            return "the source ante does not match the selected simulation"
        return ""

    @staticmethod
    def replay_stack_mismatch(
        question: Question, decision: RealDecision, source_stack: float, stack_reconstructed: bool
    ) -> str:
        """Refuse replay if the source effective stack cannot be reproduced by the tree."""
        if not stack_reconstructed:
            return ""
        effective_stack = TrainerPanel.effective_stack_at_node(question, decision)
        if effective_stack is None:
            return "the selected simulation cannot establish the effective stack"
        if round(effective_stack, 2) != round(source_stack, 2):
            return "the source effective stack does not match the selected simulation"
        return ""

    @staticmethod
    def effective_stack_at_node(question: Question, decision: RealDecision) -> float | None:
        """Get the effective stack from the table state used to construct the question."""
        if question.table is None:
            return None
        hero_seat = question.table.seat(decision.hand.hero)
        opponents = [
            seat.stack for seat in question.table.seats if not seat.hero and not seat.folded and seat.stack is not None
        ]
        if hero_seat is None or hero_seat.stack is None or not opponents:
            return None
        return min(hero_seat.stack, max(opponents))

    def draw(self, tree: dict[str, Any]) -> Question | None:
        """Pick a spot and a hand the selected tree can answer.

        A tree holds the lines its solver was run for and no others, so a spot is only a
        question once the ranges behind it exist. Rather than filter the catalogue up
        front -- which would mean reading the whole tree to build a menu -- the shuffled
        catalogue is walked and a spot that answers nothing is passed over -- including
        one whose file exists but does not hold the hand, which comes back as a placeholder
        rather than as nothing at all.

        Walked, not sampled. Drawing at random with replacement can miss a spot that is
        there: a nine-handed catalogue is 81 of them, so a tree exporting one line would
        be declared empty better than half the time. Every spot is looked at once before
        saying the tree has nothing to drill.

        A spot whose node exists but did not hold the hand dealt is asked which hands it
        does hold, and one of those is dealt back out. Dealing again at random would not
        do: a node of a truncated export may hold a handful of the sixteen thousand, and
        five more draws would miss them as surely as the first. A spot the tree holds no
        node for is passed over without dealing at all, since no hand can conjure a file.
        """
        tree, _ = pin_monker_tree(tree)
        legacy_provider = (
            getattr(self, "reviewed_legacy_provider", None)
            if tree == getattr(self, "reviewed_training_tree", None)
            else None
        )
        provider = legacy_provider or provider_for(tree, self.tree_reader_configs)
        legacy_identity = getattr(self, "reviewed_training_legacy_identity", None)
        if legacy_identity is not None and (getattr(provider, "review_identity", None) != legacy_identity):
            raise GenerationError("Reviewed training paused: the source changed. Review the hands again.")
        metadata = provider.metadata()
        self.note_simulation(tree)
        TrainerPanel.note_provider_identity(self, provider)
        cards = CARDS_PER_GAME.get(metadata.game.upper(), 4)
        self.offer_spots(list(metadata.seats))
        self.game = metadata.game
        self.update_filter_options(list(metadata.seats), metadata.game)
        if self.pinned_spot is not None:
            # One decision, asked for by name: there is nothing to shuffle it against.
            # Unless the filters exclude it -- the pin is held while the bar narrows, and
            # drilling a seat or a line the bar says is filtered out contradicts it. The
            # session then reports what it cannot match, which is what an empty filter
            # state already reads as.
            spots = [self.pinned_spot] if self.filter.allows_spot(self.pinned_spot) else []
        elif self.session_spots:
            # The next decision of a session of several, rotated so the pass repeats.
            spots = [self.session_spots.pop(0)]
            self.session_spots.append(spots[0])
            self.source_decision_id = self.session_source_decision_ids.pop(0)
            self.session_source_decision_ids.append(self.source_decision_id)
            self.source = "reviewed" if self.source_decision_id else ""
            self.exercise_mode = "source-retraining" if self.source_decision_id else "node-practice"
        else:
            spots = self.chosen_spots(list(metadata.seats))
            self.rng.shuffle(spots)

        self.sizings = provider.sizings()
        # The EV unit belongs to the simulation that answered, not to this panel: a tree
        # declaring another one -- ``ChipsPerBB`` under ``[TreeReader]`` -- would have
        # every verdict, loss and displayed EV divided by the wrong number otherwise.
        self.chips_per_bb = metadata.chips_per_bb
        self.stack = metadata.stack_bb
        self.game = metadata.game
        self.ante = metadata.ante_bb
        self.seats = list(metadata.seats)
        if self.study_progress is not None:
            expected_key = self.study_context_key(self.study_seed.value(), self.study_budget.value())
            if expected_key != self.study_key:
                self.study_progress = None
                self.study_key = None
                self.study_status_label.setText(
                    "Study paused because the tree or filters changed. Resume it from the same context."
                )
                return None
            now = datetime.now(timezone.utc)
            item_id = self.next_study_item(now)
            if item_id is None:
                if self.study_gate_message:
                    self.study_status_label.setText(self.study_gate_message)
                    return None
                if self.study_progress.completed < self.study_progress.assignment.budget:
                    status = "training in progress"
                elif len(self.study_progress.assessment_results) == len(self.study_progress.assignment.holdout_ids):
                    status = "delayed assessment complete"
                else:
                    status = "training complete; delayed holdout is not open yet"
                self.study_status_label.setText(
                    f"{self.study_progress.policy.title()} arm · {status} · "
                    f"training {self.study_progress.completed}/{self.study_progress.assignment.budget} · "
                    f"assessment {len(self.study_progress.assessment_results)}/"
                    f"{len(self.study_progress.assignment.holdout_ids)}"
                )
                self.history.save_study(f"{self.study_key}:{self.study_progress.policy}", self.study_progress)  # type: ignore[union-attr]
                return None
            self.history.save_study(f"{self.study_key}:{self.study_progress.policy}", self.study_progress)  # type: ignore[union-attr]
            question = self.question_from_study_id(provider, item_id)
            if question is None:
                self.study_status_label.setText("The saved study item is no longer available in this tree.")
            elif self.study_question_phase == "baseline":
                self.selection_reason = ""
            elif self.study_question_phase == "assessment":
                self.selection_reason = "Delayed blind assessment item"
            self.pending_study_item_id = item_id if question is not None else None
            return question
        if self.sampling == "observed-errors" and self.pinned_spot is None and not self.session_spots:
            return self.draw_observed_error(provider, spots, cards)
        pool = list(self.candidates(provider, spots, cards, self.pool_size()))
        if not pool:
            logger.warning("No spot of %s answered", tree.get("folder"))
            return None
        # The record is read only for the modes that weigh it. It is a GROUP BY over every
        # answer ever given, and the plain draw -- what the trainer has always done, and
        # what a session starts on -- never looks at it.
        # A pinned or reviewed queue already defines its own selection.
        mode = "random" if self.sampling == "observed-errors" else self.sampling
        record = self.track_record() if sampler.reads_history(mode) else None
        selected = sampler.pick(pool, mode, self.chips_per_bb, record, self.rng)
        self.selection_reason = (
            "" if selected is None else sampler.explain_weighting(mode, selected, self.chips_per_bb, record)
        )
        return selected

    def study_presentation_phase(self) -> StudyPhase:
        if self.study_question_phase == "baseline":
            return "baseline"
        return "delayed_assessment" if self.study_question_phase == "assessment" else "training"

    def next_study_item(self, now: datetime) -> str | None:
        """Keep blind baselines ahead of training and delay assessment across all arms."""
        self.study_gate_message = ""
        progress = self.study_progress
        if progress is None:
            return None
        self.study_question_phase = "training"
        if progress.assignment.baseline_required:
            handled, baseline = self._study_baseline_gate(progress)
            if handled:
                return baseline
        item = progress.next_item_id()
        if item is not None:
            return item
        if progress.assignment.baseline_required and not self._study_delay_ready(progress, now):
            return None
        self.study_question_phase = "assessment"
        return progress.next_assessment_item_id(now)

    def _study_baseline_gate(self, progress: StudyProgress) -> tuple[bool, str | None]:
        arms = self.study_arms_for_gate()
        if arms is None:
            return True, None
        order = progress.assignment.arm_order
        preceding = set(order[: order.index(progress.policy)])
        earlier = [arm for arm in arms if arm.policy in preceding]
        baseline = progress.next_baseline_item_id()
        if baseline is not None:
            if any(arm.next_baseline_item_id() is not None for arm in earlier):
                self.study_gate_message = f"Complete baselines in the saved arm order: {', '.join(order)}."
                return True, None
            self.study_question_phase = "baseline"
            return True, baseline
        if any(arm.next_baseline_item_id() is not None for arm in arms):
            self.study_gate_message = "Complete the blind baseline in every arm before training."
            return True, None
        return self._study_training_gate(progress, earlier, order)

    def _study_training_gate(
        self, progress: StudyProgress, earlier: list[StudyProgress], order: tuple[StudyPolicy, ...]
    ) -> tuple[bool, str | None]:
        if progress.completed < progress.assignment.budget and any(
            arm.completed < arm.assignment.budget for arm in earlier
        ):
            self.study_gate_message = f"Complete training in the saved arm order: {', '.join(order)}."
            return True, None
        return False, None

    def _study_delay_ready(self, progress: StudyProgress, now: datetime) -> bool:
        arms = self.study_arms_for_gate()
        if arms is None:
            return False
        if any(arm.completed_at is None for arm in arms):
            self.study_gate_message = "Complete training in every arm before delayed assessment."
            return False
        latest = max(datetime.fromisoformat(arm.completed_at) for arm in arms if arm.completed_at is not None)
        if now < latest + timedelta(seconds=progress.assignment.assessment_delay_seconds):
            self.study_gate_message = "The shared delayed-assessment interval has not elapsed."
            return False
        return True

    def study_arms_for_gate(self) -> list[StudyProgress] | None:
        if self.history is None or self.study_key is None or self.study_progress is None:
            return None
        try:
            arms = [self.history.load_study(f"{self.study_key}:{policy}") for policy in POLICIES]
            if any(not self._compatible_study_arm(arm, self.study_progress) for arm in arms):
                raise ValueError("Study arms are missing or incompatible")
        except (ValueError, sqlite3.Error) as error:
            self.study_gate_message = f"Study unavailable: {error}"
            return None
        return [arm for arm in arms if arm is not None]

    @staticmethod
    def _compatible_study_arm(arm: StudyProgress | None, reference: StudyProgress) -> bool:
        return (
            arm is not None
            and arm.assignment == reference.assignment
            and arm.generation_context == reference.generation_context
        )

    def draw_observed_error(self, provider: StrategyProvider, spots: list[Spot], cards: int) -> Question | None:
        """Resample a gradeable hand at a node with matching, verified historical errors."""
        self.observed_empty_reason = ""
        scope = self.observed_scope(provider)
        if scope is None:
            return None
        nodes = observed_nodes(
            self.history,
            scope,
            cast(ErrorKind, self.error_filter.currentData()),
            cast(AttemptKind, self.attempt_filter.currentData()),
        )
        if not nodes:
            self.observed_empty_reason = (
                "No scored errors match the selected generation, error type and attempt filter."
            )
            return None
        pool, skipped = self.observed_pool(provider, spots, cards, nodes)
        skipped_detail = ", ".join(f"{reason}: {count}" for reason, count in sorted(self.observed_skip_reasons.items()))
        if not pool:
            self.observed_empty_reason = (
                f"No gradeable hand is available at the {skipped} matching nodes. Skipped nodes · {skipped_detail}."
                if skipped
                else "No recorded error node matches the selected seats and situations."
            )
            return None
        selected = self.rng.choice(pool)
        node = selected.node or node_for(selected.spot.hero, selected.spot.line)
        evidence = nodes[node_identity(node)]
        self.exercise_mode = "observed-error-practice"
        self.selection_reason = (
            f"Observed errors · {evidence.first_errors} first and {evidence.repeat_errors} repeat answers "
            f"at this node in the selected generation · {evidence.total_loss:.2f} bb recorded loss. "
            f"A new hand is sampled at the node. {skipped} matching nodes skipped without a gradeable hand."
            + (f" Skipped nodes · {skipped_detail}." if skipped_detail else "")
        )
        return selected

    def observed_scope(self, provider: StrategyProvider) -> HistoryFilter | None:
        """Require the selected verified generation before reading history."""
        generation = getattr(provider, "generation", None)
        if (
            not isinstance(generation, PinnedGeneration)
            or not generation.economic_eligible
            or generation.identity != self.strategy_revision
            or generation.context_id != self.economic_context_id
        ):
            self.observed_empty_reason = "Observed errors require a verified, economically eligible pinned generation."
            return None
        return HistoryFilter(
            simulation_id=self.simulation_id or None,
            game=self.game or None,
            stack_bb=self.stack,
            table_size=len(self.seats) or None,
            ante_bb=self.ante,
            grading_version=SCORING_VERSION,
            strategy_revision=self.strategy_revision,
            economic_context_id=self.economic_context_id,
            identity_status=self.identity_status,
        )

    def observed_pool(
        self, provider: StrategyProvider, spots: list[Spot], cards: int, nodes: dict[str, ObservedNode]
    ) -> tuple[list[Question], int]:
        """Build a bounded pool of gradeable questions at the observed nodes."""
        eligible = []
        self.observed_skip_reasons.clear()
        for spot in spots:
            node = provider.resolve(node_for(spot.hero, spot.line))
            if node is not None and node_identity(node) in nodes:
                eligible.append(spot)
        self.rng.shuffle(eligible)
        pool = []
        skipped = 0
        for spot in eligible:
            rejections: set[str] = set()
            question = self.candidate(provider, spot, cards, rejections, True)
            if question is None or not self.gradable(question.results, question.legal_actions):
                skipped += 1
                # Count each skipped node once, using the most specific reason
                # observed among its matching hands.
                reason = next(
                    (
                        label
                        for label in (
                            "strategy filter",
                            "economic grading unavailable",
                            "strategy unavailable",
                            "no strategy rows",
                        )
                        if label in rejections
                    ),
                    "hand filter or no matching hands",
                )
                if question is not None:
                    reason = "economic grading unavailable"
                self.observed_skip_reasons[reason] += 1
                continue
            pool.append(question)
            if len(pool) >= self.pool_size():
                break
        return pool, skipped

    def study_context_key(
        self,
        seed: int,
        budget: int,
        *,
        legacy: bool = False,
        logical: bool = False,
        recorded: StudyGenerationContext | None = None,
    ) -> str:
        """Key one shared three-arm assignment to the selected tree and trainer filters."""
        context = {
            "simulation_id": self.simulation_id,
            "strategy_revision": self.strategy_revision,
            "generation": self.study_generation.identity
            if self.study_generation
            else f"legacy:{self.legacy_study_session}",
            "economic_context_id": self.economic_context_id,
            "identity_status": self.identity_status,
            "game": self.game,
            "stack_bb": self.stack,
            "seats": self.seats,
            "ante_bb": self.ante,
            "filter": repr(self.filter),
            "spot": self.spot_choice.currentText(),
            "seed": seed,
            "budget": budget,
        }
        if not legacy:
            context["provider_directory"] = str(self.study_generation.directory) if self.study_generation else None
            context["source"] = self.study_generation.source if self.study_generation else None
            if getattr(self, "study_baseline_check", None) is not None and self.study_baseline_check.isChecked():
                context["baseline_required"] = True
            if getattr(self, "study_pilot_check", None) is not None and self.study_pilot_check.isChecked():
                context["pilot_scenarios"] = True
        _apply_study_key_identity(context, recorded, logical, self.study_generation is not None)
        digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode("utf-8")).hexdigest()
        version = "request-v1" if logical else "v1" if legacy else "v2"
        return f"trainer-study-{version}:{digest}"

    @staticmethod
    def study_item_id(question: Question) -> str:
        """Name the exact node and concrete holding so a saved item can be replayed."""
        node = question.node
        hero = question.spot.hero if node is None else node.hero
        line = question.spot.line if node is None else node.path
        return json.dumps(
            {"hero": hero, "line": list(line), "hand": question.hand},
            sort_keys=True,
            separators=(",", ":"),
        )

    def question_from_study_id(self, provider: StrategyProvider, item_id: str) -> Question | None:
        """Resolve one persisted exact item against the current strategy provider."""
        try:
            raw = json.loads(item_id)
            hero = str(raw["hero"])
            line = [(str(seat), str(action)) for seat, action in raw["line"]]
            hand = str(raw["hand"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None
        spot = Spot(" → ".join([hero, *(f"{seat} {action}" for seat, action in line)]), hero, line)
        node = provider.resolve(node_for(hero, line))
        if node is None or not provider.has_node(node) or not self.filter.allows_spot(spot):
            return None
        if not self.filter.allows_hand(hand):
            return None
        legal_actions = provider.legal_actions(node)
        reading = read_strategy(provider, node, hand)
        if reading.diagnostic:
            self.spot_label.setText(f"Strategy unavailable: {reading.diagnostic}")
            return None
        results = reading.results
        if not self.asks(results, hand, legal_actions):
            return None
        question = self.question_for(provider, spot, hand, results, legal_actions)
        if self.target_frequencies(question) is None:
            self.spot_label.setText("Study item unavailable: its frequency vector cannot be recorded exactly.")
            return None
        return question

    def start_study(self) -> None:
        """Create or resume one arm in a shared, equal-budget study assignment."""
        if self.history is None:
            self.study_status_label.setText("Study plans need a writable training history to resume safely.")
            return
        self.prepare_study_context()
        tree = self.tree_source()
        if tree is None:
            self.study_status_label.setText(EMPTY_STATE)
            return
        source_tree = dict(tree)
        try:
            tree, generation = pin_monker_tree(tree)
        except PreflopAdvisorError as error:
            self.study_status_label.setText(str(error))
            return
        provider = provider_for(tree, self.tree_reader_configs)
        metadata = provider.metadata()
        self.note_simulation(tree)
        self.game = metadata.game
        self.stack = metadata.stack_bb
        self.ante = metadata.ante_bb
        self.seats = list(metadata.seats)
        self.sizings = provider.sizings()
        self.chips_per_bb = metadata.chips_per_bb
        self.offer_spots(list(metadata.seats))
        self.update_filter_options(list(metadata.seats), metadata.game)
        spots = self.chosen_spots(list(metadata.seats))
        seed = self.study_seed.value()
        budget = self.study_budget.value()
        pilot = self.study_pilot_check.isChecked()
        if pilot and not self._pilot_study_available(generation, metadata.game):
            self.study_status_label.setText(
                "Pilot studies require a verified six-max PLO4 publication and a blind baseline."
            )
            return
        try:
            unique = self.study_candidates(provider, spots, metadata.game, seed)
        except PreflopAdvisorError as error:
            self.study_status_label.setText(f"Study unavailable: {error}")
            return
        if pilot:
            missing = PILOT_SCENARIOS - {item.scenario_id for item in unique.values()}
            if missing:
                self.study_status_label.setText(
                    "Pilot scenarios unavailable with this source or filters: "
                    + ", ".join(sorted(missing))
                    + ". Clear restrictive filters or select another publication."
                )
                return
        self.study_generation = generation
        key = self.study_context_key(seed, budget)
        request_key = self.study_context_key(seed, budget, logical=True)
        linked = self.history.study_link(request_key) if generation is not None else None
        if generation is not None and linked is None:
            try:
                linked = self.recover_study_link(request_key, seed, budget)
            except ValueError as error:
                self.study_status_label.setText(f"Saved study state is invalid: {error}")
                return
        if linked is not None and linked != key:
            try:
                relocated = self.matches_relocated_study(linked, seed, budget)
            except ValueError as error:
                self.study_status_label.setText(f"Saved study state is invalid: {error}")
                return
            if not relocated:
                self.study_status_label.setText(
                    "The saved study belongs to a different generation. Start a new study with a different seed or budget."
                )
                return
            key = linked
        study_state = self.load_study_assignment(key, unique, seed, budget)
        if study_state is None:
            return
        if generation is not None and self.history.bind_study(request_key, key) != key:
            self.study_status_label.setText("Another generation already owns this study request. Start a new study.")
            return
        if generation is not None:
            self.study_source_tree = source_tree
            self.study_tree = dict(tree)
        assignment, arms = study_state
        resumed = any(progress is not None and progress.completed > 0 for progress in arms.values())
        policy = cast(StudyPolicy, self.study_policy_choice.currentData())
        self.activate_study(key, assignment, arms, policy, budget, seed, resumed=resumed)

    def recover_study_link(self, request_key: str, seed: int, budget: int) -> str | None:
        """Associate a pre-link study with this request using its recorded identity."""
        if self.history is None:
            return None
        for key, context in self.history.study_generations(seed, budget):
            if self.study_context_key(seed, budget, recorded=context) == key:
                return self.history.bind_study(request_key, key)
        return None

    def matches_relocated_study(self, key: str, seed: int, budget: int) -> bool:
        """Check the original key and all saved arms before accepting a new location."""
        if self.history is None or self.study_generation is None:
            return False
        recorded = self._recorded_study_context(key, seed, budget)
        current = study_generation_context(self.study_generation, self.identity_status)
        return (
            recorded is not None
            and same_study_publication(recorded, current)
            and (self.study_context_key(seed, budget, recorded=recorded) == key)
        )

    def _recorded_study_context(self, key: str, seed: int, budget: int) -> StudyGenerationContext | None:
        if self.history is None:
            return None
        contexts = []
        for policy in POLICIES:
            progress = self.history.load_study(f"{key}:{policy}")
            if progress is not None:
                if progress.assignment.seed != seed or progress.assignment.budget != budget:
                    return None
                contexts.append(progress.generation_context)
        if not contexts or contexts[0] is None or any(context != contexts[0] for context in contexts):
            return None
        return contexts[0]

    def prepare_study_context(self) -> None:
        """Clear the previous question and review provenance before changing tree context."""
        self.pause_study("A new study is starting.")
        self.study_progress = None
        self.study_key = None
        self.study_generation = None
        self.study_source_tree = None
        self.study_tree = None
        self.study_question_phase = "training"
        self.session_spots = []
        self.session_source_decision_ids = []
        self.source = ""
        self.exercise_mode = "node-practice"
        self.source_decision_id = None
        self.question_source = ""
        self.question_exercise_mode = "node-practice"
        self.question_source_decision_id = None
        self.question_hand_feature_taxonomy = None
        self.clear_answer()
        self.question = None
        self.question_study_item_id = None
        self.pending_study_item_id = None
        self.table.show_state(None)
        self.spot_label.setText("Study setup in progress.")
        self.next_button.setText("Deal a hand")

    def activate_study(
        self,
        key: str,
        assignment: StudyAssignment,
        arms: dict[StudyPolicy, StudyProgress | None],
        policy: StudyPolicy,
        budget: int,
        seed: int,
        *,
        resumed: bool = False,
    ) -> None:
        """Set the selected policy state and show its comparison or next question."""
        self.clear_reviewed_training()
        if self.history is None:
            return
        progress = arms.get(policy)
        if progress is None:
            progress = StudyProgress.start(assignment, policy)
            progress.generation_context = next(
                (arm.generation_context for arm in arms.values() if arm is not None),
                study_generation_context(self.study_generation, self.identity_status),
            )
            arms[policy] = progress
            self.history.save_study(f"{key}:{policy}", progress)
        self.study_progress = progress
        self.study_key = key
        self.study_status_label.setText(
            ("Resumed matching study" if resumed else "Study ready for the selected generation")
            + f" · {policy.title()} arm · {progress.completed}/{budget} answers · "
            f"shared family holdout: {len(assignment.holdout_ids)} items · seed {seed}"
            + (" · legacy source, session only" if self.study_generation is None else "")
            + (f" · arm order: {', '.join(assignment.arm_order)}" if assignment.baseline_required else "")
        )
        comparison = self.study_comparison_summary(key)
        if comparison:
            self.clear_answer()
            self.question = None
            self.question_study_item_id = None
            self.pending_study_item_id = None
            self.study_question_phase = "training"
            self.table.show_state(None)
            self.spot_label.setText("Study comparison complete.")
            self.next_button.setText("Deal a hand")
            self.study_status_label.setText(comparison)
            return
        self.next_hand()

    def _pilot_study_available(self, generation: PinnedGeneration | None, game: str) -> bool:
        return (
            generation is not None
            and generation.economic_eligible
            and game.upper() in {"PLO", "PLO4"}
            and len(self.seats) == 6
            and self.study_baseline_check.isChecked()
        )

    def study_candidates(
        self, provider: StrategyProvider, spots: list[Spot], game: str, seed: int
    ) -> dict[str, StudyCandidate]:
        """Build a stable cohort without changing the trainer's regular random stream."""
        previous_rng = self.rng
        self.rng = random.Random(seed)  # nosec B311 -- deterministic study assignment only
        try:
            if self.study_pilot_check.isChecked():
                spots = [spot for spot in pilot_spots(provider, self.seats) if self.filter.allows_spot(spot)]
            questions = self.study_candidate_questions(provider, spots, CARDS_PER_GAME.get(game.upper(), 4))
        finally:
            self.rng = previous_rng
        unique: dict[str, StudyCandidate] = {}
        pilot = self.study_pilot_check.isChecked()
        for question in questions:
            if question.node is None:
                continue
            item_id = self.study_item_id(question)
            scenario = pilot_scenario_for_item(item_id, self.seats) if pilot else None
            if pilot and scenario is None:
                continue
            unique[item_id] = StudyCandidate(item_id, canonical_hand_key(question.hand), scenario)

        return unique

    def study_candidate_questions(self, provider: StrategyProvider, spots: list[Spot], cards: int) -> list[Question]:
        """Sample a bounded set of concrete holdings from every selected situation."""
        if self.study_pilot_check.isChecked():
            return self.pilot_candidate_questions(provider, spots, cards)
        attempts = min(16, max(2, 32 // max(1, len(spots))))
        questions = []
        for spot in spots:
            for _ in range(attempts):
                question = self.candidate(provider, spot, cards)
                if question is not None and self.study_question_recordable(question):
                    questions.append(question)
        return questions

    def pilot_candidate_questions(self, provider: StrategyProvider, spots: list[Spot], cards: int) -> list[Question]:
        """Sample enough distinct hand families in each supported pilot scenario."""
        groups: dict[str, list[Spot]] = {}
        for spot in spots:
            scenario = pilot_scenario_for_node(spot.hero, [list(step) for step in spot.line], self.seats)
            if scenario is not None:
                groups.setdefault(scenario, []).append(spot)
        questions = []
        for group in groups.values():
            families: set[str] = set()
            for _ in range(16):
                for spot in group:
                    question = self.candidate(provider, spot, cards)
                    if question is not None and self.study_question_recordable(question):
                        questions.append(question)
                        families.add(canonical_hand_key(question.hand))
                if len(families) >= 8:
                    break
        return questions

    def study_question_recordable(self, question: Question) -> bool:
        """Only assign items whose targets can be persisted and scored without normalization."""
        return self.gradable(question.results, question.legal_actions) and self.target_frequencies(question) is not None

    def load_study_assignment(
        self, key: str, candidates: dict[str, StudyCandidate], seed: int, budget: int
    ) -> tuple[StudyAssignment, dict[StudyPolicy, StudyProgress | None]] | None:
        """Restore consistent arms or create the shared assignment and its three states."""
        if self.history is None:
            return None
        try:
            arms = {policy: self.history.load_study(f"{key}:{policy}") for policy in POLICIES}
        except ValueError as error:
            self.study_status_label.setText(f"Saved study state is invalid: {error}")
            return None
        existing = [progress for progress in arms.values() if progress is not None]
        expected = study_generation_context(self.study_generation, self.identity_status)
        if any(not same_study_publication(progress.generation_context, expected) for progress in existing):
            self.study_status_label.setText(
                "Saved study generation is incompatible. Start a new study with a different seed or budget."
            )
            return None
        if existing:
            assignment = existing[0].assignment
            if any(progress.assignment != assignment for progress in existing):
                self.study_status_label.setText("Saved study arms disagree on their shared assignment.")
                return None
        else:
            old_key = self.study_context_key(seed, budget, legacy=True)
            try:
                old_study = any(self.history.load_study(f"{old_key}:{policy}") is not None for policy in POLICIES)
            except ValueError as error:
                self.study_status_label.setText(f"Saved study state is invalid: {error}")
                return None
            if old_study and self.study_generation is not None:
                self.study_status_label.setText(
                    "Older study lacks provider provenance. Start a new study with a different seed or budget."
                )
                return None
            return self.create_study_arms(key, candidates, seed, budget)
        return assignment, arms

    def create_study_arms(
        self, key: str, candidates: dict[str, StudyCandidate], seed: int, budget: int
    ) -> tuple[StudyAssignment, dict[StudyPolicy, StudyProgress | None]] | None:
        """Create and persist the shared assignment plus all policy states."""
        if self.history is None:
            return None
        try:
            if self.study_pilot_check.isChecked():
                assignment = StudyAssignment.create_pilot(tuple(candidates.values()), seed=seed, budget=budget)
            else:
                assignment = StudyAssignment.create(
                    tuple(candidates.values()),
                    seed=seed,
                    budget=budget,
                    baseline_required=self.study_baseline_check.isChecked(),
                )
        except ValueError as error:
            self.study_status_label.setText(str(error))
            return None
        arms: dict[StudyPolicy, StudyProgress | None] = {}
        for policy in POLICIES:
            progress = StudyProgress.start(assignment, policy)
            progress.generation_context = study_generation_context(self.study_generation, self.identity_status)
            arms[policy] = progress
            self.history.save_study(f"{key}:{policy}", progress)
        return assignment, arms

    def show_study_dialog(self) -> None:
        """Open the study controls without increasing the trainer's minimum height."""
        self.study_dialog.show()
        self.study_dialog.raise_()
        self.study_dialog.activateWindow()

    def export_study_presentations(self) -> None:
        """Export the current study's raw presentations for every schedule arm."""
        if self.history is None or self.study_key is None:
            self.study_status_label.setText("Start or resume a study before exporting presentations.")
            return
        try:
            arms: dict[StudyPolicy, StudyProgress] = {}
            for policy in POLICIES:
                arm = self.history.load_study(f"{self.study_key}:{policy}")
                if arm is None:
                    raise ValueError("A study arm is missing.")
                arms[policy] = arm
            if any(
                arm.completed != arm.assignment.budget or set(arm.assessment_results) != set(arm.assignment.holdout_ids)
                for arm in arms.values()
            ):
                raise ValueError("Finish all delayed assessments before exporting answers.")
            destination, _ = QFileDialog.getSaveFileName(
                self.study_dialog, "Export raw study presentations", "", "JSON files (*.json)"
            )
            if not destination:
                return
            write_study_presentations(destination, arms, history_path=self.history.path)
        except (OSError, ValueError, TypeError, sqlite3.Error) as error:
            self.study_status_label.setText(f"Study export failed: {error}")
            return
        self.study_status_label.setText(
            "Raw study presentations exported. Baseline and certification remain unavailable."
        )

    def pause_study(self, reason: str) -> None:
        """Stop study scoring while preserving its unanswered item for resumption."""
        if self.study_progress is None or self.study_key is None or self.history is None:
            return
        progress = self.study_progress
        progress.interrupt_presentations()
        self.history.save_study(f"{self.study_key}:{progress.policy}", progress)
        self.study_progress = None
        self.study_key = None
        self.study_generation = None
        self.study_source_tree = None
        self.study_tree = None
        self.question_study_item_id = None
        self.question_presentation_id = None
        self.pending_study_item_id = None
        self.study_status_label.setText(f"Study paused: {reason} Open Study to resume the pending item.")

    def study_comparison_summary(self, study_key: str) -> str:
        """Show a measured comparison only after all arms finish the shared holdout."""
        if self.history is None:
            return ""
        try:
            arms = {policy: self.history.load_study(f"{study_key}:{policy}") for policy in POLICIES}
        except ValueError:
            return ""
        if any(progress is None for progress in arms.values()):
            return ""
        complete_arms = {policy: progress for policy, progress in arms.items() if progress is not None}
        try:
            comparison = StudyComparison.from_delayed_assessments(complete_arms)
        except ValueError:
            return ""
        rows = [
            f"Observed delayed assessment · {comparison.budget} training items · {len(comparison.holdout_ids)} shared holdout items"
        ]
        rows.extend(self.study_metric_rows(comparison.metrics_by_policy))
        return "\n".join(rows)

    @staticmethod
    def study_metric_rows(metrics_by_policy: dict[StudyPolicy, dict[str, tuple[int, float | None]]]) -> list[str]:
        """Format the separately denominated observed study metrics."""
        rows = []
        for metric, label in (
            ("economic_loss_bb", "EV loss bb"),
            ("frequency_brier", "Brier"),
            ("mix_total_variation", "mix TV"),
        ):
            values = []
            for policy in POLICIES:
                count, mean = metrics_by_policy[policy][metric]
                value = "—" if mean is None else f"{mean:.3f}"
                values.append(f"{policy}: {value} ({count})")
            rows.append(f"{label}: " + " · ".join(values))
        return rows

    def candidates(self, provider: StrategyProvider, spots: list[Spot], cards: int, limit: int) -> Iterator[Question]:
        """Up to ``limit`` questions this table can answer, every spot walked once.

        A generator on purpose: the pool is filled as far as the mode needs and no further,
        so a difficulty-aware mode costs a handful of node reads rather than one per spot
        in the catalogue.
        """
        for spot in spots:
            question = self.candidate(provider, spot, cards)
            if question is None:
                continue
            yield question
            limit -= 1
            if limit <= 0:
                return

    def track_record(self) -> sampler.TrackRecord | None:
        """What the history says about the spots being sampled.

        Read once per deal rather than cached: the answer just given changes it, and the
        query is one indexed GROUP BY. Only asked for by the modes that weigh it -- see
        :func:`~preflop_advisor.sampler.reads_history` -- so a plain session costs no
        query at all. ``None`` when there is no history, which the modes that weigh it
        read as "nothing known" and sample at random.
        """
        filters = HistoryFilter(
            simulation_id=self.simulation_id or None,
            game=self.game or None,
            stack_bb=self.stack,
            table_size=len(self.seats) or None,
            ante_bb=self.ante,
            grading_version=SCORING_VERSION,
            exercise_mode="source-retraining" if self.source else "node-practice",
            strategy_revision=self.strategy_revision,
            economic_context_id=self.economic_context_id,
            identity_status="verified",
        )
        return sampler.TrackRecord.of(
            self.history, filters=filters, include_frequency=self.sampling == "frequency-recall"
        )

    def candidate(
        self,
        provider: StrategyProvider,
        spot: Spot,
        cards: int,
        rejections: set[str] | None = None,
        require_gradeable: bool = False,
    ) -> Question | None:
        """A question this spot can answer, or ``None`` when the filters leave it nothing.

        The spot did not answer for the hand dealt? Rather than deal again and hope, the
        node is asked which hands it holds and one of those is dealt back out. A node
        whose files are all empty -- a truncated export can leave one -- has nothing to
        draw from and is left after this one look.

        Every hand tried goes through the hand-class filter, the dealt one included: a
        session asked for double-suited hands must not be answered with a rainbow one
        because that is what came out of the deck.
        """
        node = provider.resolve(node_for(spot.hero, spot.line))
        if node is None or not provider.has_node(node):
            # Nothing behind this line at all: no hand would find anything.
            if rejections is not None:
                rejections.add("strategy unavailable")
            return None

        hand = deal(cards, self.rng)
        legal_actions = provider.legal_actions(node)
        question = self.candidate_hand(provider, node, spot, hand, legal_actions, rejections, require_gradeable)
        if question is not None:
            return question

        keys = provider.hands_at(node)
        if not keys:
            return None
        # Every key is looked at, not a sample of them. A class filter narrows sixteen
        # thousand hands to a few hundred, and eight arbitrary draws would report "nothing
        # matches" while the node holds plenty -- sampling cannot witness an absence.
        # Shuffled, so the hand asked still varies from deal to deal.
        order = list(keys)
        self.rng.shuffle(order)
        for key in order:
            held = hand_for_key(key, self.rng)
            if held is None or not self.filter.allows_hand(held):
                continue
            question = self.candidate_hand(provider, node, spot, held, legal_actions, rejections, require_gradeable)
            if question is not None:
                return question
        return None

    def candidate_hand(
        self,
        provider: StrategyProvider,
        node: Node,
        spot: Spot,
        hand: str,
        legal_actions: Sequence[str],
        rejections: set[str] | None,
        require_gradeable: bool,
    ) -> Question | None:
        reading = read_strategy(provider, node, hand)
        if reading.diagnostic:
            self._range_diagnostic = reading.diagnostic
        results = reading.results
        if self.asks(results, hand, legal_actions) and (not require_gradeable or self.gradable(results, legal_actions)):
            return self.question_for(provider, spot, hand, results, legal_actions)
        if rejections is not None:
            self.note_candidate_rejection(rejections, hand, results, legal_actions, reading.diagnostic)
        return None

    def note_candidate_rejection(
        self,
        rejections: set[str],
        hand: str,
        results: tuple[StrategyResult, ...],
        legal_actions: Sequence[str],
        diagnostic: str | None,
    ) -> None:
        """Record why a hand passing the hand filter cannot be practiced."""
        if not self.filter.allows_hand(hand):
            return
        if diagnostic:
            rejections.add("strategy unavailable")
        elif not results:
            rejections.add("no strategy rows")
        elif not self.gradable(results, legal_actions):
            rejections.add("economic grading unavailable")
        else:
            rejections.add("strategy filter")

    def asks(self, results: tuple[StrategyResult, ...], hand: str, legal_actions: Sequence[str] = ()) -> bool:
        """Whether this hand can be practiced under the current mode and filters."""
        return (
            (self.gradable(results, legal_actions) or self.frequency_practice_allowed(results, legal_actions))
            and self.filter.allows_strategy(results)
            and self.filter.allows_hand(hand)
        )

    def frequency_practice_allowed(self, results: Sequence[StrategyResult], legal_actions: Sequence[str]) -> bool:
        """Allow ungraded inspection of complete legacy mixes in ordinary practice only."""
        return (
            self.pinned_spot is None
            and not self.session_spots
            and not self.source
            and self.study_progress is None
            and bool(results)
            and all(result.economic_refusal == "source_completion_unverified" for result in results)
            and not distribution_issue(results, legal_actions)
        )

    def question_for(
        self,
        provider: StrategyProvider,
        spot: Spot,
        hand: str,
        results: tuple[StrategyResult, ...],
        legal_actions: Sequence[str] = (),
    ) -> Question:
        """A question, with the table the line of play left."""
        # The provider fills the line in through the hero -- the folds that had to happen
        # to reach them, and the sizings this tree actually holds. That is the same
        # resolution the node was read by, so the table drawn and the strategy graded
        # cannot disagree about what happened before the hero acts.
        node = provider.resolve(node_for(spot.hero, spot.line))
        sequence: ActionSequence = [] if node is None else [(seat, action) for seat, action in node.path]
        state = table_state(
            self.seats,
            sequence,
            spot.hero,
            self.sizings,
            stack=self.stack,
            game=self.game,
            ante=self.ante,
        )
        self.question_provider = (
            provider if isinstance(getattr(provider, "generation", None), PinnedGeneration) else None
        )
        return Question(spot, hand, results, state, node, tuple(legal_actions))

    #: The trainer's own reading of "this node can be graded", which the node explorer
    #: gates its Train button on. Kept as an attribute of the panel as well because a
    #: spot is passed over here like one that answered nothing.
    def gradable(self, results: Sequence[StrategyResult], legal_actions: Sequence[str] | None = None) -> bool:
        """Whether the answer is priceable in this simulation's declared EV unit."""
        return gradable(results, self.chips_per_bb, legal_actions)

    def offer_spots(self, seats: list[str]) -> None:
        """Fill the chooser with the situations a table of these seats has.

        Rebuilt when the seats change or when a filter narrows what is offered, so
        choosing a situation survives dealing the next hand -- which is the point of
        choosing one -- while a situation the filter just excluded does not.

        A pinned node is one of the entries, wherever it came from: the explorer drills
        decisions the catalogue has no family for (a squeeze off a limp is not one), and a
        pin the chooser does not show is a pin the user cannot leave -- picking the entry
        it already displays emits nothing at all.
        """
        labels = [ANY_SPOT] + [spot.label for spot in self.menu_spots(seats)]
        labels.extend(label for label in self.extra_spots if label not in labels)
        pinned = None if self.pinned_spot is None else self.pinned_spot.label
        chosen = pinned if pinned is not None else self.spot_choice.currentText()
        shown = [self.spot_choice.itemText(index) for index in range(self.spot_choice.count())]
        if labels == shown and chosen == self.spot_choice.currentText():
            return
        self._filling_choice = True
        try:
            self.spot_choice.clear()
            self.spot_choice.addItems(labels)
            if chosen in labels:
                self.spot_choice.setCurrentText(chosen)
        finally:
            self._filling_choice = False

    def menu_spots(self, seats: list[str]) -> list[Spot]:
        """The situations the chooser offers: what the filters leave.

        The exact line of a pinned node is lifted here, deliberately. A pinned node is one
        situation among the others, not a restriction on choosing between them: left in the
        filter, the menu would hold that node alone and there would be no way back to the
        catalogue.
        """
        return filtered_spots(seats, replace(self.filter, exact_line=()))

    def chosen_spots(self, seats: list[str]) -> list[Spot]:
        """The catalogue the filters leave, or the one situation asked for."""
        catalogue = filtered_spots(seats, self.filter)
        chosen = self.spot_choice.currentText()
        if chosen == ANY_SPOT:
            return catalogue
        if chosen in self.extra_spots:
            return [self.extra_spots[chosen]]
        return [spot for spot in catalogue if spot.label == chosen] or catalogue

    def nothing_to_ask(self) -> str:
        """Why no question came back, in the terms the player chose."""
        if self.sampling == "observed-errors":
            return self.observed_empty_reason or "No gradeable preflop node matches the observed errors."
        if self.filter.active():
            return f"Nothing matches {self.filter.describe()}; widen the filters or pick another tree."
        chosen = self.spot_choice.currentText()
        if chosen != ANY_SPOT:
            return f"{chosen} has no ranges in this tree."
        return "No situation in this tree answered; try another tree."

    def show_answers(self, question: Question) -> None:
        """One button per action the node offers, and no others."""
        for action in question.actions():
            button = QPushButton(short_action_label(action))
            button.setMinimumHeight(44)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setStyleSheet(theme.position_button_qss(font_size=15))
            button.clicked.connect(self.answer_handler(action))
            self.answers.addWidget(button)
            self.buttons.append(button)
        target = self.target_frequencies(question)
        self.frequency_button.setEnabled(
            self.gradable(question.results, question.legal_actions) and len(question.results) > 1 and target is not None
        )
        if not self.gradable(question.results, question.legal_actions):
            self.frequency_button.setToolTip("Legacy frequency inspection is ungraded and is not recorded.")
        elif target is None:
            self.frequency_button.setToolTip(
                "Frequency scoring is unavailable because the strategy frequencies are incomplete or invalid."
            )

    def answer_handler(self, action: str) -> Callable[[], None]:
        def handler() -> None:
            self.answer(action)

        return handler

    # ------------------------------------------------------------------
    # Answering
    # ------------------------------------------------------------------

    def note_provider_identity(self, provider: StrategyProvider) -> None:
        """Record a legacy source revision without claiming a verified publication."""
        identity = getattr(provider, "review_identity", None)
        if isinstance(identity, str) and identity:
            self.strategy_revision = str(identity)
            self.identity_status = "unverified"

    def note_simulation(self, tree: dict[str, Any]) -> None:
        """Remember what the hands being drilled come from, for the history to file them under.

        Two names, because they answer two questions: the folder spells out what was read,
        and the configuration key survives the folder moving elsewhere.
        """
        self.simulation = str(tree.get("folder") or tree.get("name") or "")
        self.simulation_id = str(tree.get("table_key") or self.simulation)
        revision = tree.get("strategy_revision") or tree.get("policy_id")
        economic_context = tree.get("economic_context_id") or tree.get("context_id")
        self.strategy_revision = str(revision) if revision else None
        self.economic_context_id = str(economic_context) if economic_context else None
        self.identity_status = "verified" if verified_publication_identity(tree) else "unverified"

    def remember(self, question: Question, verdict: Verdict) -> None:
        """Write an answer down, when the application has a history to write it in.

        A failed write is logged and nothing more: the answer was graded before this was
        attempted, and an unwritable history must not turn a graded hand into a crashed
        one. Every field here is what the grader saw, so a report months later needs no
        strategy payload kept beside it to say what the loss was.
        """
        if self.history is None:
            return
        evs = {result.action: result.ev for result in question.results}
        targets = self.target_frequencies(question)
        # The line the node was *read* by, not the spot's implicit one: a decision reached
        # from the catalogue and the same decision reached from the Explorer have to be
        # one row of a report, and the explicit line is the identity they share.
        node = question.node
        hero = question.spot.hero if node is None else node.hero
        line = list(question.spot.line) if node is None else [(seat, action) for seat, action in node.path]
        try:
            self.history.record(
                TrainingAnswer(
                    hero=hero,
                    line=line,
                    hand=question.hand,
                    chosen=verdict.chosen,
                    best=verdict.best,
                    ev_loss=verdict.loss,
                    verdict=verdict.label,
                    simulation=self.simulation,
                    simulation_id=self.simulation_id,
                    chosen_ev=evs.get(verdict.chosen),
                    best_ev=evs.get(verdict.best),
                    pot=question.table.pot if question.table else None,
                    game=self.game,
                    chips_per_bb=self.chips_per_bb,
                    source=self.question_source,
                    stack_bb=self.stack,
                    table_size=len(self.seats),
                    ante_bb=self.ante,
                    exercise_mode=self.question_exercise_mode,
                    strategy_revision=self.strategy_revision,
                    economic_context_id=self.economic_context_id,
                    source_decision_id=self.question_source_decision_id,
                    identity_status=self.identity_status,
                    hand_feature_taxonomy=self.question_hand_feature_taxonomy,
                    frequency_estimate=self.frequency_estimate if targets else None,
                    target_frequencies=targets or {},
                )
            )
        except (sqlite3.Error, ValueError) as error:
            logger.warning("Could not remember the answer: %s", error)

    def show_history(self) -> None:
        """Open the review of what has been answered, if there is a history to review."""
        if self.history is None:
            self.verdict_label.setText("No training history is being kept.")
            return
        HistoryDialog(self.history, self).exec()

    def answer(self, action: str) -> None:
        """Grade the answer, show the whole strategy, and add it to the tally."""
        question = self.question
        if question is None:  # pragma: no cover - the buttons only exist with a question
            return
        provider = getattr(self, "question_provider", None)
        if provider is not None and isinstance(getattr(provider, "generation", None), PinnedGeneration):
            if question.node is None:
                reason = "The published question has no resolved node."
            else:
                reading = read_strategy(provider, question.node, question.hand)
                reason = reading.diagnostic or (
                    "The published strategy changed after this question was dealt."
                    if reading.results != question.results
                    else ""
                )
            if reason:
                if self.study_progress is not None:
                    self.pause_study(reason)
                self.question = None
                self.question_provider = None
                self.clear_answer()
                self.spot_label.setText(f"Strategy unavailable: {reason}")
                self.table.show_state(None)
                return
        if self.study_progress is not None and self.study_generation is not None:
            try:
                self.study_generation.check_available()
            except GenerationError as error:
                self.pause_study(str(error))
                self.question = None
                self.clear_answer()
                self.spot_label.setText(str(error))
                self.table.show_state(None)
                return
        if not self.gradable(question.results, question.legal_actions):
            if not self.frequency_practice_allowed(question.results, question.legal_actions):
                return
            if action not in question.actions():
                return
            for button in self.buttons:
                button.setEnabled(False)
            self.reveal(question, chosen=action)
            self.verdict_label.setText("Frequency inspection only · no EV grade or history recorded.")
            self.next_button.setText("Next hand")
            return
        blind_assessment = (
            self.study_question_phase in ("baseline", "assessment") and self.question_study_item_id is not None
        )

        verdict = grade(
            question.results,
            action,
            self.chips_per_bb,
            legal_actions=question.legal_actions,
        )
        # The real pot, now that the line of play can be costed. It used to be guessed
        # from how many actions preceded, which made "EV lost / pot" a ratio of a real
        # number to an invented one.
        target_frequencies = self.target_frequencies(question)
        if not blind_assessment:
            self.session.record(verdict, question.table.pot if question.table else None)
            if target_frequencies:
                self.session.record_mix(self.mix_context_key(question), target_frequencies, action)
            if self.frequency_estimate is not None and target_frequencies:
                self.session.record_frequency(self.frequency_estimate, target_frequencies)
        comparison = ""
        study_item_id = self.question_study_item_id
        if (
            study_item_id is not None
            and study_item_id == self.study_item_id(question)
            and self.study_progress is not None
            and self.study_key is not None
            and self.history is not None
        ):
            answered_at = datetime.now(timezone.utc)
            brier = (
                brier_loss(self.frequency_estimate, target_frequencies)
                if self.frequency_estimate is not None and target_frequencies
                else None
            )
            if self.study_question_phase == "baseline":
                self.study_progress.record_baseline(
                    study_item_id, verdict.loss, frequency_brier=brier, answered_at=answered_at
                )
            elif self.study_question_phase == "assessment":
                self.study_progress.record_assessment(
                    study_item_id, verdict.loss, frequency_brier=brier, answered_at=answered_at
                )
            else:
                self.study_progress.record(
                    verdict.loss,
                    frequency_brier=brier,
                    item_id=study_item_id,
                    chosen_action=action if target_frequencies else None,
                    target_frequencies=target_frequencies or None,
                    answered_at=answered_at,
                )
            if self.question_presentation_id is not None:
                presentation = self.study_progress.presentation(self.question_presentation_id)
                phase = self.study_presentation_phase()
                if presentation.item_id == study_item_id and presentation.phase == phase:
                    presentation.answer(action, self.frequency_estimate if target_frequencies else None, answered_at)
            self.history.save_study(f"{self.study_key}:{self.study_progress.policy}", self.study_progress)
            self.study_status_label.setText(
                f"{self.study_progress.policy.title()} arm · "
                f"training {self.study_progress.completed}/{self.study_progress.assignment.budget} · "
                f"delayed assessment {len(self.study_progress.assessment_results)}/"
                f"{len(self.study_progress.assignment.holdout_ids)}"
            )
            comparison = self.study_comparison_summary(self.study_key)
            if comparison:
                self.study_status_label.setText(comparison)
        if blind_assessment:
            for button in self.buttons:
                button.setEnabled(False)
            self.verdict_label.setText("Blind response recorded; feedback is withheld.")
            self.next_button.setText("Next hand")
            return
        self.remember(question, verdict)

        for button in self.buttons:
            button.setEnabled(False)
        self.reveal(question, chosen=action)
        if (
            self.study_progress is not None
            and self.study_key is not None
            and self.history is not None
            and self.question_presentation_id is not None
            and self.study_question_phase == "training"
        ):
            presentation = self.study_progress.presentation(self.question_presentation_id)
            if presentation.phase == "training" and presentation.answered_at is not None:
                presentation.feedback(datetime.now(timezone.utc))
                self.history.save_study(f"{self.study_key}:{self.study_progress.policy}", self.study_progress)
        # Nothing given up is worth saying as nothing, not as a signed zero.
        cost = "" if verdict.loss < 0.005 else f"   -{verdict.loss:.2f} bb"
        self.verdict_label.setText(f"{verdict.label}{cost}")
        self.verdict_label.setStyleSheet(f"color: {theme.ev_color(-verdict.loss)};")
        self.next_button.setText("Next hand")
        self.update_stats()

    def reveal(self, question: Question, chosen: str) -> None:
        """Show what the solver does with this hand, marking what was answered."""
        show_ev = self.gradable(question.results, question.legal_actions)
        for result in question.results:
            tile = ActionTile(self)
            tile.set_action(
                result.action,
                f"{result.frequency * 100:.0f}",
                f"{result.ev / self.chips_per_bb:.2f}" if show_ev and result.ev is not None else None,
                selected=result.action == chosen,
            )
            tile.setMaximumHeight(TILE_HEIGHT)
            tile.apply_fonts(TILE_HEIGHT, 120)
            self.strategy.addWidget(tile)
            self.tiles.append(tile)

    def update_stats(self) -> None:
        """Refresh the running tally."""
        self.stat_labels["Hands"].setText(str(self.session.hands))
        self.stat_labels["Accuracy"].setText(f"{self.session.accuracy * 100:.0f}%")
        self.stat_labels["EV lost (bb)"].setText(f"{self.session.ev_loss:.2f}")
        self.stat_labels["EV lost / pot"].setText(f"{self.session.average_pot_loss * 100:.1f}%")
        brier_snapshot = self.history.frequency_brier() if self.history is not None else None
        brier = brier_snapshot.mean_loss if brier_snapshot is not None else self.session.average_frequency_brier
        brier_count = brier_snapshot.scored_answers if brier_snapshot is not None else self.session.frequency_estimates
        self.stat_labels["Frequency Brier"].setText("—" if brier is None else f"{brier:.3f} ({brier_count})")
        mix_snapshot = self.history.mix_fidelity() if self.history is not None else None
        mix_tv = (
            mix_snapshot.mean_total_variation if mix_snapshot is not None else self.session.average_mix_total_variation
        )
        mix_contexts = mix_snapshot.contexts if mix_snapshot is not None else self.session.repeated_mix_contexts
        self.stat_labels["Mix TV"].setText("—" if mix_tv is None else f"{mix_tv:.3f} ({mix_contexts})")

    def clear_answer(self) -> None:
        """Take down the previous question's buttons and strategy."""
        for widget in (*self.buttons, *self.tiles):
            widget.setParent(None)
            widget.deleteLater()
        self.buttons.clear()
        self.tiles.clear()
        self.frequency_button.setEnabled(False)
        self.frequency_estimate = None
        self.frequency_button.setText("Estimate action mix…")
        self.frequency_button.setToolTip(
            "Before revealing the solver strategy, allocate 100 percentage points across the legal actions."
        )
        self.verdict_label.setText("")

    def estimate_frequencies(self) -> None:
        """Collect a mix estimate before the strategy is revealed."""
        question = self.question
        if question is None or self.verdict_label.text() or self.target_frequencies(question) is None:
            return
        dialog = FrequencyEstimateDialog(tuple(result.action for result in question.results), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.frequency_estimate = dialog.estimate()
        self.frequency_button.setText("Edit action mix estimate…")
        self.frequency_button.setToolTip("Estimate saved; answer to score it separately from EV loss.")

    def mix_context_key(self, question: Question) -> tuple[str, ...]:
        """Keep repeated-choice comparisons inside the same hand and strategy context."""
        node = question.node
        hero = question.spot.hero if node is None else node.hero
        line = list(question.spot.line) if node is None else [(seat, move) for seat, move in node.path]
        identity = node_identity(node_for(hero, line))
        return (
            self.simulation,
            self.simulation_id,
            self.game,
            str(self.stack),
            str(len(self.seats)),
            str(self.ante),
            self.strategy_revision or "",
            self.economic_context_id or "",
            identity,
            canonical_hand_key(question.hand),
        )

    @staticmethod
    def target_frequencies(question: Question) -> dict[str, float] | None:
        """Use a target only if it is a complete probability vector over legal actions."""
        if distribution_issue(question.results, question.legal_actions or None):
            return None
        frequencies = {result.action: result.frequency for result in question.results}
        try:
            brier_loss(frequencies, frequencies)
        except ValueError:
            return None
        return frequencies
