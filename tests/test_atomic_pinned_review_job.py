"""A pinned review publishes only after all generation checks succeed."""

from types import SimpleNamespace

import pytest

from preflop_advisor import background_jobs, sqlite_store
from preflop_advisor.background_jobs import HandReviewJob
from preflop_advisor.strategy_generation import pin_monker_tree

from .publication_fixtures import declaration, publish, setup_source
from .test_hand_review import act, hand_of


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("retire_after_chunk", [None, 1, 2])
def test_pinned_job_never_emits_partial_results(
    tmp_path, tree_configs, monkeypatch, database, retire_after_chunk
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    _, generation = pin_monker_tree(tree)
    assert generation is not None
    hand = hand_of(act("SB", "Fold"))
    monkeypatch.setattr(background_jobs, "load_document", lambda _: ([hand] * 101, SimpleNamespace(problems=[])))
    original = background_jobs.review_hands
    chunks = 0

    def review_then_retire(hands, matcher):
        nonlocal chunks
        result = original(hands, matcher)
        chunks += 1
        if chunks == retire_after_chunk:
            manifest = generation.directory / "generation.json"
            manifest.write_bytes(manifest.read_bytes() + b"\n")
        return result

    monkeypatch.setattr(background_jobs, "review_hands", review_then_retire)
    job = HandReviewJob(1, "unused", [tree], dict(tree_configs) | {"usedatabase": database}, {}, None)
    batches, completed, failed = [], [], []
    job.batch.connect(lambda *args: batches.append(args))
    job.completed.connect(lambda *args: completed.append(args))
    job.failed.connect(lambda *args: failed.append(args))
    try:
        job.run()
        assert not batches
        if retire_after_chunk is None:
            assert not failed
            assert len(completed) == 1
            assert len(completed[0][1].decisions) == 101
        else:
            assert not completed
            assert len(failed) == 1
            assert "manifest changed" in failed[0][1]
    finally:
        sqlite_store.clear_stores()


def test_legacy_job_keeps_existing_preview_behavior(tmp_path, tree_configs, monkeypatch):
    source = setup_source(tmp_path)
    tree = {"folder": str(source), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    hand = hand_of(act("SB", "Fold"))
    monkeypatch.setattr(background_jobs, "load_document", lambda _: ([hand] * 101, SimpleNamespace(problems=[])))
    job = HandReviewJob(1, "unused", [tree], tree_configs, {}, None)
    batches, completed, failed = [], [], []
    job.batch.connect(lambda *args: batches.append(args[1]))
    job.completed.connect(lambda *args: completed.append(args))
    job.failed.connect(lambda *args: failed.append(args))
    try:
        job.run()
        assert not failed
        assert [len(batch) for batch in batches] == [100, 1]
        assert len(completed) == 1
    finally:
        sqlite_store.clear_stores()
