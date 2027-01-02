"""Read-only, virtualized view of a poker-eval reach report."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    QThread,
    Signal,
)
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .reach_report import ReachReport, ReachSummary, board_changes, flop_family, load_reach_report
from .report_filter_job import BACKGROUND_FILTER_ROWS, ReportFilterController
from .strategy_generation import require_output_outside_publications

DISPLAY = Qt.ItemDataRole.DisplayRole
SORT = Qt.ItemDataRole.UserRole
BACKGROUND_SUMMARY_ROWS = 1000
MAX_INSPECTION_CHARACTERS = 100_000
FilterOptions = tuple[list[tuple[str, str]], list[str], list[str]]
HEADERS = (
    "Target",
    "Board",
    "Actor",
    "Street",
    "Line",
    "Actions",
    "Reach",
    "Exposure",
    "Coverage",
    "Generation",
    "Conditional EVs",
    "Utility",
    "Δ vs report (pp)",
)


def _board(cards: list[int]) -> str:
    ranks, suits = "23456789TJQKA", "cdhs"
    return " ".join(ranks[c % 13] + suits[c // 13] for c in cards)


def _line(identity: dict[str, Any]) -> str:
    return " · ".join(f"{seat} {action}" for seat, action in identity["prefix"]) or "Root"


def _line_key(identity: dict[str, Any]) -> str:
    return json.dumps(identity["prefix"], separators=(",", ":"), ensure_ascii=False)


def _filter_options(report: ReachReport, cancelled: Callable[[], bool]) -> FilterOptions:
    """Prepare exact line and texture choices in the cancellable loading worker."""
    lines: dict[str, str] = {}
    textures: set[str] = set()
    families: set[str] = set()
    for row in report.rows:
        if cancelled():
            raise InterruptedError()
        identity = row["identity"]
        key = _line_key(identity)
        if key not in lines:
            lines[key] = _line(identity)
        textures.update(row["textures"])
        if report.document["mode"] == "flop_jobs":
            families.add(flop_family(identity["board"]))
    if cancelled():
        raise InterruptedError()
    return sorted((label, key) for key, label in lines.items()), sorted(textures), sorted(families)


def _frequency_text(values: tuple[tuple[str, float], ...] | None) -> str:
    return " / ".join(f"{action} {value:.1%}" for action, value in values or ()) or "Unavailable"


def _ev_text(values: tuple[tuple[str, float], ...] | None) -> str:
    return " / ".join(f"{action} {value:.6g}" for action, value in values or ()) or "Unavailable"


def _coverage_label(row: dict[str, Any]) -> str:
    if row.get("sampled") is True:
        return "Sampled"
    if row.get("sampled") is False:
        return "Exact"
    return "Unknown"


def _action_frequencies(row: dict[str, Any]) -> str:
    return " / ".join(
        f"{action} {frequency:.1%}"
        for action, frequency in zip(row["identity"]["actions"], row["frequencies"], strict=True)
    )


def _action_evs(row: dict[str, Any]) -> str:
    ev = row.get("ev")
    if ev is None:
        return "Unavailable"
    return " / ".join(f"{action} {value:.6g}" for action, value in zip(row["identity"]["actions"], ev, strict=True))


_CELL_READERS: tuple[Callable[[dict[str, Any]], Any], ...] = (
    lambda row: str(row["id"]),
    lambda row: _board(row["identity"]["board"]),
    lambda row: row["identity"]["actor"],
    lambda row: row["identity"]["street"],
    lambda row: _line(row["identity"]),
    _action_frequencies,
    lambda row: row["reach"],
    lambda row: row["exposure"],
    _coverage_label,
    lambda row: row["identity"]["generation"],
    _action_evs,
    lambda row: row["identity"]["utility"],
)


def _cell_value(row: dict[str, Any], column: int) -> Any:
    """Format only the requested cell as Qt paints or sorts the virtual table."""
    return _CELL_READERS[column](row) if 0 <= column < len(_CELL_READERS) else None


class ReachModel(QAbstractTableModel):
    def __init__(self, report: ReachReport, parent: QWidget) -> None:
        super().__init__(parent)
        self.report = report
        self.reference: int | None = None
        self.sort_action = 0

    def set_sort_action(self, action: int) -> None:
        """Sort action frequencies and EVs by the selected action's numeric value."""
        if not self.report.rows or not 0 <= action < len(self.report.rows[0]["identity"]["actions"]):
            return
        self.sort_action = action
        for column in (5, 10):
            self.dataChanged.emit(self.index(0, column), self.index(len(self.report.rows) - 1, column), [SORT])

    def set_reference(self, row: int | None) -> None:
        if row is not None and not 0 <= row < len(self.report.rows):
            raise ValueError("Invalid comparison reference")
        self.reference = row
        column = len(HEADERS) - 1
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, column, column)
        if self.report.rows:
            self.dataChanged.emit(self.index(0, column), self.index(len(self.report.rows) - 1, column), [DISPLAY, SORT])

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(self.report.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = DISPLAY) -> Any:
        if role == DISPLAY and orientation == Qt.Orientation.Horizontal:
            if section == len(HEADERS) - 1 and self.reference is not None:
                return "Δ vs reference (pp)"
            return HEADERS[section]
        return None

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = DISPLAY) -> Any:
        if not index.isValid() or role not in (DISPLAY, SORT):
            return None
        if index.column() == len(HEADERS) - 1:
            if self.reference is None:
                deviation = self.report.deviation_pp(index.row())
            else:
                deltas = self.report.reference_deltas(index.row(), self.reference)
                deviation = max(abs(value) for _, value in deltas) if deltas is not None else None
            if role == SORT:
                return -1.0 if deviation is None else deviation
            return "Unavailable" if deviation is None else f"{deviation:.2f}"
        row = self.report.rows[index.row()]
        if role == SORT and index.column() in (5, 10):
            values = row["frequencies"] if index.column() == 5 else row.get("ev")
            return float("-inf") if values is None else float(values[self.sort_action])
        value = _cell_value(row, index.column())
        if role == DISPLAY and index.column() in (6, 7):
            return f"{value:.6g}"
        return value


@dataclass(frozen=True)
class ReachFilters:
    actor: str = ""
    street: str = ""
    change: str = ""
    line: str = ""
    texture: str = ""
    family: str = ""
    search: str = ""

    def matches(self, record: dict[str, Any]) -> bool:
        identity = record["identity"]
        if self.actor and str(identity["actor"]) != self.actor:
            return False
        if self.street and identity["street"] != self.street:
            return False
        if self.line and _line_key(identity) != self.line:
            return False
        if self.texture and self.texture not in record["textures"]:
            return False
        if self.family and flop_family(identity["board"]) != self.family:
            return False
        if not self.change and not self.search:
            return True
        changes = board_changes(identity["board"])
        if self.change and self.change not in changes:
            return False
        if not self.search:
            return True
        text = _search_text(record, changes)
        return all(term in text.lower() for term in self.search.lower().split())

    def indices(self, report: ReachReport, cancelled: Callable[[], bool]) -> frozenset[int]:
        result = set()
        for index, row in enumerate(report.rows):
            if cancelled():
                raise InterruptedError()
            if self.matches(row):
                result.add(index)
        return frozenset(result)


class ReachFilter(QSortFilterProxyModel):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.actor = self.street = self.change = self.line = self.texture = self.family = self.search = ""
        self.matches: frozenset[int] | None = None
        self.setSortRole(SORT)

    def set_filters(self, filters: ReachFilters, matches: frozenset[int] | None = None) -> None:
        self.actor, self.street, self.change = filters.actor, filters.street, filters.change
        self.line, self.texture, self.family, self.search = (
            filters.line,
            filters.texture,
            filters.family,
            filters.search,
        )
        self.matches = matches
        self.invalidateFilter()

    def filters(self) -> ReachFilters:
        return ReachFilters(self.actor, self.street, self.change, self.line, self.texture, self.family, self.search)

    def filterAcceptsRow(self, row: int, parent: QModelIndex | QPersistentModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, ReachModel):
            return False
        return row in self.matches if self.matches is not None else self.filters().matches(model.report.rows[row])

    def update(self, *_: Any) -> None:
        self.matches = None
        self.invalidateFilter()


class ReachTableView(QTableView):
    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            self.activated.emit(self.currentIndex())
            event.accept()
            return
        super().keyPressEvent(event)


def _search_text(record: dict[str, Any], changes: tuple[str, ...]) -> str:
    identity = record["identity"]
    return " ".join(
        (
            _line(identity),
            _board(identity["board"]),
            *changes,
            *(str(t) for t in record.get("textures", [])),
            *(str(t) for t in record.get("quality", [])),
            str(record.get("texture_id", "")),
        )
    )


class ReachRowDialog(QDialog):
    """Inspect exactly one covered decision without opening a continuation."""

    def __init__(self, report: ReachReport, source_row: int, parent: QWidget) -> None:
        super().__init__(parent)
        row = report.rows[source_row]
        self.setWindowTitle(f"Covered decision · {row['id']}")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        mode = report.document["mode"]
        scope = "Independent board jobs" if mode == "flop_jobs" else "Cards under a shared prefix"
        heading = QLabel(f"{scope} · Read only\nSource SHA-256: {report.sha256}")
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self._add_decision_context(layout, report, row)
        self._add_action_table(layout, row)
        self.raw_toggle = QPushButton("Show source details")
        self.raw_toggle.setCheckable(True)
        layout.addWidget(self.raw_toggle)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.hide()
        self._inspection_report = report
        self._inspection_row = source_row
        self._details_loaded = False
        self.raw_toggle.toggled.connect(self._show_source_details)
        layout.addWidget(self.details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _show_source_details(self, visible: bool) -> None:
        if visible and not self._details_loaded:
            report = self._inspection_report
            fields = (
                "schema",
                "mode",
                "chance_model",
                "weight_definition",
                "expected_mass",
                "completed_mass",
                "censored_mass",
                "excluded_mass",
            )
            document = {
                "schema": "preflop-reach-inspection/v1",
                "source_sha256": report.sha256,
                "report_context": {key: report.document.get(key) for key in fields},
                "rows": [report.rows[self._inspection_row]],
                "certified": False,
            }
            encoder = json.JSONEncoder(indent=2, ensure_ascii=False, allow_nan=False)
            chunks: list[str] = []
            size = 0
            for chunk in encoder.iterencode(document):
                size += len(chunk)
                if size > MAX_INSPECTION_CHARACTERS:
                    chunks.append("\n[Preview truncated. Export the selected row for the full data.]")
                    break
                chunks.append(chunk)
            self.details.setPlainText("".join(chunks))
            self._details_loaded = True
        self.details.setVisible(visible)

    def _add_decision_context(self, layout: QVBoxLayout, report: ReachReport, row: dict[str, Any]) -> None:
        identity = row["identity"]
        coverage = "Sampled" if row.get("sampled") is True else "Exact" if row.get("sampled") is False else "Unknown"
        context = QLabel(
            f"{identity['game']} · {identity['street']} · {_board(identity['board'])} · Actor {identity['actor']}\n"
            f"Line {_line(identity)}\nTree {identity['tree']} · Generation {identity['generation']}\n"
            f"Coverage {coverage} · Utility {identity['utility']} · Averaging {identity['averaging']}\n"
            f"Textures {', '.join(row['textures']) or 'unknown'} · Quality {', '.join(row['quality']) or 'unknown'}"
        )
        context.setWordWrap(True)
        layout.addWidget(context)
        evidence = QLabel(
            f"Target mass {row['target_mass']:.6g} · Conditional reach {row['reach']:.6g} · "
            f"Exposure {row['exposure']:.6g}\n"
            f"Report completed {report.document['completed_mass']:.6g}/{report.document['expected_mass']:.6g} · "
            f"Censored {report.document['censored_mass']:.6g} · "
            f"Excluded {sum(report.document['excluded_mass'].values()):.6g} · "
            f"Warnings {', '.join(report.document['warnings']) or 'none'}"
        )
        evidence.setWordWrap(True)
        layout.addWidget(evidence)

    def _add_action_table(self, layout: QVBoxLayout, row: dict[str, Any]) -> None:
        identity = row["identity"]
        self.action_table = QTableWidget(len(identity["actions"]), 3, self)
        self.action_table.setHorizontalHeaderLabels(("Action / size", "Frequency", "Conditional EV"))
        self.action_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        ev = row.get("ev")
        for index, (action, frequency) in enumerate(zip(identity["actions"], row["frequencies"], strict=True)):
            values = (action, f"{frequency:.2%}", f"{ev[index]:.6g}" if ev is not None else "Unavailable")
            for column, value in enumerate(values):
                self.action_table.setItem(index, column, QTableWidgetItem(value))
        self.action_table.resizeColumnsToContents()
        layout.addWidget(self.action_table)


class ReachLoadJob(QThread):
    loaded = Signal(object, object)
    failed = Signal(str)

    def __init__(self, path: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.path = path

    def run(self) -> None:
        try:
            report = load_reach_report(self.path, self.isInterruptionRequested)
            report.prepare_summary(self.isInterruptionRequested)
            options = _filter_options(report, self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.loaded.emit(report, options)
        except InterruptedError:
            pass
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.failed.emit(str(error))


def _check_export_destination(report: ReachReport, destination: Path) -> None:
    require_output_outside_publications(destination)
    if destination.resolve() == report.path or (destination.exists() and destination.samefile(report.path)):
        raise ValueError("Choose a destination other than the source report.")


def _write_reach_selection(
    report: ReachReport, path: str, indices: list[int], cancelled: Callable[[], bool], reference: int | None = None
) -> None:
    """Write atomically after checking the source, with cancellation before publication."""
    destination = Path(path)
    _check_export_destination(report, destination)
    if not report.unchanged(cancelled):
        raise ValueError("Source changed. Reopen the report before exporting.")
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as out:
            temporary = out.name
            _serialize_selection(out, report, indices, cancelled, reference)
        if not report.unchanged(cancelled):
            raise ValueError("Source changed. Reopen the report before exporting.")
        if cancelled():
            raise InterruptedError()
        _check_export_destination(report, destination)
        os.replace(temporary, destination)
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


def _serialize_selection(
    output: Any, report: ReachReport, indices: list[int], cancelled: Callable[[], bool], reference: int | None = None
) -> None:
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, indent=2)
    for index, chunk in enumerate(encoder.iterencode(report.selection(indices, cancelled, reference=reference))):
        if index % 1024 == 0 and cancelled():
            raise InterruptedError()
        output.write(chunk)


class ReachExportJob(QThread):
    completed = Signal()
    failed = Signal(str)

    def __init__(
        self, report: ReachReport, path: str, indices: list[int], parent: QWidget, reference: int | None = None
    ) -> None:
        super().__init__(parent)
        self.report, self.path, self.indices = report, path, indices
        self.reference = reference

    def run(self) -> None:
        try:
            _write_reach_selection(self.report, self.path, self.indices, self.isInterruptionRequested, self.reference)
            self.completed.emit()
        except InterruptedError:
            pass
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.failed.emit(str(error))


class ReachInspectJob(QThread):
    verified = Signal()
    failed = Signal(str)

    def __init__(self, report: ReachReport, parent: QWidget) -> None:
        super().__init__(parent)
        self.report = report

    def run(self) -> None:
        try:
            if not self.report.unchanged(self.isInterruptionRequested):
                self.failed.emit("Source changed. Reopen the report before inspecting a decision.")
            elif not self.isInterruptionRequested():
                self.verified.emit()
        except InterruptedError:
            pass


class ReachSummaryJob(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, report: ReachReport, indices: list[int], scope: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.report, self.indices, self.scope = report, indices, scope

    def run(self) -> None:
        try:
            summary = self.report.summary(self.indices, self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.completed.emit(summary)
        except InterruptedError:
            pass
        except (ValueError, TypeError, KeyError) as error:
            self.failed.emit(str(error))


class ReachReportDialog(QDialog):
    """Inspect covered rows only. No continuation or training is inferred."""

    def __init__(self, parent: QWidget, path: str | None = None, expected_sha256: str | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Postflop reach report")
        self.resize(1100, 680)
        self.report: ReachReport | None = None
        self.job: ReachLoadJob | None = None
        self.export_job: ReachExportJob | None = None
        self.inspect_job: ReachInspectJob | None = None
        self._inspect_target: tuple[ReachReport, int] | None = None
        self._inspect_cancelled = False
        self.summary_job: ReachSummaryJob | None = None
        self._summary_pending: tuple[ReachReport, list[int], str] | None = None
        self._summary_current = False
        self.expected_sha256 = expected_sha256
        self.model: ReachModel | None = None
        self.proxy: ReachFilter | None = None
        self._filter_close_pending = False
        self.filter_controller = ReportFilterController(self)
        self.filter_controller.ready.connect(self._filter_ready)
        self.filter_controller.failed.connect(self._filter_failed)
        self.filter_controller.cancelled.connect(self._restore_applied_filters)
        self.filter_controller.busy_changed.connect(self._filter_busy_changed)
        layout = QVBoxLayout(self)
        buttons = QHBoxLayout()
        self.open_button = QPushButton("Open report…")
        self.open_button.setAutoDefault(False)
        self.open_button.clicked.connect(self.choose)
        buttons.addWidget(self.open_button)
        self.cancel = QPushButton("Cancel operation")
        self.cancel.setAutoDefault(False)
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.cancel_operation)
        buttons.addWidget(self.cancel)
        self.export = QPushButton("Export selected…")
        self.export.setAutoDefault(False)
        self.export.setEnabled(False)
        self.export.clicked.connect(self.export_selected)
        buttons.addWidget(self.export)
        self.inspect = QPushButton("Inspect selected")
        self.inspect.setAutoDefault(False)
        self.inspect.setEnabled(False)
        self.inspect.clicked.connect(self.inspect_selected)
        buttons.addWidget(self.inspect)
        self.use_reference = QPushButton("Use selected as reference")
        self.use_reference.setAutoDefault(False)
        self.use_reference.setEnabled(False)
        self.use_reference.clicked.connect(self.set_selected_reference)
        buttons.addWidget(self.use_reference)
        self.clear_reference = QPushButton("Clear reference")
        self.clear_reference.setAutoDefault(False)
        self.clear_reference.setEnabled(False)
        self.clear_reference.clicked.connect(self.clear_selected_reference)
        buttons.addWidget(self.clear_reference)
        self.coverage = QPushButton("Coverage details")
        self.coverage.setAutoDefault(False)
        self.coverage.setEnabled(False)
        self.coverage.clicked.connect(self.show_coverage)
        buttons.addWidget(self.coverage)
        layout.addLayout(buttons)
        self._add_filters(layout)
        self._add_report_view(layout)
        if path:
            self.load(path)

    def _add_filters(self, layout: QVBoxLayout) -> None:
        filters = QHBoxLayout()
        self.actor = QComboBox()
        self.actor.addItems(["Any actor", "0", "1"])
        self.street = QComboBox()
        self.street.addItems(["Any street", "flop", "turn", "river"])
        self.change = QComboBox()
        self.change.addItems(["Any board", "paired board", "overcard", "flush change", "straight change"])
        self.line = QComboBox()
        self.line.addItem("Any line", "")
        self.texture = QComboBox()
        self.texture.addItem("Any declared texture", "")
        self.family = QComboBox()
        self.family.addItem("Any flop family", "")
        self.family.setToolTip("Independent flop jobs grouped by ranks and suit pattern, ignoring suit names.")
        self.family.setEnabled(False)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter line or declared texture")
        for widget in (self.actor, self.street, self.change, self.line, self.texture, self.family, self.search):
            filters.addWidget(widget)
        layout.addLayout(filters)
        sorting = QHBoxLayout()
        sorting.addWidget(QLabel("Action for numeric frequency / EV sorting:"))
        self.sort_action_choice = QComboBox()
        self.sort_action_choice.setEnabled(False)
        self.sort_action_choice.currentIndexChanged.connect(self._sort_action_changed)
        sorting.addWidget(self.sort_action_choice, 1)
        layout.addLayout(sorting)

    def _sort_action_changed(self, index: int) -> None:
        if self.model is not None:
            self.model.set_sort_action(index)
            if self.proxy is not None:
                self.proxy.invalidate()

    def _add_report_view(self, layout: QVBoxLayout) -> None:
        self.table = ReachTableView()
        self.table.setToolTip("Double-click a row or press Enter to inspect the covered decision.")
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(True)
        self.table.activated.connect(self.inspect_row)
        layout.addWidget(self.table, stretch=3)
        self.impact_summary = QLabel("No report loaded.")
        self.impact_summary.setWordWrap(True)
        layout.addWidget(self.impact_summary)
        self.comparison = QLabel("Comparison uses the full report mean.")
        self.comparison.setWordWrap(True)
        layout.addWidget(self.comparison)
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("Select a covered row to inspect its exact context and conditional EVs.")
        layout.addWidget(self.detail, stretch=1)
        self.status = QLabel("Read only. No training or continuation is inferred.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        for widget in (self.actor, self.street, self.change, self.line, self.texture, self.family):
            widget.currentIndexChanged.connect(self.filter_changed)
        self.search.textChanged.connect(self.filter_changed)

    def choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open reach report", "", "Reach reports (*.json);;All files (*)")
        if path:
            self.expected_sha256 = None
            self.load(path)

    def load(self, path: str) -> None:
        if (
            self.job is not None
            or self.export_job is not None
            or self.inspect_job is not None
            or self.filter_controller.busy
        ):
            return
        self._stop_summary()
        # A failed or cancelled replacement must not leave the previous report
        # available for export under the newly selected source.
        old_model, old_proxy = self.model, self.proxy
        self.table.setModel(None)
        self.model = self.proxy = None
        self.report = None
        self.sort_action_choice.blockSignals(True)
        self.sort_action_choice.clear()
        self.sort_action_choice.setEnabled(False)
        self.sort_action_choice.blockSignals(False)
        self.export.setEnabled(False)
        self.inspect.setEnabled(False)
        self.coverage.setEnabled(False)
        self.use_reference.setEnabled(False)
        self.clear_reference.setEnabled(False)
        self.comparison.setText("Comparison uses the full report mean.")
        self.detail.clear()
        self.impact_summary.setText("No report loaded.")
        if old_proxy:
            old_proxy.deleteLater()
        if old_model:
            old_model.deleteLater()
        self.open_button.setEnabled(False)
        self.cancel.setEnabled(True)
        self.status.setText("Validating report…")
        self.job = ReachLoadJob(path, self)
        self.job.loaded.connect(self.loaded)
        self.job.failed.connect(self.failed)
        self.job.finished.connect(self.load_finished)
        self.job.start()

    def loaded(self, report: ReachReport, options: FilterOptions) -> None:
        if self.job is None or self.job.isInterruptionRequested():
            return
        if self.expected_sha256 and self.expected_sha256 != report.sha256:
            self.status.setText("The file differs from the saved report. Index the new revision first.")
            return
        old_model, old_proxy = self.model, self.proxy
        self.report = report
        self._set_filter_options(options)
        self.sort_action_choice.blockSignals(True)
        self.sort_action_choice.clear()
        if report.rows:
            self.sort_action_choice.addItems(report.rows[0]["identity"]["actions"])
        self.sort_action_choice.setEnabled(bool(report.rows))
        self.sort_action_choice.blockSignals(False)
        self.coverage.setEnabled(True)
        self.model = ReachModel(report, self)
        self.proxy = ReachFilter(self)
        self.proxy.setSourceModel(self.model)
        self.table.setModel(self.proxy)
        self.table.selectionModel().selectionChanged.connect(self.selection_changed)
        if old_proxy:
            old_proxy.deleteLater()
        if old_model:
            old_model.deleteLater()
        self.detail.clear()
        self.filter_changed()
        doc = report.document
        self.status.setText(
            f"{doc['mode']} · {doc['chance_model']} · completed {doc['completed_mass']:.6g}/"
            f"{doc['expected_mass']:.6g} · censored {doc['censored_mass']:.6g} · "
            f"excluded {doc['excluded_mass']} · warnings {doc['warnings']} · descriptive only"
        )
        if self.filter_controller.busy:
            self.status.setText("Filtering report…")
        else:
            self._show_impact_summary([])

    def _show_impact_summary(self, indices: list[int]) -> None:
        if self.report is None:
            return
        self._stop_summary()
        if indices:
            scope = "Selected rows"
        elif self.proxy is not None and self.proxy.rowCount() != len(self.report.rows):
            scope = "Visible rows"
            if self.proxy.matches is not None:
                indices = sorted(self.proxy.matches)
            else:
                indices = [self.proxy.mapToSource(self.proxy.index(i, 0)).row() for i in range(self.proxy.rowCount())]
        else:
            scope = "All supplied rows"
        if len(indices) >= BACKGROUND_SUMMARY_ROWS:
            self._summary_pending = self.report, indices, scope
            self.impact_summary.setText("Calculating summary…")
            self._start_summary()
            return
        summary = self.report.summary(None if scope == "All supplied rows" else indices)
        self._render_summary(self.report, scope, summary)

    def _render_summary(self, report: ReachReport, scope: str, summary: ReachSummary) -> None:
        comparison = "Independent board jobs" if report.document["mode"] == "flop_jobs" else "Shared prefix"
        frequencies = _frequency_text(summary.frequencies)
        evs = _ev_text(summary.conditional_evs)
        coverage = "Unknown" if summary.ev_coverage is None else f"{summary.ev_coverage:.1%}"
        utility = report.rows[0]["identity"]["utility"] if report.rows else "unknown"
        self.impact_summary.setText(
            f"{scope} · {comparison} · Exposure {summary.exposure:.6g}\n"
            f"Exposure-weighted frequencies {frequencies} · EV coverage {coverage}\n"
            f"Conditional EV over supplied EV rows ({utility}) {evs}. "
            "Δ is the largest absolute action difference from the comparison reference, in percentage points."
        )

    def _stop_summary(self) -> None:
        self._summary_pending = None
        self._summary_current = False
        if self.summary_job:
            self.summary_job.requestInterruption()
        self._update_cancel()

    def _start_summary(self) -> None:
        if self.summary_job or self._summary_pending is None:
            return
        report, indices, scope = self._summary_pending
        self._summary_pending = None
        if report is not self.report:
            return
        self.summary_job = ReachSummaryJob(report, indices, scope, self)
        self._summary_current = True
        self.summary_job.completed.connect(self._summary_completed)
        self.summary_job.failed.connect(self._summary_failed)
        self.summary_job.finished.connect(self._summary_finished)
        self.summary_job.start()
        self._update_cancel()

    def _summary_completed(self, summary: ReachSummary) -> None:
        job = self.summary_job
        if self._summary_current and job and not job.isInterruptionRequested() and job.report is self.report:
            self._render_summary(job.report, job.scope, summary)

    def _summary_failed(self, message: str) -> None:
        if self._summary_current and self.summary_job and not self.summary_job.isInterruptionRequested():
            self.impact_summary.setText(f"Summary unavailable: {message}")

    def _summary_finished(self) -> None:
        if self.summary_job:
            self.summary_job.deleteLater()
            self.summary_job = None
        self._summary_current = False
        self._start_summary()
        self._update_cancel()

    def _update_cancel(self) -> None:
        jobs = (self.job, self.export_job, self.summary_job, self.inspect_job)
        self.cancel.setEnabled(
            self.filter_controller.busy or any(job is not None and not job.isInterruptionRequested() for job in jobs)
        )

    def filter_changed(self, *_: Any) -> None:
        if self.proxy is None:
            return
        filters = ReachFilters(
            "" if self.actor.currentIndex() == 0 else self.actor.currentText(),
            "" if self.street.currentIndex() == 0 else self.street.currentText(),
            "" if self.change.currentIndex() == 0 else self.change.currentText(),
            self.line.currentData() or "",
            self.texture.currentData() or "",
            self.family.currentData() or "",
            self.search.text(),
        )
        if self.report is not None and len(self.report.rows) >= BACKGROUND_FILTER_ROWS:
            report = self.report
            self.filter_controller.request(filters, lambda cancelled: filters.indices(report, cancelled))
            return
        self.proxy.set_filters(filters)
        self._show_impact_summary(self.selected_indices())

    def _filter_ready(self, filters: ReachFilters, matches: frozenset[int]) -> None:
        if self.proxy:
            self.proxy.set_filters(filters, matches)
            self.status.setText(f"Filter applied · {len(matches):,} supplied rows.")

    def _restore_applied_filters(self) -> None:
        if self.proxy is None:
            return
        filters = self.proxy.filters()
        for widget, value, by_data in (
            (self.actor, filters.actor, False),
            (self.street, filters.street, False),
            (self.change, filters.change, False),
            (self.line, filters.line, True),
            (self.texture, filters.texture, True),
            (self.family, filters.family, True),
        ):
            widget.blockSignals(True)
            index = widget.findData(value) if by_data else widget.findText(value)
            widget.setCurrentIndex(max(0, index))
            widget.blockSignals(False)
        self.search.blockSignals(True)
        self.search.setText(filters.search)
        self.search.blockSignals(False)
        self.status.setText("Filter cancelled. Previous view retained.")

    def _filter_failed(self, message: str) -> None:
        self._restore_applied_filters()
        self.status.setText(f"Filter unavailable: {message}")

    def _filter_busy_changed(self, busy: bool) -> None:
        self.table.setEnabled(not busy)
        self.open_button.setEnabled(
            not busy and self.job is None and self.export_job is None and self.inspect_job is None
        )
        if busy:
            self._stop_summary()
            self.status.setText("Filtering report…")
            self.impact_summary.setText("Filtering report…")
        self.selection_changed()
        self._update_cancel()
        if not busy and self._filter_close_pending:
            self._filter_close_pending = False
            self.reject()

    def _set_filter_options(self, options: FilterOptions) -> None:
        """Install the choices prepared by the loading worker."""
        lines, textures, families = options
        for combo, default, choices in (
            (self.line, "Any line", lines),
            (self.texture, "Any declared texture", [(label, label) for label in textures]),
            (self.family, "Any flop family", [(label, label) for label in families]),
        ):
            combo.blockSignals(True)
            try:
                combo.clear()
                combo.addItem(default, "")
                for label, key in choices:
                    combo.addItem(label, key)
                if combo is self.family:
                    combo.setEnabled(bool(families))
            finally:
                combo.blockSignals(False)

    def selected_indices(self) -> list[int]:
        if self.proxy is None or self.table.selectionModel() is None:
            return []
        return [self.proxy.mapToSource(i).row() for i in self.table.selectionModel().selectedRows()]

    def inspect_row(self, index: QModelIndex) -> None:
        """Map the activated view index back to the pinned report before opening it."""
        if (
            self.report is None
            or self.proxy is None
            or not index.isValid()
            or self.inspect_job is not None
            or self.export_job is not None
            or self.filter_controller.busy
        ):
            return
        source = self.proxy.mapToSource(index)
        if not source.isValid():
            return
        self._inspect_target = self.report, source.row()
        self._inspect_cancelled = False
        self.inspect_job = ReachInspectJob(self.report, self)
        self.inspect_job.verified.connect(self.inspect_verified)
        self.inspect_job.failed.connect(self.inspect_failed)
        self.inspect_job.finished.connect(self.inspect_finished)
        self.open_button.setEnabled(False)
        self.inspect.setEnabled(False)
        self.export.setEnabled(False)
        self.status.setText("Verifying source before inspection…")
        self._update_cancel()
        self.inspect_job.start()

    def inspect_verified(self) -> None:
        target = self._inspect_target
        if self.inspect_job is None or self._inspect_cancelled or target is None:
            return
        report, row = target
        if self.report is report:
            self.status.setText("Source verified. Read-only inspection.")
            ReachRowDialog(report, row, self).exec()
            self.table.setFocus()

    def inspect_failed(self, message: str) -> None:
        if not self._inspect_cancelled:
            self.status.setText(f"Inspection unavailable: {message}")

    def inspect_finished(self) -> None:
        if self.inspect_job:
            if self._inspect_cancelled and self.status.text().startswith("Verifying source"):
                self.status.setText("Inspection cancelled.")
            self.inspect_job.deleteLater()
            self.inspect_job = None
        self._inspect_target = None
        self.open_button.setEnabled(self.export_job is None and self.job is None)
        self.inspect.setEnabled(len(self.selected_indices()) == 1 and self.export_job is None)
        self.export.setEnabled(bool(self.selected_indices()) and self.export_job is None)
        self._update_cancel()

    def inspect_selected(self) -> None:
        """Open the single selected row, preserving its sorted and filtered identity."""
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() is not None else []
        if len(rows) == 1:
            self.inspect_row(rows[0])

    def selection_changed(self, *_: Any) -> None:
        indices = self.selected_indices()
        if self.filter_controller.busy:
            self.inspect.setEnabled(False)
            self.export.setEnabled(False)
            self.use_reference.setEnabled(False)
            return
        self._show_impact_summary(indices)
        self.inspect.setEnabled(len(indices) == 1 and self.inspect_job is None and self.export_job is None)
        self.export.setEnabled(bool(indices) and self.export_job is None and self.inspect_job is None)
        self.use_reference.setEnabled(
            bool(self.report and len(indices) == 1 and self.report.rows[indices[0]]["exposure"] > 0)
        )
        self._show_comparison(indices)
        if self.report and indices:
            row = self.report.rows[indices[0]]
            self.detail.setPlainText(json.dumps(row, indent=2, ensure_ascii=False))
        else:
            self.detail.clear()

    def set_selected_reference(self) -> None:
        indices = self.selected_indices()
        if self.model and self.report and len(indices) == 1 and self.report.rows[indices[0]]["exposure"] > 0:
            self.model.set_reference(indices[0])
            self.clear_reference.setEnabled(True)
            self._show_comparison(self.selected_indices())

    def clear_selected_reference(self) -> None:
        if self.model:
            self.model.set_reference(None)
        self.clear_reference.setEnabled(False)
        self._show_comparison(self.selected_indices())

    def _show_comparison(self, indices: list[int]) -> None:
        if not self.report or not self.model or self.model.reference is None:
            self.comparison.setText("Comparison uses the full report mean.")
            return
        reference = self.model.reference
        row = self.report.rows[reference]
        heading = f"Reference {row['id']} · {_board(row['identity']['board'])}"
        if len(indices) != 1:
            self.comparison.setText(heading)
            return
        deltas = self.report.reference_deltas(indices[0], reference)
        changes = " / ".join(f"{action} {delta:+.2f} pp" for action, delta in deltas or ()) or "Unavailable"
        self.comparison.setText(f"{heading}\nSelected row changes {changes}")

    def export_selected(self) -> None:
        if self.filter_controller.busy:
            return
        indices = self.selected_indices()
        if (
            self.report is None
            or not indices
            or self.export_job is not None
            or self.job is not None
            or self.inspect_job is not None
        ):
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export selected rows", "reach-selection.json", "JSON (*.json)")
        if not path:
            return
        reference = self.model.reference if self.model else None
        self.export_job = ReachExportJob(self.report, path, indices, self, reference)
        self.export_job.completed.connect(self.export_completed)
        self.export_job.failed.connect(self.export_failed)
        self.export_job.finished.connect(self.export_finished)
        self.open_button.setEnabled(False)
        self.export.setEnabled(False)
        self.cancel.setEnabled(True)
        self.status.setText("Verifying source and exporting selection…")
        self.export_job.start()

    def export_completed(self) -> None:
        self.status.setText("Selection exported.")

    def export_failed(self, message: str) -> None:
        self.status.setText(f"Export failed: {message}")

    def export_finished(self) -> None:
        if self.export_job:
            if self.export_job.isInterruptionRequested() and self.status.text().startswith("Verifying source"):
                self.status.setText("Export cancelled.")
            self.export_job.deleteLater()
            self.export_job = None
        self.open_button.setEnabled(self.inspect_job is None and self.job is None)
        self.export.setEnabled(bool(self.selected_indices()) and self.inspect_job is None)
        self.inspect.setEnabled(len(self.selected_indices()) == 1 and self.inspect_job is None)
        self._update_cancel()

    def show_coverage(self) -> None:
        if self.report:
            summary = {k: v for k, v in self.report.document.items() if k != "rows"}
            breakdown = self.report.coverage_by_reason()
            lines = ["Target mass by reason (before conditional reach)"]
            for field in ("censored", "excluded"):
                reasons = breakdown[field]
                lines.append(f"{field.title()} ·" + ("" if reasons else " None"))
                lines.extend(f"  {json.dumps(key, ensure_ascii=True)} · {mass:.6g}" for key, mass in reasons.items())
            lines.extend(("", "Source coverage details", json.dumps(summary, indent=2, ensure_ascii=False)))
            self.detail.setPlainText("\n".join(lines))

    def failed(self, message: str) -> None:
        self.status.setText(f"Report unavailable: {message}")

    def load_finished(self) -> None:
        if self.job:
            if self.job.isInterruptionRequested():
                self.status.setText("Loading cancelled.")
            self.job.deleteLater()
            self.job = None
        self.open_button.setEnabled(not self.filter_controller.busy)
        self._update_cancel()

    def cancel_operation(self) -> None:
        if self.filter_controller.busy:
            self.filter_controller.cancel()
        if self.job:
            self.job.requestInterruption()
        if self.export_job:
            self.export_job.requestInterruption()
        if self.inspect_job:
            self._inspect_cancelled = True
            self.inspect_job.requestInterruption()
        if self.summary_job:
            self._stop_summary()
            self.impact_summary.setText("Summary cancelled.")
        self._update_cancel()

    def reject(self) -> None:
        if self.filter_controller.busy:
            self._filter_close_pending = True
            self.filter_controller.cancel()
            return
        if self.job or self.export_job or self.summary_job or self.inspect_job:
            self.cancel_operation()
            return
        super().reject()
