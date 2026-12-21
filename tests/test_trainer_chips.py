import json
import subprocess
import sys
from itertools import combinations

import pytest
from PySide6.QtCore import QRectF

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.config_tab import AppearancePanel
from preflop_advisor.paths import package_file
from preflop_advisor.table_layout import TableLayout
from preflop_advisor.table_state import Seat, TableState
from preflop_advisor.trainer_table import TrainerTable


@pytest.mark.parametrize("shape", ["ellipse", "stadium"])
@pytest.mark.parametrize("count", range(2, 10))
def test_optional_commitments_respect_reserved_geometry(shape, count):
    layout = TableLayout(460, 260, shape)
    centres = tuple(layout.seat_centre(i, count, 0) for i in range(count))
    occupied = tuple(layout.plate(c) for c in centres) + (layout.pot,) + layout.cards(centres[0], 5)
    point = layout.dealer(centres[1], occupied)
    occupied += (QRectF(point.x() - 11, point.y() - 11, 22, 22),)
    markers = []
    for centre in centres:
        rect = layout.commitment_marker(centre, centres, occupied)
        if rect is not None:
            assert layout.contour.contains(rect)
            assert not any(rect.intersects(o) for o in occupied)
            occupied += (rect,)
            markers.append(rect)
    assert markers
    assert not any(a.intersects(b) for a, b in combinations(markers, 2))


@pytest.mark.parametrize("mode,expected", [("pot", 1), ("commitments", 2), ("off", 0), ("unknown", 1)])
def test_pot_and_commitments_never_draw_twice(qtbot, monkeypatch, mode, expected):
    calls = []
    monkeypatch.setattr("preflop_advisor.trainer_table.draw_chip_symbol", lambda painter, rect: calls.append(rect))
    table = TrainerTable()
    qtbot.addWidget(table)
    table.resize(900, 480)
    table.show_state(
        TableState([Seat("SB", 99.375, 0.625, "", hero=True), Seat("BB", 98.875, 1.125, "", button=True)], 1.75, 0.5),
        "AsKh",
    )
    table.set_chip_mode(mode)
    table.grab()
    assert len(calls) == expected
    calls.clear()
    table.show_state(
        TableState([Seat("SB", None, None, "Mystery", hero=True), Seat("BB", None, None, "", button=True)], None, None),
        "AsKh",
    )
    table.grab()
    assert not calls


def test_chip_setting_changes_preview_and_persists(qtbot, tmp_path):
    config = LayeredConfig(package_file("config.ini"), tmp_path / "user.ini")
    panel = AppearancePanel(config)
    qtbot.addWidget(panel)
    panel.chip_display.setCurrentIndex(panel.chip_display.findData("commitments"))
    assert panel.table_preview.chip_mode == "commitments"
    panel.collect(config)
    config.save()
    assert (
        LayeredConfig(package_file("config.ini"), tmp_path / "user.ini").get("Appearance", "ChipDisplay")
        == "commitments"
    )


def test_capture_recipe_records_real_dpr(tmp_path):
    subprocess.run(
        [sys.executable, "scripts/capture_trainer.py", "--out", str(tmp_path), "--dpr", "1.5", "--quick"],
        check=True,
        timeout=30,
    )
    manifest = json.loads((tmp_path / "dpr-1.5" / "manifest.json").read_text())
    row = manifest["captures"][0]
    assert row["actual_dpr"] == 1.5
    assert row["physical_size"] == [690, 390]
    assert (tmp_path / "dpr-1.5" / row["image"]).is_file()


def test_capture_all_keeps_each_dpr_in_its_own_directory(tmp_path):
    subprocess.run(
        [sys.executable, "scripts/capture_trainer.py", "--out", str(tmp_path), "--dpr", "all", "--quick"],
        check=True,
        timeout=60,
    )
    for scale in ("1", "1.5", "2"):
        directory = tmp_path / f"dpr-{scale}"
        manifest = json.loads((directory / "manifest.json").read_text())
        assert manifest["requested_dpr"] == float(scale)
        assert (directory / manifest["captures"][0]["image"]).is_file()
