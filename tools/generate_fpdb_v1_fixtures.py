"""Regenerate the pinned FPDB v1 document used by the offline consumer tests.

Check out the producer at the pinned revision before running this tool:

    git -C ../fpdb-3 checkout 65845ecb697d0a90d6ff25aeb0be84490436fdf8
    python tools/generate_fpdb_v1_fixtures.py --fpdb-checkout ../fpdb-3

The checked-in JSON is the only input required by the test suite. This script uses
anonymized in-memory hands and the producer's public review API.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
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


@dataclass
class FixtureHand:
    hand_id: str
    players: int
    hero: str
    preflop: list[tuple[Any, ...]]
    stacks: dict[str, str] = field(default_factory=dict)
    selected_decision: int | None = None
    game: str = "omahahi"
    cards: list[str] | None = None
    small_blind: str = "0.5"


def _action(
    seat: str,
    kind: str,
    *,
    amount: str = "0",
    to: str | None = None,
    all_in: bool = False,
) -> tuple[Any, ...]:
    if kind == "raises":
        return (seat, kind, Decimal(amount), Decimal(to or amount), Decimal(0), all_in)
    if kind in ("calls", "bets"):
        return (seat, kind, Decimal(amount), all_in)
    return (seat, kind)


def _hand(spec: FixtureHand) -> Any:
    names = [f"P{seat}" for seat in range(1, spec.players + 1)]
    hand = SimpleNamespace(
        gametype={"category": spec.game, "limitType": "pl", "type": "ring", "currency": "USD"},
        hero=spec.hero,
        sb=spec.small_blind,
        bb="1",
        sitout=set(),
        players=[[seat, name, spec.stacks.get(name, "100"), None, None] for seat, name in enumerate(names, 1)],
        buttonpos=spec.players if spec.players > 2 else 1,
        actions={
            "BLINDSANTES": [
                ("P1", "small blind", Decimal(spec.small_blind), False),
                ("P2", "big blind", Decimal(1), False),
            ],
            "PREFLOP": spec.preflop,
        },
        handid=spec.hand_id,
        sitename="Synthetic",
        tablename="Review fixture",
        maxseats=spec.players,
        startTime=datetime(2026, 12, 19, tzinfo=timezone.utc),
        join_holecards=lambda player, asList=True: (
            list(spec.cards or ["Ah", "Ks", "4h", "3s"]) if player == spec.hero else []
        ),
    )
    if spec.selected_decision is not None:
        hand.selected_decision = spec.selected_decision
    return hand


def _opening_hands() -> list[Any]:
    return [
        _hand(
            FixtureHand(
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
            )
        ),
        _hand(FixtureHand("rfi-mistake", players=2, hero="P1", preflop=[_action("P1", "folds")], selected_decision=0)),
        _hand(
            FixtureHand(
                "limp-check",
                players=2,
                hero="P2",
                preflop=[_action("P1", "calls", amount="0.5"), _action("P2", "checks")],
                selected_decision=1,
            )
        ),
        _hand(
            FixtureHand(
                "rfi-folded-to",
                players=2,
                hero="P1",
                preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "folds")],
                selected_decision=0,
            )
        ),
    ]


def _blind_ratio_and_called_hands() -> list[Any]:
    return [
        _hand(
            FixtureHand(
                "nonstandard-blind-ratio",
                players=2,
                hero="P1",
                preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "folds")],
                selected_decision=0,
                small_blind="0.4",
            )
        ),
        _hand(
            FixtureHand(
                "rfi-called",
                players=2,
                hero="P1",
                preflop=[_action("P1", "raises", amount="2", to="3"), _action("P2", "calls", amount="2")],
                selected_decision=0,
            )
        ),
    ]


def _short_call_and_iso_hands() -> list[Any]:
    return [
        _hand(
            FixtureHand(
                "short-all-in-call",
                players=2,
                hero="P1",
                stacks={"P2": "2"},
                preflop=[
                    _action("P1", "raises", amount="2", to="3"),
                    _action("P2", "calls", amount="1", all_in=True),
                ],
                selected_decision=0,
            )
        ),
        _hand(
            FixtureHand(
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
            )
        ),
    ]


def _later_decision_hands() -> list[Any]:
    return [
        _hand(
            FixtureHand(
                "selected-second-hero-turn",
                players=2,
                hero="P1",
                preflop=[
                    _action("P1", "raises", amount="2", to="3"),
                    _action("P2", "raises", amount="8", to="9"),
                    _action("P1", "calls", amount="6"),
                ],
                selected_decision=2,
            )
        ),
        _hand(
            FixtureHand(
                "all-in-raise",
                players=2,
                hero="P1",
                preflop=[_action("P1", "raises", amount="99.5", to="100", all_in=True), _action("P2", "folds")],
                selected_decision=0,
            )
        ),
    ]


def _unsupported_hands() -> list[Any]:
    preflop = [_action("P1", "raises", amount="2", to="3"), _action("P2", "folds")]
    return [
        _hand(FixtureHand("unsupported-game", players=2, hero="P1", preflop=preflop, game="omaha6")),
        _hand(
            FixtureHand(
                "unknown-cards",
                players=2,
                hero="P1",
                preflop=preflop,
                cards=["Ah", "Kd", "Xx", "Js"],
            )
        ),
    ]


def _hands() -> list[Any]:
    return (
        _opening_hands()
        + _blind_ratio_and_called_hands()
        + _short_call_and_iso_hands()
        + _later_decision_hands()
        + _unsupported_hands()
    )


def _render_document() -> tuple[bytes, dict[str, Any]]:
    from fpdb_3_legacy.hand_review_payload import (  # type: ignore[import-not-found]
        HandReviewError,
        build_hand_review,
        review_document,
    )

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
    return rendered, {entry["hand"].rsplit("#", 1)[-1]: entry["code"] for entry in skipped}


def _manifest(digest: str, skipped: dict[str, str]) -> bytes:
    expected_skipped = {"unsupported-game": "unsupported_game", "unknown-cards": "hero_cards"}
    if skipped != expected_skipped:
        raise SystemExit(f"producer refusals changed: {skipped!r}")
    manifest = {
        "producer": "jejellyroll-fr/fpdb-3",
        "producer_revision": SOURCE_REVISION,
        "generator": "tools/generate_fpdb_v1_fixtures.py",
        "schema": "fpdb-3/preflop-hand-review",
        "version": 1,
        "generated_at": GENERATED_AT,
        "fixture": OUTPUT.name,
        "sha256": digest,
        "expected": {
            "hands": 10,
            "skipped": expected_skipped,
            "selected_decision": {
                "rfi-after-folds": 3,
                "limp-check": 1,
                "nonstandard-blind-ratio": 0,
                "selected-second-hero-turn": 2,
            },
        },
    }
    return (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _check_outputs(fixture: bytes, manifest: bytes) -> None:
    if not OUTPUT.exists() or OUTPUT.read_bytes().replace(b"\r\n", b"\n") != fixture:
        raise SystemExit("golden.json differs from producer output")
    if not MANIFEST.exists() or MANIFEST.read_bytes().replace(b"\r\n", b"\n") != manifest:
        raise SystemExit("manifest.json differs from producer output")


def _validate_producer_revision(checkout: Path) -> None:
    git_metadata = checkout / ".git"
    if git_metadata.is_file():
        pointer = git_metadata.read_text(encoding="utf-8").strip()
        if not pointer.startswith("gitdir:"):
            raise SystemExit(f"invalid Git metadata in {git_metadata}")
        git_metadata = (checkout / pointer.removeprefix("gitdir:").strip()).resolve()
    head = (git_metadata / "HEAD").read_text(encoding="ascii").strip()
    if head.startswith("ref:"):
        reference = head.removeprefix("ref:").strip()
        ref_file = git_metadata / reference
        if ref_file.exists():
            head = ref_file.read_text(encoding="ascii").strip()
        else:
            head = _packed_ref(git_metadata / "packed-refs", reference)
    if head != SOURCE_REVISION:
        raise SystemExit(f"FPDB checkout is at {head}; expected producer revision {SOURCE_REVISION}")


def _packed_ref(packed_refs: Path, reference: str) -> str:
    if packed_refs.exists():
        for line in packed_refs.read_text(encoding="ascii").splitlines():
            revision, separator, name = line.partition(" ")
            if separator and name == reference:
                return revision
    raise SystemExit(f"could not resolve FPDB Git reference {reference}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fpdb-checkout", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="fail if the pinned output differs")
    args = parser.parse_args()
    checkout = args.fpdb_checkout.resolve()
    _validate_producer_revision(checkout)
    sys.path.insert(0, str(checkout))
    fixture, skipped = _render_document()
    digest = hashlib.sha256(fixture).hexdigest()
    manifest = _manifest(digest, skipped)
    if args.check:
        _check_outputs(fixture, manifest)
        print(f"FPDB v1 fixture matches {SOURCE_REVISION} ({digest})")
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(fixture)
    MANIFEST.write_bytes(manifest)
    print(f"wrote {OUTPUT.relative_to(ROOT)} ({digest})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
