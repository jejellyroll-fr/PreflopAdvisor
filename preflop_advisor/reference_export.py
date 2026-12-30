"""Opt-in, local frequency references for verified FPDB opportunity exports."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .hand_review import NodeMatcher, ReviewedDecision
from .scoring import distribution_issue
from .simulation_catalog import EXACT, Rake, _provider_action_kind, raise_to_bb
from .strategy import StrategyProvider
from .strategy_generation import PinnedGeneration


def _digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def row_reference(manifest_digest: str, hand_id: int | str, action_index: int) -> str:
    """Match the identity used by FPDB's observed_from_export."""
    return _digest({"manifest": manifest_digest, "hand": hand_id, "action": action_index})


def generations_of(matcher: NodeMatcher) -> tuple[PinnedGeneration, ...]:
    return tuple(
        generation
        for candidate in matcher.candidates
        if isinstance(generation := getattr(candidate.provider, "generation", None), PinnedGeneration)
    )


@dataclass(frozen=True)
class ReferenceSnapshot:
    """A response captured with the review, retaining its publication handles."""

    manifest_digest: str
    rows: tuple[dict[str, Any], ...]
    generations: tuple[PinnedGeneration, ...]

    def check_available(self) -> None:
        for generation in self.generations:
            generation.check_available()

    def document(self) -> dict[str, Any]:
        rows = self.rows
        return {
            "schema": "preflopadvisor.fpdb-frequency-reference",
            "schema_version": 2,
            "source_manifest_digest": self.manifest_digest,
            "weighting": "one-per-exact-frequency-eligible-observed-decision",
            "counts": {
                "submitted": len(rows),
                "exact": sum(row["compatibility"] == "exact" for row in rows),
                "approximate": sum(row["compatibility"] == "approximate" for row in rows),
                "unmatched": sum(row["compatibility"] == "unmatched" for row in rows),
                "frequency_eligible": sum(row["frequency_eligible"] for row in rows),
                "ev_eligible": sum(row["ev_eligible"] for row in rows),
            },
            "rows": rows,
        }


def reference_snapshot(
    manifest: Mapping[str, Any],
    reviewed: Sequence[ReviewedDecision],
    matcher: NodeMatcher,
    *,
    source_hand_ids: Mapping[tuple[str, int], int | str] | None = None,
) -> ReferenceSnapshot:
    generations = generations_of(matcher)
    digest = manifest.get("content_hash")
    if not isinstance(digest, str) or not digest:
        raise ValueError("FPDB source manifest content_hash is required")
    rows = tuple(_reference_row(entry, matcher, digest, source_hand_ids) for entry in reviewed)
    snapshot = ReferenceSnapshot(digest, rows, generations)
    snapshot.check_available()
    return snapshot


def _compatibility(entry: ReviewedDecision) -> str:
    match = entry.match
    if match.status == EXACT and match.comparison is not None and match.comparison.status == EXACT:
        return "exact"
    return "approximate" if match.matched else "unmatched"


def _exclusion_reason(comparison: str, generation: object, entry: ReviewedDecision, legal: tuple[str, ...]) -> str:
    if comparison != "exact":
        return "not_exact"
    if not isinstance(generation, PinnedGeneration):
        return "generation_unverified"
    if not legal:
        return "legal_actions_unavailable"
    issue = distribution_issue(entry.mix, legal)
    if issue:
        return issue
    if entry.match.taken_action not in legal:
        return "chosen_action_unavailable"
    return ""


def _reference_row(
    entry: ReviewedDecision,
    matcher: NodeMatcher,
    digest: str,
    source_hand_ids: Mapping[tuple[str, int], int | str] | None,
) -> dict[str, Any]:
    match = entry.match
    pinned, legal, provider = _reference_context(entry, matcher)
    comparison = _compatibility(entry)
    reason = _exclusion_reason(comparison, pinned, entry, legal)
    rake = _verified_rake(entry, matcher) if not reason else None
    if not reason and rake is None:
        reason = "rake_unverified"
    descriptors = _action_descriptors(entry, provider) if not reason else []
    if descriptors is None:
        reason = "action_sizing_unavailable"
    eligible = not reason
    actions = _reference_actions(entry) if eligible else []
    identity = (entry.decision.hand.hand_id, entry.decision.index)
    hand_id = source_hand_ids[identity] if source_hand_ids is not None else identity[0]
    return {
        "row_reference": row_reference(digest, hand_id, identity[1]),
        "action_index": entry.decision.index,
        "generation": pinned.identity if pinned else None,
        "context_id": pinned.context_id if pinned else None,
        "compatibility": comparison,
        "frequency_eligible": eligible,
        "ev_eligible": eligible and entry.ev_loss_bb is not None,
        "exclusion_reason": reason or None,
        "chosen_action": match.taken_action if eligible else None,
        "actions": actions,
        "action_descriptors": descriptors if eligible else [],
        "source_context": _source_context(entry, provider, rake) if eligible else None,
    }


def _verified_rake(entry: ReviewedDecision, matcher: NodeMatcher) -> Rake | None:
    """Require a known, matching rake before exporting a frequency as exact."""
    catalog_entry = matcher.catalog.entry(entry.match.simulation)
    if catalog_entry is None:
        return None
    hand = entry.decision.hand
    source = catalog_entry.meta.rake.resolved(matcher.catalog.profiles)
    observed = Rake(hand.rake_percent, hand.rake_cap, hand.rake_cap_unit, hand.rake_profile).resolved(
        matcher.catalog.profiles
    )
    if source.percent is None or observed.percent is None or source.cap is None or observed.cap is None:
        return None
    values = (source.percent, observed.percent, source.cap, observed.cap)
    if not all(math.isfinite(value) and value >= 0 for value in values):
        return None
    if not source.cap_unit or source.cap_unit.casefold() != observed.cap_unit.casefold():
        return None
    if abs(source.percent - observed.percent) > 1e-9 or abs(source.cap - observed.cap) > 1e-9:
        return None
    return source


def _source_context(entry: ReviewedDecision, provider: StrategyProvider | None, rake: Rake | None) -> dict[str, Any]:
    node = entry.match.node
    if provider is None or node is None or rake is None:
        raise ValueError("verified reference context is unavailable")
    meta = provider.metadata()
    return {
        "game": meta.game,
        "seats": list(meta.seats),
        "stack_bb": meta.stack_bb,
        "ante_bb": meta.ante_bb,
        "actor": node.hero,
        "prefix": [list(action) for action in node.path],
        "rake": {"percent": rake.percent, "cap": rake.cap, "cap_unit": rake.cap_unit, "profile": rake.profile},
    }


def _reference_context(
    entry: ReviewedDecision, matcher: NodeMatcher
) -> tuple[PinnedGeneration | None, tuple[str, ...], StrategyProvider | None]:
    match = entry.match
    candidate = next((item for item in matcher.candidates if item.name == match.simulation), None)
    provider = candidate.provider if candidate else None
    generation = getattr(provider, "generation", None)
    pinned = generation if isinstance(generation, PinnedGeneration) else None
    legal = tuple(provider.legal_actions(match.node)) if provider and match.node else ()
    return pinned, legal, provider


def _action_descriptors(entry: ReviewedDecision, provider: StrategyProvider | None) -> list[dict[str, Any]] | None:
    """Describe legal actions in big blinds for a consumer's independent comparison."""
    node = entry.match.node
    if provider is None or node is None:
        return None
    metadata, sizings = provider.metadata(), provider.sizings()
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, float | None]] = set()
    for action in provider.legal_actions(node):
        kind = _provider_action_kind(action, sizings)
        amount = None
        if kind == "Raise":
            amount = raise_to_bb(list(node.path), node.hero, action, metadata, sizings)
            if amount is None or not math.isfinite(amount) or amount <= 0:
                return None
        elif kind not in {"Fold", "Call", "Check"}:
            return None
        elif kind == "Call":
            to_call = entry.decision.taken.to_call_bb
            if to_call is None or not math.isfinite(to_call) or to_call < 0:
                return None
            if to_call == 0:
                kind = "Check"
        identity = (kind, amount)
        if identity in seen:
            return None
        seen.add(identity)
        result.append({"action": action, "kind": kind, "to_bb": amount})
    return result


def _reference_actions(entry: ReviewedDecision) -> list[dict[str, Any]]:
    return [{"action": result.action, "probability": result.frequency} for result in entry.mix]


def write_reference(snapshot: ReferenceSnapshot, path: str | Path, cancelled: Callable[[], bool] | None = None) -> None:
    """Publish the complete response atomically after checking pinned publications."""
    snapshot.check_available()
    destination = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=".frequency-reference-", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(snapshot.document(), output, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            output.write("\n")
        if cancelled is not None and cancelled():
            raise InterruptedError("frequency reference export cancelled")
        snapshot.check_available()
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)
