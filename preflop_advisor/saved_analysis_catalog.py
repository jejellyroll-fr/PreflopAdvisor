"""Saved analysis entries stored alongside the existing simulation configuration."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config_store import LayeredConfig
from .poker_eval_analysis import MAX_ANALYSIS_BYTES, AnalysisInspection
from .reach_report import MAX_BYTES, ReachReport

SECTION = "SavedAnalysis"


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

    @property
    def key(self) -> str:
        location = hashlib.sha256(self.path.encode("utf-8")).hexdigest()
        return f"{self.artifact_sha256}-{location}"

    @property
    def location_status(self) -> str:
        """Show a cheap file-version hint. Opening a report still verifies its digest."""
        try:
            stat = Path(self.path).stat()
        except OSError:
            return "missing"
        if (stat.st_size, stat.st_mtime_ns) != (self.file_size, self.file_mtime_ns):
            return "changed"
        identity = (self.file_device, self.file_inode, self.file_ctime_ns)
        if any(value is None for value in identity):
            return "unverified"
        return "available" if (stat.st_dev, stat.st_ino, stat.st_ctime_ns) == identity else "changed"

    def searchable(self) -> str:
        return " ".join(
            str(value)
            for value in (
                self.path,
                self.kind,
                self.artifact_sha256,
                self.source_sha256,
                self.policy_hash,
                self.context_hash,
                self.context_status,
                *self.dimensions.keys(),
                *self.dimensions.values(),
                self.file_date,
                *self.evidence.keys(),
                *self.evidence.values(),
            )
        ).lower()

    @property
    def file_date(self) -> str:
        """UTC modification date of the indexed file, not a solve creation date."""
        return datetime.fromtimestamp(self.file_mtime_ns / 1_000_000_000, timezone.utc).isoformat(timespec="seconds")

    def details(self) -> str:
        facts = {
            "Artifact SHA-256": self.artifact_sha256,
            "Source SHA-256": self.source_sha256,
            "Frozen policy hash": self.policy_hash or "Unknown",
            "Context": self.context_status,
            "File modified (UTC)": self.file_date,
            "Rows with EV": f"{self.rows_with_ev}/{self.rows}",
            "Quality target": "Unknown",
            **self.evidence,
        }
        return "\n".join(f"{key}: {value}" for key, value in facts.items())


def _file_version(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _verified_location(
    path: Path, expected_digest: str, max_bytes: int, cancelled: Callable[[], bool] | None
) -> os.stat_result:
    """Bind location metadata to the validated bytes, even if the file was replaced."""
    digest = hashlib.sha256()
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
    if (
        digest.hexdigest() != expected_digest
        or _file_version(before) != _file_version(after)
        or _file_version(after) != _file_version(path.stat())
    ):
        raise ValueError("Analysis file changed during indexing; rescan the file")
    return after


def saved_from_inspection(
    inspection: AnalysisInspection, *, cancelled: Callable[[], bool] | None = None
) -> SavedAnalysis:
    """Record only facts exposed by the validated artifact."""
    stat = _verified_location(inspection.path, inspection.artifact_sha256, MAX_ANALYSIS_BYTES, cancelled)
    eligibility = inspection.producer_eligibility
    evidence: dict[str, str | int | float] = {
        "Hand mapping": inspection.hand_mapping or "Unknown",
        "Reach semantics": inspection.weight_semantics_status or "Unknown",
        "EV units": inspection.conditional_ev_units or "Unknown",
        "Economic grading": "Unavailable",
        "Tree navigation": "Unavailable",
    }
    if eligibility is not None:
        evidence["Producer display"] = "Allowed" if eligibility.display else "Refused"
        evidence["Producer weighted aggregation"] = "Allowed" if eligibility.weighted_aggregation else "Refused"
        evidence["Producer refusals"] = ", ".join(eligibility.refusal_reasons) or "None declared"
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
        evidence=evidence,
    )


def saved_from_reach(report: ReachReport, *, cancelled: Callable[[], bool] | None = None) -> SavedAnalysis:
    """Index a descriptive reach report using the existing local catalog."""
    stat = _verified_location(report.path, report.sha256, MAX_BYTES, cancelled)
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
        kind="reach report",
        evidence=evidence,
    )


def saved_analyses(config: LayeredConfig) -> list[SavedAnalysis]:
    entries = []
    for raw in config.section(SECTION).values():
        try:
            value: Any = json.loads(raw or "")
            entries.append(SavedAnalysis(**value))
        except (ValueError, TypeError):
            continue
    return sorted(entries, key=lambda entry: (entry.context_hash, entry.artifact_sha256, entry.path))


def save_analysis(config: LayeredConfig, entry: SavedAnalysis, relocated_key: str | None = None) -> None:
    """Update the existing user configuration after a successful inspection."""
    config.set(SECTION, entry.key, json.dumps(asdict(entry), sort_keys=True, separators=(",", ":")))
    if relocated_key and relocated_key != entry.key:
        config.reset(SECTION, relocated_key)
    config.save()
