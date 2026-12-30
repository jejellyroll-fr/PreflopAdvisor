"""Saved analysis entries stored alongside the existing simulation configuration."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .config_store import LayeredConfig
from .poker_eval_analysis import AnalysisInspection
from .reach_report import ReachReport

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

    @property
    def key(self) -> str:
        location = hashlib.sha256(self.path.encode("utf-8")).hexdigest()
        return f"{self.artifact_sha256}-{location}"

    @property
    def location_status(self) -> str:
        try:
            stat = Path(self.path).stat()
        except OSError:
            return "missing"
        return "available" if (stat.st_size, stat.st_mtime_ns) == (self.file_size, self.file_mtime_ns) else "changed"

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
            )
        ).lower()


def saved_from_inspection(inspection: AnalysisInspection) -> SavedAnalysis:
    """Record only facts exposed by the validated artifact."""
    stat = inspection.path.stat()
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
    )


def saved_from_reach(report: ReachReport) -> SavedAnalysis:
    """Index a descriptive reach report using the existing local catalog."""
    stat = report.path.stat()
    contexts = [row["identity"] for row in report.rows]
    context_hash = hashlib.sha256(
        json.dumps(contexts, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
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
        kind="reach report",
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
