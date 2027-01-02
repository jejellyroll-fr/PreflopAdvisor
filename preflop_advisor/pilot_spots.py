"""Discover the three pilot scenarios from actual source decisions."""

from __future__ import annotations

from itertools import product

from .pilot_export import pilot_scenario_for_node
from .simulation_catalog import kind_of_action
from .strategy import Node, StrategyProvider, node_for
from .trainer import Spot


def pilot_spots(provider: StrategyProvider, seats: list[str]) -> list[Spot]:
    """Find explicit six-seat nodes, including limpers and each supported open size.

    The ordinary Trainer catalogue omits button-versus-limp situations. Resolve
    each requested prefix and retain only decisions actually held by the source.
    """
    if len(seats) != 6:
        return []
    button_nodes = _button_nodes(provider, seats)
    nodes = [*button_nodes, *_blind_nodes(provider, seats, button_nodes)]
    return [Spot(f"Pilot {node.hero} · {node.path}", node.hero, list(node.path)) for node in dict.fromkeys(nodes)]


def _pilot_node(provider: StrategyProvider, seats: list[str], hero: str, line: list[tuple[str, str]]) -> Node | None:
    node = provider.resolve(node_for(hero, line))
    if node is None or not provider.has_node(node):
        return None
    path = [list(step) for step in node.path]
    return node if pilot_scenario_for_node(node.hero, path, seats) is not None else None


def _button_nodes(provider: StrategyProvider, seats: list[str]) -> list[Node]:
    nodes = []
    for actions in product(("Fold", "Call"), repeat=3):
        line = list(zip(seats[:3], actions))
        node = _pilot_node(provider, seats, seats[3], line)
        if node is not None:
            nodes.append(node)
    return nodes


def _blind_nodes(provider: StrategyProvider, seats: list[str], button_nodes: list[Node]) -> list[Node]:
    first_in = next((node for node in button_nodes if not any(kind_of_action(a) == "Call" for _, a in node.path)), None)
    if first_in is None:
        return []
    nodes = []
    for opening in provider.legal_actions(first_in):
        if kind_of_action(opening) != "Raise":
            continue
        line = [*first_in.path, (seats[3], opening)]
        small_blind = provider.resolve(node_for(seats[4], line))
        if small_blind is not None and provider.has_node(small_blind):
            nodes.extend(_after_small_blind(provider, seats, line, small_blind))
    return nodes


def _after_small_blind(
    provider: StrategyProvider, seats: list[str], line: list[tuple[str, str]], small_blind: Node
) -> list[Node]:
    nodes = []
    for response in provider.legal_actions(small_blind):
        node = _pilot_node(provider, seats, seats[5], [*line, (seats[4], response)])
        if node is not None:
            nodes.append(node)
    return nodes
