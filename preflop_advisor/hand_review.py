#!/usr/bin/env python3
"""Real hands, against the solver: what was played, what the solver would have done, and why.

A solver solution answers what to do in an abstract game. A hand history answers what a
person did in a real one. This module is the meeting of the two, and almost all of it is
about *not* claiming more of a match than there is: a real raise of three big blinds is not
the tree's pot-sized raise, a hand from a six-handed game is not the heads-up tree, and an
EV comparison made across that gap is a number that looks like knowledge and is not.

So a decision comes out of here with a status, and the status is the point:

===============  ===================================================================
``exact``        The decision, and every sizing before it, is what the tree holds.
``sized``        The same decision, through a raise that is within the tolerance of a
                 stored one -- the real world rounds, the export does not -- or through
                 the only raise the tree holds, where the history does not say what was
                 played and the tree leaves no doubt about it.
``ambiguous``    Two or more stored actions are within tolerance of what was played, or
                 the history does not say what the amount was and the tree holds more
                 than one: it cannot say which one this hand went through.
``no node``      A simulation fits the hand, but holds no decision on this line.
``no simulation`` Nothing configured is this game, at this table size, this deep.
``ambiguous simulation``
                 Two simulations are equally compatible and the policy refuses to settle
                 them: either may be used, and which one is the user's call.
``unsupported``  The hand cannot be read -- cards that do not convert, a line with no
                 seat at the table -- and nothing is claimed about it.
===============  ===================================================================

The EV of a decision is only ever read off a **matched** node, for the hand's own canonical
key, and only where the source reports EVs at all. An unmatched hand gets no frequencies, no
best action and no loss: "no compatible simulation" is an answer, and a fabricated one is
worse than none.

Which simulation a hand is even eligible for is decided before a single node is walked, by
:mod:`preflop_advisor.simulation_catalog`: variant, table size, depth, ante and rake have to
agree, and the judgement that got a simulation there travels with every match as
:attr:`Match.comparison`, so a screen can show it and so an EV is only ever computed when
that judgement was close enough to deserve one. Nothing here decides what "close enough"
means; it asks.

Where a number does come back, it is in big blinds -- the unit the trainer grades in -- and
the spot it came from is a :class:`~preflop_advisor.trainer.Spot` and a
:class:`~preflop_advisor.trainer_filters.TrainerFilter`, so "train these mistakes" is the
trainer's own narrowing rather than a second trainer that behaves almost the same.

Sizings are compared as *amounts*, computed with the pot-limit arithmetic the table is drawn
with (:func:`preflop_advisor.table_state.table_state`), and never as shares of the pot. A
share is not one number for one hand: the small blind's pot-sized raise comes to three big
blinds and the button's to three and a half, so "100% of the pot" means two different raises
at one table, and comparing shares would match the wrong one of them.

The document this reads
-----------------------

One shape, read from one place: :func:`parse_document` takes a mapping, so an fpdb-3
exporter, a local API endpoint, a converter script and a hand-written file all arrive the
same way and nothing here knows which one it was. What the mapping must hold::

    {
      "version": 1,                       # the payload this module reads; another is refused
      "hands": [
        {
          "hand_id": "2024-05-01 #1234",  # anything unique: it names the row
          "played_at": "2024-05-01 20:15",
          "hero": "BU",                   # the seat, spelled as the tree spells it
          "hero_cards": "AhKs4h3s",       # dealt cards, or the export's own hand key
          "game": "PLO",
          "table_size": 6,
          "effective_stack_bb": 100.0,
          "ante_bb": 0.0,
          "site": "PokerStars",            # optional labels: a name, never an identity
          "stake_label": "PLO50",
          "rake_profile": "PS_PLO50",     # resolves through the user's [RakeProfiles]
          "rake_percent": 4.5,
          "seats": ["UTG", "MP", "CO", "BU", "SB", "BB"],   # acting order, blinds last
          "actions": [
            {"seat": "SB", "action": "Raise", "to_bb": 3.0},
            {"seat": "BB", "action": "Fold"},
            {"seat": "BU", "action": "Call"}
          ]
        }
      ]
    }

Everything is in big blinds: ``effective_stack_bb``, ``ante_bb`` and every ``to_bb``. The
adapter between a hand history and this module is where the stakes are divided out, once, so
no comparison further in has a unit to get wrong.

``to_bb`` is what a raise raises *to*, in big blinds -- not what it adds -- and it is what
makes a sizing comparable at all: a raise whose amount the history omits is a decision this
matcher cannot size, and it says so rather than taking whichever sizing the tree happens to
hold first. ``actions`` are in acting order, folds included, and only the hero's own turns
become decisions. ``seats`` is the acting order when the history knows it, which is what makes
a decision's pot a number: the blinds are posted by the last two seats of it. A hand whose
line reaches a seat the tree does not have, or whose cards do not convert, is reported as a
problem beside the hands that did read: one unreadable hand does not refuse the file.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .hand_classes import ranks_of
from .hand_convert_helper import RANKS, SUITS, hand_key_of, looks_like_cards
from .scoring import MISTAKE_THRESHOLD_BB, PRACTICE_THRESHOLD_BB, Score, score_choice
from .simulation_catalog import (
    INCOMPATIBLE,
    RAISE_KINDS,
    Candidate,
    Compatibility,
    CompatibilityReport,
    Policy,
    SimulationCatalog,
    SimulationQuery,
    _provider_action_kind,
    action_set,
    catalog_of,
    kind_of_action,
    raise_to_bb,
)
from .sizings import Sizing
from .strategy import (
    Node,
    SimulationMetadata,
    StrategyProvider,
    StrategyResult,
    node_for,
    node_identity,
    read_strategy,
    review_source_identity,
)
from .strategy_generation import GenerationError, PinnedGeneration
from .table_state import BIG_BLIND, SMALL_BLIND
from .trainer import Spot
from .trainer_filters import family_of
from .types import ActionSequence

logger = logging.getLogger(__name__)

#: The version of the payload this reads. A document declaring another one is refused rather
#: than parsed hopefully: the fields it does not have would read as blanks.
PAYLOAD_VERSION = 1
PAYLOAD_SCHEMA = "fpdb-3/preflop-hand-review"
#: The statuses a decision can carry, worst news last.
STATUSES = ("exact", "sized", "ambiguous", "no node", "no simulation", "ambiguous simulation", "unsupported")
#: A status that means the decision was matched to a node, and therefore has a strategy.
MATCHED_STATUSES = ("exact", "sized")
#: How close a real raise has to come to a stored one to be called the same raise, in big
#: blinds. Compared as amounts rather than as shares of the pot, because one share is two
#: different raises at one table: the small blind's pot-sized raise comes to three big blinds
#: and the button's to three and a half. A tenth of a big blind is wider than a solver's own
#: rounding and narrower than the gap between two of its buttons at these depths.
SIZING_TOLERANCE_BLINDS = 0.15
#: How much deeper or shallower a configured simulation may be than the real table before it
#: stops being the same game. Ten big blinds of a hundred.
STACK_TOLERANCE_BB = 10.0
ACTION_STACK_TOLERANCE_BB = 0.1
#: How many decisions a "train my mistakes" session takes from the top of the ranking. Small
#: enough that every spot in it is one the user meant to work on.
MISTAKE_LIMIT = 10
#: How many of a node's own hands to try when the one asked about is not in it, which happens
#: on a truncated export. Drawn from what the node holds, so the first realisable one answers.
# Kept as the public close-decision threshold used by the review panel's practice queue.
MIN_LOSS_BB = PRACTICE_THRESHOLD_BB


@dataclass(frozen=True)
class RealAction:
    """One preflop action of a real hand, as the history recorded it."""

    seat: str
    action: str
    #: What a raise raises *to*, in big blinds, when the history says. Without it the raise
    #: cannot be compared to anything the solver holds, and the decision behind it is not
    #: matched on sizing.
    to_bb: float | None = None
    #: Chips added by this action, distinct from the total commitment ``to_bb``.
    added_bb: float | None = None
    pot_before_bb: float | None = None
    effective_stack_bb: float | None = None
    to_call_bb: float | None = None
    all_in: bool = False
    source_index: int | None = None
    seat_no: int | None = None
    source_action: str = ""
    street: str = "PREFLOP"
    is_hero: bool | None = None
    source_to_bb: float | None = None

    @property
    def kind(self) -> str:
        """The provider's action kind, preserving an explicit all-in label for display.

        Use :attr:`betting_kind` when comparing opportunity families or legal actions. The
        raw all-in label is useful to show the action the source actually recorded.
        """
        kind = kind_of_action(self.action)
        if kind == "Call" and self.to_call_bb is not None and self.to_call_bb <= 1e-9:
            return "Check"
        return kind

    @property
    def betting_kind(self) -> str:
        """Resolve an all-in as a call or raise only when its legal amount is known."""
        kind = kind_of_action(self.action)
        if kind == "Call" and self.to_call_bb is not None and self.to_call_bb <= 1e-9:
            return "Check"
        if kind == "AllIn":
            if not self.all_in or self.added_bb is None or self.to_call_bb is None:
                return "Unknown"
            return "Call" if self.added_bb <= self.to_call_bb + 1e-9 else "Raise"
        return kind


@dataclass(frozen=True)
class RealHand:
    """One played hand, in the terms a solver decision can be described in.

    The fields the matcher needs are the ones the *game* has: what variant, how many seated,
    how deep, what the blinds were. The ones it needs for the *decision* are the hero's seat,
    the hero's cards, and the actions before each of the hero's turns.
    """

    hand_id: str
    hero: str
    hero_cards: str
    actions: tuple[RealAction, ...]
    played_at: str = ""
    game: str = "PLO"
    table_size: int = 6
    stack_bb: float = 100.0
    ante_bb: float = 0.0
    #: The seats in acting order, blinds last, when the history says. What makes a decision's
    #: pot a number: without it, nobody knows which seat had posted the small blind, and a pot
    #: built on a guess at that is a number about a table nobody played at.
    seats: tuple[str, ...] = ()
    table: str = ""
    source: str = ""
    #: The room, stake and rake profile the history states, when it states any. Labels and
    #: nothing more: they are what lets the catalog recognise a simulation whose rake is
    #: declared under a profile, and they never decide what a strategy is. Without them a
    #: hand is still reviewed, with the rake reported as unknown rather than assumed equal.
    site: str = ""
    stake_label: str = ""
    rake_profile: str = ""
    rake_percent: float | None = None
    rake_cap: float | None = None
    rake_cap_unit: str = ""
    small_blind_bb: float = 0.5
    big_blind_bb: float = 1.0
    blinds_stated: bool = False
    seat_stacks_bb: tuple[tuple[str, float | None], ...] = ()
    game_type: str = ""
    tournament_context: bool | None = None
    game_stated: bool = True
    table_size_stated: bool = True
    stack_stated: bool = True
    ante_stated: bool = True
    payout_model: str = ""
    selected_decision: int | None = None
    unsupported_betting_context: str = ""

    @property
    def hand_key(self) -> str | None:
        """The hero's hand as the solver spells it, or ``None`` if it cannot be read.

        ``None`` for a hand whose rank count is not what the game deals: comparing a hold'em
        hand against a four-card tree would find nothing and look like a solver behaviour
        rather than a mismatch of games.
        """
        cards = str(self.hero_cards).strip()
        key = hand_key_of(cards)
        if not key:
            return None
        expected = {"PLO": 4, "PLO8": 4, "PLO5": 5, "NL": 2}.get(str(self.game).upper(), 4)
        return key if len(ranks_of(key)) == expected else None

    def decisions(self) -> list[RealDecision]:
        """The hero's preflop decisions, in the order the hand reached them.

        A decision is the hero's turn: the line of play before it, what the hero did, and what
        the pot and the call were when it came. Reconstructed by walking the history once,
        tracking who has put in what -- which is what makes the second decision of a hand a
        decision about *that* line, at *that* pot, rather than about the first one again.
        """
        decisions: list[RealDecision] = []
        line: ActionSequence = []
        posted = self.posted()
        contributed = {seat: 0.0 for seat in self.seats}
        contributed.update(posted)
        pot: float | None = (
            _blinds_pot(self.ante_bb, self.table_size, self.small_blind_bb, self.big_blind_bb) if posted else None
        )
        level: float | None = BIG_BLIND
        for index, action in enumerate(self.actions):
            effective_action = action
            if (
                action.betting_kind == "Raise"
                and action.to_bb is None
                and action.added_bb is not None
                and action.seat in contributed
            ):
                effective_action = replace(
                    action,
                    to_bb=contributed.get(action.seat, 0.0) + action.added_bb,
                )
            if action.seat == self.hero:
                decisions.append(
                    RealDecision(
                        hand=self,
                        index=index,
                        line=tuple(line),
                        taken=effective_action,
                        pot_bb=action.pot_before_bb if action.pot_before_bb is not None else pot,
                        reconstructed_pot_bb=pot,
                        pot_discrepancy_bb=(
                            action.pot_before_bb - pot if action.pot_before_bb is not None and pot is not None else None
                        ),
                        reconstructed_effective_stack_bb=_remaining_effective_stack(self, index),
                        reopening_issue=_action_reopening_issue(self.actions[: index + 1]),
                    )
                )
            line.append((action.seat, action.betting_kind))
            pot, level = _after(pot, level, contributed, effective_action)
        return decisions

    def posted(self) -> dict[str, float]:
        """What is in front of each seat before anyone acts: the two blinds, in big blinds.

        Empty when the history does not say which seats they were. The blinds are posted by the
        last two seats of the acting order, and a history that names no order leaves them
        unnamed -- at which point no seat's raise can be told apart from the blind it already
        had in, and the pot is reported as unknown rather than as a plausible number.
        """
        if len(self.seats) < 2:
            return {}
        return {self.seats[-2]: self.small_blind_bb, self.seats[-1]: self.big_blind_bb}


@dataclass(frozen=True)
class RealDecision:
    """One of the hero's turns: what had happened, and what the hero did with it."""

    hand: RealHand
    index: int
    line: tuple[tuple[str, str], ...]
    taken: RealAction
    #: The pot the decision was made into, in big blinds, or ``None`` once a raise before it
    #: came without an amount: the pot after an unsized raise is not knowable, and a number
    #: that quietly treated the raise as a call would be smaller than the real one.
    pot_bb: float | None = None
    #: The independently reconstructed pot and the producer's delta, when both are known.
    reconstructed_pot_bb: float | None = None
    pot_discrepancy_bb: float | None = None
    reconstructed_effective_stack_bb: float | None = None
    reopening_issue: str = ""

    @property
    def effective_stack_discrepancy_bb(self) -> float | None:
        """The producer's remaining effective stack minus the independent reconstruction."""
        reported = self.taken.effective_stack_bb
        rebuilt = self.reconstructed_effective_stack_bb
        return reported - rebuilt if reported is not None and rebuilt is not None else None

    @property
    def source_decision_id(self) -> str:
        """An opaque, relocation-stable identity for this source decision.

        File paths are deliberately excluded: moving or renaming an imported hand file must
        not change its history identity, and the identifier must not disclose a local path.
        The hand's own ID and decision facts distinguish separate hero turns.
        """
        hand = self.hand
        facts = (
            hand.site,
            hand.stake_label,
            hand.table,
            hand.played_at,
            hand.hand_id,
            hand.hero,
            hand.hero_cards.replace(" ", ""),
            str(self.index),
            repr(self.line),
            self.taken.seat,
            self.taken.kind,
            repr(self.taken.to_bb),
            repr(self.taken.added_bb),
        )
        return hashlib.sha256("\0".join(facts).encode("utf-8")).hexdigest()

    @property
    def hero(self) -> str:
        return self.hand.hero

    @property
    def family(self) -> str:
        """The opportunity before this decision, independent of the action taken."""
        return family_of(list(self.line), self.hand.hero)

    @property
    def response_kind(self) -> str:
        """The hero's actual response, kept separate from the opportunity family."""
        return self.taken.kind

    def spot(self, node: Node | None = None) -> Spot:
        """The drillable spot this decision is, as the trainer names spots.

        The line is the real one, so a decision reached through a limped pot keeps its own
        identity; the label says where it came from, because a session made of real hands has
        to be able to say so.
        """
        line = list(node.path) if node is not None else list(self.line)
        hero = node.hero if node is not None else self.hand.hero
        return Spot(f"{hero} {self.family} ({self.hand.hand_id})", hero, line)


@dataclass(frozen=True)
class Match:
    """What a decision could be matched to, and how sure that is."""

    status: str
    simulation: str = ""
    node: Node | None = None
    #: The solver action the hero's action corresponds to, when one could be identified.
    taken_action: str | None = None
    note: str = ""
    #: What the simulation is to this hand, when the match went through one. The catalog's
    #: judgement travels with the match rather than being looked up again, so the panel that
    #: shows it and the review that priced it are reading one result.
    comparison: Compatibility | None = None
    #: Whether the user picked the simulation by hand rather than the catalog choosing it.
    overridden: bool = False

    @property
    def matched(self) -> bool:
        return self.status in MATCHED_STATUSES

    @property
    def comparable(self) -> bool:
        """Whether an EV may be read off this match, as the catalog judged the simulation.

        A match nobody judged -- one built without a catalog -- is comparable: that is how
        this class behaved before there was a catalog, and a class that silently stopped
        pricing its own matches would be a worse default than the honest one.
        """
        return self.matched and (self.comparison is None or self.comparison.comparable)

    @property
    def compatibility(self) -> str:
        """The compatibility status, or an empty string when nothing judged it."""
        return "" if self.comparison is None else self.comparison.status


@dataclass(frozen=True)
class ReviewedTrainingSource:
    """Source decisions and publication identity for a reviewed training queue."""

    source_ids: tuple[str | None, ...]
    generation_identity: str | None
    legacy_source_identity: str | None = None


@dataclass(frozen=True)
class ReviewedDecision:
    """One real decision, with whatever the solver says about it -- and only that much."""

    decision: RealDecision
    match: Match
    mix: tuple[StrategyResult, ...] = ()
    taken_ev: float | None = None
    best_ev: float | None = None
    score: Score | None = None
    #: The publication actually read for this decision, when one was pinned.
    generation_identity: str | None = None
    legacy_source_identity: str | None = None
    #: Provider-resolved kinds preserve custom action labels and their declared sizings.
    taken_kind: str | None = None
    best_kind: str | None = None

    @property
    def status(self) -> str:
        return self.match.status

    @property
    def simulation(self) -> str:
        return self.match.simulation

    @property
    def node_identity(self) -> str:
        """The matched node's stable name, or the real line's when nothing matched."""
        node = self.match.node or node_for(self.decision.hand.hero, list(self.decision.line))
        return node_identity(node)

    @property
    def best_action(self) -> str | None:
        """The solver's own choice, when there is a strategy to read one from."""
        if self.score is not None:
            return self.score.best_action
        scored = [result for result in self.mix if result.ev is not None]
        if not scored:
            return None
        return max(scored, key=lambda result: result.ev or 0.0).action

    @property
    def error_type(self) -> str | None:
        """Describe the played and best action kinds only for a priced practice loss."""
        loss = self.ev_loss_bb
        if not self.match.matched or loss is None or loss < MIN_LOSS_BB:
            return None
        if not self.match.taken_action or not self.best_action:
            return None

        def action_kind(action: str, resolved: str | None) -> str:
            kind = resolved or kind_of_action(action)
            return "Raise" if kind in RAISE_KINDS else kind

        played = action_kind(self.match.taken_action, self.taken_kind)
        best = action_kind(self.best_action, self.best_kind)
        if "Unknown" in (played, best):
            return None
        # A raise-to-raise loss is a sizing comparison between solver actions.
        if played == best and (played != "Raise" or self.match.taken_action == self.best_action):
            return None
        return f"{played} → {best}"

    @property
    def ev_loss_bb(self) -> float | None:
        """What the hero's action cost, in big blinds, or ``None`` when it cannot be said.

        ``None`` rather than zero for every case where the comparison would be invented: an
        unmatched decision, a tree without EVs, an action the solver does not hold.
        """
        if self.score is not None:
            return self.score.loss_bb
        if not self.match.matched or self.taken_ev is None or self.best_ev is None:
            return None
        return max(0.0, self.best_ev - self.taken_ev)


def _blinds_pot(
    ante_bb: float, players: int, small_blind_bb: float = SMALL_BLIND, big_blind_bb: float = BIG_BLIND
) -> float:
    """The pot the blinds and antes make before anyone acts, in big blinds."""
    return small_blind_bb + big_blind_bb + ante_bb * max(players, 0)


def _after(
    pot: float | None,
    level: float | None,
    contributed: dict[str, float],
    action: RealAction,
) -> tuple[float | None, float | None]:
    """The pot and the betting level after one action, tracking who has put in what.

    A raise to ``X`` adds ``X`` minus what that seat had already put in -- a big blind raising
    to three has added two, not three -- and a call adds the difference up to the current
    level. That is what makes the pot, and therefore the size of the decision, the pot it was
    actually made into.

    A raise with no amount in the history takes the pot away with it. The raise did add
    *something*, and a pot computed as though the raise had been a call would be smaller than
    the real one by exactly that something -- which is worse than saying it is unknown.
    """
    seat = action.seat
    already = contributed.get(seat, 0.0)
    if level is None and action.to_call_bb is not None and seat in contributed:
        level = already + action.to_call_bb
    if action.betting_kind in ("Fold", "Check", "Unknown"):
        return pot, level
    if action.betting_kind == "Raise":
        if action.to_bb is None:
            contributed.pop(seat, None)
            return None, None
        added = max(0.0, action.added_bb if action.added_bb is not None else action.to_bb - already)
        contributed[seat] = action.to_bb
        return (None if pot is None else pot + added), action.to_bb if level is None else max(level, action.to_bb)
    if action.to_bb is not None:
        committed = action.to_bb if level is None else min(level, action.to_bb)
        added = max(0.0, committed - already)
    elif action.added_bb is not None:
        if seat not in contributed:
            return None, level
        added = max(0.0, action.added_bb)
        committed = already + added
        if level is not None:
            committed = min(level, committed)
    elif level is None:
        contributed.pop(seat, None)
        return None, None
    else:
        committed = level
        added = max(0.0, committed - already)
    contributed[seat] = committed
    return (None if pot is None else pot + added), level


def _normalize_action_commitments(
    actions: tuple[RealAction, ...], seats: tuple[str, ...], small_blind_bb: float, big_blind_bb: float
) -> tuple[RealAction, ...]:
    """Resolve incremental raises only when the actor's prior commitment is known."""
    contributed = {seat: 0.0 for seat in seats}
    if len(seats) >= 2:
        contributed[seats[-2]] = small_blind_bb
        contributed[seats[-1]] = big_blind_bb
    level: float | None = BIG_BLIND
    normalized: list[RealAction] = []
    for action in actions:
        if level is None and action.to_call_bb is not None and action.seat in contributed:
            level = contributed[action.seat] + action.to_call_bb
        prior = contributed.get(action.seat)
        to_call = action.to_call_bb
        if to_call is None and level is not None and prior is not None:
            to_call = max(level - prior, 0.0)
        added = action.added_bb
        if added is None and action.to_bb is not None and prior is not None:
            added = max(action.to_bb - prior, 0.0)
        contextual = replace(action, to_call_bb=to_call, added_bb=added)
        effective = _resolve_action_commitment(contextual, contributed)
        normalized.append(effective)
        if effective.betting_kind in ("Fold", "Check", "Unknown"):
            continue
        if effective.betting_kind == "Raise":
            level = _update_raised_commitment(effective, contributed, level)
        else:
            _update_called_commitment(effective, contributed, level)
    return tuple(normalized)


def _resolve_action_commitment(action: RealAction, contributed: Mapping[str, float]) -> RealAction:
    """Use added chips to resolve a raise only when its prior contribution is known."""
    if action.betting_kind != "Raise" or action.to_bb is not None or action.added_bb is None:
        return action
    if action.seat not in contributed:
        return action
    return replace(action, to_bb=contributed[action.seat] + action.added_bb)


def _update_raised_commitment(action: RealAction, contributed: dict[str, float], level: float | None) -> float | None:
    """Record or invalidate the actor's commitment after a raise."""
    if action.to_bb is None:
        contributed.pop(action.seat, None)
        return None
    contributed[action.seat] = action.to_bb
    return action.to_bb if level is None else max(level, action.to_bb)


def _update_called_commitment(action: RealAction, contributed: dict[str, float], level: float | None) -> None:
    """Record a call total where the prior commitment and amount are known."""
    if action.to_bb is not None:
        contributed[action.seat] = action.to_bb if level is None else min(level, action.to_bb)
    elif action.added_bb is not None and action.seat in contributed:
        total = contributed[action.seat] + action.added_bb
        contributed[action.seat] = total if level is None else min(level, total)
    elif action.seat in contributed and level is not None:
        contributed[action.seat] = level
    else:
        contributed.pop(action.seat, None)


def _action_reopening_issue(actions: tuple[RealAction, ...]) -> str:
    """Check only this decision's prefix, so later actions cannot taint an earlier choice."""
    level: float | None = BIG_BLIND
    last_full_raise = BIG_BLIND
    last_acted: dict[str, float] = {}
    for action in actions:
        issue, level, last_full_raise = _reopening_step(action, level, last_full_raise, last_acted)
        if issue:
            return issue
    return ""


def _reopening_step(
    action: RealAction, level: float | None, last_full_raise: float, last_acted: dict[str, float]
) -> tuple[str, float | None, float]:
    """Apply one action to the level and each seat's last acted-at level."""
    if level is None:
        return "the betting state is unknown after an unsized raise", level, last_full_raise
    if action.betting_kind in ("Fold", "Check", "Unknown"):
        last_acted[action.seat] = level
        return "", level, last_full_raise
    if action.betting_kind != "Raise":
        last_acted[action.seat] = level
        return "", level, last_full_raise
    return _reopening_raise_step(action, level, last_full_raise, last_acted)


def _reopening_raise_step(
    action: RealAction, level: float, last_full_raise: float, last_acted: dict[str, float]
) -> tuple[str, float | None, float]:
    """Validate one raise, including rights restored by cumulative short all-ins."""
    if action.to_bb is None:
        return "", None, last_full_raise
    if action.to_bb <= level:
        last_acted[action.seat] = level
        return "", level, last_full_raise
    if action.seat in last_acted and level - last_acted[action.seat] + 1e-6 < last_full_raise:
        return f"the action was not reopened for {action.seat} after the prior raise", level, last_full_raise
    increment = action.to_bb - level
    full_raise = increment + 1e-6 >= last_full_raise
    if not full_raise and not (action.all_in or action.kind == "AllIn"):
        return "a raise below the minimum is not marked all-in", level, last_full_raise
    level = action.to_bb
    if full_raise:
        last_full_raise = increment
    last_acted[action.seat] = level
    return "", level, last_full_raise


def _remaining_effective_stack(hand: RealHand, before_action: int) -> float | None:
    """Rebuild the actor's effective remaining stack from complete initial seat stacks."""
    stacks = _complete_initial_stacks(hand)
    if stacks is None:
        return None
    remaining = {seat: float(stacks[seat] or 0.0) - hand.ante_bb for seat in hand.seats}
    street_committed = hand.posted()
    for seat, amount in street_committed.items():
        remaining[seat] -= amount
    active = set(hand.seats)
    if _account_action_prefix(hand.actions[:before_action], street_committed, remaining, active) is None:
        return None
    return _effective_remaining(hand.hero, remaining, active)


def _account_action_prefix(
    actions: Sequence[RealAction],
    street_committed: dict[str, float],
    remaining: dict[str, float],
    active: set[str],
) -> float | None:
    """Rebuild each stack and the current level through the actions before a decision."""
    level = BIG_BLIND
    for action in actions:
        next_level = _account_remaining_action(action, street_committed, remaining, active, level)
        if next_level is None:
            return None
        level = next_level
    return level


def _effective_remaining(hero: str, remaining: Mapping[str, float], active: set[str]) -> float | None:
    """The actor's stack capped by the deepest active opponent's remaining stack."""
    actor = remaining.get(hero)
    opponents = [remaining[seat] for seat in active if seat != hero]
    if actor is None:
        return None
    return min(actor, max(opponents)) if opponents else actor


def _complete_initial_stacks(hand: RealHand) -> dict[str, float] | None:
    """Return every initial stack only when the payload states a value for every seat."""
    stacks = dict(hand.seat_stacks_bb)
    if not hand.seats or set(hand.seats) - stacks.keys() or any(stacks[seat] is None for seat in hand.seats):
        return None
    return {seat: float(stacks[seat] or 0.0) for seat in hand.seats}


def _account_remaining_action(
    action: RealAction,
    street_committed: dict[str, float],
    remaining: dict[str, float],
    active: set[str],
    level: float,
) -> float | None:
    """Apply one prior action to independently reconstructed stacks and betting state."""
    if action.betting_kind == "Fold":
        active.discard(action.seat)
        return level
    if action.betting_kind in ("Check", "Unknown"):
        return level
    prior = street_committed.get(action.seat, 0.0)
    committed = _committed_action_total(action, prior, level)
    if committed is None:
        return None
    street_committed[action.seat] = committed
    remaining[action.seat] -= max(0.0, committed - prior)
    return max(level, committed) if action.betting_kind == "Raise" else level


def _committed_action_total(action: RealAction, prior: float, level: float) -> float | None:
    """The known total put in by one raise or call, or ``None`` when it cannot be rebuilt."""
    if action.betting_kind == "Raise":
        return action.to_bb
    if action.to_bb is not None:
        return min(level, action.to_bb)
    if action.added_bb is not None:
        return min(level, prior + action.added_bb)
    return None


# --------------------------------------------------------------------------------------
# Reading a document


@dataclass(frozen=True)
class DocumentReport:
    """What a hand-history document held, and what could not be read from it."""

    path: str
    version: int
    hands: int
    problems: tuple[str, ...] = ()

    def summary(self) -> str:
        lines = [f"Hands: {self.hands:,}", f"Version: {self.version}"]
        if self.problems:
            lines.append(f"Problems: {len(self.problems):,}")
        return "\n".join(lines)


def parse_document(payload: Mapping[str, Any], path: str = "") -> tuple[list[RealHand], DocumentReport]:
    """Every hand a payload holds that can be read, and what the rest of it said.

    :raises ValueError: on a payload from another version of the integration, whose fields
        would read as blanks rather than as what they are. A hand that cannot be read is a
        problem *inside* a readable document, not a refusal of the document.
    :raises TypeError: on something that is not a hand-review payload at all.
    """
    version = payload.get("version", PAYLOAD_VERSION)
    if not isinstance(version, int) or isinstance(version, bool) or version != PAYLOAD_VERSION:
        raise ValueError(f"Hand review payload version {version} is not one this reads ({PAYLOAD_VERSION})")
    schema = payload.get("schema")
    if schema is not None and schema != PAYLOAD_SCHEMA:
        raise ValueError(f"Hand review payload schema {schema!r} is not one this reads ({PAYLOAD_SCHEMA})")
    raw_hands = payload.get("hands")
    if not isinstance(raw_hands, Sequence) or isinstance(raw_hands, (str, bytes)):
        raise TypeError("A hand review payload needs a list of hands")

    hands: list[RealHand] = []
    problems: list[str] = []
    for index, raw in enumerate(raw_hands):
        try:
            hands.append(_real_hand(raw, path))
        except (KeyError, TypeError, ValueError) as error:
            problems.append(f"hand {index + 1}: {error}")
    return hands, DocumentReport(path=path, version=version, hands=len(hands), problems=tuple(problems))


def load_document(path: str | Path) -> tuple[list[RealHand], DocumentReport]:
    """Read a hand-review document from disk.

    :raises ValueError: on a file that is not JSON, or from another version of the format.
    :raises TypeError: on a JSON file that is not a hand-review document.
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not JSON: {error}") from error
    if not isinstance(payload, Mapping):
        raise TypeError(f"{path} does not hold a hand-review document")
    return parse_document(payload, path=str(path))


def _real_hand(raw: Mapping[str, Any], path: str) -> RealHand:
    """One hand, or a :class:`ValueError` saying which field was missing or unreadable."""
    if not isinstance(raw, Mapping):
        raise TypeError("not a hand")
    hero = str(raw.get("hero") or "").strip()
    if not hero:
        raise ValueError("no hero")
    cards = str(raw.get("hero_cards") or raw.get("cards") or "").strip()
    if not cards:
        raise ValueError("no hero cards")
    _validate_hero_cards(cards, raw.get("game"))
    actions = tuple(_real_action(entry) for entry in raw.get("actions") or ())
    if any(action.source_index is not None and action.source_index != index for index, action in enumerate(actions)):
        raise ValueError("action indices must match their positions in the hand")
    if not any(action.seat == hero for action in actions):
        raise ValueError(f"the hero {hero} has no action in this hand")
    selected_decision = _optional_index(raw.get("selected_decision"))
    hero_indices = {index for index, action in enumerate(actions) if action.seat == hero}
    if selected_decision is not None and selected_decision not in hero_indices:
        raise ValueError("selected decision is not a hero action")
    seats = _seats(raw.get("seats"))
    if seats and any(action.seat not in seats for action in actions):
        raise ValueError("an action names a seat outside the table order")
    raw_players = raw.get("players")
    player_seat_numbers: dict[str, int] = {}
    raw_blinds = raw.get("blinds") or {}
    if not isinstance(raw_blinds, Mapping):
        raise TypeError("blinds must be an object")
    small_blind_bb = _optional_float(raw.get("small_blind_bb", raw_blinds.get("sb_bb")))
    big_blind_bb = _optional_float(raw.get("big_blind_bb", raw_blinds.get("bb_bb")))
    if small_blind_bb is None:
        small_amount = _optional_float(raw_blinds.get("sb"))
        big_amount = _optional_float(raw_blinds.get("bb"))
        if small_amount is not None and big_amount:
            small_blind_bb = small_amount / big_amount
            if big_blind_bb is None:
                big_blind_bb = 1.0
    elif big_blind_bb is None:
        big_blind_bb = 1.0
    actions = _normalize_action_commitments(
        actions,
        seats,
        small_blind_bb if small_blind_bb is not None else 0.5,
        big_blind_bb if big_blind_bb is not None else 1.0,
    )
    blinds_stated = small_blind_bb is not None and big_blind_bb is not None
    if isinstance(raw_players, Sequence) and not isinstance(raw_players, (str, bytes)):
        seat_stacks: list[tuple[str, float | None]] = []
        hero_flags: list[tuple[str, bool]] = []
        for player in raw_players:
            if not isinstance(player, Mapping):
                raise TypeError("a player stack must be an object")
            position = str(player.get("position") or "").strip()
            if not position:
                raise ValueError("a player stack has no position")
            if seats and position not in seats:
                raise ValueError("a player position is outside the table order")
            seat_no = _optional_index(player.get("seat_no"))
            if seat_no is not None:
                if seat_no in player_seat_numbers.values():
                    raise ValueError("player seat numbers must be distinct")
                player_seat_numbers[position] = seat_no
            if "is_hero" in player:
                hero_flags.append((position, _boolean(player["is_hero"], "player hero flag")))
            stack = _optional_float(player.get("stack_bb"))
            if stack is not None and stack <= 0:
                raise ValueError("player stacks must be positive")
            seat_stacks.append((position, stack))
        positions = [position for position, _ in seat_stacks]
        if len(set(positions)) != len(positions):
            raise ValueError("player positions must be distinct")
        if hero_flags and (
            len([position for position, is_hero in hero_flags if is_hero]) != 1
            or not any(position == hero and is_hero for position, is_hero in hero_flags)
        ):
            raise ValueError("player hero flags must identify the hand's hero exactly once")
    else:
        seat_stacks = []
    for action in actions:
        expected_seat_no = player_seat_numbers.get(action.seat)
        if action.seat_no is not None and expected_seat_no is not None and action.seat_no != expected_seat_no:
            raise ValueError("an action seat number does not match its player position")
        if action.is_hero is not None and action.is_hero != (action.seat == hero):
            raise ValueError("an action hero flag does not match its player position")
        if (
            action.seat == hero
            and action.seat_no is not None
            and raw.get("hero_seat_no") is not None
            and action.seat_no != _optional_index(raw.get("hero_seat_no"))
        ):
            raise ValueError("the hero action seat number does not match the hero seat number")
    tournament_context = (
        _tournament_context(raw.get("tournament"), "tournament context") if "tournament" in raw else None
    )
    raw_table_size = raw.get("table_size")
    if raw_table_size is None:
        raw_table_size = raw.get("players")
    if isinstance(raw_table_size, Sequence) and not isinstance(raw_table_size, (str, bytes)):
        table_size = len(raw_table_size)
    elif raw_table_size is None:
        table_size = 6
    else:
        table_size = int(raw_table_size)
    if (
        isinstance(raw_players, Sequence)
        and not isinstance(raw_players, (str, bytes))
        and raw.get("table_size") is not None
        and table_size != len(raw_players)
    ):
        raise ValueError("table size does not match the player list")
    if table_size <= 0:
        raise ValueError("table size must be positive")
    stack_bb = _optional_float(raw.get("effective_stack_bb"))
    if stack_bb is None:
        stack_bb = _optional_float(raw.get("stack_bb"))
    stack_stated = stack_bb is not None
    known_stacks = [stack for _, stack in seat_stacks if stack is not None]
    if (
        stack_bb is None
        and len(seat_stacks) == table_size
        and len(known_stacks) == table_size
        and max(known_stacks) - min(known_stacks) <= 1e-6
    ):
        stack_bb = known_stacks[0]
        stack_stated = True
    if stack_bb is None:
        stack_bb = 100.0
    elif stack_bb <= 0:
        raise ValueError("effective stack must be positive")
    ante_bb = _optional_float(raw.get("ante_bb"))
    return RealHand(
        hand_id=str(raw.get("hand_id") or raw.get("id") or ""),
        hero=hero,
        hero_cards=cards,
        actions=actions,
        played_at=str(raw.get("played_at") or ""),
        game=str(raw.get("game") or "PLO").upper(),
        table_size=table_size,
        stack_bb=stack_bb,
        ante_bb=ante_bb if ante_bb is not None else 0.0,
        seats=seats,
        table=str(raw.get("table") or ""),
        source=path,
        site=str(raw.get("site") or raw.get("room") or ""),
        stake_label=str(raw.get("stake_label") or raw.get("stake") or ""),
        rake_profile=str(raw.get("rake_profile") or ""),
        rake_percent=_optional_float(raw.get("rake_percent")),
        rake_cap=_optional_float(raw.get("rake_cap")),
        rake_cap_unit=str(raw.get("rake_cap_unit") or ""),
        small_blind_bb=small_blind_bb if small_blind_bb is not None else 0.5,
        big_blind_bb=big_blind_bb if big_blind_bb is not None else 1.0,
        blinds_stated=blinds_stated,
        seat_stacks_bb=tuple(seat_stacks),
        game_type=str(raw.get("game_type") or ""),
        tournament_context=tournament_context,
        payout_model=_payout_model(raw.get("payout_model")),
        selected_decision=selected_decision,
        unsupported_betting_context=_unsupported_betting_context(raw, raw_blinds),
        game_stated=bool(raw.get("game")),
        table_size_stated=raw.get("table_size") is not None
        or isinstance(raw.get("players"), int)
        or (isinstance(raw.get("players"), Sequence) and not isinstance(raw.get("players"), (str, bytes))),
        stack_stated=stack_stated,
        ante_stated=ante_bb is not None,
    )


def _validate_hero_cards(cards: str, game: Any) -> None:
    """Reject malformed concrete cards while preserving solver-owned abstract hand keys."""
    compact = cards.replace(" ", "")
    expected = {"PLO": 4, "PLO8": 4, "PLO5": 5, "NL": 2}.get(str(game or "").upper())
    if looks_like_cards(compact):
        _validate_concrete_cards(compact, expected)
        return
    if _valid_abstract_hand_key(compact, expected):
        return
    raise ValueError("hero cards do not match the declared game")


def _validate_concrete_cards(cards: str, expected: int | None) -> None:
    """Check concrete card count, rank, suit and physical uniqueness."""
    card_count = len(cards) // 2
    if expected is not None and card_count != expected:
        raise ValueError("hero cards do not match the declared game")
    concrete = [cards[index : index + 2] for index in range(0, len(cards), 2)]
    if any(card[0] not in RANKS or card[1] not in SUITS for card in concrete):
        raise ValueError("hero cards contain an invalid rank or suit")
    if len(set(concrete)) != len(concrete):
        raise ValueError("hero cards contain a duplicate card")


def _valid_abstract_hand_key(key: str, expected: int | None) -> bool:
    """Recognize valid rank-only strategy keys separately from concrete card strings."""
    if _valid_holdem_key(key, expected):
        return True
    if re.fullmatch(r"(?:[AKQJT98765432]+|\([AKQJT98765432]{2,}\))*", key) is None:
        return False
    rank_count = sum(character in RANKS for character in key)
    return 2 <= rank_count <= 6 and (expected is None or rank_count == expected)


def _valid_holdem_key(key: str, expected: int | None) -> bool:
    """The two-card abstraction keys use a suitedness suffix instead of suit groups."""
    if expected not in (None, 2) or len(key) not in (2, 3):
        return False
    if any(rank not in RANKS for rank in key[:2]):
        return False
    if key[0] == key[1]:
        return len(key) == 2
    return len(key) == 3 and key[2] in "so"


def _seats(value: Any) -> tuple[str, ...]:
    """The known acting order, without blank or duplicated seats."""
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise TypeError("seats must be a list")
    seats = tuple(str(seat).strip() for seat in value)
    if any(not seat for seat in seats):
        raise ValueError("seats cannot contain blanks")
    if len(set(seats)) != len(seats):
        raise ValueError("seats must be distinct")
    return seats


def _boolean(value: Any, label: str) -> bool:
    """A declared boolean fact, rejecting truthy strings such as ``\"false\"``."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise TypeError(f"{label} must be a boolean")
    return value


def _tournament_context(value: Any, label: str) -> bool:
    """FPDB sends tournament metadata as an object, or ``None`` for a cash hand."""
    if isinstance(value, Mapping):
        return True
    if value is None:
        return False
    return _boolean(value, label)


def _payout_model(value: Any) -> str:
    """The tournament utility model, if declared in an extended v1 payload."""
    model = str(value or "").strip().lower().replace(" ", "_")
    if model and model not in {"chip_ev", "icm"}:
        raise ValueError("payout model must be chip_ev or icm")
    return model


def _unsupported_betting_context(raw: Mapping[str, Any], blinds: Mapping[str, Any]) -> str:
    """Name posted money the preflop model cannot represent without guessing."""
    if _has_nonstandard_posts(raw, blinds):
        return "non-standard posts or dead money are not modeled"
    return _unsupported_ante_structure(raw)


def _has_nonstandard_posts(raw: Mapping[str, Any], blinds: Mapping[str, Any]) -> bool:
    """Whether the hand declares posts outside the two blinds and supported ante."""
    unsupported = ("straddle_bb", "dead_money_bb", "dead_blind_bb", "button_blind_bb")
    if any((_optional_float(raw.get(name)) or 0.0) > 0 for name in unsupported):
        return True
    if raw.get("posts") or raw.get("additional_posts"):
        return True
    return any(blinds.get(name) not in (None, 0, 0.0, "", False) for name in ("straddle", "dead", "button"))


def _unsupported_ante_structure(raw: Mapping[str, Any]) -> str:
    """Return a reason when the ante cannot be interpreted as a known per-player amount."""
    structure = str(raw.get("ante_structure") or "").strip().lower()
    if structure and structure not in {"per_player", "each_player", "table"}:
        return "this ante structure is not modeled"
    return ""


def _optional_float(value: Any) -> float | None:
    """A number a hand-history payload may or may not carry."""
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{value!r} is not a number") from None
    if not math.isfinite(number):
        raise ValueError(f"{value!r} is not a finite number")
    return number


def _action_amount(raw: Mapping[str, Any], field_name: str) -> float | None:
    """An optional action amount that cannot represent a negative contribution."""
    amount = _optional_float(raw.get(field_name))
    if amount is not None and amount < 0:
        raise ValueError(f"{field_name} must be nonnegative")
    return amount


def _optional_index(value: Any) -> int | None:
    """A nonnegative source action index, where zero is a valid selection."""
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{value!r} is not a nonnegative action index")
    return value


def _real_action(raw: Mapping[str, Any]) -> RealAction:
    """One action of a hand, or a :class:`ValueError` on one that names no seat or no move."""
    if not isinstance(raw, Mapping):
        raise TypeError("not an action")
    seat = str(raw.get("seat") or raw.get("position") or "").strip()
    action = str(raw.get("action") or "").strip()
    if not seat or not action:
        raise ValueError("an action with no seat or no move")
    all_in = _boolean(raw.get("all_in", False), "all-in flag") or kind_of_action(action) == "AllIn"
    return RealAction(
        seat=seat,
        action=action,
        to_bb=_action_amount(raw, "to_bb"),
        added_bb=_action_amount(raw, "amount_bb"),
        pot_before_bb=_action_amount(raw, "pot_before_bb"),
        effective_stack_bb=_action_amount(raw, "effective_stack_bb"),
        to_call_bb=_action_amount(raw, "to_call_bb"),
        all_in=all_in,
        source_index=_optional_index(raw.get("index")),
        seat_no=_optional_index(raw.get("seat_no")),
        source_action=str(raw.get("fpdb_action") or raw.get("action") or ""),
        street=str(raw.get("street") or "PREFLOP").upper(),
        is_hero=_boolean(raw["is_hero"], "action hero flag") if "is_hero" in raw else None,
        source_to_bb=_optional_float(raw.get("to_bb")),
    )


# --------------------------------------------------------------------------------------
# Matching


@dataclass(frozen=True)
class Tolerance:
    """How close is close enough, for the two things that can be a near-miss.

    Explicit and injectable because it is the whole of what "matched approximately" means: a
    test can pin it, and a user whose solver rounds differently can widen it without touching
    the matcher. Sizes are compared in big blinds -- the amount a raise came to, computed with
    the same pot-limit arithmetic the table is drawn with -- because a share of the pot is not
    the same number for two seats of one hand.
    """

    blinds: float = SIZING_TOLERANCE_BLINDS
    stack_bb: float = STACK_TOLERANCE_BB

    def within(self, real: float, stored: float) -> bool:
        """Whether a real raise and a stored one are the same raise, in this tolerance."""
        return abs(real - stored) <= self.blinds


@dataclass(frozen=True)
class Reading:
    """What one simulation made of a real line: the actions it named, and the node it reached.

    ``line`` is the solver's own line, with each raise named by the sizing the simulation
    holds rather than by the kind the history wrote -- which is what makes the match auditable:
    the reader can be shown the exact actions the decision was matched through.
    """

    line: tuple[tuple[str, str], ...] = ()
    node: Node | None = None
    status: str = "exact"
    note: str = ""


class NodeMatcher:
    """Matches real decisions to solver nodes, and says how sure it is of each one.

    The candidates are the simulations the user configured, read through their providers: the
    matcher itself knows nothing about a file format, which is what lets a hand history be
    compared against a Monker export and a CSV table with the same code.
    """

    def __init__(
        self,
        candidates: Sequence[Candidate],
        tolerance: Tolerance | None = None,
        catalog: SimulationCatalog | None = None,
        policy: Policy | None = None,
        manual: str | None = None,
    ) -> None:
        """Build a matcher over the simulations a review may use.

        :param tolerance: How close a real raise has to be to a stored one. The same knob as
            it always was, and it also seeds the compatibility policy's own tolerances, so a
            caller that widened one cannot end up with a catalog judging by the other.
        :param catalog: The compatibility layer, when the caller already built one -- the
            review panel does, so the screen and the matcher read one set of metadata.
        :param policy: The compatibility tolerances, when the catalog is built here.
        :param manual: A simulation the user picked by hand. It is used whatever the catalog
            would have chosen, and every match it produces says it was overridden.
        """
        self.candidates = list(candidates)
        self.tolerance = tolerance or Tolerance()
        self.manual = manual
        self.catalog = (
            catalog
            if catalog is not None
            else catalog_of(
                self.candidates,
                policy=policy or Policy.for_sizing(self.tolerance.blinds, self.tolerance.stack_bb),
            )
        )

    # ------------------------------------------------------------------
    # Which simulation is this hand even in

    def assess(self, hand: RealHand, *, before_action: int | None = None) -> CompatibilityReport:
        """What the catalog makes of this hand: every simulation, and how close each is."""
        return self.catalog.rank(SimulationQuery.from_hand(hand, before_action=before_action), override=self.manual)

    def compatible(self, hand: RealHand) -> list[Candidate]:
        """The candidates this hand may be walked through, best first.

        A three-handed 100bb tree is not a six-handed 40bb hand, and comparing the two would
        produce numbers about a game nobody played. Variant, table size, depth, ante and rake
        are what decides it, and they are decided in
        :mod:`preflop_advisor.simulation_catalog`, so the screen that explains a review and
        the matcher that produces one cannot come to different conclusions.
        """
        candidates: list[Candidate] = []
        for comparison in self.assess(hand).placeable:
            found = self._candidate(comparison.simulation_id)
            if found is not None:
                candidates.append(found)
        return candidates

    def _candidate(self, simulation_id: str) -> Candidate | None:
        """The candidate a catalog entry was built from."""
        return next((candidate for candidate in self.candidates if candidate.name == simulation_id), None)

    def match(self, decision: RealDecision) -> Match:
        """The node this decision is, or the reason there is none."""
        hand = decision.hand
        if hand.hand_key is None:
            return Match("unsupported", note=f"{hand.hero_cards} cannot be read as a hand of {hand.game}")
        if hand.unsupported_betting_context:
            return Match("unsupported", note=hand.unsupported_betting_context)
        if decision.reopening_issue:
            return Match("unsupported", note=decision.reopening_issue)
        stack_delta = decision.effective_stack_discrepancy_bb
        if stack_delta is not None and abs(stack_delta) > ACTION_STACK_TOLERANCE_BB:
            return Match(
                "unsupported",
                note=(
                    "the producer's remaining effective stack differs from the reconstructed "
                    f"stack by {stack_delta:+g}bb"
                ),
            )

        report = self.assess(hand, before_action=decision.index)
        if report.needs_choice:
            return Match("ambiguous simulation", note=report.reason)
        chosen = report.chosen
        if chosen is None:
            return Match("no simulation", note=report.reason)
        game = chosen.of("game")
        if game is not None and game.status == INCOMPATIBLE:
            return Match(
                "unsupported",
                simulation=chosen.simulation_id,
                note=f"the selected simulation uses an incompatible game: {game.detail}",
                comparison=chosen,
                overridden=self.manual is not None,
            )

        # One simulation is walked: the one the catalog chose, which is the deepest-closest of
        # those this hand is compatible with. Walking every placeable one and taking the first
        # node that matches would let node availability outrank the ranking -- a 90bb tree
        # sitting behind the 100bb one would answer for a hand played in it, and the number
        # that came back would be another table's. That the chosen simulation holds no node
        # here is a fact about this hand, and it is reported as one.
        candidate = self._candidate(chosen.simulation_id)
        if candidate is None:  # pragma: no cover - the catalog was built from these
            return Match(
                "no node",
                simulation=chosen.simulation_id,
                note=f"{chosen.name} holds no decision on this line",
                comparison=chosen,
                overridden=self.manual is not None,
            )
        return self._match_in(candidate, decision, chosen)

    def _match_in(self, candidate: Candidate, decision: RealDecision, comparison: Compatibility) -> Match:
        """The verdict, carrying how compatible the simulation was with the hand."""
        return replace(self._walk(candidate, decision), comparison=comparison, overridden=self.manual is not None)

    def _walk(self, candidate: Candidate, decision: RealDecision) -> Match:
        """Whether one simulation holds this decision, and how its sizing compares.

        The line is walked action by action rather than resolved in one call. A real "raises
        to 3" and a real "raises to 8" name the same *kind* of action, and a provider asked
        for the kind alone answers with whichever sizing it finds first -- which would make
        two different decisions into one node. So every raise is identified by the amount it
        came to before the walk goes on, and a line that cannot be identified stops there.
        """
        provider = candidate.provider
        try:
            reading = self._read(provider, decision)
        except Exception as error:  # noqa: BLE001 - a provider that cannot read says so, not crash
            logger.debug("Provider %s could not read a real line: %s", candidate.name, error)
            return Match("no node", simulation=candidate.name, note=f"this tree cannot be read: {error}")
        if reading.node is None:
            return Match(reading.status, simulation=candidate.name, note=reading.note)

        node = reading.node
        strategy_read = read_strategy(provider, node, decision.hand.hero_cards)
        if strategy_read.diagnostic:
            return Match(
                "no node",
                simulation=candidate.name,
                node=node,
                note=f"strategy unavailable: {strategy_read.diagnostic}",
            )
        mix = strategy_read.results
        if not mix:
            return Match("no node", simulation=candidate.name, node=node, note="the node holds nothing for this hand")

        taken, status, note = self._identify(provider, decision, reading, mix)
        if taken is None:
            return Match(status, simulation=candidate.name, node=node, note=note)
        # The note is kept even on a match: a decision matched through a raise whose amount the
        # history did not state is a match with something to say about it.
        return Match(
            _weaker(reading.status, status),
            simulation=candidate.name,
            node=node,
            taken_action=taken,
            note=note,
        )

    def _read(self, provider: StrategyProvider, decision: RealDecision) -> Reading:
        """Walk the real line through one simulation, sizing by sizing.

        Every action before the hero's own is played out on the solver's own line: a fold or a
        call by its kind, since those are one action each, and a raise by the sizing whose
        amount it came to. What comes back is the node the hero faced, named by the actions
        the simulation holds -- or the first step that could not be read, and why.
        """
        hand = decision.hand
        metadata = provider.metadata()
        sizings = provider.sizings()
        if metadata.ante_bb is None:
            # Every amount on this table is built on the ante: with its size undeclared, no
            # raise can be priced, and a node named without pricing it would be a guess.
            return Reading(status="unsupported", note=UNPRICED_ANTE)
        line: ActionSequence = []
        status = "exact"
        for action in hand.actions[: decision.index]:
            if action.seat not in metadata.seats:
                return Reading(
                    line=tuple(line),
                    status="unsupported",
                    note=f"the line reaches {action.seat}, who is not seated at this table",
                )
            if action.betting_kind == "Unknown":
                return Reading(
                    line=tuple(line),
                    status="unsupported",
                    note=f"the history action {action.action!r} is not supported",
                )
            if action.betting_kind == "Raise":
                name, sizing_status, note = self._identify_sizing(
                    provider, list(line), action, hand.hero_cards, metadata, sizings
                )
                if name is None:
                    return Reading(line=tuple(line), status=sizing_status, note=note)
                status = _weaker(status, sizing_status)
                line.append((action.seat, name))
                continue
            line.append((action.seat, action.betting_kind))
        node = provider.resolve(node_for(hand.hero, list(line)))
        if node is None:
            return Reading(line=tuple(line), status="no node", note="the tree holds no decision on this line")
        return Reading(line=tuple(line), node=node, status=status)

    def _identify(
        self,
        provider: StrategyProvider,
        decision: RealDecision,
        reading: Reading,
        mix: Sequence[StrategyResult],
    ) -> tuple[str | None, str, str]:
        """Which stored action the hero's own action is, and how exact that reading is.

        :return: ``(action, status, note)``. The action is ``None`` when none of the node's
            actions is the size that was played, which is a decision the tree does not hold
            rather than one it holds approximately.
        """
        kind = decision.taken.betting_kind
        if kind == "Unknown":
            return None, "unsupported", f"the history action {decision.taken.action!r} is not supported"
        if kind in RAISE_KINDS:
            return self._identify_sizing(
                provider,
                list(reading.line),
                decision.taken,
                decision.hand.hero_cards,
                provider.metadata(),
                provider.sizings(),
                mix,
            )
        same_kind = [
            result
            for result in mix
            if kind_of_action(result.action) == kind or (kind == "Check" and kind_of_action(result.action) == "Call")
        ]
        if not same_kind:
            return None, "unsupported", f"the tree holds no {kind.lower()} here"
        return same_kind[0].action, "exact", ""

    def _identify_sizing(
        self,
        provider: StrategyProvider,
        line: ActionSequence,
        action: RealAction,
        hand: str,
        metadata: SimulationMetadata,
        sizings: dict[str, Sizing],
        mix: Sequence[StrategyResult] | None = None,
    ) -> tuple[str | None, str, str]:
        """Which stored action a real raise is, by what it raises *to*.

        The amounts come from the same pot-limit arithmetic the trainer's table is drawn with,
        so "the tree's 100% raise" means the same raise here as it does on screen -- the
        actor's own blind included, which a share of the pot alone gets wrong in the blinds.

        :param hand: A hand of the node, which is how a source is asked which actions it holds
            there: both adapters store one row per hand and one file per action, so any hand
            of the node reports its action set. For a raise *before* the hero's turn that is
            the hero's own hand, which the node this line reaches holds by construction.
        :param mix: The node's strategy, when the caller already read it. Without it the node
            the action faces is read through the provider and the strategy taken from it.
        """
        if mix is None:
            node = provider.resolve(node_for(action.seat, list(line)))
            if node is None:
                return None, "no node", f"the tree holds no decision for {action.seat} on this line"
            reading = read_strategy(provider, node, hand)
            if reading.diagnostic:
                return None, "no node", f"strategy unavailable: {reading.diagnostic}"
            mix = reading.results or action_set(provider, node)

        candidates = [result.action for result in mix if _provider_action_kind(result.action, sizings) in RAISE_KINDS]
        if not candidates:
            return None, "unsupported", f"the tree holds no raise for {action.seat} here"
        if action.to_bb is None:
            if action.added_bb is not None:
                return None, "unsupported", "the raise amount is known but its prior commitment is unknown"
            if len(candidates) == 1:
                # The amount is not in the history, and the tree leaves no doubt about which
                # raise this was, so the node is settled even though the size was not compared.
                return candidates[0], "sized", "the history does not say what the raise was to"
            names = ", ".join(sorted(candidates))
            return None, "ambiguous", f"the history does not say what the raise was to, and {names} are candidates"

        within: list[tuple[float, str]] = []
        for name in candidates:
            stored = raise_to_bb(line, action.seat, name, metadata, sizings)
            if stored is None:
                continue
            if abs(stored - action.to_bb) <= 1e-9:
                return name, "exact", ""
            if self.tolerance.within(action.to_bb, stored):
                within.append((abs(stored - action.to_bb), name))
        if len(within) > 1:
            names = ", ".join(sorted(name for _, name in within))
            return (
                None,
                "ambiguous",
                f"{names} all raise to within {self.tolerance.blinds:g}bb of {action.to_bb:g}bb",
            )
        if within:
            return within[0][1], "sized", ""
        return None, "unsupported", f"the tree holds no raise to {action.to_bb:g}bb here for {action.seat}"


#: What is said about a tree whose ante is undeclared. Every amount on such a table is
#: built on the ante, so with its size unstated no raise can be priced, and a node named
#: without pricing it would be a guess.
UNPRICED_ANTE = "this tree has an ante it does not size, so its raises cannot be compared"


def _weaker(first: str, second: str) -> str:
    """The less exact of two statuses, which is what a line is worth as a whole."""
    if first not in MATCHED_STATUSES or second not in MATCHED_STATUSES:
        return first if first not in MATCHED_STATUSES else second
    return "sized" if "sized" in (first, second) else "exact"


# --------------------------------------------------------------------------------------
# Reviewing


def review(decisions: Iterable[RealDecision], matcher: NodeMatcher) -> list[ReviewedDecision]:
    """Every decision, with whatever the solver says about it -- and nothing more.

    The EV is only read off a matched node, in big blinds, and only where the source reports
    EVs: an unmatched decision, or a tree without prices, comes back with ``None`` rather
    than with a zero that would rank it as perfectly played.
    """
    generations = generations_of(matcher)
    check_review_generation_coherence(generations)
    reviewed: list[ReviewedDecision] = []
    selected_generations = {
        candidate.name: _generation_identity(candidate.provider) for candidate in matcher.candidates
    }
    selected_legacy: dict[str, str | None] = {}
    for decision in decisions:
        match = matcher.match(decision)
        mix: tuple[StrategyResult, ...] = ()
        taken_ev: float | None = None
        best_ev: float | None = None
        score = Score(None, None, None, None, "unmatched_or_incomparable")
        taken_kind: str | None = None
        best_kind: str | None = None
        generation_identity = selected_generations.get(match.simulation) if match.matched else None
        if match.matched and match.simulation and match.simulation not in selected_legacy:
            selected_provider = _provider_of(matcher, match.simulation)
            selected_legacy[match.simulation] = (
                review_source_identity(selected_provider) if selected_provider is not None else None
            )
        # Only a match the catalog judged close enough is priced. An approximate simulation is
        # still shown and drillable -- the frequencies are worth reading -- and an EV loss
        # computed across the gap it admits to would be exactly the number this layer exists
        # to prevent.
        if match.matched and match.comparable and match.node is not None and match.simulation:
            provider = _provider_of(matcher, match.simulation)
            if provider is not None:
                node = match.node
                generation_identity = _generation_identity(provider)
                diagnostic: str | None
                if generation_identity != selected_generations.get(match.simulation):
                    reading = None
                    diagnostic = "strategy generation changed during review"
                else:
                    reading = read_strategy(provider, node, decision.hand.hero_cards)
                    diagnostic = reading.diagnostic
                    if _generation_identity(provider) != generation_identity:
                        diagnostic = "strategy generation changed during review"
                if diagnostic or reading is None:
                    match = replace(
                        match, status="no node", taken_action=None, note=f"strategy unavailable: {diagnostic}"
                    )
                    score = Score(None, None, None, None, "strategy_unavailable")
                    reviewed.append(ReviewedDecision(decision=decision, match=match, score=score))
                    continue
                mix = reading.results
                chips = provider.metadata().chips_per_bb
                if match.taken_action is not None:
                    score = score_choice(
                        mix,
                        match.taken_action,
                        chips,
                        legal_actions=provider.legal_actions(node),
                    )
                    taken_ev = score.chosen_ev_bb
                    best_ev = score.best_ev_bb
                    sizings = provider.sizings()
                    taken_kind = _provider_action_kind(match.taken_action, sizings)
                    if score.best_action is not None:
                        best_kind = _provider_action_kind(score.best_action, sizings)
        reviewed.append(
            ReviewedDecision(
                decision=decision,
                match=match,
                mix=mix,
                taken_ev=taken_ev,
                best_ev=best_ev,
                score=score,
                generation_identity=generation_identity,
                legacy_source_identity=selected_legacy.get(match.simulation) if match.matched else None,
                taken_kind=taken_kind,
                best_kind=best_kind,
            )
        )
    # A legacy source can change after the last strategy read while its legal
    # actions are being checked. Do not return a partially coherent batch.
    for name, identity in selected_legacy.items():
        provider = _provider_of(matcher, name)
        if provider is not None and review_source_identity(provider) != identity:
            raise GenerationError("Strategy source changed during review. Review the hands again.")
    return reviewed


def _generation_identity(provider: StrategyProvider) -> str | None:
    generation = getattr(provider, "generation", None)
    return generation.identity if isinstance(generation, PinnedGeneration) else None


def _provider_of(matcher: NodeMatcher, name: str) -> StrategyProvider | None:
    """The provider a match names, so its own unit is used for the comparison."""
    for candidate in matcher.candidates:
        if candidate.name == name:
            return candidate.provider
    return None


def ranked_by_loss(reviewed: Iterable[ReviewedDecision], limit: int | None = None) -> list[ReviewedDecision]:
    """The reviewed decisions, worst first, with the unpriceable ones last.

    Unpriceable rather than dropped: a decision that could not be compared is something the
    user can still look at, and hiding it would make the ranking look like the whole hand
    history.
    """

    def key(entry: ReviewedDecision) -> tuple[int, float]:
        loss = entry.ev_loss_bb
        return (0, -loss) if loss is not None else (1, 0.0)

    ranked = sorted(reviewed, key=key)
    return ranked if limit is None else ranked[:limit]


def generations_of(matcher: NodeMatcher) -> tuple[PinnedGeneration, ...]:
    """Return the immutable publications selected by the review's providers."""
    return tuple(
        generation
        for candidate in matcher.candidates
        if isinstance(generation := getattr(candidate.provider, "generation", None), PinnedGeneration)
    )


def check_review_generations(generations: Sequence[PinnedGeneration]) -> None:
    """Fail the whole review if a selected publication has been retired or changed."""
    check_review_generation_coherence(generations)
    for generation in generations:
        generation.check_available()


def check_review_generation_coherence(generations: Sequence[PinnedGeneration]) -> None:
    """Reject conflicting pins of the same publication repository."""
    selected: dict[Path, str] = {}
    for generation in generations:
        directory = generation.directory.resolve()
        canonical = directory.parent.name == "generations" and directory.name == generation.generation_id
        source = directory.parent if canonical else directory
        previous = selected.setdefault(source, generation.identity)
        if previous != generation.identity:
            raise GenerationError(
                "Review selected different generations of the same publication. Select one generation and retry."
            )


def review_hands(hands: Iterable[RealHand], matcher: NodeMatcher) -> list[ReviewedDecision]:
    """Review every preflop decision of every hand, in the order the hands were played."""
    generations = generations_of(matcher)
    check_review_generations(generations)
    results = review((decision for hand in hands for decision in hand.decisions()), matcher)
    check_review_generations(generations)
    return results


def mistakes(
    reviewed: Iterable[ReviewedDecision], min_loss_bb: float = PRACTICE_THRESHOLD_BB
) -> list[ReviewedDecision]:
    """Practice candidates above the close-decision floor, including small losses."""
    return [
        entry for entry in ranked_by_loss(reviewed) if entry.ev_loss_bb is not None and entry.ev_loss_bb >= min_loss_bb
    ]


def economic_mistakes(reviewed: Iterable[ReviewedDecision]) -> list[ReviewedDecision]:
    """Losses above the economic-mistake threshold, separate from practice candidates."""
    return mistakes(reviewed, MISTAKE_THRESHOLD_BB)


# --------------------------------------------------------------------------------------
# Retraining them


def mistakes_of_one_node(reviewed: Iterable[ReviewedDecision]) -> list[ReviewedDecision]:
    """The mistakes, worst first, with each node kept once.

    One entry per node because two hands played badly on the same decision are one thing to
    work on: a session that drilled it twice would spend its time on the same question.
    """
    worst: list[ReviewedDecision] = []
    seen: set[str] = set()
    for entry in mistakes(reviewed):
        identity = f"{entry.decision.hand.game}|{entry.node_identity}"
        if identity in seen:
            continue
        seen.add(identity)
        worst.append(entry)
    return worst


def one_simulation(reviewed: Sequence[ReviewedDecision]) -> tuple[list[ReviewedDecision], str, int]:
    """The decisions of one session, the simulation they were matched against, and the rest.

    A session is drilled on one simulation, because the trainer draws from one tree: reading
    a node of one solution against another would report a strategy nobody played. The first
    decision names the simulation -- worst first for a set of mistakes, the first row the
    user selected for a selection -- and the decisions matched elsewhere are left for another
    session rather than quietly counted as part of this one.

    :return: ``(kept, simulation, left_out)``: the decisions, the name of the simulation they
        share, and how many were left out because they matched a different one.
    """
    entries = [entry for entry in reviewed if entry.match.node is not None]
    if not entries:
        return [], "", 0
    simulation = entries[0].match.simulation
    kept = [entry for entry in entries if entry.match.simulation == simulation]
    return kept, simulation, len(entries) - len(kept)


def session_spots(reviewed: Iterable[ReviewedDecision], limit: int = MISTAKE_LIMIT) -> list[Spot]:
    """The exact spots a set of reviewed hands asks for, as the trainer deals them.

    The node's own line rather than the real hand's, for the same reason the filter is the
    node's: a spot is a decision to drill, and the real hand is one instance of it.
    """
    spots: list[Spot] = []
    for entry in mistakes_of_one_node(reviewed):
        if len(spots) >= limit:
            break
        spots.append(entry.decision.spot(entry.match.node))
    return spots


@dataclass
class Review:
    """Everything one document produced: the decisions, worst first, and what it could not read."""

    decisions: list[ReviewedDecision] = field(default_factory=list)
    report: DocumentReport | None = None
    path: str = ""
    generation_ids: tuple[str, ...] = ()
    generation_confidence: str = "unverified"

    @property
    def matched(self) -> list[ReviewedDecision]:
        return [entry for entry in self.decisions if entry.match.matched]

    @property
    def unmatched(self) -> list[ReviewedDecision]:
        return [entry for entry in self.decisions if not entry.match.matched]

    def by_status(self) -> dict[str, int]:
        """How many decisions came back each way, which is the honest headline."""
        counts = {status: 0 for status in STATUSES}
        for entry in self.decisions:
            counts[entry.status] = counts.get(entry.status, 0) + 1
        return counts

    def summary(self) -> str:
        """One block saying what was reviewed and how much of it could be compared."""
        counts = self.by_status()
        total = len(self.decisions)
        matched = sum(entry.match.matched for entry in self.decisions)
        priced = [entry for entry in self.decisions if entry.ev_loss_bb is not None]
        unpriced = total - len(priced)
        lines = [
            f"Decisions reviewed: {total:,}",
            f"Strategy generation confidence: {self.generation_confidence}",
            f"Matched decisions: {matched:,} / {total:,}",
            f"Priced decisions: {len(priced):,} / {total:,}",
            f"Exact EV unavailable: {unpriced:,} / {total:,}",
        ]
        lines += [f"{status}: {counts[status]:,}" for status in STATUSES if counts.get(status)]
        if priced:
            local_gaps = sum(entry.ev_loss_bb or 0.0 for entry in priced)
            lines.append(
                f"Sum of local decision gaps (not session profit): {local_gaps:.2f} bb "
                f"over {len(priced):,} priced decisions"
            )
        return "\n".join(lines)


def review_document(path: str | Path, matcher: NodeMatcher) -> Review:
    """Read a document and review it, keeping the document's own problems with the result."""
    hands, report = load_document(path)
    reviewed = ranked_by_loss(review_hands(hands, matcher))
    return Review(
        decisions=reviewed,
        report=report,
        path=str(path),
        generation_ids=tuple(generation.identity for generation in generations_of(matcher)),
        generation_confidence=review_generation_confidence(matcher),
    )


def review_generation_confidence(matcher: NodeMatcher) -> str:
    """Identify reviews that include sources without a pinned publication."""
    return "pinned" if matcher.candidates and len(generations_of(matcher)) == len(matcher.candidates) else "unverified"
