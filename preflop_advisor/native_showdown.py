"""Independent exact heads-up PLO4 showdown enumeration for fixed holdings.

This verifies showdown equity only. It does not certify a solver policy, reach,
or the continuation values of a betting tree.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from itertools import combinations

from .native_pilot import RANKS, SUITS, _five

DECK = tuple(rank + suit for rank in RANKS for suit in SUITS)


@dataclass(frozen=True)
class ShowdownCounts:
    wins: int
    ties: int
    losses: int

    @property
    def boards(self) -> int:
        return self.wins + self.ties + self.losses

    @property
    def equity(self) -> float:
        return (self.wins + self.ties / 2) / self.boards


def exact_showdowns(
    hero: tuple[str, ...], villain: tuple[str, ...], *, board: tuple[str, ...] = (), dead: tuple[str, ...] = ()
) -> ShowdownCounts:
    """Enumerate legal boards using exactly two private and three public cards."""
    cards = (*hero, *villain, *board, *dead)
    if len(hero) != 4 or len(villain) != 4 or len(board) > 5:
        raise ValueError("Expected two four-card holdings and at most five board cards")
    if any(card not in DECK for card in cards) or len(set(cards)) != len(cards):
        raise ValueError("Invalid or overlapping physical cards")
    public = tuple(card for card in DECK if card not in (*hero, *villain, *dead))
    if len(public) < 5:
        raise ValueError("Not enough cards to complete the board")
    # Each public triple is evaluated once per holding. A five-card board can
    # then be scored by its ten triples without repeating five-card evaluation.
    holes = tuple(combinations(hero, 2)), tuple(combinations(villain, 2))
    ranks = {
        triple: tuple(max(_five((*hole, *triple)) for hole in holding) for holding in holes)
        for triple in combinations(public, 3)
        if sum(card not in board for card in triple) <= 5 - len(board)
    }
    remaining = tuple(card for card in public if card not in board)
    order = {card: index for index, card in enumerate(public)}
    wins = ties = losses = 0
    for runout in combinations(remaining, 5 - len(board)):
        final_board = sorted((*board, *runout), key=order.__getitem__)
        first: tuple[int, ...] = ()
        second: tuple[int, ...] = ()
        for triple in combinations(final_board, 3):
            left, right = ranks[triple]
            first, second = max(first, left), max(second, right)
        wins += first > second
        ties += first == second
        losses += first < second
    return ShowdownCounts(wins, ties, losses)


def _parse_cards(value: str) -> tuple[str, ...]:
    if len(value) % 2:
        raise argparse.ArgumentTypeError("Cards must use rank and suit pairs, such as AsKh")
    return tuple(value[i : i + 2] for i in range(0, len(value), 2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hero", type=_parse_cards)
    parser.add_argument("villain", type=_parse_cards)
    parser.add_argument("--board", type=_parse_cards, default=())
    parser.add_argument("--dead", type=_parse_cards, default=())
    args = parser.parse_args()
    try:
        counts = exact_showdowns(args.hero, args.villain, board=args.board, dead=args.dead)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps({**asdict(counts), "boards": counts.boards, "equity": counts.equity}, sort_keys=True))


if __name__ == "__main__":
    main()
