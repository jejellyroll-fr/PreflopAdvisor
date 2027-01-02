"""Read-only paired river diagnostics for Analytics."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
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
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .paired_reach import (
    PairedReachReport,
    load_paired_reach,
    paired_policy_deltas,
    paired_policy_distance,
    paired_selection_summary,
)
from .reach_report import board_changes
from .reach_report_dialog import ReachTableView, _board, _line
from .report_filter_job import BACKGROUND_FILTER_ROWS, ReportFilterController
from .strategy_generation import require_output_outside_publications

HEADERS = (
    "Board",
    "Actor",
    "Line",
    "Baseline exposure",
    "Scenario exposure",
    "Baseline lock",
    "Scenario lock",
    "Policy TV",
)


def _exposure(evidence: dict[str, Any] | None) -> float | None:
    if evidence is None:
        return None
    return float(evidence["chance"] * evidence["reach"] * evidence["bet_probability"])


def _cells(row: dict[str, Any]) -> tuple[Any, ...]:
    key = row["key"]
    return (
        _board(key["board"]),
        key["actor"],
        _line(key),
        _exposure(row.get("baseline")),
        _exposure(row.get("scenario")),
        (row.get("baseline") or {}).get("lock", "Missing"),
        (row.get("scenario") or {}).get("lock", "Missing"),
        paired_policy_distance(row),
    )


def _study_detail(
    name: str, study: dict[str, Any], evidence: dict[str, Any] | None, actions: list[str], unit: str
) -> str:
    heading = f"{name} · {study['generation']}"
    if evidence is None:
        return f"{heading}\nDecision evidence unavailable."
    frequencies, evs = evidence.get("frequencies"), evidence.get("ev")
    exposure = float(evidence["chance"] * evidence["reach"] * evidence["bet_probability"])
    lines = [
        heading,
        (
            f"Board chance {evidence['chance']:.6g} · decision reach {evidence['reach']:.6g} · "
            f"exact bet probability {evidence['bet_probability']:.6g}"
        ),
        f"Exposure {exposure:.6g} · reported lock {evidence['lock']}",
    ]
    if evidence.get("reason"):
        lines.append(f"Lock reason: {evidence['reason']}")
    for index, action in enumerate(actions):
        frequency = "Unavailable" if frequencies is None else f"{frequencies[index]:.1%}"
        ev = "Unavailable" if evs is None else f"{evs[index]:.6g} {unit}"
        lines.append(f"{action} · frequency {frequency} · conditional EV {ev}")
    return "\n".join(lines)


def paired_decision_detail(report: PairedReachReport, index: int) -> str:
    row, document = report.rows[index], report.document
    key = row["key"]
    lines = [
        f"Board {_board(key['board'])} · actor {key['actor']}",
        f"Line {_line(key)}",
        f"Utility {document['utility']} · averaging {document['averaging']}",
        "Reported evidence is descriptive. Sampling status is not supplied by this schema.",
    ]
    for study in ("baseline", "scenario"):
        lines.append(_study_detail(study.title(), document[study], row.get(study), key["actions"], document["utility"]))
    deltas = paired_policy_deltas(row)
    if deltas is None:
        lines.append("Policy comparison unavailable. Both frequency vectors are required.")
    else:
        distance = paired_policy_distance(row)
        lines.append(
            f"Policy total variation {distance:.1%} · scenario minus baseline (percentage points)\n"
            + " · ".join(f"{action} {delta * 100:+.1f}" for action, delta in zip(key["actions"], deltas, strict=True))
        )
    return "\n\n".join(lines)


class PairedModel(QAbstractTableModel):
    def __init__(self, report: PairedReachReport, parent: QWidget) -> None:
        super().__init__(parent)
        self.report = report

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(self.report.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return HEADERS[section]
        return None

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.UserRole):
            return None
        value = _cells(self.report.rows[index.row()])[index.column()]
        if role == Qt.ItemDataRole.UserRole:
            return -1 if value is None else value
        return "Unavailable" if value is None else f"{value:.6g}" if isinstance(value, float) else value


def _family_key(key: dict[str, Any]) -> tuple[Any, ...]:
    """Identify river siblings within the same turn and decision context."""
    return (
        tuple(key["board"][:4]),
        tuple(tuple(action) for action in key["prefix"]),
        key["actor"],
        tuple(key["actions"]),
    )


@dataclass(frozen=True)
class PairedFilters:
    actor: int | None = None
    change: str = ""
    search: str = ""
    family: tuple[Any, ...] | None = None
    distance: float | None = None

    def _matches_distance(self, record: dict[str, Any]) -> bool:
        if self.distance is None:
            return True
        distance = paired_policy_distance(record)
        if self.distance < 0:
            return distance is None
        return distance is not None and distance + 1e-12 >= self.distance

    def _matches_search(self, record: dict[str, Any]) -> bool:
        terms = self.search.casefold().split()
        if not terms:
            return True
        text = " ".join(str(value) for value in _cells(record)).casefold()
        return all(term in text for term in terms)

    def matches(self, record: dict[str, Any]) -> bool:
        key = record["key"]
        if self.actor is not None and key["actor"] != self.actor:
            return False
        if self.family is not None and _family_key(key) != self.family:
            return False
        if self.change and self.change not in board_changes(key["board"]):
            return False
        return self._matches_distance(record) and self._matches_search(record)

    def indices(self, report: PairedReachReport, cancelled: Callable[[], bool]) -> list[int]:
        result = []
        for index, row in enumerate(report.rows):
            if cancelled():
                raise InterruptedError()
            if self.matches(row):
                result.append(index)
        return result


class PairedFilter(QSortFilterProxyModel):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.filters = PairedFilters()
        self.matches: frozenset[int] | None = None

    def update_filters(
        self, actor: int | None, change: str, search: str, family: tuple[Any, ...] | None, distance: float | None = None
    ) -> None:
        self.filters = PairedFilters(actor, change, search.casefold(), family, distance)
        self.matches = None
        self.invalidateFilter()

    def install_matches(self, filters: PairedFilters, matches: frozenset[int]) -> None:
        self.filters, self.matches = filters, matches
        self.invalidateFilter()

    def filterAcceptsRow(self, row: int, parent: QModelIndex | QPersistentModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, PairedModel):
            return False
        if self.matches is not None:
            return row in self.matches
        return self.filters.matches(model.report.rows[row])


def _check_destination(report: PairedReachReport, destination: Path) -> None:
    require_output_outside_publications(destination)
    if destination.resolve() == report.path or (destination.exists() and destination.samefile(report.path)):
        raise ValueError("Choose a destination other than the source report.")


def _verify_source(report: PairedReachReport, cancelled: Callable[[], bool]) -> None:
    if not report.unchanged(cancelled):
        raise ValueError("Source changed. Reopen the report before continuing.")


def _selected_rows(
    report: PairedReachReport, indices: list[int], cancelled: Callable[[], bool]
) -> list[dict[str, Any]]:
    selected = []
    for index in dict.fromkeys(indices):
        if cancelled():
            raise InterruptedError()
        if type(index) is not int or not 0 <= index < len(report.rows):
            raise ValueError("Invalid selected row.")
        selected.append(report.rows[index])
    return selected


def _write_selection_file(result: dict[str, Any], destination: Path, cancelled: Callable[[], bool]) -> Path:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as out:
            temporary = Path(out.name)
            for i, chunk in enumerate(
                json.JSONEncoder(ensure_ascii=False, allow_nan=False, indent=2).iterencode(result)
            ):
                if i % 1024 == 0 and cancelled():
                    raise InterruptedError()
                out.write(chunk)
        return temporary
    except BaseException:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def write_paired_selection(
    report: PairedReachReport,
    path: str,
    indices: list[int],
    cancelled: Callable[[], bool],
    *,
    filters: PairedFilters | None = None,
) -> None:
    """Export supplied evidence only, checking the source before atomic publication."""
    destination = Path(path)
    _check_destination(report, destination)
    _verify_source(report, cancelled)
    result = {
        "schema": "preflop-paired-reach-selection/v1",
        "source_sha256": report.sha256,
        "source_schema": report.document["schema"],
        "certified": False,
        "assumptions": {k: v for k, v in report.document.items() if k != "rows"},
        "rows": _selected_rows(report, indices, cancelled),
        "selected_summary": paired_selection_summary(report, indices, cancelled),
    }
    if filters is not None:
        result["selection_scope"] = {"kind": "filtered_rows", "filters": asdict(filters)}
        result["selected_summary"]["scope"] = "filtered_rows"
    temporary = _write_selection_file(result, destination, cancelled)
    try:
        _verify_source(report, cancelled)
        if cancelled():
            raise InterruptedError()
        _check_destination(report, destination)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


class PairedJob(QThread):
    loaded = Signal(object)
    failed = Signal(str)
    saved = Signal()
    verified = Signal()

    def __init__(
        self,
        parent: QWidget,
        path: str,
        report: PairedReachReport | None = None,
        indices: list[int] | None = None,
        *,
        expected_sha256: str | None = None,
        inspect: bool = False,
    ) -> None:
        super().__init__(parent)
        self.path, self.report, self.indices = path, report, indices or []
        self.expected_sha256 = expected_sha256
        self.inspect = inspect

    def run(self) -> None:
        try:
            if self.inspect and self.report is not None:
                _verify_source(self.report, self.isInterruptionRequested)
                if not self.isInterruptionRequested():
                    self.verified.emit()
            elif self.report is None:
                result = load_paired_reach(self.path, self.isInterruptionRequested)
                if self.expected_sha256 is not None and result.sha256 != self.expected_sha256:
                    raise ValueError("Source changed since it was indexed. Rescan to index the new version.")
                if not self.isInterruptionRequested():
                    self.loaded.emit(result)
            else:
                write_paired_selection(self.report, self.path, self.indices, self.isInterruptionRequested)
                self.saved.emit()
        except InterruptedError:
            pass
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
            self.failed.emit(str(error))


class PairedSummaryJob(PairedJob):
    summarized = Signal(object)

    def __init__(
        self,
        parent: QWidget,
        report: PairedReachReport,
        indices: list[int] | None = None,
        filters: PairedFilters | None = None,
    ) -> None:
        super().__init__(parent, "", report, indices)
        self.filters = filters

    def run(self) -> None:
        try:
            if self.report is None:
                return
            _verify_source(self.report, self.isInterruptionRequested)
            indices = self.filters.indices(self.report, self.isInterruptionRequested) if self.filters else self.indices
            summary = paired_selection_summary(self.report, indices, self.isInterruptionRequested)
            if self.filters:
                summary["scope"] = "filtered_rows"
            _verify_source(self.report, self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.summarized.emit(summary)
        except InterruptedError:
            pass
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
            self.failed.emit(str(error))


class PairedFilteredExportJob(PairedJob):
    def __init__(self, parent: QWidget, path: str, report: PairedReachReport, filters: PairedFilters) -> None:
        super().__init__(parent, path, report)
        self.filters = filters

    def run(self) -> None:
        try:
            if self.report is None:
                return
            _verify_source(self.report, self.isInterruptionRequested)
            indices = self.filters.indices(self.report, self.isInterruptionRequested)
            write_paired_selection(self.report, self.path, indices, self.isInterruptionRequested, filters=self.filters)
            self.saved.emit()
        except InterruptedError:
            pass
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
            self.failed.emit(str(error))


def _selection_summary_text(summary: dict[str, Any], unit: str) -> str:
    scope = "Filtered rows" if summary.get("scope") == "filtered_rows" else "Selected rows"
    lines = [f"{scope} · {summary['rows']} decisions · each study uses its own exposure"]
    lines.extend(_selection_study_text(name.title(), summary[name], unit) for name in ("baseline", "scenario"))
    common = summary.get("common_reference")
    if common is not None:
        scope = "complete" if common["complete"] else "matched subset"
        lines.append(
            f"Common reference {common['reference']} · {scope} · "
            f"matched {common['matched_exposure']:.6g} / {common['reference_exposure']:.6g}"
        )
        lines.extend(
            _selection_study_text(f"{name.title()} at common exposure", common[name], unit)
            for name in ("baseline", "scenario")
        )
    return "\n".join(lines)


def _selection_study_text(name: str, study: dict[str, Any], unit: str) -> str:
    frequencies = study["frequencies"]
    evs = study["conditional_action_ev"]
    coverage = study["ev_coverage_of_policy"]
    policy_text = "Unavailable" if frequencies is None else " / ".join(f"{p:.1%}" for p in frequencies)
    ev_text = "Unavailable" if evs is None else " / ".join(f"{ev:.6g} {unit}" for ev in evs)
    coverage_text = "Unknown" if coverage is None else f"{coverage:.1%}"
    return (
        f"{name} · exposure {study['exposure']:.6g} · policy exposure {study['policy_exposure']:.6g} · "
        f"frequencies {policy_text}\nConditional EVs {ev_text} · EV coverage of policy {coverage_text}"
    )


def _summary(name: str, study: dict[str, Any]) -> str:
    frequencies = study["frequencies"]
    values = "Unavailable" if frequencies is None else " / ".join(f"{p:.1%}" for p in frequencies)
    ev = study.get("conditional_action_ev")
    ev_text = "Unavailable" if ev is None else " / ".join(f"{value:.6g}" for value in ev)
    root = study.get("root_ev")
    root_text = "Unavailable" if root is None else f"{root:.6g} ({study['root_ev_source']})"
    return (
        f"{name} · {study['generation']} · exposure {study['exposure']:.6g} · "
        f"policy exposure {study['policy_exposure']:.6g} · frequencies {values}\n"
        f"Conditional action EVs {ev_text} · reported root EV {root_text}\n"
        f"Reported locks: attempted {study['attempted_lock_exposure']:.6g}, "
        f"enforced {study['enforced_lock_exposure']:.6g}, excluded {study['excluded_lock_exposure']:.6g}"
    )


def _common_summary(common: dict[str, Any] | None, unit: str) -> str:
    if common is None:
        return "Common-reference comparison unavailable."
    scope = "complete" if common["complete"] else "matched subset only"
    lines = [
        (
            f"Common reference {common['reference']} · {scope} · "
            f"matched exposure {common['matched_exposure']:.6g} / {common['reference_exposure']:.6g}"
        )
    ]
    for name in ("baseline", "scenario"):
        study = common[name]
        frequencies = study["frequencies"]
        values = "Unavailable" if frequencies is None else " / ".join(f"{p:.1%}" for p in frequencies)
        evs = study.get("conditional_action_ev")
        ev = "Unavailable" if evs is None else " / ".join(f"{value:.6g} {unit}" for value in evs)
        lines.append(f"{name.title()} at common exposure · frequencies {values} · conditional EVs {ev}")
    return "\n".join(lines)


class PairedReachDialog(QDialog):
    """Inspect reported baseline and scenario evidence without enabling grading."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Paired river reach report")
        self.resize(1050, 650)
        self.report: PairedReachReport | None = None
        self.job: PairedJob | None = None
        self.model: PairedModel | None = None
        self.proxy: PairedFilter | None = None
        self.family: tuple[Any, ...] | None = None
        self.previous_filters: tuple[int, str, int, int] | None = None
        self.focused_index: int | None = None
        self._inspect_target: tuple[PairedReachReport, int] | None = None
        self._filter_close_pending = False
        self._pending_focus: int | None = None

        self._summary_indices: list[int] | None = None
        self._summary_filters: PairedFilters | None = None
        layout = QVBoxLayout(self)
        buttons = QHBoxLayout()
        self.open_button = QPushButton("Open paired report…")
        self.open_button.clicked.connect(self.choose)
        self.cancel = QPushButton("Cancel operation")
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.cancel_job)
        self.export = QPushButton("Export selected…")
        self.export.setEnabled(False)
        self.export.clicked.connect(self.export_selected)
        self.inspect = QPushButton("Inspect selected…")
        self.inspect.setEnabled(False)
        self.inspect.clicked.connect(self.inspect_selected)
        self.summarize = QPushButton("Summarize selected…")
        self.summarize.setEnabled(False)
        self.summarize.clicked.connect(self.summarize_selected)
        self.summarize_filtered = QPushButton("Summarize filtered…")
        self.summarize_filtered.setEnabled(False)
        self.summarize_filtered.clicked.connect(self.summarize_filtered_rows)
        self.export_filtered = QPushButton("Export filtered…")
        self.export_filtered.setEnabled(False)
        self.export_filtered.clicked.connect(self.export_filtered_rows)
        for button in (
            self.open_button,
            self.cancel,
            self.inspect,
            self.summarize,
            self.export,
            self.summarize_filtered,
            self.export_filtered,
        ):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.summary = QLabel("No report loaded.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.selection_summary = QLabel("")
        self.selection_summary.setWordWrap(True)
        layout.addWidget(self.selection_summary)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter board, actor, line or lock status")
        self.search.textChanged.connect(self.filter_changed)
        layout.addWidget(self.search)
        filters = QHBoxLayout()
        self.actor = QComboBox()
        self.actor.addItem("All actors", None)
        self.actor.addItem("Actor 0", 0)
        self.actor.addItem("Actor 1", 1)
        self.change = QComboBox()
        self.change.addItem("All board changes", "")
        for change in ("paired board", "paired", "overcard", "flush change", "straight change"):
            self.change.addItem(change, change)
        self.distance = QComboBox()
        self.distance.addItem("All policy differences", None)
        for label, value in (("TV ≥ 10%", 0.1), ("TV ≥ 25%", 0.25), ("TV ≥ 50%", 0.5), ("TV unavailable", -1.0)):
            self.distance.addItem(label, value)
        self.actor.currentIndexChanged.connect(self.filter_changed)
        self.change.currentIndexChanged.connect(self.filter_changed)
        self.distance.currentIndexChanged.connect(self.filter_changed)
        self.focus = QPushButton("Focus board family")
        self.focus.setEnabled(False)
        self.focus.clicked.connect(self.focus_family)
        self.back = QPushButton("Back to previous view")
        self.back.setEnabled(False)
        self.back.clicked.connect(self.leave_family)
        for widget in (self.actor, self.change, self.distance, self.focus, self.back):
            filters.addWidget(widget)
        layout.addLayout(filters)
        self.family_label = QLabel("")
        layout.addWidget(self.family_label)
        self.table = ReachTableView()
        self.table.setToolTip("Double-click a row or press Enter to inspect the paired decision.")
        self.table.activated.connect(self.inspect_row)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(True)
        layout.addWidget(self.table, stretch=3)
        self.raw_detail = QCheckBox("Show source JSON")
        self.raw_detail.toggled.connect(self.refresh_detail)
        layout.addWidget(self.raw_detail)
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, stretch=1)
        self.status = QLabel("Descriptive only. Reported locks and EVs are not independently certified.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.filter_controller = ReportFilterController(self)
        self.filter_controller.ready.connect(self._filter_ready)
        self.filter_controller.failed.connect(self._filter_failed)
        self.filter_controller.cancelled.connect(self._restore_applied_filters)
        self.filter_controller.busy_changed.connect(self._filter_busy_changed)

    def choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open paired reach report", "", "JSON reports (*.json);;All files (*)"
        )
        if path:
            self.load(path)

    def load(self, path: str, *, expected_sha256: str | None = None) -> None:
        if self.job is not None or self.filter_controller.busy:
            return
        self.table.setModel(None)
        if self.proxy:
            self.proxy.deleteLater()
        if self.model:
            self.model.deleteLater()
        self.report = self.model = self.proxy = None
        self.family = self.previous_filters = None
        self.focused_index = None
        self.family_label.clear()
        self.focus.setEnabled(False)
        self.back.setEnabled(False)
        self.export.setEnabled(False)
        self.summarize.setEnabled(False)
        self.summarize_filtered.setEnabled(False)
        self.export_filtered.setEnabled(False)
        self.selection_summary.clear()
        self.summary.setText("Validating report…")
        self.detail.clear()
        self.start_job(PairedJob(self, path, expected_sha256=expected_sha256))

    def start_job(self, job: PairedJob) -> None:
        self.job = job
        self.open_button.setEnabled(False)
        self.export.setEnabled(False)
        self.inspect.setEnabled(False)

        self.summarize.setEnabled(False)
        self.summarize_filtered.setEnabled(False)
        self.export_filtered.setEnabled(False)
        self.cancel.setEnabled(True)
        job.loaded.connect(self.loaded)
        job.failed.connect(self.failed)
        job.saved.connect(lambda: self.status.setText("Selected evidence exported."))
        job.verified.connect(self.inspect_verified)
        job.finished.connect(self.job_finished)
        job.start()

    def loaded(self, report: PairedReachReport) -> None:
        if self.job is None or self.job.isInterruptionRequested():
            return
        self.report = report
        self.summarize_filtered.setEnabled(True)
        self.export_filtered.setEnabled(True)
        self.status.setText(
            "Loaded snapshot · Descriptive only. Reported locks and EVs are not independently certified."
        )
        self.model = PairedModel(report, self)
        self.proxy = PairedFilter(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(Qt.ItemDataRole.UserRole)
        self.filter_changed()
        self.table.setModel(self.proxy)
        self.table.selectionModel().selectionChanged.connect(self.selection_changed)
        doc = report.document
        actions = report.rows[0]["key"]["actions"] if report.rows else []
        self.summary.setText(
            f"All supplied rows · {doc['utility']} · {doc['averaging']} · actions {', '.join(actions) or 'unknown'}\n"
            f"{_summary('Baseline', doc['baseline'])}\n{_summary('Scenario', doc['scenario'])}\n"
            f"Warnings: {', '.join(doc['warnings']) or 'none'}\n"
            f"{_common_summary(doc.get('common_reference'), doc['utility'])}"
        )

    def selection_changed(self, *_: Any) -> None:
        indices = self.selected_indices()
        if self.filter_controller.busy:
            self.export.setEnabled(False)
            self.inspect.setEnabled(False)
            self.summarize.setEnabled(False)
            self.focus.setEnabled(False)
            return
        self.selection_summary.clear()
        self.summarize.setEnabled(bool(indices) and self.job is None)
        self.export.setEnabled(bool(indices) and self.job is None)
        self.inspect.setEnabled(len(indices) == 1 and self.job is None)
        self.focus.setEnabled(len(indices) == 1 and self.family is None and self.job is None)
        self.refresh_detail()

    def refresh_detail(self, *_: Any) -> None:
        indices = self.selected_indices()
        if self.report is None or not indices:
            self.detail.clear()
            return
        index = indices[0]
        if self.raw_detail.isChecked():
            self.detail.setPlainText(json.dumps(self.report.rows[index], ensure_ascii=False, indent=2))
        else:
            self.detail.setPlainText(paired_decision_detail(self.report, index))

    def selected_indices(self) -> list[int]:
        if self.proxy is None or self.table.selectionModel() is None:
            return []
        return [self.proxy.mapToSource(i).row() for i in self.table.selectionModel().selectedRows()]

    def filter_changed(self, *_: Any) -> None:
        if self.proxy:
            previous = self.proxy.filters
            filters = PairedFilters(
                self.actor.currentData(),
                self.change.currentData(),
                self.search.text().casefold(),
                self.family,
                self.distance.currentData(),
            )
            if self.report is not None and len(self.report.rows) >= BACKGROUND_FILTER_ROWS:
                report = self.report
                self.filter_controller.request(filters, lambda cancelled: frozenset(filters.indices(report, cancelled)))
                self.selection_summary.clear()
                return
            self.proxy.update_filters(
                self.actor.currentData(),
                self.change.currentData(),
                self.search.text(),
                self.family,
                self.distance.currentData(),
            )
            if previous != self.proxy.filters:
                self.selection_summary.clear()

    def _filter_ready(self, filters: PairedFilters, matches: frozenset[int]) -> None:
        if self.proxy is None:
            return
        self.proxy.install_matches(filters, matches)
        self.status.setText(f"Filter applied · {len(matches):,} supplied rows.")
        if self._pending_focus is not None and self.model is not None:
            index = self.proxy.mapFromSource(self.model.index(self._pending_focus, 0))
            if index.isValid():
                self.table.selectRow(index.row())
                self.table.scrollTo(index)
        self._pending_focus = None
        if filters.family is None:
            self.previous_filters = None
            self.focused_index = None

    def _restore_applied_filters(self) -> None:
        if self.proxy is None:
            return
        filters = self.proxy.filters
        for widget, value in (
            (self.actor, filters.actor),
            (self.change, filters.change),
            (self.distance, filters.distance),
        ):
            widget.blockSignals(True)
            widget.setCurrentIndex(max(0, widget.findData(value)))
            widget.blockSignals(False)
        self.search.blockSignals(True)
        self.search.setText(filters.search)
        self.search.blockSignals(False)
        self.family = filters.family
        self._pending_focus = None
        if self.family is None:
            self.previous_filters = None
            self.focused_index = None
        self.back.setEnabled(self.family is not None)
        if self.family and self.report is not None and self.focused_index is not None:
            key = self.report.rows[self.focused_index]["key"]
            self.family_label.setText(f"River family · turn board {_board(key['board'][:4])} · actor {key['actor']}")
        else:
            self.family_label.clear()
        self.status.setText("Filter cancelled. Previous view retained.")

    def _filter_failed(self, message: str) -> None:
        self._restore_applied_filters()
        self.status.setText(f"Filter unavailable: {message}")

    def _filter_busy_changed(self, busy: bool) -> None:
        self.table.setEnabled(not busy)
        self.open_button.setEnabled(not busy and self.job is None)
        self.cancel.setEnabled(busy or self.job is not None)
        if busy:
            self.status.setText("Filtering report…")
            self.summarize_filtered.setEnabled(False)
            self.export_filtered.setEnabled(False)
        else:
            self.summarize_filtered.setEnabled(self.report is not None and self.job is None)
            self.export_filtered.setEnabled(self.report is not None and self.job is None)
        self.selection_changed()
        if not busy and self._filter_close_pending:
            self._filter_close_pending = False
            self.reject()

    def focus_family(self) -> None:
        indices = self.selected_indices()
        if self.report is None or len(indices) != 1 or self.family is not None:
            return
        key = self.report.rows[indices[0]]["key"]
        self.previous_filters = (
            self.actor.currentIndex(),
            self.search.text(),
            self.change.currentIndex(),
            self.distance.currentIndex(),
        )
        self.family = _family_key(key)
        self.focused_index = indices[0]
        self._pending_focus = indices[0]
        self.actor.setCurrentIndex(0)
        self.change.setCurrentIndex(0)
        self.distance.setCurrentIndex(0)
        self.search.clear()
        self.filter_changed()
        self.family_label.setText(f"River family · turn board {_board(key['board'][:4])} · actor {key['actor']}")
        self.focus.setEnabled(False)
        self.back.setEnabled(True)
        self.restore_focused_row()

    def restore_focused_row(self) -> None:
        if self.proxy is None or self.model is None or self.focused_index is None:
            return
        index = self.proxy.mapFromSource(self.model.index(self.focused_index, 0))
        if index.isValid():
            self.table.selectRow(index.row())
            self.table.scrollTo(index)

    def leave_family(self) -> None:
        previous = self.previous_filters
        self._pending_focus = self.focused_index
        self.family = None
        if previous is not None:
            actor, search, change, distance = previous
            self.actor.setCurrentIndex(actor)
            self.change.setCurrentIndex(change)
            self.distance.setCurrentIndex(distance)
            self.search.setText(search)
        self.filter_changed()
        self.family_label.clear()
        self.back.setEnabled(False)
        self.restore_focused_row()
        if not self.filter_controller.busy:
            self.previous_filters = None
            self.focused_index = None
        self.selection_changed()

    def export_selected(self) -> None:
        indices = self.selected_indices()
        if self.report is None or not indices or self.job is not None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export selected paired evidence", "", "JSON (*.json)")
        if path:
            self.start_job(PairedJob(self, path, self.report, indices))

    def export_filtered_rows(self) -> None:
        if self.report is None or self.proxy is None or self.job is not None:
            return
        filters = self.proxy.filters
        path, _ = QFileDialog.getSaveFileName(self, "Export filtered paired evidence", "", "JSON (*.json)")
        if path:
            self.start_job(PairedFilteredExportJob(self, path, self.report, filters))

    def inspect_selected(self) -> None:
        indices = self.selected_indices()
        if self.report is None or len(indices) != 1 or self.job is not None or self.filter_controller.busy:
            return
        self._inspect_source(indices[0])

    def inspect_row(self, index: QModelIndex | QPersistentModelIndex) -> None:
        """Inspect the activated source row, including after sorting or filtering."""
        if self.proxy is None or not index.isValid() or self.job is not None or self.filter_controller.busy:
            return
        source = self.proxy.mapToSource(index)
        if source.isValid():
            self._inspect_source(source.row())

    def _inspect_source(self, index: int) -> None:
        if self.report is None or self.job is not None:
            return
        self._inspect_target = self.report, index
        self.status.setText("Verifying source before inspection…")
        self.start_job(PairedJob(self, "", self.report, inspect=True))

    def inspect_verified(self) -> None:
        target = self._inspect_target
        if self.job is None or self.job.isInterruptionRequested() or target is None:
            return
        report, index = target
        if report is self.report:
            self.status.setText(f"Source verified · SHA-256 {report.sha256}")
            dialog = QDialog(self)
            dialog.setWindowTitle("Verified paired decision · read only")
            dialog.resize(720, 480)
            layout = QVBoxLayout(dialog)
            detail = QTextEdit()
            detail.setReadOnly(True)
            detail.setPlainText(paired_decision_detail(report, index))
            layout.addWidget(detail)
            close = QPushButton("Close")
            close.clicked.connect(dialog.accept)
            layout.addWidget(close)
            dialog.exec()
            self.table.setFocus()

    def summarize_selected(self) -> None:
        indices = self.selected_indices()
        if self.report is None or not indices or self.job is not None:
            return
        self._summary_indices = indices
        self._summary_filters = None
        self.selection_summary.setText("Calculating selected evidence…")
        job = PairedSummaryJob(self, self.report, indices)
        job.summarized.connect(self.summary_ready)
        self.start_job(job)
        self.summarize.setEnabled(False)

    def summarize_filtered_rows(self) -> None:
        if self.report is None or self.proxy is None or self.job is not None or self.filter_controller.busy:
            return
        self._summary_indices = None
        self._summary_filters = self.proxy.filters
        self.selection_summary.setText("Calculating filtered evidence…")
        job = PairedSummaryJob(self, self.report, filters=self._summary_filters)
        job.summarized.connect(self.summary_ready)
        self.start_job(job)

    def summary_ready(self, summary: dict[str, Any]) -> None:
        if self.job is None or self.job.isInterruptionRequested() or self.report is None or self.filter_controller.busy:
            return
        if self._summary_filters is not None:
            if self.proxy is not None and self._summary_filters == self.proxy.filters:
                self.selection_summary.setText(_selection_summary_text(summary, self.report.document["utility"]))
        elif self._summary_indices == self.selected_indices():
            self.selection_summary.setText(_selection_summary_text(summary, self.report.document["utility"]))

    def failed(self, reason: str) -> None:
        self.status.setText(reason)
        if self.report is None:
            self.summary.setText("No report loaded.")

    def cancel_job(self) -> None:
        if self.filter_controller.busy:
            self.filter_controller.cancel()
        if self.job:
            self.job.requestInterruption()
            self.status.setText("Cancelling…")

    def job_finished(self) -> None:
        if self.job:
            # QThread.finished can arrive before native thread cleanup is complete.
            # Join before dropping the last reference, especially on Windows.
            self.job.wait()
            if self.job.isInterruptionRequested():
                self.status.setText("Operation cancelled.")
                if self.report is None:
                    self.summary.setText("No report loaded.")
            self.job.deleteLater()
            self.job = None
        self.open_button.setEnabled(not self.filter_controller.busy)
        self.cancel.setEnabled(self.filter_controller.busy)
        self.export.setEnabled(bool(self.selected_indices()) and not self.filter_controller.busy)
        self.inspect.setEnabled(len(self.selected_indices()) == 1 and not self.filter_controller.busy)
        self._inspect_target = None

        self.summarize.setEnabled(bool(self.selected_indices()) and not self.filter_controller.busy)
        self.summarize_filtered.setEnabled(self.report is not None and not self.filter_controller.busy)
        self.export_filtered.setEnabled(self.report is not None and not self.filter_controller.busy)
        if self.selection_summary.text() in ("Calculating selected evidence…", "Calculating filtered evidence…"):
            self.selection_summary.clear()
        self._summary_indices = None
        self._summary_filters = None

    def reject(self) -> None:
        if self.filter_controller.busy:
            self._filter_close_pending = True
            self.filter_controller.cancel()
            return
        if self.job:
            self.cancel_job()
            return
        super().reject()
