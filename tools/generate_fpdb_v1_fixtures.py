"""Regenerate the pinned FPDB v1 documents used by the offline consumer tests.

Run with a checkout of the producer at the pinned revision:

    python tools/generate_fpdb_v1_fixtures.py --fpdb-checkout ../fpdb-3

The checked-in JSON is the only input required by the test suite. This script deliberately
uses anonymized in-memory hands and the producer's public review API; it never imports FPDB
from the consumer tests or adds a runtime dependency.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "tests" / "fixtures" / "fpdb-v1" / "golden.json"
MANIFEST = ROOT / "tests" / "fixtures" / "fpdb-v1" / "manifest.json"
SOURCE_REVISION = "65845ecb697d0a90d6ff25aeb0be84490436fdf8"
GENERATED_AT = "2026-12-19T00:00:00+00:00"


def _action(seat: str, kind: str, *, amount: str = "0", to: str | None = None, all_in: bool = False) -> tuple:
    if kind == "raises":
        return (seat, kind, Decimal(amount), Decimal(to or amount), Decimal(0), all_in)
    if kind in ("calls", "bets"):
        return (seat, kind, Decimal(amount), all_in)
    return (seat, kind)


def _hand(
    hand_id: str,
    *,
    players: int,
    hero: str,
    preflop: list[tuple],
    stacks: dict[str, str] | None = None,
    selected_decision: int | None = None,
    game: str = "omahahi",
    cards: list[str] | None = None,
    small_blind: str = "0.5",
) -> Any:
    names = [f"P{seat}" for seat in range(1, players + 1)]
    stack_by_name = stacks or {}
    hand = SimpleNamespace(
        gametype={"category": game, "limitType": "pl", "type": "ring", "currency": "USD"},
        hero=hero,
        sb=small_blind,
        bb="1",
        sitout=set(),
        players=[[seat, name, stack_by_name.get(name, "100"), None, None] for seat, name in enumerate(names, 1)],
        buttonpos=players if players > 2 else 1,
        actions={
            "BLINDSANTES": [
                ("P1", "small blind", Decimal(small_blind), False),
                ("P2", "big blind", Decimal(1), False),
            ],
            "PREFLOP": preflop,
        },
        handid=hand_id,
        sitename="Synthetic",
        tablename="Review fixture",
        maxseats=players,
        startTime=datetime(2026, 12, 19, tzinfo=timezone.utc),
        join_holecards=lambda player, asList=True: list(cards or ["Ah", "Ks", "4h", "3s"]) if player == hero else [],
    )
    if selected_decision is not None:
        hand.selected_decision = selected_decision
    return hand


def _hands() -> list[Any]:
    return [
        _hand(
            "rfi-after-folds",
            players=6,
            hero="P6",
            preflop=[
                _action("P3", "folds"),
                _action("P4", "folds"),
                _action("P5", "folds"),
                _action("P6", "raises", amount="2", to="3"),
                _action("P1", "folds"),
                _action("P2", "folds"),
            ],
            selected_decision=3,
        ),
        _hand(
            "rfi-mistake",
            players=2,
            hero="P1",
            preflop=[_action("P1", "folds")],
            selected_decision=0,
        ),
        _hand(
            "limp-check",
            players=2,
            hero="P2",
            preflop=[_action("P1", "calls", amount="0.5"), _action("P2", "checks")],
            selected_decision=1,
        ),
        _hand(
            "rfi-folded-to",
            players=2,
            hero="P1",
            preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "folds")],
            selected_decision=0,
        ),
        _hand(
            "nonstandard-blind-ratio",
            players=2,
            hero="P1",
            preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "folds")],
            selected_decision=0,
            small_blind="0.4",
        ),
        _hand(
            "rfi-called",
            players=2,
            hero="P1",
            preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "calls", amount="2")],
            selected_decision=0,
        ),
        _hand(
            "short-all-in-call",
            players=2,
            hero="P1",
            stacks={"P2": "2"},
            preflop=[
                _action("P1", "raises", amount="2", to="3"),
                _action("P2", "calls", amount="1", all_in=True),
            ],
            selected_decision=0,
        ),
        _hand(
            "iso-after-limp",
            players=6,
            hero="P5",
            preflop=[
                _action("P3", "calls", amount="1"),
                _action("P4", "raises", amount="3", to="4"),
                _action("P5", "calls", amount="4"),
                _action("P6", "folds"),
                _action("P1", "folds"),
                _action("P2", "folds"),
            ],
            selected_decision=2,
        ),
        _hand(
            "selected-second-hero-turn",
            players=2,
            hero="P1",
            preflop=[
                _action("P1", "raises", amount="2", to="3"),
                _action("P2", "raises", amount="8", to="9"),
                _action("P1", "calls", amount="6"),
            ],
            selected_decision=2,
        ),
        _hand(
            "all-in-raise",
            players=2,
            hero="P1",
            preflop=[
                _action("P1", "raises", amount="99.5", to="100", all_in=True),
                _action("P2", "folds"),
            ],
            selected_decision=0,
        ),
        _hand(
            "unsupported-game",
            players=2,
            hero="P1",
            preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "folds")],
            game="omaha6",
        ),
        _hand(
            "unknown-cards",
            players=2,
            hero="P1",
            preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "folds")],
            cards=["Ah", "Kd", "Xx", "Js"],
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fpdb-checkout", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="fail if the pinned output differs")
    args = parser.parse_args()
    checkout = args.fpdb_checkout.resolve()
    revision = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    if revision != SOURCE_REVISION:
        raise SystemExit(f"FPDB checkout is {revision}; expected pinned producer revision {SOURCE_REVISION}")
    sys.path.insert(0, str(checkout))
    from fpdb_3_legacy.hand_review_payload import HandReviewError, build_hand_review, review_document

    reviews = []
    skipped = []
    for hand in _hands():
        try:
            reviews.append(build_hand_review(hand, selected_decision=getattr(hand, "selected_decision", None)))
        except HandReviewError as error:
            skipped.append(
                {
                    "hand": f"{getattr(hand, 'sitename', '')}#{getattr(hand, 'handid', '')}",
                    "code": error.code,
                    "message": str(error),
                }
            )
    document = review_document(reviews, generated_at=GENERATED_AT, skipped=skipped)
    rendered = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    digest = hashlib.sha256(rendered).hexdigest()
    manifest = {
        "producer": "jejellyroll-fr/fpdb-3",
        "producer_revision": revision,
        "generator": "tools/generate_fpdb_v1_fixtures.py",
        "schema": "fpdb-3/preflop-hand-review",
        "version": 1,
        "generated_at": GENERATED_AT,
        "fixture": OUTPUT.name,
        "sha256": digest,
        "expected": {
            "hands": 10,
            "skipped": {
                "unsupported-game": "unsupported_game",
                "unknown-cards": "hero_cards",
            },
            "selected_decision": {
                "rfi-after-folds": 3,
                "limp-check": 1,
                "nonstandard-blind-ratio": 0,
                "selected-second-hero-turn": 2,
            },
        },
    }
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_bytes() != rendered:
            raise SystemExit("golden.json differs from producer output")
        if not MANIFEST.exists() or MANIFEST.read_bytes() != manifest_bytes:
            raise SystemExit("manifest.json differs from producer output")
        print(f"FPDB v1 fixture matches {revision} ({digest})")
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(rendered)
    MANIFEST.write_bytes(manifest_bytes)
    print(f"wrote {OUTPUT.relative_to(ROOT)} ({digest})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
