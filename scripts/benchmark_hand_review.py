#!/usr/bin/env python3
"""Measure hand-review loading and Qt responsiveness on synthetic offline batches.

Run from the repository root with ``uv run --extra test python scripts/benchmark_hand_review.py``.
Pass ``--tree-folder`` more than once to include several configured simulations. The script
uses the local HU demo tree by default and never writes to the user history database.
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import tempfile
from configparser import ConfigParser
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import cast

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from preflop_advisor.background_jobs import HandReviewJob
from preflop_advisor.hand_review import NodeMatcher, Review, load_document, ranked_by_loss, review_hands
from preflop_advisor.hand_review_panel import HandReviewPanel
from preflop_advisor.simulation_catalog import candidates_of, catalog_of

REPO = Path(__file__).resolve().parents[1]
DEFAULT_TREE = REPO / "ranges" / "HU-100bb-with-limp"
COUNTS = (100, 1_000, 10_000)
RANKS = "23456789TJQKA"
SUITS = "shdc"


def raw_hand(index: int, distinct_nodes: bool) -> dict[str, object]:
    """One HU PLO4 hand; alternating actors gives repeated and distinct decision nodes."""
    generator = random.Random(index)  # nosec B311 -- reproducible synthetic inputs, not security tokens.
    cards = generator.sample([rank + suit for rank in RANKS for suit in SUITS], 4)
    hero = "BB" if distinct_nodes and index % 2 else "SB"
    actions: list[dict[str, object]] = []
    if hero == "BB":
        actions.append({"seat": "SB", "action": "Raise", "to_bb": 3.0})
        actions.append({"seat": "BB", "action": "Call"})
    else:
        actions.append({"seat": "SB", "action": "Raise", "to_bb": 3.0})
        actions.append({"seat": "BB", "action": "Fold"})
    return {
        "hand_id": f"synthetic-{index:05d}",
        "played_at": "2026-12-19 12:00:00",
        "hero": hero,
        "hero_cards": "".join(cards),
        "game": "PLO",
        "table_size": 2,
        "effective_stack_bb": 100,
        "ante_bb": 0,
        "seats": ["SB", "BB"],
        "actions": actions,
    }


def trees_for(folders: list[Path]) -> list[dict[str, object]]:
    return [
        {
            "table_key": f"Benchmark{index}",
            "plrs": 2,
            "bb": 100,
            "game": "PLO",
            "folder": str(folder),
            "infos": f"benchmark simulation {index}",
            "kind": "monker",
            "meta": {},
        }
        for index, folder in enumerate(folders, start=1)
    ]


def peak_rss_mb() -> float | None:
    """Process high-water RSS; macOS reports bytes, Linux reports KiB."""
    try:
        import resource
    except ImportError:  # Windows has no resource module.
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1024 * 1024 if platform.system() == "Darwin" else 1024
    return value / divisor


def write_document(document: Path, count: int) -> None:
    """Write deterministic valid rows plus one invalid row for a benchmark case."""
    payload = {
        "version": 1,
        "schema": "fpdb-3/preflop-hand-review",
        "hands": [raw_hand(index, distinct_nodes=True) for index in range(count)] + [{"hand_id": "invalid-row"}],
    }
    document.write_text(json.dumps(payload), encoding="utf-8")


def tree_reader_config() -> dict[str, str]:
    """Load the shipped reader settings used by the synthetic benchmark."""
    config = ConfigParser()
    config.read(REPO / "preflop_advisor" / "config.ini", encoding="utf-8")
    return dict(config.items("TreeReader"))


def review_signature(review: Review) -> tuple[tuple[object, ...], ...]:
    """Stable decision-level values used to compare both execution paths."""
    return tuple(
        (
            item.decision.hand.hand_id,
            item.decision.index,
            item.node_identity,
            item.status,
            item.simulation,
            item.ev_loss_bb,
            tuple((action.action, action.frequency, action.ev) for action in item.mix),
        )
        for item in review.decisions
    )


def verify_synchronous_reference(
    worker_review: Review, document: Path, folders: list[Path], tree_reader: dict[str, str]
) -> float:
    """Compare a worker result with the original synchronous path on the same input."""
    started = perf_counter()
    hands, report = load_document(str(document))
    candidates = candidates_of(trees_for(folders), tree_reader)
    matcher = NodeMatcher(candidates, catalog=catalog_of(candidates))
    synchronous = Review(
        decisions=ranked_by_loss(review_hands(hands, matcher)),
        report=report,
        path=str(document),
    )
    if review_signature(worker_review) != review_signature(synchronous):
        raise RuntimeError("background review differs from the synchronous reference")
    return perf_counter() - started


@dataclass
class WorkerRun:
    review: Review | None
    labels: list[tuple[str, str]]
    stages: dict[str, float]
    first_result: float | None
    elapsed: float
    heartbeats: int


def run_worker(app: QApplication, document: Path, folders: list[Path], tree_reader: dict[str, str]) -> WorkerRun:
    loop = QEventLoop()
    heartbeat = QTimer()
    heartbeat.setInterval(10)
    heartbeats = 0
    first_result: float | None = None
    stages: dict[str, float] = {}
    completed: Review | None = None
    candidate_labels: list[tuple[str, str]] = []
    started = perf_counter()

    def beat() -> None:
        nonlocal heartbeats
        heartbeats += 1

    def received_batch(_request_id: int, _rows: object, _report: object, _names: object) -> None:
        nonlocal first_result
        if first_result is None:
            first_result = perf_counter() - started

    def received_stage(_request_id: int, name: str, duration: float) -> None:
        stages[name] = duration

    def received_review(_request_id: int, review: Review, labels: list[tuple[str, str]]) -> None:
        nonlocal completed, candidate_labels
        completed = review
        candidate_labels = labels

    job = HandReviewJob(1, str(document), trees_for(folders), tree_reader, {}, None)
    job.batch.connect(received_batch)
    job.stage.connect(received_stage)
    job.completed.connect(received_review)
    job.finished.connect(loop.quit)
    heartbeat.timeout.connect(beat)
    heartbeat.start()
    job.start()
    loop.exec()
    heartbeat.stop()
    app.processEvents()
    return WorkerRun(completed, candidate_labels, stages, first_result, perf_counter() - started, heartbeats)


def render_first_page(
    review: Review | None, labels: list[tuple[str, str]], tree_reader: dict[str, str]
) -> tuple[float, int]:
    started = perf_counter()
    panel = HandReviewPanel(list, tree_reader)
    if review is not None:
        panel.review = review
        panel.fill_filters_from_review(labels)
    rows = min(500, len(review.decisions)) if review is not None else 0
    rendering = perf_counter() - started
    panel.close()
    return rendering, rows


def run_case(app: QApplication, count: int, folders: list[Path], warm: bool) -> dict[str, object]:
    tree_reader = tree_reader_config()
    with tempfile.TemporaryDirectory(prefix="preflop-review-bench-") as temporary:
        document = Path(temporary) / "hands.json"
        write_document(document, count)
        worker = run_worker(app, document, folders, tree_reader)
        synchronous_reference = (
            verify_synchronous_reference(worker.review, document, folders, tree_reader)
            if worker.review is not None
            else None
        )
        rendering, rendered_rows = render_first_page(worker.review, worker.labels, tree_reader)
        return {
            "batch_size": count,
            "run_order": "subsequent run in process" if warm else "first run in process",
            "elapsed_s": round(worker.elapsed, 4),
            "synchronous_reference_s": None if synchronous_reference is None else round(synchronous_reference, 4),
            "first_useful_result_s": None if worker.first_result is None else round(worker.first_result, 4),
            "decisions_per_s": round(count / worker.elapsed, 1) if worker.elapsed else 0,
            "gui_heartbeat_ticks": worker.heartbeats,
            "stages_s": {name: round(duration, 4) for name, duration in worker.stages.items()},
            "first_page_render_s": round(rendering, 4),
            "rendered_rows": rendered_rows,
            "peak_process_rss_mb": None if peak_rss_mb() is None else round(peak_rss_mb() or 0, 1),
        }


def measure_cancellation(app: QApplication, folders: list[Path]) -> float | None:
    """Cancel after the first delivered batch and time until the worker acknowledges it."""
    config = ConfigParser()
    config.read(REPO / "preflop_advisor" / "config.ini", encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="preflop-review-cancel-") as temporary:
        document = Path(temporary) / "hands.json"
        document.write_text(
            json.dumps(
                {
                    "version": 1,
                    "schema": "fpdb-3/preflop-hand-review",
                    "hands": [raw_hand(index, distinct_nodes=True) for index in range(10_000)],
                }
            ),
            encoding="utf-8",
        )
        loop = QEventLoop()
        requested: float | None = None
        acknowledged: float | None = None
        job = HandReviewJob(1, str(document), trees_for(folders), dict(config.items("TreeReader")), {}, None)

        def cancel_after_batch(*_args: object) -> None:
            nonlocal requested
            if requested is None:
                requested = perf_counter()
                job.requestInterruption()

        def canceled(_request_id: int) -> None:
            nonlocal acknowledged
            acknowledged = perf_counter()
            loop.quit()

        job.batch.connect(cancel_after_batch)
        job.cancelled.connect(canceled)
        job.failed.connect(lambda *_args: loop.quit())
        job.finished.connect(loop.quit)
        job.start()
        loop.exec()
        job.wait()
        app.processEvents()
        if requested is None or acknowledged is None:
            return None
        return round(acknowledged - requested, 4)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree-folder", type=Path, action="append", default=[])
    parser.add_argument("--counts", type=int, nargs="+", default=list(COUNTS))
    args = parser.parse_args()
    folders = args.tree_folder or [DEFAULT_TREE]
    missing = [str(folder) for folder in folders if not folder.exists()]
    if missing:
        parser.error("tree folder(s) not found: " + ", ".join(missing))
    app = cast(QApplication, QApplication.instance())
    if app is None:
        app = QApplication([])
    results = []
    for warm in (False, True):
        for count in args.counts:
            results.append(run_case(app, count, folders, warm))
    cancellation_latency = measure_cancellation(app, folders)
    print(
        json.dumps(
            {
                "machine": platform.platform(),
                "processor": platform.processor() or "unknown",
                "python": platform.python_version(),
                "simulations": [str(folder) for folder in folders],
                "note": "OS filesystem cache is not flushed; each run rebuilds providers in this process.",
                "cancel_latency_after_first_100_decisions_s": cancellation_latency,
                "runs": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
