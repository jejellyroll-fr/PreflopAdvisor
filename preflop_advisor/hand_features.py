"""Optional, version-checked PLO4 structural features from poker-eval.

This adapter accepts concrete cards only. It never expands an abstract range key into
invented suits, and it keeps the native taxonomy separately named from ``hand_classes``.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

HAND_FEATURES_API_VERSION = 1
HAND_FEATURES_TAXONOMY = "poker-eval-hand-features/v1"
PLO4_FILTERS = (
    ("paired:none", "No paired ranks"),
    ("paired:one", "One paired rank"),
    ("paired:multiple", "Two or more paired ranks"),
    ("trips:yes", "Trips"),
    ("suit:rainbow", "Rainbow"),
    ("suit:single", "Single suited"),
    ("suit:double", "Double suited"),
    ("suit:triple", "Three cards of one suit"),
    ("suit:monotone", "Four cards of one suit"),
)
_RANKS = frozenset("23456789TJQKA")
_SUITS = frozenset("hdcs")


@dataclass(frozen=True)
class HandFeatureStatus:
    """Whether the optional engine exposes the API this adapter understands."""

    available: bool
    state: str
    reason: str = ""
    api_version: int | None = None


@dataclass(frozen=True)
class Plo4HandFeatures:
    """Named preflop structural features, preserving the engine's declared meaning."""

    paired_ranks: int
    trips_ranks: int
    broadway_count: int
    rank_gaps: int
    suit_shape: tuple[int, ...]
    suited_groups: int
    connectivity: int
    connectivity_name: str
    taxonomy: str = HAND_FEATURES_TAXONOMY


@lru_cache(maxsize=1)
def _engine() -> tuple[Any | None, HandFeatureStatus]:
    """Load only the optional module, and check its versioned batch API before use."""
    if sys.version_info < (3, 11):
        return None, HandFeatureStatus(False, "unsupported-python", "poker-eval requires Python 3.11 or newer")
    try:
        module = importlib.import_module("pokereval")
        evaluator_type = getattr(module, "PokerEval", None)
        evaluator = evaluator_type() if callable(evaluator_type) else None
    except (ImportError, OSError, RuntimeError) as error:
        return None, HandFeatureStatus(False, "unavailable", str(error))
    version = getattr(evaluator, "hand_features_version", None)
    batch = getattr(evaluator, "hand_features_batch", None)
    if not callable(version) or not callable(batch):
        return None, HandFeatureStatus(False, "incompatible", "native hand-features batch API is missing")
    try:
        actual = version()
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        return None, HandFeatureStatus(False, "incompatible", f"could not read native API version: {error}")
    if actual != HAND_FEATURES_API_VERSION:
        return None, HandFeatureStatus(
            False,
            "incompatible",
            f"native hand-features API version {actual!r}; expected {HAND_FEATURES_API_VERSION}",
            actual if isinstance(actual, int) else None,
        )
    return evaluator, HandFeatureStatus(True, "available", api_version=actual)


def hand_features_status() -> HandFeatureStatus:
    """Return the optional engine's state without making it a core dependency."""
    return _engine()[1]


def clear_hand_feature_cache() -> None:
    """Clear the optional engine and feature caches, mainly for test isolation."""
    _engine.cache_clear()
    _cached_features.cache_clear()


def matches_plo4_filter(cards: Sequence[str], criterion: str) -> bool:
    """Match one concrete PLO4 holding against a named, versioned structural filter."""
    features = _cached_features(HAND_FEATURES_TAXONOMY, tuple(cards))
    if criterion == "paired:none":
        return features.paired_ranks == 0
    if criterion == "paired:one":
        return features.paired_ranks == 1
    if criterion == "paired:multiple":
        return features.paired_ranks >= 2
    if criterion == "trips:yes":
        return features.trips_ranks > 0
    shape = tuple(sorted((count for count in features.suit_shape if count), reverse=True))
    shapes = {
        "suit:rainbow": (1, 1, 1, 1),
        "suit:single": (2, 1, 1),
        "suit:double": (2, 2),
        "suit:triple": (3, 1),
        "suit:monotone": (4,),
    }
    if criterion not in shapes:
        raise ValueError(f"unknown PLO4 hand-feature filter {criterion!r}")
    return shape == shapes[criterion]


@lru_cache(maxsize=16384)
def _cached_features(taxonomy: str, cards: tuple[str, ...]) -> Plo4HandFeatures:
    """Keep repeated UI filtering cheap without changing taxonomy semantics."""
    if taxonomy != HAND_FEATURES_TAXONOMY:
        raise ValueError(f"unsupported PLO4 hand-features taxonomy {taxonomy!r}")
    return plo4_hand_features_batch((cards,))[0]


def plo4_hand_features_batch(hands: Sequence[Sequence[str]]) -> tuple[Plo4HandFeatures, ...]:
    """Classify concrete PLO4 hands on an empty board, in the input order.

    Invalid or abstract hands are rejected before the native call. For an absent or
    incompatible optional engine, raise a clear runtime error; callers can use
    :func:`hand_features_status` to present that state without losing local categories.
    """
    concrete = tuple(_concrete_plo4_hand(hand) for hand in hands)
    evaluator, status = _engine()
    if evaluator is None:
        raise RuntimeError(f"poker-eval hand features are {status.state}: {status.reason}")
    try:
        raw_features = evaluator.hand_features_batch([], [list(hand) for hand in concrete])
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        raise ValueError(f"poker-eval could not classify the concrete PLO4 batch: {error}") from error
    if len(raw_features) != len(concrete):
        raise RuntimeError("poker-eval returned a different number of rows than the input batch")
    return tuple(_record(features) for features in raw_features)


def _concrete_plo4_hand(cards: Sequence[str]) -> tuple[str, str, str, str]:
    """Validate and normalize four real rank/suit cards; reject range abstractions."""
    if isinstance(cards, (str, bytes)) or len(cards) != 4:
        raise ValueError("a concrete PLO4 hand must contain exactly four cards")
    normalized: list[str] = []
    for card in cards:
        if not isinstance(card, str) or len(card) != 2:
            raise ValueError("a concrete card must be a rank and suit, such as As")
        rank, suit = card[0].upper(), card[1].lower()
        if rank not in _RANKS or suit not in _SUITS:
            raise ValueError(f"{card!r} is not a concrete card")
        normalized.append(rank + suit)
    if len(set(normalized)) != 4:
        raise ValueError("a concrete PLO4 hand cannot contain duplicate cards")
    return tuple(normalized)  # type: ignore[return-value]


def _record(features: Any) -> Plo4HandFeatures:
    """Select the documented, board-independent fields from one native result."""
    try:
        suit_shape = tuple(int(value) for value in features["suit_shape"])
        record = Plo4HandFeatures(
            paired_ranks=int(features["paired_ranks"]),
            trips_ranks=int(features["trips_ranks"]),
            broadway_count=int(features["broadway_count"]),
            rank_gaps=int(features["rank_gaps"]),
            suit_shape=suit_shape,
            suited_groups=int(features["suited_groups"]),
            connectivity=int(features["connectivity"]),
            connectivity_name=str(features["connectivity_name"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"native hand-features result is missing a required field: {error}") from error
    if len(record.suit_shape) != 4 or any(value < 0 for value in record.suit_shape):
        raise RuntimeError("native hand-features result has an invalid four-suit shape")
    if sum(record.suit_shape) != 4:
        raise RuntimeError("native hand-features result does not account for all four hole cards")
    return record
