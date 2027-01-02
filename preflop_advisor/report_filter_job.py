"""Debounced, cancellable filtering of large read-only report snapshots."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QThread, QTimer, Signal

BACKGROUND_FILTER_ROWS = 1000
FilterWork = Callable[[Callable[[], bool]], frozenset[int]]


class _FilterJob(QThread):
    result = Signal(int, object, object)
    failed = Signal(int, str)

    def __init__(self, token: int, key: object, work: FilterWork, parent: QObject) -> None:
        super().__init__(parent)
        self.token, self.key, self.work = token, key, work

    def run(self) -> None:
        try:
            rows = self.work(self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.result.emit(self.token, self.key, rows)
        except InterruptedError:
            pass
        except Exception as error:  # noqa: BLE001 - report worker failures to the owning dialog
            self.failed.emit(self.token, str(error))


class ReportFilterController(QObject):
    """Keep only the latest request and retain workers until they have stopped."""

    ready = Signal(object, object)
    failed = Signal(str)
    busy_changed = Signal(bool)
    cancelled = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.job: _FilterJob | None = None
        self.pending: tuple[int, object, FilterWork] | None = None
        self.token = 0
        self.busy = False
        self._cancelled = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._start)

    def request(self, key: object, work: FilterWork) -> None:
        self.token += 1
        self.pending = self.token, key, work
        self._cancelled = False
        if self.job:
            self.job.requestInterruption()
        if not self.busy:
            self.busy = True
            self.busy_changed.emit(True)
        self.timer.start()

    def cancel(self) -> None:
        if not self.busy:
            return
        self.token += 1
        self.pending = None
        self._cancelled = True
        self.timer.stop()
        if self.job:
            self.job.requestInterruption()
        else:
            self._idle()

    def _start(self) -> None:
        if self.job or self.pending is None:
            return
        token, key, work = self.pending
        self.pending = None
        self.job = _FilterJob(token, key, work, self)
        self.job.result.connect(self._result)
        self.job.failed.connect(self._failed)
        self.job.finished.connect(self._finished)
        self.job.start()

    def _result(self, token: int, key: object, rows: frozenset[int]) -> None:
        if token == self.token:
            self.ready.emit(key, rows)

    def _failed(self, token: int, message: str) -> None:
        if token == self.token:
            self.failed.emit(message)

    def _finished(self) -> None:
        if self.job:
            self.job.deleteLater()
            self.job = None
        if self.pending is not None:
            if not self.timer.isActive():
                self._start()
        else:
            self._idle()

    def _idle(self) -> None:
        self.busy = False
        if self._cancelled:
            self._cancelled = False
            self.cancelled.emit()
        self.busy_changed.emit(False)
