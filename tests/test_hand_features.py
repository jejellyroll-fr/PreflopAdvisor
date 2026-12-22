"""The optional poker-eval adapter remains inert unless its checked API is present."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from preflop_advisor import hand_features
from preflop_advisor.hand_features import (
    HAND_FEATURES_TAXONOMY,
    PLO4_FILTERS,
    hand_features_status,
    matches_plo4_filter,
    plo4_hand_features_batch,
)

FEATURES = {
    "paired_ranks": 2,
    "trips_ranks": 0,
    "broadway_count": 4,
    "rank_gaps": 0,
    "suit_shape": [2, 2, 0, 0],
    "suited_groups": 2,
    "connectivity": 3,
    "connectivity_name": "rundown",
}


class FakePokerEval:
    def __init__(self, version=1, rows=None):
        self.version = version
        self.rows = [FEATURES] if rows is None else rows
        self.call = None

    def hand_features_version(self):
        return self.version

    def hand_features_batch(self, board, hands):
        self.call = board, hands
        return self.rows


@pytest.fixture(autouse=True)
def clear_feature_caches():
    hand_features.clear_hand_feature_cache()
    yield
    hand_features.clear_hand_feature_cache()


def install_engine(monkeypatch, evaluator):
    # The adapter is unavailable on Python 3.10, but its API contract can still be
    # tested there by controlling only the module's interpreter-version view.
    monkeypatch.setattr(hand_features, "sys", SimpleNamespace(version_info=(3, 11)))
    monkeypatch.setitem(sys.modules, "pokereval", SimpleNamespace(PokerEval=lambda: evaluator))


def test_concrete_plo4_hands_use_empty_board_batch_and_keep_taxonomy_separate(monkeypatch):
    evaluator = FakePokerEval()
    install_engine(monkeypatch, evaluator)

    result = plo4_hand_features_batch([("As", "Ah", "Ks", "Kh")])

    assert evaluator.call == ([], [["As", "Ah", "Ks", "Kh"]])
    assert result[0].paired_ranks == 2
    assert result[0].broadway_count == 4
    assert result[0].suit_shape == (2, 2, 0, 0)
    assert result[0].connectivity_name == "rundown"
    assert result[0].taxonomy == HAND_FEATURES_TAXONOMY


def test_native_filters_use_the_versioned_paired_rank_and_suit_shape_fields(monkeypatch):
    evaluator = FakePokerEval()
    install_engine(monkeypatch, evaluator)
    cards = ("As", "Ah", "Ks", "Kh")

    assert matches_plo4_filter(cards, "paired:multiple") is True
    assert matches_plo4_filter(cards, "suit:double") is True
    assert matches_plo4_filter(cards, "suit:rainbow") is False
    assert {value for value, _ in PLO4_FILTERS} >= {"paired:none", "suit:double", "trips:yes"}


def test_native_filter_refuses_an_abstract_range_key(monkeypatch):
    evaluator = FakePokerEval()
    install_engine(monkeypatch, evaluator)

    with pytest.raises(ValueError, match="concrete"):
        matches_plo4_filter(("AKs", "Ah", "Ks", "Kh"), "suit:double")

    assert evaluator.call is None


def test_missing_optional_engine_has_an_explicit_status(monkeypatch):
    monkeypatch.setattr(hand_features, "sys", SimpleNamespace(version_info=(3, 11)))
    monkeypatch.delitem(sys.modules, "pokereval", raising=False)
    original_import = __import__("preflop_advisor.hand_features", fromlist=["importlib"]).importlib.import_module

    def missing(name):
        if name == "pokereval":
            raise ImportError("not installed")
        return original_import(name)

    monkeypatch.setattr("preflop_advisor.hand_features.importlib.import_module", missing)

    status = hand_features_status()

    assert status.available is False
    assert status.state == "unavailable"
    assert status.reason == "not installed"


def test_python_310_reports_unsupported_without_loading_engine(monkeypatch):
    monkeypatch.setattr(hand_features, "sys", SimpleNamespace(version_info=(3, 10)))

    status = hand_features_status()

    assert status.available is False
    assert status.state == "unsupported-python"
    assert status.reason == "poker-eval requires Python 3.11 or newer"


def test_wrong_native_api_version_is_not_used(monkeypatch):
    install_engine(monkeypatch, FakePokerEval(version=2))

    status = hand_features_status()

    assert status.available is False
    assert status.state == "incompatible"
    assert status.api_version == 2
    with pytest.raises(RuntimeError, match="expected 1"):
        plo4_hand_features_batch([("As", "Ah", "Ks", "Kh")])


@pytest.mark.parametrize("cards", [("As", "Ah", "Ks"), ("As", "Ah", "Ks", "As"), ("AKs", "Ah", "Ks", "Kh")])
def test_abstract_incomplete_and_duplicate_hands_are_refused_before_call(monkeypatch, cards):
    evaluator = FakePokerEval()
    install_engine(monkeypatch, evaluator)

    with pytest.raises(ValueError):
        plo4_hand_features_batch([cards])

    assert evaluator.call is None


def test_batch_row_count_mismatch_is_refused(monkeypatch):
    install_engine(monkeypatch, FakePokerEval(rows=[]))

    with pytest.raises(RuntimeError, match="different number of rows"):
        plo4_hand_features_batch([("As", "Ah", "Ks", "Kh")])
