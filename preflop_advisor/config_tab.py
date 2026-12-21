#!/usr/bin/env python3
"""The Configuration tab.

Three facts the application already knows -- which codes a sim contains, which
of them it can decode, which sims answer -- used to be invisible: the README
ended up telling the user to "figure it out by yourself" from the range files.
This tab is where they stop being invisible.

It edits the user layer of :class:`~preflop_advisor.config_store.LayeredConfig`,
the only file the application writes. Every change is staged in memory and
committed with **Save**; a section's **Reset** drops that section's keys from
the user file so the shipped preset takes over again. Editing the shipped
``config.ini`` directly is never done -- saving here only ever touches the user
file, which is why the preset keeps its comments and its sample trees.
"""

import logging
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .card_art import BUILTIN_DECKS, BUILTIN_WHITE_DECK, CardLabel, Deck, load_deck
from .config_store import LayeredConfig, next_table_key
from .paths import inspect_range_folder, resolve_range_folder, validate_tree
from .sizings import sizing_for_code
from .table_skin import BUILTIN_AURORA_SKIN, TableSkin, load_skin
from .table_state import Seat, TableState
from .theme import ACCENT, EV_NEGATIVE, EV_POSITIVE, TEXT_MUTED, TEXT_PRIMARY, TEXT_SECONDARY
from .trainer_table import CHIP_MODES, TrainerTable
from .tree_selector import kind_of

logger = logging.getLogger(__name__)


class _Field:
    """A labelled value a panel reads from and writes to the layered config."""

    def __init__(self, section: str, key: str, label: str, kind: str = "text", help_text: str = "") -> None:
        self.section = section
        self.key = key
        self.label = label
        self.kind = kind  # "text" | "long_text" | "int" | "bool" | "enum"
        self.help_text = help_text
        self.choices: list[str] = []
        self._edit: QLineEdit | QComboBox | None = None
        self._reset: QPushButton | None = None
        self._config: LayeredConfig | None = None

    def build(self, config: LayeredConfig) -> QWidget:
        self._config = config
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(2)

        row = QHBoxLayout()
        row.setSpacing(8)

        lbl = QLabel(self.label)
        lbl.setMinimumWidth(150)
        lbl.setStyleSheet(f"font-weight: 500; color: {TEXT_PRIMARY}; font-size: 12px;")
        row.addWidget(lbl)

        current = config.get(self.section, self.key, "")
        if self.kind == "bool":
            self._edit = QComboBox()
            self._edit.addItems(["yes", "no"])
            self._edit.setCurrentText(str(current or "no").lower())
            self._edit.setFixedWidth(100)
            row.addWidget(self._edit)
        elif self.kind == "enum":
            self._edit = QComboBox()
            self._edit.addItems(self.choices)
            if current in self.choices:
                self._edit.setCurrentText(current)
            self._edit.setMinimumWidth(140)
            row.addWidget(self._edit)
        else:
            self._edit = QLineEdit(str(current or ""))
            if self.kind == "int":
                self._edit.setFixedWidth(90)
            elif self.kind == "long_text":
                self._edit.setMinimumWidth(360)
                self._edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            else:
                self._edit.setMinimumWidth(260)
                self._edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row.addWidget(self._edit)

        self._reset = QPushButton("Reset")
        self._reset.setFixedWidth(65)
        self._update_reset_button()
        self._reset.clicked.connect(self._do_reset)
        row.addWidget(self._reset)
        row.addStretch(1)

        def _on_change(*_args: Any) -> None:
            self._update_reset_button()

        if isinstance(self._edit, QLineEdit):
            self._edit.textChanged.connect(_on_change)
        elif isinstance(self._edit, QComboBox):
            self._edit.currentTextChanged.connect(_on_change)

        layout.addLayout(row)

        if self.help_text:
            help_lbl = QLabel(self.help_text)
            help_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; margin-left: 158px;")
            help_lbl.setWordWrap(True)
            layout.addWidget(help_lbl)

        return container

    def _update_reset_button(self) -> None:
        if self._reset is None or self._config is None:
            return
        preset_val = str(self._config.preset.get(self.section, self.key, fallback="") or "")
        current_val = self.value()
        is_diff = (
            preset_val.strip().lower() != current_val.strip().lower()
            if self.kind == "bool"
            else preset_val != current_val
        )
        self._reset.setEnabled(is_diff)

    def _do_reset(self) -> None:
        if self._config is None:
            return
        preset_val = str(self._config.preset.get(self.section, self.key, fallback="") or "")
        if isinstance(self._edit, QLineEdit):
            self._edit.setText(preset_val)
        elif isinstance(self._edit, QComboBox):
            idx = self._edit.findText(preset_val.lower() if self.kind == "bool" else preset_val)
            if idx >= 0:
                self._edit.setCurrentIndex(idx)
            else:
                self._edit.setCurrentIndex(0)
        self._update_reset_button()

    def value(self) -> str:
        try:
            if isinstance(self._edit, QComboBox):
                return self._edit.currentText()
            if isinstance(self._edit, QLineEdit):
                return self._edit.text().strip()
        except RuntimeError:
            return ""
        return ""


class SimEditDialog(QDialog):
    """Wizard/dialog to add or edit a simulation with automatic folder inspection."""

    def __init__(
        self,
        config: LayeredConfig,
        table_key: str = "",
        initial_data: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.table_key = table_key or next_table_key(config)
        self.is_new = not bool(table_key)
        self.setWindowTitle("Add Preflop Simulation" if self.is_new else f"Edit Simulation ({self.table_key})")
        self.setMinimumWidth(580)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(18, 18, 18, 18)

        # 1. Folder picker card
        folder_group = QGroupBox("Range Folder")
        folder_layout = QVBoxLayout(folder_group)
        folder_layout.setSpacing(8)

        folder_row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("Path to folder with .rng files...")
        self.folder_edit.textChanged.connect(self._on_folder_edited)
        self.browse_btn = QPushButton("Browse Folder...")
        self.browse_btn.clicked.connect(self.browse_folder)
        folder_row.addWidget(self.folder_edit, stretch=1)
        folder_row.addWidget(self.browse_btn)
        folder_layout.addLayout(folder_row)

        self.scan_status = QLabel("Choose a folder to automatically detect game type, players, and stack size.")
        self.scan_status.setStyleSheet(f"color: {TEXT_SECONDARY}; font-size: 11px;")
        self.scan_status.setWordWrap(True)
        folder_layout.addWidget(self.scan_status)
        layout.addWidget(folder_group)

        # 2. Simulation parameters
        params_group = QGroupBox("Simulation Details")
        form = QFormLayout(params_group)
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("e.g. 6-Max 100bb (no rake)")
        form.addRow("Description / Name:", self.desc_edit)

        self.game_combo = QComboBox()
        self.game_combo.addItems(["PLO", "PLO5", "NL"])
        form.addRow("Game Type:", self.game_combo)

        self.players_combo = QComboBox()
        for p in range(2, 10):
            label = f"{p} (Heads-Up)" if p == 2 else f"{p}-Max" if p in (6, 9) else f"{p} Players"
            self.players_combo.addItem(label, p)
        form.addRow("Players:", self.players_combo)

        self.bb_edit = QLineEdit("100")
        self.bb_edit.setFixedWidth(100)
        form.addRow("Stack Size (BB):", self.bb_edit)

        self.ante_edit = QLineEdit()
        self.ante_edit.setPlaceholderText("Leave empty if no ante (e.g. 0.125)")
        self.ante_edit.setFixedWidth(180)
        form.addRow("Ante (BB):", self.ante_edit)

        self.tooltip_edit = QLineEdit()
        self.tooltip_edit.setPlaceholderText("Optional popup image name or text note")
        form.addRow("Tooltip / Notes:", self.tooltip_edit)

        layout.addWidget(params_group)

        # 3. Action buttons
        buttons_layout = QHBoxLayout()
        buttons_layout.addStretch(1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("Add Simulation" if self.is_new else "Apply Changes")
        self.save_btn.setStyleSheet(f"background-color: {ACCENT}; color: white; font-weight: bold; padding: 6px 16px;")
        self.save_btn.clicked.connect(self._validate_and_accept)
        buttons_layout.addWidget(self.cancel_btn)
        buttons_layout.addWidget(self.save_btn)
        layout.addLayout(buttons_layout)

        if initial_data:
            self._load_initial_data(initial_data)

    def browse_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Range Folder")
        if chosen:
            self.folder_edit.setText(chosen)
            self._inspect_and_autofill(chosen)

    def _on_folder_edited(self, text: str) -> None:
        folder = text.strip()
        if folder:
            self._inspect_and_autofill(folder, is_manual=True)

    def _inspect_and_autofill(self, folder: str, is_manual: bool = False) -> None:
        info = inspect_range_folder(folder, self.config.section("TreeReader"))
        if not info["valid"]:
            self.scan_status.setText(f"⚠ {info['error']}")
            self.scan_status.setStyleSheet(f"color: {EV_NEGATIVE}; font-size: 11px;")
            return

        codes_str = ", ".join(info["action_codes"])
        msg = f"✓ Detected {info['game']}, {info['players']} players, {info['bb']} BB ({len(info['action_codes'])} codes: {codes_str})"
        if info["unknown_codes"]:
            msg += f" — ⚠ Unknown codes: {', '.join(info['unknown_codes'])}"
        self.scan_status.setText(msg)
        self.scan_status.setStyleSheet(f"color: {EV_POSITIVE}; font-size: 11px;")

        if self.is_new or not self.desc_edit.text():
            self.desc_edit.setText(info["description"])

        idx = self.game_combo.findText(info["game"])
        if idx >= 0:
            self.game_combo.setCurrentIndex(idx)

        idx = self.players_combo.findData(info["players"])
        if idx >= 0:
            self.players_combo.setCurrentIndex(idx)

        self.bb_edit.setText(str(info["bb"]))
        if info["ante"]:
            self.ante_edit.setText(info["ante"])

    def _load_initial_data(self, data: dict[str, Any]) -> None:
        self.folder_edit.setText(data.get("folder", ""))
        self.desc_edit.setText(data.get("description", ""))
        idx = self.game_combo.findText(data.get("game", "PLO"))
        if idx >= 0:
            self.game_combo.setCurrentIndex(idx)
        idx = self.players_combo.findData(int(data.get("players", 2)))
        if idx >= 0:
            self.players_combo.setCurrentIndex(idx)
        self.bb_edit.setText(str(data.get("bb", 100)))
        self.ante_edit.setText(data.get("ante", ""))
        self.tooltip_edit.setText(data.get("tooltip", ""))

    def get_result(self) -> dict[str, Any]:
        return {
            "key": self.table_key,
            "players": str(self.players_combo.currentData()),
            "bb": self.bb_edit.text().strip() or "100",
            "game": self.game_combo.currentText(),
            "folder": self.folder_edit.text().strip(),
            "description": self.desc_edit.text().strip(),
            "ante": self.ante_edit.text().strip(),
            "tooltip": self.tooltip_edit.text().strip(),
        }

    def _validate_and_accept(self) -> None:
        res = self.get_result()
        raw_val = f"{res['players']},{res['bb']},{res['game']},{res['folder']},{res['description']}"
        # The declared reader, read the way every other screen reads it. Without it a folder
        # of tables is held to the range-file check and refused with "holds no .rng files",
        # which is the one thing a table was never going to have.
        kind = kind_of(self.table_key, self.config.section("TreeInfos"))
        ok, reason = validate_tree(raw_val, bool(res["ante"]), self.config.section("TreeReader"), kind)
        if not ok:
            QMessageBox.warning(self, "Invalid Simulation", f"Cannot save this simulation:\n{reason}")
            return
        self.accept()


class _Panel(QWidget):
    """A section editor. Subclasses lay out fields and implement collect/refresh."""

    def __init__(self, config: LayeredConfig, title: str) -> None:
        super().__init__()
        self.config = config
        self._title = title
        self._fields: list[_Field] = []
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 12, 12, 12)
        self.body.setSpacing(12)
        self.build()

    def add_field(self, field: _Field) -> None:
        self._fields.append(field)
        self.body.addWidget(field.build(self.config))

    def add_field_to_layout(self, field: _Field, layout: QVBoxLayout) -> None:
        self._fields.append(field)
        layout.addWidget(field.build(self.config))

    def collect(self, config: LayeredConfig) -> None:
        for field in self._fields:
            val = field.value()
            config.set(field.section, field.key, val)

    def refresh(self) -> None:
        def _clear(layout: QLayout) -> None:
            while layout.count():
                item = layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.deleteLater()
                child = item.layout()
                if child is not None:
                    _clear(child)

        _clear(self.body)
        self._fields = []
        self.build()

    def build(self) -> None:  # pragma: no cover
        raise NotImplementedError


class AppearancePanel(_Panel):
    """Choose text, licensed bundled, or local card artwork."""

    def __init__(self, config: LayeredConfig) -> None:
        super().__init__(config, "Appearance")

    def build(self) -> None:
        self._load_deck_choice()
        self._build_deck_picker()
        self._build_deck_preview()
        self._build_skin_picker()
        self._build_chip_picker()
        self._build_table_preview()
        self.body.addStretch(1)
        self.update_deck_label()
        self.preview_deck()
        self.preview_skin()

    def _load_deck_choice(self) -> None:
        stored = self.config.get("Appearance", "DeckFolder", "") or ""
        if stored in BUILTIN_DECKS:
            self._deck_choice_source = stored
            self._custom_deck_folder = ""
        elif stored:
            self._deck_choice_source = "custom"
            self._custom_deck_folder = stored
        else:
            self._deck_choice_source = "text"
            self._custom_deck_folder = ""

    def _build_deck_picker(self) -> None:
        self.body.addWidget(QLabel("Card faces"))
        self.deck_choice = QComboBox()
        self.deck_choice.setAccessibleName("Card deck")
        self.deck_choice.addItem("Built-in text cards", "text")
        self.deck_choice.addItem(BUILTIN_DECKS[BUILTIN_WHITE_DECK], BUILTIN_WHITE_DECK)
        self.deck_choice.addItem("Choose a local folder…", "custom")
        self.deck_choice.setCurrentIndex(self.deck_choice.findData(self._deck_choice_source))
        self.deck_choice.currentIndexChanged.connect(self.change_deck_choice)
        self.deck_folder = QLineEdit()
        self.deck_folder.setReadOnly(True)
        self.deck_folder.setAccessibleName("Selected card deck")
        row = QHBoxLayout()
        row.addWidget(self.deck_choice)
        row.addWidget(self.deck_folder, 1)
        browse = QPushButton("Choose deck folder…")
        browse.clicked.connect(lambda _checked=False: self.browse_deck())
        reset = QPushButton("Use text cards")
        reset.clicked.connect(self.reset_deck)
        row.addWidget(browse)
        row.addWidget(reset)
        self.body.addLayout(row)
        self.deck_feedback = QLabel()
        self.deck_feedback.setWordWrap(True)
        self.body.addWidget(self.deck_feedback)

    def _build_deck_preview(self) -> None:
        preview = QHBoxLayout()
        self.preview_cards: list[CardLabel] = []
        for card in ("As", "Kh", "Qd", "Jc", "Ts"):
            label = CardLabel()
            label.setFixedSize(30, 42)
            label.set_card(card)
            self.preview_cards.append(label)
            preview.addWidget(label)
        preview.addStretch(1)
        self.body.addLayout(preview)
        note = QLabel(
            "Select a complete FPDB-format folder containing 52 SVG faces. "
            "The five-card preview uses the same renderer as the table. "
            "Save applies the choice; Revert discards it."
        )
        note.setWordWrap(True)
        self.body.addWidget(note)

    def _build_skin_picker(self) -> None:
        self.body.addWidget(QLabel("Table skin"))
        self.skin_folder = QLineEdit(self.config.get("Appearance", "SkinFolder", "") or "")
        self.skin_folder.setReadOnly(True)
        self.skin_folder.setPlaceholderText("Built-in table")
        self.skin_folder.setAccessibleName("Table skin folder")
        skin_row = QHBoxLayout()
        self.skin_choice = QComboBox()
        self.skin_choice.setAccessibleName("Table skin choice")
        self.skin_choice.addItem("Built-in table", "")
        bundled_skin = BUILTIN_AURORA_SKIN
        self.skin_choice.addItem("Aurora (bundled)", bundled_skin)
        self.skin_choice.addItem("Local folder…", "custom")
        selected_skin = self.skin_folder.text()
        self._custom_skin_folder = selected_skin if selected_skin and selected_skin != bundled_skin else ""
        selected_index = 1 if selected_skin == bundled_skin else 2 if selected_skin else 0
        self.skin_choice.setCurrentIndex(selected_index)
        self.skin_folder.setVisible(selected_index == 2)
        self.skin_choice.currentIndexChanged.connect(self.change_skin_choice)
        skin_row.addWidget(self.skin_choice, 1)
        skin_row.addWidget(self.skin_folder, 1)
        browse_skin = QPushButton("Choose skin folder…")
        browse_skin.clicked.connect(self.browse_skin)
        reset_skin = QPushButton("Use built-in table")
        reset_skin.clicked.connect(self.reset_skin)
        skin_row.addWidget(browse_skin)
        skin_row.addWidget(reset_skin)
        self.body.addLayout(skin_row)
        self.skin_feedback = QLabel()
        self.skin_feedback.setWordWrap(True)
        self.body.addWidget(self.skin_feedback)

    def _build_chip_picker(self) -> None:
        chip_row = QHBoxLayout()
        chip_row.addWidget(QLabel("Chips"))
        self.chip_display = QComboBox()
        self.chip_display.setAccessibleName("Chip display")
        for mode, title in zip(CHIP_MODES, ("Off", "Total pot", "Seat commitments (including antes)")):
            self.chip_display.addItem(title, mode)
        index = self.chip_display.findData(self.config.get("Appearance", "ChipDisplay", "pot"))
        self.chip_display.setCurrentIndex(index if index >= 0 else 1)
        chip_row.addWidget(self.chip_display, 1)
        self.body.addLayout(chip_row)

    def _build_table_preview(self) -> None:
        self.table_preview = TrainerTable()
        self.table_preview.set_chip_mode(self.chip_display.currentData())
        self.chip_display.currentIndexChanged.connect(self.preview_chips)
        self.table_preview.setMaximumHeight(300)
        self.table_preview.show_state(
            TableState(
                [
                    Seat("UTG", 100, 0, "Fold", folded=True),
                    Seat("MP", 96.5, 3.5, "Raise"),
                    Seat("CO", 100, 0, "", hero=True),
                    Seat("BU", 100, 0, "", button=True),
                    Seat("SB", 99.5, 0.5, ""),
                    Seat("BB", 99, 1, ""),
                ],
                5,
                3.5,
            ),
            "AsKhQdJcTs",
        )
        self.body.addWidget(self.table_preview)
        self.table_preview.set_chip_mode(self.chip_display.currentData())
        self.chip_display.currentIndexChanged.connect(self.preview_chips)

    def preview_chips(self, _index: int) -> None:
        self.table_preview.set_chip_mode(self.chip_display.currentData())

    def browse_skin(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose table skin", self.skin_folder.text())
        if folder:
            skin = load_skin(folder)
            if skin is None:
                self.skin_feedback.setText("Skin rejected: no usable SVG layers.")
                return
            self._custom_skin_folder = folder
            self.skin_folder.setVisible(True)
            self.skin_folder.setText(folder)
            self.skin_choice.blockSignals(True)
            self.skin_choice.setCurrentIndex(2)
            self.skin_choice.blockSignals(False)
            self.preview_skin(skin)

    def change_skin_choice(self, _index: int) -> None:
        selected = str(self.skin_choice.currentData() or "")
        if selected == "custom":
            self.skin_folder.setVisible(True)
            if self._custom_skin_folder:
                self.skin_folder.setText(self._custom_skin_folder)
                self.preview_skin()
            else:
                self.skin_folder.clear()
                self.preview_skin()
                self.skin_feedback.setText("Choose a local folder with the separate folder button.")
            return
        self.skin_folder.setVisible(False)
        self.skin_folder.setText(selected)
        self.preview_skin()

    def reset_skin(self) -> None:
        self._custom_skin_folder = ""
        self.skin_choice.setCurrentIndex(0)
        self.skin_folder.clear()
        self.preview_skin()

    def preview_skin(self, skin: TableSkin | None = None) -> None:
        folder = self.skin_folder.text()
        skin = skin or load_skin(folder)
        self.table_preview.set_skin(skin)
        if folder and skin is None:
            self.skin_feedback.setText("Saved skin unavailable; using built-in table. The saved path is retained.")
        elif skin:
            suffix = "; invalid: " + ", ".join(skin.invalid) if skin.invalid else ""
            source = "Aurora bundled skin" if self.skin_folder.text() == BUILTIN_AURORA_SKIN else "Local skin"
            self.skin_feedback.setText(source + ": " + ", ".join(sorted(skin.layers)) + suffix)
        else:
            self.skin_feedback.setText("Built-in table")

    def selected_deck_value(self) -> str:
        if self._deck_choice_source == "custom":
            return self._custom_deck_folder
        return "" if self._deck_choice_source == "text" else self._deck_choice_source

    def update_deck_label(self) -> None:
        if self._deck_choice_source == "custom":
            self.deck_folder.setText(self._custom_deck_folder)
        elif self._deck_choice_source == "text":
            self.deck_folder.clear()
        else:
            self.deck_folder.setText(BUILTIN_DECKS.get(self._deck_choice_source, "Unknown bundled deck"))

    def set_deck_choice(self, source: str) -> None:
        blocked = self.deck_choice.blockSignals(True)
        self.deck_choice.setCurrentIndex(self.deck_choice.findData(source))
        self.deck_choice.blockSignals(blocked)
        self._deck_choice_source = source
        self.update_deck_label()
        self.preview_deck()

    def change_deck_choice(self, index: int) -> None:
        source = str(self.deck_choice.itemData(index))
        if source == "custom":
            if self._custom_deck_folder:
                self._deck_choice_source = "custom"
                self.update_deck_label()
                self.preview_deck()
            else:
                previous = self._deck_choice_source
                self.set_deck_choice(previous)
                self.deck_feedback.setText("Use Choose deck folder… to select local SVG faces.")
            return
        self._deck_choice_source = source
        self.update_deck_label()
        self.preview_deck()

    def browse_deck(self, previous: str | None = None) -> None:
        start = self._custom_deck_folder or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Choose card deck", start)
        if folder:
            deck = Deck(Path(folder))
            if not deck.valid:
                self.set_deck_choice(previous or self._deck_choice_source)
                self.deck_feedback.setText("Deck rejected: " + ", ".join(deck.invalid))
                return
            self._custom_deck_folder = folder
            self._deck_choice_source = "custom"
            blocked = self.deck_choice.blockSignals(True)
            self.deck_choice.setCurrentIndex(self.deck_choice.findData("custom"))
            self.deck_choice.blockSignals(blocked)
            self.update_deck_label()
            self.preview_deck(deck)
        elif previous is not None:
            self.set_deck_choice(previous)

    def reset_deck(self) -> None:
        self._custom_deck_folder = ""
        self._deck_choice_source = "text"
        blocked = self.deck_choice.blockSignals(True)
        self.deck_choice.setCurrentIndex(self.deck_choice.findData("text"))
        self.deck_choice.blockSignals(blocked)
        self.update_deck_label()
        self.preview_deck()

    def preview_deck(self, deck: Deck | None = None) -> None:
        folder = self.selected_deck_value()
        deck = deck or load_deck(folder)
        for label in self.preview_cards:
            label.set_deck(deck)
        self.table_preview.set_deck(deck)
        if self._deck_choice_source == "custom" and deck is None:
            self.deck_feedback.setText("Saved deck unavailable; using text cards. The saved path is retained.")
        elif self._deck_choice_source in BUILTIN_DECKS and deck is None:
            self.deck_feedback.setText("Bundled deck unavailable; using text cards.")
        elif self._deck_choice_source in BUILTIN_DECKS:
            self.deck_feedback.setText(BUILTIN_DECKS[self._deck_choice_source])
        else:
            self.deck_feedback.setText("Local SVG deck" if deck else "Built-in text cards")

    def collect(self, config: LayeredConfig) -> None:
        self._collect_deck(config)
        self._collect_skin(config)
        self._collect_chip_display(config)

    def _collect_deck(self, config: LayeredConfig) -> None:
        folder = self.selected_deck_value()
        if folder:
            # Previously saved missing local folders survive unrelated saves.
            if folder != config.get("Appearance", "DeckFolder", "") and load_deck(folder) is None:
                message = (
                    "The bundled White card deck is not available."
                    if folder in BUILTIN_DECKS
                    else ("Selected deck is no longer available or complete.")
                )
                raise ValueError(message)
            config.set("Appearance", "DeckFolder", folder)
        else:
            config.reset("Appearance", "DeckFolder")

    def _collect_skin(self, config: LayeredConfig) -> None:
        folder = self.skin_folder.text()
        if folder:
            if folder != config.get("Appearance", "SkinFolder", "") and load_skin(folder) is None:
                raise ValueError("Selected skin is no longer available.")
            config.set("Appearance", "SkinFolder", folder)
        else:
            config.reset("Appearance", "SkinFolder")

    def _collect_chip_display(self, config: LayeredConfig) -> None:
        mode = self.chip_display.currentData()
        if mode == "pot":
            config.reset("Appearance", "ChipDisplay")
        else:
            config.set("Appearance", "ChipDisplay", mode)


class DisplayPanel(_Panel):
    """Scalar output settings: chip convention, EV mode, tooltips, fonts."""

    def __init__(self, config: LayeredConfig) -> None:
        super().__init__(config, "Display")

    def build(self) -> None:
        calc_card = QGroupBox("Calculations & EV Display")
        calc_layout = QVBoxLayout(calc_card)
        self.add_field_to_layout(
            _Field(
                "Output",
                "ChipsPerBB",
                "Chips per BB",
                "int",
                "Conversion factor for Monker chip EVs into BB (default: 2000).",
            ),
            calc_layout,
        )
        self.add_field_to_layout(
            _Field(
                "Output",
                "AdjustFoldEV",
                "EV vs fold reference",
                "bool",
                "Show EVs relative to folding rather than absolute chip totals.",
            ),
            calc_layout,
        )
        self.body.addWidget(calc_card)

        ui_card = QGroupBox("Interface & Fonts")
        ui_layout = QVBoxLayout(ui_card)
        self.add_field_to_layout(
            _Field("TreeSelector", "ToolTips", "Show Tooltips", "bool", "Enable strategy overview popup tooltips."),
            ui_layout,
        )
        self.add_field_to_layout(
            _Field("Output", "FontSize", "Results Font Size", "int", "Base font size for the results table."),
            ui_layout,
        )
        self.add_field_to_layout(
            _Field(
                "TreeSelector",
                "FontSize",
                "Dropdown Font Size",
                "int",
                "Font size for the simulation selector dropdown.",
            ),
            ui_layout,
        )
        self.body.addWidget(ui_card)
        self.body.addStretch(1)


class ReadingPanel(_Panel):
    """Memory/speed trade-offs: cache size and the optional lookup database."""

    def __init__(self, config: LayeredConfig) -> None:
        super().__init__(config, "Reading")

    def build(self) -> None:
        perf_card = QGroupBox("Memory & Caching")
        perf_layout = QVBoxLayout(perf_card)
        self.add_field_to_layout(
            _Field(
                "TreeReader",
                "CacheSize",
                "Cache size (files)",
                "int",
                "Number of range files kept loaded in memory for fast switching.",
            ),
            perf_layout,
        )
        self.add_field_to_layout(
            _Field(
                "TreeReader",
                "UseDatabase",
                "Use SQLite Database",
                "bool",
                "Build and read an index database (preflop.db) instead of scanning .rng files directly.",
            ),
            perf_layout,
        )
        self.body.addWidget(perf_card)

        file_card = QGroupBox("Range File Format")
        file_layout = QVBoxLayout(file_card)
        ending = QLineEdit(str(self.config.get("TreeReader", "Ending", ".rng")))
        ending.setReadOnly(True)
        ending.setFixedWidth(100)

        row = QHBoxLayout()
        lbl = QLabel("File extension:")
        lbl.setMinimumWidth(150)
        lbl.setStyleSheet(f"font-weight: 500; color: {TEXT_PRIMARY}; font-size: 12px;")
        row.addWidget(lbl)
        row.addWidget(ending)
        row.addStretch(1)
        file_layout.addLayout(row)

        note = QLabel("Extension is shown read-only: Monker range exports always use .rng files.")
        note.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; margin-left: 158px;")
        note.setWordWrap(True)
        file_layout.addWidget(note)
        self.body.addWidget(file_card)

        self.body.addStretch(1)


class SeatsPanel(_Panel):
    """Seat names per table size, and which are offered in the selector."""

    def __init__(self, config: LayeredConfig) -> None:
        super().__init__(config, "Seats")

    def build(self) -> None:
        seats_card = QGroupBox("Table Seat Orders (shortest stack to button/blinds)")
        seats_layout = QVBoxLayout(seats_card)
        for key, name, desc in (
            ("Positions", "6-Max seats", "Standard 6-max table seating order"),
            ("Positions7", "7-Max seats", "7-handed table seating order"),
            ("Positions8", "8-Max seats", "8-handed table seating order"),
            ("Positions9", "9-Max seats", "9-handed full ring table seating order"),
        ):
            self.add_field_to_layout(
                _Field("TreeReader", key, name, "long_text", desc),
                seats_layout,
            )
        self.body.addWidget(seats_card)

        sel_card = QGroupBox("Position Selector Options")
        sel_layout = QVBoxLayout(sel_card)
        self.add_field_to_layout(
            _Field(
                "PositionSelector",
                "PositionList",
                "Selector Buttons",
                "long_text",
                "List of all seat buttons shown in the top selector band.",
            ),
            sel_layout,
        )
        self.add_field_to_layout(
            _Field(
                "PositionSelector",
                "PositionInactive",
                "Inactive Seats",
                "text",
                "Comma-separated seats to disable by default.",
            ),
            sel_layout,
        )
        self.add_field_to_layout(
            _Field(
                "PositionSelector",
                "DefaultPosition",
                "Default Index",
                "int",
                "Index of the position selected on startup (0 = overview X).",
            ),
            sel_layout,
        )
        self.body.addWidget(sel_card)
        self.body.addStretch(1)


#: How many action codes the Sizings panel lays out per line, and the grid cells each takes:
#: its label, its field and its Reset button.
CODES_PER_LINE = 4
CELLS_PER_CODE = 3
#: The ``[TreeReader]`` keys that configure the reader rather than name an action code.
READER_SETTINGS = (
    "positions",
    "positions7",
    "positions8",
    "positions9",
    "raisesizelist",
    "validactions",
    "cachesize",
    "usedatabase",
    "ending",
)


class SizingsPanel(_Panel):
    """Action name -> Monker code, the order they are tried, and .pot/.blinds."""

    def __init__(self, config: LayeredConfig) -> None:
        self._discovery: QTableWidget | None = None
        super().__init__(config, "Sizings")

    def build(self) -> None:
        self._fields = []
        code_keys = self._code_keys()

        grid = QGroupBox("Standard Action Codes (Name → Monker Code)")
        grid_layout = QGridLayout(grid)
        grid_layout.setHorizontalSpacing(8)
        grid_layout.setVerticalSpacing(6)
        # Several codes per line, read across: a column of one code per line ran the section
        # past the bottom of the screen, and the raise order and the scan below it with it.
        for index, key in enumerate(code_keys):
            row, column = divmod(index, CODES_PER_LINE)
            self._add_code(grid_layout, key, row, CELLS_PER_CODE * column)
        for column in range(CODES_PER_LINE):
            grid_layout.setColumnStretch(CELLS_PER_CODE * column + CELLS_PER_CODE - 1, 1)
        self.body.addWidget(grid)

        order_card = QGroupBox("Raise Order Resolution")
        order_layout = QVBoxLayout(order_card)
        order = _Field(
            "TreeReader",
            "RaiseSizeList",
            "Raise order",
            "long_text",
            "Order in which raise sizings are probed when reading trees.",
        )
        self.add_field_to_layout(order, order_layout)
        self.body.addWidget(order_card)

        scan_card = QGroupBox("Scan a Simulation Folder for Custom Sizings")
        scan_layout = QVBoxLayout(scan_card)

        scan_btn = QPushButton("Scan Range Folder...")
        scan_btn.clicked.connect(self.scan)
        scan_layout.addWidget(scan_btn)

        self._discovery = QTableWidget(0, 3)
        self._discovery.setHorizontalHeaderLabels(["Action Code", "Recognized?", "Declaration Recommendation"])
        self._discovery.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._discovery.setMinimumHeight(140)
        scan_layout.addWidget(self._discovery)
        self.body.addWidget(scan_card)

        self.body.addStretch(1)

    def collect(self, config: LayeredConfig) -> None:
        """Stage every field, returning an emptied one to the preset instead of saving it empty.

        An empty action code names no range file, so every tree reading through that action
        would stop: it is never a value worth keeping. Reset empties a code the user declared
        -- a name the import wizard added, with no preset value to return to -- and a field
        can be cleared by hand; either goes back to what the preset says, which for a
        user-declared name is that it does not exist.
        """
        self._require_unreferenced(config)
        for field in self._fields:
            value = field.value()
            if field.section == "TreeReader" and not value.strip():
                config.reset(field.section, field.key)
            else:
                config.set(field.section, field.key, value)

    def _require_unreferenced(self, config: LayeredConfig) -> None:
        """Refuse to remove a code a reader setting still names, before anything is staged.

        Two settings name action codes: the raise order, which the reader refuses outright
        when it names an unknown sizing -- no simulation loads -- and ``ValidActions``, whose
        unknown name silently drops that action from every node. Editing either for the user
        would change how a tree is read; saying so lets them choose.

        :raises ValueError: naming the codes and the setting that still uses them.
        """
        removed = self._codes_to_remove(config)
        for key, what in (("RaiseSizeList", "the raise order"), ("ValidActions", "ValidActions")):
            listed = self._staged(config, key)
            named = [entry.strip() for entry in listed.split(",") if entry.strip().lower() in removed]
            if named:
                raise ValueError(
                    f"{', '.join(named)} is still in {what} ({listed}). Remove it from {what} before "
                    "resetting its code, or keep the code."
                )

    def _staged(self, config: LayeredConfig, key: str) -> str:
        """A ``[TreeReader]`` setting as this save would leave it: the panel's field, else the config's."""
        field = next((field for field in self._fields if field.key.lower() == key.lower()), None)
        return field.value() if field is not None else str(config.get("TreeReader", key, "") or "")

    def _codes_to_remove(self, config: LayeredConfig) -> set[str]:
        """The user-declared codes emptied in the panel, which :meth:`collect` will remove."""
        return {
            field.key.lower()
            for field in self._fields
            if field.section == "TreeReader"
            and not field.value().strip()
            and config.preset.get(field.section, field.key, fallback=None) is None
        }

    def _code_keys(self) -> list[str]:
        """The ``[TreeReader]`` keys that name an action code, as opposed to reader settings."""
        return [key for key in self.config.keys("TreeReader") if key not in READER_SETTINGS]

    def _add_code(self, grid: QGridLayout, key: str, row: int, column: int) -> None:
        """One action code's label, field and Reset button, from ``column`` on."""
        field = _Field("TreeReader", key, key)
        self._fields.append(field)
        field._edit = QLineEdit(str(self.config.get("TreeReader", key, "")))
        field._edit.setFixedWidth(90)
        label = QLabel(f"{key}:")
        label.setBuddy(field._edit)
        field._reset = QPushButton("Reset")
        field._reset.setFixedWidth(65)
        field._reset.clicked.connect(lambda _checked=False, f=field: self._reset_field(f))
        field._edit.textChanged.connect(lambda _text, f=field: self._update_code_reset(f))
        self._update_code_reset(field)
        grid.addWidget(label, row, column, alignment=Qt.AlignmentFlag.AlignRight)
        grid.addWidget(field._edit, row, column + 1)
        grid.addWidget(field._reset, row, column + 2, alignment=Qt.AlignmentFlag.AlignLeft)

    def _reset_field(self, field: _Field) -> None:
        """Put a code back to the preset's value, which Save then drops from the user file.

        Not to an empty field: an empty override would be saved, and an action code of
        nothing names no range file, so every line through that action would stop reading.
        A code the preset does not ship has no value to go back to, and is emptied for
        :meth:`collect` to remove.
        """
        if not isinstance(field._edit, QLineEdit):
            return
        field._edit.setText(self._preset_code(field.key))
        self._update_code_reset(field)

    def _preset_code(self, key: str) -> str:
        return str(self.config.preset.get("TreeReader", key, fallback="") or "")

    def _update_code_reset(self, field: _Field) -> None:
        """Offer Reset exactly while a code differs from the preset's."""
        if field._reset is not None and isinstance(field._edit, QLineEdit):
            field._reset.setEnabled(field._edit.text() != self._preset_code(field.key))

    def scan(self) -> None:

        folder = QFileDialog.getExistingDirectory(self, "Choose a range folder")
        if not folder:
            return
        resolved = resolve_range_folder(folder) or folder
        codes: set[str] = set()
        for path in Path(resolved).glob("*.rng"):
            for part in path.stem.split("."):
                if part.isdigit():
                    codes.add(part)
        table = self._discovery
        assert table is not None
        table.setRowCount(0)
        for code in sorted(codes, key=lambda c: int(c)):
            sizing = sizing_for_code(code)
            row = table.rowCount()
            table.insertRow(row)
            table.setItem(row, 0, QTableWidgetItem(code))
            table.setItem(row, 1, QTableWidgetItem("yes" if sizing.known else "NO"))
            declared = "" if sizing.known else f"Name={code}  (declare .pot/.blinds in [TreeReader])"
            table.setItem(row, 2, QTableWidgetItem(declared))


class SimsPanel(_Panel):
    """Every sim in [TreeInfos], editable, addable and removable."""

    def __init__(self, config: LayeredConfig) -> None:
        self._current_meta_key: str | None = None
        self._loaded_tree_entries = {
            key: (
                config.get("TreeInfos", key, "") or "",
                config.tree_metadata("TreeInfos", key).get("ante", ""),
            )
            for key in config.tree_keys("TreeInfos")
        }
        super().__init__(config, "Sims")

    def build(self) -> None:
        # Table of simulations
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Key", "Description / Name", "Game", "Players", "BB", "Folder Path"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.doubleClicked.connect(self.edit_selected)
        self.populate()
        self.body.addWidget(self.table)

        # Toolbar
        controls = QHBoxLayout()
        add = QPushButton("➕ Add Sim...")
        add.setToolTip("Open wizard to select a range folder and auto-configure all simulation settings.")
        add.setStyleSheet(f"background-color: {ACCENT}; color: white; font-weight: bold;")
        add.clicked.connect(self.add_sim)

        edit = QPushButton("✏️ Edit Selected...")
        edit.setToolTip("Edit the properties of the selected simulation.")
        edit.clicked.connect(self.edit_selected)

        remove = QPushButton("🗑️ Remove Selected")
        remove.setToolTip("Remove this simulation from your configuration.")
        remove.clicked.connect(self.remove_selected)

        controls.addWidget(add)
        controls.addWidget(edit)
        controls.addWidget(remove)
        controls.addStretch(1)
        self.body.addLayout(controls)

        self.feedback = QLabel("")
        self.feedback.setStyleSheet(f"color: {TEXT_SECONDARY}; font-size: 11px;")
        self.feedback.setWordWrap(True)
        self.body.addWidget(self.feedback)

        # Selected sim quick meta
        meta = QGroupBox("Selected Simulation: Ante & Tooltip")
        meta_layout = QVBoxLayout(meta)
        self.ante_edit = QLineEdit()
        self.tooltip_edit = QLineEdit()
        meta_layout.addLayout(self._labelled("Ante (BB):", self.ante_edit))
        meta_layout.addLayout(self._labelled("Tooltip / Image:", self.tooltip_edit))
        self.table.itemSelectionChanged.connect(self.load_selected_meta)
        self.body.addWidget(meta)

        # Rules explanation note
        rules = QLabel(
            "A sim is saved only if: its folder resolves, it holds .rng range files, and "
            "any ante named in the description is declared. A player count that matches no "
            "seat in the files is also refused. Save reports the first sim that fails."
        )
        rules.setWordWrap(True)
        rules.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")
        self.body.addWidget(rules)

    def _labelled(self, label: str, widget: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setMinimumWidth(120)
        lbl.setStyleSheet(f"color: {TEXT_SECONDARY}; font-size: 12px;")
        row.addWidget(lbl)
        row.addWidget(widget)
        return row

    def _tree_rows(self) -> list[str]:
        return self.config.tree_keys("TreeInfos")

    def remember_current_entries(self) -> None:
        """Treat the saved simulation entries as the baseline for the next edit."""
        self._loaded_tree_entries = {
            key: (
                self.config.get("TreeInfos", key, "") or "",
                self.config.tree_metadata("TreeInfos", key).get("ante", ""),
            )
            for key in self._tree_rows()
        }

    def populate(self) -> None:
        assert self.table is not None
        self._current_meta_key = None
        self.table.setRowCount(0)
        for key in self._tree_rows():
            value = self.config.get("TreeInfos", key, "") or ""
            parts = [p.strip() for p in value.split(",")]
            while len(parts) < 5:
                parts.append("")
            description = ",".join(parts[4:]).strip() if len(parts) > 4 else ""
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(key))
            self.table.setItem(row, 1, QTableWidgetItem(description))
            self.table.setItem(row, 2, QTableWidgetItem(parts[2]))
            self.table.setItem(row, 3, QTableWidgetItem(parts[0]))
            self.table.setItem(row, 4, QTableWidgetItem(parts[1]))
            self.table.setItem(row, 5, QTableWidgetItem(parts[3]))

    def add_sim(self) -> None:
        dialog = SimEditDialog(self.config, parent=self)
        dialog.browse_folder()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.get_result()
            key = data["key"]
            value = f"{data['players']},{data['bb']},{data['game']},{data['folder']},{data['description']}"
            self.config.set("TreeInfos", key, value)
            if data["ante"]:
                self.config.set("TreeInfos", f"{key}.ante", data["ante"])
            else:
                self.config.reset("TreeInfos", f"{key}.ante")
            if data["tooltip"]:
                self.config.set("TreeToolTips", key, data["tooltip"])
            else:
                self.config.reset("TreeToolTips", key)
            self.populate()
            self.feedback.setText(f"Added {key} ({data['description']}). Click 'Save' to persist.")

    def edit_selected(self) -> None:
        row = self.table.currentRow() if self.table is not None else -1
        if row < 0 or self.table is None:
            return
        key = self.table.item(row, 0).text()
        desc = self.table.item(row, 1).text()
        game = self.table.item(row, 2).text()
        players = self.table.item(row, 3).text()
        bb = self.table.item(row, 4).text()
        folder = self.table.item(row, 5).text()
        ante = self.config.tree_metadata("TreeInfos", key).get("ante", "")
        tooltip = self.config.get("TreeToolTips", key, "") or ""

        initial = {
            "key": key,
            "description": desc,
            "game": game,
            "players": players,
            "bb": bb,
            "folder": folder,
            "ante": ante,
            "tooltip": tooltip,
        }
        dialog = SimEditDialog(self.config, table_key=key, initial_data=initial, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.get_result()
            value = f"{data['players']},{data['bb']},{data['game']},{data['folder']},{data['description']}"
            self.config.set("TreeInfos", key, value)
            if data["ante"]:
                self.config.set("TreeInfos", f"{key}.ante", data["ante"])
            else:
                self.config.reset("TreeInfos", f"{key}.ante")
            if data["tooltip"]:
                self.config.set("TreeToolTips", key, data["tooltip"])
            else:
                self.config.reset("TreeToolTips", key)
            self.populate()
            self.feedback.setText(f"Updated {key} ({data['description']}).")

    def remove_selected(self) -> None:
        row = self.table.currentRow() if self.table is not None else -1
        if row < 0 or self.table is None:
            return
        key = self.table.item(row, 0).text()
        self.config.reset("TreeInfos", key)
        for meta_key in self.config.tree_metadata("TreeInfos", key):
            self.config.reset("TreeInfos", f"{key}.{meta_key}")
        self.config.reset("TreeToolTips", key)
        self.populate()
        self.feedback.setText(f"Removed {key} from your configuration.")

    def _save_current_meta(self) -> None:
        if self._current_meta_key:
            ante = self.ante_edit.text().strip()
            tooltip = self.tooltip_edit.text().strip()
            if ante:
                self.config.set("TreeInfos", f"{self._current_meta_key}.ante", ante)
            else:
                self.config.reset("TreeInfos", f"{self._current_meta_key}.ante")
            if tooltip:
                self.config.set("TreeToolTips", self._current_meta_key, tooltip)
            else:
                self.config.reset("TreeToolTips", self._current_meta_key)

    def load_selected_meta(self) -> None:
        self._save_current_meta()
        row = self.table.currentRow() if self.table is not None else -1
        if row < 0 or self.table is None:
            self._current_meta_key = None
            return
        key = self.table.item(row, 0).text()
        self._current_meta_key = key
        ante = self.config.tree_metadata("TreeInfos", key).get("ante", "")
        self.ante_edit.setText(ante)
        self.tooltip_edit.setText(self.config.get("TreeToolTips", key, "") or "")

    def collect(self, config: LayeredConfig) -> None:
        assert self.table is not None
        self._save_current_meta()
        seen: set[str] = set()
        for row in range(self.table.rowCount()):
            key = self.table.item(row, 0).text().strip()
            if not key:
                continue
            seen.add(key)
            desc = self.table.item(row, 1).text().strip()
            game = self.table.item(row, 2).text().strip()
            players = self.table.item(row, 3).text().strip()
            bb = self.table.item(row, 4).text().strip()
            folder = self.table.item(row, 5).text().strip()
            value = f"{players},{bb},{game},{folder},{desc}"

            ante_declared = bool(config.tree_metadata("TreeInfos", key).get("ante"))
            # Saving the tab must not be the thing that refuses an entry the application
            # reads: a table's folder is asked for tables, exactly as the selector asks.
            kind = kind_of(key, config.section("TreeInfos"))
            loaded_value, loaded_ante = self._loaded_tree_entries.get(key, (None, None))
            loaded_parts = [part.strip() for part in (loaded_value or "").split(",")]
            while len(loaded_parts) < 5:
                loaded_parts.append("")
            normalized_loaded_value = (
                f"{loaded_parts[0]},{loaded_parts[1]},{loaded_parts[2]},{loaded_parts[3]},"
                f"{','.join(loaded_parts[4:]).strip()}"
            )
            unchanged_row = value == normalized_loaded_value
            unchanged_ante = config.tree_metadata("TreeInfos", key).get("ante", "") == loaded_ante
            value_to_save = loaded_value if unchanged_row and loaded_value is not None else value
            if not (unchanged_row and unchanged_ante):
                ok, reason = validate_tree(value_to_save, ante_declared, config.section("TreeReader"), kind)
                if not ok:
                    raise ValueError(f"{key}: {reason}")
            config.set("TreeInfos", key, value_to_save)

        for key in self._tree_rows():
            if key not in seen:
                config.reset("TreeInfos", key)

    def refresh(self) -> None:
        self.populate()


class ConfigTab(QWidget):
    """The whole tab: a section list on the left, the chosen panel on the right."""

    #: Emitted after a successful save, so the window can redraw with the new values.
    configChanged = Signal()

    def __init__(self, config: LayeredConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.panels: dict[str, _Panel] = {}

        # Root layout: MUST be Vertical
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(14)

        # Body: Nav on left, Stack on right
        body_layout = QHBoxLayout()
        body_layout.setSpacing(16)

        self.nav = QListWidget()
        self.nav.setFixedWidth(150)
        self.stack = QStackedWidget()

        for title, panel in (
            ("Sims", SimsPanel(config)),
            ("Sizings", SizingsPanel(config)),
            ("Seats", SeatsPanel(config)),
            ("Reading", ReadingPanel(config)),
            ("Display", DisplayPanel(config)),
            ("Appearance", AppearancePanel(config)),
        ):
            item = QListWidgetItem(title)
            self.nav.addItem(item)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(panel)
            self.stack.addWidget(scroll)

            self.panels[title] = panel

        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        body_layout.addWidget(self.nav)
        body_layout.addWidget(self.stack, stretch=1)
        root_layout.addLayout(body_layout, stretch=1)

        # Footer: Status message on left, Revert / Save on right
        footer = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {TEXT_SECONDARY}; font-size: 12px;")
        footer.addWidget(self.status_label)
        footer.addStretch(1)

        revert = QPushButton("Revert")
        revert.setToolTip("Discard unsaved edits and reload the panels from the current config.")
        revert.clicked.connect(self.reload)

        save = QPushButton("Save")
        save.setStyleSheet(f"background-color: {ACCENT}; color: white; font-weight: bold; padding: 6px 18px;")
        save.setToolTip(
            "Write your overrides to the user config file. Each sim is checked first: its "
            "folder must resolve and hold .rng range files, any ante named must be declared, "
            "and the player count must match the seats the files imply. A sim that fails is "
            "reported and nothing is written."
        )
        save.clicked.connect(self.save)

        footer.addWidget(revert)
        footer.addWidget(save)
        root_layout.addLayout(footer)

    def save(self) -> None:
        # Panels stage into one shared configuration, one after another, so a refusal from a
        # later panel would otherwise leave an earlier one's edits staged in memory: Revert
        # rebuilds from that memory and could no longer discard them, and the next Save would
        # write them. A refused save stages nothing.
        before = self.config.snapshot()
        try:
            for panel in self.panels.values():
                panel.collect(self.config)
        except ValueError as error:
            self.config.restore(before)
            QMessageBox.critical(self, "Cannot save", str(error))
            return
        self.config.save()
        cast(SimsPanel, self.panels["Sims"]).remember_current_entries()
        self.configChanged.emit()
        self.status_label.setText("✓ Configuration saved successfully.")
        self.reload()

    def reload(self) -> None:
        for panel in self.panels.values():
            panel.refresh()
        self.status_label.setText("Configuration reloaded.")
