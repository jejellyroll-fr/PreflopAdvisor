"""Published cache contents must agree with the pinned range files."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.scoring import strategy_issue
from preflop_advisor.strategy import node_for, provider_for

from .conftest import REFERENCE_HAND
from .test_monker_distribution import declaration, publish, setup_source


@pytest.mark.parametrize("keep_open", [False, True])
def test_changed_cache_ev_is_never_used_for_a_published_decision(tmp_path, tree_configs, keep_open):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = dict(tree_configs) | {"usedatabase": "yes"}
    tree = {"plrs": 2, "folder": str(repository)}
    provider = provider_for(tree, configs)
    node = node_for("SB", [])
    original = provider.strategy(node, REFERENCE_HAND)
    assert [row.ev for row in original] == [-100, 1500]
    store = provider.processor.store
    assert store is not None
    database = store.db_path
    if not keep_open:
        sqlite_store.clear_stores()
    try:
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE hands SET ev = 9000 WHERE filename = '0.rng'")
        if not keep_open:
            provider = provider_for(tree, configs)
        result = provider.strategy(node, REFERENCE_HAND)
        assert [row.ev for row in result] == [-100, 1500]
        assert not strategy_issue(result)
    finally:
        sqlite_store.clear_stores()


@pytest.mark.parametrize("marker", [None, "invalid"])
def test_missing_or_invalid_cache_digest_rebuilds_from_source(tmp_path, tree_configs, marker):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = dict(tree_configs) | {"usedatabase": "yes"}
    tree = {"plrs": 2, "folder": str(repository)}
    provider = provider_for(tree, configs)
    store = provider.processor.store
    assert store is not None
    database = Path(store.db_path)
    digest = Path(f"{database}.sha256")
    sqlite_store.clear_stores()
    if marker is None:
        digest.unlink()
    else:
        digest.write_text(marker, encoding="ascii")
    try:
        reopened = provider_for(tree, configs)
        assert [row.ev for row in reopened.strategy(node_for("SB", []), REFERENCE_HAND)] == [-100, 1500]
        assert len(digest.read_text(encoding="ascii").strip()) == 64
        assert reopened.processor.store is not None
    finally:
        sqlite_store.clear_stores()


def test_published_cache_with_sqlite_sidecar_is_bypassed(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = dict(tree_configs) | {"usedatabase": "yes"}
    tree = {"plrs": 2, "folder": str(repository)}
    provider = provider_for(tree, configs)
    store = provider.processor.store
    assert store is not None
    wal = Path(f"{store.db_path}-wal")
    sqlite_store.clear_stores()
    wal.write_bytes(b"unexpected")
    try:
        reopened = provider_for(tree, configs)
        assert reopened.processor.store is None
        assert [row.ev for row in reopened.strategy(node_for("SB", []), REFERENCE_HAND)] == [-100, 1500]
        assert wal.read_bytes() == b"unexpected"
    finally:
        sqlite_store.clear_stores()
