"""Reading a ``.rng`` values line.

The EV is optional: MonkerSolver omits it for a hand the board makes impossible and
writes the frequency alone. Measured on a preflop export with a board applied, 944 of
16432 entries of one file carried no EV.
"""

import math

from preflop_advisor.rng_format import parse_values


def test_a_frequency_and_an_ev_read_as_both():
    assert parse_values("0.5;12.3") == (0.5, 12.3)
    assert parse_values("1.0;-2000.0") == (1.0, -2000.0)


def test_a_missing_ev_is_none_rather_than_zero():
    """Both shapes Monker writes. Zero would claim an expectation it never gave."""
    assert parse_values("0.5") == (0.5, None)
    assert parse_values("0.5;") == (0.5, None)


def test_surrounding_space_is_tolerated():
    assert parse_values("  0.5 ; 12.3  ") == (0.5, 12.3)
    assert parse_values(" 0.5 ") == (0.5, None)


def test_a_line_that_is_not_values_reads_as_none():
    """Which is what tells a hand line from a values line while pairing a file."""
    for line in ("", "AAAA", "(2A)AA", "2(35)8", "AAA2"):
        assert parse_values(line) is None


def test_an_unreadable_ev_rejects_the_whole_line():
    """Half a reading is worse than none: it would pair the frequency with nothing."""
    assert parse_values("0.5;oops") is None


def test_non_finite_frequencies_and_evs_are_rejected():
    for line in ("nan;12", "inf;12", "0.5;nan", "0.5;-inf"):
        assert parse_values(line, reject_non_finite=True) is None
    # The low-level parser preserves a non-finite frequency by default so the
    # scoring layer can reject it with a specific distribution diagnostic.
    raw_frequency = parse_values("nan;12")
    assert raw_frequency is not None and math.isnan(raw_frequency[0])
    parsed = parse_values("0.5;nan")
    assert parsed is not None and parsed[1] is not None and math.isnan(parsed[1])
