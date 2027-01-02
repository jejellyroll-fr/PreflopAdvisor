"""The optional SQLite hand store.

The store answers the same question as reading a range file, so the tests that matter are
the ones crossing the two: same hand, same values, whichever path served it. The rest
covers what a database adds that a file does not have -- going stale, being unwritable,
being half-written.
"""

import inspect
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import cast

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.hand_convert_helper import normalize_monker_hand
from preflop_advisor.monker_provider import MonkerRangeProvider
from preflop_advisor.path_identity import canonical_resource_path
from preflop_advisor.strategy import Node
from preflop_advisor.tree_reader_helpers import ActionProcessor, clear_cache

from .conftest import REFERENCE_HAND, REFERENCE_HAND_MONKER

HU_POSITIONS = ["SB", "BB"]


@pytest.fixture(autouse=True)
def isolated_stores():
    """No store or cache survives into the next test."""
    sqlite_store.clear_stores()
    sqlite_store.set_progress_factory(None)
    clear_cache()
    yield
    sqlite_store.clear_stores()
    sqlite_store.set_progress_factory(None)
    clear_cache()


@pytest.fixture
def small_tree(tmp_path):
    """A two-node tree small enough to assert on, written the canonical way."""
    folder = tmp_path / "small"
    folder.mkdir()
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100.0\nAAAA\n1.0;4000.0\n")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.75;1500.0\n")
    return str(folder)


def database_of(folder):
    return os.path.join(folder, sqlite_store.DB_NAME)


# --------------------------------------------------------------------------------------
# Building and querying
# --------------------------------------------------------------------------------------


def test_the_database_is_built_next_to_the_ranges_on_first_use(small_tree):
    assert not os.path.exists(database_of(small_tree))

    store = sqlite_store.get_store(small_tree, ".rng")

    assert os.path.isfile(database_of(small_tree))
    assert store.has_file("0.rng")
    assert store.has_file("2.rng")
    assert not store.has_file("40100.rng")


def test_equivalent_directory_spellings_share_store_and_invalidation(small_tree):
    store = sqlite_store.get_store(small_tree, ".rng")

    assert store is sqlite_store.get_store(small_tree + os.sep, ".rng")
    assert len(sqlite_store._STORES) == 1
    sqlite_store.forget(small_tree + os.sep, expected_store=store)
    assert not store.is_open


def test_idle_folder_locks_are_pruned_and_open_store_registry_is_bounded(small_tree, tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(sqlite_store, "_MAX_OPEN_STORES", 2)
    folders = [Path(small_tree)]
    for index in range(2):
        destination = tmp_path / f"tree-{index}"
        shutil.copytree(small_tree, destination)
        folders.append(destination)

    stores = [sqlite_store.get_store(str(folder), ".rng") for folder in folders]

    assert all(store is not None for store in stores)
    assert len(sqlite_store._STORES) == 2
    assert not stores[0].is_open
    assert all(store.is_open for store in stores[1:])
    assert sqlite_store._FOLDER_LOCKS == {}
    assert sqlite_store._FOLDER_LOCK_USERS == {}


def test_failed_folder_registry_is_bounded(small_tree, tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(sqlite_store, "_MAX_FAILED_FOLDERS", 2)

    def fail_build(_store):
        raise OSError("synthetic build failure")

    monkeypatch.setattr(sqlite_store.TreeStore, "ensure_ready", fail_build)
    folders = [Path(small_tree)]
    for index in range(2):
        destination = tmp_path / f"failed-tree-{index}"
        shutil.copytree(small_tree, destination)
        folders.append(destination)

    assert all(sqlite_store.get_store(str(folder), ".rng") is None for folder in folders)
    assert len(sqlite_store._FAILED) == 2
    assert sqlite_store._FOLDER_EPOCHS == {}


def test_a_hand_comes_back_with_its_frequency_and_ev(small_tree):
    store = sqlite_store.get_store(small_tree, ".rng")

    assert store.lookup_hand("2.rng", REFERENCE_HAND_MONKER) == pytest.approx((0.75, 1500.0))
    assert store.lookup_hand("0.rng", normalize_monker_hand("AAAA")) == pytest.approx((1.0, 4000.0))


def test_a_reader_dropping_an_old_store_keeps_the_new_generation(tmp_path, tree_configs):
    """An old reader's fallback must not remove the store opened after re-export."""
    import shutil

    folder = tmp_path / "versioned-tree"
    shutil.copytree(
        "ranges/HU-100bb-with-limp",
        folder,
        ignore=shutil.ignore_patterns(sqlite_store.DB_NAME, f"{sqlite_store.DB_NAME}.*"),
    )
    files = {"folder": str(folder), "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"}
    processor_a = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs) | {"usedatabase": "yes"})
    store_v1 = processor_a.store
    assert store_v1 is not None

    range_file = folder / "0.rng"
    range_file.write_text(range_file.read_text() + "\n")
    processor_b = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs) | {"usedatabase": "yes"})
    store_v2 = processor_b.store
    assert store_v2 is not None
    assert store_v2 is not store_v1

    # V1 was closed by the rebuild. Its reader falls back and must conditionally forget
    # only V1; the current V2 stays registered and open.
    processor_a.get_results(REFERENCE_HAND, [], "SB")

    assert sqlite_store.get_store(str(folder), ".rng") is store_v2
    assert store_v2.lookup_hand("0.rng", REFERENCE_HAND_MONKER) is not None


def test_one_decision_never_mixes_sqlite_and_file_generations(small_tree, tree_configs, monkeypatch):
    """A rebuild between actions must not combine old SQLite rows with new files."""
    (Path(small_tree) / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100\n")
    (Path(small_tree) / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.75;1500\n")
    files = {"folder": small_tree, "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"}
    configs = dict(tree_configs) | {"usedatabase": "yes"}
    processor_a = ActionProcessor(HU_POSITIONS, dict(files), configs)
    assert processor_a.store is not None
    first_read_done = threading.Event()
    continue_read = threading.Event()
    store = processor_a.store
    original_connection = store._conn
    assert original_connection is not None

    class PausingConnection:
        def __init__(self):
            self.reads = 0

        def execute(self, statement, parameters=()):
            self.reads += 1
            if self.reads == 1:
                first_read_done.set()
                assert continue_read.wait(timeout=5)
            return original_connection.execute(statement, parameters)

        def close(self):
            original_connection.close()

    store._conn = PausingConnection()
    close_started = threading.Event()
    real_close = store.close

    def observe_close():
        close_started.set()
        real_close()

    monkeypatch.setattr(store, "close", observe_close)
    with ThreadPoolExecutor(max_workers=2) as executor:
        decision = executor.submit(processor_a.get_results, REFERENCE_HAND, [], "SB")
        assert first_read_done.wait(timeout=5)
        (Path(small_tree) / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.67;-1\n")
        (Path(small_tree) / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n")
        rebuild = executor.submit(ActionProcessor, HU_POSITIONS, dict(files), configs)
        assert close_started.wait(timeout=5)
        acquired = store._conn_lock.acquire(blocking=False)
        if acquired:
            store._conn_lock.release()
        assert not acquired
        continue_read.set()
        result = decision.result(timeout=5)
        processor_b = rebuild.result(timeout=5)
        assert processor_b.store is not None

    # The source changed while the cache was being read. The entire result
    # must come from the new files, even if the old connection stayed open.
    assert result == [["Fold", 0.67, -1.0], ["RaisePot", 0.33, 12.0]]


def test_sqlite_node_index_refreshes_after_actions_change(small_tree, tree_configs):
    (Path(small_tree) / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100\n")
    (Path(small_tree) / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.75;1500\n")
    files = {"folder": small_tree, "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"}
    configs = dict(tree_configs) | {"usedatabase": "yes"}
    old_processor = ActionProcessor(HU_POSITIONS, dict(files), configs)

    (Path(small_tree) / "2.rng").unlink()
    (Path(small_tree) / "1.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.5;400\n")
    old_result = old_processor.get_results(REFERENCE_HAND, [], "SB")
    new_processor = ActionProcessor(HU_POSITIONS, dict(files), configs)

    expected = [
        ["Fold", 0.25, -100.0],
        ["Call", 0.5, 400.0],
    ]
    assert old_result == expected
    assert new_processor.get_results(REFERENCE_HAND, [], "SB") == expected


def test_closed_store_fallback_discards_old_memory_cache_and_retries_whole_decision(
    small_tree, tree_configs, monkeypatch
):
    """A cache warmed on V1 cannot leak into a V2 file fallback."""
    (Path(small_tree) / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100\n")
    (Path(small_tree) / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.75;1500\n")
    files = {"folder": small_tree, "sb": 50, "bb": 100, "game": "PLO", "infos": "no Rake"}
    file_processor = ActionProcessor(HU_POSITIONS, dict(files), tree_configs)
    assert file_processor.get_results(REFERENCE_HAND, [], "SB") == [
        ["Fold", 0.25, -100.0],
        ["RaisePot", 0.75, 1500.0],
    ]
    processor = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs) | {"usedatabase": "yes"})
    assert processor.store is not None
    store = processor.store

    def closed_store(_requests):
        raise sqlite3.ProgrammingError("synthetic closed generation")

    monkeypatch.setattr(store, "lookup_hands", closed_store)
    real_read = processor.read_hand_from_files
    first_file_read = threading.Event()
    export_v2 = threading.Event()
    writes = 0

    def replace_ranges_after_first_read(hand, action_sequence):
        nonlocal writes
        row = real_read(hand, action_sequence)
        writes += 1
        if writes == 1:
            first_file_read.set()
            assert export_v2.wait(timeout=5)
            (Path(small_tree) / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.67;-1\n")
            (Path(small_tree) / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n")
        return row

    monkeypatch.setattr(processor, "read_hand_from_files", replace_ranges_after_first_read)
    with ThreadPoolExecutor(max_workers=1) as executor:
        decision = executor.submit(processor.get_results, REFERENCE_HAND, [], "SB")
        assert first_file_read.wait(timeout=5)
        export_v2.set()
        result = decision.result(timeout=5)

    assert result == [["Fold", 0.67, -1.0], ["RaisePot", 0.33, 12.0]]


def test_memory_cache_invalidates_ev_when_frequency_is_unchanged(small_tree, tree_configs):
    from preflop_advisor.tree_reader_helpers import NORMALIZED_CACHE

    monker2_hand = "(4A)(3K)"
    (Path(small_tree) / "0.rng").write_text(f"{monker2_hand}\n0.25;-100\n")
    (Path(small_tree) / "2.rng").write_text(f"{monker2_hand}\n0.75;1500\n")
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, tree_configs)

    first = processor.get_results(REFERENCE_HAND, [], "SB")
    assert NORMALIZED_CACHE
    (Path(small_tree) / "0.rng").write_text(f"{monker2_hand}\n0.25;100\n")
    second = processor.get_results(REFERENCE_HAND, [], "SB")

    assert first[0] == ["Fold", 0.25, -100.0]
    assert second[0] == ["Fold", 0.25, 100.0]


def test_file_only_processor_refreshes_its_action_index_after_add_and_delete(small_tree, tree_configs):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, tree_configs)
    assert [row[0] for row in processor.get_results(REFERENCE_HAND, [], "SB")] == ["Fold", "RaisePot"]

    (Path(small_tree) / "1.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.5;400\n")
    assert [row[0] for row in processor.get_results(REFERENCE_HAND, [], "SB")] == [
        "Fold",
        "Call",
        "RaisePot",
    ]
    (Path(small_tree) / "2.rng").unlink()
    assert [row[0] for row in processor.get_results(REFERENCE_HAND, [], "SB")] == ["Fold", "Call"]


def test_concurrent_file_decisions_use_local_node_snapshots(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, tree_configs)
    real_read = processor.read_hand_from_files
    first_read_done = threading.Event()
    continue_read = threading.Event()
    pause_this_thread = threading.local()

    def pause_one_decision(hand, action_sequence):
        row = real_read(hand, action_sequence)
        if getattr(pause_this_thread, "enabled", False):
            pause_this_thread.enabled = False
            first_read_done.set()
            assert continue_read.wait(timeout=5)
        return row

    monkeypatch.setattr(processor, "read_hand_from_files", pause_one_decision)

    def old_generation_decision():
        pause_this_thread.enabled = True
        return processor.get_results(REFERENCE_HAND, [], "SB")

    with ThreadPoolExecutor(max_workers=1) as executor:
        old_decision = executor.submit(old_generation_decision)
        assert first_read_done.wait(timeout=5)
        (Path(small_tree) / "1.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.5;400\n")
        new_generation = processor.get_results(REFERENCE_HAND, [], "SB")
        continue_read.set()
        old_generation = old_decision.result(timeout=5)

    expected = [["Fold", 0.25, -100.0], ["Call", 0.5, 400.0], ["RaisePot", 0.75, 1500.0]]
    assert new_generation == expected
    assert old_generation == expected


def test_concurrent_file_reads_and_cache_clears_are_safe(small_tree, tree_configs):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, tree_configs)
    workers = 6
    ready = threading.Barrier(workers + 1)

    def read_repeatedly():
        ready.wait(timeout=5)
        return [processor.get_results(REFERENCE_HAND, [], "SB") for _ in range(20)]

    def clear_repeatedly():
        ready.wait(timeout=5)
        for _ in range(20):
            clear_cache()

    with ThreadPoolExecutor(max_workers=workers + 1) as executor:
        readers = [executor.submit(read_repeatedly) for _ in range(workers)]
        clearer = executor.submit(clear_repeatedly)
        assert clearer.result(timeout=10) is None
        results = [future.result(timeout=10) for future in readers]

    expected = [["Fold", 0.25, -100.0], ["RaisePot", 0.75, 1500.0]]
    assert all(decision == expected for batch in results for decision in batch)


def test_unstable_file_fallback_is_explicitly_unavailable(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, tree_configs)
    real_read = processor.read_hand_from_files
    reads = 0

    def keep_changing_ranges(hand, action_sequence):
        nonlocal reads
        row = real_read(hand, action_sequence)
        reads += 1
        # Windows can retain the same modification timestamp across rapid writes.
        # Change the file size as well so every read observes a new generation.
        (Path(small_tree) / "0.rng").write_text(
            f"{REFERENCE_HAND_MONKER}\n0.25;{-100 if reads % 2 else -200}\n" + " " * reads
        )
        return row

    monkeypatch.setattr(processor, "read_hand_from_files", keep_changing_ranges)

    assert processor.get_results(REFERENCE_HAND, [], "SB") == []
    assert reads == 6
    assert processor.last_diagnostic == "Range files did not stabilize; this decision is unavailable."


def test_exhausted_reads_without_a_specific_diagnostic_fail_closed(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    attempts = []

    def unavailable(*args):
        attempts.append(args)
        return False, []

    monkeypatch.setattr(processor, "_read_file_decision", unavailable)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert len(attempts) == 3
    assert processor.last_diagnostic == "Range files did not stabilize; this decision is unavailable."


@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_partially_reexported_distribution_is_unavailable_until_complete(small_tree, tree_configs, use_database):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100\n", encoding="utf-8")
    # Simulate a paused export after only the raise action has advanced to V2.
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n", encoding="utf-8")
    configs = dict(tree_configs) | {"usedatabase": use_database}
    partial_reader = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, configs)

    # Low-level reads retain partial/weight data for diagnostics and compatibility.
    assert partial_reader.get_results(REFERENCE_HAND, [], "SB") == [
        ["Fold", 0.25, -100.0],
        ["RaisePot", 0.33, 12.0],
    ]
    assert partial_reader.last_diagnostic is None

    # Consumers that may score ask for a complete distribution and fail closed.
    assert partial_reader.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "sum to 0.58" in (partial_reader.last_diagnostic or "")

    # Once every action file belongs to V2, a new reader publishes the complete vector.
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.67;-1\n", encoding="utf-8")
    complete_reader = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, configs)

    assert complete_reader.get_results(REFERENCE_HAND, [], "SB") == [
        ["Fold", 0.67, -1.0],
        ["RaisePot", 0.33, 12.0],
    ]
    assert complete_reader.last_diagnostic is None


@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_live_reader_rechecks_source_after_partial_reexport(small_tree, tree_configs, use_database):
    folder = Path(small_tree)
    processor = ActionProcessor(
        HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": use_database}
    )
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n", encoding="utf-8")
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "sum to 0.58" in (processor.last_diagnostic or "")
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.67;-1\n", encoding="utf-8")
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == [
        ["Fold", 0.67, -1.0],
        ["RaisePot", 0.33, 12.0],
    ]


def test_sqlite_discards_decision_when_source_changes_during_lookup(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    assert processor.store is not None
    original = processor.store.lookup_hands

    def changed(requests):
        rows = original(requests)
        (Path(small_tree) / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n", encoding="utf-8")
        return rows

    monkeypatch.setattr(processor.store, "lookup_hands", changed)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "sum to 0.58" in (processor.last_diagnostic or "")


def test_explicit_sqlite_decision_checks_only_its_candidate_files(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    assert processor.store is not None

    def unexpected_scan(*_args):
        raise AssertionError("An explicit decision should not fingerprint the entire tree")

    monkeypatch.setattr(sqlite_store, "tree_fingerprint", unexpected_scan)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)


@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_live_reader_detects_same_size_rewrite_with_restored_mtime(small_tree, tree_configs, use_database):
    folder = Path(small_tree)
    path = folder / "0.rng"
    path.write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100\n", encoding="utf-8")
    processor = ActionProcessor(
        HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": use_database}
    )
    assert processor.get_results(REFERENCE_HAND, [], "SB")[0] == ["Fold", 0.25, -100.0]
    original = path.stat()
    path.write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-200\n", encoding="utf-8")
    deadline = time.monotonic() + 3
    while True:
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        if path.stat().st_ctime_ns != original.st_ctime_ns:
            break
        if time.monotonic() >= deadline:
            pytest.skip("Filesystem does not expose a changing ctime for in-place writes")
        time.sleep(0.01)
    assert path.stat().st_size == original.st_size
    assert processor.get_results(REFERENCE_HAND, [], "SB")[0] == ["Fold", 0.25, -200.0]


def test_provider_exposes_partial_distribution_diagnostic_without_inventing_fold(small_tree, tree_configs):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;-100\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n", encoding="utf-8")
    provider = MonkerRangeProvider(
        {"folder": small_tree, "plrs": 2, "game": "PLO", "bb": 100},
        dict(tree_configs) | {"usedatabase": "no"},
    )

    assert provider.strategy(Node(hero="SB", path=()), REFERENCE_HAND) == ()
    assert "sum to 0.58" in (provider.last_diagnostic or "")


@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_missing_action_row_cannot_be_scored_even_when_present_frequencies_sum_to_one(
    small_tree, tree_configs, use_database
):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n1.0;-100\n", encoding="utf-8")
    (folder / "2.rng").write_text("AAAA\n1.0;12\n", encoding="utf-8")
    provider = MonkerRangeProvider(
        {"folder": small_tree, "plrs": 2, "game": "PLO", "bb": 100},
        dict(tree_configs) | {"usedatabase": use_database},
    )

    raw = provider.processor.get_results(REFERENCE_HAND, [], "SB")
    assert raw[0] == ["Fold", 1.0, -100.0]
    assert any(not row[0] for row in raw)
    assert provider.strategy(Node(hero="SB", path=()), REFERENCE_HAND) == ()
    assert "Missing hand rows" in (provider.last_diagnostic or "")
    assert f"source={small_tree}" in (provider.last_diagnostic or "")
    assert "Fold=0.rng" in (provider.last_diagnostic or "")
    assert "RaisePot=2.rng" in (provider.last_diagnostic or "")


@pytest.mark.parametrize("frequency", ["-0.001", "1.001", "nan", "inf"])
def test_out_of_bounds_action_frequency_is_unavailable(small_tree, tree_configs, frequency):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n{frequency};-100\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.0;12\n", encoding="utf-8")
    processor = ActionProcessor(
        HU_POSITIONS,
        {"folder": small_tree},
        dict(tree_configs) | {"usedatabase": "yes"},
    )

    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "Action Fold has an invalid frequency" in (processor.last_diagnostic or "")


@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_frequency_bounds_are_inclusive_for_complete_distributions(small_tree, tree_configs, use_database):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.0;-100\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n1.0;12\n", encoding="utf-8")
    processor = ActionProcessor(
        HU_POSITIONS,
        {"folder": small_tree},
        dict(tree_configs) | {"usedatabase": use_database},
    )

    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == [
        ["Fold", 0.0, -100.0],
        ["RaisePot", 1.0, 12.0],
    ]
    assert processor.last_diagnostic is None


@pytest.mark.parametrize(
    ("fold_frequency", "raise_frequency", "is_valid"),
    [
        ("0.995", "0.0", True),
        ("1.0", "0.005", True),
        ("0.9949", "0.0", False),
        ("1.0", "0.0051", False),
    ],
)
def test_frequency_sum_tolerance_is_inclusive_at_decimal_boundary(
    small_tree, tree_configs, fold_frequency, raise_frequency, is_valid
):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n{fold_frequency};-100\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n{raise_frequency};12\n", encoding="utf-8")
    processor = ActionProcessor(
        HU_POSITIONS,
        {"folder": small_tree},
        dict(tree_configs) | {"usedatabase": "no"},
    )

    results = processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    if is_valid:
        assert [row[1] for row in results] == [float(fold_frequency), float(raise_frequency)]
        assert processor.last_diagnostic is None
    else:
        assert results == []
        assert "sum to" in (processor.last_diagnostic or "")


@pytest.mark.parametrize("frequency", ["0.25", "0.0"])
@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_non_finite_ev_is_not_confused_with_an_omitted_ev(small_tree, tree_configs, frequency, use_database):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n{frequency};nan\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.75;12\n", encoding="utf-8")
    processor = ActionProcessor(
        HU_POSITIONS,
        {"folder": small_tree},
        dict(tree_configs) | {"usedatabase": use_database},
    )

    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "non-finite EV" in (processor.last_diagnostic or "")


def test_a_hand_the_file_does_not_hold_reads_as_missing(small_tree):
    store = sqlite_store.get_store(small_tree, ".rng")

    assert store.lookup_hand("2.rng", "AAAA") is None
    assert store.lookup_hand("nope.rng", REFERENCE_HAND_MONKER) is None


def test_simultaneous_readers_can_share_the_cached_connection(small_tree):
    """The process-wide store is also read by worker threads."""
    store = sqlite_store.get_store(small_tree, ".rng")
    reader_count = 8
    ready = threading.Barrier(reader_count + 1)

    def read():
        ready.wait(timeout=5)
        return store.lookup_hand("2.rng", REFERENCE_HAND_MONKER)

    with ThreadPoolExecutor(max_workers=reader_count) as executor:
        readers = [executor.submit(read) for _ in range(reader_count)]
        ready.wait(timeout=5)
        results = [reader.result(timeout=5) for reader in readers]
    assert results == [(0.75, 1500.0)] * reader_count


def test_close_waits_for_a_lookup_on_another_thread(small_tree):
    """Invalidation cannot close SQLite while a worker is using its connection."""
    store = sqlite_store.get_store(small_tree, ".rng")
    connection = store._conn
    lookup_entered = threading.Event()
    allow_lookup = threading.Event()
    close_lock_attempted = threading.Event()
    close_finished = threading.Event()
    results = []

    class BlockingConnection:
        def execute(self, *args, **kwargs):
            lookup_entered.set()
            assert allow_lookup.wait(timeout=5)
            return connection.execute(*args, **kwargs)

        def close(self):
            connection.close()

    class TrackingLock:
        def __init__(self):
            self.lock = threading.RLock()

        def __enter__(self):
            if threading.current_thread().name == "close-worker":
                close_lock_attempted.set()
            self.lock.acquire()
            return self

        def __exit__(self, *args):
            self.lock.release()

    store._conn = cast(sqlite3.Connection, BlockingConnection())
    store._conn_lock = TrackingLock()
    reader = threading.Thread(target=lambda: results.append(store.lookup_hand("2.rng", REFERENCE_HAND_MONKER)))
    reader.start()
    assert lookup_entered.wait(timeout=5)

    def close_store():
        store.close()
        close_finished.set()

    closer = threading.Thread(target=close_store, name="close-worker")
    closer.start()
    assert close_lock_attempted.wait(timeout=5)
    assert not close_finished.is_set()

    allow_lookup.set()
    reader.join(timeout=5)
    closer.join(timeout=5)

    assert not reader.is_alive()
    assert not closer.is_alive()
    assert results == [(0.75, 1500.0)]
    assert close_finished.is_set()
    with pytest.raises(sqlite3.ProgrammingError, match="store.*closed"):
        store.lookup_hand("2.rng", REFERENCE_HAND_MONKER)


def test_simultaneous_open_for_one_folder_builds_one_store(small_tree, monkeypatch):
    first_build_entered = threading.Event()
    allow_first_build = threading.Event()
    second_lock_attempted = threading.Event()
    build_count = 0
    count_lock = threading.Lock()
    real_ensure_ready = sqlite_store.TreeStore.ensure_ready

    def ensure_ready(store):
        nonlocal build_count
        with count_lock:
            build_count += 1
            first = build_count == 1
        if first:
            first_build_entered.set()
            assert allow_first_build.wait(timeout=5)
        real_ensure_ready(store)

    class TrackingLock:
        def __init__(self):
            self.lock = threading.RLock()

        def __enter__(self):
            if threading.current_thread().name == "second-store-request":
                second_lock_attempted.set()
            self.lock.acquire()
            return self

        def __exit__(self, *args):
            self.lock.release()

    monkeypatch.setattr(sqlite_store.TreeStore, "ensure_ready", ensure_ready)
    folder_key = canonical_resource_path(small_tree)
    sqlite_store._FOLDER_LOCKS[folder_key] = TrackingLock()
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(sqlite_store.get_store, small_tree, ".rng")
            assert first_build_entered.wait(timeout=5)

            def open_second():
                threading.current_thread().name = "second-store-request"
                return sqlite_store.get_store(small_tree, ".rng")

            second = executor.submit(open_second)
            assert second_lock_attempted.wait(timeout=5)
            assert build_count == 1
            allow_first_build.set()
            store_a = first.result(timeout=5)
            store_b = second.result(timeout=5)
    finally:
        allow_first_build.set()
        sqlite_store._FOLDER_LOCKS.pop(folder_key, None)

    assert store_a is store_b
    assert build_count == 1


def test_simultaneous_builds_for_different_folders_do_not_serialize_globally(small_tree, tmp_path, monkeypatch):
    import shutil

    second_folder = tmp_path / "other-tree"
    shutil.copytree(small_tree, second_folder)
    both_building = threading.Barrier(2)
    real_ensure_ready = sqlite_store.TreeStore.ensure_ready

    def ensure_ready(store):
        both_building.wait(timeout=5)
        real_ensure_ready(store)

    monkeypatch.setattr(sqlite_store.TreeStore, "ensure_ready", ensure_ready)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(sqlite_store.get_store, small_tree, ".rng")
        second = executor.submit(sqlite_store.get_store, str(second_folder), ".rng")
        store_a = first.result(timeout=10)
        store_b = second.result(timeout=10)

    assert store_a is not None
    assert store_b is not None
    assert store_a.folder != store_b.folder


def test_clear_during_a_build_prevents_late_store_publication(small_tree, monkeypatch):
    build_entered = threading.Event()
    allow_build = threading.Event()
    real_ensure_ready = sqlite_store.TreeStore.ensure_ready
    built_stores = []

    def ensure_ready(store):
        built_stores.append(store)
        build_entered.set()
        assert allow_build.wait(timeout=5)
        real_ensure_ready(store)

    monkeypatch.setattr(sqlite_store.TreeStore, "ensure_ready", ensure_ready)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(sqlite_store.get_store, small_tree, ".rng")
        assert build_entered.wait(timeout=5)
        sqlite_store.clear_stores()
        allow_build.set()
        assert result.result(timeout=5) is None

    assert len(built_stores) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="store.*closed"):
        built_stores[0].lookup_hand("2.rng", REFERENCE_HAND_MONKER)


def test_cache_hit_after_clear_does_not_return_the_detached_store(small_tree, monkeypatch):
    """A cache hit revalidates registry identity after a concurrent clear."""
    cached = sqlite_store.get_store(small_tree, ".rng")
    assert cached is not None
    fingerprint_read = threading.Event()
    allow_fingerprint = threading.Event()

    class PausingStore:
        @property
        def _cache_manifest_digest(self):
            return cached._cache_manifest_digest

        @property
        def fingerprint(self):
            fingerprint_read.set()
            assert allow_fingerprint.wait(timeout=5)
            return cached.fingerprint

        @property
        def is_open(self):
            return cached.is_open

        def close(self):
            cached.close()

    detached = PausingStore()
    folder_key = canonical_resource_path(small_tree)
    with sqlite_store._REGISTRY_LOCK:
        sqlite_store._STORES[folder_key] = detached

    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(sqlite_store.get_store, small_tree, ".rng")
        assert fingerprint_read.wait(timeout=5)
        sqlite_store.clear_stores()
        allow_fingerprint.set()
        replacement = result.result(timeout=5)

    assert replacement is not None
    assert replacement is not detached
    assert replacement.is_open
    assert replacement.lookup_hand("2.rng", REFERENCE_HAND_MONKER) is not None


def test_concurrent_direct_builds_use_distinct_temporary_files(small_tree, monkeypatch):
    build_barrier = threading.Barrier(2)
    ingested = set()
    ingested_lock = threading.Lock()
    temporary_paths = []
    publications = []
    original_ingest = sqlite_store.TreeStore._ingest
    original_mkstemp = sqlite_store.tempfile.mkstemp
    original_replace = sqlite_store.os.replace

    def record_mkstemp(*args, **kwargs):
        descriptor, path = original_mkstemp(*args, **kwargs)
        temporary_paths.append(path)
        return descriptor, path

    def synchronize_first_ingest(store, conn, path):
        with ingested_lock:
            first_for_store = id(store) not in ingested
            ingested.add(id(store))
        if first_for_store:
            build_barrier.wait(timeout=5)
        original_ingest(store, conn, path)

    def record_replace(source, destination):
        publications.append(destination)
        return original_replace(source, destination)

    monkeypatch.setattr(sqlite_store.tempfile, "mkstemp", record_mkstemp)
    monkeypatch.setattr(sqlite_store.TreeStore, "_ingest", synchronize_first_ingest)
    monkeypatch.setattr(sqlite_store.os, "replace", record_replace)
    stores = [sqlite_store.TreeStore(small_tree, ".rng") for _ in range(2)]
    fingerprint = sqlite_store.tree_fingerprint(small_tree, ".rng")
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [executor.submit(store.build, fingerprint) for store in stores]
        assert [result.result(timeout=10) for result in results] == [True, True]

    assert len(temporary_paths) == 2
    assert len(set(temporary_paths)) == 2
    assert [os.path.normcase(path) for path in publications] == [os.path.normcase(database_of(small_tree))]
    assert not os.path.exists(database_of(small_tree) + ".tmp")
    assert not list(Path(small_tree).glob(".preflop.db.*.tmp"))


def test_reentrant_store_request_during_progress_uses_file_fallback(small_tree):
    nested_results = []

    class ReentrantProgress:
        def __init__(self, folder, total):
            self.folder = folder

        def update(self, done, total):
            nested_results.append(sqlite_store.get_store(self.folder, ".rng"))

        def close(self):
            pass

    sqlite_store.set_progress_factory(ReentrantProgress)
    try:
        store = sqlite_store.get_store(small_tree, ".rng")
    finally:
        sqlite_store.set_progress_factory(None)

    assert store is not None
    assert nested_results
    assert all(result is None for result in nested_results)


def test_every_range_file_is_ingested(small_tree):
    """Not only the ones a probe run of the grid would have asked for.

    A file present on disk but absent from the database reads as a line the tree does not
    have, which is indistinguishable on screen from a line the solver never solved.
    """
    sqlite_store.get_store(small_tree, ".rng")

    with closing(sqlite3.connect(database_of(small_tree))) as conn:
        indexed = {row[0] for row in conn.execute("SELECT DISTINCT filename FROM hands")}

    assert indexed == {"0.rng", "2.rng"}


def test_a_monker_2_export_is_stored_canonically(tmp_path):
    """The ordering is resolved once, at build time, rather than on every lookup."""
    folder = tmp_path / "monker-2"
    folder.mkdir()
    (folder / "2.rng").write_text("(4A)(3K)\n0.75;1500.0\n")

    store = sqlite_store.get_store(str(folder), ".rng")

    assert store.lookup_hand("2.rng", REFERENCE_HAND_MONKER) == pytest.approx((0.75, 1500.0))


# --------------------------------------------------------------------------------------
# Staying in step with the range files
# --------------------------------------------------------------------------------------


def test_re_exported_ranges_rebuild_the_database(small_tree):
    """The failure this guards against is silence: old ranges, confidently displayed."""
    sqlite_store.get_store(small_tree, ".rng")
    sqlite_store.clear_stores()

    path = os.path.join(small_tree, "2.rng")
    with open(path, "w") as handle:
        handle.write(f"{REFERENCE_HAND_MONKER}\n0.10;-42.0\n")
    os.utime(path, (0, 10**9))  # a re-export the fingerprint has to notice

    store = sqlite_store.get_store(small_tree, ".rng")

    assert store.lookup_hand("2.rng", REFERENCE_HAND_MONKER) == pytest.approx((0.10, -42.0))


def test_an_added_range_file_rebuilds_the_database(small_tree):
    sqlite_store.get_store(small_tree, ".rng")
    sqlite_store.clear_stores()
    with open(os.path.join(small_tree, "1.rng"), "w") as handle:
        handle.write("AAAA\n0.5;1.0\n")

    store = sqlite_store.get_store(small_tree, ".rng")

    assert store.has_file("1.rng")


def test_restoring_an_older_file_rebuilds_the_database(small_tree):
    """Neither the file count nor the newest mtime moves, so both have to be looked past.

    Putting one file back from an older export is an ordinary thing to do, and it used to
    leave the database in place, serving the ranges that file no longer holds.
    """
    sqlite_store.get_store(small_tree, ".rng")
    sqlite_store.clear_stores()
    newest = max(
        os.stat(os.path.join(small_tree, name)).st_mtime_ns for name in os.listdir(small_tree) if name.endswith(".rng")
    )

    path = os.path.join(small_tree, "2.rng")
    with open(path, "w") as handle:
        handle.write(f"{REFERENCE_HAND_MONKER}\n0.99;-7.0\n")
    os.utime(path, ns=(newest - 10**9, newest - 10**9))  # older than the newest file

    store = sqlite_store.get_store(small_tree, ".rng")

    assert store.lookup_hand("2.rng", REFERENCE_HAND_MONKER) == pytest.approx((0.99, -7.0))


def test_a_re_export_is_picked_up_without_restarting(small_tree):
    """The store is held for the session, so reusing it has to be conditional.

    Re-exporting a tree while the advisor is open is an ordinary thing to do -- run the
    solver, export, switch back -- and the grid must not go on showing what the ranges
    said before.
    """
    store = sqlite_store.get_store(small_tree, ".rng")
    assert store.lookup_hand("2.rng", REFERENCE_HAND_MONKER) == pytest.approx((0.75, 1500.0))

    path = os.path.join(small_tree, "2.rng")
    with open(path, "w") as handle:
        handle.write(f"{REFERENCE_HAND_MONKER}\n0.33;12.0\n")

    reopened = sqlite_store.get_store(small_tree, ".rng")

    assert reopened.lookup_hand("2.rng", REFERENCE_HAND_MONKER) == pytest.approx((0.33, 12.0))


def test_an_export_landing_mid_build_is_not_published(small_tree, monkeypatch):
    """A build reads its files one by one, so it can straddle two exports.

    Publishing that would record half of one generation and half of the next as current,
    and the fingerprint would agree. The folder is looked at again before the rename.
    """
    monkeypatch.setattr(sqlite_store, "tree_fingerprint", lambda *args: "after the export")

    store = sqlite_store.TreeStore(small_tree, ".rng")

    assert store.build("before the export") is False
    assert not os.path.exists(database_of(small_tree))
    assert not os.path.exists(database_of(small_tree) + ".tmp")


def test_files_that_never_settle_give_no_store_rather_than_a_mixed_one(small_tree, monkeypatch):
    counter = iter(range(100))
    monkeypatch.setattr(sqlite_store, "tree_fingerprint", lambda *args: f"changing-{next(counter)}")

    assert sqlite_store.get_store(small_tree, ".rng") is None
    assert not os.path.exists(database_of(small_tree))


def test_an_untouched_tree_is_not_rebuilt(small_tree):
    sqlite_store.get_store(small_tree, ".rng")
    sqlite_store.clear_stores()
    built_at = os.stat(database_of(small_tree)).st_mtime_ns

    sqlite_store.get_store(small_tree, ".rng")

    assert os.stat(database_of(small_tree)).st_mtime_ns == built_at


def test_a_database_from_an_older_schema_is_rebuilt(small_tree, monkeypatch):
    sqlite_store.get_store(small_tree, ".rng")
    sqlite_store.clear_stores()
    monkeypatch.setattr(sqlite_store, "SCHEMA_VERSION", "999")

    store = sqlite_store.get_store(small_tree, ".rng")

    with closing(sqlite3.connect(database_of(small_tree))) as conn:
        stored = dict(conn.execute("SELECT key, value FROM meta"))
    assert stored["schema_version"] == "999"
    assert store.lookup_hand("2.rng", REFERENCE_HAND_MONKER) is not None


# --------------------------------------------------------------------------------------
# Degrading instead of failing
# --------------------------------------------------------------------------------------


def test_a_corrupt_database_is_rebuilt_rather_than_raised_on(small_tree):
    with open(database_of(small_tree), "wb") as handle:
        handle.write(b"this is not a database")

    store = sqlite_store.get_store(small_tree, ".rng")

    assert store is not None
    assert store.lookup_hand("2.rng", REFERENCE_HAND_MONKER) == pytest.approx((0.75, 1500.0))


def test_an_unwritable_folder_gives_no_store_rather_than_an_error(small_tree, monkeypatch):
    """The range files are still there, so the caller has somewhere to fall back to."""

    def refuse(*args, **kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr(sqlite_store.sqlite3, "connect", refuse)

    assert sqlite_store.get_store(small_tree, ".rng") is None


def test_a_range_file_that_cannot_be_read_aborts_the_build(small_tree, monkeypatch):
    """Skipping it would publish a database the folder disagrees with.

    The node stays visible -- it is indexed from the folder, where the file still is --
    so the line remains selectable and every lookup for it comes back empty, with a
    fingerprint recorded saying the database is current. Failing instead sends the reader
    back to the range files, which is where that node can still be read.
    """
    real_open = open

    def refuse_one(path, *args, **kwargs):
        if str(path).endswith("2.rng"):
            raise OSError("input/output error")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refuse_one)

    assert sqlite_store.get_store(small_tree, ".rng") is None
    assert not os.path.exists(database_of(small_tree))


def test_rows_are_streamed_into_the_database(small_tree):
    """A range file is not held in memory to be inserted.

    The exports this exists for run to hundreds of megabytes, and materializing one as
    Python tuples costs several times that -- the memory the database is there to save.
    """

    class Recorder:
        parameters = None

        def executemany(self, statement, parameters):
            self.parameters = parameters

    recorder = Recorder()
    store = sqlite_store.TreeStore(small_tree, ".rng")

    store._ingest(recorder, os.path.join(small_tree, "0.rng"))

    assert inspect.isgenerator(recorder.parameters)
    assert next(recorder.parameters)[0] == "0.rng"


def test_a_failed_build_is_not_attempted_again_for_the_same_tree(small_tree, monkeypatch):
    """Every grid refresh builds an ActionProcessor, and so asks for the store again.

    Retrying the build each time would re-live it in full -- minutes, on the exports this
    is for -- before falling back, once per card clicked.
    """
    attempts = []

    def fail(self, *args):
        attempts.append(self.folder)
        raise OSError("input/output error")

    monkeypatch.setattr(sqlite_store.TreeStore, "build", fail)

    assert sqlite_store.get_store(small_tree, ".rng") is None
    assert sqlite_store.get_store(small_tree, ".rng") is None
    assert sqlite_store.get_store(small_tree, ".rng") is None

    assert len(attempts) == 1


def test_a_failed_build_is_attempted_again_once_the_files_change(small_tree, monkeypatch):
    """Editing the tree is also how the cause of the failure gets fixed."""
    attempts = []

    def fail(self, *args):
        attempts.append(self.folder)
        raise OSError("input/output error")

    monkeypatch.setattr(sqlite_store.TreeStore, "build", fail)
    sqlite_store.get_store(small_tree, ".rng")

    with open(os.path.join(small_tree, "1.rng"), "w") as handle:
        handle.write("AAAA\n0.5;1.0\n")
    sqlite_store.get_store(small_tree, ".rng")

    assert len(attempts) == 2


def test_an_interrupted_build_leaves_no_database(small_tree, monkeypatch):
    """It is published by rename, so a half-filled database is never read."""

    def fail_midway(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(sqlite_store.TreeStore, "_ingest", fail_midway)

    with pytest.raises(KeyboardInterrupt):
        sqlite_store.TreeStore(small_tree, ".rng").ensure_ready()

    assert not os.path.exists(database_of(small_tree))


# --------------------------------------------------------------------------------------
# Through the reader
# --------------------------------------------------------------------------------------


def test_the_store_is_off_unless_the_configuration_asks_for_it(tmp_path, hu_tree, tree_configs):
    import shutil

    folder = tmp_path / "hu-copy"
    shutil.copytree(
        hu_tree["folder"], folder, ignore=shutil.ignore_patterns(sqlite_store.DB_NAME, f"{sqlite_store.DB_NAME}.*")
    )
    files = dict(hu_tree, folder=str(folder))
    processor = ActionProcessor(HU_POSITIONS, files, dict(tree_configs))

    assert processor.store is None
    assert not os.path.exists(database_of(processor.path))


def test_reading_through_the_store_agrees_with_reading_the_files(tmp_path, hu_tree, tree_configs):
    """The point of the whole thing: same answers, other route.

    The tree is copied so the database lands beside the copy rather than in the ranges
    tracked by the repository.
    """
    import shutil

    folder = tmp_path / "hu-copy"
    shutil.copytree(hu_tree["folder"], folder)
    files = dict(hu_tree, folder=str(folder))

    from_files = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs))
    from_store = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs) | {"usedatabase": "yes"})

    assert from_store.store is not None
    for position, actions in (("SB", []), ("BB", [("SB", "Raise")]), ("BB", [("SB", "Call")])):
        assert from_store.get_results(REFERENCE_HAND, actions, position) == from_files.get_results(
            REFERENCE_HAND, actions, position
        )


def test_synthetic_store_and_files_agree_across_nodes(synthetic_tree, tree_configs):
    """The mutation sandbox builds its own tree instead of relying on repository ranges."""
    from_files = ActionProcessor(HU_POSITIONS, dict(synthetic_tree), dict(tree_configs))
    from_store = ActionProcessor(HU_POSITIONS, dict(synthetic_tree), dict(tree_configs) | {"usedatabase": "yes"})
    assert from_store.store is not None
    for position, actions in (
        ("SB", []),
        ("BB", [("SB", "Raise")]),
        ("SB", [("SB", "Raise"), ("BB", "Raise100")]),
    ):
        expected = from_files.get_results(REFERENCE_HAND, actions, position)
        assert expected, (position, actions)
        assert from_store.get_results(REFERENCE_HAND, actions, position) == expected


def test_a_database_failing_mid_session_falls_back_to_the_range_files(tmp_path, hu_tree, tree_configs):
    """The files it was built from are still there, so a broken database costs nothing.

    Without this the sqlite3.Error escapes the reader entirely: past the range file path,
    and past the exceptions the window knows how to report.
    """
    import shutil

    folder = tmp_path / "hu-copy"
    shutil.copytree(hu_tree["folder"], folder)
    files = dict(hu_tree, folder=str(folder))

    processor = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs) | {"usedatabase": "yes"})
    expected = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs)).get_results(REFERENCE_HAND, [], "SB")

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    processor.store.lookup_hands = fail

    assert processor.get_results(REFERENCE_HAND, [], "SB") == expected
    assert processor.store is None


def test_a_progress_report_follows_the_build(small_tree, tree_configs):
    reported = []

    class Progress:
        def __init__(self, folder, total):
            reported.append(("start", folder, total))

        def update(self, done, total):
            reported.append(("update", done, total))

        def close(self):
            reported.append(("close",))

    sqlite_store.set_progress_factory(Progress)
    try:
        sqlite_store.get_store(small_tree, ".rng")
    finally:
        sqlite_store.set_progress_factory(None)

    assert reported[0] == ("start", small_tree, 2)
    assert ("update", 2, 2) in reported
    assert reported[-1] == ("close",)


def test_a_lookup_on_a_closed_store_reads_as_a_database_error(small_tree):
    """A processor keeps its store, and another one rebuilding the folder drops it.

    Left as an attribute error on a None connection, it went past the reader's fallback,
    which only knows about sqlite3 errors, and out to the window.
    """
    store = sqlite_store.get_store(small_tree, ".rng")
    sqlite_store.forget(small_tree)

    with pytest.raises(sqlite3.Error):
        store.lookup_hand("2.rng", REFERENCE_HAND_MONKER)


def test_a_reader_survives_its_store_being_dropped(tmp_path, hu_tree, tree_configs):
    """It falls back to the range files the store was built from."""
    import shutil

    folder = tmp_path / "hu-copy"
    shutil.copytree(hu_tree["folder"], folder)
    files = dict(hu_tree, folder=str(folder))
    processor = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs) | {"usedatabase": "yes"})
    expected = ActionProcessor(HU_POSITIONS, dict(files), dict(tree_configs)).get_results(REFERENCE_HAND, [], "SB")

    sqlite_store.forget(processor.path)

    assert processor.get_results(REFERENCE_HAND, [], "SB") == expected


@pytest.fixture()
def tree_with_missing_ev(tmp_path):
    """A tree holding the two shapes Monker writes when it omits an EV.

    It leaves the EV out for a hand the board makes impossible — measured at 944
    of 16432 entries on a preflop export with a board applied — and writes either
    the frequency alone or the frequency with a trailing separator.
    """
    folder = tmp_path / "gaps"
    folder.mkdir()
    (folder / "0.rng").write_text(
        f"{REFERENCE_HAND_MONKER}\n0.25;-100.0\n"
        "AAAA\n0.5\n"  # no separator at all
        "AAA2\n0.75;\n"  # separator, empty EV
        "AAA3\n1.0;4000.0\n"
    )
    return str(folder)


def test_a_hand_without_an_ev_keeps_its_frequency(tree_with_missing_ev):
    """The frequency is the data; losing it turned a played hand into a folded one."""
    store = sqlite_store.get_store(tree_with_missing_ev, ".rng")
    assert store is not None
    assert store.lookup_hand("0.rng", normalize_monker_hand("AAAA")) == (0.5, None)
    assert store.lookup_hand("0.rng", normalize_monker_hand("AAA2")) == (0.75, None)
    assert store.lookup_hand("0.rng", normalize_monker_hand("AAA3")) == (1.0, 4000.0)


def test_an_entry_without_an_ev_does_not_shift_the_pairing(tree_with_missing_ev):
    """A values line was mistaken for the next hand, dropping what followed too."""
    store = sqlite_store.get_store(tree_with_missing_ev, ".rng")
    assert store is not None
    # Every hand of the file is present, the ones after the gaps included.
    assert store.lookup_hand("0.rng", REFERENCE_HAND_MONKER) == (0.25, -100.0)
    assert store.lookup_hand("0.rng", normalize_monker_hand("AAA3")) == (1.0, 4000.0)


def test_a_null_ev_survives_the_round_trip(tree_with_missing_ev):
    """The column is nullable, so an absent EV stays absent rather than reading as zero."""
    sqlite_store.get_store(tree_with_missing_ev, ".rng")
    with closing(sqlite3.connect(database_of(tree_with_missing_ev))) as conn:
        rows = dict(conn.execute("SELECT hand, ev FROM hands WHERE filename='0.rng'"))
    assert rows[normalize_monker_hand("AAAA")] is None
    assert rows[normalize_monker_hand("AAA3")] == 4000.0


def test_empty_range_folder_is_unavailable_without_creating_a_store():
    from preflop_advisor import sqlite_store

    assert sqlite_store.get_store("", ".rng") is None
    sqlite_store.forget("")
    with pytest.raises(FileNotFoundError, match="No range folder"):
        sqlite_store.tree_fingerprint("", ".rng")


def test_batch_lookup_preserves_missing_rows(small_tree):
    store = sqlite_store.get_store(small_tree, ".rng")
    assert store is not None
    hand = normalize_monker_hand(REFERENCE_HAND_MONKER)
    rows = store.lookup_hands([("0.rng", hand), ("missing.rng", hand)])
    assert rows == [(0.25, -100.0), None]


def test_unreadable_snapshot_retries_and_preserves_cause(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, tree_configs)
    calls = []

    def unreadable(*args):
        calls.append(args)
        raise PermissionError("range access denied")

    monkeypatch.setattr(sqlite_store, "tree_fingerprint", unreadable)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert len(calls) == 3
    assert "range access denied" in (processor.last_diagnostic or "")


@pytest.mark.parametrize("recover", [False, True])
def test_post_read_fingerprint_failure_retries_without_publishing_rows(small_tree, tree_configs, monkeypatch, recover):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    fingerprint = sqlite_store.tree_fingerprint
    calls = 0

    def intermittent_fingerprint(*args):
        nonlocal calls
        calls += 1
        if calls % 2 == 0 and (not recover or calls == 2):
            raise PermissionError("post-read access denied")
        return fingerprint(*args)

    monkeypatch.setattr(sqlite_store, "tree_fingerprint", intermittent_fingerprint)
    rows = processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    if recover:
        assert calls == 4
        assert rows == [["Fold", 0.25, -100.0], ["RaisePot", 0.75, 1500.0]]
        assert processor.last_diagnostic is None
    else:
        assert calls == 6
        assert rows == []
        assert processor.last_diagnostic == "Range folder is unavailable: post-read access denied"


def test_malformed_file_action_cannot_be_hidden_by_a_complete_remaining_frequency(small_tree, tree_configs):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;bad\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n1.0;12\n", encoding="utf-8")
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "Malformed entry for Fold" in (processor.last_diagnostic or "")


def test_refreshed_file_decision_reuses_the_matching_action_index(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    (Path(small_tree) / "1.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.5;400\n", encoding="utf-8")
    scans = 0
    original_scan = processor._range_file_names
    original_sequences = processor.action_sequences_at

    def scan():
        nonlocal scans
        scans += 1
        return original_scan()

    monkeypatch.setattr(processor, "_range_file_names", scan)

    def sequences(*args, **kwargs):
        # A missing snapshot would fall back to live filesystem probes.
        assert kwargs["range_filenames"] is not None
        return original_sequences(*args, **kwargs)

    monkeypatch.setattr(processor, "action_sequences_at", sequences)
    expected = [["Fold", 0.25, -100.0], ["Call", 0.5, 400.0], ["RaisePot", 0.75, 1500.0]]
    assert processor.get_results(REFERENCE_HAND, [], "SB") == expected
    assert processor.get_results(REFERENCE_HAND, [], "SB") == expected
    assert scans == 1


@pytest.mark.parametrize("malformed", [False, True])
def test_stable_invalid_file_decision_is_not_retried(small_tree, tree_configs, monkeypatch, malformed):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.25;{'bad' if malformed else '-100'}\n")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n")
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    read = processor.read_hand_from_files
    calls = 0

    def counted(*args):
        nonlocal calls
        calls += 1
        return read(*args)

    monkeypatch.setattr(processor, "read_hand_from_files", counted)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert processor.last_diagnostic
    assert calls == (1 if malformed else 2)


def test_invalid_sqlite_distribution_does_not_retry_from_files(small_tree, tree_configs, monkeypatch):
    folder = Path(small_tree)
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\n0.33;12\n", encoding="utf-8")
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})

    def unexpected_fallback(*_args):
        pytest.fail("A stable invalid distribution must not be retried as a file read")

    monkeypatch.setattr(processor, "_read_file_decision", unexpected_fallback)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "sum to 0.58" in (processor.last_diagnostic or "")


@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_decision_uses_its_pinned_action_index(small_tree, tree_configs, monkeypatch, use_database):
    processor = ActionProcessor(
        HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": use_database}
    )
    sequences_at = processor.action_sequences_at
    observed = []

    def checked(*args, **kwargs):
        observed.append(kwargs)
        assert kwargs["node_index"] is processor._nodes
        assert kwargs["range_filenames"] == processor._file_names
        return sequences_at(*args, **kwargs)

    monkeypatch.setattr(processor, "action_sequences_at", checked)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    assert len(observed) == 1


def test_sqlite_decision_keeps_missing_action_as_placeholder(small_tree, tree_configs):
    (Path(small_tree) / "2.rng").write_text("AAAA\n1.0;12\n", encoding="utf-8")
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    assert processor.get_results(REFERENCE_HAND, [], "SB") == [["Fold", 0.25, -100.0], ["", 0.0, 0.0]]


def test_failed_store_read_forgets_only_the_failed_generation(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    store = processor.store
    assert store is not None
    forget = sqlite_store.forget
    invalidated = []

    def failed_lookup(_requests):
        raise sqlite3.OperationalError("synthetic read failure")

    def tracked_forget(folder, expected_store=None):
        invalidated.append((folder, expected_store))
        forget(folder, expected_store=expected_store)

    monkeypatch.setattr(store, "lookup_hands", failed_lookup)
    monkeypatch.setattr(sqlite_store, "forget", tracked_forget)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    assert invalidated == [(small_tree, store)]
    assert not store.is_open


@pytest.mark.parametrize("use_database", ["no", "yes"])
def test_malformed_action_is_not_treated_as_an_absent_hand(small_tree, tree_configs, use_database):
    folder = Path(small_tree)
    (folder / "0.rng").write_text(f"{REFERENCE_HAND_MONKER}\n1.0;12\n", encoding="utf-8")
    (folder / "2.rng").write_text(f"{REFERENCE_HAND_MONKER}\nbroken value\n", encoding="utf-8")
    provider = MonkerRangeProvider(
        {"folder": small_tree, "plrs": 2, "game": "PLO", "bb": 100},
        dict(tree_configs) | {"usedatabase": use_database},
    )
    from preflop_advisor.strategy import read_strategy

    reading = read_strategy(provider, Node(hero="SB", path=()), REFERENCE_HAND)
    assert reading.results == ()
    assert reading.diagnostic and ("invalid frequency" in reading.diagnostic or "Malformed entry" in reading.diagnostic)


def test_navigation_reuses_directory_index_until_names_change(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    scans = []
    original = processor._range_file_names

    def scan():
        scans.append(True)
        return original()

    monkeypatch.setattr(processor, "_range_file_names", scan)
    processor.action_sequences_at([], "SB")
    processor.action_sequences_at([], "SB")
    assert len(scans) == 1
    (Path(small_tree) / "1.rng").write_text("new", encoding="utf-8")
    processor.action_sequences_at([], "SB")
    assert len(scans) == 2


def test_navigation_detects_action_changes_with_identical_directory_timestamps(small_tree, tree_configs, monkeypatch):
    from preflop_advisor import tree_reader_helpers

    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    original_version = tree_reader_helpers._file_version
    frozen = original_version(processor.path)
    monkeypatch.setattr(
        tree_reader_helpers,
        "_file_version",
        lambda path: frozen if path == processor.path else original_version(path),
    )

    def names():
        return {processor.get_filename(sequence) for sequence in processor.action_sequences_at([], "SB")}

    assert names() == {"0.rng", "2.rng"}
    (Path(small_tree) / "1.rng").write_text("new", encoding="utf-8")
    assert names() == {"0.rng", "1.rng", "2.rng"}
    (Path(small_tree) / "0.rng").unlink()
    assert names() == {"1.rng", "2.rng"}


def test_navigation_detects_new_earlier_raise_prefix_with_frozen_timestamps(small_tree, tree_configs, monkeypatch):
    from preflop_advisor import tree_reader_helpers

    folder = Path(small_tree)
    (folder / "2.0.rng").write_text("old", encoding="utf-8")
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    original_version = tree_reader_helpers._file_version
    frozen = original_version(processor.path)
    monkeypatch.setattr(
        tree_reader_helpers,
        "_file_version",
        lambda path: frozen if path == processor.path else original_version(path),
    )

    def names():
        return {processor.get_filename(sequence) for sequence in processor.action_sequences_at([("SB", "Raise")], "BB")}

    assert names() == {"2.0.rng"}
    (folder / "40075.0.rng").write_text("new", encoding="utf-8")
    assert names() == {"40075.0.rng"}
    (folder / "40075.0.rng").unlink()
    assert names() == {"2.0.rng"}


def test_repeated_file_decisions_keep_the_same_actions(small_tree, tree_configs):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "no"})
    first = processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    second = processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    assert first and second == first
    assert processor.last_diagnostic is None


def test_explicit_source_name_cache_tracks_reader_configuration(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    original = processor.get_filename
    calls = []

    def filename(sequence):
        calls.append(sequence)
        return original(sequence)

    monkeypatch.setattr(processor, "get_filename", filename)
    names = processor._explicit_source_names([], "SB")
    assert names and calls
    count = len(calls)
    assert processor._explicit_source_names([], "SB") == names
    assert len(calls) == count
    processor.action_codes["fold"] = "999"
    assert processor._explicit_source_names([], "SB") != names
    assert len(calls) > count


def test_inflight_source_names_cannot_overwrite_a_new_configuration(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    entered, release = threading.Event(), threading.Event()
    original = processor.get_filename

    def filename(sequence):
        result = original(sequence)
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(processor, "get_filename", filename)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(processor._explicit_source_names, [], "SB")
        try:
            assert entered.wait(5)
            processor.action_codes["fold"] = "999"
            current = processor._explicit_source_names([], "SB")
        finally:
            release.set()
        assert first.result(timeout=5) == current
    assert processor._explicit_source_names([], "SB") == current


def test_unstable_source_configuration_requires_full_fingerprint(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    original = processor.get_filename

    def filename(sequence):
        processor.action_codes["fold"] = str(int(processor.action_codes["fold"]) + 1)
        return original(sequence)

    monkeypatch.setattr(processor, "get_filename", filename)
    assert processor._explicit_source_names([], "SB") is None


@pytest.mark.parametrize("change", ["stable", "before", "after", "unreadable"])
def test_full_fingerprint_guards_store_reads_without_explicit_source_names(
    small_tree, tree_configs, monkeypatch, change
):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    assert processor.store is not None
    store = processor.store
    sequences = processor.action_sequences_at([], "SB")
    calls = []

    def fingerprint(path, ending):
        assert path == processor.path and ending == processor.ending
        if change == "unreadable":
            raise OSError("unavailable")
        if change == "before" or (change == "after" and calls):
            return "changed"
        return store.fingerprint

    lookup = store.lookup_hands

    def read(requests):
        calls.append(True)
        return lookup(requests)

    monkeypatch.setattr(sqlite_store, "tree_fingerprint", fingerprint)
    monkeypatch.setattr(store, "lookup_hands", read)
    handled, rows = processor._read_store_decision(store, sequences, REFERENCE_HAND, True, None)
    assert handled == (change == "stable")
    assert bool(rows) == (change == "stable")
    assert len(calls) == int(change in ("stable", "after"))


def test_store_cannot_publish_a_truncated_batch(small_tree, tree_configs, monkeypatch):
    processor = ActionProcessor(HU_POSITIONS, {"folder": small_tree}, dict(tree_configs) | {"usedatabase": "yes"})
    assert processor.store is not None
    store = processor.store
    sequences = processor.action_sequences_at([], "SB")
    assert len(sequences) > 1
    monkeypatch.setattr(store, "lookup_hands", lambda requests: [(0.25, -100.0)])
    with pytest.raises(ValueError, match="shorter"):
        processor._read_store_decision(store, sequences, REFERENCE_HAND, True, None)
