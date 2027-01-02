"""Browse locally indexed analysis reports from the Simulations tab."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .config_store import LayeredConfig
from .history import TrainingHistory
from .native_checkpoint import inspect_native_checkpoint, is_native_checkpoint
from .native_turn_policy import NativeTurnInspection, inspect_native_turn_policy
from .node_explorer_panel import NodeExplorerPanel
from .paired_reach import load_paired_reach
from .paired_reach_dialog import PairedReachDialog
from .poker_eval_analysis import (
    AnalysisInspection,
    AnalysisPage,
    AnalysisRow,
    WeightedAnalysisSummary,
    inspect_analysis_jsonl,
    is_analysis_jsonl,
)
from .poker_eval_replay import EXACT_REACH, ReplayInputs, verify_analysis_replay
from .preflop_ev_diagnostics import PreflopEVDiagnostics, inspect_preflop_ev, is_preflop_ev
from .preflop_ev_dialog import PreflopEVDialog
from .published_explorer import PublishedExplorer, published_explorer
from .reach_report import load_reach_report
from .reach_report_dialog import ReachReportDialog
from .saved_analysis_catalog import (
    NATIVE_CHECKPOINT_KIND,
    NATIVE_TURN_KIND,
    SavedAnalysis,
    analysis_filter_fields,
    filter_analyses,
    save_analysis,
    saved_analyses,
    saved_from_inspection,
    saved_from_paired_reach,
    saved_from_preflop_ev,
    saved_from_publication,
    saved_from_reach,
)
from .saved_configuration_dialog import SavedConfigurationDialog
from .saved_native_checkpoint import saved_from_checkpoint
from .saved_native_turn import saved_from_native_turn
from .settings import ConfigSource
from .strategy_generation import MANIFEST_NAME, pin_saved_generation, saved_generation_manifest, select_generation
from .trainer import Spot
from .trainer_panel import TrainerPanel

PREVIEW_ROWS = 100


class CatalogStatusJob(QThread):
    """Probe catalog locations away from the UI thread."""

    loaded = Signal(object)

    def __init__(self, parent: QWidget, entries: list[SavedAnalysis]) -> None:
        super().__init__(parent)
        self.entries = entries

    def run(self) -> None:
        snapshots = []
        for entry in self.entries:
            if self.isInterruptionRequested():
                return
            snapshots.append(entry.with_location_hint(entry.live_location_status()))
        if not self.isInterruptionRequested():
            self.loaded.emit(snapshots)


@dataclass(frozen=True)
class AnalysisPreview:
    """A bounded view of the same validated snapshot used for indexing."""

    rows: tuple[AnalysisRow, ...]
    hand_mapping: str
    weight_status: str
    ev_units: str | None
    inspection: AnalysisInspection | None = None
    next_offset: int = 0
    verified_summary: WeightedAnalysisSummary | None = None


class AnalysisPageJob(QThread):
    loaded = Signal(object)
    failed = Signal(str)

    def __init__(self, parent: QWidget, inspection: AnalysisInspection, start: int, offset: int) -> None:
        super().__init__(parent)
        self.inspection, self.start_ordinal, self.offset = inspection, start, offset

    def run(self) -> None:
        try:
            page = self.inspection.read_page(
                self.start_ordinal, self.offset, PREVIEW_ROWS, cancelled=self.isInterruptionRequested
            )
            if not self.isInterruptionRequested():
                self.loaded.emit(page)
        except InterruptedError:
            pass
        except (ValueError, OSError) as error:
            self.failed.emit(str(error))


class AnalysisPreviewDialog(QDialog):
    """Display concrete report rows without enabling grading or tree navigation."""

    def __init__(self, entry: SavedAnalysis, preview: AnalysisPreview, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Analysis diagnostics")
        self.resize(900, 500)
        self.preview = preview
        self.page_start = 0
        self.offsets = {0: 0, len(preview.rows): preview.next_offset}
        self.job: AnalysisPageJob | None = None
        self.close_pending = False
        self.page_error = ""
        self.page_cancelled = False
        layout = QVBoxLayout(self)
        details = QLabel(
            f"Read-only · Validated snapshot · {entry.rows} rows\n"
            f"Artifact: {entry.artifact_sha256}\n"
            f"Mapping: {preview.hand_mapping} · Reach: {preview.weight_status} · "
            f"EV units: {preview.ev_units or 'unknown'}\n"
            "Economic grading and adjacent-node navigation are unavailable."
        )
        details.setWordWrap(True)
        layout.addWidget(details)
        if preview.verified_summary is not None:
            summary = preview.verified_summary
            evidence = QLabel(
                f"Local producer replay · {summary.weighted_status} · supplied rows only · "
                f"EV reach coverage: {summary.weighted_ev_coverage:.2%}"
                if summary.weighted_ev_coverage is not None
                else f"Local producer replay · {summary.weighted_status} · supplied rows only · EV coverage unavailable"
            )
            evidence.setWordWrap(True)
            layout.addWidget(evidence)
            weighted = dict(summary.weighted_action_probabilities or ())
            evs = dict(summary.weighted_conditional_action_evs or ())
            table = QTableWidget(len(summary.row_mean_action_probabilities), 3)
            table.setHorizontalHeaderLabels(["Action", "Replay-weighted frequency", "EV over covered reach"])
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            for index, (action, _) in enumerate(summary.row_mean_action_probabilities):
                ev = evs.get(action)
                values = (
                    action,
                    f"{weighted[action]:.2%}" if action in weighted else "Unavailable",
                    f"{ev:.4f}" if ev is not None else "Unavailable",
                )
                for column, value in enumerate(values):
                    table.setItem(index, column, QTableWidgetItem(value))
            table.resizeColumnsToContents()
            layout.addWidget(table)
        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(("Row", "Hand identity", "Action frequencies", "Conditional EVs"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.row_evidence = QTextEdit()
        self.row_evidence.setReadOnly(True)
        self.row_evidence.setMaximumHeight(160)
        self.table.currentCellChanged.connect(self._current_row_changed)
        self._show_rows(preview.rows)
        layout.addWidget(self.table)
        layout.addWidget(self.row_evidence)
        controls = QHBoxLayout()
        self.previous = QPushButton("Previous page")
        self.next = QPushButton("Next page")
        self.cancel = QPushButton("Cancel page load")
        self.page_status = QLabel()
        self.previous.clicked.connect(self.previous_page)
        self.next.clicked.connect(self.next_page)
        self.cancel.clicked.connect(self.cancel_page)
        for widget in (self.previous, self.next, self.cancel, self.page_status):
            controls.addWidget(widget)
        layout.addLayout(controls)
        self._update_controls()

    def _show_rows(self, rows: tuple[AnalysisRow, ...]) -> None:
        self.page_rows = rows
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            frequencies = " / ".join(f"{a.descriptor} {a.probability:.2%}" for a in row.actions)
            evs = " / ".join(
                f"{a.descriptor} {a.conditional_ev:g}" for a in row.actions if a.conditional_ev is not None
            )
            for column, value in enumerate((str(row.ordinal), row.hand_id, frequencies, evs or "Unavailable")):
                self.table.setItem(index, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        if rows:
            self.table.setCurrentCell(0, 0)
        self.table.blockSignals(False)
        self.show_row_evidence(0 if rows else -1)

    def _current_row_changed(self, row: int, _column: int, _previous_row: int, _previous_column: int) -> None:
        self.show_row_evidence(row)

    def show_row_evidence(self, index: int) -> None:
        if not 0 <= index < len(self.page_rows):
            self.row_evidence.clear()
            return
        row = self.page_rows[index]
        reach = "producer-declared usable" if row.reach_usable else "unverified or unavailable"
        lines = [
            f"Row {row.ordinal} · {row.hand_mapping} · {row.hand_id}",
            f"Reach {row.reach_weight:.8g} · {reach}",
            "Conditional EVs are diagnostic only. Economic grading and tree navigation are unavailable.",
        ]
        inspection = self.preview.inspection
        if inspection:
            lines.append(f"Weight {inspection.weight_kind} · {inspection.weight_semantics_status}")
            lines.append(f"Context {inspection.decision_context_hash}")
        for action in row.actions:
            ev = (
                "Unavailable"
                if action.conditional_ev is None
                else f"{action.conditional_ev:.8g} {row.conditional_ev_units or 'unknown units'}"
            )
            error = "" if action.standard_error is None else f" · standard error {action.standard_error:.6g}"
            lines.append(f"{action.descriptor} · {action.probability:.2%} · EV {ev}{error}")
        self.row_evidence.setPlainText("\n".join(lines))

    def _update_controls(self) -> None:
        inspection = self.preview.inspection
        busy = self.job is not None
        self.previous.setEnabled(inspection is not None and self.page_start > 0 and not busy)
        self.next.setEnabled(
            inspection is not None and self.page_start + PREVIEW_ROWS < inspection.row_count and not busy
        )
        self.cancel.setEnabled(busy)
        total = inspection.row_count if inspection else len(self.preview.rows)
        self.page_status.setText(
            f"Rows {self.page_start + 1 if total else 0}–{min(self.page_start + PREVIEW_ROWS, total)} of {total}"
        )

    def _load_page(self, start: int) -> None:
        if self.job or self.preview.inspection is None or start not in self.offsets:
            return
        job = AnalysisPageJob(self, self.preview.inspection, start, self.offsets[start])
        self.job = job
        self.page_error = ""
        self.page_cancelled = False
        job.loaded.connect(self._page_loaded)
        job.failed.connect(self._page_failed)
        job.finished.connect(self._page_finished)
        self._update_controls()
        self.page_status.setText("Loading page…")
        job.start()

    def _page_loaded(self, page: AnalysisPage) -> None:
        if self.job is None or self.page_cancelled or self.job.isInterruptionRequested():
            return
        self.page_start = page.start
        self.offsets[page.start + len(page.rows)] = page.next_offset
        self._show_rows(page.rows)

    def _page_finished(self) -> None:
        if self.job:
            if self.page_cancelled:
                self.page_error = "Page load cancelled."
            self.job.deleteLater()
            self.job = None
        self._update_controls()
        if self.page_error:
            self.page_status.setText(self.page_error)
        if self.close_pending:
            super().reject()

    def _page_failed(self, reason: str) -> None:
        self.page_error = f"Page unavailable: {reason}"

    def next_page(self) -> None:
        self._load_page(self.page_start + PREVIEW_ROWS)

    def previous_page(self) -> None:
        self._load_page(max(0, self.page_start - PREVIEW_ROWS))

    def cancel_page(self) -> None:
        if self.job:
            self.page_cancelled = True
            self.job.requestInterruption()

    def reject(self) -> None:
        if self.job:
            self.close_pending = True
            self.cancel_page()
            return
        super().reject()


class NativeTurnPreviewDialog(QDialog):
    """Display only the frequencies present in a verified native turn export."""

    def __init__(self, inspection: NativeTurnInspection, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Native turn policy diagnostics")
        self.resize(850, 500)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                f"Read only · {inspection.board} · {inspection.iterations}/{inspection.iteration_budget} iterations\n"
                f"Producer target reached: {inspection.target_reached} · No verified reach, EV or navigation."
            )
        )
        rows = inspection.decisions[:PREVIEW_ROWS]
        self.table = QTableWidget(len(rows), 4, self)
        self.table.setHorizontalHeaderLabels(("Actor", "Facing bet", "Private mask", "Frequencies"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for index, row in enumerate(rows):
            frequencies = (
                " / ".join(
                    f"{action} {probability:.2%}"
                    for action, probability in zip(row.actions, row.probabilities, strict=True)
                )
                if row.probabilities is not None
                else "Unavailable"
            )
            for column, value in enumerate((str(row.actor), str(row.facing_bet), row.cards_mask, frequencies)):
                self.table.setItem(index, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        layout.addWidget(QLabel(f"Showing {len(rows)} of {len(inspection.decisions)} policy rows"))
        layout.addWidget(self.table)


class AnalysisIndexJob(QThread):
    completed = Signal(object, object)
    failed = Signal(str)

    def __init__(
        self,
        path: str,
        parent: QWidget,
        *,
        preview: bool = False,
        explore_target: SavedAnalysis | None = None,
        tree_reader_configs: ConfigSource | None = None,
        native_manifest: str | None = None,
        native_digest: str | None = None,
        relocate_generation: str | None = None,
        replay_inputs: ReplayInputs | None = None,
        expected_sha256: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.path = path
        self.preview = preview
        self.explore_target = explore_target
        self.tree_reader_configs = tree_reader_configs
        self.native_manifest = native_manifest
        self.native_digest = native_digest
        self.relocate_generation = relocate_generation
        self.replay_inputs = replay_inputs
        self.expected_sha256 = expected_sha256

    def run(self) -> None:
        try:
            if self.native_manifest is not None:
                self._run_native()
                return
            if self._run_publication():
                return
            if is_native_checkpoint(self.path):
                checkpoint = inspect_native_checkpoint(self.path, cancelled=self.isInterruptionRequested)
                self._complete(saved_from_checkpoint(checkpoint), None)
                return
            if is_preflop_ev(self.path):
                ev_report = inspect_preflop_ev(self.path, cancelled=self.isInterruptionRequested, snapshot=self.preview)
                entry = saved_from_preflop_ev(self.path, ev_report, cancelled=self.isInterruptionRequested)
                if not self.isInterruptionRequested():
                    self._complete(entry, ev_report if self.preview else None)
                return
            if Path(self.path).suffix.lower() == ".json" and not is_analysis_jsonl(self.path):
                self._index_reach_report()
                return
            inspection = inspect_analysis_jsonl(self.path, cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                return
            if self.expected_sha256 is not None and inspection.artifact_sha256 != self.expected_sha256:
                raise ValueError("The file differs from the indexed report. Rescan to add a new revision.")
            preview = self._analysis_preview(inspection) if self.preview else None
            if self.replay_inputs is not None:
                proof = verify_analysis_replay(
                    Path(self.path), self.replay_inputs, cancelled=self.isInterruptionRequested
                )
                summary = inspection.weighted_summary(replay=proof, cancelled=self.isInterruptionRequested)
                if preview is None:
                    raise ValueError("Replay requires a display-eligible analysis")
                preview = replace(preview, verified_summary=summary)
            self._complete(saved_from_inspection(inspection, cancelled=self.isInterruptionRequested), preview)
        except InterruptedError:
            return
        except (OSError, ValueError) as error:
            self.failed.emit(str(error))

    def _index_reach_report(self) -> None:
        try:
            report = load_reach_report(self.path, cancelled=self.isInterruptionRequested)
        except ValueError as error:
            if str(error) != "unsupported reach report schema":
                raise
            paired = load_paired_reach(self.path, cancelled=self.isInterruptionRequested)
            entry = saved_from_paired_reach(paired, cancelled=self.isInterruptionRequested)
        else:
            entry = saved_from_reach(report, cancelled=self.isInterruptionRequested)
        self._complete(entry, ())

    def _complete(self, entry: object, result: object) -> None:
        """Discard results if cancellation arrived during final identity verification."""
        if not self.isInterruptionRequested():
            self.completed.emit(entry, result)

    def _run_native(self) -> None:
        if self.native_manifest is None or self.native_digest is None:
            raise ValueError("A trusted native manifest digest is required")
        policy, manifest = Path(self.path), Path(self.native_manifest)
        inspection = inspect_native_turn_policy(
            policy, manifest, trusted_manifest_sha256=self.native_digest, cancelled=self.isInterruptionRequested
        )
        entry = saved_from_native_turn(policy, manifest, inspection, cancelled=self.isInterruptionRequested)
        if not self.isInterruptionRequested():
            self._complete(entry, inspection if self.preview else None)

    def _run_publication(self) -> bool:
        if self.explore_target is not None and self.tree_reader_configs is not None:
            generation, manifest = pin_saved_generation(
                self.path, self.explore_target.artifact_sha256, cancelled=self.isInterruptionRequested
            )
            explorer = published_explorer(generation, manifest, self.tree_reader_configs)
            if not self.isInterruptionRequested():
                self._complete(self.explore_target, explorer)
            return True
        path = Path(self.path)
        if self.relocate_generation is not None and path.is_dir() and not (path / MANIFEST_NAME).is_file():
            path = saved_generation_manifest(path, self.relocate_generation)
        if path.is_dir() or path.name == MANIFEST_NAME:
            entry = saved_from_publication(path, cancelled=self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self._complete(entry, None)
            return True
        return False

    def _analysis_preview(self, inspection: AnalysisInspection) -> AnalysisPreview:
        eligibility = inspection.producer_eligibility
        if eligibility is not None and not eligibility.display:
            reasons = ", ".join(eligibility.refusal_reasons) or "no reason supplied"
            raise ValueError(f"Producer does not permit display: {reasons}")
        page = inspection.read_page(0, 0, PREVIEW_ROWS, cancelled=self.isInterruptionRequested)
        return AnalysisPreview(
            page.rows,
            inspection.hand_mapping,
            inspection.weight_semantics_status,
            inspection.conditional_ev_units,
            inspection,
            page.next_offset,
        )


def _publication_repository(entry: SavedAnalysis | None) -> Path | None:
    if entry is None or entry.kind != "published strategy generation":
        return None
    if entry.location_status not in {"available", "verification required"}:
        return None
    path = Path(entry.path)
    generation = entry.evidence.get("Generation")
    if path.name != MANIFEST_NAME or path.parent.parent.name != "generations" or generation != path.parent.name:
        return None
    return path.parent.parent.parent


class SelectGenerationJob(AnalysisIndexJob):
    """Verify the indexed generation before atomically updating its repository pointer."""

    def __init__(self, parent: QWidget, entry: SavedAnalysis, repository: Path) -> None:
        super().__init__(str(repository), parent)
        self.entry = entry
        self.committed = False

    def run(self) -> None:
        try:
            repository = _publication_repository(self.entry)
            if repository is None or str(repository) != self.path:
                raise ValueError("Publication location changed. Rescan before selecting it.")
            generation = Path(self.entry.path).parent.name
            select_generation(
                repository,
                generation,
                expected_manifest_digest=self.entry.artifact_sha256,
                cancelled=self.isInterruptionRequested,
            )
            self.committed = True
            self.completed.emit(self.entry, None)
        except InterruptedError:
            pass
        except (OSError, ValueError) as error:
            self.failed.emit(str(error))


class SavedAnalysisDialog(QDialog):
    """Index only files explicitly selected by the user; retain older revisions."""

    def __init__(
        self,
        config: LayeredConfig,
        parent: QWidget,
        *,
        tree_reader_configs: ConfigSource | None = None,
        output_configs: ConfigSource | None = None,
        history: TrainingHistory | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.tree_reader_configs = tree_reader_configs
        self.output_configs = output_configs or {}
        self.history = history
        self.job: AnalysisIndexJob | None = None
        self.status_job: CatalogStatusJob | None = None
        self.catalog: list[SavedAnalysis] = []
        self._status_pending = False
        self._close_pending = False
        self.pending_publication: Path | None = None
        self.operation = ""
        self.target: SavedAnalysis | None = None
        self.entries: dict[str, SavedAnalysis] = {}
        self.filters: dict[str, str | None] = {}
        self.modified_from: date | None = None
        self.modified_to: date | None = None
        self.setWindowTitle("Saved analysis reports")
        self.resize(1050, 550)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by context, board, source, policy or location")
        self.search.textChanged.connect(self.refresh)
        layout.addWidget(self.search)
        filter_row = QHBoxLayout()
        self.filter_field = QComboBox()
        self.filter_value = QComboBox()
        self.filter_value.setMinimumContentsLength(18)
        self.filter_field.currentIndexChanged.connect(self.update_filter_values)
        filter_row.addWidget(self.filter_field)
        filter_row.addWidget(self.filter_value, 1)
        for label, action in (
            ("Apply filter", self.apply_filter),
            ("Remove selected filter", self.remove_filter),
            ("Clear filters", self.clear_filters),
        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            filter_row.addWidget(button)
        layout.addLayout(filter_row)
        period = QHBoxLayout()
        period.addWidget(QLabel("File modified (UTC)"))
        self.modified_start = QLineEdit()
        self.modified_start.setPlaceholderText("From YYYY-MM-DD")
        self.modified_end = QLineEdit()
        self.modified_end.setPlaceholderText("To YYYY-MM-DD")
        period.addWidget(self.modified_start)
        period.addWidget(self.modified_end)
        apply_period = QPushButton("Apply period")
        apply_period.clicked.connect(self.apply_period)
        period.addWidget(apply_period)
        layout.addLayout(period)
        self.period_error = QLabel("")
        self.period_error.setWordWrap(True)
        layout.addWidget(self.period_error)
        self.active_filters = QLabel("No structured filters")
        self.active_filters.setWordWrap(True)
        layout.addWidget(self.active_filters)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Context", "Artifact scope", "Artifact", "Rows / EV", "Location status", "File"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setSortingEnabled(True)
        layout.addWidget(self.table)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("Select a report to inspect its evidence and source identity.")
        self.details.setMaximumHeight(160)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        layout.addWidget(self.details)
        buttons = QHBoxLayout()
        for label, action in (
            ("Saved configurations…", self.browse_configurations),
            ("Index file…", self.index_file),
            ("Index publication…", self.index_publication),
            ("Index native turn…", self.index_native_turn),
            ("Inspect", self.inspect_selected),
            ("Rescan", self.rescan),
            ("Relocate…", self.relocate),
        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            buttons.addWidget(button)
        self.verify_replay = QPushButton("Verify exact reach…")
        self.verify_replay.setEnabled(False)
        self.verify_replay.clicked.connect(self.verify_selected_replay)
        buttons.addWidget(self.verify_replay)
        self.explore = QPushButton("Open in Explorer")
        self.explore.setEnabled(False)
        self.explore.setToolTip("Open the selected published generation read only.")
        self.explore.clicked.connect(self.open_explorer)
        buttons.addWidget(self.explore)
        self.select_current = QPushButton("Select as current…")
        self.select_current.setEnabled(False)
        self.select_current.clicked.connect(self.select_current_generation)
        buttons.addWidget(self.select_current)
        self.cancel = QPushButton("Cancel scan")
        self.cancel.clicked.connect(self.cancel_scan)
        self.cancel.setEnabled(False)
        buttons.addWidget(self.cancel)
        layout.addLayout(buttons)
        self.status = QLabel("Reports are read only. Select a file to index it.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.reload_catalog()

    def reload_catalog(self) -> None:
        """Reload indexed records and refresh their location hints in the background."""
        entries = saved_analyses(self.config)
        self.catalog = [entry.with_location_hint("checking") for entry in entries]
        self.update_filter_fields()
        self.refresh()
        if self.status_job is not None:
            self._status_pending = True
            self.status_job.requestInterruption()
        elif entries:
            self.status_job = CatalogStatusJob(self, entries)
            self.status_job.loaded.connect(self.catalog_loaded)
            self.status_job.finished.connect(self.catalog_status_finished)
            self.status_job.start()

    def catalog_loaded(self, entries: list[SavedAnalysis]) -> None:
        if self._status_pending or self._close_pending:
            return
        self.catalog = entries
        self.update_filter_values()
        self.refresh()

    def catalog_status_finished(self) -> None:
        if self.status_job is not None:
            self.status_job.deleteLater()
            self.status_job = None
        if self._close_pending:
            super().reject()
        elif self._status_pending:
            self._status_pending = False
            self.reload_catalog()

    def browse_configurations(self) -> None:
        """Browse existing declarations without treating them as solved artifacts."""
        SavedConfigurationDialog(self.config, self).exec()

    def update_filter_fields(self) -> None:
        selected = self.filter_field.currentData()
        self.filter_field.blockSignals(True)
        self.filter_field.clear()
        for key, label in analysis_filter_fields(self.catalog).items():
            self.filter_field.addItem(label, key)
        index = self.filter_field.findData(selected)
        if index >= 0:
            self.filter_field.setCurrentIndex(index)
        self.filter_field.blockSignals(False)
        self.update_filter_values()

    def update_filter_values(self) -> None:
        key = self.filter_field.currentData()
        self.filter_value.clear()
        self.filter_value.addItem("Unknown / unavailable", None)
        if key is not None:
            values = {value for entry in self.catalog for value in entry.filter_values(key)}
            for value in sorted(value for value in values if value is not None):
                self.filter_value.addItem(value, value)
            if key in self.filters:
                index = self.filter_value.findData(self.filters[key])
                if index >= 0:
                    self.filter_value.setCurrentIndex(index)

    def apply_filter(self) -> None:
        key = self.filter_field.currentData()
        if key is not None:
            self.filters[key] = self.filter_value.currentData()
            self.refresh()

    def remove_filter(self) -> None:
        self.filters.pop(self.filter_field.currentData(), None)
        self.update_filter_values()
        self.refresh()

    def clear_filters(self) -> None:
        self.filters.clear()
        self.modified_from = self.modified_to = None
        self.modified_start.clear()
        self.modified_end.clear()
        self.period_error.clear()
        self.update_filter_values()
        self.refresh()

    def apply_period(self) -> None:
        """Apply an inclusive UTC date range without changing the last valid filter on error."""

        def parse(value: str) -> date | None:
            value = value.strip()
            if not value:
                return None
            parsed = date.fromisoformat(value)
            if parsed.isoformat() != value:
                raise ValueError()
            return parsed

        try:
            start, end = parse(self.modified_start.text()), parse(self.modified_end.text())
        except ValueError:
            self.period_error.setText("Enter dates as YYYY-MM-DD.")
            return
        if start and end and start > end:
            self.period_error.setText("The start date must be on or before the end date.")
            return
        self.modified_from, self.modified_to = start, end
        self.period_error.clear()
        self.refresh()

    def refresh(self) -> None:
        selected = self.selected()
        selected_key = selected.key if selected else None
        catalog = self.catalog
        entries = filter_analyses(
            catalog, self.filters, self.search.text(), modified_from=self.modified_from, modified_to=self.modified_to
        )
        labels = analysis_filter_fields(catalog)
        active = [f"{labels.get(key, key)} = {value or 'Unknown'}" for key, value in self.filters.items()]
        if self.modified_from or self.modified_to:
            active.append(f"File modified (UTC) {self.modified_from or '…'} – {self.modified_to or '…'}")
        self.active_filters.setText(" · ".join(active) or "No structured filters")
        self.entries = {entry.key: entry for entry in entries}
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
            self.table.setSortingEnabled(False)
            self.table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                dimensions = ", ".join(
                    f"{key}={value}" for key, value in entry.dimensions.items() if not key.endswith("_hash")
                )
                for column, value in enumerate(
                    (
                        dimensions,
                        entry.artifact_scope,
                        entry.artifact_sha256[:16],
                        "Unknown"
                        if entry.kind in {"published strategy generation", NATIVE_CHECKPOINT_KIND}
                        else f"{entry.rows} / {entry.rows_with_ev}",
                        entry.location_status,
                        entry.path,
                    )
                ):
                    item = QTableWidgetItem(str(value))
                    item.setData(Qt.ItemDataRole.UserRole, entry.key)
                    self.table.setItem(row, column, item)
            self.table.setSortingEnabled(True)
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
            if selected_key in self.entries:
                for row in range(self.table.rowCount()):
                    item = self.table.item(row, 0)
                    if item and item.data(Qt.ItemDataRole.UserRole) == selected_key:
                        self.table.selectRow(row)
                        break
        self.selection_changed()

    def selected(self) -> SavedAnalysis | None:
        items = self.table.selectedItems()
        return self.entries.get(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    def selection_changed(self) -> None:
        entry = self.selected()
        self.details.setPlainText(entry.details() if entry else "")
        reason = entry.explorer_unavailable_reason if entry else "Select a published strategy generation."
        self.explore.setEnabled(self.tree_reader_configs is not None and entry is not None and reason is None)
        self.explore.setToolTip(
            "Explorer configuration unavailable."
            if self.tree_reader_configs is None
            else reason or "Open the selected published generation in Explorer."
        )
        self.select_current.setEnabled(self.job is None and _publication_repository(entry) is not None)
        self.select_current.setToolTip("Verify and select this retained generation for future readers.")
        self.verify_replay.setEnabled(
            self.job is None
            and entry is not None
            and entry.kind == "partial analysis report"
            and entry.evidence.get("Reach semantics") == EXACT_REACH
        )

    def verify_selected_replay(self) -> None:
        """Replay only an explicitly selected local producer against the indexed artifact."""
        entry = self.selected()
        if self.job is not None or entry is None or not self.verify_replay.isEnabled():
            return
        directory = QFileDialog.getExistingDirectory(self, "Select replay input bundle")
        if not directory:
            return
        tool, _ = QFileDialog.getOpenFileName(self, "Select trusted pe-solution-report executable")
        if not tool:
            return
        inputs = ReplayInputs.from_directory(Path(directory), Path(tool))
        self.start_scan(entry.path, "verify", entry, replay_inputs=inputs)

    def select_current_generation(self) -> None:
        entry = self.selected()
        repository = _publication_repository(entry)
        if self.job is not None or entry is None or repository is None:
            return
        answer = QMessageBox.question(
            self,
            "Select current generation",
            f"Select generation {Path(entry.path).parent.name} as CURRENT in {repository}?\n"
            "Future readers will use this generation. Existing pinned readers remain unchanged.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.operation, self.target = "select current", entry
        self.job = SelectGenerationJob(self, entry, repository)
        self.job.completed.connect(self.scan_completed)
        self.job.failed.connect(self.scan_failed)
        self.job.finished.connect(self.scan_finished)
        self.select_current.setEnabled(False)
        self.cancel.setEnabled(True)
        self.status.setText("Verifying generation before selecting it…")
        self.job.start()

    def open_explorer(self) -> None:
        entry = self.selected()
        self.selection_changed()
        if entry and entry.explorer_unavailable_reason:
            self.status.setText(entry.explorer_unavailable_reason)
            return
        if entry and self.tree_reader_configs is not None and entry.explorer_unavailable_reason is None:
            self.start_scan(entry.path, "explore", entry)

    def index_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Index analysis", "", "Analysis reports (*.jsonl *.json *.ckpt);;All files (*)"
        )
        if path:
            self.start_scan(path, "index", None)

    def index_publication(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Index publication repository")
        if path:
            self.start_scan(path, "index", None)

    def _choose_native_turn(self) -> tuple[str, str, str] | None:
        policy, _ = QFileDialog.getOpenFileName(self, "Select native turn policy", "", "JSON files (*.json)")
        if not policy:
            return None
        manifest, _ = QFileDialog.getOpenFileName(self, "Select native turn manifest", "", "JSON files (*.json)")
        if not manifest:
            return None
        digest, accepted = QInputDialog.getText(
            self, "Trusted manifest digest", "Enter the independently trusted manifest SHA-256."
        )
        if not accepted:
            return None
        return policy, manifest, digest.strip()

    def index_native_turn(self) -> None:
        selection = self._choose_native_turn()
        if selection:
            policy, manifest, digest = selection
            self.start_scan(policy, "index", None, native_manifest=manifest, native_digest=digest)

    def inspect_selected(self) -> None:
        entry = self.selected()
        if entry:
            if entry.kind == "paired reach report":
                dialog = PairedReachDialog(self)
                dialog.load(entry.path, expected_sha256=entry.artifact_sha256)
                dialog.exec()
                return
            if entry.kind == "reach report":
                ReachReportDialog(self, entry.path, entry.artifact_sha256).exec()
                return
            self.start_scan(entry.path, "inspect", entry)

    def rescan(self) -> None:
        entry = self.selected()
        if entry:
            path = Path(entry.path)
            if entry.kind == "published strategy generation":
                self.start_scan(str(path), "rescan publication", entry)
            else:
                self.start_scan(str(path), "index", entry if entry.kind == NATIVE_TURN_KIND else None)

    def relocate(self) -> None:
        entry = self.selected()
        if entry is None:
            return
        if entry.kind == NATIVE_TURN_KIND:
            selection = self._choose_native_turn()
            if selection:
                policy, manifest, digest = selection
                self.start_scan(policy, "relocate", entry, native_manifest=manifest, native_digest=digest)
            return
        if entry.kind == "published strategy generation":
            directory = QFileDialog.getExistingDirectory(self, "Locate the same publication repository or generation")
            if directory:
                # A historical generation need not be the repository's current one.
                manifest_path = Path(directory) / MANIFEST_NAME
                self.start_scan(str(manifest_path) if manifest_path.is_file() else directory, "relocate", entry)
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Locate the same analysis", "", "Analysis reports (*.jsonl *.json);;All files (*)"
        )
        if path:
            self.start_scan(path, "relocate", entry)

    def start_scan(
        self,
        path: str,
        operation: str,
        target: SavedAnalysis | None,
        *,
        native_manifest: str | None = None,
        native_digest: str | None = None,
        replay_inputs: ReplayInputs | None = None,
    ) -> None:
        if self.job is not None:
            return
        self.operation, self.target = operation, target
        if target is not None and target.kind == NATIVE_TURN_KIND and native_manifest is None:
            native_manifest = str(target.evidence["Native manifest path"])
            native_digest = str(target.evidence["Trusted manifest SHA-256"])
        self.job = AnalysisIndexJob(
            path,
            self,
            preview=operation in {"inspect", "verify"},
            replay_inputs=replay_inputs,
            expected_sha256=target.artifact_sha256 if operation == "verify" and target else None,
            explore_target=target if operation == "explore" else None,
            tree_reader_configs=self.tree_reader_configs,
            native_manifest=native_manifest,
            native_digest=native_digest,
            relocate_generation=(
                str(target.evidence["Generation"])
                if operation == "relocate" and target is not None and target.kind == "published strategy generation"
                else None
            ),
        )
        self.job.completed.connect(self.scan_completed)
        self.job.failed.connect(self.scan_failed)
        self.job.finished.connect(self.scan_finished)
        self.select_current.setEnabled(False)
        self.status.setText("Replaying local producer evidence…" if operation == "verify" else "Validating analysis…")
        self.cancel.setEnabled(True)
        self.job.start()

    def show_published_explorer(self, preview: PublishedExplorer) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Published strategy Explorer")
        dialog.resize(1050, 650)
        layout = QVBoxLayout(dialog)
        can_train = preview.can_practice
        identity = QLabel(
            f"{'Practice available for eligible nodes' if can_train else 'Read only'} · Generation {preview.tree['table_key']}"
        )
        identity.setWordWrap(True)
        layout.addWidget(identity)
        panel = NodeExplorerPanel(lambda: preview.tree, preview.configs, dialog, read_only=not can_train)
        if can_train:
            panel.trainRequested.connect(lambda spot: self.show_published_practice(preview, spot))
        layout.addWidget(panel)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        self.status.setText("Published generation verified.")
        dialog.exec()

    def show_published_practice(self, preview: PublishedExplorer, spot: object) -> None:
        """Practice an eligible node using the same pinned publication as the Explorer."""
        if not preview.can_practice or not isinstance(spot, Spot):
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Published strategy practice")
        dialog.resize(1050, 700)
        layout = QVBoxLayout(dialog)
        panel = TrainerPanel(
            lambda: preview.tree, preview.configs, self.output_configs, history=self.history, parent=dialog
        )
        layout.addWidget(panel)
        panel.train_spot(spot)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def show_manifest(self, entry: SavedAnalysis) -> None:
        checkpoint = entry.kind == NATIVE_CHECKPOINT_KIND
        self.status.setText(
            "Checkpoint inspected. Resume compatibility is unverified."
            if checkpoint
            else "Published generation verified. Read-only manifest inspection."
        )
        dialog = QDialog(self)
        dialog.setWindowTitle("Native solver checkpoint" if checkpoint else "Published strategy generation")
        layout = QVBoxLayout(dialog)
        details = QTextEdit()
        details.setReadOnly(True)
        details.setPlainText(f"File: {entry.path}\nContext identity: {entry.context_hash}\n{entry.details()}")
        layout.addWidget(details)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def show_inspection(
        self,
        entry: SavedAnalysis,
        preview: AnalysisPreview | PublishedExplorer | PreflopEVDiagnostics | NativeTurnInspection | None,
    ) -> None:
        if entry.kind in {"published strategy generation", NATIVE_CHECKPOINT_KIND}:
            self.show_manifest(entry)
            return
        self.status.setText(f"Validated report · {entry.rows} rows · {entry.context_status}. Diagnostic only.")
        if isinstance(preview, AnalysisPreview):
            dialog = AnalysisPreviewDialog(entry, preview, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.exec()
        elif isinstance(preview, PreflopEVDiagnostics):
            PreflopEVDialog(preview, self).exec()
        elif isinstance(preview, NativeTurnInspection):
            NativeTurnPreviewDialog(preview, self).exec()

    def _matches_selected_artifact(self, entry: SavedAnalysis) -> bool:
        if self.operation not in {"inspect", "relocate", "explore", "verify"} or self.target is None:
            return True
        return entry.artifact_sha256 == self.target.artifact_sha256 and (
            self.target.kind != NATIVE_TURN_KIND or entry.context_hash == self.target.context_hash
        )

    def scan_completed(
        self,
        entry: SavedAnalysis,
        preview: AnalysisPreview | PublishedExplorer | PreflopEVDiagnostics | NativeTurnInspection | None,
    ) -> None:
        if self.operation == "select current" and isinstance(self.job, SelectGenerationJob):
            if self.job.committed:
                self.status.setText("Current generation selected. Existing pinned readers remain unchanged.")
                self.refresh()
            return
        if self.job is None or self.job.isInterruptionRequested():
            return
        if not self._matches_selected_artifact(entry):
            self.status.setText("The file differs from the indexed report. Rescan to add a new revision.")
            return
        if self.operation == "explore" and isinstance(preview, PublishedExplorer):
            self.show_published_explorer(preview)
            return
        if self.operation in {"inspect", "verify"}:
            self.show_inspection(entry, preview)
        else:
            old_key = self.target.key if self.operation == "relocate" and self.target else None
            save_analysis(self.config, entry, old_key)
            if self.operation == "rescan publication":
                path = Path(entry.path)
                root = path.parent.parent.parent
                if (
                    path.name == MANIFEST_NAME
                    and path.parent.parent.name == "generations"
                    and entry.evidence.get("Generation") == path.parent.name
                    and (root / "CURRENT").is_file()
                ):
                    self.pending_publication = root
            self.reload_catalog()
            self.status.setText("Analysis indexed.")

    def scan_failed(self, message: str) -> None:
        self.status.setText(f"Analysis unavailable: {message}")

    def scan_finished(self) -> None:
        interrupted = self.job is not None and self.job.isInterruptionRequested()
        if self.job is not None:
            committed = isinstance(self.job, SelectGenerationJob) and self.job.committed
            if self.job.isInterruptionRequested() and not committed:
                self.status.setText("Scan cancelled.")
            self.job.deleteLater()
            self.job = None
        self.cancel.setEnabled(False)
        self.selection_changed()
        pending, self.pending_publication = self.pending_publication, None
        if pending is not None and not interrupted:
            self.start_scan(str(pending), "index", None)

    def cancel_scan(self) -> None:
        if self.job is not None:
            self.job.requestInterruption()
            self.cancel.setEnabled(False)

    def reject(self) -> None:
        if self.job is not None:
            self.cancel_scan()
            return
        if self.status_job is not None:
            self._close_pending = True
            self.status_job.requestInterruption()
            return
        super().reject()
