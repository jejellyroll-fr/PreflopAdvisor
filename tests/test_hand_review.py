#!/usr/bin/env python3
"""Real hands against the solver: what was matched, what was not, and what was claimed.

Everything here runs without Qt. The document layer is read from a mapping, the matching runs
against the protocol, and the handoff to training is the trainer's own ``Spot`` -- so the whole
loop from a played hand to a drillable decision is testable without a window.

Two kinds of simulation are used deliberately. The real CSV table proves the path works end to
end with a provider that reads files: sizings out of a folder, EVs out of a column. The fake
one, written against the protocol and nothing else, pins the cases a real export will not
offer on demand -- two stored raises a coin toss apart, a tree with no raise of the size that
was played, a tree that reports no EVs at all.
"""

import json

import pytest

from preflop_advisor.hand_review import (
    MIN_LOSS_BB,
    PAYLOAD_SCHEMA,
    PAYLOAD_VERSION,
    Candidate,
    NodeMatcher,
    RealAction,
    RealHand,
    Review,
    Tolerance,
    economic_mistakes,
    load_document,
    mistakes,
    parse_document,
    ranked_by_loss,
    review,
    review_document,
    review_hands,
    session_spots,
)
from preflop_advisor.simulation_catalog import INCOMPATIBLE, SimulationQuery
from preflop_advisor.sizings import Sizing
from preflop_advisor.strategy import Node, SimulationMetadata, StrategyResult

from .conftest import REFERENCE_HAND
from .test_csv_strategy import provider_for as csv_provider
from .test_csv_strategy import write_table

# --------------------------------------------------------------------------------------
# The two simulations


class FakeSimulation:
    """A simulation that answers with what the test told it to.

    Written against the protocol and nothing else, which is the point: the matcher is meant to
    work through a provider, so a fake provider is the honest way to test *matching*. Going
    through a real export would test that export's sizings as much as the matching.
    """

    def __init__(
        self,
        actions: tuple[str, ...] = ("Raise75", "Call", "Fold"),
        sizings: dict[str, Sizing] | None = None,
        seats: tuple[str, ...] = ("SB", "BB"),
        stack_bb: float = 100.0,
        game: str = "PLO",
        ante_bb: float | None = 0.0,
        strategy: dict[str, tuple[float, float | None]] | None = None,
    ) -> None:
        self.seats = tuple(seats)
        self.actions = tuple(actions)
        self.stack_bb = stack_bb
        self.game = game
        self.ante_bb = ante_bb
        self._sizings = dict(
            sizings
            if sizings is not None
            else {
                "raise75": Sizing("pot", 0.75),
                "raise80": Sizing("pot", 0.8),
                "call": Sizing("call", 0.0),
                "fold": Sizing("fold", 0.0),
            }
        )
        self._strategy = dict(strategy if strategy is not None else {action: (1.0, 0.0) for action in actions})

    def metadata(self) -> SimulationMetadata:
        return SimulationMetadata(
            game=self.game,
            num_players=len(self.seats),
            stack_bb=self.stack_bb,
            seats=self.seats,
            ante_bb=self.ante_bb,
            chips_per_bb=100.0,
        )

    def sizings(self) -> dict[str, Sizing]:
        return dict(self._sizings)

    def resolve(self, node: Node) -> Node | None:
        return Node(hero=node.hero, path=tuple(node.path)) if node.hero in self.seats else None

    def children(self, node: Node) -> list[Node]:
        return []

    def has_node(self, node: Node) -> bool:
        return node.hero in self.seats

    def strategy(self, node: Node, hand: str) -> tuple[StrategyResult, ...]:
        if node.hero not in self.seats:
            return ()
        return tuple(StrategyResult(action, frequency, ev) for action, (frequency, ev) in self._strategy.items())

    def legal_actions(self, node: Node) -> tuple[str, ...]:
        return self.actions if node.hero in self.seats else ()

    def hands_at(self, node: Node) -> list[str]:
        return [REFERENCE_HAND]


def matcher_over(*providers: object, tolerance: Tolerance | None = None) -> NodeMatcher:
    """A matcher over the given simulations, named after their class for the notes."""
    return NodeMatcher(
        [
            Candidate(
                name=f"sim{index}",
                provider=provider,
                declared={"sb_bb": "0.5", "bb_bb": "1", "context": "cash"},
            )
            for index, provider in enumerate(providers)
        ],
        tolerance,
    )


# --------------------------------------------------------------------------------------
# Real hands, as a history writes them


def act(seat: str, action: str, to_bb: float | None = None) -> RealAction:
    return RealAction(seat=seat, action=action, to_bb=to_bb)


def hand_of(*actions: RealAction, hero: str = "SB", cards: str = REFERENCE_HAND, **fields: object) -> RealHand:
    """One real hand, heads-up unless the caller says otherwise."""
    fields.setdefault("table_size", 2)
    fields.setdefault("stack_bb", 100.0)
    fields.setdefault("seats", ("SB", "BB"))
    fields.setdefault("blinds_stated", True)
    fields.setdefault("tournament_context", False)
    return RealHand(
        hand_id=str(fields.pop("hand_id", "h1")),
        hero=hero,
        hero_cards=cards,
        actions=tuple(actions),
        **fields,  # type: ignore[arg-type]
    )


def payload(*hands: dict, version: int = PAYLOAD_VERSION) -> dict:
    """A hand-review document, as the fpdb-3 side of the integration would write it."""
    return {"version": version, "hands": list(hands)}


def raw_hand(**fields: object) -> dict:
    """One hand of a document, with the defaults a real export would fill in."""
    entry: dict = {
        "hand_id": "h1",
        "played_at": "2024-05-01 20:15",
        "hero": "SB",
        "hero_cards": REFERENCE_HAND,
        "game": "PLO",
        "table_size": 2,
        "effective_stack_bb": 100.0,
        "ante_bb": 0.0,
        "blinds": {"sb_bb": 0.5, "bb_bb": 1.0},
        "tournament": None,
        "seats": ["SB", "BB"],
        "actions": [
            {"seat": "SB", "action": "Raise", "to_bb": 2.5},
            {"seat": "BB", "action": "Fold"},
        ],
    }
    entry.update(fields)
    return entry


@pytest.fixture
def table(tmp_path):
    """A folder holding the CSV table the review is compared against."""
    write_table(tmp_path)
    return tmp_path


@pytest.fixture
def csv_simulation(table):
    return csv_provider(table)


# --------------------------------------------------------------------------------------
# Reading a document


def test_a_document_is_read_into_the_hands_it_holds():
    hands, report = parse_document(payload(raw_hand(), raw_hand(hand_id="h2")))

    assert [hand.hand_id for hand in hands] == ["h1", "h2"]
    assert report.hands == 2
    assert report.problems == ()
    assert report.version == PAYLOAD_VERSION


def test_a_payload_from_another_version_is_refused():
    """Its fields would read as blanks, which is worse than refusing the file."""
    with pytest.raises(ValueError, match="version 2"):
        parse_document(payload(raw_hand(), version=2))


def test_a_payload_from_another_schema_is_refused():
    with pytest.raises(ValueError, match="schema"):
        parse_document({"version": PAYLOAD_VERSION, "schema": "fpdb-3/hand-review", "hands": [raw_hand()]})


def test_a_string_payload_version_is_not_coerced():
    with pytest.raises(ValueError, match="version"):
        parse_document({"version": str(PAYLOAD_VERSION), "hands": [raw_hand()]})


def test_source_action_indices_and_zero_selection_are_preserved():
    hands, report = parse_document(
        {
            "version": PAYLOAD_VERSION,
            "schema": PAYLOAD_SCHEMA,
            "hands": [
                raw_hand(
                    selected_decision=0,
                    actions=[
                        {"seat": "SB", "action": "Raise", "to_bb": 2.5, "index": 0, "seat_no": 1},
                        {"seat": "BB", "action": "Fold", "index": 1, "seat_no": 2, "fpdb_action": "folds"},
                    ],
                )
            ],
        }
    )

    assert report.problems == ()
    assert hands[0].selected_decision == 0
    assert hands[0].actions[0].source_index == 0
    assert hands[0].actions[0].seat_no == 1
    assert hands[0].actions[1].source_action == "folds"


def test_fpdb_tournament_metadata_is_context_not_a_boolean_flag():
    raw = raw_hand(
        effective_stack_bb=40.0,
        tournament={"name": "Weekly", "buy_in": 10},
        players=[
            {"position": "SB", "seat_no": 1, "stack_bb": 40.0, "is_hero": True},
            {"position": "BB", "seat_no": 2, "stack_bb": 40.0, "is_hero": False},
        ],
        table_size=2,
        actions=[
            {
                "seat": "SB",
                "action": "Raise",
                "index": 0,
                "seat_no": 1,
                "is_hero": True,
                "fpdb_action": "raises",
                "to_bb": 2.5,
                "amount_bb": 2.0,
                "pot_before_bb": 1.5,
                "to_call_bb": 1.0,
                "effective_stack_bb": 39.0,
                "street": "PREFLOP",
                "all_in": False,
            }
        ],
        blinds={"sb": 0.5, "bb": 1.0, "sb_bb": 0.5},
    )
    hands, report = parse_document({"version": PAYLOAD_VERSION, "schema": PAYLOAD_SCHEMA, "hands": [raw]})

    assert report.problems == ()
    assert hands[0].tournament_context is True
    assert hands[0].stack_bb == 40.0
    assert hands[0].actions[0].source_action == "raises"
    assert hands[0].decisions()[0].reconstructed_effective_stack_bb == 39.0


def test_an_empty_tournament_metadata_object_still_means_tournament():
    hands, report = parse_document(payload(raw_hand(tournament={})))

    assert report.problems == ()
    assert hands[0].tournament_context is True


def test_remaining_stack_mismatch_blocks_simulation_scoring():
    hands, _ = parse_document(
        payload(
            raw_hand(
                effective_stack_bb=40.0,
                players=[
                    {"position": "SB", "stack_bb": 40.0},
                    {"position": "BB", "stack_bb": 40.0},
                ],
                actions=[{"seat": "SB", "action": "Raise", "effective_stack_bb": 38.5}],
            )
        )
    )

    match = matcher_over(FakeSimulation()).match(hands[0].decisions()[0])

    assert match.status == "unsupported"
    assert "remaining effective stack differs" in match.note


@pytest.mark.parametrize("facts", [{"straddle_bb": 2.0}, {"dead_money_bb": 0.5}, {"posts": [{"type": "button"}]}])
def test_nonstandard_posts_block_scoring_even_with_a_manual_simulation(facts):
    hands, _ = parse_document(payload(raw_hand(**facts)))
    simulation = FakeSimulation()
    matcher = NodeMatcher([Candidate(name="sim0", provider=simulation)], manual="sim0")
    match = matcher.match(hands[0].decisions()[0])

    assert match.status == "unsupported"
    assert "non-standard posts or dead money are not modeled" in match.note


def test_a_manual_simulation_cannot_override_a_different_game():
    hands, _ = parse_document(payload(raw_hand(game="NL", hero_cards="AsKd")))
    simulation = FakeSimulation(game="PLO")
    matcher = NodeMatcher([Candidate(name="sim0", provider=simulation)], manual="sim0")

    match = matcher.match(hands[0].decisions()[0])

    assert match.status == "unsupported"
    assert "incompatible game" in match.note
    assert match.comparison is not None
    assert match.comparison.of("game").status == INCOMPATIBLE


def test_provider_can_match_a_supported_multiway_prefix():
    hands, _ = parse_document(
        payload(
            raw_hand(
                hero="BB",
                table_size=4,
                seats=["CO", "BU", "SB", "BB"],
                actions=[
                    {"seat": "CO", "action": "Raise", "to_bb": 3.0},
                    {"seat": "BU", "action": "Call", "to_bb": 3.0},
                    {"seat": "BB", "action": "Call", "to_bb": 3.0},
                ],
            )
        )
    )
    simulation = FakeSimulation(seats=("CO", "BU", "SB", "BB"))
    matcher = NodeMatcher([Candidate(name="sim0", provider=simulation)], manual="sim0")

    match = matcher.match(hands[0].decisions()[0])

    assert match.matched


def test_a_short_all_in_does_not_reopen_action_for_a_seat_that_already_acted():
    hands, _ = parse_document(
        payload(
            raw_hand(
                actions=[
                    {"seat": "SB", "action": "Raise", "to_bb": 2.5},
                    {"seat": "BB", "action": "Raise", "to_bb": 3.5, "all_in": True},
                    {"seat": "SB", "action": "Raise", "to_bb": 5.0},
                ]
            )
        )
    )
    matcher = NodeMatcher([Candidate(name="sim0", provider=FakeSimulation())], manual="sim0")
    decisions = hands[0].decisions()
    assert decisions[0].reopening_issue == ""
    match = matcher.match(decisions[-1])

    assert match.status == "unsupported"
    assert "was not reopened" in match.note


def test_an_unsized_future_raise_does_not_invalidate_an_earlier_decision():
    hands, _ = parse_document(
        payload(
            raw_hand(
                actions=[
                    {"seat": "SB", "action": "Raise", "to_bb": 2.5},
                    {"seat": "BB", "action": "Raise"},
                    {"seat": "SB", "action": "Raise", "to_bb": 20.0},
                ]
            )
        )
    )

    decisions = hands[0].decisions()

    assert decisions[0].reopening_issue == ""
    assert "state is unknown" in decisions[-1].reopening_issue


def test_cumulative_short_all_ins_reopen_after_a_full_raise_increment():
    hands, _ = parse_document(
        payload(
            raw_hand(
                hero="CO",
                table_size=4,
                seats=["CO", "BU", "SB", "BB"],
                actions=[
                    {"seat": "CO", "action": "Raise", "to_bb": 3.0},
                    {"seat": "BU", "action": "AllIn", "to_bb": 4.0},
                    {"seat": "SB", "action": "AllIn", "to_bb": 5.0},
                    {"seat": "BB", "action": "Call", "to_bb": 5.0},
                    {"seat": "CO", "action": "Raise", "to_bb": 8.0},
                ],
            )
        )
    )

    assert hands[0].actions[1].all_in is True
    assert hands[0].decisions()[-1].reopening_issue == ""


def test_incremental_raise_chips_resolve_the_raise_to_for_matching():
    hands, _ = parse_document(payload(raw_hand(actions=[{"seat": "SB", "action": "Raise", "amount_bb": 1.5}])))
    hand = hands[0]

    assert hand.actions[0].source_to_bb is None
    assert hand.actions[0].to_bb == 2.0
    assert hand.decisions()[0].taken.to_bb == 2.0


def test_incremental_open_uses_the_known_zero_commitment_of_an_unblinded_seat():
    hands, _ = parse_document(
        payload(
            raw_hand(
                hero="BU",
                table_size=3,
                seats=["BU", "SB", "BB"],
                actions=[{"seat": "BU", "action": "Raise", "amount_bb": 3.5}],
            )
        )
    )

    assert hands[0].actions[0].to_bb == 3.5


def test_an_unsized_raise_invalidates_that_seats_prior_commitment():
    hands, _ = parse_document(
        payload(
            raw_hand(
                hero="BB",
                actions=[
                    {"seat": "SB", "action": "Call", "amount_bb": 0.5},
                    {"seat": "BB", "action": "Raise"},
                    {"seat": "SB", "action": "Raise", "to_bb": 8.0},
                    {"seat": "BB", "action": "Raise", "amount_bb": 15.0},
                ],
            )
        )
    )

    assert hands[0].actions[-1].to_bb is None
    assert hands[0].decisions()[-1].taken.to_bb is None


def test_an_amountless_call_does_not_restore_a_stale_level_after_an_unsized_raise():
    hands, _ = parse_document(
        payload(
            raw_hand(
                hero="SB",
                table_size=3,
                seats=["BU", "SB", "BB"],
                actions=[
                    {"seat": "BU", "action": "Raise"},
                    {"seat": "SB", "action": "Call"},
                    {"seat": "BB", "action": "Raise", "to_bb": 8.0},
                    {"seat": "BU", "action": "Fold"},
                    {"seat": "SB", "action": "Raise", "amount_bb": 15.0},
                ],
            )
        )
    )

    assert hands[0].actions[-1].to_bb is None
    assert hands[0].decisions()[-1].taken.to_bb is None


def test_incremental_raise_is_normalized_in_the_line_before_a_later_decision():
    hands, _ = parse_document(
        payload(
            raw_hand(
                hero="BB",
                actions=[
                    {"seat": "SB", "action": "Raise", "amount_bb": 1.5},
                    {"seat": "BB", "action": "Call", "amount_bb": 1.0},
                ],
            )
        )
    )

    assert hands[0].actions[0].to_bb == 2.0
    assert hands[0].decisions()[0].line == (("SB", "Raise"),)


def test_incremental_raise_prefix_does_not_match_the_tree_s_wrong_raise_size():
    hands, _ = parse_document(
        payload(
            raw_hand(
                hero="BB",
                actions=[
                    {"seat": "SB", "action": "Raise", "amount_bb": 1.5},
                    {"seat": "BB", "action": "Call", "amount_bb": 1.0},
                ],
            )
        )
    )

    match = matcher_over(FakeSimulation()).match(hands[0].decisions()[0])

    assert match.status == "unsupported"
    assert "holds no raise to 2bb" in match.note


def test_incremental_raise_stays_unsized_when_blind_contribution_is_unknown():
    hands, _ = parse_document(
        payload(raw_hand(seats=[], actions=[{"seat": "SB", "action": "Raise", "amount_bb": 2.5}]))
    )

    assert hands[0].actions[0].to_bb is None
    assert hands[0].decisions()[0].taken.to_bb is None

    match = matcher_over(FakeSimulation()).match(hands[0].decisions()[0])

    assert match.status == "unsupported"
    assert "prior commitment is unknown" in match.note


def test_interleaved_omaha5_suit_groups_remain_valid():
    hands, _ = parse_document(payload(raw_hand(game="PLO5", hero_cards="(54)A(32)")))
    hand = hands[0]

    assert hand.hand_key is not None


def test_action_seat_identity_must_match_player_and_hero_facts():
    hands, report = parse_document(
        payload(
            raw_hand(
                players=[
                    {"position": "SB", "seat_no": 1, "stack_bb": 40.0, "is_hero": True},
                    {"position": "BB", "seat_no": 2, "stack_bb": 40.0, "is_hero": False},
                ],
                actions=[{"seat": "SB", "seat_no": 2, "is_hero": False, "action": "Raise", "index": 0}],
            )
        )
    )

    assert hands == []
    assert "seat number does not match" in report.problems[0]


def test_a_selected_decision_must_name_a_hero_action():
    hands, report = parse_document(
        payload(raw_hand(selected_decision=1, actions=[{"seat": "SB", "action": "Raise", "to_bb": 2.5}]))
    )

    assert hands == []
    assert "selected decision is not a hero action" in report.problems[0]


def test_a_payload_that_holds_no_list_of_hands_is_refused():
    with pytest.raises(TypeError, match="list of hands"):
        parse_document({"version": PAYLOAD_VERSION})


def test_a_hand_that_cannot_be_read_is_a_problem_beside_the_hands_that_did():
    hands, report = parse_document(payload(raw_hand(), raw_hand(hand_id="h2", hero_cards="")))

    assert [hand.hand_id for hand in hands] == ["h1"]
    assert len(report.problems) == 1
    assert "hand 2" in report.problems[0]


def test_a_hand_whose_hero_never_acts_is_not_read():
    hands, report = parse_document(payload(raw_hand(actions=[{"seat": "BB", "action": "Fold"}])))

    assert hands == []
    assert "has no action in this hand" in report.problems[0]


def test_a_document_that_is_not_json_is_refused(tmp_path):
    path = tmp_path / "not.json"
    path.write_text("hands: none", encoding="utf-8")

    with pytest.raises(ValueError, match="not JSON"):
        load_document(path)


def test_missing_game_facts_remain_marked_unknown_instead_of_becoming_assumptions():
    hands, _ = parse_document(
        {
            "version": PAYLOAD_VERSION,
            "hands": [{"hero": "SB", "hero_cards": "AhKs4h3s", "actions": [{"seat": "SB", "action": "Fold"}]}],
        }
    )

    hand = hands[0]

    assert hand.game == "PLO"  # Kept for the legacy display path.
    assert hand.game_stated is False
    assert hand.table_size_stated is False
    assert hand.stack_stated is False
    assert hand.ante_stated is False
    description = SimulationQuery.from_hand(hand).describe()
    assert "unknown game" in description
    assert "unknown table size" in description
    assert "unknown stack" in description
    assert "100bb" not in description


def test_unknown_structural_facts_allow_a_match_but_never_an_ev_score():
    hand = hand_of(
        act("SB", "Raise", 2.5),
        game_stated=False,
        table_size_stated=False,
        stack_stated=False,
        ante_stated=False,
    )

    result = review(hand.decisions(), matcher_over(FakeSimulation()))[0]

    assert result.match.matched
    assert result.match.comparable is False
    assert result.ev_loss_bb is None


def test_a_blank_ante_remains_unknown_and_cannot_enable_ev_pricing():
    hands, report = parse_document(payload(raw_hand(ante_bb="")))
    hand = hands[0]
    query = SimulationQuery.from_hand(hand)

    result = review(hand.decisions(), matcher_over(FakeSimulation()))[0]

    assert report.problems == ()
    assert hand.ante_bb == 0.0  # Display fallback only; provenance remains unknown.
    assert hand.ante_stated is False
    assert query.ante_stated is False
    assert result.match.matched
    assert result.match.comparable is False
    assert result.ev_loss_bb is None


def test_blank_effective_stack_uses_a_stated_stack_fallback():
    hands, _ = parse_document(payload(raw_hand(effective_stack_bb="", stack_bb=40.0)))

    assert hands[0].stack_bb == 40.0
    assert hands[0].stack_stated is True


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"hero_cards": "AhAh4h3s"}, "duplicate card"),
        ({"game": "PLO5", "hero_cards": "AhKs4h3s"}, "declared game"),
        ({"tournament": "false"}, "boolean"),
        ({"seats": ["SB", "SB"]}, "distinct"),
        ({"table_size": 3, "players": [{"position": "SB"}, {"position": "BB"}]}, "player list"),
        ({"actions": [{"seat": "SB", "action": "Raise", "all_in": "false"}]}, "all-in flag"),
        ({"actions": [{"seat": "SB", "action": "Raise", "to_bb": -1.0}]}, "to_bb must be nonnegative"),
        ({"actions": [{"seat": "SB", "action": "Call", "amount_bb": -0.5}]}, "amount_bb must be nonnegative"),
        ({"players": [{"position": "SB", "stack_bb": -1.0}]}, "positive"),
        ({"payout_model": "chip EV plus optimism"}, "chip_ev or icm"),
    ],
)
def test_invalid_game_facts_are_reported_instead_of_trusted(fields, problem):
    hands, report = parse_document(payload(raw_hand(**fields)))

    assert hands == []
    assert problem in report.problems[0]


def test_a_player_list_makes_its_derived_table_size_a_stated_fact():
    hands, _ = parse_document(
        {
            "version": PAYLOAD_VERSION,
            "hands": [
                {
                    "hero": "BB",
                    "hero_cards": "AhKs4h3s",
                    "players": [{"position": "SB"}, {"position": "BB"}],
                    "seats": ["SB", "BB"],
                    "actions": [{"seat": "SB", "action": "Call"}, {"seat": "BB", "action": "Check"}],
                }
            ],
        }
    )

    assert hands[0].table_size == 2
    assert hands[0].table_size_stated is True


@pytest.mark.parametrize("key", ["2AAA", "AA(2A)", "AKs", "AA"])
def test_existing_abstract_hand_keys_remain_readable_without_concrete_suits(key):
    game = "NL" if key in {"AKs", "AA"} else "PLO"
    hands, report = parse_document(payload(raw_hand(hero_cards=key, game=game)))

    assert report.problems == ()
    assert hands[0].hand_key == key


def test_equal_player_stacks_supply_known_root_depth_and_block_wrong_simulation():
    hands, report = parse_document(
        payload(
            raw_hand(
                effective_stack_bb="",
                stack_bb="",
                players=[{"position": "SB", "stack_bb": 40.0}, {"position": "BB", "stack_bb": 40.0}],
            )
        )
    )

    assert report.problems == ()
    assert hands[0].stack_bb == 40.0
    assert hands[0].stack_stated is True
    assert matcher_over(FakeSimulation(stack_bb=100.0)).match(hands[0].decisions()[0]).status == "no simulation"


def test_the_hero_s_hand_may_be_the_export_s_own_key():
    hands, _ = parse_document(payload(raw_hand(hero_cards="(3K)(4A)")))

    assert hands[0].hand_key == "(3K)(4A)"


# --------------------------------------------------------------------------------------
# The decisions of a hand


def test_only_the_hero_s_turns_become_decisions():
    hand = hand_of(act("SB", "Raise", 2.5), act("BB", "Call"), act("SB", "Check"))

    decisions = hand.decisions()

    assert [decision.index for decision in decisions] == [0, 2]
    assert [decision.taken.action for decision in decisions] == ["Raise", "Check"]


def test_a_decision_carries_the_pot_it_was_made_into():
    """The blinds, then what the two of them put in: the small blind's 3 and the big blind's 3."""
    hand = hand_of(act("SB", "Raise", 3.0), act("BB", "Call"), act("SB", "Check"))

    first, second = hand.decisions()

    assert first.pot_bb == pytest.approx(1.5), "the blinds, before anyone acts"
    assert second.pot_bb == pytest.approx(6.0), "0.5 + 2.5 + 3"


def test_a_hand_that_names_no_seating_order_has_no_pot():
    """The blinds are the last two seats of the order; without it, nobody knows whose they are."""
    hand = hand_of(act("SB", "Raise", 3.0), act("BB", "Call"), seats=())

    assert [decision.pot_bb for decision in hand.decisions()] == [None]


def test_a_raise_with_no_amount_takes_the_pot_with_it():
    """A pot computed as though the raise had been a call would be smaller than the real one."""
    hand = hand_of(act("SB", "Raise"), act("BB", "Call"), act("SB", "Check"))

    first, second = hand.decisions()

    assert first.pot_bb == pytest.approx(1.5)
    assert second.pot_bb is None


def test_v1_blind_ratio_sets_the_factual_opening_pot():
    hands, _ = parse_document(
        {
            "version": PAYLOAD_VERSION,
            "hands": [
                {
                    "hero": "SB",
                    "hero_cards": "AhKs4h3s",
                    "game": "PLO",
                    "table_size": 2,
                    "seats": ["SB", "BB"],
                    "blinds": {"sb": 0.4, "bb": 1.0, "sb_bb": 0.4},
                    "actions": [{"seat": "SB", "action": "Fold"}],
                }
            ],
        }
    )

    decision = hands[0].decisions()[0]
    query = SimulationQuery.from_hand(hands[0])

    assert decision.pot_bb == pytest.approx(1.4)
    assert query.sb_bb == pytest.approx(0.4)
    assert query.blinds_stated is True


def test_short_all_in_call_uses_the_real_total_contribution_and_pot_facts():
    hands, _ = parse_document(
        {
            "version": PAYLOAD_VERSION,
            "hands": [
                {
                    "hero": "BB",
                    "hero_cards": "AhKs4h3s",
                    "game": "PLO",
                    "table_size": 3,
                    "seats": ["BU", "SB", "BB"],
                    "players": [
                        {"position": "BU", "stack_bb": 100.0},
                        {"position": "SB", "stack_bb": 2.0},
                        {"position": "BB", "stack_bb": 100.0},
                    ],
                    "game_type": "ring",
                    "tournament": None,
                    "blinds": {"sb": 0.5, "bb": 1.0, "sb_bb": 0.5},
                    "actions": [
                        {"seat": "BU", "action": "Raise", "to_bb": 3.5, "amount_bb": 3.5},
                        {"seat": "SB", "action": "Call", "to_bb": 2.0, "amount_bb": 1.5, "all_in": True},
                        {"seat": "BB", "action": "Fold", "pot_before_bb": 6.5, "to_call_bb": 2.5},
                    ],
                }
            ],
        }
    )

    decision = hands[0].decisions()[0]

    assert decision.pot_bb == pytest.approx(6.5)
    assert decision.reconstructed_pot_bb == pytest.approx(6.5)
    assert decision.pot_discrepancy_bb == pytest.approx(0.0)
    assert decision.taken.to_call_bb == pytest.approx(2.5)
    assert hands[0].actions[1].added_bb == pytest.approx(1.5)
    assert hands[0].actions[1].to_bb == pytest.approx(2.0)
    assert hands[0].actions[1].all_in is True
    assert hands[0].seat_stacks_bb == (("BU", 100.0), ("SB", 2.0), ("BB", 100.0))
    assert hands[0].game_type == "ring"
    assert hands[0].tournament_context is False


def test_actions_are_normalized_using_their_legal_betting_state():
    assert RealAction("BB", "Call", to_call_bb=0.0).kind == "Check"
    short_call = RealAction("SB", "AllIn", to_bb=2.0, added_bb=1.5, to_call_bb=2.5, all_in=True)
    all_in_raise = RealAction("SB", "AllIn", to_bb=20.0, added_bb=17.0, to_call_bb=3.0, all_in=True)
    unresolved = RealAction("SB", "AllIn", to_bb=2.0, all_in=True)
    assert short_call.kind == all_in_raise.kind == unresolved.kind == "AllIn"
    assert short_call.betting_kind == "Call"
    assert all_in_raise.betting_kind == "Raise"
    assert unresolved.betting_kind == "Unknown"
    assert RealAction("SB", "mystery", to_bb=3.0).kind == "Unknown"


def test_a_producer_pot_disagreement_is_retained_beside_the_reconstruction():
    hand = hand_of(
        act("BU", "Raise", 3.5),
        act("SB", "Call", 2.0),
        RealAction(seat="BB", action="Fold", pot_before_bb=6.25),
        hero="BB",
        table_size=3,
        seats=("BU", "SB", "BB"),
    )

    decision = hand.decisions()[0]

    assert decision.pot_bb == pytest.approx(6.25)
    assert decision.reconstructed_pot_bb == pytest.approx(6.5)
    assert decision.pot_discrepancy_bb == pytest.approx(-0.25)


def test_a_decision_names_the_family_of_line_it_belongs_to():
    hand = hand_of(act("SB", "Raise", 3.0), act("BB", "Call"), act("SB", "Check"), hero="BB")

    decisions = hand.decisions()

    assert decisions[0].family == "vs open"
    assert decisions[0].response_kind == "Call"
    assert decisions[0].hero == "BB"


# --------------------------------------------------------------------------------------
# Matching: what the tree holds, and how exactly


def test_a_raise_of_the_size_the_tree_holds_is_an_exact_match(csv_simulation):
    """The table's ``raise 75%`` is a raise to 2.5bb from the small blind, and 2.5 is what was played."""
    decisions = hand_of(act("SB", "Raise", 2.5), act("BB", "Fold")).decisions()

    match = matcher_over(csv_simulation).match(decisions[0])

    assert match.status == "exact"
    assert match.taken_action == "Raise75"
    assert match.node is not None
    assert match.node.hero == "SB"


def test_a_provider_defined_raise_label_uses_its_declared_sizing():
    simulation = FakeSimulation(
        actions=("HouseSize", "Call", "Fold"),
        sizings={
            "housesize": Sizing("pot", 0.75),
            "call": Sizing("call"),
            "fold": Sizing("fold"),
        },
    )
    decision = hand_of(act("SB", "Raise", 2.5), act("BB", "Fold")).decisions()[0]

    match = matcher_over(simulation).match(decision)

    assert match.status == "exact"
    assert match.taken_action == "HouseSize"


def test_a_decisions_reference_does_not_depend_on_its_action_or_later_actions():
    folded = hand_of(act("SB", "Raise", 3.0), act("BB", "Fold"), hero="SB").decisions()[0]
    called = hand_of(act("SB", "Raise", 3.0), act("BB", "Call", 3.0), hero="SB").decisions()[0]
    matcher = matcher_over(FakeSimulation())

    fold_match = matcher.match(folded)
    call_match = matcher.match(called)

    assert fold_match.comparison.simulation_id == call_match.comparison.simulation_id
    assert fold_match.comparison.of("sizings") == call_match.comparison.of("sizings")
    assert fold_match.comparison.of("sizings").status == "note"


def test_a_raise_within_the_tolerance_is_matched_as_sized():
    """The real world rounds the amount; the export does not round its buttons."""
    decisions = hand_of(act("SB", "Raise", 2.6)).decisions()

    match = matcher_over(FakeSimulation()).match(decisions[0])

    assert match.status == "sized"
    assert match.taken_action == "Raise75"
    assert match.matched is True


def test_the_sizing_tolerance_is_the_whole_of_what_approximate_means():
    decisions = hand_of(act("SB", "Raise", 2.62)).decisions()
    tight = matcher_over(FakeSimulation(), tolerance=Tolerance(blinds=0.05))

    match = tight.match(decisions[0])

    assert match.status == "unsupported"
    assert match.matched is False
    assert "no raise to 2.62bb" in match.note


def test_two_stored_raises_a_coin_toss_apart_are_ambiguous():
    """75% and 80% of a pot are 2.5bb and 2.6bb here: 2.55bb is genuinely either."""
    simulation = FakeSimulation(actions=("Raise75", "Raise80", "Call"))
    decisions = hand_of(act("SB", "Raise", 2.55)).decisions()

    match = matcher_over(simulation).match(decisions[0])

    assert match.status == "ambiguous"
    assert match.matched is False
    assert "Raise75, Raise80" in match.note
    assert match.taken_action is None, "an ambiguous read names no action"


def test_a_raise_the_tree_does_not_hold_is_not_rounded_onto_one_it_does():
    """8bb is not 75% of this pot, and calling it one would invent a strategy."""
    decisions = hand_of(act("SB", "Raise", 8.0)).decisions()

    match = matcher_over(FakeSimulation()).match(decisions[0])

    assert match.status == "unsupported"
    assert match.matched is False
    assert match.taken_action is None
    assert "no raise to 8bb here" in match.note


def test_a_raise_the_history_does_not_size_is_the_tree_s_own_when_it_holds_one():
    """Nothing to choose between, so the node is settled even though the size was not compared."""
    decisions = hand_of(act("SB", "Raise")).decisions()

    match = matcher_over(FakeSimulation(actions=("Raise75", "Call"))).match(decisions[0])

    assert match.status == "sized"
    assert match.taken_action == "Raise75"
    assert "does not say" in match.note


def test_a_raise_the_history_does_not_size_is_ambiguous_when_the_tree_holds_several():
    decisions = hand_of(act("SB", "Raise")).decisions()

    match = matcher_over(FakeSimulation(actions=("Raise75", "Raise80", "Call"))).match(decisions[0])

    assert match.status == "ambiguous"
    assert match.matched is False


def test_a_shove_is_matched_against_the_tree_s_own_all_in():
    simulation = FakeSimulation(actions=("AllIn", "Fold"), sizings={"allin": Sizing("allin"), "fold": Sizing("fold")})
    decisions = hand_of(RealAction("SB", "AllIn", to_bb=100.0, added_bb=99.5, to_call_bb=0.5, all_in=True)).decisions()

    match = matcher_over(simulation).match(decisions[0])

    assert match.status == "exact"
    assert match.taken_action == "AllIn"


#: A three-handed table in acting order, blinds last -- which is how a provider names its
#: seats, and the order that decides who has posted what.
THREE_HANDED = ("BU", "SB", "BB")


def test_an_earlier_raise_is_identified_by_its_own_amount():
    """The fix this test exists for: ``Raise`` and ``Raise75`` are not the same node.

    A line read by *kind* would resolve to whichever sizing the tree happened to hold first, so
    a hand that raised to 2.5bb and a hand that raised to 8bb would be reviewed against one
    node. The node here names the sizing the amount came to.
    """
    simulation = FakeSimulation(seats=THREE_HANDED)
    decisions = hand_of(
        act("BU", "Fold"), act("SB", "Raise", 2.5), act("BB", "Call"), hero="BB", table_size=3, seats=THREE_HANDED
    ).decisions()

    match = matcher_over(simulation).match(decisions[0])

    assert match.status == "exact"
    assert match.node is not None
    assert match.node.hero == "BB"
    assert match.node.path == (("BU", "Fold"), ("SB", "Raise75")), "the sizing, not the kind"


def test_an_earlier_raise_the_tree_does_not_hold_stops_the_line():
    """The node behind a raise no stored action comes to is not the node behind a holdable one."""
    simulation = FakeSimulation(seats=THREE_HANDED)
    decisions = hand_of(
        act("BU", "Fold"), act("SB", "Raise", 5.0), act("BB", "Call"), hero="BB", table_size=3, seats=THREE_HANDED
    ).decisions()

    match = matcher_over(simulation).match(decisions[0])

    assert match.status == "unsupported"
    assert match.node is None
    assert "no raise to 5bb here for SB" in match.note


def test_a_line_that_reaches_a_seat_the_tree_does_not_have_is_unsupported():
    simulation = FakeSimulation(seats=THREE_HANDED)
    decisions = hand_of(
        act("CO", "Fold"), act("SB", "Raise", 2.5), act("BB", "Call"), hero="BB", table_size=3, seats=THREE_HANDED
    ).decisions()

    match = matcher_over(simulation).match(decisions[0])

    assert match.status == "unsupported"
    assert "CO, who is not seated" in match.note


def test_a_hand_of_another_table_size_has_no_compatible_simulation():
    """And the note names the nearest simulation and what it disagreed about."""
    decisions = hand_of(act("SB", "Raise", 2.5), hero="SB", table_size=6).decisions()

    match = matcher_over(FakeSimulation()).match(decisions[0])

    assert match.status == "no simulation"
    assert "6-max" in match.note
    assert "HU vs 6-max" in match.note
    assert match.matched is False


def test_a_simulation_of_another_depth_is_not_this_hand():
    decisions = hand_of(act("SB", "Raise", 2.5), stack_bb=130.0).decisions()

    assert matcher_over(FakeSimulation(stack_bb=100.0)).match(decisions[0]).status == "no simulation"
    assert (
        matcher_over(FakeSimulation(stack_bb=100.0), tolerance=Tolerance(stack_bb=40.0)).match(decisions[0]).status
        == "exact"
    )


def test_a_tree_that_does_not_size_its_ante_prices_nothing():
    """Every amount on the table is built on the ante, so no raise can be compared without it."""
    decisions = hand_of(act("SB", "Raise", 2.5)).decisions()

    match = matcher_over(FakeSimulation(ante_bb=None)).match(decisions[0])

    assert match.status == "unsupported"
    assert "ante" in match.note


def test_a_simulation_of_another_ante_structure_is_not_this_hand():
    """The ante is dead money in every pot, so two trees that differ by it are two games.

    Compatible on game, table size and depth alone, a fold or a call would be reported as an
    exact match -- carrying the EV of a solution solved for a different pot, with nothing
    about the answer looking wrong.
    """
    decisions = hand_of(act("SB", "Fold"), ante_bb=0.5).decisions()

    assert matcher_over(FakeSimulation(ante_bb=0.0)).match(decisions[0]).status == "no simulation"
    assert matcher_over(FakeSimulation(ante_bb=0.25)).match(decisions[0]).status == "no simulation"
    assert matcher_over(FakeSimulation(ante_bb=0.5)).match(decisions[0]).status == "exact"
    assert "ante" in matcher_over(FakeSimulation(ante_bb=0.0)).match(decisions[0]).note


def test_a_raise_is_compared_without_the_ante_the_seat_posted():
    """A history records what a raise came to in the betting; the ante is not part of it.

    Counted together, a raise to four in a half-blind-ante game reads as a raise to four and
    a half: a raise the tree holds is reported as one it does not.
    """
    simulation = FakeSimulation(
        actions=("RaisePot", "Fold"),
        sizings={"raisepot": Sizing("pot", 1.0), "fold": Sizing("fold", 0.0)},
        strategy={"RaisePot": (1.0, 0.0), "Fold": (0.0, 0.0)},
        ante_bb=0.5,
    )
    decisions = hand_of(act("SB", "Raise", 4.0), ante_bb=0.5).decisions()

    match = matcher_over(simulation).match(decisions[0])

    assert match.status == "exact", "the pot-sized raise from the small blind is to 4bb"
    assert match.taken_action == "RaisePot"


def test_the_closest_depth_wins_over_the_one_listed_first():
    """A 90bb tree beside the 100bb one is a near-miss, and a near-miss is not the hand.

    Both are inside the tolerance, so both are candidates -- but the hand was played at one
    of them, and the first one the configuration happens to list is not it.
    """
    decisions = hand_of(act("SB", "Fold")).decisions()

    match = matcher_over(
        FakeSimulation(stack_bb=90.0),
        FakeSimulation(stack_bb=100.0),
        tolerance=Tolerance(stack_bb=20.0),
    ).match(decisions[0])

    assert match.status == "exact"
    assert match.simulation == "sim1", "the tree at the depth the hand was played at"


def test_only_the_simulation_the_catalog_chose_is_walked():
    """A lower-ranked tree holding the node is not the hand's environment.

    Both sit inside the stack tolerance and the hand was played at one of them. Letting the
    other answer because it is the one with a node on this line would price the hand against
    another table's numbers while every ranking said the closer tree was the one in use.
    """
    decisions = hand_of(act("SB", "Raise", 2.5)).decisions()

    match = matcher_over(
        FakeSimulation(stack_bb=100.0, strategy={}),
        FakeSimulation(stack_bb=90.0),
        tolerance=Tolerance(stack_bb=20.0),
    ).match(decisions[0])

    assert match.status == "no node"
    assert match.simulation == "sim0", "the tree at the depth the hand was played at"
    assert "nothing for this hand" in match.note


def test_cards_that_do_not_convert_are_unsupported():
    """Two cards are a hold'em hand, not a four-card one, and nothing is claimed about it."""
    decisions = hand_of(act("SB", "Raise", 2.5), cards="AhKs").decisions()

    match = matcher_over(FakeSimulation()).match(decisions[0])

    assert match.status == "unsupported"
    assert "cannot be read" in match.note


def test_a_node_that_holds_nothing_for_the_hand_is_not_a_match():
    simulation = FakeSimulation(strategy={})
    decisions = hand_of(act("SB", "Raise", 2.5)).decisions()

    match = matcher_over(simulation).match(decisions[0])

    assert match.status == "no node"
    assert match.matched is False
    assert "nothing for this hand" in match.note


def test_a_call_is_matched_by_kind(csv_simulation):
    decisions = hand_of(act("SB", "Calls")).decisions()

    match = matcher_over(csv_simulation).match(decisions[0])

    assert match.status == "exact"
    assert match.taken_action == "Call"


def test_a_zero_to_call_check_matches_a_passive_monker_call():
    simulation = FakeSimulation(
        actions=("Call", "Fold"),
        strategy={"Call": (1.0, 0.0), "Fold": (0.0, -1.0)},
    )
    decision = hand_of(RealAction("SB", "Call", to_call_bb=0.0)).decisions()[0]

    match = matcher_over(simulation).match(decision)

    assert decision.taken.kind == "Check"
    assert match.status == "exact"
    assert match.taken_action == "Call", "the stored provider name remains available for lookup"


# --------------------------------------------------------------------------------------
# What a match is worth


def test_a_matched_decision_says_what_the_action_cost(csv_simulation):
    """Folding a hand the solver raises: 1.2bb of expectation given up."""
    decisions = hand_of(act("SB", "Fold")).decisions()

    entry = review(decisions, matcher_over(csv_simulation))[0]

    assert entry.status == "exact"
    assert entry.taken_ev == pytest.approx(-0.5), "the EV is read in big blinds"
    assert entry.best_ev == pytest.approx(1.2)
    assert entry.best_action == "Raise75"
    assert entry.ev_loss_bb == pytest.approx(1.7)


def test_an_unmatched_decision_is_given_no_strategy_and_no_loss():
    decisions = hand_of(act("SB", "Raise", 8.0)).decisions()

    entry = review(decisions, matcher_over(FakeSimulation()))[0]

    assert entry.mix == ()
    assert entry.best_action is None
    assert entry.taken_ev is None
    assert entry.ev_loss_bb is None, "no number is better than a fabricated one"


def test_a_tree_that_reports_no_ev_gives_no_loss():
    simulation = FakeSimulation(strategy={"Raise75": (0.6, None), "Call": (0.4, None), "Fold": (0.0, None)})
    decisions = hand_of(act("SB", "Call")).decisions()

    entry = review(decisions, matcher_over(simulation))[0]

    assert entry.status == "exact"
    assert entry.best_action is None
    assert entry.ev_loss_bb is None
    assert entry.mix, "the frequencies are there to show"


def test_a_partial_ev_vector_keeps_frequencies_but_abstains_from_best_move_and_loss():
    simulation = FakeSimulation(strategy={"Raise75": (0.6, 1.2), "Call": (0.4, None), "Fold": (0.0, 0.0)})
    decisions = hand_of(act("SB", "Call")).decisions()

    entry = review(decisions, matcher_over(simulation))[0]

    assert [result.frequency for result in entry.mix] == [0.6, 0.4, 0.0]
    assert entry.score is not None
    assert entry.score.reason == "incomplete_or_nonfinite_ev"
    assert entry.best_action is None
    assert entry.taken_ev is None
    assert entry.ev_loss_bb is None


def test_a_hand_missing_from_one_legal_action_is_not_scored_as_a_complete_node():
    simulation = FakeSimulation(strategy={"Call": (1.0, 0.0)})
    decisions = hand_of(act("SB", "Call")).decisions()

    entry = review(decisions, matcher_over(simulation))[0]

    assert entry.mix[0].frequency == 1.0
    assert entry.score is not None
    assert entry.score.reason == "incomplete_legal_actions"
    assert entry.best_action is None
    assert entry.ev_loss_bb is None


def test_a_worse_decision_ranks_before_a_better_one_and_the_unpriced_come_last(csv_simulation):
    hands = [
        hand_of(act("SB", "Raise", 2.5), hand_id="fine"),
        hand_of(act("SB", "Fold"), hand_id="bad"),
        hand_of(act("SB", "Raise", 8.0), hand_id="unsized"),
    ]

    ranked = ranked_by_loss(review_hands(hands, matcher_over(csv_simulation)))

    assert [entry.decision.hand.hand_id for entry in ranked] == ["bad", "fine", "unsized"]


def test_mistakes_are_the_matched_losses_over_the_floor(csv_simulation):
    hands = [hand_of(act("SB", "Raise", 2.5), hand_id="fine"), hand_of(act("SB", "Fold"), hand_id="bad")]

    reviewed = review_hands(hands, matcher_over(csv_simulation))

    assert [entry.decision.hand.hand_id for entry in mistakes(reviewed, MIN_LOSS_BB)] == ["bad"]
    assert mistakes(reviewed, min_loss_bb=2.0) == []


# --------------------------------------------------------------------------------------
# From a reviewed mistake to a session


def test_the_spot_of_a_reviewed_decision_is_the_node_not_the_real_hand(csv_simulation):
    """Drilling the mistake means the decision, with whatever hands the node holds."""
    decisions = hand_of(act("SB", "Raise", 2.5)).decisions()

    entry = review(decisions, matcher_over(csv_simulation))[0]
    spot = entry.decision.spot(entry.match.node)

    assert spot.hero == "SB"
    assert spot.line == [], "the root decision is reached with nothing before it"
    assert "h1" in spot.label, "the hand it came from stays with it"


def test_review_refuses_a_strategy_that_becomes_unavailable_after_matching(monkeypatch):
    simulation = FakeSimulation(strategy={"Raise75": (0.5, 100), "Call": (0.5, 0), "Fold": (0, -50)})
    matcher = matcher_over(simulation)
    original_match = matcher.match

    def match_then_invalidate(decision):
        match = original_match(decision)
        assert match.matched
        simulation.last_diagnostic = "source generation changed"
        return match

    monkeypatch.setattr(matcher, "match", match_then_invalidate)
    entry = review(hand_of(act("SB", "Fold")).decisions(), matcher)[0]
    assert not entry.match.matched
    assert "source generation changed" in entry.match.note
    assert entry.mix == ()
    assert entry.score is not None and not entry.score.eligible
    assert entry.taken_ev is None and entry.best_ev is None


def test_a_session_takes_one_spot_per_node_worst_first(csv_simulation):
    """Two hands played badly on one decision are one thing to work on, not two."""
    hands = [
        hand_of(act("SB", "Fold"), hand_id="bad-one"),
        hand_of(act("SB", "Fold"), hand_id="bad-two"),
        hand_of(act("SB", "Raise", 2.5), hand_id="fine"),
    ]
    reviewed = review_hands(hands, matcher_over(csv_simulation))

    spots = session_spots(reviewed)

    assert len(spots) == 1, "one node, however many hands were played badly on it"
    assert spots[0].hero == "SB"


def test_a_session_takes_the_nodes_of_the_deepest_mistakes(csv_simulation):
    """Worst first, and each spot is *that* node: the big blind's decision is behind the raise."""
    hands = [
        hand_of(act("SB", "Fold"), hand_id="folded-the-button"),
        hand_of(act("SB", "Raise", 2.5), act("BB", "Call"), hand_id="called-the-raise", hero="BB"),
    ]
    reviewed = review_hands(hands, matcher_over(csv_simulation))

    spots = session_spots(reviewed)

    assert [spot.hero for spot in spots] == ["SB", "BB"], "1.7bb of loss before 0.1bb of it"
    assert [entry.decision.hand.hand_id for entry in economic_mistakes(reviewed)] == ["folded-the-button"]
    assert [list(spot.line) for spot in spots] == [[], [("SB", "Raise75")]]
    assert session_spots(reviewed, limit=1) == spots[:1]


def test_a_review_counts_what_matched_and_what_did_not(tmp_path, table):
    path = tmp_path / "review.json"
    path.write_text(
        json.dumps(
            payload(
                raw_hand(hand_id="matched", actions=[{"seat": "SB", "action": "Fold"}]),
                raw_hand(hand_id="unsized", actions=[{"seat": "SB", "action": "Raise", "to_bb": 8.0}]),
                raw_hand(hand_id="six-handed", table_size=6, seats=["UTG", "MP", "CO", "BU", "SB", "BB"]),
            )
        ),
        encoding="utf-8",
    )

    review_of_file = review_document(path, matcher_over(csv_provider(table)))

    assert review_of_file.summary().splitlines()[0] == "Decisions reviewed: 3"
    assert review_of_file.by_status()["exact"] == 1
    assert review_of_file.by_status()["unsupported"] == 1
    assert review_of_file.by_status()["no simulation"] == 1
    assert len(review_of_file.matched) == 1
    assert len(review_of_file.unmatched) == 2
    summary = review_of_file.summary()
    assert "Matched decisions: 1 / 3" in summary
    assert "Priced decisions: 1 / 3" in summary
    assert "Exact EV unavailable: 2 / 3" in summary
    assert "Sum of local decision gaps (not session profit): 1.70 bb over 1 priced decisions" in summary


def test_review_summary_counts_each_decision_in_a_multi_turn_hand():
    simulation = FakeSimulation(strategy={"Raise75": (0.5, 120.0), "Call": (0.5, 0.0), "Fold": (0.0, -50.0)})
    hand = hand_of(
        act("SB", "Raise", 2.5),
        act("BB", "Call"),
        RealAction("SB", "Call", to_call_bb=0.0),
        hand_id="two-turn-hand",
    )
    reviewed = review_hands([hand], matcher_over(simulation))

    summary = Review(decisions=reviewed).summary()

    assert len(reviewed) == 2
    assert "Matched decisions: 2 / 2" in summary
    assert "Priced decisions: 2 / 2" in summary
    assert "Exact EV unavailable: 0 / 2" in summary
    assert "Sum of local decision gaps (not session profit): 1.20 bb over 2 priced decisions" in summary


def test_a_review_keeps_the_problems_the_document_had(tmp_path, table):
    path = tmp_path / "review.json"
    path.write_text(json.dumps(payload(raw_hand(), raw_hand(hero_cards=""))), encoding="utf-8")

    review_of_file = review_document(path, matcher_over(csv_provider(table)))

    assert review_of_file.report is not None
    assert review_of_file.report.problems
    assert review_of_file.report.hands == 1


@pytest.mark.parametrize(
    ("played", "strategy", "expected"),
    [
        ("Fold", {"HouseSize": (0.5, 120), "Call": (0, 0), "Fold": (0.5, -50)}, "Fold → Raise"),
        ("Raise", {"HouseSize": (0.5, -50), "Call": (0, 0), "Fold": (0.5, 120)}, "Raise → Fold"),
    ],
)
def test_review_error_type_preserves_provider_defined_raise_kind(played, strategy, expected):
    simulation = FakeSimulation(
        actions=("HouseSize", "Call", "Fold"),
        sizings={"housesize": Sizing("pot", 0.75), "call": Sizing("call"), "fold": Sizing("fold")},
        strategy=strategy,
    )
    decision = hand_of(act("SB", played, 2.5 if played == "Raise" else None)).decisions()[0]
    entry = review([decision], matcher_over(simulation))[0]
    assert entry.ev_loss_bb == pytest.approx(1.7)
    assert entry.error_type == expected


def test_prior_raise_with_unavailable_hand_does_not_use_another_hand(monkeypatch):
    from preflop_advisor.simulation_catalog import action_set
    from preflop_advisor.strategy import node_for

    simulation = FakeSimulation(actions=("raise75", "fold"), strategy={"raise75": (0.5, 100), "fold": (0.5, 0)})
    original = simulation.strategy

    def read(node, hand):
        if hand == REFERENCE_HAND:
            simulation.last_diagnostic = "invalid source distribution"
            return ()
        simulation.last_diagnostic = None
        return original(node, hand)

    monkeypatch.setattr(simulation, "strategy", read)
    monkeypatch.setattr("preflop_advisor.simulation_catalog.hand_for_key", lambda key: "another hand")
    node = node_for("SB", [])
    assert action_set(simulation, node, REFERENCE_HAND) == ()
    matcher = matcher_over(simulation)
    name, status, note = matcher._identify_sizing(
        simulation, [], act("SB", "Raise", 2.5), REFERENCE_HAND, simulation.metadata(), simulation.sizings()
    )
    assert name is None and status == "no node"
    assert "invalid source distribution" in note
    decision = hand_of(act("SB", "Raise", 2.5), act("BB", "Fold"), hero="BB").decisions()[-1]
    match = matcher.match(decision)
    assert not match.matched
    assert "invalid source distribution" in match.note
