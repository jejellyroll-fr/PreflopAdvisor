#!/usr/bin/env python3
"""Drilling preflop decisions against the solver, without any of the display.

A question is a spot and a hand; an answer is one of the actions the node offers. What
makes it gradable is that the provider already returns, for every action, both how often
the solver takes it and what it is worth -- so the answer is scored on the EV it gives up,
never on the frequency.

That distinction is the whole design. A node played 65% call and 35% raise has no single
right answer: both are the solver's, and grading on frequency would mark as wrong an
action it takes a third of the time. The cost of a choice is what separates it from the
best one, in big blinds, and that is what a player can act on.
"""

import logging
import random
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from .practice_scoring import brier_loss, mix_total_variation
from .scoring import BLUNDER, DEFAULT_THRESHOLDS, score_choice, strategy_issue
from .strategy import Node, StrategyResult
from .table_state import TableState
from .types import ActionSequence

logger = logging.getLogger(__name__)

RANKS = list("AKQJT98765432")
SUITS = list("cdhs")
DECK = [rank + suit for rank in RANKS for suit in SUITS]
#: What a hold'em key uses instead of parentheses to say whether the two cards share a suit.
HOLDEM_SUFFIXES = ("s", "o")
#: Shared source for callers that do not bring their own, so the type of a deal is one
#: thing rather than "a Random, or else the random module".
_RANDOM = random.Random()

VERDICTS = ("Correct", "Inaccuracy", "Mistake", BLUNDER)


@dataclass(frozen=True)
class Spot:
    """One drillable decision: who is to act, and what has happened before them."""

    label: str
    hero: str
    line: ActionSequence


@dataclass(frozen=True)
class Question:
    """A spot dealt to a hand, with the solver's answer already read.

    ``results`` is what the strategy provider answered, already stripped of the actions
    the tree does not hold: a node whose files do not carry the hand is an empty answer,
    not a nameless action to press. ``table`` is what the line of play left on the table,
    when it could be worked out; a tree whose sizings cannot be read still asks its
    question, without the numbers.
    """

    spot: Spot
    hand: str
    results: tuple[StrategyResult, ...]
    table: TableState | None = None
    #: The decision as the provider resolved it: every implied fold written out, every
    #: generic raise replaced by the sizing the source holds. The spot's own line is
    #: implicit, and a node is identified by its explicit one -- recording the implicit
    #: line would key the same decision two ways depending on which screen asked for it,
    #: splitting one leak into two rows or merging two nodes that only look alike.
    node: Node | None = None
    #: The source's complete legal choices, independent of this hand's exported range rows.
    legal_actions: tuple[str, ...] = ()

    def actions(self) -> list[str]:
        """The actions this node offers, which are the only answers to allow."""
        return [result.action for result in self.results]


@dataclass(frozen=True)
class Verdict:
    """What an answer cost, and what that makes it."""

    label: str
    loss: float
    chosen: str
    best: str

    @property
    def correct(self) -> bool:
        return self.label == "Correct"


@dataclass
class _MixRun:
    target: dict[str, float]
    played: dict[str, int]
    scored: float | None = None


@dataclass
class Session:
    """Running tally of one sitting."""

    hands: int = 0
    ev_loss: float = 0.0
    pot_loss: float = 0.0
    #: Hands whose pot could be worked out, which is what the pot ratio averages over.
    costed_hands: int = 0
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(VERDICTS, 0))
    frequency_brier_total: float = 0.0
    frequency_estimates: int = 0
    mix_runs: dict[tuple[str, ...], _MixRun] = field(default_factory=dict)
    repeated_mix_total_variation: float = 0.0
    repeated_mix_contexts: int = 0

    def record(self, verdict: Verdict, pot: float | None) -> None:
        """Add one answer to the tally.

        :param verdict: What the answer was worth.
        :param pot: Size of the pot the decision was made into, in big blinds, so the loss
            can be reported as a share of what was at stake rather than in the abstract.
            ``None`` when the tree's sizings could not be read, in which case the answer
            still counts and only the ratio abstains.
        """
        self.hands += 1
        self.ev_loss += verdict.loss
        self.counts[verdict.label] += 1
        if pot:
            self.pot_loss += verdict.loss / pot
            self.costed_hands += 1

    def record_frequency(self, estimate: dict[str, float], target: dict[str, float]) -> None:
        """Record one independently collected frequency estimate."""
        self.frequency_brier_total += brier_loss(estimate, target)
        self.frequency_estimates += 1

    def record_mix(self, key: tuple[str, ...], target: dict[str, float], chosen: str) -> None:
        """Track repeated choices for one exact hand and strategy context."""
        if chosen not in target:
            raise ValueError("chosen action is not part of the target mix")
        run = self.mix_runs.get(key)
        if run is not None and run.target != target and run.scored is not None:
            self.repeated_mix_total_variation -= run.scored
            self.repeated_mix_contexts -= 1
        if run is None or run.target != target:
            run = _MixRun(target=dict(target), played=dict.fromkeys(target, 0))
            self.mix_runs[key] = run
        run.played[chosen] += 1
        score = mix_total_variation(run.target, run.played)
        if score is not None:
            # Keep one current score per repeated context; do not overweight a hand just
            # because it has been asked more times than another hand.
            previous = run.scored
            if previous is None:
                self.repeated_mix_contexts += 1
            else:
                self.repeated_mix_total_variation -= previous
            self.repeated_mix_total_variation += score
            run.scored = score

    @property
    def accuracy(self) -> float:
        """Share of answers the solver would not have distinguished from its own."""
        return self.counts["Correct"] / self.hands if self.hands else 0.0

    @property
    def average_pot_loss(self) -> float:
        """Mean EV given up per hand, as a share of the pot played for.

        Over the hands whose pot is known, not over all of them: a tree whose sizings
        cannot be read would otherwise drag the ratio down by counting as a nought.
        """
        return self.pot_loss / self.costed_hands if self.costed_hands else 0.0

    @property
    def average_frequency_brier(self) -> float | None:
        return self.frequency_brier_total / self.frequency_estimates if self.frequency_estimates else None

    @property
    def average_mix_total_variation(self) -> float | None:
        return self.repeated_mix_total_variation / self.repeated_mix_contexts if self.repeated_mix_contexts else None


def deal(num_cards: int, rng: random.Random | None = None) -> str:
    """A random hand of that many cards, as ``"AhKs4h3s"``."""
    source = rng or _RANDOM
    return "".join(source.sample(DECK, num_cards))


def spots_for(seats: list[str]) -> list[Spot]:
    """The decisions a table of these seats offers, in acting order.

    Three families, which is what the reader can build a single node for: opening first in,
    defending against an open, and facing the raise back. Everything a bigger catalogue
    would add -- squeezes, 4bets, blind-on-blind -- is another line of play in the same
    shape, not another mechanism.

    The big blind is the one seat with no unopened decision: everyone folding to it ends
    the hand, and there is no node behind that. What it actually faces there is the small
    blind's limp, which is what the advisor's own grid puts in that column.
    """
    spots = []
    for index, opener in enumerate(seats):
        if index == len(seats) - 1 and len(seats) >= 2:
            limper = seats[-2]
            spots.append(Spot(f"{opener} vs {limper} limp", opener, [(limper, "Call")]))
        else:
            spots.append(Spot(f"{opener} first in", opener, []))
        for defender in seats[index + 1 :]:
            spots.append(Spot(f"{defender} vs {opener} open", defender, [(opener, "Raise")]))
            spots.append(
                Spot(
                    f"{opener} vs {defender} 3bet",
                    opener,
                    [(opener, "Raise"), (defender, "Raise")],
                )
            )
    return spots


def hand_for_key(key: str, rng: random.Random | None = None) -> str | None:
    """A concrete hand that the converter turns back into this stored key.

    Range files hold hands in the solver's canonical form -- ``"(3K)(4A)"``, ``"2QKA"`` --
    which names ranks and which of them share a suit, never the suits themselves. To ask a
    node about a hand it holds, one of the hands behind the key has to be dealt back out:
    each parenthesised group takes a suit of its own, and so does each loose rank, since
    two loose ranks sharing one would have been written as a group.

    The result is checked by converting it back. A key that does not survive the round trip
    is not one this can deal, and is skipped rather than guessed at.

    The key is normalised first. Monker 2 writes the same hand in another order --
    ``"AK(23)"`` where Monker 1 writes ``"KA(23)"`` -- and a file holds whichever its
    solver produced, so a raw key would otherwise be refused and its node skipped.

    :return: A hand such as ``"3hKh4sAs"``, or ``None`` if the key cannot be realised.
    """
    from .hand_convert_helper import convert_hand, normalize_monker_hand

    source = rng or _RANDOM
    try:
        canonical = normalize_monker_hand(key)
    except (AttributeError, IndexError, KeyError):
        return None

    if len(canonical) == 3 and canonical[-1] in HOLDEM_SUFFIXES:
        return holdem_hand_for_key(canonical, source)

    groups = re.findall(r"\(([^)]*)\)|(.)", canonical)
    ranks_by_group = [suited or loose for suited, loose in groups]
    if not ranks_by_group or len(ranks_by_group) > len(SUITS):
        return None
    if any(rank not in RANKS for group in ranks_by_group for rank in group):
        return None

    suits = source.sample(SUITS, len(ranks_by_group))
    hand = "".join(rank + suit for group, suit in zip(ranks_by_group, suits) for rank in group)
    return hand if convert_hand(hand) == canonical else None


def holdem_hand_for_key(key: str, source: random.Random) -> str | None:
    """A two-card hand for a hold'em key such as ``"AKs"`` or ``"AKo"``.

    Those carry their suitedness in a letter rather than in parentheses, so the group
    parser reads the ``s`` or the ``o`` as a rank and refuses the whole key -- which left
    a hold'em node unaskable unless its key was a pair.
    """
    from .hand_convert_helper import convert_hand

    high, low, suffix = key[0], key[1], key[2]
    if high not in RANKS or low not in RANKS:
        return None

    if suffix == "s":
        suit = source.choice(SUITS)
        hand = f"{high}{suit}{low}{suit}"
    else:
        first, second = source.sample(SUITS, 2)
        hand = f"{high}{first}{low}{second}"
    return hand if convert_hand(hand) == key else None


def gradable(
    results: Sequence[StrategyResult],
    chips_per_bb: float | None = None,
    legal_actions: Sequence[str] | None = None,
) -> bool:
    """Whether a node's entries can be scored against one another.

    Monker omits the EV for a hand the board makes impossible -- for the hand, so across
    the node -- and a node with an unknown EV has nothing to grade the answer by: the
    best action is unknown, and an action whose EV is missing has no cost to measure.

    Stated once, here, because two screens have to agree on it: the trainer passes such a
    spot over rather than asking and then refusing, and the node explorer offers to drill
    a decision only where this holds. A button that drills a node the trainer will not
    ask about is a button that reports there was nothing to answer.
    """
    return not strategy_issue(results, legal_actions, chips_per_bb)


def grade(
    results: Sequence[StrategyResult],
    chosen: str,
    chips_per_bb: float,
    *,
    legal_actions: Sequence[str] | None = None,
) -> Verdict:
    """Score an answer by what it gives up against the best action of the node.

    :param results: The node, as the provider answered it; an entry whose EV the source
        omitted (a hand the board makes impossible) has ``None`` and cannot be scored.
    :param chosen: The action answered.
    :param chips_per_bb: What the solver's EV unit is worth in big blinds.
    :return: The verdict, with the loss in big blinds.
    :raises ValueError: if the node holds nothing this can score -- every entry's EV is
        absent, or the answered action's is. Callers skip such a node before asking.
    """
    score = score_choice(results, chosen, chips_per_bb, legal_actions=legal_actions)
    if not score.eligible:
        raise ValueError(score.reason)
    if score.best_action is None:
        raise ValueError("Score is missing its best action")
    if score.loss_bb is None:  # defensive: eligible scores always carry a loss
        raise ValueError("Score is missing its EV loss")
    loss = score.loss_bb
    for limit, label in DEFAULT_THRESHOLDS:
        if loss <= limit:
            return Verdict(label, loss, chosen, score.best_action)
    return Verdict(BLUNDER, loss, chosen, score.best_action)


def _ev(result: StrategyResult) -> float:
    """The EV of an entry the caller has already found to carry one."""
    if result.ev is None:  # pragma: no cover - grade filters these out first
        raise ValueError("An entry without an EV has no cost")
    return result.ev
