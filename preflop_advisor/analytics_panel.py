#!/usr/bin/env python3
"""The Analytics tab: what a simulation is doing, and what the training record says.

Three sub-tabs, in the order a study session reads them: what the strategy is -- its seats,
its lines, its sizings, how mixed it is -- which of its decisions are worth drilling, and
whether the drilling has done anything. Each has the height of the tab to itself, so its
tables are read whole rather than squeezed three to a screen. Selecting a node opens it in the
Explorer, and any number of them start one training session, which is how a dashboard stops
being a report and becomes a way of studying.

The panel owns no arithmetic. The survey, the rankings and the reading of the history are in
:mod:`preflop_advisor.analytics`, which has no Qt in it; what is here is the filter bar, the
tables, and the one decision that has to be made in a widget -- which row means what.

That decision is made once, in :meth:`AnalyticsPanel.shown`, which returns the rows the table
is drawn from *and* the list a selection is read back through. Qt's own header sorting stays
off for the same reason the review screen keeps it off: it would reorder the rows underneath
that list, and the decision a user selected for drilling would no longer be the one they read.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QFont, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .analytics import (
    DEFAULT_BUDGET,
    PERFORMANCE_GROUPINGS,
    RANKINGS,
    NodeFilter,
    NodeReading,
    Performance,
    Survey,
    filter_options,
    performance,
    rank,
    select,
)
from .background_jobs import OpportunityImportJob, StrategyAnalysisImportJob, StrategySurveyJob
from .hand_convert_helper import looks_like_cards
from .hand_features import HAND_FEATURES_TAXONOMY, PLO4_FILTERS, hand_features_status
from .hand_review import NodeMatcher
from .history import HistoryFilter, TrainingHistory
from .native_pilot import native_pilot_evidence
from .node_explorer import NodeExplorer
from .observed_opportunities import OpportunityReport, load_opportunities
from .paired_reach_dialog import PairedReachDialog
from .poker_eval_analysis import AnalysisInspection, AnalysisRow, WeightedAnalysisSummary
from .poker_eval_replay import ReplayInputs
from .preflop_ev_diagnostics import PreflopEVDiagnostics
from .preflop_ev_dialog import PreflopEVDialog
from .reach_report_dialog import ReachReportDialog
from .reference_export_dialog import ReferenceExportDialog
from .sampler import VIABLE_GAP_BB, TrackRecord
from .strategy_generation import PinnedGeneration, verified_publication_identity
from .trainer import Spot

logger = logging.getLogger(__name__)

#: What the tab says before a tree has been studied.
EMPTY_STATE = "Pick a tree in the Advisor tab to study it."
#: The three sub-tabs, in the order a study session reads them.
OVERVIEW_TAB = "Strategy overview"
ANALYSIS_TAB = "Node analysis"
TRAINING_TAB = "Training performance"
#: The node list, in the order a study session reads it: what the decision is, what the
#: solver does there, and -- last -- what it has already cost.
COLUMNS = (
    "Line",
    "Seat",
    "Line family",
    "Hands",
    "Actions",
    "Gap (bb)",
    "Mix (nats)",
    "Asked",
    "Cost (bb)",
)
#: How many nodes the list shows at once. A survey is bounded; a reading list longer than
#: this is a table nobody scrolls, and the filters are how a specific decision is found.
LIST_LIMIT = 200
BACKGROUND_OPPORTUNITY_BYTES = 24_000
#: What "any" is called in the two filters whose values come from the survey.
ANY_SEAT = "Any position"
ANY_FAMILY = "Any line"
ANY_SIMULATION = "Every simulation"


def combo(entries: Sequence[tuple[object, str]], width: int = 150) -> QComboBox:
    """A chooser whose entries carry a value, with the first one selected."""
    widget = QComboBox()
    for value, label in entries:
        widget.addItem(label, value)
    widget.setMinimumWidth(width)
    return widget


def value_of(widget: QComboBox) -> Any:
    """The value behind a chooser's selected entry."""
    return widget.currentData()


def _percent(value: float | None) -> str:
    """Format a measured rate, or show no rate when its denominator is zero."""
    return "—" if value is None else f"{value:.1%}"


class AnalyticsPanel(QWidget):
    """The selected simulation's strategy, its study list, and the training record."""

    #: The decisions to drill, by their nodes, and where they came from -- the trainer's two
    #: ways of being asked, as the Explorer and the review screen ask it.
    trainRequested = Signal(list, str)
    trainPublicationRequested = Signal(list, str)
    #: One decision to show in the Explorer, so the dashboard can hand off what it found.
    openRequested = Signal(object)
    openPublicationRequested = Signal(object, object)

    def __init__(
        self,
        tree_source: Callable[[], dict[str, Any] | None],
        tree_reader_configs: Any,
        history: TrainingHistory | None = None,
        parent: QWidget | None = None,
        matcher_source: Callable[[], Callable[[], NodeMatcher]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.tree_source = tree_source
        self.tree_reader_configs = tree_reader_configs
        #: The training history, or ``None`` when there is none. Read through the panel's own
        #: section rather than written to: nothing here answers anything.
        self.history = history
        self.matcher_source = matcher_source
        self.opportunity_report: OpportunityReport | None = None
        self._opportunity_request_id = 0
        self._opportunity_job: OpportunityImportJob | None = None
        self._opportunity_jobs: list[OpportunityImportJob] = []
        self._opportunity_progress: QProgressDialog | None = None
        self._analysis_request_id = 0
        self._analysis_job: StrategyAnalysisImportJob | None = None
        self._analysis_jobs: list[StrategyAnalysisImportJob] = []
        self._analysis_progress: QProgressDialog | None = None
        self._analysis_dialog: QDialog | None = None
        self.explorer: NodeExplorer | None = None
        self.survey: Survey | None = None
        self._survey_tree: dict[str, Any] | None = None
        self._pending_survey_tree: dict[str, Any] | None = None
        self._history_context_filters: HistoryFilter | None = None
        #: Which simulation the survey is of, so opening the tab again does not re-read a
        #: tree that has not changed underneath it.
        self._surveyed: str | None = None
        self._survey_request_id = 0
        self._survey_job: StrategySurveyJob | None = None
        self._survey_jobs: list[StrategySurveyJob] = []
        self._survey_progress: QProgressDialog | None = None
        self._survey_folder: str | None = None
        #: The training record as it was last read, kept so switching the breakdown grouping
        #: re-ranks what has already been read rather than querying the history again.
        self.training_record: Performance = Performance()
        #: True while the filter bar is being refilled from a fresh survey, so its own
        #: repopulation does not look like the user changing a filter.
        self._filling = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        heading = QHBoxLayout()
        self.heading = QLabel(EMPTY_STATE)
        self.heading.setFont(QFont(theme.FONT_FAMILY, 14, QFont.Weight.Bold))
        self.heading.setWordWrap(True)
        heading.addWidget(self.heading, stretch=1)
        self.survey_button = QPushButton("Survey again")
        self.survey_button.setToolTip(
            "Read the selected simulation's tree again. The walk is bounded -- it reads the head\n"
            "of the tree, not all of it -- so a large tree stays a keystroke rather than a wait."
        )
        self.survey_button.clicked.connect(self.survey_tree)
        heading.addWidget(self.survey_button)
        self.opportunities_button = QPushButton("Import observed opportunities…")
        self.opportunities_button.setToolTip(
            "Verify an FPDB opportunities export and compare only its observed decisions with configured simulations."
        )
        self.opportunities_button.clicked.connect(self.choose_opportunities)
        self.opportunities_button.setEnabled(matcher_source is not None)
        heading.addWidget(self.opportunities_button)
        self.strategy_analysis_button = QPushButton("Inspect poker-eval analysis…")
        self.strategy_analysis_button.setToolTip(
            "Read a versioned analysis JSONL file for one context. Probabilities and EVs stay diagnostic; no grade is issued."
        )
        self.strategy_analysis_button.clicked.connect(self.choose_strategy_analysis)
        heading.addWidget(self.strategy_analysis_button)
        self.reach_button = QPushButton("Inspect runouts…")
        self.reach_button.setToolTip(
            "Inspect a read-only poker-eval reach report with its coverage and source context."
        )
        self.reach_button.clicked.connect(self.inspect_reach)
        heading.addWidget(self.reach_button)
        self.paired_reach_button = QPushButton("Inspect paired runouts…")
        self.paired_reach_button.setToolTip("Compare reported baseline and scenario river exposure, read only.")
        self.paired_reach_button.clicked.connect(self.inspect_paired_reach)
        heading.addWidget(self.paired_reach_button)
        layout.addLayout(heading)

        self.sections = QTabWidget()
        self.sections.setDocumentMode(True)
        for title, section in (
            (OVERVIEW_TAB, self.overview_section()),
            (ANALYSIS_TAB, self.analysis_section()),
            (TRAINING_TAB, self.training_section()),
        ):
            self.sections.addTab(scrolled(section), title)
        layout.addWidget(self.sections, stretch=1)

    def inspect_reach(self) -> None:
        ReachReportDialog(self).exec()

    def inspect_paired_reach(self) -> None:
        PairedReachDialog(self).exec()

    def choose_opportunities(self) -> None:
        """Load a verified FPDB export and show only its contributing decisions."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Import FPDB opportunities", "", "FPDB opportunities (opportunities.json);;JSON files (*.json)"
        )
        if not path or self.matcher_source is None:
            return
        try:
            is_large = Path(path).stat().st_size >= BACKGROUND_OPPORTUNITY_BYTES
        except OSError:
            is_large = True
        matcher_builder = self.matcher_source()
        if is_large:
            self.start_opportunity_import(path, matcher_builder)
            return
        try:
            report = load_opportunities(path, matcher_builder())
        except (OSError, TypeError, ValueError) as error:
            QMessageBox.warning(self, "Import failed", str(error))
            return
        self.opportunity_report = report
        self.show_opportunities(report)

    def start_opportunity_import(self, path: str, matcher_builder: Callable[[], NodeMatcher]) -> None:
        """Verify and compare a large export in a cancellable worker."""
        self._opportunity_request_id += 1
        request_id = self._opportunity_request_id
        self._opportunity_progress = QProgressDialog("Verifying and matching opportunities…", "Cancel", 0, 0, self)
        self._opportunity_progress.setWindowTitle("Import observed opportunities")
        self._opportunity_progress.setWindowModality(Qt.WindowModality.NonModal)
        self._opportunity_progress.canceled.connect(self.cancel_opportunity_import)
        job = OpportunityImportJob(request_id, path, matcher_builder)
        job.progress.connect(self.update_opportunity_progress)
        job.completed.connect(self.finish_opportunity_import)
        job.failed.connect(self.fail_opportunity_import)
        job.cancelled.connect(self.finish_cancelled_opportunity_import)
        self._opportunity_job = job
        self._opportunity_jobs.append(job)
        job.finished.connect(
            lambda job=job: self._opportunity_jobs.remove(job) if job in self._opportunity_jobs else None
        )
        self.opportunities_button.setEnabled(False)
        self._opportunity_progress.show()
        job.start()

    def update_opportunity_progress(self, done: int, total: int) -> None:
        """Show periodic verification and matching progress without blocking Qt."""
        if self._opportunity_progress is None:
            return
        if self._opportunity_progress.maximum() != total:
            self._opportunity_progress.setRange(0, total)
        self._opportunity_progress.setValue(done)

    def cancel_opportunity_import(self) -> None:
        """Request cancellation at the next bounded decision batch."""
        if self._opportunity_job is not None and self._opportunity_job.isRunning():
            self._opportunity_job.requestInterruption()

    def finish_opportunity_import(self, request_id: int, report: OpportunityReport) -> None:
        """Display results only for the current import request."""
        if request_id != self._opportunity_request_id:
            return
        self._close_opportunity_progress()
        self.opportunities_button.setEnabled(self.matcher_source is not None)
        self.opportunity_report = report
        self.show_opportunities(report)

    def fail_opportunity_import(self, request_id: int, message: str) -> None:
        """Report a worker failure while leaving Analytics responsive."""
        if request_id != self._opportunity_request_id:
            return
        self._close_opportunity_progress()
        self.opportunities_button.setEnabled(self.matcher_source is not None)
        QMessageBox.warning(self, "Import failed", message)

    def finish_cancelled_opportunity_import(self, request_id: int) -> None:
        """Close the progress surface after cancellation without publishing partial data."""
        if request_id != self._opportunity_request_id:
            return
        self._close_opportunity_progress()
        self.opportunities_button.setEnabled(self.matcher_source is not None)

    def _close_opportunity_progress(self) -> None:
        if self._opportunity_progress is not None:
            self._opportunity_progress.close()
            self._opportunity_progress = None

    def choose_strategy_analysis(self) -> None:
        """Select a versioned poker-eval analysis stream for diagnostic inspection."""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Inspect poker-eval strategy analysis",
            "",
            "Strategy analysis JSONL (*.jsonl);;All files (*)",
        )
        if path:
            self.start_strategy_analysis_import(path)

    def start_strategy_analysis_import(
        self, path: str, *, inspection: AnalysisInspection | None = None, replay_inputs: ReplayInputs | None = None
    ) -> None:
        """Validate and summarize the bounded artifact in a cancellable worker."""
        self._analysis_request_id += 1
        request_id = self._analysis_request_id
        self._analysis_progress = QProgressDialog("Reading strategy analysis…", "Cancel", 0, 0, self)
        self._analysis_progress.setWindowTitle("Inspect poker-eval analysis")
        self._analysis_progress.setWindowModality(Qt.WindowModality.NonModal)
        self._analysis_progress.setAutoClose(False)
        self._analysis_progress.setAutoReset(False)
        self._analysis_progress.canceled.connect(self.cancel_strategy_analysis_import)
        job = StrategyAnalysisImportJob(request_id, path, inspection=inspection, replay_inputs=replay_inputs)
        job.stage.connect(self.update_strategy_analysis_stage)
        job.completed.connect(self.finish_strategy_analysis_import)
        job.preflop_completed.connect(self.finish_preflop_ev_import)
        job.failed.connect(self.fail_strategy_analysis_import)
        job.cancelled.connect(self.finish_cancelled_strategy_analysis_import)
        self._analysis_job = job
        self._analysis_jobs.append(job)
        job.finished.connect(lambda job=job: self._analysis_jobs.remove(job) if job in self._analysis_jobs else None)
        self.strategy_analysis_button.setEnabled(False)
        self._analysis_progress.show()
        job.start()

    def finish_preflop_ev_import(self, request_id: int, report: PreflopEVDiagnostics) -> None:
        """Display an incomplete-context EV export without enabling grading."""
        if request_id != self._analysis_request_id:
            return
        self._close_strategy_analysis_progress()
        self.strategy_analysis_button.setEnabled(True)
        dialog = PreflopEVDialog(report, self)
        self._analysis_dialog = dialog
        dialog.finished.connect(self._clear_strategy_analysis_dialog)
        dialog.open()

    def update_strategy_analysis_stage(self, request_id: int, stage: str) -> None:
        """Keep the active import's current bounded phase visible."""
        if request_id == self._analysis_request_id and self._analysis_progress is not None:
            self._analysis_progress.setLabelText(stage)

    def cancel_strategy_analysis_import(self) -> None:
        """Request cancellation at the next row boundary."""
        if self._analysis_job is not None and self._analysis_job.isRunning():
            self._analysis_job.requestInterruption()

    def finish_strategy_analysis_import(
        self,
        request_id: int,
        inspection: AnalysisInspection,
        summary: WeightedAnalysisSummary,
        preview: tuple[AnalysisRow, ...],
    ) -> None:
        """Show results only for the current import request."""
        if request_id != self._analysis_request_id:
            return
        self._close_strategy_analysis_progress()
        self.strategy_analysis_button.setEnabled(True)
        eligibility = inspection.producer_eligibility
        if eligibility is not None and not eligibility.display:
            reasons = ", ".join(eligibility.refusal_reasons) or "the producer did not provide a reason"
            QMessageBox.information(
                self,
                "Analysis is not display-eligible",
                f"Poker-eval marked this context as not eligible for display: {reasons}.",
            )
            return
        if self._analysis_dialog is not None:
            self._analysis_dialog.close()
        self.show_strategy_analysis(inspection, summary, preview)

    def fail_strategy_analysis_import(self, request_id: int, message: str) -> None:
        """Report an invalid artifact without changing the active strategy or training record."""
        if request_id != self._analysis_request_id:
            return
        self._close_strategy_analysis_progress()
        self.strategy_analysis_button.setEnabled(True)
        QMessageBox.warning(self, "Analysis import failed", message)

    def finish_cancelled_strategy_analysis_import(self, request_id: int) -> None:
        """Close the progress surface and discard partial diagnostic data."""
        if request_id != self._analysis_request_id:
            return
        self._close_strategy_analysis_progress()
        self.strategy_analysis_button.setEnabled(True)

    def _close_strategy_analysis_progress(self) -> None:
        if self._analysis_progress is not None:
            self._analysis_progress.close()
            self._analysis_progress = None

    def show_strategy_analysis(
        self, inspection: AnalysisInspection, summary: WeightedAnalysisSummary, preview: tuple[AnalysisRow, ...]
    ) -> QDialog:
        """Display one context's rows and summaries without grading or tree navigation."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Poker-eval strategy analysis (diagnostic)")
        dialog.resize(1150, 720)
        layout = QVBoxLayout(dialog)
        metadata = QLabel("\n".join(self.strategy_analysis_metadata_lines(inspection, summary)))
        metadata.setWordWrap(True)
        layout.addWidget(metadata)
        pilot = native_pilot_evidence(inspection)
        if pilot is not None:
            evidence = QLabel(
                f"Independent synthetic PLO4 pilot · {pilot.display}. "
                f"Weighted aggregation {pilot.weighted_aggregation}. "
                f"Economic grading {pilot.economic_grading}. "
                f"Navigation {pilot.full_tree_navigation}."
            )
            evidence.setWordWrap(True)
            layout.addWidget(evidence)
        layout.addWidget(self.strategy_analysis_action_table(inspection, summary))
        row_table, row_caption = self.strategy_analysis_row_table(inspection, preview)
        layout.addWidget(row_caption)
        layout.addWidget(row_table, stretch=1)
        if summary.weighted_status == "unavailable_local_replay_required":
            verify = QPushButton("Verify exact reach with local producer…")
            verify.clicked.connect(lambda: self.choose_analysis_replay(inspection))
            layout.addWidget(verify)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        self._analysis_dialog = dialog
        dialog.finished.connect(self._clear_strategy_analysis_dialog)
        dialog.open()
        return dialog

    def choose_analysis_replay(self, inspection: AnalysisInspection) -> None:
        """Run only the executable explicitly selected by the user."""
        directory = QFileDialog.getExistingDirectory(self, "Select replay input bundle")
        if not directory:
            return
        tool, _ = QFileDialog.getOpenFileName(self, "Select trusted pe-solution-report executable")
        if not tool:
            return
        inputs = ReplayInputs.from_directory(Path(directory), Path(tool))
        self.start_strategy_analysis_import(str(inspection.path), inspection=inspection, replay_inputs=inputs)

    @staticmethod
    def strategy_analysis_metadata_lines(inspection: AnalysisInspection, summary: WeightedAnalysisSummary) -> list[str]:
        """Make context, provenance, coverage and diagnostic-only limits explicit."""
        mapping = inspection.hand_mapping
        if inspection.hand_card_count is not None:
            mapping += f" ({inspection.hand_card_count} cards)"
        ev_units = inspection.conditional_ev_units or "not supplied"
        ev_binding = inspection.conditional_ev_status or "not supplied"
        ev_digest_status = (
            "not supplied"
            if inspection.ev_source_digest_verified is None
            else "producer verified"
            if inspection.ev_source_digest_verified
            else "producer unverified"
        )
        eligibility = inspection.producer_eligibility
        if eligibility is None:
            capability_line = "Producer eligibility: not supplied; consumer view remains diagnostic-only."
        else:
            capability_line = (
                "Producer eligibility: "
                f"display={eligibility.display}, weighted aggregation={eligibility.weighted_aggregation}, "
                f"economic grading={eligibility.economic_grading}, "
                f"full-tree navigation={eligibility.full_tree_navigation}; "
                "Advisor still provides no economic grade or adjacent-tree navigation."
            )
            if eligibility.refusal_reasons:
                capability_line += f" Reasons: {', '.join(eligibility.refusal_reasons)}."
        return [
            f"Context: {inspection.decision_context_hash} · {inspection.context_identity_status}",
            f"Source: {inspection.source_sha256} · policy: {inspection.frozen_policy_hash}",
            f"Artifact: {inspection.artifact_sha256} · {inspection.row_count:,} supplied rows · mapping: {mapping}",
            (
                f"Reach: {summary.weight_kind} / {summary.weight_semantics_status}; "
                f"{summary.positive_reach_rows:,} positive and {summary.zero_reach_rows:,} zero rows; "
                f"weighted summary: {summary.weighted_status}."
            ),
            (
                f"Conditional EV: {_percent(summary.weighted_ev_coverage)} replay-verified reach-mass coverage; "
                f"{inspection.rows_with_ev:,}/{inspection.row_count:,} rows, {ev_units}; "
                f"{inspection.scoring_state}, trainer_compatible={inspection.trainer_compatible}. "
                "No economic grade or adjacent-tree navigation is available."
            ),
            (
                f"EV binding: {ev_binding} · source digest: {ev_digest_status} · "
                f"provenance: {inspection.conditional_ev_provenance_sha256 or 'not supplied'}."
            ),
            capability_line,
            (
                "Weighted results require a matching local producer replay. "
                "All aggregates describe supplied rows only and do not prove full-range or population coverage."
            ),
        ]

    @staticmethod
    def strategy_analysis_action_table(
        inspection: AnalysisInspection, summary: WeightedAnalysisSummary
    ) -> QTableWidget:
        """Compare descriptive row means with any verified supplied-row reach aggregate."""
        row_means = dict(summary.row_mean_action_probabilities)
        weighted = {} if summary.weighted_action_probabilities is None else dict(summary.weighted_action_probabilities)
        evs = {} if summary.weighted_conditional_action_evs is None else dict(summary.weighted_conditional_action_evs)
        table = QTableWidget(len(inspection.action_descriptors), 4)
        table.setHorizontalHeaderLabels(
            [
                "Action descriptor",
                "Row mean",
                "Replay-verified weighted frequency",
                "EV average over EV-covered reach (diagnostic-only)",
            ]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        for row, descriptor in enumerate(inspection.action_descriptors):
            values = (
                descriptor,
                f"{row_means[descriptor]:.2%}",
                "—" if descriptor not in weighted else f"{weighted[descriptor]:.2%}",
                "—" if descriptor not in evs or evs[descriptor] is None else f"{evs[descriptor]:.4f}",
            )
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))
        return table

    @staticmethod
    def strategy_analysis_row_table(
        inspection: AnalysisInspection, preview: tuple[AnalysisRow, ...]
    ) -> tuple[QTableWidget, QLabel]:
        """Show the worker's bounded source-row preview and label the displayed subset."""
        rows = preview
        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(
            ["Ordinal", "Hand mapping / ID", "Reach weight", "Action probabilities", "Conditional action EVs"]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        for index, row in enumerate(rows):
            probabilities = "; ".join(f"{action.descriptor} {action.probability:.2%}" for action in row.actions)
            conditional_evs = (
                "; ".join(
                    f"{action.descriptor} {action.conditional_ev:.4f}"
                    for action in row.actions
                    if action.conditional_ev is not None
                )
                or "—"
            )
            values = (
                str(row.ordinal),
                f"{row.hand_mapping}: {row.hand_id}",
                f"{row.reach_weight:.6g}",
                probabilities,
                conditional_evs,
            )
            for column, value in enumerate(values):
                display = value if len(value) <= 500 else value[:497] + "…"
                table.setItem(index, column, QTableWidgetItem(display))
        shown = len(rows)
        caption = QLabel(
            f"Showing up to {shown:,} of {inspection.row_count:,} rows. Conditional EV entries remain diagnostic-only."
        )
        return table, caption

    def _clear_strategy_analysis_dialog(self) -> None:
        self._analysis_dialog = None

    def show_opportunities(self, report: OpportunityReport) -> None:
        """Show selection coverage and the exact rows that contributed to its comparison."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Observed FPDB opportunities")
        dialog.resize(1050, 620)
        layout = QVBoxLayout(dialog)
        summary = QLabel("\n".join(self.opportunity_summary_lines(report)))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        layout.addWidget(self.opportunity_spot_table(report))
        layout.addWidget(self.opportunity_decision_table(report), stretch=1)
        if report.reference is not None:
            export = QPushButton("Export frequency references…")
            export.clicked.connect(lambda: self.export_frequency_reference(report))
            layout.addWidget(export)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def export_frequency_reference(self, report: OpportunityReport) -> None:
        """Save the captured response only after the user selects a destination."""
        if report.reference is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export frequency references", "frequency-reference.json", "JSON (*.json)"
        )
        if not path:
            return
        dialog = ReferenceExportDialog(report.reference, path, self)
        dialog.execute()
        if dialog.job.error:
            QMessageBox.warning(self, "Export failed", dialog.job.error)

    @staticmethod
    def opportunity_summary_lines(report: OpportunityReport) -> list[str]:
        """Describe selection denominators and measured comparison coverage."""
        lines = [
            (
                f"FPDB selection: {report.candidate_hands:,} candidate hands; {report.eligible_hands:,} eligible hands; "
                f"{report.eligible_decisions:,} eligible decisions; {report.exported_decisions:,} exported decisions."
            ),
            (
                f"Matched: {report.matched:,} ({_percent(report.match_rate)}). EV priced: {report.priced:,} "
                f"({_percent(report.ev_coverage)}). Errors among priced: {report.errors:,} ({_percent(report.error_rate)})."
            ),
            "Counts describe this export only; they do not estimate the population's true opportunity rate.",
        ]
        if report.unavailable or report.exclusions:
            exclusions = ", ".join(f"{name}: {count:,}" for name, count in report.exclusions) or "none"
            lines.append(f"FPDB unavailable hands: {report.unavailable:,}. Exclusions: {exclusions}.")
        return lines

    @staticmethod
    def opportunity_spot_table(report: OpportunityReport) -> QTableWidget:
        """Build the three PLO4 cash spot outcomes."""
        spots = QTableWidget(len(report.by_spot), 6)
        spots.setHorizontalHeaderLabels(["Spot", "Exported", "Matched", "Match rate", "EV priced", "Errors / priced"])
        spots.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for row, outcome in enumerate(report.by_spot):
            values = (
                outcome.spot,
                str(outcome.exported),
                str(outcome.matched),
                _percent(outcome.match_rate),
                str(outcome.priced),
                "—"
                if outcome.error_rate is None
                else f"{outcome.errors} / {outcome.priced} ({_percent(outcome.error_rate)})",
            )
            for column, value in enumerate(values):
                spots.setItem(row, column, QTableWidgetItem(value))
        return spots

    @staticmethod
    def opportunity_decision_table(report: OpportunityReport) -> QTableWidget:
        """List only exported rows that contributed to the reported comparison."""
        rows = QTableWidget(len(report.decisions), 6)
        rows.setHorizontalHeaderLabels(["Hand", "Spot", "Position", "Action", "Match", "EV loss (bb)"])
        rows.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        rows.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        for row, (entry, spot) in enumerate(zip(report.decisions, report.decision_spots)):
            values = (
                entry.decision.hand.hand_id,
                spot,
                entry.decision.hand.hero,
                entry.decision.taken.action,
                entry.status,
                "—" if entry.ev_loss_bb is None else f"{entry.ev_loss_bb:.3f}",
            )
            for column, value in enumerate(values):
                rows.setItem(row, column, QTableWidgetItem(str(value)))
        return rows

    # ------------------------------------------------------------------
    # The three sections, one sub-tab each
    # ------------------------------------------------------------------

    def overview_section(self) -> QWidget:
        """What the strategy is, before any decision of it is looked at."""
        box = QWidget()
        layout = QVBoxLayout(box)
        self.overview = QLabel("")
        self.overview.setWordWrap(True)
        layout.addWidget(self.overview)

        self.action_table = QTableWidget(0, 4)
        self.action_table.setHorizontalHeaderLabels(["Action", "Costs", "Decisions", "Taken on average"])
        self.action_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.action_table.horizontalHeader().setStretchLastSection(True)
        self.action_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        layout.addWidget(self.action_table, stretch=1)
        return box

    def analysis_section(self) -> QWidget:
        """The decisions of the survey, narrowed and ranked, and what can be started from them."""
        box = QWidget()
        layout = QVBoxLayout(box)

        layout.addLayout(self.filter_bar())

        self.problems = QLabel("")
        self.problems.setWordWrap(True)
        self.problems.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        layout.addWidget(self.problems)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        # Double-clicking a row is the same as selecting it and asking to walk it: the two
        # things a user does with a decision they have just found.
        self.table.itemDoubleClicked.connect(lambda _item: self.open_selected())
        self.table.itemSelectionChanged.connect(self.update_buttons)
        layout.addWidget(self.table, stretch=1)

        layout.addLayout(self.action_buttons())
        return box

    def filter_bar(self) -> QHBoxLayout:
        """The Node analysis filters: seat, line family, ranking, and what to keep."""
        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.seat_choice = combo(((None, ANY_SEAT),), width=130)
        self.family_choice = combo(((None, ANY_FAMILY),), width=120)
        self.ranking_choice = combo(RANKINGS, width=180)
        self.native_feature_choice = combo(
            ((None, "Any PLO4 example"), *((value, label) for value, label in PLO4_FILTERS)), width=170
        )
        self.native_feature_choice.setToolTip(
            "Filters the deterministic example holding shown for each node; it does not describe the full range."
        )
        self.native_feature_status = QLabel("PLO4 feature filters apply to the example hand only.")
        self.native_feature_status.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        self.graded_only = QCheckBox("Graded only")
        self.graded_only.setToolTip("Keep the decisions whose source publishes an EV, so they can be compared.")
        self.mixed_only = QCheckBox("Mixed only")
        self.mixed_only.setToolTip("Keep the decisions the solver really straddles over two actions or more.")
        for widget in (self.seat_choice, self.family_choice, self.ranking_choice, self.native_feature_choice):
            widget.currentIndexChanged.connect(self.refill)
            filters.addWidget(widget)
        filters.addWidget(self.native_feature_status)
        filters.addWidget(self.graded_only)
        filters.addWidget(self.mixed_only)
        filters.addWidget(QLabel("Max gap:"))
        self.gap_filter = QDoubleSpinBox()
        self.gap_filter.setRange(0.0, 100.0)
        self.gap_filter.setSingleStep(0.05)
        self.gap_filter.setDecimals(2)
        self.gap_filter.setSpecialValueText("any")
        self.gap_filter.setToolTip("Keep the decisions within this distance of the best action, in big blinds.")
        self.gap_filter.valueChanged.connect(self.refill)
        filters.addWidget(self.gap_filter)
        filters.addStretch(1)
        self.graded_only.stateChanged.connect(self.refill)
        self.mixed_only.stateChanged.connect(self.refill)
        return filters

    def action_buttons(self) -> QHBoxLayout:
        """What can be started from the selected decisions: a drill, or a walk in the Explorer."""
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.train_button = QPushButton("Train selected decisions")
        self.train_button.setEnabled(False)
        self.train_button.setToolTip("Drill the node of every selected decision, one after another.")
        self.train_button.clicked.connect(self.train_selected)
        buttons.addWidget(self.train_button)
        self.open_button = QPushButton("Open in Explorer")
        self.open_button.setEnabled(False)
        self.open_button.setToolTip("Walk the exact decision in the Node Explorer, as the tree holds it.")
        self.open_button.clicked.connect(self.open_selected)
        buttons.addWidget(self.open_button)
        return buttons

    def training_section(self) -> QWidget:
        """What the history says, and what the dashboard can therefore recommend."""
        box = QWidget()
        layout = QVBoxLayout(box)

        controls = QHBoxLayout()
        self.training_summary = QLabel("")
        self.training_summary.setWordWrap(True)
        controls.addWidget(self.training_summary, stretch=1)
        controls.addWidget(QLabel("Breakdown:"))
        self.grouping_choice = combo(PERFORMANCE_GROUPINGS, width=140)
        self.grouping_choice.currentIndexChanged.connect(self.fill_breakdown)
        controls.addWidget(self.grouping_choice)
        controls.addWidget(QLabel("Simulation:"))
        self.simulation_choice = combo(((None, ANY_SIMULATION),), width=170)
        self.simulation_choice.currentIndexChanged.connect(self.refresh_performance)
        controls.addWidget(self.simulation_choice)
        self.include_unverified = QCheckBox("Include older or unverified history")
        self.include_unverified.setToolTip("Combine history whose strategy or economic context could not be verified.")
        self.include_unverified.toggled.connect(self.refresh_history_views)
        controls.addWidget(self.include_unverified)
        layout.addLayout(controls)
        context_controls = QHBoxLayout()
        self.historical_context_label = QLabel("Historical strategy and economic context:")
        self.historical_context_choice = QComboBox()
        self.historical_context_choice.setMinimumContentsLength(24)
        self.historical_context_choice.setPlaceholderText("No verified context available")
        self.historical_context_choice.currentIndexChanged.connect(self.refresh_performance)
        self._historical_contexts: list[tuple[str, str]] = []
        self._historical_simulation: str | None = None
        context_controls.addWidget(self.historical_context_label)
        context_controls.addWidget(self.historical_context_choice, 1)
        layout.addLayout(context_controls)
        self.historical_context_label.hide()
        self.historical_context_choice.hide()

        tables = QHBoxLayout()
        self.breakdown_table = QTableWidget(0, 4)
        self.breakdown_table.setHorizontalHeaderLabels(["Where", "Hands", "EV/hand", "Exact"])
        self.breakdown_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.breakdown_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        tables.addWidget(self.breakdown_table)
        self.trend_table = QTableWidget(0, 4)
        self.trend_table.setHorizontalHeaderLabels(["Session", "Hands", "EV/hand", "Exact"])
        self.trend_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.trend_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        tables.addWidget(self.trend_table)
        layout.addLayout(tables, stretch=1)
        return box

    # ------------------------------------------------------------------
    # Reading the tree
    # ------------------------------------------------------------------

    def showEvent(self, event: QShowEvent) -> None:
        """Survey the selected tree if it has changed, and re-read the record.

        The record is cheap -- six indexed queries over the history -- so it is read every
        time the tab is opened, which is what makes a session answered a moment ago show up.
        The survey is not: it stays until the selected simulation changes, or the user asks
        for it again, because it costs a walk.

        Both halves of the record are re-read, and that is the point of doing this here: a
        session drilled from this tab and the tab reopened without changing trees answers the
        cheapest question first -- which nodes have I asked, and what have they cost -- and
        those are columns of the survey, so the survey is told what the history says now.
        """
        super().showEvent(event)
        tree = self.tree_source()
        if tree is None:
            self.clear(EMPTY_STATE)
        elif str(tree.get("folder", "")) != self._surveyed:
            self.survey_tree()
        elif self.survey is not None:
            self.survey = self.survey.with_record(TrackRecord.of(self.history, "node", self.active_context_filters()))
            self.refill()
        self.refresh_performance()

    def survey_tree(self) -> None:
        """Read the selected simulation's head, and show what it holds."""
        tree = self.tree_source()
        if tree is None:
            self.clear(EMPTY_STATE)
            self.refresh_performance()
            return
        folder = Path(str(tree.get("folder", "")))
        game = str(tree.get("game", "")).upper()
        is_plo4 = game in {"PLO", "PLO4"}
        self._native_feature_game = is_plo4
        feature_status = hand_features_status()
        self.native_feature_status.setText(
            ""
            if not is_plo4
            else (
                f"{HAND_FEATURES_TAXONOMY}; example hand only"
                if feature_status.available
                else f"Native features {feature_status.state}: {feature_status.reason}"
            )
        )
        if not folder.exists():
            self.clear(f"Simulation folder was not found: {folder}")
            self.refresh_performance()
            return
        ante = tree.get("ante", tree.get("ante_bb"))
        self._history_context_filters = HistoryFilter(
            simulation_id=str(tree.get("table_key") or tree.get("folder") or tree.get("name") or "") or None,
            game=str(tree.get("game")) if tree.get("game") else None,
            stack_bb=float(cast(float, tree.get("bb"))) if tree.get("bb") is not None else None,
            table_size=int(cast(int, tree.get("plrs"))) if tree.get("plrs") is not None else None,
            ante_bb=float(cast(float, ante)) if ante is not None else None,
            strategy_revision="",
            economic_context_id="",
            identity_status="verified",
            require_complete_identity=True,
        )
        self._survey_request_id += 1
        self._pending_survey_tree = None
        request_id = self._survey_request_id
        self._survey_folder = str(tree.get("folder", ""))
        if self._survey_progress is not None:
            self._survey_progress.close()
            self._survey_progress = None
        if self._survey_job is not None and self._survey_job.isRunning():
            self._survey_job.requestInterruption()
        self._survey_progress = QProgressDialog("Surveying strategy…", "Cancel", 0, DEFAULT_BUDGET, self)
        self._survey_progress.setWindowTitle("Strategy survey")
        self._survey_progress.setWindowModality(Qt.WindowModality.NonModal)
        self._survey_progress.canceled.connect(self.cancel_survey)
        job = StrategySurveyJob(
            request_id,
            tree,
            self.tree_reader_configs,
            None,
        )
        job.pinned.connect(self.survey_pinned)
        job.progress.connect(self.update_survey_progress)
        job.completed.connect(self.finish_survey)
        job.failed.connect(self.fail_survey)
        job.cancelled.connect(self.finish_cancelled_survey)
        self._survey_job = job
        self._survey_jobs.append(job)
        job.finished.connect(lambda job=job: self._survey_jobs.remove(job) if job in self._survey_jobs else None)
        self.survey_button.setEnabled(False)
        self._survey_progress.show()
        job.start()

    def survey_pinned(self, request_id: int, tree: dict[str, Any]) -> None:
        """Use only the publication selected by the survey worker for history."""
        if request_id != self._survey_request_id or self._history_context_filters is None:
            return
        if isinstance(tree.get("_pinned_generation"), PinnedGeneration):
            self._pending_survey_tree = tree
        if verified_publication_identity(tree):
            self._history_context_filters = replace(
                self._history_context_filters,
                strategy_revision=str(tree["strategy_revision"]),
                economic_context_id=str(tree["economic_context_id"]),
            )
            self.refresh_performance()

    def update_survey_progress(self, done: int, total: int) -> None:
        """Show periodic progress without making the walk's provider cross threads."""
        if self._survey_progress is not None:
            self._survey_progress.setRange(0, total)
            self._survey_progress.setValue(done)

    def cancel_survey(self) -> None:
        """Stop the active walk at the next node boundary."""
        if self._survey_job is not None and self._survey_job.isRunning():
            self._survey_job.requestInterruption()

    def stop_background_job(self) -> None:
        """Stop and join an active tree reader before its owning widget is destroyed."""
        for survey_job in list(self._survey_jobs):
            if survey_job.isRunning():
                survey_job.requestInterruption()
                survey_job.wait()
        for opportunity_job in list(self._opportunity_jobs):
            if opportunity_job.isRunning():
                opportunity_job.requestInterruption()
                opportunity_job.wait()
        for analysis_job in list(self._analysis_jobs):
            if analysis_job.isRunning():
                analysis_job.requestInterruption()
                analysis_job.wait()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Join the tree reader before Qt releases this panel and its worker children."""
        self.stop_background_job()
        super().closeEvent(event)

    def finish_survey(self, request_id: int, survey: Survey) -> None:
        """Commit a survey only while its simulation request remains current."""
        if request_id != self._survey_request_id:
            return
        tree = self.tree_source()
        if tree is None or str(tree.get("folder", "")) != self._survey_folder:
            self.survey_tree()
            return
        self.survey = survey.with_record(TrackRecord.of(self.history, "node", self.active_context_filters()))
        self._survey_tree = self._pending_survey_tree
        self.explorer = None  # The worker-owned provider must never be read from the GUI thread.
        self._surveyed = self._survey_folder
        self.survey_button.setEnabled(True)
        if self._survey_progress is not None:
            self._survey_progress.close()
            self._survey_progress = None
        self.fill_overview(survey)
        self.fill_filters(survey)
        self.refill()

    def fail_survey(self, request_id: int, message: str) -> None:
        """Report a failed tree read only when it belongs to the selected simulation."""
        if request_id != self._survey_request_id:
            return
        self.survey_button.setEnabled(True)
        if self._survey_progress is not None:
            self._survey_progress.close()
            self._survey_progress = None
        self.clear(message)
        self.refresh_performance()

    def finish_cancelled_survey(self, request_id: int) -> None:
        """Dismiss this canceled survey and leave the prior complete view intact."""
        if request_id != self._survey_request_id:
            return
        self.survey_button.setEnabled(True)
        if self._survey_progress is not None:
            self._survey_progress.close()
            self._survey_progress = None

    def forget(self) -> None:
        """Forget which simulation was surveyed, so the next opening reads it again.

        Called when a saved setting can have changed what that folder means -- a stack depth,
        a source kind, a column mapping -- which is exactly when a remembered survey would be
        a reading of a simulation that no longer exists.
        """
        self._surveyed = None
        self._survey_request_id += 1
        if self._survey_job is not None and self._survey_job.isRunning():
            self._survey_job.requestInterruption()
        if self._survey_progress is not None:
            self._survey_progress.close()
            self._survey_progress = None
        self.survey_button.setEnabled(True)

    def clear(self, message: str) -> None:
        """Say why there is nothing to show, and show nothing."""
        self.heading.setText(message)
        self.explorer = None
        self.survey = None
        self._survey_tree = None
        self._pending_survey_tree = None
        self._surveyed = None
        self.overview.setText("")
        self.problems.setText("")
        self.native_feature_choice.setEnabled(False)
        self.native_feature_status.setText("")
        for table in (self.action_table, self.table, self.breakdown_table, self.trend_table):
            table.setRowCount(0)
        self.update_buttons()

    # ------------------------------------------------------------------
    # The strategy overview
    # ------------------------------------------------------------------

    def fill_overview(self, survey: Survey) -> None:
        """The simulation, and what the survey of it found."""
        metadata = survey.metadata
        seats = ", ".join(f"{seat} {count}" for seat, count in survey.positions.items())
        self.heading.setText(f"{survey.title} — {metadata.infos or metadata.game}")
        lines = [
            f"Example-hand survey: {survey.coverage}"
            + ("" if survey.complete else " — the walk stopped at its budget, so this is the head of the tree"),
            "One deterministic example hand is read per decision; this is not physical-combination coverage or conditional reach.",
            f"Seats: {seats or 'none'}",
            f"Line families: {', '.join(f'{name} {count}' for name, count in survey.families.items()) or 'none'}",
            f"Source-provided hand entries across these decisions: {survey.hands}",
            f"Mixed strategies: {survey.mixed} of {survey.nodes} ({survey.mixed_density:.0%})",
        ]
        unavailable = sum(bool(reading.diagnostic) for reading in survey.readings)
        if unavailable:
            lines.append(f"Strategy integrity prevented reading {unavailable} decisions.")
        if survey.graded != survey.nodes:
            lines.append(f"EV published for {survey.graded} of {survey.nodes} decisions.")
        if survey.gaps:
            lines.append(
                f"EV gap between the best and the second best action: mean {survey.mean_gap:.3f} bb, "
                f"median {survey.median_gap:.3f} bb, and {survey.close_share:.0%} of them within "
                f"{VIABLE_GAP_BB:.2f} bb of the best action"
            )
        else:
            lines.append(
                "EV gap: not published by this source, so no decision here can be called close or "
                "comfortable. The frequencies above are the whole of what it says."
            )
        self.overview.setText("\n".join(lines))

        actions = sorted(survey.actions, key=lambda name: (-survey.actions[name], name))
        self.action_table.setRowCount(len(actions))
        for row, action in enumerate(actions):
            values = (
                action,
                survey.sizings.get(action.lower(), action),
                str(survey.actions[action]),
                f"{survey.shares.get(action, 0.0):.0%}",
            )
            for column, text in enumerate(values):
                self.action_table.setItem(row, column, QTableWidgetItem(text))

    # ------------------------------------------------------------------
    # The node list
    # ------------------------------------------------------------------

    def fill_filters(self, survey: Survey) -> None:
        """Offer the seats and the lines this survey actually holds."""
        seats, families = filter_options(survey.readings)
        concrete_examples = any(looks_like_cards(reading.example_hand or "") for reading in survey.readings)
        feature_status = hand_features_status()
        can_filter_features = self._native_feature_game and concrete_examples and feature_status.available
        self.native_feature_choice.setEnabled(can_filter_features)
        if self._native_feature_game and not concrete_examples:
            self.native_feature_status.setText("No concrete examples here; abstract suits are not inferred.")
        elif self._native_feature_game and not feature_status.available:
            self.native_feature_status.setText(f"Native features {feature_status.state}: {feature_status.reason}")
        self._filling = True
        try:
            if not can_filter_features and value_of(self.native_feature_choice) is not None:
                self.native_feature_choice.setCurrentIndex(0)
            for choice, values, any_label in (
                (self.seat_choice, seats, ANY_SEAT),
                (self.family_choice, families, ANY_FAMILY),
            ):
                chosen = value_of(choice)
                choice.clear()
                choice.addItem(any_label, None)
                for value in values:
                    choice.addItem(value, value)
                index = choice.findData(chosen)
                choice.setCurrentIndex(max(index, 0))
        finally:
            self._filling = False

    def filters(self) -> NodeFilter:
        """The filter bar, as the module reads it."""
        gap = self.gap_filter.value()
        return NodeFilter(
            hero=value_of(self.seat_choice),
            family=value_of(self.family_choice),
            graded_only=self.graded_only.isChecked(),
            mixed_only=self.mixed_only.isChecked(),
            native_feature=value_of(self.native_feature_choice),
            max_gap=gap if gap > 0 else None,
        )

    def shown(self) -> tuple[NodeReading, ...]:
        """The rows the table is drawn from, which is also what a selection is read back through.

        The one place that decides what the list is: filtered, ranked, and cut to
        :data:`LIST_LIMIT`. A row's own reading travels in its item data, so a selection can
        never resolve to a different decision than the one that was clicked.
        """
        survey = self.survey
        if survey is None:
            return ()
        kept = select(survey.readings, self.filters())
        return tuple(rank(kept, str(value_of(self.ranking_choice) or "closest"), limit=LIST_LIMIT))

    def refill(self) -> None:
        """Draw the node list again from the current filters."""
        if self._filling:
            return
        self.problems.setText("")
        readings = self.shown()
        self.table.setRowCount(len(readings))
        for row, reading in enumerate(readings):
            values = (
                reading.line,
                reading.hero,
                reading.family,
                str(reading.hands),
                str(len(reading.actions)),
                "—" if reading.gap_bb is None else f"{reading.gap_bb:.3f}",
                f"{reading.difficulty.entropy:.2f}",
                str(reading.answered),
                "—" if not reading.answered else f"{reading.cost:.3f}",
            )
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, reading)
                if column == 0:
                    item.setToolTip(f"{reading.identity}\n{reading.actions_text or 'no hand read here'}")
                self.table.setItem(row, column, item)
        surveyed = 0 if self.survey is None else self.survey.nodes
        if not readings:
            self.problems.setText(
                f"This filter leaves no decision of the {surveyed} surveyed: {self.filters().describe()}."
            )
        elif len(readings) < surveyed:
            self.problems.setText(
                f"{len(readings)} of {surveyed} surveyed decisions shown: {self.filters().describe()}"
                + (" (the list is cut at its own limit)" if len(readings) == LIST_LIMIT else "")
            )
        if self.survey is not None and not self.survey.graded:
            self.problems.setText(
                (self.problems.text() + " " if self.problems.text() else "")
                + "This source publishes no EV: gaps, and the orderings that read them, are unavailable."
            )
        self.update_buttons()

    def selected(self) -> list[NodeReading]:
        """The decisions behind the selected rows, in the order they are listed."""
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        chosen: list[NodeReading] = []
        for row in rows:
            item = self.table.item(row, 0)
            reading = None if item is None else item.data(Qt.ItemDataRole.UserRole)
            if isinstance(reading, NodeReading):
                chosen.append(reading)
        return chosen

    def update_buttons(self) -> None:
        """Offer only what a selection can actually do."""
        chosen = self.selected()
        self.train_button.setEnabled(bool(chosen))
        self.open_button.setEnabled(len(chosen) == 1)

    def train_selected(self) -> None:
        """Ask the window to drill the selected decisions, one after another."""
        spots: list[Spot] = [reading.spot for reading in self.selected()]
        if spots:
            generation = self._survey_tree.get("_pinned_generation") if self._survey_tree else None
            if isinstance(generation, PinnedGeneration):
                self.trainPublicationRequested.emit(spots, generation.identity)
            else:
                self.trainRequested.emit(spots, "")

    def open_selected(self) -> None:
        """Ask the window to walk the one selected decision."""
        chosen = self.selected()
        if len(chosen) == 1:
            if self._survey_tree is not None:
                self.openPublicationRequested.emit(chosen[0].node, self._survey_tree)
            else:
                self.openRequested.emit(chosen[0].node)

    # ------------------------------------------------------------------
    # The training record
    # ------------------------------------------------------------------

    def performance_filters(self) -> HistoryFilter:
        """Read the selected context by default; combine older rows only on request."""
        simulation = value_of(self.simulation_choice)
        if self.include_unverified.isChecked():
            return HistoryFilter(simulation=simulation)
        if self._is_current_simulation(simulation):
            return self._history_context_filters or HistoryFilter(
                identity_status="verified", strategy_revision="", require_complete_identity=True
            )
        index = self.historical_context_choice.currentIndex()
        revision, context = (
            self._historical_contexts[index] if 0 <= index < len(self._historical_contexts) else ("", "")
        )
        return HistoryFilter(
            simulation=simulation,
            strategy_revision=revision,
            economic_context_id=context,
            identity_status="verified",
            require_complete_identity=True,
        )

    def _is_current_simulation(self, simulation: str | None) -> bool:
        tree = self.tree_source()
        labels = (
            {str(value) for value in (tree.get("folder"), tree.get("name"), tree.get("table_key")) if value}
            if tree
            else set()
        )
        return simulation is None or simulation in labels

    def _refresh_historical_contexts(self, simulation: str | None) -> None:
        """Keep historical results scoped to one verified publication and economic context."""
        visible = not self.include_unverified.isChecked() and not self._is_current_simulation(simulation)
        self.historical_context_label.setVisible(visible)
        self.historical_context_choice.setVisible(visible)
        if not visible or simulation is None:
            return
        index = self.historical_context_choice.currentIndex()
        previous = (
            self._historical_contexts[index]
            if self._historical_simulation == simulation and 0 <= index < len(self._historical_contexts)
            else None
        )
        contexts = self.history.verified_contexts(simulation) if self.history is not None else []
        self._historical_contexts = contexts
        self._historical_simulation = simulation
        self._set_historical_context_choices(contexts, previous)

    def _set_historical_context_choices(
        self, contexts: list[tuple[str, str]], previous: tuple[str, str] | None
    ) -> None:
        self.historical_context_choice.blockSignals(True)
        try:
            self.historical_context_choice.clear()
            for revision, context in contexts:
                label = f"{revision[:16]} · {context.removeprefix('sha256:')[:12]}"
                self.historical_context_choice.addItem(label)
                self.historical_context_choice.setItemData(
                    self.historical_context_choice.count() - 1,
                    f"Strategy {revision}\nEconomic context {context}",
                    Qt.ItemDataRole.ToolTipRole,
                )
            index = contexts.index(previous) if previous in contexts else 0 if contexts else -1
            self.historical_context_choice.setCurrentIndex(index)
        finally:
            self.historical_context_choice.blockSignals(False)

    def active_context_filters(self) -> HistoryFilter | None:
        """Context for the current tree, unless the user opted into a combined view."""
        return None if self.include_unverified.isChecked() else self._history_context_filters

    def refresh_history_views(self) -> None:
        """Reapply the same explicit legacy choice to rankings and progress."""
        if self.survey is not None:
            self.survey = self.survey.with_record(TrackRecord.of(self.history, "node", self.active_context_filters()))
            self.refill()
        self.refresh_performance()

    def refresh_performance(self) -> None:
        """Read the history again, and offer what simulations it holds.

        Refilling the chooser emits its own signal -- clearing it, and adding entries back --
        so the guard has to be read *before* that work: without it, offering the simulations
        would call this method from inside itself, once per entry, forever.
        """
        if self._filling:
            return
        self._filling = True
        try:
            chosen = value_of(self.simulation_choice)
            self.simulation_choice.clear()
            self.simulation_choice.addItem(ANY_SIMULATION, None)
            for name in self.history.simulations() if self.history is not None else []:
                self.simulation_choice.addItem(name, name)
            index = self.simulation_choice.findData(chosen)
            self.simulation_choice.setCurrentIndex(max(index, 0))
        finally:
            self._filling = False
        self._refresh_historical_contexts(value_of(self.simulation_choice))
        self.training_record = performance(self.history, self.performance_filters())
        self.training_summary.setText(self.training_record.summary())
        self.fill_breakdown()
        fill_rows(
            self.trend_table,
            [
                (point.bucket, str(point.hands), f"{point.per_hand:.3f}", f"{point.accuracy:.0%}")
                for point in self.training_record.trend
            ],
        )

    def fill_breakdown(self) -> None:
        """Rank the leaks under the grouping that is selected."""
        fill_rows(
            self.breakdown_table,
            [
                (leak.key, str(leak.hands), f"{leak.per_hand:.3f}", f"{leak.accuracy:.0%}")
                for leak in self.training_record.worst(str(value_of(self.grouping_choice) or "position"))
            ],
        )


def scrolled(section: QWidget) -> QScrollArea:
    """A sub-tab's content in a scroll area of its own.

    A section can be taller than the room a short screen leaves, and the window's floor must
    not follow it: the scroll area keeps the panel's own minimum small -- the section scrolls
    instead of the window's minimum growing to fit it, which is what would otherwise push this
    application past the bottom of a laptop.
    """
    area = QScrollArea()
    area.setWidget(section)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    return area


def fill_rows(table: QTableWidget, rows: Sequence[tuple[str, ...]]) -> None:
    """Put rows into a read-only table, cleared first so a shorter list does not leave a tail."""
    table.setRowCount(len(rows))
    for index, values in enumerate(rows):
        for column, text in enumerate(values):
            table.setItem(index, column, QTableWidgetItem(text))
