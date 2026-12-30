"""Opt-in, local frequency references for verified FPDB opportunity exports."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .hand_review import NodeMatcher, ReviewedDecision
from .scoring import distribution_issue
from .simulation_catalog import EXACT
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
    pinned, legal = _reference_context(entry, matcher)
    comparison = _compatibility(entry)
    reason = _exclusion_reason(comparison, pinned, entry, legal)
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
    }


def _reference_context(
    entry: ReviewedDecision, matcher: NodeMatcher
) -> tuple[PinnedGeneration | None, tuple[str, ...]]:
    match = entry.match
    candidate = next((item for item in matcher.candidates if item.name == match.simulation), None)
    provider = candidate.provider if candidate else None
    generation = getattr(provider, "generation", None)
    pinned = generation if isinstance(generation, PinnedGeneration) else None
    legal = tuple(provider.legal_actions(match.node)) if provider and match.node else ()
    return pinned, legal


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
