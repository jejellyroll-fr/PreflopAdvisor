"""Read-only paired study of verified strategy evidence."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .strategy_knowledge import KnowledgeStudy, describe_example, load_knowledge_study

CATEGORY_LABELS = {
    "high_local_loss": "High local loss",
    "frequency_vs_ev_counterexample": "Frequency / EV disagreement",
    "near_indifference": "Near indifference",
    "high_reach": "High reach",
}


class StrategyKnowledgeDialog(QDialog):
    def __init__(self, study: KnowledgeStudy, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.study = study
        self.setWindowTitle("Strategy knowledge · paired examples")
        self.resize(820, 480)
        layout = QVBoxLayout(self)
        heading = QLabel(
            f"Verified PLO4 evidence · street {study.street_id} · acting seat {study.acting_seat}\n"
            f"Board mask {study.board_mask}\nContext {study.context_hash}\nBundle {study.bundle_digest}"
        )
        heading.setTextInteractionFlags(heading.textInteractionFlags() | Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(heading)
        self.pair_choice = QComboBox()
        for pair in study.pairs:
            self.pair_choice.addItem(
                f"{CATEGORY_LABELS[pair.first.category]} / {CATEGORY_LABELS[pair.second.category]}"
            )
        layout.addWidget(self.pair_choice)
        columns = QHBoxLayout()
        self.examples = (QTextEdit(), QTextEdit())
        for editor in self.examples:
            editor.setReadOnly(True)
            columns.addWidget(editor)
        layout.addLayout(columns)
        note = QLabel(
            "Observed associations within this exact context. Local loss is not global exploitability. "
            "These examples do not grade new hands."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.pair_choice.currentIndexChanged.connect(self.show_pair)
        self.show_pair()

    def show_pair(self) -> None:
        index = self.pair_choice.currentIndex()
        if index < 0:
            return
        pair = self.study.pairs[index]
        for editor, example in zip(self.examples, (pair.first, pair.second)):
            editor.setPlainText(
                f"{CATEGORY_LABELS[example.category]}\n\n{describe_example(example, self.study.actions)}"
            )


def open_strategy_knowledge(parent: QWidget) -> None:
    filename, _ = QFileDialog.getOpenFileName(parent, "Open strategy knowledge bundle", "", "JSON files (*.json)")
    if not filename:
        return
    try:
        study = load_knowledge_study(Path(filename))
    except (OSError, UnicodeError, ValueError) as error:
        QMessageBox.warning(parent, "Cannot open strategy knowledge", str(error))
        return
    if not study.pairs:
        QMessageBox.information(
            parent, "Strategy knowledge", "No distinct positive-reach examples with EV are available."
        )
        return
    dialog = StrategyKnowledgeDialog(study, parent)
    dialog.exec()
