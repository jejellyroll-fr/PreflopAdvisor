#!/usr/bin/env python3
"""The Review Hands tab: real hands, what the solver says about them, and retraining them.

The panel owns no matching of its own. Everything it shows comes from
:mod:`preflop_advisor.hand_review`, and everything it starts goes through the trainer's own
:class:`~preflop_advisor.trainer.Spot`, so the two ways of studying a node -- walking the
tree, and reviewing a hand played on it -- end in the same session.

What it adds is the one thing the module cannot have: an order. Decisions are listed worst
first, filtered and sorted in Python rather than by Qt, and a row that could not be matched
says why in its own column instead of being left blank -- "the tree holds no raise to 5bb
here for SB" is the answer, and it is the answer the user came for.

The list is built once and drawn from: :meth:`HandReviewPanel.shown` is the only place that
decides what a row means, which is why the table's own header sorting stays off. A header sort
would reorder the rows underneath that list, and the decision a user selected for drilling
would no longer be the decision they read.

Which simulation each hand was compared against is the catalog's decision
(:mod:`preflop_advisor.simulation_catalog`), and this panel shows it rather than reproducing
it: the status is a column, the detail behind it is the row's tooltip, and a simulation the
user pinned by hand is announced above the list and marked on every row it produced. Pinning
re-reads the document instead of relabelling it: another simulation means other nodes, and a
row keeping the first answer under the second name would be a lie about the number in it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QItemSelectionModel, Qt, Signal
from PySide6.QtGui import QCloseEvent, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressDialog,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .background_jobs import HandReviewJob
from .hand_convert_helper import looks_like_cards
from .hand_review import (
    MIN_LOSS_BB,
    NodeMatcher,
    Review,
    ReviewedDecision,
    ReviewedTrainingSource,
    mistakes,
    one_simulation,
    ranked_by_loss,
    session_spots,
)
from .simulation_catalog import Compatibility, Rake, SimulationCatalog, candidates_of, catalog_of
from .trainer import Spot

logger = logging.getLogger(__name__)

#: What the tab says before a document has been read.
EMPTY_STATE = "Load a hand review to compare real decisions against the solver."
#: The columns, in the order they are read: what the hand was, what was done, what the solver
#: held, and -- last, because that is the column the eye lands on -- what it cost. The
#: compatibility sits beside the loss because that is what qualifies it: a number the catalog
#: would not stand behind is a bigger thing to know about a row than which node matched it.
COLUMNS = (
    "Hand",
    "Played at",
    "Spot",
    "Hero hand",
    "Hand key",
    "Pot (bb)",
    "Action",
    "Solver mix",
    "Best",
    "EV loss (bb)",
    "Compatible",
    "Match",
    "Why",
)
#: The column the loss is in, coloured rather than merely printed.
LOSS_COLUMN = COLUMNS.index("EV loss (bb)")
#: The column a row's whole compatibility judgement is attached to as a tooltip, along with
#: the "why" column: the number and its qualification are the same story.
COMPATIBILITY_COLUMN = COLUMNS.index("Compatible")
WHY_COLUMN = COLUMNS.index("Why")
PAGE_SIZE = 500
BACKGROUND_DOCUMENT_BYTES = 24_000
#: The statuses, as the filter offers them, with what "any" means spelled out.
STATUS_FILTERS = (
    ("any", "Every decision"),
    ("exact", "Exact matches"),
    ("sized", "Matched after tolerance"),
    ("ambiguous", "Ambiguous"),
    ("no node", "No matching node"),
    ("no simulation", "No compatible simulation"),
    ("ambiguous simulation", "A simulation to choose"),
    ("unsupported", "Unsupported"),
)
#: What the override chooser offers when the catalog is left to decide.
AUTO_SIMULATION = "Automatic (recommended)"
#: How the list is ordered. Nothing here reorders the table itself; the order is applied to
#: the reviewed decisions, and the rows are drawn in it.
SORTS = (
    ("loss", "Worst EV loss first"),
    ("recent", "Most recent first"),
    ("hand", "By hand"),
)
#: What "any" is called in the filters whose values come from the document.
ANY_SEAT = "Any position"
ANY_FAMILY = "Any line"
ANY_SIMULATION = "Any simulation"
#: How many decisions a "Train my mistakes" session takes. The same small number the module
#: uses, so the button and the module cannot disagree about how much "my mistakes" is.
MISTAKE_LIMIT = 10


class HandReviewPanel(QWidget):
    """One document's decisions, worst first, and the sessions they ask for."""

    #: One decision to drill, or several in turn, the simulation they were matched against,
    #: and the reviewed hand they came from. The window drills a single spot pinned to its
    #: node and a longer list as one session of several -- the trainer's two ways of being
    #: asked, and the panel does not choose between them. The simulation is carried because
    #: the window has to move to it: a node resolved against the tree that happens to be on
    #: screen is a strategy nobody played when the decision matched another one.
    trainRequested = Signal(list, str, object)
    #: Replay the selected source decision with its original cards and pre-action context.
    replayRequested = Signal(object, str)

    def __init__(
        self,
        trees_source: Callable[[], Sequence[dict[str, Any]]],
        tree_reader_configs: Any,
        profiles_source: Callable[[], Mapping[str, Rake]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Build the tab.

        :param profiles_source: The ``[RakeProfiles]`` the user declared, if they declared
            any. Read rather than passed, because the catalog is rebuilt on every load: a
            profile added in the catalog screen is then in effect for the next document
            without this tab knowing anything happened.
        """
        super().__init__(parent)
        self.trees_source = trees_source
        self.tree_reader_configs = tree_reader_configs
        self.profiles_source = profiles_source or (dict)
        self.review: Review | None = None
        self.matcher: NodeMatcher | None = None
        self.catalog: SimulationCatalog | None = None
        #: The document last read, so pinning another simulation can review it again.
        self.path: str | None = None
        #: True while the filters are being rebuilt from a freshly read document, so their
        #: own repopulation does not look like the user changing one.
        self._filling = False
        self._load_request_id = 0
        self._review_job: HandReviewJob | None = None
        self._review_jobs: list[HandReviewJob] = []
        self._load_progress: QProgressDialog | None = None
        self._partial_review = False
        self._rendered_limit = PAGE_SIZE

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.heading = QLabel(EMPTY_STATE)
        self.heading.setFont(QFont(theme.FONT_FAMILY, 14, QFont.Weight.Bold))
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.load_button = QPushButton("Load hands...")
        self.load_button.setMinimumHeight(38)
        self.load_button.clicked.connect(self.choose_document)
        controls.addWidget(self.load_button)
        controls.addStretch(1)
        self.train_selected_button = QPushButton("Train selected spots")
        self.train_selected_button.setMinimumHeight(38)
        self.train_selected_button.setToolTip(
            "Node practice: resample a holding from each selected decision's matched node."
        )
        self.train_selected_button.clicked.connect(self.train_selected)
        controls.addWidget(self.train_selected_button)
        self.replay_selected_button = QPushButton("Replay exact decision")
        self.replay_selected_button.setMinimumHeight(38)
        self.replay_selected_button.setToolTip(
            "Replay one matched decision with its original cards and pre-action context."
        )
        self.replay_selected_button.clicked.connect(self.replay_selected)
        controls.addWidget(self.replay_selected_button)
        self.mistakes_button = QPushButton("Train my mistakes")
        self.mistakes_button.setMinimumHeight(38)
        self.mistakes_button.setToolTip(
            "Start with the largest matched EV losses this filter leaves, one decision per node.\n"
            "The hands dealt are whatever the node is compatible with, not the hand that was played."
        )
        self.mistakes_button.clicked.connect(self.train_mistakes)
        controls.addWidget(self.mistakes_button)
        layout.addLayout(controls)

        self.override_note = QLabel("")
        self.override_note.setWordWrap(True)
        self.override_note.setStyleSheet(f"color: {theme.EV_NEGATIVE};")
        self.override_note.setVisible(False)
        layout.addWidget(self.override_note)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.status_choice = combo(STATUS_FILTERS, width=170)
        self.seat_choice = combo(((None, ANY_SEAT),), width=120)
        self.family_choice = combo(((None, ANY_FAMILY),), width=120)
        self.simulation_choice = combo(((None, ANY_SIMULATION),), width=170)
        self.generation_choice = combo(((None, "Any generation"),), width=150)
        self.generation_choice.setToolTip("Filter by the recorded strategy generation or legacy source identity.")
        self.sort_choice = combo(SORTS, width=170)
        self.loss_filter = QDoubleSpinBox()
        self.loss_filter.setRange(0.0, 100.0)
        self.loss_filter.setSingleStep(0.05)
        self.loss_filter.setDecimals(2)
        self.loss_filter.setToolTip("Hide decisions that cost less than this, in big blinds.")
        for widget in (
            self.status_choice,
            self.seat_choice,
            self.family_choice,
            self.simulation_choice,
            self.generation_choice,
            self.sort_choice,
        ):
            widget.currentIndexChanged.connect(self.refill)
            filters.addWidget(widget)
        filters.addWidget(QLabel("Min loss:"))
        filters.addWidget(self.loss_filter)
        self.loss_filter.valueChanged.connect(self.refill)
        filters.addStretch(1)
        layout.addLayout(filters)
        error_filters = QHBoxLayout()
        error_filters.addWidget(QLabel("Street: Preflop"))
        self.error_choice = combo(((None, "Any error type"),), width=170)
        self.error_choice.setToolTip(
            "Filter priced practice losses by played and best action kind. Raise to raise indicates a sizing loss."
        )
        self.error_choice.currentIndexChanged.connect(self.refill)
        error_filters.addWidget(self.error_choice)
        error_filters.addStretch(1)
        layout.addLayout(error_filters)

        override_row = QHBoxLayout()
        override_row.setSpacing(6)
        self.override_choice = combo(((None, AUTO_SIMULATION),), width=260)
        self.override_choice.setToolTip(
            "Which simulation the catalog compares this document against.\n"
            "Pin one to override the choice: the warning it carries is kept, and every row it\n"
            "produced is marked as chosen by hand."
        )
        self.override_choice.currentIndexChanged.connect(self.on_override_changed)
        override_row.addWidget(QLabel("Simulation:"))
        override_row.addWidget(self.override_choice)
        override_row.addStretch(1)
        layout.addLayout(override_row)

        self.problems = QLabel("")
        self.problems.setWordWrap(True)
        self.problems.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        layout.addWidget(self.problems)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        layout.addWidget(self.table)
        self.more_button = QPushButton("Show next 500 decisions")
        self.more_button.setVisible(False)
        self.more_button.clicked.connect(self.show_next_page)
        layout.addWidget(self.more_button)

    # ------------------------------------------------------------------
    # Reading a document

    def choose_document(self) -> None:
        """Ask for a hand-review file and load it."""
        path, _ = QFileDialog.getOpenFileName(self, "Load a hand review", "", "Hand review (*.json);;All files (*)")
        if path:
            self.load(path)

    def load(self, path: str) -> None:
        """Review one document, and say what could not be read."""
        self.path = path
        self._load_request_id += 1
        request_id = self._load_request_id
        self._rendered_limit = PAGE_SIZE
        self._partial_review = False
        if self._load_progress is not None:
            self._load_progress.close()
            self._load_progress = None
        if self._review_job is not None and self._review_job.isRunning():
            self._review_job.requestInterruption()
        # Tiny documents keep the immediate feedback existing callers expect; larger files
        # move provider construction, SQLite reads and matching into a worker-owned thread.
        try:
            large_document = Path(path).stat().st_size >= BACKGROUND_DOCUMENT_BYTES
        except OSError:
            large_document = False
        if large_document:
            self.heading.setText(f"Reviewing {path}…")
            trees = list(self.trees_source() or [])
            profiles = dict(self.profiles_source())
            self._load_progress = QProgressDialog("Reading and matching hands…", "Cancel", 0, 0, self)
            self._load_progress.setWindowTitle("Review hands")
            self._load_progress.setWindowModality(Qt.WindowModality.NonModal)
            self._load_progress.canceled.connect(self.cancel_load)
            job = HandReviewJob(
                request_id,
                path,
                trees,
                self.tree_reader_configs,
                profiles,
                self.override(),
            )
            job.progress.connect(self.update_load_progress)
            job.batch.connect(self.receive_review_batch)
            job.completed.connect(self.finish_load)
            job.failed.connect(self.fail_load)
            job.cancelled.connect(self.finish_cancelled_load)
            self._review_job = job
            self._review_jobs.append(job)
            job.finished.connect(lambda job=job: self._review_jobs.remove(job) if job in self._review_jobs else None)
            self.load_button.setEnabled(False)
            self._load_progress.show()
            job.start()
            return

        self._load_document_now(path, request_id)

    def _load_document_now(self, path: str, request_id: int) -> None:
        """Load a small document on the caller thread."""
        candidates = candidates_of(self.trees_source() or [], self.tree_reader_configs)
        self.catalog = catalog_of(candidates, profiles=self.profiles_source())
        self.matcher = NodeMatcher(candidates, catalog=self.catalog, manual=self.override())
        from .hand_review import review_document

        try:
            self.review = review_document(path, self.matcher)
        except (OSError, TypeError, ValueError) as error:
            if request_id != self._load_request_id:
                return
            self.review = None
            self.heading.setText(f"{path} could not be read: {error}")
            self.problems.setText("")
            self.table.setRowCount(0)
            return
        if request_id != self._load_request_id:
            return
        self.fill_filters()
        self.refill()

    def update_load_progress(self, done: int, total: int) -> None:
        """Keep a bounded progress indicator responsive while the worker matches chunks."""
        if self._load_progress is None:
            return
        if self._load_progress.maximum() != total:
            self._load_progress.setRange(0, total)
        self._load_progress.setValue(done)

    def receive_review_batch(
        self,
        request_id: int,
        decisions: list[ReviewedDecision],
        report: Any,
        candidates: list[tuple[str, str]],
    ) -> None:
        """Display bounded results as they arrive, while final ordering remains global."""
        if request_id != self._load_request_id:
            return
        if self.review is None or self.review.path != self.path:
            self.review = Review(decisions=[], report=report, path=self.path or "")
        self.review.decisions.extend(decisions)
        self._partial_review = True
        self.fill_filters_from_review(candidates)
        self.heading.setText(f"Partial review — {self.review.summary()}\n{self.review.path}")

    def cancel_load(self) -> None:
        """Ask the active review worker to stop at the next bounded batch boundary."""
        if self._review_job is not None and self._review_job.isRunning():
            self._review_job.requestInterruption()

    def stop_background_job(self) -> None:
        """Stop and join an active reader before its owning widget is destroyed."""
        for job in list(self._review_jobs):
            if job.isRunning():
                job.requestInterruption()
                job.wait()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Join the file reader before Qt releases this panel and its worker children."""
        self.stop_background_job()
        super().closeEvent(event)

    def finish_load(self, request_id: int, review: Review, candidates: list[tuple[str, str]]) -> None:
        """Show a completed review only if it still belongs to the newest request."""
        if request_id != self._load_request_id:
            return
        self.review = review
        self._partial_review = False
        self.matcher = None
        self.catalog = None
        self.load_button.setEnabled(True)
        if self._load_progress is not None:
            self._load_progress.close()
            self._load_progress = None
        self.fill_filters_from_review(candidates)

    def fill_filters_from_review(self, candidates: list[tuple[str, str]]) -> None:
        """Fill the simulation controls for worker-built review data."""
        if self.review is None:
            return
        # Worker candidates are deliberately not handed back: their file readers belong to
        # the worker thread. The loaded review contains all data needed for display and drill.
        self._filling = True
        try:
            seats = sorted({entry.decision.hand.hero for entry in self.review.decisions})
            families = sorted({entry.decision.family for entry in self.review.decisions})
            simulations = sorted({entry.match.simulation for entry in self.review.decisions if entry.match.simulation})
            for widget, entries, any_label in (
                (self.seat_choice, seats, ANY_SEAT),
                (self.family_choice, families, ANY_FAMILY),
                (self.simulation_choice, simulations, ANY_SIMULATION),
            ):
                chosen = widget.currentData()
                widget.clear()
                widget.addItem(any_label, None)
                for name in entries:
                    widget.addItem(name, name)
                widget.setCurrentIndex(max(widget.findData(chosen), 0))
            self.fill_generation_filter()
            self.fill_error_filter()
            pinned = self.override()
            self.override_choice.clear()
            self.override_choice.addItem(AUTO_SIMULATION, None)
            for name, title in candidates:
                self.override_choice.addItem(title, name)
            self.override_choice.setCurrentIndex(max(self.override_choice.findData(pinned), 0))
        finally:
            self._filling = False
        self.show_override()
        self.refill()

    def fail_load(self, request_id: int, message: str) -> None:
        """Report a worker error without letting an old document overwrite the current one."""
        if request_id != self._load_request_id:
            return
        self.load_button.setEnabled(True)
        if self._load_progress is not None:
            self._load_progress.close()
            self._load_progress = None
        self.review = None
        self.heading.setText(f"{self.path} could not be read: {message}")
        self.problems.setText("")
        self.table.setRowCount(0)

    def finish_cancelled_load(self, request_id: int) -> None:
        """Dismiss only the progress belonging to this canceled request."""
        if request_id != self._load_request_id:
            return
        self.load_button.setEnabled(True)
        if self._load_progress is not None:
            self._load_progress.close()
            self._load_progress = None
        if self.review is not None:
            self.refill()
            if self._partial_review:
                self.heading.setText(f"Review canceled. Partial results: {self.review.summary()}\n{self.review.path}")

    def fill_filters(self) -> None:
        """Offer the seats, lines and simulations the document actually holds.

        Filled from the review rather than from the configuration: a filter that offers a
        position no hand was played in, or a simulation nothing matched, is a filter whose
        every choice answers nothing.
        """
        if self.review is None or self.matcher is None:
            return
        seats = sorted({entry.decision.hand.hero for entry in self.review.decisions})
        families = sorted({entry.decision.family for entry in self.review.decisions})
        simulations = sorted({entry.match.simulation for entry in self.review.decisions if entry.match.simulation})
        self._filling = True
        try:
            # The simulations, not the ones this document happened to match: pinning one the
            # catalog passed over is the whole point of the override.
            pinned = self.override()
            self.override_choice.clear()
            self.override_choice.addItem(AUTO_SIMULATION, None)
            for candidate in self.matcher.candidates:
                self.override_choice.addItem(candidate.title, candidate.name)
            self.override_choice.setCurrentIndex(max(self.override_choice.findData(pinned), 0))
            for widget, entries, any_label in (
                (self.seat_choice, seats, ANY_SEAT),
                (self.family_choice, families, ANY_FAMILY),
                (self.simulation_choice, simulations, ANY_SIMULATION),
            ):
                chosen = widget.currentData()
                widget.clear()
                widget.addItem(any_label, None)
                for name in entries:
                    widget.addItem(name, name)
                widget.setCurrentIndex(max(widget.findData(chosen), 0))
            self.fill_generation_filter()
            self.fill_error_filter()
        finally:
            self._filling = False

    def fill_error_filter(self) -> None:
        """Offer only error types supported by priced decisions in this review."""
        if self.review is None:
            return
        chosen = self.error_choice.currentData()
        self.error_choice.clear()
        self.error_choice.addItem("Any error type", None)
        for error in sorted({entry.error_type for entry in self.review.decisions if entry.error_type}):
            self.error_choice.addItem(error, error)
        self.error_choice.setCurrentIndex(max(self.error_choice.findData(chosen), 0))

    def fill_generation_filter(self) -> None:
        """Offer the exact recorded identities, keeping unverified rows separate."""
        if self.review is None:
            return
        identities = sorted(
            {entry.generation_identity or entry.legacy_source_identity or "" for entry in self.review.decisions}
        )
        chosen = self.generation_choice.currentData()
        self.generation_choice.clear()
        self.generation_choice.addItem("Any generation", None)
        for identity in identities:
            parts = identity.split(":", 1)
            label = f"{parts[0][:12]} · {parts[1][:8]}" if len(parts) == 2 else identity or "Unverified generation"
            self.generation_choice.addItem(label, identity)
            self.generation_choice.setItemData(
                self.generation_choice.count() - 1, identity or "Unverified", Qt.ItemDataRole.ToolTipRole
            )
        self.generation_choice.setCurrentIndex(max(self.generation_choice.findData(chosen), 0))

    def refill(self) -> None:
        """Draw the decisions the controls leave, in the order they asked for."""
        if self.review is None or self._filling:
            return
        selected_ids = {
            self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
            for index in self.table.selectedIndexes()
            if self.table.item(index.row(), 0) is not None
        }
        shown = self.shown()
        prefix = "Partial review — " if self._partial_review else ""
        self.heading.setText(f"{prefix}{self.review.summary()}\n{self.review.path}")
        notes: list[str] = []
        if self.review.report is not None and self.review.report.problems:
            notes.extend(f"• {problem}" for problem in self.review.report.problems[:5])
        if len(shown) != len(self.review.decisions):
            notes.append(f"Showing {len(shown)} of {len(self.review.decisions)} decisions.")
        for comparison in self.comparisons():
            if comparison.status != "exact" or comparison.overridden:
                mark = " [chosen by hand]" if comparison.overridden else ""
                notes.append(f"{comparison.name}: {comparison.status}{mark} — {comparison.reason()}")
        self.show_override()
        self.table.setRowCount(0)
        for entry in shown[: self._rendered_limit]:
            self.append(entry)
        self.more_button.setVisible(len(shown) > self._rendered_limit)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) in selected_ids:
                self.table.selectRow(row)
        self.focus_source_decisions(shown, notes)
        self.problems.setText("\n".join(notes))

    def show_next_page(self) -> None:
        """Reveal the next globally ranked page without changing row identity or ordering."""
        self._rendered_limit += PAGE_SIZE
        self.refill()

    def focus_source_decisions(self, shown: Sequence[ReviewedDecision], notes: list[str]) -> None:
        """Keep producer-selected hero turns focused after sorting or filtering the rows."""
        if self.review is None:
            return
        selected = self.source_selections()
        if not selected:
            return

        by_source: dict[tuple[str, int], ReviewedDecision] = {}
        for entry in self.review.decisions:
            action_index = self.source_index(entry)
            by_source[(entry.decision.hand.hand_id, action_index)] = entry

        rows: list[int] = []
        for hand_id, source_index in selected.items():
            row = self.source_decision_row(hand_id, source_index, shown, by_source, notes)
            if row is not None:
                rows.append(row)

        selection = self.table.selectionModel()
        select_rows = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        for row in rows:
            selection.select(self.table.model().index(row, 0), select_rows)
        if rows:
            self.table.setCurrentCell(rows[0], 0, QItemSelectionModel.SelectionFlag.NoUpdate)

    def source_selections(self) -> dict[str, int]:
        """Return the selected producer action for each imported hand."""
        if self.review is None:
            return {}
        return {
            entry.decision.hand.hand_id: entry.decision.hand.selected_decision
            for entry in self.review.decisions
            if entry.decision.hand.selected_decision is not None
        }

    def source_decision_row(
        self,
        hand_id: str,
        source_index: int,
        shown: Sequence[ReviewedDecision],
        by_source: dict[tuple[str, int], ReviewedDecision],
        notes: list[str],
    ) -> int | None:
        """Find a selected source action in the visible rows and explain failures."""
        source_entry = by_source.get((hand_id, source_index))
        if source_entry is None:
            notes.append(
                f"Selected action {source_index} for {hand_id} is not a hero decision; no decision was substituted."
            )
            return None
        row = next(
            (
                index
                for index, shown_entry in enumerate(shown)
                if shown_entry.decision.hand.hand_id == hand_id and self.source_index(shown_entry) == source_index
            ),
            None,
        )
        if row is None:
            notes.append(f"Selected action {source_index} for {hand_id} is hidden by the current filters.")
            return None
        if source_entry.match.status not in {"exact", "sized"}:
            reason = source_entry.match.note or source_entry.match.status
            notes.append(f"Selected action {source_index} for {hand_id} is unavailable: {reason}.")
        return row

    @staticmethod
    def source_index(entry: ReviewedDecision) -> int:
        """The producer index, or the document's action-list position when it omitted one."""
        source_index = entry.decision.taken.source_index
        return entry.decision.index if source_index is None else source_index

    def override(self) -> str | None:
        """The simulation the user pinned, or ``None`` when the catalog is left to decide."""
        chosen = self.override_choice.currentData()
        return None if chosen is None else str(chosen)

    def on_override_changed(self, _index: int) -> None:
        """A simulation was pinned: read the document again under it.

        Read again rather than relabelled. Another simulation means other nodes -- which
        decisions match at all, and what each of them is worth -- so a row that kept the
        first simulation's numbers under the second one's name would be a worse lie than the
        one the override is admitting to.
        """
        if self._filling:
            return
        if self.path:
            self.load(self.path)
        else:
            self.show_override()

    def show_override(self) -> None:
        """Announce a hand-picked simulation, and that its warnings still stand."""
        if self.override() is None:
            self.override_note.setText("")
            self.override_note.setVisible(False)
            return
        self.override_note.setText(
            f"Override: {self.override_choice.currentText()}. The catalog did not choose this simulation; "
            "every row keeps the compatibility it was judged with, and none of them is priced unless that "
            "judgement allows it."
        )
        self.override_note.setVisible(True)

    def comparisons(self) -> list[Compatibility]:
        """The distinct compatibility judgements this document was reviewed with."""
        seen: dict[str, Compatibility] = {}
        for entry in self.review.decisions if self.review else ():
            comparison = entry.match.comparison
            if comparison is not None and comparison.simulation_id not in seen:
                seen[comparison.simulation_id] = comparison
        return list(seen.values())

    def shown(self) -> list[ReviewedDecision]:
        """The decisions the controls leave, in the order they are drawn.

        The one place a row index means anything. Sorting is done here rather than by the
        table's header, because Qt's own sort would move the rows without moving this list,
        and the next click on "Train selected spots" would drill the wrong decision.
        """
        if self.review is None:
            return []
        status = self.status_choice.currentData()
        seat = self.seat_choice.currentData()
        family = self.family_choice.currentData()
        simulation = self.simulation_choice.currentData()
        generation = self.generation_choice.currentData()
        error_type = self.error_choice.currentData()
        floor = self.loss_filter.value()
        entries = [
            entry
            for entry in self.review.decisions
            if (status == "any" or entry.status == status)
            and (seat is None or entry.decision.hand.hero == seat)
            and (family is None or entry.decision.family == family)
            and (simulation is None or entry.match.simulation == simulation)
            and (generation is None or (entry.generation_identity or entry.legacy_source_identity or "") == generation)
            and (error_type is None or entry.error_type == error_type)
            and (floor <= 0 or (entry.ev_loss_bb is not None and entry.ev_loss_bb >= floor))
        ]
        choice = self.sort_choice.currentData()
        if choice == "recent":
            return sorted(
                entries,
                key=lambda entry: (entry.decision.hand.played_at, entry.decision.hand.hand_id),
                reverse=True,
            )
        if choice == "hand":
            return sorted(entries, key=lambda entry: (entry.decision.hand.hand_id, entry.decision.index))
        return ranked_by_loss(entries)

    def append(self, entry: ReviewedDecision) -> None:
        """One decision, as a row: what it was, what the solver held, and what it cost."""
        row = self.table.rowCount()
        self.table.insertRow(row)
        decision = entry.decision
        hand = decision.hand
        pot = decision.pot_bb
        cells = [
            hand.hand_id,
            hand.played_at,
            f"{hand.hero} {decision.family}",
            hand.hero_cards,
            hand.hand_key or hand.hero_cards,
            "" if pot is None else f"{pot:.2f}",
            decision.taken.action,
            self.mix_text(entry),
            entry.best_action or "",
            "" if entry.ev_loss_bb is None else f"{entry.ev_loss_bb:.3f}",
            entry.match.compatibility,
            entry.status,
            self.why_text(entry),
        ]
        for column, text in enumerate(cells):
            item = QTableWidgetItem(str(text))
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, (hand.hand_id, decision.index))
            if column == LOSS_COLUMN and entry.ev_loss_bb is not None:
                item.setForeground(Qt.GlobalColor.red if entry.ev_loss_bb > 0 else Qt.GlobalColor.darkGreen)
            self.table.setItem(row, column, item)
        # The whole judgement, not the status alone: a user who wants to know why 4.5% of rake
        # was called close gets the per-dimension numbers rather than an adjective.
        comparison = entry.match.comparison
        if comparison is not None:
            explain = comparison.explain()
            for column in (COMPATIBILITY_COLUMN, WHY_COLUMN):
                cell = self.table.item(row, column)
                if cell is not None:
                    cell.setToolTip(explain)

    @staticmethod
    def why_text(entry: ReviewedDecision) -> str:
        """Why a row reads as it does: the match's own note, and any EV that was withheld.

        Both, when there are both. "the tree holds no raise to 8bb here for SB" is about the
        line; "not priced: approximate" is about the simulation the line was walked in. One
        of them alone would leave the user answering a different question than the one the
        row raises.
        """
        parts = [entry.match.note] if entry.match.note else []
        decision = entry.decision
        delta = decision.pot_discrepancy_bb
        if delta is not None and abs(delta) > 1e-6:
            source = "unknown" if decision.pot_bb is None else f"{decision.pot_bb:g}bb"
            rebuilt = "unknown" if decision.reconstructed_pot_bb is None else f"{decision.reconstructed_pot_bb:g}bb"
            parts.append(f"pot reconciliation: source {source}, reconstructed {rebuilt} ({delta:+g}bb)")
        stack_delta = decision.effective_stack_discrepancy_bb
        if (
            stack_delta is not None
            and abs(stack_delta) > 1e-6
            and decision.taken.effective_stack_bb is not None
            and decision.reconstructed_effective_stack_bb is not None
        ):
            source_stack = decision.taken.effective_stack_bb
            rebuilt_stack = decision.reconstructed_effective_stack_bb
            parts.append(
                f"stack reconciliation: source {source_stack:g}bb, reconstructed {rebuilt_stack:g}bb "
                f"({stack_delta:+g}bb)"
            )
        comparison = entry.match.comparison
        if comparison is not None and entry.match.matched and not comparison.comparable:
            parts.append(f"not priced: {comparison.status} ({comparison.reason()})")
        return " ".join(parts)

    @staticmethod
    def mix_text(entry: ReviewedDecision) -> str:
        """The solver's answer for the hand, as shares, or ``-`` when there is none to show."""
        if not entry.mix:
            return "-"
        return "  ".join(f"{result.action} {result.frequency * 100:.0f}%" for result in entry.mix)

    # ------------------------------------------------------------------
    # Retraining

    def selected(self) -> list[ReviewedDecision]:
        """The decisions the selected rows are, worst first, or nothing when none are."""
        shown = self.shown()
        selected_ids = {
            self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
            for index in self.table.selectedIndexes()
            if self.table.item(index.row(), 0) is not None
        }
        return [entry for entry in shown if (entry.decision.hand.hand_id, entry.decision.index) in selected_ids]

    def train_selected(self) -> None:
        """Drill selected nodes and keep an opaque source identity for each exercise."""
        chosen, simulation, left_out = one_simulation(self.selected())
        if not chosen:
            self.problems.setText("Select matched decisions to drill: an unmatched one names no node.")
            return
        spots = [entry.decision.spot(entry.match.node) for entry in chosen]
        source_ids = [entry.decision.source_decision_id for entry in chosen]
        self.note_left_out(left_out)
        self.emit_reviewed_training(spots, simulation, source_ids, chosen)

    def replay_selected(self) -> None:
        """Replay exactly one selected, fully matched decision, with no silent fallback."""
        chosen = self.selected()
        if len(chosen) != 1:
            self.problems.setText("Select exactly one decision for exact replay.")
            return
        entry = chosen[0]
        reason = self.exact_replay_unavailable_reason(entry)
        if reason:
            self.problems.setText(f"Exact replay is unavailable: {reason}.")
            return
        self.problems.setText("")
        self.replayRequested.emit(entry, entry.match.simulation)

    @staticmethod
    def exact_replay_unavailable_reason(entry: ReviewedDecision) -> str:
        """Explain why one selected source decision cannot be replayed as-is."""
        for reason in (
            HandReviewPanel.exact_replay_match_error(entry),
            HandReviewPanel.exact_replay_source_error(entry),
            HandReviewPanel.exact_replay_reconstruction_error(entry),
        ):
            if reason:
                return reason
        return ""

    @staticmethod
    def exact_replay_match_error(entry: ReviewedDecision) -> str:
        """Explain why the selected source node cannot be trusted for replay."""
        decision = entry.decision
        match = entry.match
        if match.status != "exact" or not match.comparable:
            return match.note or match.compatibility or match.status
        if match.node is None or decision.hand.hand_key is None or not looks_like_cards(decision.hand.hero_cards):
            return "the source node or concrete cards are missing"
        return ""

    @staticmethod
    def exact_replay_source_error(entry: ReviewedDecision) -> str:
        """Explain which source table facts exact replay cannot reconstruct."""
        decision = entry.decision
        if decision.pot_bb is None or decision.taken.to_call_bb is None:
            return "the source pot or amount owed is unknown"
        if decision.reconstructed_effective_stack_bb is None and not decision.hand.stack_stated:
            return "the effective stack is unknown"
        return ""

    @staticmethod
    def exact_replay_reconstruction_error(entry: ReviewedDecision) -> str:
        """Report disagreements between producer facts and independent reconstruction."""
        decision = entry.decision
        if decision.pot_discrepancy_bb is not None and abs(decision.pot_discrepancy_bb) > 1e-6:
            return "the recorded and reconstructed pots differ"
        if decision.effective_stack_discrepancy_bb is not None and abs(decision.effective_stack_discrepancy_bb) > 1e-6:
            return "the recorded and reconstructed stacks differ"
        return ""

    def note_left_out(self, left_out: int) -> None:
        """Say how many decisions the session could not take, and what to do about them.

        A session is drilled on one simulation, so the decisions matched against another are
        not in it. Saying so is the difference between a session the user can act on and one
        that looks like it lost half its mistakes.
        """
        if left_out:
            self.problems.setText(
                f"{left_out} decision(s) matched another simulation: filter by simulation to drill those."
            )

    def train_mistakes(self) -> None:
        """Drill the worst matched mistakes the filter leaves, worst first, one per node.

        What the filter leaves rather than the whole document: "train my mistakes" on a
        review filtered to the button is a session about the button, which is the point of
        filtering it first.
        """
        if self.review is None:
            return
        shown = self.shown()
        worst = mistakes(shown, MIN_LOSS_BB)
        if not worst:
            unpriced = sum(entry.ev_loss_bb is None for entry in shown)
            self.problems.setText(
                f"No matched decision here cost at least {MIN_LOSS_BB:g}bb: there is nothing to retrain. "
                f"{unpriced} decision(s) could not be priced."
            )
            return
        worst, simulation, left_out = one_simulation(worst)
        # The worst mistake decides which simulation the session is about -- that is the one
        # the user asked about -- and the queue holds only the decisions it can serve.
        spots = session_spots(worst, MISTAKE_LIMIT)
        if not spots:
            return
        source_ids = self.source_ids_for_spots(worst, spots)
        unpriced = sum(entry.ev_loss_bb is None for entry in shown)
        below_floor = len(shown) - unpriced - len(mistakes(shown, MIN_LOSS_BB))
        notes = [
            f"{unpriced} unpriced and {below_floor} below-threshold decision(s) excluded.",
            f"{len(worst) - len(spots)} repeated or excess decision(s) excluded by the session limit.",
        ]
        if left_out:
            notes.append(f"{left_out} decision(s) matched another simulation: filter by simulation to drill those.")
        self.problems.setText(" ".join(notes))
        self.emit_reviewed_training(spots, simulation, source_ids, worst)

    def emit_reviewed_training(
        self, spots: list[Spot], simulation: str, source_ids: Sequence[str | None], entries: Sequence[ReviewedDecision]
    ) -> None:
        identities = {(entry.generation_identity, entry.legacy_source_identity) for entry in entries}
        if len(identities) != 1:
            self.problems.setText("These decisions belong to different publications. Review them again.")
            return
        generation, legacy = identities.pop()
        source = ReviewedTrainingSource(tuple(source_ids), generation, legacy)
        self.trainRequested.emit(spots, simulation, source)

    @staticmethod
    def source_ids_for_spots(entries: Sequence[ReviewedDecision], spots: Sequence[Spot]) -> list[str | None]:
        """Keep the source decision paired with each deduplicated mistake node."""
        by_spot: dict[tuple[str, tuple[tuple[str, str], ...]], str] = {}
        for entry in entries:
            if entry.match.node is not None:
                by_spot.setdefault(
                    (entry.decision.hand.hero, tuple(entry.match.node.path)), entry.decision.source_decision_id
                )
        return [by_spot.get((spot.hero, tuple(spot.line))) for spot in spots]


def combo(entries: Sequence[tuple[object, str]], width: int) -> QComboBox:
    """A chooser holding ``(value, label)`` pairs, wide enough to read its longest label."""
    widget = QComboBox()
    widget.setMinimumWidth(width)
    for value, label in entries:
        widget.addItem(label, value)
    return widget


def spots_of(reviewed: Sequence[ReviewedDecision], limit: int = MISTAKE_LIMIT) -> list[Spot]:
    """The exact spots a review asks for, one per node, worst first."""
    return session_spots(reviewed, limit)
