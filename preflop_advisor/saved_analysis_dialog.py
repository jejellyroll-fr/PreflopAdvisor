"""Browse locally indexed analysis reports from the Simulations tab."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .config_store import LayeredConfig
from .poker_eval_analysis import inspect_analysis_jsonl
from .reach_report import load_reach_report
from .reach_report_dialog import ReachReportDialog
from .saved_analysis_catalog import (
    SavedAnalysis,
    save_analysis,
    saved_analyses,
    saved_from_inspection,
    saved_from_reach,
)


class AnalysisIndexJob(QThread):
    completed = Signal(object, object)
    failed = Signal(str)

    def __init__(self, path: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.path = path

    def run(self) -> None:
        try:
            if Path(self.path).suffix.lower() == ".json":
                report = load_reach_report(self.path, cancelled=self.isInterruptionRequested)
                if not self.isInterruptionRequested():
                    self.completed.emit(saved_from_reach(report), ())
                return
            inspection = inspect_analysis_jsonl(self.path, cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                return
            self.completed.emit(saved_from_inspection(inspection), inspection.action_descriptors)
        except InterruptedError:
            return
        except (OSError, ValueError) as error:
            self.failed.emit(str(error))


class SavedAnalysisDialog(QDialog):
    """Index only files explicitly selected by the user; retain older revisions."""

    def __init__(self, config: LayeredConfig, parent: QWidget) -> None:
        super().__init__(parent)
        self.config = config
        self.job: AnalysisIndexJob | None = None
        self.operation = ""
        self.target: SavedAnalysis | None = None
        self.entries: dict[str, SavedAnalysis] = {}
        self.setWindowTitle("Saved analysis reports")
        self.resize(1050, 550)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by context, board, source, policy or location")
        self.search.textChanged.connect(self.refresh)
        layout.addWidget(self.search)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Context", "Report", "Rows / EV", "Location status", "File"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setSortingEnabled(True)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        for label, action in (
            ("Index file…", self.index_file),
            ("Inspect", self.inspect_selected),
            ("Rescan", self.rescan),
            ("Relocate…", self.relocate),
        ):
            button = QPushButton(label)
            button.clicked.connect(action)
            buttons.addWidget(button)
        self.cancel = QPushButton("Cancel scan")
        self.cancel.clicked.connect(self.cancel_scan)
        self.cancel.setEnabled(False)
        buttons.addWidget(self.cancel)
        layout.addLayout(buttons)
        self.status = QLabel("Reports are read only. Select a file to index it.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh()

    def refresh(self) -> None:
        terms = self.search.text().lower().split()
        entries = [entry for entry in saved_analyses(self.config) if all(t in entry.searchable() for t in terms)]
        self.entries = {entry.key: entry for entry in entries}
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            dimensions = ", ".join(f"{key}={value}" for key, value in entry.dimensions.items())
            for column, value in enumerate(
                (
                    dimensions,
                    entry.artifact_sha256[:16],
                    f"{entry.rows} / {entry.rows_with_ev}",
                    entry.location_status,
                    entry.path,
                )
            ):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, entry.key)
                self.table.setItem(row, column, item)
        self.table.setSortingEnabled(True)

    def selected(self) -> SavedAnalysis | None:
        items = self.table.selectedItems()
        return self.entries.get(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    def index_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Index analysis", "", "Analysis reports (*.jsonl *.json);;All files (*)"
        )
        if path:
            self.start_scan(path, "index", None)

    def inspect_selected(self) -> None:
        entry = self.selected()
        if entry:
            if entry.kind == "reach report":
                ReachReportDialog(self, entry.path, entry.artifact_sha256).exec()
                return
            self.start_scan(entry.path, "inspect", entry)

    def rescan(self) -> None:
        entry = self.selected()
        if entry:
            self.start_scan(entry.path, "index", None)

    def relocate(self) -> None:
        entry = self.selected()
        if entry is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Locate the same analysis", "", "Analysis reports (*.jsonl *.json);;All files (*)"
        )
        if path:
            self.start_scan(path, "relocate", entry)

    def start_scan(self, path: str, operation: str, target: SavedAnalysis | None) -> None:
        if self.job is not None:
            return
        self.operation, self.target = operation, target
        self.job = AnalysisIndexJob(path, self)
        self.job.completed.connect(self.scan_completed)
        self.job.failed.connect(self.scan_failed)
        self.job.finished.connect(self.scan_finished)
        self.status.setText("Validating analysis…")
        self.cancel.setEnabled(True)
        self.job.start()

    def scan_completed(self, entry: SavedAnalysis, actions: tuple[str, ...]) -> None:
        if self.job is None or self.job.isInterruptionRequested():
            return
        if (
            self.operation in {"inspect", "relocate"}
            and self.target is not None
            and entry.artifact_sha256 != self.target.artifact_sha256
        ):
            self.status.setText("The file differs from the indexed report. Rescan to add a new revision.")
            return
        if self.operation == "inspect":
            self.status.setText(
                f"Validated report · {entry.rows} rows · actions: {', '.join(actions)} · {entry.context_status}. Diagnostic only."
            )
        else:
            old_key = self.target.key if self.operation == "relocate" and self.target else None
            save_analysis(self.config, entry, old_key)
            self.refresh()
            self.status.setText("Analysis indexed.")

    def scan_failed(self, message: str) -> None:
        self.status.setText(f"Analysis unavailable: {message}")

    def scan_finished(self) -> None:
        if self.job is not None:
            if self.job.isInterruptionRequested():
                self.status.setText("Scan cancelled.")
            self.job.deleteLater()
            self.job = None
        self.cancel.setEnabled(False)

    def cancel_scan(self) -> None:
        if self.job is not None:
            self.job.requestInterruption()
            self.cancel.setEnabled(False)

    def reject(self) -> None:
        if self.job is not None:
            self.cancel_scan()
            return
        super().reject()
