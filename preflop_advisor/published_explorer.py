"""Adapt an explicitly described publication to the read-only Explorer."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .settings import ConfigSource, normalize
from .strategy_generation import PinnedGeneration, publication_seats_valid


@dataclass(frozen=True)
class PublishedExplorer:
    tree: dict[str, Any]
    configs: dict[str, Any]


def _seat_order(context: dict[str, Any]) -> list[str]:
    seats = context.get("seat_order")
    if not isinstance(seats, list) or not publication_seats_valid(context):
        raise ValueError("Explorer requires a supported game and an explicit seat_order in acting order.")
    return seats


def _declared_table(manifest: dict[str, Any]) -> tuple[str, list[str]]:
    context = manifest["context"]
    if str(manifest["provenance"]["format"]).lower() != "monker .rng":
        raise ValueError("This publication is not a Monker range export.")
    declared_game = context.get("game")
    game = (
        {"PLO4": "PLO", "PLO": "PLO", "PLO5": "PLO5", "NL": "NL"}.get(declared_game)
        if isinstance(declared_game, str)
        else None
    )
    if not game:
        raise ValueError("Explorer requires a supported game and an explicit seat_order in acting order.")
    return game, _seat_order(context)


def _positive_dimension(context: dict[str, Any], name: str) -> float:
    value = context.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"Explorer requires a positive declared {name}.")
    return float(value)


def _declared_ante(context: dict[str, Any]) -> float | None:
    ante = context.get("ante_bb")
    if ante is not None and (
        isinstance(ante, bool) or not isinstance(ante, (int, float)) or not math.isfinite(ante) or ante < 0
    ):
        raise ValueError("Declared ante_bb must be a nonnegative number.")
    return ante


def published_explorer(
    generation: PinnedGeneration, manifest: dict[str, Any], configs: ConfigSource
) -> PublishedExplorer:
    """Use only declared table dimensions and EV units for a saved publication."""
    game, seats = _declared_table(manifest)
    context = manifest["context"]
    stack = _positive_dimension(context, "stack_bb")
    chips = _positive_dimension(context, "chips_per_bb")
    ante = _declared_ante(context)
    settings = normalize(configs)
    settings.update(
        positions=",".join(reversed(seats)),
        chipsperbb=chips,
        usedatabase="false",
    )
    settings[f"positions{len(seats)}"] = ",".join(reversed(seats))
    tree = {
        "kind": "monker",
        "folder": str(generation.directory),
        "table_key": generation.identity,
        "strategy_revision": generation.identity,
        "economic_context_id": generation.context_id,
        "_pinned_generation": generation,
        "game": game,
        "plrs": len(seats),
        "bb": stack,
        "ante": ante,
    }
    return PublishedExplorer(tree, settings)
