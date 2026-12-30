"""Published cache construction must coordinate independent processes."""

import multiprocessing
import os
import sqlite3
from pathlib import Path

from preflop_advisor.strategy_generation import current_generation, publish_generation, verify_generation


def _read_published_cache(generation, markers, ready, start, results):
    from preflop_advisor.sqlite_store import TreeStore

    original_build = TreeStore.build

    def counted_build(store, fingerprint):
        (Path(markers) / str(os.getpid())).write_text("build", encoding="ascii")
        return original_build(store, fingerprint)

    TreeStore.build = counted_build
    ready.put(os.getpid())
    if not start.wait(30):
        results.put(("error", "start timeout"))
        return
    store = None
    try:
        store = TreeStore(generation, ".rng")
        store.ensure_ready()
        results.put(("ok", store.db_path, store.lookup_hand("0.rng", "(3K)(4A)")))
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        results.put(("error", repr(error)))
    finally:
        if store is not None:
            store.close()


def test_published_cache_builds_once_across_spawned_processes(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    publish_generation(
        source,
        repository,
        context={"game": "PLO4", "seats": 2, "stack_bb": 100},
        provenance={"format": "Monker .rng", "source": "synthetic-process-test"},
    )
    generation = current_generation(repository)
    original = verify_generation(generation)
    markers = tmp_path / "builds"
    markers.mkdir()
    context = multiprocessing.get_context("spawn")
    ready, results, start = context.Queue(), context.Queue(), context.Event()
    workers = [
        context.Process(target=_read_published_cache, args=(str(generation), str(markers), ready, start, results))
        for _ in range(4)
    ]
    try:
        for worker in workers:
            worker.start()
        assert len({ready.get(timeout=30) for _ in workers}) == len(workers)
        start.set()
        readings = [results.get(timeout=60) for _ in workers]
        for worker in workers:
            worker.join(timeout=30)
            assert worker.exitcode == 0
        assert all(row[0] == "ok" for row in readings), readings
        assert len({row[1] for row in readings}) == 1
        assert all(row[2] == (0.25, -100.0) for row in readings)
        assert Path(readings[0][1]).is_relative_to(repository / "cache")
        assert len(list(markers.iterdir())) == 1
        assert verify_generation(generation) == original
        assert {path.name for path in generation.iterdir()} == {"0.rng", "generation.json"}
    finally:
        start.set()
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
            if worker.pid is not None:
                worker.join(timeout=10)
        ready.close()
        results.close()
