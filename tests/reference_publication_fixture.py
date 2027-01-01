"""Publish a complete synthetic source for reference-export tests."""

from preflop_advisor.strategy_generation import _context_id, publish_generation

from .publication_fixtures import PROVENANCE, declaration

REFERENCE_RAKE = {"percent": 5.0, "cap": 3.0, "cap_unit": "bb", "profile": "test"}


def publish_reference_fixture(source, repository, seats=("SB", "BB"), *, rake=REFERENCE_RAKE, context_overrides=None):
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
    if rake is not None:
        context["rake"] = rake
    context.update(context_overrides or {})
    completion = declaration(source) | {"context_id": _context_id(context)}
    return publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
