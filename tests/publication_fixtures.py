"""Synthetic Monker publication fixtures shared by contract tests."""

import hashlib

from preflop_advisor.strategy_generation import _context_id, publish_generation

CONTEXT = {"game": "PLO4", "seats": 2, "seat_order": ["SB", "BB"], "stack_bb": 100, "chips_per_bb": 2000, "ante_bb": 0}
PROVENANCE = {"format": "Monker .rng", "source": "synthetic-producer"}


def declaration(source):
    return {
        "schema": "monker-complete-rng/v1",
        "source": PROVENANCE["source"],
        "context_id": _context_id(CONTEXT),
        "export_id": "run-1",
        "status": "complete",
        "ev_policy": "required-for-all-actions",
        "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in source.glob("*.rng")},
        "nodes": {"": ["0.rng", "2.rng"]},
    }


def setup_source(tmp_path, first="0.25;-100", second="0.75;1500"):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text(f"(3K)(4A)\n{first}\n", encoding="utf-8")
    (source / "2.rng").write_text(f"(3K)(4A)\n{second}\n", encoding="utf-8")
    return source


def publish(source, repository, completion):
    return publish_generation(source, repository, context=CONTEXT, provenance=PROVENANCE, completion=completion)
