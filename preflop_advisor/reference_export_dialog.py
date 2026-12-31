"""Cancellable local export of a captured FPDB frequency reference."""

from __future__ import annotations

from PySide6.QtCore import QThread
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from .reference_export import ReferenceSnapshot, write_reference


class ReferenceExportJob(QThread):
    """Keep publication checks and serialization off the GUI thread."""

    def __init__(self, snapshot: ReferenceSnapshot, path: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.snapshot = snapshot
        self.path = path
        self.error: str | None = None
        self.published = False

    def run(self) -> None:
        try:
            write_reference(self.snapshot, self.path, self.isInterruptionRequested)
            self.published = True
        except InterruptedError:
            pass
        except Exception as error:  # noqa: BLE001 - report worker failures to the dialog
            self.error = str(error)


class ReferenceExportDialog(QDialog):
    """Wait for the worker to stop before closing, including on cancellation."""

    def __init__(self, snapshot: ReferenceSnapshot, path: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export frequency references")
        self.job = ReferenceExportJob(snapshot, path, self)
        layout = QVBoxLayout(self)
        self.status = QLabel("Checking publications and exporting references…")
        layout.addWidget(self.status)
        progress = QProgressBar()
        progress.setRange(0, 0)
        layout.addWidget(progress)
        self.cancel = QPushButton("Cancel export")
        self.cancel.clicked.connect(self.reject)
        layout.addWidget(self.cancel)
        self.job.finished.connect(self.accept)

    def execute(self) -> None:
        self.job.start()
        self.exec()

    def reject(self) -> None:
        if self.job.isRunning():
            self.job.requestInterruption()
            self.cancel.setEnabled(False)
            self.status.setText("Cancelling export…")
            return
        super().reject()
