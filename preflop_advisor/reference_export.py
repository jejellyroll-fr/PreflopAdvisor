"""Opt-in, local frequency references for verified FPDB opportunity exports."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from .file_identity import read_is_current, read_version
from .hand_review import NodeMatcher, ReviewedDecision, generations_of
from .monker_provider import MonkerRangeProvider
from .scoring import distribution_issue
from .simulation_catalog import EXACT, Rake, _provider_action_kind, raise_to_bb
from .strategy import StrategyProvider, publication_context_mismatch
from .strategy_generation import GenerationError, PinnedGeneration, require_output_outside_publications


def _digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def row_reference(manifest_digest: str, hand_id: int | str, action_index: int) -> str:
    """Match the identity used by FPDB's observed_from_export."""
    return _digest({"manifest": manifest_digest, "hand": hand_id, "action": action_index})


@dataclass(frozen=True)
class ReferenceSource:
    """Local bytes used to construct a reference, never included in the response."""

    path: Path
    size: int
    sha256: str

    def check_available(self, cancelled: Callable[[], bool] | None = None) -> None:
        try:
            size, digest, stable = _source_digest(self.path, self.size, cancelled)
        except InterruptedError:
            raise
        except OSError as error:
            raise ValueError("FPDB source unavailable. Reimport the opportunity export.") from error
        if not stable or size != self.size or digest != self.sha256:
            raise ValueError("FPDB source changed. Reimport the opportunity export.")


def _source_digest(path: Path, limit: int, cancelled: Callable[[], bool] | None) -> tuple[int, str, bool]:
    digest = hashlib.sha256()
    size = 0
    path_before = path.stat()
    version_before = read_version(path)
    with path.open("rb") as source:
        before_stat = os.fstat(source.fileno())
        while True:
            if cancelled is not None and cancelled():
                raise InterruptedError("frequency reference export cancelled")
            chunk = source.read(min(1024 * 1024, limit + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                break
            digest.update(chunk)
        after_stat = os.fstat(source.fileno())
    stable = size <= limit and read_is_current(
        path, path_before, before_stat, after_stat, digest.hexdigest(), cancelled, version_before=version_before
    )
    return size, digest.hexdigest(), stable


@dataclass(frozen=True)
class ReferenceSnapshot:
    """A response captured with the review, retaining its publication handles."""

    manifest_digest: str
    rows: tuple[dict[str, Any], ...]
    generations: tuple[PinnedGeneration, ...]
    action_files: tuple[tuple[PinnedGeneration, tuple[str, ...]], ...] = ()
    source_paths: tuple[Path, ...] = field(default=(), repr=False, compare=False)
    source_files: tuple[ReferenceSource, ...] = field(default=(), repr=False, compare=False)

    def check_available(self, cancelled: Callable[[], bool] | None = None) -> None:
        for source in self.source_files:
            source.check_available(cancelled)
        for generation in self.generations:
            generation.check_available()
        for generation, names in self.action_files:
            issue = generation.node_issue(list(names))
            if issue:
                raise GenerationError(f"Pinned strategy action file unavailable or changed: {issue}")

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
    source_paths: Sequence[Path] = (),
    source_files: Sequence[ReferenceSource] = (),
    cancelled: Callable[[], bool] | None = None,
) -> ReferenceSnapshot:
    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise InterruptedError("frequency reference construction cancelled")

    check_cancelled()
    generations = generations_of(matcher)
    digest = manifest.get("content_hash")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("A valid FPDB source manifest content_hash is required")
    rows = []
    references: set[str] = set()
    action_files: dict[tuple[str, tuple[str, ...]], PinnedGeneration] = {}
    for entry in reviewed:
        check_cancelled()
        row = _reference_row(entry, matcher, digest, source_hand_ids)
        reference = row["row_reference"]
        if reference in references:
            raise ValueError("Duplicate observed decision reference")
        references.add(reference)
        rows.append(row)
        if row["frequency_eligible"] and entry.match.node is not None:
            pinned, _, provider = _reference_context(entry, matcher)
            if pinned is not None and isinstance(provider, MonkerRangeProvider):
                names = provider.publication_action_files(entry.match.node)
                action_files[(pinned.identity, names)] = pinned
    check_cancelled()
    protected = tuple(dict.fromkeys(path for source in source_paths for path in (source.absolute(), source.resolve())))
    snapshot = ReferenceSnapshot(
        digest,
        tuple(rows),
        generations,
        action_files=tuple((generation, names) for (_, names), generation in action_files.items()),
        source_paths=protected,
        source_files=tuple(source_files),
    )
    snapshot.check_available(cancelled)
    check_cancelled()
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
    if not generation.source_complete:
        return "source_completion_unverified"
    if not generation.economic_eligible:
        return "source_context_unverified"
    if entry.generation_identity is None:
        return "review_generation_unverified"
    if entry.generation_identity != generation.identity:
        return "review_generation_mismatch"
    if not legal:
        return "legal_actions_unavailable"
    issue = distribution_issue(entry.mix, legal)
    if issue:
        return issue
    # FPDB's normalized comparison requires decimal probabilities to sum to one.
    # Check the values as serialized without changing the provider's frequencies.
    if sum((Fraction(str(result.frequency)) for result in entry.mix), Fraction()) != 1:
        return "frequency_precision_incompatible"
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
    reason, rake, descriptors = _reference_evidence(entry, matcher, comparison, pinned, legal, provider)
    eligible = not reason
    actions = _reference_actions(entry) if eligible else []
    identity = (entry.decision.hand.hand_id, entry.decision.index)
    if source_hand_ids is not None and identity not in source_hand_ids:
        raise ValueError("Observed decision is missing its source hand identity")
    hand_id = source_hand_ids[identity] if source_hand_ids is not None else identity[0]
    if (
        type(hand_id) not in (str, int)
        or (isinstance(hand_id, str) and not hand_id.strip())
        or type(identity[1]) is not int
        or identity[1] < 0
    ):
        raise ValueError("Invalid observed decision identity")
    return {
        "row_reference": row_reference(digest, hand_id, identity[1]),
        "action_index": entry.decision.index,
        "generation": entry.generation_identity,
        "context_id": pinned.context_id if pinned and pinned.identity == entry.generation_identity else None,
        "compatibility": comparison,
        "frequency_eligible": eligible,
        "ev_eligible": eligible and entry.ev_loss_bb is not None,
        "exclusion_reason": reason or None,
        "chosen_action": match.taken_action if eligible else None,
        "actions": actions,
        "action_descriptors": descriptors if eligible else [],
        "source_context": _source_context(entry, provider, rake) if eligible else None,
    }


def _reference_evidence(
    entry: ReviewedDecision,
    matcher: NodeMatcher,
    comparison: str,
    pinned: PinnedGeneration | None,
    legal: tuple[str, ...],
    provider: StrategyProvider | None,
) -> tuple[str, Rake | None, list[dict[str, Any]]]:
    reason = _exclusion_reason(comparison, pinned, entry, legal)
    if reason:
        return reason, None, []
    if not _publication_context_matches(pinned, provider):
        return "publication_context_mismatch", None, []
    rake = _verified_rake(entry, matcher, pinned)
    if rake is None:
        return "rake_unverified", None, []
    descriptors = _action_descriptors(entry, provider)
    if descriptors is None:
        return "action_sizing_unavailable", None, []
    return "", rake, descriptors


def _publication_context_matches(pinned: PinnedGeneration | None, provider: StrategyProvider | None) -> bool:
    return (
        pinned is not None
        and provider is not None
        and not publication_context_mismatch(pinned.declared_context, provider.metadata())
    )


def _verified_rake(entry: ReviewedDecision, matcher: NodeMatcher, pinned: PinnedGeneration | None) -> Rake | None:
    """Require agreement between the publication, catalog and observed rake."""
    publication_rake = _declared_rake(pinned)
    if publication_rake is None:
        return None
    catalog_entry = matcher.catalog.entry(entry.match.simulation)
    if catalog_entry is None:
        return None
    hand = entry.decision.hand
    source = catalog_entry.meta.rake.resolved(matcher.catalog.profiles)
    observed = Rake(hand.rake_percent, hand.rake_cap, hand.rake_cap_unit, hand.rake_profile).resolved(
        matcher.catalog.profiles
    )
    if not _matching_rakes(source, publication_rake) or not _matching_rakes(source, observed):
        return None
    return source


def _declared_rake(pinned: PinnedGeneration | None) -> Rake | None:
    declared = pinned.declared_context.get("rake") if pinned else None
    if not isinstance(declared, Mapping):
        return None
    percent, cap, unit = declared.get("percent"), declared.get("cap"), declared.get("cap_unit")
    if (
        not isinstance(percent, (int, float))
        or isinstance(percent, bool)
        or not isinstance(cap, (int, float))
        or isinstance(cap, bool)
        or not isinstance(unit, str)
    ):
        return None
    if not unit.strip():
        return None
    try:
        return Rake(float(percent), float(cap), unit)
    except (ValueError, OverflowError):
        return None


def _matching_rakes(source: Rake, observed: Rake) -> bool:
    if source.percent is None or observed.percent is None or source.cap is None or observed.cap is None:
        return False
    return _matching_rake_values(source, observed, source.percent, observed.percent, source.cap, observed.cap)


def _matching_rake_values(
    source: Rake, observed: Rake, source_percent: float, observed_percent: float, source_cap: float, observed_cap: float
) -> bool:
    values = (source_percent, observed_percent, source_cap, observed_cap)
    if not all(math.isfinite(value) and value >= 0 for value in values):
        return False
    if not source.cap_unit or source.cap_unit.casefold() != observed.cap_unit.casefold():
        return False
    return abs(source_percent - observed_percent) <= 1e-9 and abs(source_cap - observed_cap) <= 1e-9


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
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, float | None]] = set()
    for action in provider.legal_actions(node):
        descriptor = _action_descriptor(entry, provider, action)
        if descriptor is None:
            return None
        kind, amount = descriptor
        identity = (kind, amount)
        if identity in seen:
            return None
        seen.add(identity)
        result.append({"action": action, "kind": kind, "to_bb": amount})
    return result


def _action_descriptor(
    entry: ReviewedDecision, provider: StrategyProvider, action: str
) -> tuple[str, float | None] | None:
    node = entry.match.node
    if node is None:
        return None
    sizings = provider.sizings()
    kind = _provider_action_kind(action, sizings)
    if kind == "Raise":
        amount = raise_to_bb(list(node.path), node.hero, action, provider.metadata(), sizings)
        return (kind, amount) if amount is not None and math.isfinite(amount) and amount > 0 else None
    if kind == "Call":
        return _call_descriptor(entry.decision.taken.to_call_bb)
    return (kind, None) if kind in {"Fold", "Check"} else None


def _call_descriptor(to_call: float | None) -> tuple[str, float | None] | None:
    if to_call is None or not math.isfinite(to_call) or to_call < 0:
        return None
    return ("Check" if to_call == 0 else "Call"), None


def _reference_actions(entry: ReviewedDecision) -> list[dict[str, Any]]:
    return [{"action": result.action, "probability": result.frequency} for result in entry.mix]


def write_reference(snapshot: ReferenceSnapshot, path: str | Path, cancelled: Callable[[], bool] | None = None) -> None:
    """Publish the complete response atomically after checking pinned publications."""

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise InterruptedError("frequency reference export cancelled")

    check_cancelled()
    snapshot.check_available(cancelled)
    check_cancelled()
    destination = Path(path)
    _check_reference_destination(snapshot, destination)
    fd, temporary = tempfile.mkstemp(prefix=".frequency-reference-", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            encoder = json.JSONEncoder(ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            for index, chunk in enumerate(encoder.iterencode(snapshot.document())):
                if index % 256 == 0:
                    check_cancelled()
                output.write(chunk)
            output.write("\n")
        check_cancelled()
        snapshot.check_available(cancelled)
        check_cancelled()
        _check_reference_destination(snapshot, destination)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _check_reference_destination(snapshot: ReferenceSnapshot, destination: Path) -> None:
    require_output_outside_publications(destination)
    resolved = destination.resolve()
    for source in snapshot.source_paths:
        if resolved == source.resolve() or (destination.exists() and source.exists() and destination.samefile(source)):
            raise ValueError("Choose a destination other than the FPDB opportunity export or manifest")
