"""Publish a complete synthetic source for reference-export tests."""

from preflop_advisor.strategy_generation import _context_id, publish_generation

from .publication_fixtures import PROVENANCE, declaration


def publish_reference_fixture(source, repository, seats=("SB", "BB")):
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.75;1500\n", encoding="utf-8")
    context = {
        "game": "PLO4",
        "seats": len(seats),
        "seat_order": list(seats),
        "stack_bb": 100,
        "chips_per_bb": 100,
        "ante_bb": 0,
    }
    completion = declaration(source) | {"context_id": _context_id(context)}
    return publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
