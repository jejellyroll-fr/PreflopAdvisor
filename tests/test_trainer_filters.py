"""Narrowing a study session: the line families, the hand classes, and what passes.

A filter is only worth having if it means one thing: the family of a line is read off its
shape rather than off a label, a hand class is read through the canonical key, and a
session asked for one kind of decision is never answered with another.
"""

import pytest

from preflop_advisor import trainer_filters
from preflop_advisor.hand_classes import (
    CLASSES,
    classes_for,
    classify,
    is_connected,
    is_pair,
    is_rundown,
    ranks_of,
    suited_groups,
    top_pair_rank,
)
from preflop_advisor.strategy import StrategyResult
from preflop_advisor.trainer import Spot, spots_for
from preflop_advisor.trainer_filters import (
    FAMILIES,
    FilterOptions,
    TrainerFilter,
    family_of,
    filtered_spots,
    spot_families,
    villain_of,
)

SIX_MAX = ["UTG", "MP", "CO", "BU", "SB", "BB"]


def answer(*shares: tuple[str, float]) -> tuple[StrategyResult, ...]:
    """A node's answer, from ``(action, frequency)`` pairs; the EV is irrelevant here."""
    return tuple(StrategyResult(action, frequency, 0.0) for action, frequency in shares)


# --------------------------------------------------------------------------------------
# The hand taxonomy
# --------------------------------------------------------------------------------------


def test_a_hand_is_read_through_its_canonical_key():
    """Both spellings, one classification: the key is what says which cards share a suit."""
    assert sorted(ranks_of("(3K)(4A)")) == sorted(["3", "K", "4", "A"])
    assert suited_groups("(3K)(4A)") == 2
    assert suited_groups("KA(23)") == 1
    assert suited_groups("KA23") == 0
    assert classify("AhKs4h3s") == classify("(3K)(4A)")


def test_a_paird_hand_reads_its_parenthesised_ranks_too():
    """``KA(KA)`` is two pairs of two, which only reads as pairs if both halves count."""
    assert sorted(ranks_of("KA(KA)")) == sorted(["K", "A", "K", "A"])
    assert is_pair("KA(KA)") is True
    assert top_pair_rank("KA(KA)") == "A"


@pytest.mark.parametrize(
    "hand,expected",
    [
        ("AhKs4h3s", "double-suited"),
        ("AhKs4d3c", "rainbow"),
        ("AhAdKsKd", "AAxx"),
        ("AhAdKsQd", "pocket pair"),
        ("2h3d4s5c", "rundown"),
        ("AhKdQsJc", "connected"),
        ("9d8s7c6h", "low-card"),
    ],
)
def test_a_hand_carries_the_classes_of_its_shape(hand, expected):
    assert expected in classify(hand, "PLO")


def test_a_pair_is_ranked_by_its_top_pair():
    assert top_pair_rank("AhAdKsQd") == "A"
    assert top_pair_rank("KhKdQsJd") == "K"
    assert top_pair_rank("AhKsQdJc") is None
    assert is_pair("AAAA")
    assert not is_pair("AhKsQdJc")


def test_a_rundown_is_every_rank_in_a_row_not_merely_some_of_them():
    assert is_rundown("2345")
    assert is_rundown("JT98")
    assert not is_rundown("A234"), "the ace is not next to the two"
    assert not is_rundown("2689")
    assert is_connected("J987"), "three in a row is connected, if not a rundown"
    assert is_rundown("J987") is False, "and it is not the four-card one"
    assert is_connected("J982") is False, "two in a row is not a connection"


def test_a_two_card_game_is_offered_what_it_can_have():
    holdem = classes_for("NL")
    omaha = classes_for("PLO")

    assert "suited" in holdem and "offsuit" in holdem
    assert "pocket pair" in holdem, "a pair is a pair in any game"
    assert "double-suited" not in holdem
    assert "double-suited" in omaha
    assert "offsuit" not in omaha
    assert "AAxx" not in holdem, "four cards is what makes AAxx a shape"


def test_every_class_has_a_name_and_a_test():
    assert all(name and callable(test) for name, test in CLASSES)
    assert next(name for name, _ in CLASSES) == "AAxx", "the most specific class comes first"


def test_a_hand_that_is_not_a_hand_is_classified_as_nothing():
    assert classify("") == ()
    assert classify("nonsense") == ()


def test_a_key_of_four_ranks_is_not_read_as_a_holdem_hand():
    """``JT98`` is four ranks: as a hold'em hand it became ``J9o``, keeping two of them.

    Four characters is a hold'em hand (``AhKs``) and a key of four ranks, and the
    converter only has the length to go on. A key is what the taxonomy reads, so the
    second must not be taken for the first -- which dropped the rundown and the
    connection it is, and classified a hand nobody asked about.
    """
    assert classify("JT98", "PLO") == classify("JhTd9s8c", "PLO")
    assert "rundown" in classify("JT98", "PLO")
    assert "rainbow" in classify("JT98", "PLO")


def test_a_concrete_holdem_hand_is_still_converted():
    """The four-character rule is about ranks and suits, not about length alone."""
    assert classify("AhKh", "NL") == classify("AKs", "NL")
    assert classify("AhKs", "NL") == classify("AKo", "NL")
    assert "suited" in classify("AhKh", "NL")
    assert "rainbow" not in classify("AhKh", "NL"), "a two-card hand is not a rainbow"


# --------------------------------------------------------------------------------------
# The line families
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line,hero,expected",
    [
        ([], "BB", "unopened"),
        ([("UTG", "Fold"), ("HJ", "Fold"), ("CO", "Fold")], "BU", "unopened"),
        ([("SB", "Call")], "BB", "bb option"),
        ([("SB", "Call")], "BU", "vs limpers"),
        ([("SB", "Raise")], "BB", "vs open"),
        ([("UTG", "Call"), ("CO", "Raise")], "BB", "vs iso-raise"),
        ([("UTG", "Raise"), ("CO", "Call")], "BU", "squeeze opportunity"),
        ([("UTG", "Raise"), ("CO", "Call"), ("BU", "Raise")], "SB", "vs squeeze"),
        ([("SB", "Raise"), ("BB", "Raise")], "SB", "vs 3bet"),
        ([("SB", "Raise"), ("BB", "Raise"), ("SB", "Raise")], "BB", "vs 4bet"),
        ([("SB", "Raise"), ("BB", "Raise"), ("SB", "Raise"), ("BB", "Raise")], "SB", "vs 5bet"),
        ([("SB", "All_In")], "BB", "unknown"),
    ],
)
def test_a_family_is_read_before_the_hero_responds(line, hero, expected):
    assert family_of(line, hero) == expected


def test_all_in_is_not_a_raise_until_the_contribution_and_call_amount_are_known():
    from preflop_advisor.hand_review import RealAction

    short_call = RealAction("SB", "AllIn", to_bb=2.0, added_bb=1.5, to_call_bb=2.5, all_in=True)
    all_in_raise = RealAction("SB", "AllIn", to_bb=20.0, added_bb=17.0, to_call_bb=3.0, all_in=True)

    assert family_of([("SB", short_call.betting_kind)], "BB") == "bb option"
    assert family_of([("SB", all_in_raise.betting_kind)], "BB") == "vs open"
    assert family_of([("SB", "AllIn")], "BB") == "unknown"


def test_every_family_of_the_catalogue_is_one_of_the_named_ones():
    assert set(spot_families(SIX_MAX).values()) <= set(FAMILIES)


def test_the_heads_up_catalogue_is_family_by_family():
    families = spot_families(["SB", "BB"])

    assert families["SB first in"] == "unopened"
    assert families["BB vs SB open"] == "vs open"
    assert families["SB vs BB 3bet"] == "vs 3bet"
    assert families["BB vs SB limp"] == "bb option"


def test_the_villain_is_whoever_last_raised():
    assert villain_of([("UTG", "Raise"), ("CO", "Call"), ("BU", "Raise")]) == "BU"
    assert villain_of([("UTG", "Raise")]) == "UTG"
    assert villain_of([("SB", "Call")]) == "SB"
    assert villain_of([]) is None


# --------------------------------------------------------------------------------------
# The filter
# --------------------------------------------------------------------------------------


def test_an_empty_filter_restricts_nothing():
    filters = TrainerFilter()

    assert filters.active() is False
    assert filters.describe() == "everything"
    assert len(filtered_spots(SIX_MAX, filters)) == len(spots_for(SIX_MAX))


def test_a_filter_keeps_only_the_seat_asked_for():
    filters = TrainerFilter(hero="CO")

    spots = filtered_spots(SIX_MAX, filters)

    assert spots
    assert {spot.hero for spot in spots} == {"CO"}


def test_a_filter_keeps_only_the_line_asked_for():
    filters = TrainerFilter(family="vs open")

    spots = filtered_spots(SIX_MAX, filters)

    assert spots
    assert {family_of(spot.line, spot.hero) for spot in spots} == {"vs open"}


def test_a_filter_can_keep_only_the_spots_against_one_opponent():
    filters = TrainerFilter(villain="UTG")

    assert {villain_of(spot.line) for spot in filtered_spots(SIX_MAX, filters)} == {"UTG"}


def test_a_filter_can_keep_one_exact_line():
    filters = TrainerFilter(exact_line=(("UTG", "Raise"),))

    assert [spot.hero for spot in filtered_spots(SIX_MAX, filters)] == ["MP", "CO", "BU", "SB", "BB"]


def test_a_combination_that_matches_nothing_is_empty_rather_than_an_error():
    """UTG opens: it never faces an open of its own, so that combination has no spot."""
    filters = TrainerFilter(hero="UTG", family="vs open")

    assert filtered_spots(SIX_MAX, filters) == []
    assert filters.active() is True


def test_the_filter_says_what_it_is_in_words():
    filters = TrainerFilter(hero="BB", villain="BU", family="vs open", hand_class="double-suited", mixed_only=True)

    described = filters.describe()

    assert "hero BB" in described
    assert "against BU" in described
    assert "vs open spots" in described
    assert "double-suited hands" in described
    assert "mixed strategies" in described


def test_a_hand_is_allowed_by_its_class():
    allowed = TrainerFilter(hand_class="double-suited")
    refused = TrainerFilter(hand_class="rainbow")

    assert allowed.allows_hand("AhKs4h3s")
    assert refused.allows_hand("AhKs4h3s") is False
    assert TrainerFilter().allows_hand("AhKs4h3s"), "no class asked for, nothing refused"


def test_native_plo4_feature_filter_requires_the_named_taxonomy(monkeypatch):
    calls = []

    def matches(cards, criterion):
        calls.append((cards, criterion))
        return criterion == "suit:double"

    monkeypatch.setattr(trainer_filters, "matches_plo4_filter", matches)
    filters = TrainerFilter(native_feature="suit:double", game="PLO")

    assert filters.allows_hand("AsAhKsKh") is True
    assert calls == [(("As", "Ah", "Ks", "Kh"), "suit:double")]
    assert "double suited" in filters.describe()
    assert TrainerFilter(native_feature="suit:double", game="PLO5").allows_hand("AsAhKsKh") is False


def test_unavailable_native_engine_leaves_a_feature_filtered_hand_unasked(monkeypatch):
    def unavailable(_cards, _criterion):
        raise RuntimeError("poker-eval hand features are unavailable")

    monkeypatch.setattr(trainer_filters, "matches_plo4_filter", unavailable)

    assert TrainerFilter(native_feature="paired:none", game="PLO").allows_hand("AsAhKsKh") is False


def test_a_mixed_node_is_one_the_solver_really_plays_two_ways():
    filters = TrainerFilter(mixed_only=True)

    assert filters.allows_strategy(answer(("Call", 0.65), ("Raise100", 0.35))) is True
    assert filters.allows_strategy(answer(("Call", 0.98), ("Raise100", 0.02))) is False
    assert filters.allows_strategy(answer(("Call", 1.0))) is False


def test_the_frequency_floor_skips_hands_the_solver_is_indifferent_about():
    filters = TrainerFilter(min_frequency=0.60)

    assert filters.allows_strategy(answer(("Call", 0.65), ("Raise100", 0.35))) is True
    assert filters.allows_strategy(answer(("Call", 0.40), ("Raise100", 0.35), ("Fold", 0.25))) is False
    assert filters.allows_strategy(answer()) is False, "a node with nothing in it is not a question"


def test_the_mixedness_threshold_is_the_filters_own():
    strict = TrainerFilter(mixed_only=True, threshold=0.30)

    assert strict.allows_strategy(answer(("Call", 0.65), ("Raise100", 0.35))) is True
    assert strict.allows_strategy(answer(("Call", 0.75), ("Raise100", 0.25))) is False


def test_the_options_offered_follow_the_table_and_the_game():
    options = FilterOptions.of(["SB", "BB"], "NL")

    assert options.seats == ("SB", "BB")
    assert options.families == ("unopened", "bb option", "vs open", "vs 3bet"), "in the vocabulary's order"
    assert "suited" in options.classes
    assert "double-suited" not in options.classes


@pytest.mark.parametrize("seats", [("SB", "BB"), SIX_MAX])
def test_every_family_offered_can_be_matched(seats):
    """A family no catalogue spot has would offer an empty session and nothing else.

    ``vs 4bet`` and ``squeeze`` are real families -- :func:`family_of` reads them off the
    shape of a line the Explorer can reach -- and the catalogue builds neither, so they
    were offered in every menu and could never match.
    """
    options = FilterOptions.of(list(seats), "PLO")

    assert set(options.families) == set(spot_families(list(seats)).values())
    assert "squeeze" not in options.families
    assert "vs 4bet" not in options.families


def test_a_spot_is_matched_by_the_filter_the_trainer_would_apply():
    spot = Spot("BB vs SB open", "BB", [("SB", "Raise")])

    assert TrainerFilter(hero="BB", family="vs open").allows_spot(spot)
    assert TrainerFilter(hero="SB").allows_spot(spot) is False
    assert TrainerFilter(villain="SB").allows_spot(spot)
    assert TrainerFilter(family="unopened").allows_spot(spot) is False
