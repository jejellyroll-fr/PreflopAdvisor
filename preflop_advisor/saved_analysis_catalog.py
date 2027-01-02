"""Saved analysis entries stored alongside the existing simulation configuration."""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import file_identity
from .config_store import LayeredConfig
from .file_identity import read_is_current, read_version
from .native_pilot import native_pilot_evidence
from .paired_reach import PairedReachReport
from .poker_eval_analysis import MAX_ANALYSIS_BYTES, AnalysisInspection
from .preflop_ev_diagnostics import MAX_BYTES as MAX_PREFLOP_EV_BYTES
from .preflop_ev_diagnostics import PreflopEVDiagnostics
from .preflop_ev_pilot import preflop_pilot_evidence
from .published_explorer import EXPLORER_AVAILABLE, LEGACY_EXPLORER_AVAILABLE, explorer_availability
from .reach_report import MAX_BYTES, ReachReport
from .strategy_generation import (
    MANIFEST_NAME,
    MAX_MANIFEST_BYTES,
    current_generation_manifest,
    publication_economic_context_complete,
    publication_source_complete,
    verify_generation,
)

SECTION = "SavedAnalysis"
NATIVE_TURN_KIND = "native turn policy diagnostic"
NATIVE_CHECKPOINT_KIND = "native checkpoint (resume unverified)"

# Hashes identify exact producer-declared components. They do not reveal their values.
FILTER_LABELS = {
    "kind": "Report kind",
    "artifact_scope": "Artifact scope",
    "file_date": "File modification date (UTC)",
    "location_status": "Location status",
    "source_sha256": "Source SHA-256",
    "policy_hash": "Frozen policy hash",
    "context_status": "Context evidence",
    "dimension:variant_id": "Variant ID",
    "dimension:game_id": "Game ID",
    "dimension:seat_count": "Seat count",
    "dimension:street_id": "Street ID",
    "dimension:board_mask": "Board mask",
    "dimension:stacks": "Stacks",
    "dimension:pot": "Pot",
    "dimension:rake": "Rake",
    "dimension:sizing_profile": "Sizing profile",
    "dimension:range_revision": "Range revision",
    "dimension:pot_commitments_stacks_hash": "Pot, commitments and stacks hash",
    "dimension:rake_hash": "Rake hash",
    "dimension:legal_actions_hash": "Legal actions hash",
    "dimension:range_provenance_hash": "Range provenance hash",
    "dimension:game": "Game / variant",
    "dimension:street": "Street",
    "dimension:board": "Board",
    "dimension:actor": "Actor",
    "dimension:line": "Action prefix",
    "dimension:generation": "Generation",
    "dimension:study": "Study",
    "dimension:tree": "Tree",
    "dimension:stack_bb": "Stack (bb)",
    "dimension:ante_bb": "Ante (bb)",
    "dimension:seat_order": "Seat order",
}


def _change_time_status(path: Path, expected: float | str | None, prefix: str = "") -> str:
    """Return a location hint when Windows change times are relevant."""
    if not file_identity.WINDOWS:
        return "available"
    if expected is None:
        return f"{prefix}unverified"
    if expected == -1:
        return "verification required"
    try:
        change = file_identity.file_version(path)[4]
    except FileNotFoundError:
        return f"{prefix}missing"
    except OSError:
        return f"{prefix}unavailable"
    if change == -1:
        return "verification required"
    return "available" if change == expected else f"{prefix}changed"


@dataclass(frozen=True)
class SavedAnalysis:
    """One inspected artifact at one location; prior revisions remain listed."""

    path: str
    artifact_sha256: str
    source_sha256: str
    policy_hash: str
    context_hash: str
    dimensions: dict[str, int | str]
    rows: int
    rows_with_ev: int
    context_status: str
    file_mtime_ns: int
    file_size: int
    kind: str = "partial analysis report"
    evidence: dict[str, str | int | float] = field(default_factory=dict)
    file_device: int | None = None
    file_inode: int | None = None
    file_ctime_ns: int | None = None
    contexts: list[dict[str, str]] = field(default_factory=list)
    file_change_time_ns: int | None = None

    @property
    def key(self) -> str:
        location = hashlib.sha256(self.path.encode("utf-8")).hexdigest()
        return f"{self.artifact_sha256}-{location}"

    @property
    def artifact_scope(self) -> str:
        """Describe the indexed evidence without inferring solver certification."""
        if self.kind == "published strategy generation":
            completion = self.evidence.get("Source completion")
            if completion == "source-declared-validated":
                verified = publication_source_complete(
                    {
                        "source_completion": completion,
                        "context": self.dimensions,
                        "validated_hand_card_count": self.evidence.get("Validated hand cards"),
                    }
                )
                return "source-declared complete publication" if verified else "publication with unverified game"
            if completion == "not-established-by-this-manifest":
                return "observed publication"
            if completion == "game-card-count-unverified":
                return "publication with unverified game"
            return "publication with unknown completion"
        return self.kind

    @property
    def location_status(self) -> str:
        """Show a cheap file-version hint. Opening a report still verifies its digest."""
        hint = getattr(self, "_location_hint", None)
        return hint if hint is not None else self.live_location_status()

    def with_location_hint(self, status: str) -> SavedAnalysis:
        """Return a transient UI snapshot. Hints are never serialized to the catalog."""
        snapshot = replace(self)
        object.__setattr__(snapshot, "_location_hint", status)
        return snapshot

    def live_location_status(self) -> str:
        """Probe the current location. Call from a worker for interactive catalogs."""
        try:
            stat = Path(self.path).stat()
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "unavailable"
        if (stat.st_size, stat.st_mtime_ns) != (self.file_size, self.file_mtime_ns):
            return "changed"
        identity = (self.file_device, self.file_inode, self.file_ctime_ns)
        if any(value is None for value in identity):
            return "unverified"
        if (stat.st_dev, stat.st_ino, stat.st_ctime_ns) != identity:
            return "changed"
        status = _change_time_status(Path(self.path), self.file_change_time_ns)
        if status not in {"available", "verification required"}:
            return status
        if self.kind == NATIVE_TURN_KIND:
            manifest_status = self._native_manifest_status()
            if manifest_status != "available":
                return manifest_status
        return status

    @property
    def explorer_unavailable_reason(self) -> str | None:
        """Return why this indexed entry cannot currently open in Explorer."""
        return self.explorer_reason(self.location_status)

    def explorer_reason(self, status: str) -> str | None:
        """Use a location hint supplied by the catalog worker when available."""
        if self.kind != "published strategy generation":
            return "Select a published strategy generation."
        availability = self.evidence.get("Explorer availability")
        if availability not in {EXPLORER_AVAILABLE, LEGACY_EXPLORER_AVAILABLE}:
            return (
                f"Rescan to verify Explorer context: {availability}"
                if availability
                else "Rescan to verify Explorer context."
            )
        if status not in {"available", "verification required"}:
            return f"Publication location {status}. Rescan or relocate to verify it."
        return None

    def _native_manifest_status(self) -> str:
        path = self.evidence.get("Native manifest path")
        if not isinstance(path, str):
            return "manifest unverified"
        try:
            stat = Path(path).stat()
        except FileNotFoundError:
            return "manifest missing"
        except OSError:
            return "manifest unavailable"
        expected = tuple(
            self.evidence.get(key)
            for key in (
                "Manifest file size",
                "Manifest file mtime ns",
                "Manifest file device",
                "Manifest file inode",
                "Manifest file ctime ns",
            )
        )
        if None in expected:
            return "manifest unverified"
        actual = (stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino, stat.st_ctime_ns)
        if actual != expected:
            return "manifest changed"
        return _change_time_status(Path(path), self.evidence.get("Manifest change time ns"), "manifest ")

    def searchable(self) -> str:
        return " ".join(
            str(value)
            for value in (
                self.path,
                self.kind,
                self.artifact_scope,
                self.artifact_sha256,
                self.source_sha256,
                self.policy_hash,
                self.context_hash,
                self.context_status,
                self.location_status,
                *self.dimensions.keys(),
                *self.dimensions.values(),
                self.file_date,
                *self.evidence.keys(),
                *self.evidence.values(),
                *(value for context in self.contexts for value in context.values()),
            )
        ).lower()

    def filter_value(self, field_name: str) -> str | None:
        """Return an exact indexed identity, keeping missing values distinct."""
        if field_name == "file_date":
            return self.file_date[:10]
        if field_name == "location_status":
            return self.location_status
        if field_name in {"kind", "artifact_scope", "source_sha256", "policy_hash", "context_status"}:
            value = getattr(self, field_name)
        elif field_name.startswith("dimension:"):
            key = field_name.removeprefix("dimension:")
            value = self._dimension_value(key)
        elif field_name.startswith("evidence:"):
            value = self.evidence.get(field_name.removeprefix("evidence:"))
        else:
            return None
        if (
            self.kind == "published strategy generation"
            and field_name in {"evidence:Declared nodes", "evidence:Declared quality target"}
            and value == "Unknown"
        ):
            return None
        return str(value) if value is not None and value != "" else None

    def _dimension_value(self, key: str) -> str | int | float | None:
        if self.kind == "published strategy generation" and key == "generation":
            return self.evidence.get("Generation")
        if self.kind == "published strategy generation" and key == "seat_count":
            return self.dimensions.get("seats", self.dimensions.get(key))
        value = self.dimensions.get(key)
        if self.kind == "published strategy generation" and value == "null":
            return None
        return value

    def filter_values(self, field_name: str) -> set[str | None]:
        """Return all indexed values for a field, including missing context values."""
        key = field_name.removeprefix("dimension:")
        if field_name.startswith("dimension:") and self.contexts and any(key in c for c in self.contexts):
            return {context.get(key) for context in self.contexts}
        return {self.filter_value(field_name)}

    def matches_filters(self, filters: dict[str, str | None]) -> bool:
        """Require contextual filters to match one and the same covered decision."""
        contextual = {}
        for field_name, value in filters.items():
            key = field_name.removeprefix("dimension:")
            if field_name.startswith("dimension:") and any(key in context for context in self.contexts):
                contextual[key] = value
            elif self.filter_value(field_name) != value:
                return False
        return not contextual or any(
            all(context.get(key) == value for key, value in contextual.items()) for context in self.contexts
        )

    @property
    def file_date(self) -> str:
        """UTC modification date of the indexed file, not a solve creation date."""
        return datetime.fromtimestamp(self.file_mtime_ns // 1_000_000_000, timezone.utc).isoformat(timespec="seconds")

    def details(self) -> str:
        facts: dict[str, str | int | float] = {
            "Artifact scope": self.artifact_scope,
            "Artifact SHA-256": self.artifact_sha256,
            "Source SHA-256": self.source_sha256 or "Unknown",
            "Frozen policy hash": self.policy_hash or "Unknown",
            "Context": self.context_status,
            "File modified (UTC)": self.file_date,
            "Rows with EV": "Unknown"
            if self.kind in {"published strategy generation", NATIVE_CHECKPOINT_KIND}
            else f"{self.rows_with_ev}/{self.rows}",
            **({"Quality target": "Unknown"} if self.kind != "published strategy generation" else {}),
            "Context identity": self.context_hash or "Unknown",
            **{f"Context {key}": value for key, value in self.dimensions.items()},
        }
        facts.update(_covered_context_facts(self.contexts))
        facts.update({f"Evidence {key}": value for key, value in self.evidence.items()})
        if self.kind == "published strategy generation":
            facts["Declared quality target"] = self.evidence.get("Declared quality target", "Unknown")
            facts.pop("Evidence Declared quality target", None)
            facts["Declared nodes"] = self.evidence.get("Declared nodes", "Unknown")
            facts.pop("Evidence Declared nodes", None)
        return "\n".join(f"{key}: {value}" for key, value in facts.items())


def _covered_context_facts(contexts: list[dict[str, str]]) -> dict[str, str]:
    if not contexts:
        return {}
    values_by_key: dict[str, set[str]] = {}
    for context in contexts:
        for key, value in context.items():
            values_by_key.setdefault(key, set()).add(value)
    facts = {"Covered contexts": str(len(contexts))}
    for key, distinct in sorted(values_by_key.items()):
        values = sorted(distinct)
        suffix = f" … ({len(values)} values)" if len(values) > 8 else ""
        facts[f"Covered {key}"] = ", ".join(values[:8]) + suffix
    return facts


def analysis_filter_fields(entries: list[SavedAnalysis]) -> dict[str, str]:
    """Expose known filters and any additional indexed dimensions or evidence."""
    fields = dict(FILTER_LABELS)
    for entry in entries:
        for key in entry.dimensions:
            fields.setdefault(f"dimension:{key}", f"Context {key}")
        for context in entry.contexts:
            for key in context:
                fields.setdefault(f"dimension:{key}", f"Context {key}")
        for key in entry.evidence:
            fields.setdefault(f"evidence:{key}", f"Evidence {key}")
    return fields


def filter_analyses(
    entries: list[SavedAnalysis],
    filters: dict[str, str | None],
    search: str = "",
    *,
    modified_from: date | None = None,
    modified_to: date | None = None,
) -> list[SavedAnalysis]:
    """Apply filters and an inclusive UTC file modification period in catalog order."""
    if modified_from and modified_to and modified_from > modified_to:
        raise ValueError("The start date must be on or before the end date.")
    terms = search.lower().split()
    return [
        entry
        for entry in entries
        if entry.matches_filters(filters)
        and (modified_from is None or entry.file_date[:10] >= modified_from.isoformat())
        and (modified_to is None or entry.file_date[:10] <= modified_to.isoformat())
        and all(term in entry.searchable() for term in terms)
    ]


def _file_version(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _verified_location(
    path: Path, expected_digest: str, max_bytes: int, cancelled: Callable[[], bool] | None
) -> tuple[os.stat_result, int | None]:
    """Bind location metadata to the validated bytes, even if the file was replaced."""
    digest = hashlib.sha256()
    path_before = path.stat()
    version = file_identity.file_version(path) if file_identity.WINDOWS else None
    version_before = read_version(path)
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        if before.st_size > max_bytes:
            raise ValueError("Analysis file exceeds the size limit")
        remaining = max_bytes
        while True:
            if cancelled is not None and cancelled():
                raise InterruptedError("Analysis indexing cancelled")
            chunk = source.read(min(1024 * 1024, remaining + 1))
            if not chunk:
                break
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Analysis file exceeds the size limit")
            digest.update(chunk)
        after = os.fstat(source.fileno())
    if digest.hexdigest() != expected_digest or not read_is_current(
        path, path_before, before, after, digest.hexdigest(), cancelled, version_before=version_before
    ):
        raise ValueError("Analysis file changed during indexing; rescan the file")
    if version is not None and file_identity.file_version(path) != version:
        raise ValueError("Analysis file changed during indexing; rescan the file")
    change = version[4] if version is not None else None
    return path_before, change


def saved_from_inspection(
    inspection: AnalysisInspection, *, cancelled: Callable[[], bool] | None = None
) -> SavedAnalysis:
    """Record only facts exposed by the validated artifact."""
    stat, change = _verified_location(inspection.path, inspection.artifact_sha256, MAX_ANALYSIS_BYTES, cancelled)
    eligibility = inspection.producer_eligibility
    evidence: dict[str, str | int | float] = {
        "Hand mapping": inspection.hand_mapping or "Unknown",
        "Reach semantics": inspection.weight_semantics_status or "Unknown",
        "EV units": inspection.conditional_ev_units or "Unknown",
        "Economic grading": "Unavailable",
        "Tree navigation": "Unavailable",
    }
    if inspection.conditional_ev_status is not None:
        evidence["EV binding"] = inspection.conditional_ev_status
        evidence["EV provenance SHA-256"] = inspection.conditional_ev_provenance_sha256 or "Unknown"
        evidence["EV source digest"] = (
            "Producer verified" if inspection.ev_source_digest_verified else "Producer unverified"
        )
    if eligibility is not None:
        evidence["Producer display"] = "Allowed" if eligibility.display else "Refused"
        evidence["Producer weighted aggregation"] = "Allowed" if eligibility.weighted_aggregation else "Refused"
        evidence["Producer refusals"] = ", ".join(eligibility.refusal_reasons) or "None declared"
    pilot = native_pilot_evidence(inspection)
    if pilot is not None:
        evidence.update(
            {
                "Independent display": pilot.display,
                "Independent weighted summary": pilot.weighted_aggregation,
                "Independent economic grading": pilot.economic_grading,
                "Independent tree navigation": pilot.full_tree_navigation,
                "Independent oracle SHA-256": pilot.oracle_source_sha256,
            }
        )
    return SavedAnalysis(
        path=str(inspection.path),
        artifact_sha256=inspection.artifact_sha256,
        source_sha256=inspection.source_sha256,
        policy_hash=inspection.frozen_policy_hash,
        context_hash=inspection.decision_context_hash,
        dimensions=dict(inspection.context_dimensions),
        rows=inspection.row_count,
        rows_with_ev=inspection.rows_with_ev,
        context_status=inspection.context_identity_status,
        file_mtime_ns=stat.st_mtime_ns,
        file_size=stat.st_size,
        file_device=stat.st_dev,
        file_inode=stat.st_ino,
        file_ctime_ns=stat.st_ctime_ns,
        file_change_time_ns=change,
        evidence=evidence,
    )


def saved_from_preflop_ev(
    path: str | Path, report: PreflopEVDiagnostics, *, cancelled: Callable[[], bool] | None = None
) -> SavedAnalysis:
    """Index an incomplete-context EV export without promoting it to a policy."""
    location = Path(path).resolve()
    stat, change = _verified_location(location, report.sha256, MAX_PREFLOP_EV_BYTES, cancelled)
    manifest = report.manifest
    pilot = preflop_pilot_evidence(report)
    return SavedAnalysis(
        path=str(location),
        artifact_sha256=report.sha256,
        source_sha256="",
        policy_hash="",
        context_hash="",
        dimensions={"game_id": manifest["game"], "seat_count": manifest["players"], "schema": manifest["schema"]},
        rows=report.row_count,
        rows_with_ev=report.rows_with_ev,
        context_status="incomplete game fingerprint",
        file_mtime_ns=stat.st_mtime_ns,
        file_size=stat.st_size,
        file_device=stat.st_dev,
        file_inode=stat.st_ino,
        file_ctime_ns=stat.st_ctime_ns,
        file_change_time_ns=change,
        kind="preflop EV diagnostics",
        evidence={
            "Game fingerprint": manifest["context_identity"],
            "Policy": manifest["policy"],
            "EV units": manifest["units"],
            "EV kind": manifest["ev_kind"],
            "Scope complete": str(report.summary["scope_complete"]),
            "Economic grading": "Unavailable",
            "Tree navigation": "Unavailable",
            "Practice": "Unavailable",
            **({"Independent pilot": pilot.description} if pilot else {}),
        },
    )


def saved_from_reach(report: ReachReport, *, cancelled: Callable[[], bool] | None = None) -> SavedAnalysis:
    """Index a descriptive reach report using the existing local catalog."""
    stat, change = _verified_location(report.path, report.sha256, MAX_BYTES, cancelled)
    contexts = [row["identity"] for row in report.rows]
    context_hash = hashlib.sha256(
        json.dumps(contexts, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    generations = sorted({row["identity"]["generation"] for row in report.rows})
    evidence: dict[str, str | int | float] = {
        "Generation count": len(generations),
        "Generations": (", ".join(generations[:16]) or "Unknown") + (" (first 16)" if len(generations) > 16 else ""),
        "Completed mass": report.document["completed_mass"],
        "Expected mass": report.document["expected_mass"],
        "Censored mass": report.document["censored_mass"],
        "Chance model": report.document["chance_model"],
        "Warnings": ", ".join(map(str, report.document["warnings"])) or "None declared",
        "Economic grading": "Unavailable",
        "Tree navigation": "Unavailable",
    }
    return SavedAnalysis(
        path=str(report.path),
        artifact_sha256=report.sha256,
        source_sha256=report.sha256,
        policy_hash="",
        context_hash=context_hash,
        dimensions={"mode": report.document["mode"], "schema": report.document["schema"]},
        rows=len(report.rows),
        rows_with_ev=sum(row.get("ev") is not None for row in report.rows),
        context_status="producer-declared",
        file_mtime_ns=stat.st_mtime_ns,
        file_size=stat.st_size,
        file_device=stat.st_dev,
        file_inode=stat.st_ino,
        file_ctime_ns=stat.st_ctime_ns,
        file_change_time_ns=change,
        kind="reach report",
        evidence=evidence,
        contexts=_reach_contexts(report, cancelled),
    )


def _paired_catalog_context(key: dict[str, Any]) -> dict[str, str]:
    ranks, suits = "23456789TJQKA", "cdhs"
    return {
        "street": "river",
        "actor": str(key["actor"]),
        "board": " ".join(ranks[card % 13] + suits[card // 13] for card in key["board"]),
        "line": json.dumps(key["prefix"], separators=(",", ":"), ensure_ascii=False),
        "actions": json.dumps(key["actions"], separators=(",", ":"), ensure_ascii=False),
    }


def _paired_study_contexts(document: dict[str, Any]) -> list[dict[str, str]]:
    """Keep the study name bound to its own generation and tree."""
    return [
        {"study": study, "generation": document[study]["generation"], "tree": document[study]["tree"]}
        for study in ("baseline", "scenario")
    ]


def _paired_catalog_evidence(document: dict[str, Any]) -> dict[str, str | int | float]:
    evidence: dict[str, str | int | float] = {
        "Utility": document["utility"],
        "Averaging": document["averaging"],
        "Warnings": ", ".join(document["warnings"]) or "None declared",
        "Missing pairs": len(document["missing_pairs"]),
        "Economic grading": "Unavailable",
        "Tree navigation": "Unavailable",
    }
    for study in ("baseline", "scenario"):
        for name in ("generation", "tree", "exposure", "policy_exposure", "enforced_lock_exposure"):
            evidence[f"{study.title()} {name.replace('_', ' ')}"] = document[study][name]
    common = document.get("common_reference")
    if common is None:
        evidence["Common reference"] = "Unavailable"
    else:
        evidence["Common reference"] = common["reference"]
        evidence["Common completeness"] = "Complete" if common["complete"] else "Matched subset only"
        evidence["Reference exposure"] = common["reference_exposure"]
        evidence["Matched exposure"] = common["matched_exposure"]
    return evidence


def _paired_catalog_row(
    row: dict[str, Any], studies: list[dict[str, str]]
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    present = [study for study in studies if row.get(study["study"]) is not None]
    key = row["key"]
    identity = {"key": key, "studies": [study["study"] for study in present]}
    board = _paired_catalog_context(key)
    return identity, [{**board, **study} for study in present or [{}]]


def _paired_row_has_ev(row: dict[str, Any]) -> bool:
    return any(
        isinstance(row.get(study), dict) and row[study].get("ev") is not None for study in ("baseline", "scenario")
    )


def saved_from_paired_reach(report: PairedReachReport, *, cancelled: Callable[[], bool] | None = None) -> SavedAnalysis:
    """Index the paired evidence without implying certification or grading."""
    stat, change = _verified_location(report.path, report.sha256, MAX_BYTES, cancelled)
    digest = hashlib.sha256()
    studies = _paired_study_contexts(report.document)
    identity = {
        "studies": studies,
        **{key: report.document[key] for key in ("utility", "averaging", "weight_definition")},
    }
    digest.update(json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    digest.update(b"\n")
    contexts: list[dict[str, str]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()
    rows_with_ev = 0
    for row in report.rows:
        if cancelled and cancelled():
            raise InterruptedError("Analysis indexing cancelled")
        row_identity, row_contexts = _paired_catalog_row(row, studies)
        digest.update(
            json.dumps(row_identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        )
        digest.update(b"\n")
        for context in row_contexts:
            signature = tuple(sorted(context.items()))
            if signature not in seen:
                seen.add(signature)
                contexts.append(context)
        rows_with_ev += _paired_row_has_ev(row)
    return SavedAnalysis(
        path=str(report.path),
        artifact_sha256=report.sha256,
        source_sha256=report.sha256,
        policy_hash="",
        context_hash=digest.hexdigest(),
        dimensions={"schema": report.document["schema"], "street": "river"},
        rows=len(report.rows),
        rows_with_ev=rows_with_ev,
        context_status="producer-declared",
        file_mtime_ns=stat.st_mtime_ns,
        file_size=stat.st_size,
        file_device=stat.st_dev,
        file_inode=stat.st_ino,
        file_ctime_ns=stat.st_ctime_ns,
        file_change_time_ns=change,
        kind="paired reach report",
        evidence=_paired_catalog_evidence(report.document),
        contexts=contexts or studies,
    )


def _reach_contexts(report: ReachReport, cancelled: Callable[[], bool] | None) -> list[dict[str, str]]:
    """Index only explicitly supplied identities, keeping each covered context intact."""
    ranks, suits = "23456789TJQKA", "cdhs"
    contexts = []
    seen = set()
    for row in report.rows:
        if cancelled and cancelled():
            raise InterruptedError("Analysis indexing cancelled")
        identity = row["identity"]
        context = {key: str(identity[key]) for key in ("game", "street", "actor", "generation", "tree", "tree_family")}
        context["board"] = " ".join(ranks[card % 13] + suits[card // 13] for card in identity["board"])
        context["line"] = json.dumps(identity["prefix"], separators=(",", ":"), ensure_ascii=False)
        signature = tuple(sorted(context.items()))
        if signature not in seen:
            seen.add(signature)
            contexts.append(context)
    return contexts


def _indexed_publication_manifest(
    path: str | Path, cancelled: Callable[[], bool] | None
) -> tuple[Path, dict[str, Any], str, os.stat_result, int | None]:
    selected = Path(path).resolve()
    if cancelled and cancelled():
        raise InterruptedError("Analysis indexing cancelled")
    if not selected.is_dir() and selected.name != MANIFEST_NAME:
        raise ValueError("Select a publication repository or generation manifest")
    if selected.is_dir():
        directory, manifest = current_generation_manifest(selected, cancelled=cancelled)
    else:
        directory = selected.parent
        manifest = verify_generation(directory, cancelled=cancelled)
    manifest_path = directory / MANIFEST_NAME
    before = manifest_path.stat()
    with manifest_path.open("rb") as source:
        raw = source.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError("Generation manifest exceeds the size limit")
    digest = hashlib.sha256(raw).hexdigest()
    after, change = _verified_location(manifest_path, digest, MAX_MANIFEST_BYTES, cancelled)
    if _file_version(before) != _file_version(after) or json.loads(raw) != manifest:
        raise ValueError("Generation manifest changed during indexing")
    return manifest_path, manifest, digest, after, change


def _publication_dimensions(manifest: dict[str, Any]) -> dict[str, int | str]:
    """Index declared context using the same filter names as other saved solves."""
    context = manifest["context"]
    dimensions = {
        key: value if type(value) in (str, int) else json.dumps(value, sort_keys=True, separators=(",", ":"))
        for key, value in context.items()
        if value is not None
    }
    if type(context.get("seats")) is int:
        dimensions["seat_count"] = context["seats"]
    return dimensions


def _publication_inventory_evidence(
    manifest: dict[str, Any], cancelled: Callable[[], bool] | None
) -> dict[str, str | int | float]:
    """Identify verified source inventory independently of the generation manifest."""
    digest = hashlib.sha256()
    files = sorted(manifest["files"], key=lambda row: row["path"])
    for row in files:
        if cancelled and cancelled():
            raise InterruptedError("Analysis indexing cancelled")
        record = [row["path"], row["size"], row["sha256"]]
        digest.update(json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n")
    target = manifest["context"].get("quality_target")
    contract = manifest.get("distribution_contract")
    nodes = contract.get("nodes") if isinstance(contract, dict) else None
    return {
        "Source inventory SHA-256": digest.hexdigest(),
        "Inventory files": len(files),
        **({"Declared nodes": len(nodes)} if isinstance(nodes, dict) else {}),
        **(
            {
                "Declared quality target": target
                if isinstance(target, str)
                else json.dumps(target, sort_keys=True, separators=(",", ":"))
            }
            if target is not None
            else {}
        ),
        "Hand coverage": "Not quantified",
    }


def saved_from_publication(path: str | Path, *, cancelled: Callable[[], bool] | None = None) -> SavedAnalysis:
    """Index one verified generation, retaining its manifest rather than the mutable CURRENT pointer."""
    manifest_path, manifest, digest, after, change = _indexed_publication_manifest(path, cancelled)
    dimensions = _publication_dimensions(manifest)
    return SavedAnalysis(
        path=str(manifest_path),
        artifact_sha256=digest,
        source_sha256="",
        policy_hash="",
        context_hash=manifest["context_id"],
        dimensions=dimensions,
        rows=0,
        rows_with_ev=0,
        context_status="manifest-verified",
        file_mtime_ns=after.st_mtime_ns,
        file_size=after.st_size,
        file_device=after.st_dev,
        file_inode=after.st_ino,
        file_ctime_ns=after.st_ctime_ns,
        file_change_time_ns=change,
        kind="published strategy generation",
        evidence={
            **_publication_inventory_evidence(manifest, cancelled),
            "Generation": manifest["generation_id"],
            **(
                {"Producer generation": str(manifest["context"]["generation"])}
                if manifest["context"].get("generation") is not None
                else {}
            ),
            "Source": str(manifest["provenance"]["source"]),
            "Source completion": (
                "game-card-count-unverified"
                if manifest["source_completion"] == "source-declared-validated"
                and not publication_source_complete(manifest)
                else manifest["source_completion"]
            ),
            **(
                {"Validated hand cards": manifest["validated_hand_card_count"]}
                if publication_source_complete(manifest)
                else {}
            ),
            "Strategy certification": "Not independently certified",
            "Explorer availability": explorer_availability(manifest),
            "Economic grading": (
                "Requires a complete source declaration and compatible tree"
                if publication_economic_context_complete(manifest["context"])
                else "Unavailable: incomplete economic context"
            ),
            "Tree navigation": "Requires a compatible simulation provider",
        },
    )


def _valid_saved_analysis(entry: SavedAnalysis) -> bool:
    """Validate persisted records before exposing them to filters or the UI."""
    strings = (
        entry.path,
        entry.artifact_sha256,
        entry.source_sha256,
        entry.policy_hash,
        entry.context_hash,
        entry.context_status,
        entry.kind,
    )
    if not all(isinstance(value, str) for value in strings) or not entry.path or not entry.artifact_sha256:
        return False
    checks = (
        _valid_catalog_location,
        _valid_catalog_counts,
        _valid_catalog_publication,
        _valid_catalog_file_identity,
        _valid_catalog_dimensions,
        _valid_catalog_evidence,
        _valid_catalog_contexts,
    )
    return all(check(entry) for check in checks)


def _valid_catalog_location(entry: SavedAnalysis) -> bool:
    try:
        entry.path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return "\0" not in entry.path


def _valid_catalog_counts(entry: SavedAnalysis) -> bool:
    counts = (entry.rows, entry.rows_with_ev, entry.file_size)
    return all(type(value) is int and value >= 0 for value in counts) and entry.rows_with_ev <= entry.rows


def _valid_catalog_publication(entry: SavedAnalysis) -> bool:
    return not (
        entry.kind == "published strategy generation"
        and (Path(entry.path).name != MANIFEST_NAME or entry.rows != 0 or entry.rows_with_ev != 0)
    )


def _valid_catalog_file_identity(entry: SavedAnalysis) -> bool:
    if type(entry.file_mtime_ns) is not int or any(
        value is not None and type(value) is not int
        for value in (entry.file_device, entry.file_inode, entry.file_ctime_ns, entry.file_change_time_ns)
    ):
        return False
    try:
        _ = entry.file_date
    except (OverflowError, OSError, ValueError):
        return False
    return True


def _valid_catalog_dimensions(entry: SavedAnalysis) -> bool:
    return isinstance(entry.dimensions, dict) and all(
        isinstance(key, str) and type(value) in (str, int) for key, value in entry.dimensions.items()
    )


def _valid_catalog_evidence(entry: SavedAnalysis) -> bool:
    return isinstance(entry.evidence, dict) and all(
        isinstance(key, str)
        and type(value) in (str, int, float)
        and (not isinstance(value, float) or math.isfinite(value))
        for key, value in entry.evidence.items()
    )


def _valid_catalog_contexts(entry: SavedAnalysis) -> bool:
    return isinstance(entry.contexts, list) and all(
        isinstance(context, dict)
        and all(isinstance(key, str) and isinstance(value, str) for key, value in context.items())
        for context in entry.contexts
    )


def saved_analyses(config: LayeredConfig) -> list[SavedAnalysis]:
    entries = []
    for key, raw in config.section(SECTION).items():
        try:
            value: Any = json.loads(raw or "")
            entry = SavedAnalysis(**value)
            # Migrate old publication records before validating the persisted entry.
            if entry.kind == "published strategy generation" and entry.source_sha256 == entry.artifact_sha256:
                entry = replace(entry, source_sha256="")
            if _valid_saved_analysis(entry) and key == entry.key.lower():
                entries.append(entry)
        except (ValueError, TypeError):
            continue
    return sorted(entries, key=lambda entry: (entry.context_hash, entry.artifact_sha256, entry.path))


def save_analysis(config: LayeredConfig, entry: SavedAnalysis, relocated_key: str | None = None) -> None:
    """Update the existing user configuration after a successful inspection."""
    # Repair legacy publication records when the user explicitly saves the
    # catalog. Loading the catalog remains read-only.
    for key, raw in config.section(SECTION).items():
        if not config.is_overridden(SECTION, key):
            continue
        try:
            old = SavedAnalysis(**json.loads(raw or ""))
            if (
                old.kind == "published strategy generation"
                and old.artifact_sha256
                and old.source_sha256 == old.artifact_sha256
                and key == old.key.lower()
            ):
                corrected = replace(old, source_sha256="")
                config.set(SECTION, key, json.dumps(asdict(corrected), sort_keys=True, separators=(",", ":")))
        except (ValueError, TypeError, AttributeError, UnicodeEncodeError):
            continue
    config.set(SECTION, entry.key, json.dumps(asdict(entry), sort_keys=True, separators=(",", ":")))
    if relocated_key and relocated_key != entry.key:
        config.reset(SECTION, relocated_key)
    config.save()
