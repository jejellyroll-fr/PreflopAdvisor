"""Browse declared simulation configurations without opening their sources."""

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .config_store import LayeredConfig
from .saved_configurations import SavedConfiguration, saved_configurations


class SavedConfigurationDialog(QDialog):
    """Show configuration declarations separately from inspected artifacts."""

    def __init__(self, config: LayeredConfig, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Saved simulation configurations")
        self.resize(850, 480)
        self.config = config
        self.entries: list[SavedConfiguration] = []
        layout = QVBoxLayout(self)
        notice = QLabel(
            "Configuration declarations only. Source files, policy coverage and resume compatibility are unverified."
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search configuration, game, folder or declared metadata")
        layout.addWidget(self.search)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Configuration", "Game", "Players", "Big blind", "Folder"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        layout.addWidget(self.table)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(140)
        layout.addWidget(self.details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.search.textChanged.connect(self.refresh)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.refresh()

    def refresh(self) -> None:
        self.entries = [entry for entry in saved_configurations(self.config) if entry.matches(self.search.text())]
        self.table.setRowCount(0)
        self.details.clear()
        for row, entry in enumerate(self.entries):
            self.table.insertRow(row)
            for column, value in enumerate((entry.key, entry.game, entry.players, entry.big_blind, entry.folder)):
                self.table.setItem(row, column, QTableWidgetItem(value or "Unknown"))

    def selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows or rows[0].row() >= len(self.entries):
            self.details.clear()
            return
        entry = self.entries[rows[0].row()]
        metadata = "\n".join(f"{key}: {value}" for key, value in entry.metadata)
        self.details.setPlainText(
            f"Configuration SHA-256: {entry.digest}\nDescription: {entry.description or 'Unknown'}\n"
            f"Declared metadata:\n{metadata or 'Unknown'}"
        )
