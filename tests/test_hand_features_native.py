"""Independent examples against the real, optional poker-eval build."""

from __future__ import annotations

import pytest

from preflop_advisor.hand_features import hand_features_status, plo4_hand_features_batch

pytestmark = pytest.mark.skipif(
    not hand_features_status().available,
    reason="install the poker-eval extra to run native hand-feature checks",
)


def test_native_batch_matches_independent_plo4_shape_examples() -> None:
    rows = plo4_hand_features_batch(
        [
            ("As", "Ah", "Kc", "Qd"),  # one pair, four broadways, rainbow
            ("As", "Ah", "Ks", "Kh"),  # two pairs and double suited
            ("As", "Ah", "Ad", "Kc"),  # trips
            ("As", "2h", "4d", "6c"),  # disconnected ranks
            ("As", "2h", "3d", "4c"),  # wheel wrap
        ]
    )

    assert [row.paired_ranks for row in rows] == [1, 2, 0, 0, 0]
    assert [row.trips_ranks for row in rows] == [0, 0, 1, 0, 0]
    assert [row.broadway_count for row in rows] == [4, 4, 4, 1, 1]
    assert [row.rank_gaps for row in rows] == [0, 0, 0, 2, 0]
    assert rows[0].suit_shape == (1, 1, 1, 1)
    assert rows[1].suit_shape == (2, 2, 0, 0)
    assert rows[1].suited_groups == 2
    assert rows[3].connectivity_name == "medium"
    assert rows[4].connectivity_name == "rundown"


def test_native_suit_permutations_preserve_rank_features() -> None:
    rows = plo4_hand_features_batch(
        [
            ("As", "Ah", "Ks", "Kh"),
            ("Ac", "Ad", "Kc", "Kd"),
        ]
    )

    assert rows[0] == rows[1]
