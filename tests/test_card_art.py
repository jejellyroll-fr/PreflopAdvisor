import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter

from preflop_advisor.card_art import CARDS, CardLabel, Deck, face_filename, load_deck, paint_card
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


def test_appearance_preview_and_persistence(qtbot, tmp_path, deck_folder):
    config = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    panel.deck_folder.setText(str(deck_folder))
    panel.preview_deck()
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
    panel.deck_folder.setText(str(deck_folder))
    window.config_tab.save()
    assert window.trainer.table.deck is window.explorer.table.deck is window.output.card_labels_list[0].deck
    assert window.trainer.table.deck is not None
    assert window.trainer.question is question
    assert window.output.card_labels_list[0].text() == "A♠"
    assert not refreshed
    # Exercise the actual Qt drawPixmap path, not just the asset cache.
    window.trainer.table.resize(900, 480)
    assert not window.trainer.table.grab().isNull()
