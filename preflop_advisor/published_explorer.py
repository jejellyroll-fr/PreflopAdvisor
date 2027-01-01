"""Adapt an explicitly described publication to the read-only Explorer."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, TypeGuard

from .settings import ConfigSource, normalize
from .strategy_generation import PinnedGeneration, publication_source_complete

EXPLORER_AVAILABLE = "Available"
LEGACY_EXPLORER_AVAILABLE = "Available (read only)"


@dataclass(frozen=True)
class PublishedExplorer:
    tree: dict[str, Any]
    configs: dict[str, Any]


def _seat_order(context: dict[str, Any]) -> list[str]:
    seats = context.get("seat_order")
    known = {"UTG", "UTG1", "UTG2", "UTG3", "MP", "HJ", "CO", "BU", "BTN", "SB", "BB"}
    if not isinstance(seats, list) or not 2 <= len(seats) <= 9:
        raise ValueError("Explorer requires a supported game and an explicit seat_order in acting order.")
    if any(not isinstance(seat, str) or seat not in known for seat in seats):
        raise ValueError("Explorer requires a supported game and an explicit seat_order in acting order.")
    if len(set(seats)) != len(seats) or seats[-2:] != ["SB", "BB"] or context.get("seats", len(seats)) != len(seats):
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
    if not _finite_number(value) or value <= 0:
        raise ValueError(f"Explorer requires a positive declared {name}.")
    return float(value)


def _finite_number(value: Any) -> TypeGuard[int | float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _declared_ante(context: dict[str, Any]) -> float | None:
    ante = context.get("ante_bb")
    if ante is not None and (not _finite_number(ante) or ante < 0):
        raise ValueError("Declared ante_bb must be a nonnegative number.")
    return ante


def _explorer_context(manifest: dict[str, Any]) -> tuple[str, list[str], float, float, float | None]:
    """Validate the same declared context for indexing and opening."""
    game, seats = _declared_table(manifest)
    context = manifest["context"]
    files = (
        manifest["distribution_contract"]["files"]
        if publication_source_complete(manifest)
        else (item["path"] for item in manifest["files"])
    )
    if not any("/" not in name and name.endswith(".rng") and len(name) > 4 for name in files):
        raise ValueError("Explorer requires range files at the publication root.")
    stack = _positive_dimension(context, "stack_bb")
    chips = _positive_dimension(context, "chips_per_bb")
    ante = _declared_ante(context)
    return game, seats, stack, chips, ante


def explorer_availability(manifest: dict[str, Any]) -> str:
    """Describe whether the manifest supports read-only navigation."""
    try:
        _explorer_context(manifest)
    except ValueError as exc:
        return f"Unavailable: {exc}"
    return EXPLORER_AVAILABLE


def published_explorer(
    generation: PinnedGeneration, manifest: dict[str, Any], configs: ConfigSource
) -> PublishedExplorer:
    """Use only declared table dimensions and EV units for a saved publication."""
    game, seats, stack, chips, ante = _explorer_context(manifest)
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
