import json
from pathlib import Path

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QPushButton

from preflop_advisor.card_art import BUILTIN_WHITE_DECK, CARDS, CardLabel, Deck, face_filename, load_deck, paint_card
from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.config_tab import AppearancePanel
from preflop_advisor.paths import package_file

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 40"><rect x="2" y="2" width="16" height="36" fill="#ff0000"/></svg>'


@pytest.fixture
def deck_folder(tmp_path):
    folder = tmp_path / "faces"
    folder.mkdir()
    for card in CARDS:
        (folder / face_filename(card)).write_text(SVG, encoding="utf-8")
    return folder


def test_names_and_complete_inventory(qapp, deck_folder):
    assert len({face_filename(card) for card in CARDS}) == 52
    assert face_filename("Ts") == "s_10.svg"
    assert face_filename("Ac") == "c_a.svg"
    with pytest.raises(ValueError):
        face_filename("??")
    assert Deck(deck_folder).valid
    (deck_folder / "c_a.svg").unlink()
    (deck_folder / "s_10.svg").write_text("broken")
    assert set(Deck(deck_folder).invalid) == {"c_a.svg", "s_10.svg"}
    assert load_deck(str(deck_folder)) is None
    assert load_deck("") is None
    assert load_deck("builtin:missing") is None


def test_bundled_white_deck_has_complete_provenance_and_path_faces(qapp):
    pack = Path(__file__).parent.parent / "preflop_advisor" / "card-decks" / "white"
    manifest = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["artist"] == "Nicu Buculei"
    assert manifest["source"] == "https://nicubunu.ro/graphics%3Aplayingcards"
    assert manifest["license"] == "CC0-1.0"
    assert manifest["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert manifest["changes"]
    assert len(list(pack.glob("[shdc]_*.svg"))) == 52
    assert all("<text" not in path.read_text(encoding="utf-8").lower() for path in pack.glob("[shdc]_*.svg"))
    deck = load_deck(BUILTIN_WHITE_DECK)
    assert deck is not None and deck.valid


@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
def test_aspect_transparency_and_hidpi(qapp, deck_folder, dpr):
    deck = Deck(deck_folder)
    rect = QRectF(0, 0, 40, 40)
    pixmap = deck.face("As", rect, dpr)
    assert pixmap is not None
    assert pixmap.width() == round(40 * dpr)
    assert pixmap.devicePixelRatioF() == dpr
    image = pixmap.toImage()
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(image.width() // 2, image.height() // 2).red() == 255
    assert deck.face("As", rect, dpr) is pixmap
    (deck_folder / "s_a.svg").write_text("invalid")
    assert deck.face("As", rect, dpr) is None
    assert deck.face("??", rect, dpr) is None


def test_cache_bound(qapp, deck_folder):
    deck = Deck(deck_folder)
    for i in range(1, 150):
        deck.face("As", QRectF(0, 0, i, 40), 1)
    assert len(deck._cache) == 128


def test_fallback_and_accessible_card(qtbot):
    label = CardLabel()
    qtbot.addWidget(label)
    label.set_card("Kd")
    assert label.text() == label.accessibleName() == "K♦"
    assert not label.grab().isNull()
    label.set_card("")
    assert label.text() == ""
    image = QImage(30, 42, QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    paint_card(painter, QRectF(0, 0, 30, 42), "??")
    paint_card(painter, QRectF(0, 0, 30, 42), "Ah")
    painter.end()
    assert image.pixelColor(15, 5).alpha() > 0


def test_appearance_preview_and_persistence(qtbot, tmp_path, deck_folder, monkeypatch):
    config = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    monkeypatch.setattr("preflop_advisor.config_tab.QFileDialog.getExistingDirectory", lambda *args: str(deck_folder))
    panel.deck_choice.setCurrentIndex(panel.deck_choice.findData("custom"))
    assert all(card.deck is not None for card in panel.preview_cards)
    panel.collect(config)
    config.save()
    restored = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    assert restored.get("Appearance", "DeckFolder") == str(deck_folder)
    (deck_folder / "s_a.svg").unlink()
    panel.refresh()
    assert "unavailable" in panel.deck_feedback.text()
    panel.collect(config)
    assert config.get("Appearance", "DeckFolder") == str(deck_folder)
    panel.reset_deck()
    panel.collect(config)
    assert config.get("Appearance", "DeckFolder") is None


def test_bundled_deck_selection_is_previewed_and_persisted(qtbot, tmp_path):
    config = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    panel.deck_choice.setCurrentIndex(panel.deck_choice.findData(BUILTIN_WHITE_DECK))
    assert all(card.deck is not None and card.deck.valid for card in panel.preview_cards)
    panel.collect(config)
    config.save()

    restored = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    restored_panel = AppearancePanel(restored)
    qtbot.addWidget(restored_panel)
    assert restored_panel.deck_choice.currentData() == BUILTIN_WHITE_DECK
    assert all(card.deck is not None and card.deck.valid for card in restored_panel.preview_cards)
    restored_panel.reset_deck()
    restored_panel.collect(restored)
    assert restored.get("Appearance", "DeckFolder") is None


def test_canceling_folder_button_preserves_the_selected_deck(qtbot, tmp_path, monkeypatch):
    config = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    panel.set_deck_choice(BUILTIN_WHITE_DECK)
    monkeypatch.setattr("preflop_advisor.config_tab.QFileDialog.getExistingDirectory", lambda *args: "")

    button = next(item for item in panel.findChildren(QPushButton) if item.text() == "Choose deck folder…")
    button.click()

    assert panel.deck_choice.currentData() == BUILTIN_WHITE_DECK
    panel.collect(config)
    assert config.get("Appearance", "DeckFolder") == BUILTIN_WHITE_DECK


def test_rejected_folder_keeps_its_diagnostic_visible(qtbot, tmp_path, deck_folder, monkeypatch):
    (deck_folder / "c_a.svg").unlink()
    config = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    monkeypatch.setattr("preflop_advisor.config_tab.QFileDialog.getExistingDirectory", lambda *args: str(deck_folder))

    panel.deck_choice.setCurrentIndex(panel.deck_choice.findData("custom"))

    assert panel.deck_choice.currentData() == "text"
    assert panel.deck_feedback.text() == "Deck rejected: c_a.svg"


def test_deck_applies_to_all_open_views_without_redealing(qtbot, tmp_path, deck_folder, monkeypatch):
    from preflop_advisor.gui import MainWindow

    window = MainWindow(history_path=str(tmp_path / "history.sqlite"))
    qtbot.addWidget(window)
    window.configs.user_path = tmp_path / "user.ini"
    window.trainer.next_hand()
    question = window.trainer.question
    assert question is not None
    window.output.set_card_label("AsKh")
    refreshed = []
    monkeypatch.setattr(window, "on_configuration_changed", lambda: refreshed.append(True))
    panel = window.config_tab.panels["Appearance"]
    monkeypatch.setattr("preflop_advisor.config_tab.QFileDialog.getExistingDirectory", lambda *args: str(deck_folder))
    panel.deck_choice.setCurrentIndex(panel.deck_choice.findData("custom"))
    window.config_tab.save()
    assert window.trainer.table.deck is window.explorer.table.deck is window.output.card_labels_list[0].deck
    assert window.trainer.table.deck is not None
    assert window.trainer.question is question
    assert window.output.card_labels_list[0].text() == "A♠"
    assert not refreshed
    # Exercise the actual Qt drawPixmap path, not just the asset cache.
    window.trainer.table.resize(900, 480)
    assert not window.trainer.table.grab().isNull()
