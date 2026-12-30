import json
from itertools import combinations
from pathlib import Path

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.config_tab import AppearancePanel
from preflop_advisor.paths import package_file
from preflop_advisor.table_layout import TableLayout
from preflop_advisor.table_skin import BUILTIN_AURORA_SKIN, TableSkin, load_skin

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40"><rect width="80" height="40" fill="#e1c765"/></svg>'


@pytest.mark.parametrize("shape", ["ellipse", "stadium"])
@pytest.mark.parametrize("size", [(460, 260), (900, 480), (1600, 400)])
@pytest.mark.parametrize("count", range(2, 10))
@pytest.mark.parametrize("cards", [2, 4, 5])
def test_reserved_rectangles(shape, size, count, cards):
    layout = TableLayout(*size, shape)
    centres = [layout.seat_centre(i, count, 0) for i in range(count)]
    plates = tuple(layout.plate(c) for c in centres)
    occupied = plates + (layout.pot,) + layout.cards(centres[0], cards)
    bounds = QRectF(0, 0, *size)
    assert all(bounds.contains(rect) for rect in occupied)
    assert not any(a.intersects(b) for a, b in combinations(occupied, 2))
    for centre in centres:
        point = layout.dealer(centre, occupied)
        assert point is not None
        rect = QRectF(point.x() - 11, point.y() - 11, 22, 22)
        assert layout.contour.contains(rect)
        assert not any(rect.intersects(o) for o in occupied)


def test_partial_skin_validation_and_cache(qapp, tmp_path):
    (tmp_path / "table_felt.svg").write_text(SVG)
    (tmp_path / "player_frame.svg").write_text("broken")
    (tmp_path / "skin.json").write_text('{"felt_shape":"stadium"}')
    skin = TableSkin(tmp_path)
    assert skin.shape == "stadium"
    assert skin.layers == {"table_felt"}
    assert skin.invalid == ["player_frame.svg"]
    for dpr in (1, 1.5, 2):
        image = QImage(round(200 * dpr), round(100 * dpr), QImage.Format.Format_ARGB32)
        image.setDevicePixelRatio(dpr)
        image.fill(0)
        painter = QPainter(image)
        assert skin.paint(painter, "table_felt", QRectF(0, 0, 200, 100))
        assert not skin.paint(painter, "player_frame", QRectF(0, 0, 50, 20))
        painter.end()
        assert image.pixelColor(round(100 * dpr), round(50 * dpr)).name() == "#e1c765"
    (tmp_path / "table_felt.svg").write_text("broken")
    image = QImage(200, 100, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    assert not skin.paint(painter, "table_felt", QRectF(0, 0, 200, 100))
    painter.end()


def test_skin_preview_and_reset(qtbot, tmp_path):
    folder = tmp_path / "local"
    folder.mkdir()
    (folder / "skin.json").write_text("[]")
    (folder / "player_active_frame.svg").write_text(SVG)
    config = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    panel.skin_folder.setText(str(folder))
    panel.preview_skin()
    assert panel.table_preview.skin.shape == "ellipse"
    assert "skin.json" in panel.skin_feedback.text()
    assert not panel.table_preview.grab().isNull()
    panel.collect(config)
    config.save()
    assert LayeredConfig(package_file("config.ini"), tmp_path / "user.ini").get("Appearance", "SkinFolder") == str(
        folder
    )
    (folder / "player_active_frame.svg").unlink()
    panel.refresh()
    assert "unavailable" in panel.skin_feedback.text()
    panel.collect(config)
    assert config.get("Appearance", "SkinFolder") == str(folder)
    panel.reset_skin()
    panel.collect(config)
    assert config.get("Appearance", "SkinFolder") is None
    assert load_skin(str(folder)) is None
    assert load_skin("") is None


def test_skin_independent_of_hand_and_deck(qtbot, tmp_path, assume_legacy_economics_for_ui):
    from preflop_advisor.gui import MainWindow

    folder = tmp_path / "local"
    folder.mkdir()
    (folder / "table_felt.svg").write_text(SVG)
    window = MainWindow(history_path=str(tmp_path / "history.sqlite"))
    qtbot.addWidget(window)
    window.configs.user_path = tmp_path / "user.ini"
    window.trainer.next_hand()
    question = window.trainer.question
    assert question is not None
    panel = window.config_tab.panels["Appearance"]
    panel.skin_folder.setText(str(folder))
    window.config_tab.save()
    assert window.trainer.question is question
    assert window.trainer.table.skin is window.explorer.table.skin
    assert window.trainer.table.skin is not None
    assert window.trainer.table.deck is None
    assert not window.trainer.table.grab().isNull()


def test_amount_labels_keep_all_significant_digits():
    from preflop_advisor.trainer_table import amount_text

    assert amount_text(123456.78) == "123456.78"
    assert amount_text(100.0) == "100"
    assert amount_text(0.125) == "0.125"


def test_synthetic_skin_manifest_and_all_layers(qapp, tmp_path):
    folder = tmp_path / "synthetic"
    folder.mkdir()
    manifest = {"felt_shape": "ellipse", "author": "test", "source": "fixture", "license": "MIT", "changes": "none"}
    (folder / "skin.json").write_text(json.dumps(manifest), encoding="utf-8")
    for layer in ("background", "table_felt", "table_frame", "player_frame", "player_active_frame"):
        (folder / f"{layer}.svg").write_text(SVG, encoding="utf-8")
    loaded_manifest = json.loads((folder / "skin.json").read_text(encoding="utf-8"))
    assert {"author", "source", "license", "changes"} <= loaded_manifest.keys()
    assert loaded_manifest["license"] == "MIT"
    skin = load_skin(str(folder))
    assert skin is not None
    assert skin.layers == {"background", "table_felt", "table_frame", "player_frame", "player_active_frame"}
    assert skin.shape == "ellipse"


def test_bundled_skin_choice_and_local_folder_choice(qtbot, tmp_path):
    base = tmp_path / "base.ini"
    base.write_text("[Appearance]\n", encoding="utf-8")
    config = LayeredConfig(str(base), tmp_path / "user.ini")
    local = tmp_path / "local"
    local.mkdir()
    (local / "table_felt.svg").write_text(SVG)
    config.set("Appearance", "SkinFolder", str(local))
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    bundled = str(package_file("table-skins/aurora"))
    assert panel.skin_choice.count() == 3
    panel.skin_choice.setCurrentIndex(1)
    assert panel.skin_folder.text() == BUILTIN_AURORA_SKIN
    assert panel.table_preview.skin is not None
    assert panel.table_preview.skin.path == Path(bundled)
    panel.collect(config)
    assert config.get("Appearance", "SkinFolder") == BUILTIN_AURORA_SKIN
    config.save()
    reopened = AppearancePanel(LayeredConfig(str(base), tmp_path / "user.ini"))
    qtbot.addWidget(reopened)
    assert reopened.skin_choice.currentData() == BUILTIN_AURORA_SKIN
    assert reopened.table_preview.skin is not None
    panel.skin_choice.setCurrentIndex(2)
    assert panel.skin_folder.text() == str(local)
    assert panel.table_preview.skin is not None
    panel.reset_skin()
    assert panel.skin_folder.text() == ""
    assert panel.table_preview.skin is None
    panel.skin_choice.setCurrentIndex(2)
    assert panel.skin_folder.text() == ""
    assert "Choose a local folder" in panel.skin_feedback.text()


def test_browsing_for_a_skin_shows_the_selected_local_path(qtbot, tmp_path, monkeypatch):
    base = tmp_path / "base.ini"
    base.write_text("[Appearance]\n", encoding="utf-8")
    folder = tmp_path / "local"
    folder.mkdir()
    (folder / "table_felt.svg").write_text(SVG, encoding="utf-8")
    panel = AppearancePanel(LayeredConfig(str(base), tmp_path / "user.ini"))
    qtbot.addWidget(panel)
    panel.skin_choice.setCurrentIndex(1)
    assert panel.skin_folder.isHidden()
    monkeypatch.setattr("preflop_advisor.config_tab.QFileDialog.getExistingDirectory", lambda *_args: str(folder))
    panel.browse_skin()
    assert not panel.skin_folder.isHidden()
    assert panel.skin_folder.text() == str(folder)
