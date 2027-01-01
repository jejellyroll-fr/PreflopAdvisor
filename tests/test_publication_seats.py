"""Published economic contexts require distinct seats in acting order."""

import pytest

from preflop_advisor.published_explorer import _seat_order
from preflop_advisor.strategy_generation import (
    _context_id,
    pin_current_generation,
    publication_economic_context_complete,
    publish_generation,
)

from .publication_fixtures import CONTEXT, PROVENANCE, declaration, setup_source


@pytest.mark.parametrize(
    "seats",
    [
        ["SB", "BB"],
        ["BTN", "SB", "BB"],
        ["UTG", "HJ", "CO", "BU", "SB", "BB"],
        ["UTG", "UTG1", "MP", "HJ", "CO", "BTN", "SB", "BB"],
    ],
)
def test_valid_acting_order_is_eligible(seats):
    context = {"seat_order": seats, "seats": len(seats), "stack_bb": 100, "chips_per_bb": 100, "ante_bb": 0}
    assert publication_economic_context_complete(context)
    assert _seat_order(context) == seats


@pytest.mark.parametrize(
    "seats",
    [
        ["BU", "BTN", "SB", "BB"],
        ["BTN", "BU", "SB", "BB"],
        ["CO", "UTG", "BTN", "SB", "BB"],
        ["BTN", "CO", "SB", "BB"],
        ["SB", "CO", "BB"],
    ],
)
def test_duplicate_or_out_of_order_seats_cannot_be_scored_or_explored(seats):
    context = {"seat_order": seats, "seats": len(seats), "stack_bb": 100, "chips_per_bb": 100, "ante_bb": 0}
    assert not publication_economic_context_complete(context)
    with pytest.raises(ValueError, match="seat_order"):
        _seat_order(context)


@pytest.mark.parametrize(
    ("seats", "eligible"),
    [(["CO", "BTN", "SB", "BB"], True), (["BU", "BTN", "SB", "BB"], False)],
)
def test_pinned_publication_requires_distinct_positions(tmp_path, seats, eligible):
    source = setup_source(tmp_path)
    context = CONTEXT | {"seat_order": seats, "seats": len(seats)}
    completion = declaration(source) | {"context_id": _context_id(context)}
    repository = tmp_path / "published"
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
    generation = pin_current_generation(repository)
    assert generation.source_complete
    assert generation.economic_eligible is eligible
