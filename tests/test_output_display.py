"""Presentation of the results grid.

Covers the parts a user actually reads: how big the grid is, what an empty cell looks
like, how actions are labelled and coloured, and how a randomizer roll resolves a mixed
strategy.
"""

import pytest
from PySide6.QtGui import QFont, QFontMetrics

from preflop_advisor import theme
from preflop_advisor.outputframe import (
    EMPTY_CELL_TEXT,
    MIN_CELL_HEIGHT,
    MIN_CELL_WIDTH,
    MIN_FONT_POINT,
    ActionTile,
    OutputFrame,
    TableEntry,
    short_action_label,
)
from preflop_advisor.tree_reader import TreeReader

from .conftest import REFERENCE_HAND, REFERENCE_HAND_MONKER
from .publication_fixtures import declaration, publish, setup_source

# Trash in the shipped HU tree: folds 100% of the time facing a raise.
FOLDING_HAND = "2c3d4h9s"


@pytest.fixture
def frame(qtbot, output_configs, tree_configs):
    widget = OutputFrame(None, output_configs, tree_configs)
    qtbot.addWidget(widget)
    return widget


def info(row_label, *columns):
    """Builds a result row: a header cell followed by data cells."""
    row = [{"isInfo": True, "Text": row_label}]
    row.extend({"isInfo": False, "Results": results} for results in columns)
    return row


@pytest.mark.parametrize("database", ["yes", "no"])
def test_advisor_marks_incomplete_strategy_unavailable(frame, tmp_path, tree_configs, database):
    folder = tmp_path / "tree"
    folder.mkdir()
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n", encoding="utf-8")
    frame.tree_reader_configs = dict(tree_configs) | {"usedatabase": database}
    tree = {"folder": str(folder), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}

    frame.update_output_frame(REFERENCE_HAND, "SB", tree)
    frame.set_roll(50)
    cell = frame.table_entries[1][0]
    assert cell.info_text.text() == "Unavailable"
    assert "sum to 0.58" in cell.toolTip()
    assert "RaisePot=2.rng" in cell.toolTip()


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("damage", ["action", "manifest", "directory"])
def test_roll_rechecks_pinned_publication_before_highlighting(
    frame, tmp_path, tree_configs, monkeypatch, database, damage
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    frame.tree_reader_configs = dict(tree_configs) | {"usedatabase": database}
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    frame.update_output_frame(REFERENCE_HAND, "SB", tree)
    assert frame._last_render and frame._last_render[0][1][0]["Results"]
    assert frame._published_reader is not None
    generation = frame._published_reader.provider.generation
    assert generation is not None
    if damage == "directory":
        generation.directory.rename(tmp_path / "moved")
    else:
        path = generation.directory / ("2.rng" if damage == "action" else "generation.json")
        path.write_text("changed", encoding="utf-8")

    def forbidden(*args, **kwargs):
        raise AssertionError("A roll must retain the pinned generation")

    monkeypatch.setattr("preflop_advisor.strategy_generation.pin_current_generation", forbidden)
    frame.set_roll(50)
    cell = frame.table_entries[1][0]
    assert cell.info_text.text() == "Unavailable"
    assert "generation" in cell.toolTip().lower()
    assert frame._last_render and not frame._last_render[0][1][0]["Results"]


def test_roll_keeps_original_publication_after_current_changes(frame, tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    frame.update_output_frame(REFERENCE_HAND, "SB", tree)
    assert frame._last_render and frame._published_reader
    original = frame._last_render[0][1][0]["Results"]
    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, repository, declaration(source))
    frame.set_roll(50)
    assert frame._last_render and frame._last_render[0][1][0]["Results"] == original
    frame.update_output_frame(REFERENCE_HAND, "SB", tree)
    assert frame._last_render and frame._last_render[0][1][0]["Results"] != original


# --------------------------------------------------------------------------------------
# Action labels
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action,expected",
    [
        ("Raise100", "R100"),
        ("Raise75", "R75"),
        ("RaisePot", "Rpot"),
        ("All_In", "AI"),
        ("Call", "Call"),
        ("Fold", "Fold"),
        ("", ""),
    ],
)
def test_action_labels_are_readable(action, expected):
    """`Raise100` is an internal sizing key, not something a player reads."""
    assert short_action_label(action) == expected


# --------------------------------------------------------------------------------------
# Grid sizing
# --------------------------------------------------------------------------------------


def test_the_grid_matches_the_result_set(frame, hu_tree, tree_configs):
    """Heads-up used to render a fixed 7x8 grid with 53 of 56 cells empty."""
    results = TreeReader(REFERENCE_HAND, "X", hu_tree, tree_configs).get_results()

    frame.update_output_frame(REFERENCE_HAND, "X", hu_tree)

    assert len(frame.table_entries) == len(results)
    assert len(frame.table_entries[0]) == len(results[0])


def test_the_grid_is_rebuilt_when_the_shape_changes(frame, hu_tree):
    frame.update_output_frame(REFERENCE_HAND, "X", hu_tree)
    overview_shape = (len(frame.table_entries), len(frame.table_entries[0]))

    frame.update_output_frame(REFERENCE_HAND, "SB", hu_tree)
    position_shape = (len(frame.table_entries), len(frame.table_entries[0]))

    assert overview_shape != position_shape


def test_more_than_six_seats_does_not_raise(frame, hu_tree, tree_configs):
    """The fixed 8-column grid raised IndexError past six positions."""
    configs = dict(tree_configs) | {"positions": "BB,SB,BU,CO,HJ,LJ,MP,UTG"}
    frame.tree_reader_configs = configs

    frame.update_output_frame(REFERENCE_HAND, "X", dict(hu_tree, plrs=8))

    assert len(frame.table_entries[0]) == 10  # row label + FI + 8 seats


def test_cells_are_not_pinned_to_a_fixed_size(qtbot):
    entry = TableEntry()
    qtbot.addWidget(entry)

    assert entry.maximumWidth() > 1000, "cells must be able to grow with the window"


def rendered(entry, size=(120, 90)):
    """Renders a cell and returns its image, so styling can be checked as pixels."""
    from PySide6.QtGui import QPixmap

    entry.resize(*size)
    pixmap = QPixmap(entry.size())
    entry.render(pixmap)
    return pixmap.toImage()


def test_cells_actually_paint_their_border(qtbot):
    """Asserting the stylesheet string is not enough: Qt may never paint it.

    A QWidget subclass ignores border and background from its own stylesheet unless
    WA_StyledBackground is set. The cells had a correct-looking stylesheet and rendered
    no outline at all, so the grid read as boxes floating in space.
    """
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.clear_entry()  # empty cell: nothing painted over the body

    image = rendered(entry)

    assert image.pixelColor(60, 0).name() == theme.BORDER, "top edge is not painted"
    assert image.pixelColor(0, 45).name() == theme.BORDER, "left edge is not painted"
    assert image.pixelColor(60, 45).name() == theme.SURFACE, "cell body is not painted"


def test_a_header_is_centred_in_its_cell(qtbot):
    """The tiles row kept its stretch when hidden, pinning headers to the top."""
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.set_description_label("4bet")
    entry.resize(120, 90)
    force_layout(entry)

    assert not entry.tiles.isVisible()
    centre = entry.info_text.y() + entry.info_text.height() / 2
    assert abs(centre - entry.height() / 2) < 10, "header is not vertically centred"


def force_layout(widget):
    """Runs every nested layout, so geometry is settled without showing the widget."""
    from PySide6.QtWidgets import QWidget

    for target in [widget, *widget.findChildren(QWidget)]:
        # Called unbound: some widgets assign self.layout, shadowing the method.
        layout = QWidget.layout(target)
        if layout is not None:
            layout.activate()


def test_an_action_tile_fills_its_half_of_the_cell(qtbot):
    """The tint has to cover a readable area, not just hug the text."""
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.set_result_label([["Call", "40", "1.20"], ["Raise100", "60", "2.50"]])
    entry.resize(160, 120)
    force_layout(entry)

    assert entry.label_left.width() > 60, "tile does not span its half of the cell"
    assert entry.label_left.height() > 90, "tile does not span the cell height"


def test_the_header_line_does_not_squeeze_the_tiles(qtbot):
    """An empty header label used to claim a row of every data cell."""
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.resize(160, 120)

    entry.set_result_label([["Call", "40", "1.20"]])
    force_layout(entry)

    assert not entry.info_text.isVisible()
    assert entry.label_left.height() > entry.height() * 0.85


def test_frequency_is_the_most_prominent_figure(qtbot):
    """Frequency is what the grid is scanned for; it has to outrank the other two."""
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.resize(160, 120)
    entry.set_result_label([["Call", "40", "1.20"]])

    tile = entry.label_left
    assert tile.frequency_label.font().pointSize() > tile.action_label.font().pointSize()
    assert tile.frequency_label.font().pointSize() > tile.ev_label.font().pointSize()
    assert tile.frequency_label.font().bold()


# --------------------------------------------------------------------------------------
# Cell rendering
# --------------------------------------------------------------------------------------


def test_an_unavailable_cell_is_explicitly_empty(qtbot):
    entry = TableEntry()
    qtbot.addWidget(entry)

    entry.set_result_label([])

    assert entry.info_text.text() == EMPTY_CELL_TEXT


def test_actions_are_rendered_with_frequency_and_ev(qtbot):
    entry = TableEntry()
    qtbot.addWidget(entry)

    entry.set_result_label([["Call", "40", "1.20"], ["Raise100", "60", "2.50"]])

    assert "Call" in entry.label_left.text()
    assert "40%" in entry.label_left.text()
    assert "1.20" in entry.label_left.text()
    assert "R100" in entry.label_right.text()
    assert entry.displayed_actions() == ["Call", "Raise100"]


@pytest.mark.parametrize(
    "ev,expected",
    [("1.20", "+1.20"), ("-0.42", "-0.42"), ("0", "+0.00"), ("n/a", "n/a")],
)
def test_ev_carries_an_explicit_sign(ev, expected):
    """Gain and loss should differ by more than one leading character."""
    from preflop_advisor.outputframe import format_ev

    assert format_ev(ev) == expected


def test_a_positive_ev_and_a_negative_ev_do_not_look_alike(qtbot):
    positive, negative = TableEntry(), TableEntry()
    qtbot.addWidget(positive)
    qtbot.addWidget(negative)

    positive.set_result_label([["Call", "50", "1.00"]])
    negative.set_result_label([["Call", "50", "-1.00"]])

    assert positive.label_left.styleSheet() != negative.label_left.styleSheet()
    assert theme.EV_POSITIVE in positive.label_left.styleSheet()
    assert theme.EV_NEGATIVE in negative.label_left.styleSheet()


def test_frequency_drives_the_tint_not_the_ev_colour(qtbot):
    """Colouring used to read result[1] (frequency), which is never negative.

    Every non-zero cell therefore came out green regardless of its EV.
    """
    rare, frequent = TableEntry(), TableEntry()
    qtbot.addWidget(rare)
    qtbot.addWidget(frequent)

    rare.set_result_label([["Call", "5", "1.00"]])
    frequent.set_result_label([["Call", "95", "1.00"]])

    assert rare.label_left.styleSheet() != frequent.label_left.styleSheet()


def test_cells_carry_a_tooltip_naming_the_scenario(frame, hu_tree):
    frame.update_output_frame(REFERENCE_HAND, "SB", hu_tree)

    tooltips = {entry.toolTip() for row in frame.table_entries for entry in row if entry.toolTip()}

    assert any("4bet" in tooltip for tooltip in tooltips)


def test_the_tooltip_accounts_for_the_hidden_fold_frequency(frame):
    """Fold has no column, so the visible percentages do not add up to 100."""
    strategy = frame.describe_strategy([["Fold", 0.83, -2000.0], ["Call", 0.0, 500.0], ["Raise100", 0.17, 900.0]])

    assert "Fold  83%" in strategy
    assert "R100  17%" in strategy


def test_the_panel_explains_itself_before_a_hand_is_picked(frame):
    """The grid is only built on demand, so the panel would otherwise start blank."""
    assert frame.placeholder.isVisible() or frame.placeholder.text()
    assert "hand" in frame.placeholder.text().lower()


def test_the_placeholder_gives_way_to_the_grid(frame, hu_tree):
    frame.update_output_frame(REFERENCE_HAND, "X", hu_tree)

    assert not frame.placeholder.isVisible()
    assert frame.table_entries


# --------------------------------------------------------------------------------------
# Randomizer
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "roll,expected",
    [
        (0, "Fold"),
        (29, "Fold"),
        (30, "Call"),
        (99, "Call"),
    ],
)
def test_a_roll_resolves_a_mixed_strategy(frame, roll, expected):
    """Folding counts towards the cumulative frequency even though it is never shown."""
    frame.roll = roll

    assert frame.action_for_roll([["Fold", 0.3, -2000.0], ["Call", 0.7, 500.0]]) == expected


def test_no_action_is_selected_before_the_first_roll(frame):
    assert frame.action_for_roll([["Fold", 0.3, 0.0], ["Call", 0.7, 0.0]]) is None


def test_an_empty_node_selects_nothing(frame):
    frame.roll = 50
    assert frame.action_for_roll([]) is None


def test_setting_a_roll_re_renders_without_rereading(frame, hu_tree):
    frame.update_output_frame(REFERENCE_HAND, "X", hu_tree)

    frame.set_roll(50)

    assert frame.roll == 50
    assert frame.table_entries, "grid should still be populated after a roll"


def test_the_selected_action_is_marked(qtbot):
    plain, marked = TableEntry(), TableEntry()
    qtbot.addWidget(plain)
    qtbot.addWidget(marked)

    plain.set_result_label([["Call", "50", "1.00"]])
    marked.set_result_label([["Call", "50", "1.00"]], highlight="Call")

    assert plain.label_left.styleSheet() != marked.label_left.styleSheet()


def test_rolling_emits_the_value(qtbot, raw_config):
    from preflop_advisor.randomizer import RandomButton

    button = RandomButton(None, raw_config["PositionSelector"])
    qtbot.addWidget(button)

    with qtbot.waitSignal(button.rollChanged, timeout=1000) as blocker:
        button.roll()

    assert 0 <= blocker.args[0] <= 99
    assert button.button.text() == str(blocker.args[0])


# --------------------------------------------------------------------------------------
# Theme
# --------------------------------------------------------------------------------------


def test_every_suit_has_a_colour_readable_on_the_dark_surface():
    """Spades were black on a dark grid, i.e. invisible."""
    from PySide6.QtGui import QColor

    background = QColor(theme.SURFACE).lightness()
    for suit, color in theme.SUIT_COLORS.items():
        assert abs(QColor(color).lightness() - background) > 40, f"{suit} blends into the background"


def test_no_stylesheet_declares_a_colour_without_a_hash():
    """`background-color: 1e1e1e` was silently ignored by Qt for lack of a `#`."""
    import re

    for value in (theme.APPLICATION_QSS, theme.card_button_qss("h"), theme.position_button_qss()):
        assert not re.search(r":\s*[0-9a-fA-F]{6}\s*;", value)


def test_a_selected_seat_is_clearly_distinct_from_an_available_one(qtbot, raw_config):
    """Selected and merely-enabled used to differ by one shade of grey."""
    from preflop_advisor.position_selector import PositionSelector

    selector = PositionSelector(None, raw_config["PositionSelector"])
    qtbot.addWidget(selector)
    selector.update_active_positions(["SB", "BB"])
    selector.process_button_clicked(selector.convert_position_name_to_index("SB"))

    selected = selector.button_list[selector.convert_position_name_to_index("SB")]
    available = selector.button_list[selector.convert_position_name_to_index("BB")]

    assert theme.ACCENT in selected.styleSheet()
    assert theme.ACCENT not in available.styleSheet()


@pytest.mark.parametrize("action,expected_key", [("Raise100", "raise"), ("Raise75", "raise"), ("Call", "call")])
def test_raise_sizings_share_one_action_colour(action, expected_key):
    assert theme.action_color(action) == theme.ACTION_COLORS[expected_key]


def test_blend_moves_from_background_to_foreground():
    assert theme.blend("#ffffff", "#000000", 0.0) == "#000000"
    assert theme.blend("#ffffff", "#000000", 1.0) == "#ffffff"
    assert theme.blend("#ffffff", "#000000", 0.5) == "#808080"


def test_ev_colour_is_neutral_for_unreadable_values():
    assert theme.ev_color("not-a-number") == theme.EV_NEUTRAL
    assert theme.ev_color("0.00") == theme.EV_NEUTRAL


def test_a_roll_landing_on_fold_is_named_in_the_cell(qtbot):
    """Fold has no tile, so a highlight of "Fold" would match nothing.

    The randomizer would then show a number while the grid stayed inert, in exactly the
    fold/call and fold/raise spots that are the common case.
    """
    entry = TableEntry()
    qtbot.addWidget(entry)

    entry.set_result_label([["Call", "0", "2.38"], ["Raise100", "17", "2.89"]], highlight="Fold")

    # isHidden, not isVisible: the latter is False while the parent is unshown.
    assert not entry.info_text.isHidden()
    assert "Fold" in entry.info_text.text()
    assert theme.ACCENT in entry.info_text.styleSheet()


def test_a_roll_landing_on_a_shown_action_marks_the_tile_only(qtbot):
    entry = TableEntry()
    qtbot.addWidget(entry)

    entry.set_result_label([["Call", "0", "2.38"], ["Raise100", "17", "2.89"]], highlight="Raise100")

    assert entry.info_text.isHidden()
    assert entry.label_right.text()


def test_the_fold_marker_clears_on_the_next_render(qtbot):
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.set_result_label([["Call", "40", "1.0"]], highlight="Fold")

    entry.set_result_label([["Call", "40", "1.0"]], highlight="Call")

    assert entry.info_text.isHidden()


def test_a_fold_only_node_still_names_the_rolled_fold(qtbot):
    """A node whose only entry is Fold displays no tile, but the roll still landed.

    ``preprocess_results`` strips Fold, so such a node arrives here with an empty list
    while the highlight reads "Fold". Treating that as an unavailable cell would print
    the empty-cell dash and lose the selected action -- the same silence as a highlight
    matching no tile.
    """
    entry = TableEntry()
    qtbot.addWidget(entry)

    entry.set_result_label([], highlight="Fold")

    assert not entry.info_text.isHidden()
    assert "Fold" in entry.info_text.text()
    assert entry.info_text.text() != EMPTY_CELL_TEXT
    assert theme.ACCENT in entry.info_text.styleSheet()


def test_an_empty_cell_with_no_roll_stays_empty(qtbot):
    """The dash is still the right answer when nothing was rolled."""
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.set_result_label([], highlight="Fold")

    entry.set_result_label([], highlight=None)

    assert entry.info_text.text() == EMPTY_CELL_TEXT


def test_the_roll_reaches_the_grid_as_a_fold_marker(frame, hu_tree):
    """End to end: a roll lands in Fold and the grid says so.

    REFERENCE_HAND is too strong to ever fold in this tree -- every node gives it a 0%
    fold -- so a hand that actually folds is needed to exercise the path.
    """
    frame.update_output_frame(FOLDING_HAND, "BB", hu_tree)
    frame.set_roll(0)

    markers = [
        entry.info_text.text() for row in frame.table_entries for entry in row if "Fold" in entry.info_text.text()
    ]
    assert markers, "no cell reported the rolled Fold"


# --------------------------------------------------------------------------------------
# The grid spans the panel it is given
# --------------------------------------------------------------------------------------


def test_shrinking_the_grid_releases_the_columns_it_no_longer_has(frame):
    """A QGridLayout keeps the stretch of every column it has ever held.

    Going from the overview to a heads-up position view left the fourth column stretched
    with nothing in it, so three columns of results sat in three quarters of the panel.
    """
    frame.create_result_grid(3, 4)
    frame.create_result_grid(7, 3)

    layout = frame.output_layout
    assert [layout.columnStretch(i) for i in range(3)] == [1, 1, 1]
    assert all(layout.columnStretch(i) == 0 for i in range(3, layout.columnCount()))


def test_shrinking_the_grid_releases_the_rows_it_no_longer_has(frame):
    frame.create_result_grid(7, 3)
    frame.create_result_grid(3, 4)

    layout = frame.output_layout
    assert [layout.rowStretch(i) for i in range(3)] == [1, 1, 1]
    assert all(layout.rowStretch(i) == 0 for i in range(3, layout.rowCount()))


def test_a_rebuilt_grid_of_the_same_size_is_still_spread(frame):
    """The early return skips the rebuild, so it has to reset the stretches itself."""
    frame.create_result_grid(7, 6)
    frame.create_result_grid(3, 3)
    frame.create_result_grid(3, 3)

    layout = frame.output_layout
    assert all(layout.columnStretch(i) == 0 for i in range(3, layout.columnCount()))


@pytest.mark.parametrize("columns", [3, 5, 8])
def test_the_table_spans_the_panel_whatever_the_seat_count(qtbot, frame, columns):
    """Three-handed or nine-handed, the table uses the width it is given."""
    frame.resize(900, 600)
    frame.create_result_grid(7, columns)
    qtbot.wait(10)

    used = sum(entry.width() for entry in frame.table_entries[0])
    available = frame.scroll_area.viewport().width()
    assert used >= min(available, columns * MIN_CELL_WIDTH) - 20


# --------------------------------------------------------------------------------------
# Legibility as the cells narrow
# --------------------------------------------------------------------------------------


def test_a_narrow_cell_gets_a_smaller_font_than_a_wide_one(qtbot):
    """Sized on height alone, a nine-handed cell asked for a 24pt "98%" in half the room.

    The numbers then rendered as "-1.6" and "R10": a wrong value, shown confidently,
    which is worse than having to scroll.
    """
    wide, narrow = TableEntry(), TableEntry()
    qtbot.addWidget(wide)
    qtbot.addWidget(narrow)

    for entry, width in ((wide, 240), (narrow, MIN_CELL_WIDTH)):
        entry.resize(width, 80)
        entry.set_result_label([["Call", "38", "1.68"], ["Raise100", "62", "2.41"]])
        force_layout(entry)

    assert narrow.label_left.frequency_label.font().pointSize() < wide.label_left.frequency_label.font().pointSize()


def test_the_cell_floor_fits_what_a_tile_has_to_show(qtbot):
    """The floor is what "+2.41" costs, not a round number."""
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.resize(MIN_CELL_WIDTH, MIN_CELL_HEIGHT)
    entry.set_result_label([["Call", "38", "1.68"], ["Raise100", "62", "2.41"]])
    force_layout(entry)

    for label, text in (
        (entry.label_right.ev_label, "+2.41"),
        (entry.label_right.action_label, "R100"),
        (entry.label_right.frequency_label, "62%"),
    ):
        needed = QFontMetrics(label.font()).horizontalAdvance(text)
        assert needed <= label.width(), f"{text!r} needs {needed}px, has {label.width()}px"


def test_a_line_is_shrunk_until_it_measures_small_enough():
    """The size comes from what the text measures, not from a pixels-per-point constant.

    The constant was measured on one machine. Windows renders the same point size half
    again as wide, so the frequency -- the figure the grid is read for -- was clipped
    there while every assertion passed on the machine it was tuned on. Narrow widths are
    passed here so the shrinking runs on any platform, whatever its metrics.
    """
    font = QFont(theme.FONT_FAMILY, 24, QFont.Weight.Bold)

    fitted = ActionTile.fitted(QFont(font), "62%", 30)

    assert fitted.pointSize() < font.pointSize()
    assert QFontMetrics(fitted).horizontalAdvance("62%") <= 30


def test_shrinking_stops_at_the_floor_rather_than_vanishing():
    """A width nothing fits in leaves readable text, clipped, not a zero-point font."""
    fitted = ActionTile.fitted(QFont(theme.FONT_FAMILY, 24, QFont.Weight.Bold), "+2.41", 1)

    assert fitted.pointSize() == MIN_FONT_POINT


def test_a_line_wide_enough_for_its_text_is_left_alone():
    """Fitting only ever takes room away when the text does not have it."""
    font = QFont(theme.FONT_FAMILY, 12, QFont.Weight.Bold)

    fitted = ActionTile.fitted(QFont(font), "62%", 400)

    assert fitted.pointSize() == font.pointSize()


@pytest.mark.parametrize("height", [MIN_CELL_HEIGHT, 60, 80, 120, 160])
def test_the_three_lines_of_a_tile_fit_the_cell_they_are_in(qtbot, height):
    """Sized independently, the three lines asked for more room than the cell had.

    At the floor they came out at 13 and 15 point -- 70 pixels of text in 64 pixels of
    cell -- and the line that lost was the frequency, which is the figure the grid is
    read for.
    """
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.resize(MIN_CELL_WIDTH, height)
    entry.set_result_label([["Call", "38", "1.68"], ["Raise100", "62", "2.41"]])
    force_layout(entry)

    tile = entry.label_left
    for label, text in ((tile.action_label, "Call"), (tile.frequency_label, "62%"), (tile.ev_label, "+1.68")):
        glyphs = QFontMetrics(label.font()).tightBoundingRect(text)
        assert glyphs.height() <= label.height(), f"{text!r} is {glyphs.height()}px tall in {label.height()}px"
        assert glyphs.width() <= label.width(), f"{text!r} is {glyphs.width()}px wide in {label.width()}px"


def test_the_frequency_stays_the_largest_line_at_the_floor(qtbot):
    """Shrinking the outer lines must not end with them outgrowing the middle one."""
    entry = TableEntry()
    qtbot.addWidget(entry)
    entry.resize(MIN_CELL_WIDTH, MIN_CELL_HEIGHT)
    entry.set_result_label([["Call", "38", "1.68"]])
    force_layout(entry)

    tile = entry.label_left
    assert tile.frequency_label.font().pointSize() > tile.action_label.font().pointSize()
