"""Publication contract tests using synthetic Monker exports."""

import hashlib
import json
import os
from collections import OrderedDict

import pytest

from preflop_advisor import strategy_generation
from preflop_advisor.saved_analysis_catalog import saved_from_publication
from preflop_advisor.scoring import strategy_issue
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import (
    GenerationError,
    _context_id,
    current_generation,
    pin_current_generation,
    pin_monker_tree,
    publication_economic_context_complete,
    publish_generation,
)

from .conftest import REFERENCE_HAND
from .publication_fixtures import CONTEXT, PROVENANCE, declaration, publish, setup_source


def test_declared_complete_publication_is_pinned_and_legacy_is_not(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, None)
    assert not pin_current_generation(repository).source_complete
    publish(source, repository, declaration(source))
    assert pin_current_generation(repository).source_complete


@pytest.mark.parametrize("database", ["yes", "no"])
def test_published_distribution_diagnostic_names_generation_and_action_files(tmp_path, tree_configs, database):
    source = setup_source(tmp_path, "1.0;-100", "1.0;1500")
    (source / "2.rng").write_text("AAAA\n1.0;1500\n", encoding="utf-8")
    repository = tmp_path / "published"
    publish(source, repository, None)
    tree, generation = pin_monker_tree(
        {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    )
    assert generation is not None
    provider = provider_for(tree, dict(tree_configs) | {"usedatabase": database})

    assert provider.strategy(node_for("SB", []), REFERENCE_HAND) == ()
    diagnostic = provider.last_diagnostic or ""
    assert f"generation={generation.identity}" in diagnostic
    assert "Missing hand rows" in diagnostic
    assert "Fold=0.rng" in diagnostic
    assert "RaisePot=2.rng" in diagnostic


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("0.25;-100", "0.33;12"),
        ("nan;1", "1;2"),
        ("-0.1;1", "1.1;2"),
        ("0.25", "0.75;1"),
        ("0.25;inf", "0.75;1"),
    ],
)
def test_invalid_distribution_keeps_previous_generation(tmp_path, first, second):
    source = setup_source(tmp_path, first, second)
    repository = tmp_path / "published"
    previous = publish(source, repository, None)
    with pytest.raises(GenerationError, match="invalid distribution contract"):
        publish(source, repository, declaration(source))
    assert current_generation(repository).name == previous


@pytest.mark.parametrize("frequency", ["0.745", "0.755"])
def test_precision_boundary_is_accepted_without_renormalizing(tmp_path, frequency):
    source = setup_source(tmp_path, "0.25;-100", f"{frequency};1500")
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    assert frequency in (current_generation(repository) / "2.rng").read_text(encoding="utf-8")


def test_declaration_rejects_mixed_ev_generation_and_missing_actions(tmp_path):
    source = setup_source(tmp_path, "0.67;-1", "0.33;12")
    complete = declaration(source)
    (source / "2.rng").write_text("(3K)(4A)\n0.33;100\n", encoding="utf-8")
    with pytest.raises(GenerationError, match="inventory"):
        publish(source, tmp_path / "published", complete)
    complete = declaration(source)
    complete["nodes"] = {"": ["0.rng"]}
    with pytest.raises(GenerationError, match="omits"):
        publish(source, tmp_path / "published", complete)


@pytest.mark.parametrize("use_database", ["yes", "no"])
@pytest.mark.parametrize(
    ("old_values", "new_values"),
    [
        (("0.25;-100", "0.75;1500"), ("0.67;-1", "0.33;12")),
        (("0.67;-1", "0.33;12"), ("0.67;-100", "0.33;100")),
    ],
)
def test_partial_replacement_cannot_publish_or_change_pinned_reads(
    tmp_path, tree_configs, use_database, old_values, new_values
):
    source = setup_source(tmp_path, *old_values)
    repository = tmp_path / "published"
    complete = declaration(source)
    previous = publish(source, repository, complete)
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    before = provider.processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
    assert before

    (source / "2.rng").write_text(f"(3K)(4A)\n{new_values[1]}\n", encoding="utf-8")
    with pytest.raises(GenerationError, match="inventory"):
        publish(source, repository, complete)
    assert current_generation(repository).name == previous
    assert provider.processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == before

    (source / "0.rng").write_text(f"(3K)(4A)\n{new_values[0]}\n", encoding="utf-8")
    assert publish(source, repository, declaration(source)) != previous
    assert provider.processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == before
    refreshed = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    assert refreshed.processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) != before


def test_imported_manifest_cannot_bless_an_invalid_distribution(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    action = generation / "2.rng"
    action.write_text("(3K)(4A)\n0.33;1500\n", encoding="utf-8")
    manifest_path = generation / "generation.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    digest = hashlib.sha256(action.read_bytes()).hexdigest()
    manifest["distribution_contract"]["files"][action.name] = digest
    entry = next(row for row in manifest["files"] if row["path"] == action.name)
    entry.update(sha256=digest, size=action.stat().st_size)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(GenerationError, match="frequency sum") as error:
        pin_current_generation(repository)
    diagnostic = str(error.value)
    assert f"source={PROVENANCE['source']}" in diagnostic
    assert f"generation={generation.name}" in diagnostic
    assert "files=0.rng,2.rng" in diagnostic


def test_distribution_validation_is_cached_by_content_and_preserves_line_endings(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    for path in source.glob("*.rng"):
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        path.write_bytes(b"\xef\xbb\xbf" + raw.replace(b"\n", b"\r\n"))
    monkeypatch.setattr(strategy_generation, "_VALIDATED_DISTRIBUTIONS", OrderedDict())
    original = strategy_generation.validate_distributions
    calls = []

    def validate(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(strategy_generation, "validate_distributions", validate)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    pin_current_generation(repository)
    pin_current_generation(repository)
    assert len(calls) == 1


def test_missing_hand_and_duplicate_canonical_hand_are_rejected(tmp_path):
    source = setup_source(tmp_path)
    (source / "2.rng").write_text("AA(2A)\n0.75;1\n", encoding="utf-8")
    with pytest.raises(GenerationError, match="of 2 actions"):
        publish(source, tmp_path / "published", declaration(source))
    (source / "2.rng").write_text("(3K)(4A)\n0.75;1\n(4A)(3K)\n0.75;1\n", encoding="utf-8")
    with pytest.raises(GenerationError, match="duplicate canonical hand"):
        publish(source, tmp_path / "published", declaration(source))


@pytest.mark.parametrize("use_database", ["yes", "no"])
def test_scoring_requires_the_pinned_complete_export(tmp_path, tree_configs, use_database):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    tree = {"plrs": 2, "folder": str(repository)}
    node = node_for("SB", [])

    publish(source, repository, None)
    legacy = provider_for(tree, configs).strategy(node, REFERENCE_HAND)
    assert legacy and strategy_issue(legacy) == "source_completion_unverified"

    publish(source, repository, declaration(source))
    provider = provider_for(tree, configs)
    result = provider.strategy(node, REFERENCE_HAND)
    assert result and not strategy_issue(result)
    assert provider.generation is not None
    (provider.generation.directory / "2.rng").write_text("(3K)(4A)\n0.75;100\n", encoding="utf-8")
    assert not provider.strategy(node, REFERENCE_HAND)
    assert "changed actions" in (provider.last_diagnostic or "")


def test_five_card_suited_group_is_valid(tmp_path):
    source = setup_source(tmp_path)
    for name, frequency in (("0.rng", "0.25"), ("2.rng", "0.75")):
        (source / name).write_text(f"(23456)\n{frequency};1\n", encoding="utf-8")
    repository = tmp_path / "published"
    context = CONTEXT | {"game": "PLO5"}
    completion = declaration(source) | {"context_id": _context_id(context)}
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
    assert pin_current_generation(repository).source_complete


@pytest.mark.parametrize("hand", ["(AA)(23)", "A(22)45", "AAAAA", "(AAA)2"])
def test_impossible_physical_hands_cannot_be_published(tmp_path, hand):
    source = setup_source(tmp_path)
    (source / "0.rng").write_text(f"{hand}\n0.25;-100\n", encoding="utf-8")
    with pytest.raises(GenerationError, match="invalid hand"):
        publish(source, tmp_path / "published", declaration(source))


def test_publication_cannot_mix_four_and_five_card_hands(tmp_path):
    source = setup_source(tmp_path)
    (source / "2.rng").write_text("(23456)\n0.75;1500\n", encoding="utf-8")
    with pytest.raises(GenerationError, match="expected 4-card hands, got 5"):
        publish(source, tmp_path / "published", declaration(source))


def test_complete_export_must_match_declared_game_even_when_all_rows_agree(tmp_path):
    source = setup_source(tmp_path)
    for path in source.glob("*.rng"):
        path.write_text("(23456)\n0.5;1\n", encoding="utf-8")
    repository = tmp_path / "published"
    previous = publish(source, repository, None)
    with pytest.raises(GenerationError, match="expected 4-card hands, got 5"):
        publish(source, repository, declaration(source))
    assert current_generation(repository).name == previous


def test_older_complete_manifest_without_game_validation_is_diagnostic_only(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    manifest_path = current_generation(repository) / "generation.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    del manifest["validated_hand_card_count"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert not pin_current_generation(repository).source_complete
    entry = saved_from_publication(repository)
    assert entry.evidence["Source completion"] == "game-card-count-unverified"
    provider = provider_for({"plrs": 2, "folder": str(repository)}, tree_configs)
    assert strategy_issue(provider.strategy(node_for("SB", []), REFERENCE_HAND)) == "source_completion_unverified"


def test_manifest_cannot_claim_a_different_validated_card_count(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    manifest_path = current_generation(repository) / "generation.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["validated_hand_card_count"] = 5
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(GenerationError, match="hand card count"):
        pin_current_generation(repository)


@pytest.mark.parametrize("missing", ["seat_order", "stack_bb", "chips_per_bb"])
def test_complete_distribution_without_economic_context_is_readable_but_unscored(tmp_path, tree_configs, missing):
    source = setup_source(tmp_path)
    context = {key: value for key, value in CONTEXT.items() if key != missing}
    repository = tmp_path / "published"
    completion = declaration(source) | {"context_id": _context_id(context)}
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
    provider = provider_for({"plrs": 2, "folder": str(repository)}, tree_configs)

    results = provider.strategy(node_for("SB", []), REFERENCE_HAND)
    assert results
    assert strategy_issue(results) == "source_context_unverified"


@pytest.mark.parametrize("declared_ante", ["missing", None])
def test_unknown_publication_ante_cannot_enable_economic_scoring(tmp_path, tree_configs, declared_ante):
    source = setup_source(tmp_path)
    context = dict(CONTEXT)
    context.pop("ante_bb", None)
    if declared_ante is None:
        context["ante_bb"] = None
    repository = tmp_path / "published"
    completion = declaration(source) | {"context_id": _context_id(context)}
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
    results = provider_for({"plrs": 2, "folder": str(repository)}, tree_configs).strategy(
        node_for("SB", []), REFERENCE_HAND
    )
    assert results
    assert strategy_issue(results) == "source_context_unverified"


@pytest.mark.parametrize(
    "override",
    [
        {"seat_order": ["SB", "SB"]},
        {"seat_order": ["BB", "SB"]},
        {"seat_order": [None, "BB"]},
        {"seat_order": ["UNKNOWN", "SB", "BB"]},
        {"seats": 3},
        {"ante_bb": -1},
        {"chips_per_bb": 0},
        {"chips_per_bb": True},
        {"stack_bb": float("inf")},
        {"stack_bb": 10**1000},
    ],
)
def test_invalid_economic_context_cannot_enable_scoring(override):
    assert not publication_economic_context_complete(CONTEXT | override)


@pytest.mark.parametrize("field", ["game", "seats", "stack_bb", "chips_per_bb", "ante_bb", "seat_order"])
def test_published_strategy_cannot_be_read_in_a_different_context(tmp_path, tree_configs, field):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    context = {
        "game": "PLO4",
        "seats": 2,
        "seat_order": ["SB", "BB"],
        "stack_bb": 100,
        "chips_per_bb": 2000,
        "ante_bb": 0,
    }
    completion = declaration(source) | {"context_id": _context_id(context)}
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
    tree = {"plrs": 2, "folder": str(repository), "game": "PLO", "bb": 100, "ante": 0}
    configs = dict(tree_configs) | {"chipsperbb": 2000}
    node = node_for("SB", [])
    assert not strategy_issue(provider_for(tree, configs).strategy(node, REFERENCE_HAND))
    if field == "game":
        tree["game"] = "PLO5"
    elif field == "seats":
        tree["plrs"] = 3
    elif field == "stack_bb":
        tree["bb"] = 50
    elif field == "chips_per_bb":
        configs["chipsperbb"] = 1000
    elif field == "ante_bb":
        tree["ante"] = 1
    else:
        tree["plrs"] = 3
        context["seat_order"] = ["BB", "SB"]
        completion = declaration(source) | {"context_id": _context_id(context)}
        publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
        tree["plrs"] = 2
    provider = provider_for(tree, configs)
    assert not provider.strategy(node, REFERENCE_HAND)
    assert field in (provider.last_diagnostic or "")


@pytest.mark.parametrize("use_database", ["yes", "no"])
def test_bom_prefixed_ranges_are_read_after_validation(tmp_path, tree_configs, use_database):
    source = setup_source(tmp_path)
    for path in source.glob("*.rng"):
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8-sig")
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    result = provider.strategy(node_for("SB", []), REFERENCE_HAND)
    assert result and not strategy_issue(result)


@pytest.mark.parametrize("use_database", ["yes", "no"])
@pytest.mark.parametrize("declared_complete", [True, False])
def test_reader_rejects_changed_manifest_after_pinning(tmp_path, tree_configs, use_database, declared_complete):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source) if declared_complete else None)
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    node = node_for("SB", [])
    assert provider.strategy(node, REFERENCE_HAND)
    assert provider.generation is not None
    (provider.generation.directory / "generation.json").write_text("changed", encoding="utf-8")

    assert not provider.strategy(node, REFERENCE_HAND)
    assert "manifest" in (provider.last_diagnostic or "")


@pytest.mark.parametrize("use_database", ["yes", "no"])
@pytest.mark.parametrize("read_first", [True, False])
def test_observed_publication_rejects_changed_range_files(tmp_path, tree_configs, use_database, read_first):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, None)
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    node = node_for("SB", [])
    assert provider.generation is not None
    assert not provider.generation.source_complete
    if read_first:
        assert provider.strategy(node, REFERENCE_HAND)

    (provider.generation.directory / "2.rng").write_text("(3K)(4A)\n0.75;1200\n", encoding="utf-8")
    assert not provider.strategy(node, REFERENCE_HAND)
    assert "changed actions" in (provider.last_diagnostic or "")


@pytest.mark.parametrize("filename", ["2.rng", "generation.json"])
def test_pinned_publication_detects_changes_with_identical_file_timestamps(tmp_path, monkeypatch, filename):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, None)
    generation = pin_current_generation(repository)
    target = generation.directory / filename
    version_of = strategy_generation._file_version
    original_version = version_of(target)

    def coarse_version(path):
        return original_version if path == target else version_of(path)

    monkeypatch.setattr(strategy_generation, "_file_version", coarse_version)
    monkeypatch.setattr(strategy_generation, "_version_is_stable", lambda version: False)
    assert generation.check_node(["0.rng", "2.rng"])
    content = target.read_bytes()
    target.write_bytes(bytes([content[0] ^ 1]) + content[1:])
    assert not generation.check_node(["0.rng", "2.rng"])


@pytest.mark.parametrize("use_database", ["yes", "no"])
@pytest.mark.parametrize("changed_file", ["2.rng", "generation.json"])
def test_pinned_processor_rejects_changes_without_provider_guard(tmp_path, tree_configs, use_database, changed_file):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    processor = provider.processor
    assert provider.generation is not None
    assert (processor.store is not None) == (use_database == "yes")
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)

    (provider.generation.directory / changed_file).write_text("changed", encoding="utf-8")
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert provider.generation.identity in (processor.last_diagnostic or "")


def test_pinned_processor_discards_sqlite_rows_if_publication_moves_during_read(tmp_path, tree_configs, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = {**dict(tree_configs), "UseDatabase": "yes"}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    processor = provider.processor
    assert provider.generation is not None and processor.store is not None
    lookup = processor.store.lookup_hands

    def changing_lookup(requests):
        rows = lookup(requests)
        (provider.generation.directory / "2.rng").write_text("changed", encoding="utf-8")
        return rows

    monkeypatch.setattr(processor.store, "lookup_hands", changing_lookup)
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "2.rng" in (processor.last_diagnostic or "")


@pytest.mark.parametrize("change_during_read", [False, True])
def test_pinned_store_refuses_changed_generation_without_file_fallback(
    tmp_path, tree_configs, monkeypatch, change_during_read
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = {**dict(tree_configs), "UseDatabase": "yes"}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    processor = provider.processor
    assert provider.generation is not None and processor.store is not None
    store = processor.store
    sequences = processor.action_sequences_at(
        [], "SB", node_index=processor._nodes, range_filenames=processor._file_names
    )
    changed = provider.generation.directory / "2.rng"
    lookup = store.lookup_hands
    calls = []

    def changing_lookup(requests):
        calls.append(True)
        rows = lookup(requests)
        changed.write_text("changed", encoding="utf-8")
        return rows

    monkeypatch.setattr(store, "lookup_hands", changing_lookup)
    if not change_during_read:
        changed.write_text("changed", encoding="utf-8")
    handled, rows = processor._read_store_decision(store, sequences, REFERENCE_HAND, True, None)
    assert handled and rows == []
    assert len(calls) == int(change_during_read)
    assert provider.generation.identity in (processor.last_diagnostic or "")


def test_pinned_file_reader_rejects_partial_distribution_when_completeness_is_required(tmp_path, tree_configs):
    source = setup_source(tmp_path, "1.0;-100", "1.0;1500")
    (source / "2.rng").write_text("AAAA\n1.0;1500\n", encoding="utf-8")
    repository = tmp_path / "published"
    publish(source, repository, None)
    tree, generation = pin_monker_tree(
        {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    )
    assert generation is not None
    processor = provider_for(tree, dict(tree_configs) | {"usedatabase": "no"}).processor
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
    assert "Missing hand rows" in (processor.last_diagnostic or "")
    assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=False)


@pytest.mark.parametrize("use_database", ["yes", "no"])
@pytest.mark.parametrize("declared_complete", [True, False])
def test_pinned_reads_hash_only_requested_files_once(
    tmp_path, tree_configs, monkeypatch, use_database, declared_complete
):
    from preflop_advisor import strategy_generation

    source = setup_source(tmp_path)
    (source / "0.2.rng").write_text("(3K)(4A)\n1;10\n", encoding="utf-8")
    if declared_complete:
        completion = declaration(source)
        completion["nodes"]["0"] = ["0.2.rng"]
    else:
        completion = None
    repository = tmp_path / "published"
    publish(source, repository, completion)
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    hashed = []
    original = strategy_generation._sha256

    def record_hash(path):
        hashed.append(path.name)
        return original(path)

    monkeypatch.setattr(strategy_generation, "_sha256", record_hash)
    monkeypatch.setattr(strategy_generation, "_version_is_stable", lambda version: True)
    node = node_for("SB", [])
    first = provider.strategy(node, REFERENCE_HAND)
    assert first
    assert sorted(hashed) == ["0.rng", "2.rng", "generation.json"]
    for _ in range(10):
        assert provider.strategy(node, REFERENCE_HAND) == first
    assert sorted(hashed) == ["0.rng", "2.rng", "generation.json"]


@pytest.mark.parametrize("operation", ["current", "pin"])
def test_manifest_changed_during_verification_cannot_be_pinned(tmp_path, monkeypatch, operation):
    from preflop_advisor import strategy_generation

    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    verify = strategy_generation._verify_generation_with_digest

    def replace_manifest_after_verification(directory, **kwargs):
        manifest = verify(directory, **kwargs)
        path = directory / "generation.json"
        path.write_bytes(path.read_bytes() + b" ")
        return manifest

    monkeypatch.setattr(strategy_generation, "_verify_generation_with_digest", replace_manifest_after_verification)
    resolve = (
        strategy_generation.current_generation if operation == "current" else strategy_generation.pin_current_generation
    )
    with pytest.raises(GenerationError, match="changed while verifying"):
        resolve(repository)


def test_cancelled_distribution_verification_is_never_cached(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    monkeypatch.setattr(strategy_generation, "_VALIDATED_DISTRIBUTIONS", OrderedDict())
    with pytest.raises(InterruptedError):
        strategy_generation.verify_generation(generation, cancelled=lambda: True)
    assert not strategy_generation._VALIDATED_DISTRIBUTIONS


@pytest.mark.parametrize("filename", ["0.rng", "generation.json"])
def test_windows_rechecks_published_bytes_when_stat_is_unchanged(tmp_path, monkeypatch, filename):
    from preflop_advisor import file_identity

    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    target = strategy_generation.current_generation(repository) / filename
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    if os.name != "nt":
        monkeypatch.setattr(file_identity, "_open_windows_locked", lambda path: path.open("rb"))
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: None)
    version = strategy_generation._file_version(target)
    original_version = strategy_generation._file_version
    monkeypatch.setattr(
        strategy_generation, "_file_version", lambda path: version if path == target else original_version(path)
    )
    generation = pin_current_generation(repository)
    assert generation.check_node(["0.rng", "2.rng"])
    assert generation.check_node(["0.rng", "2.rng"])
    contents = target.read_bytes()
    target.write_bytes(bytes([contents[0] ^ 1]) + contents[1:])
    assert not generation.check_node(["0.rng", "2.rng"])


def test_windows_change_time_reuses_verified_files_and_detects_rewrites(tmp_path, monkeypatch):
    from preflop_advisor import file_identity

    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    target = strategy_generation.current_generation(repository) / "0.rng"
    changes = {target: 10}
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    if os.name != "nt":
        monkeypatch.setattr(file_identity, "_open_windows_locked", lambda path: path.open("rb"))
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda path: changes.get(path, 10))
    monkeypatch.setattr(strategy_generation, "_version_is_stable", lambda _: True)
    generation = pin_current_generation(repository)
    assert generation.check_node(["0.rng", "2.rng"])
    monkeypatch.setattr(strategy_generation, "_sha256", lambda *_: pytest.fail("unexpected full-file hash"))
    assert generation.check_node(["0.rng", "2.rng"])
    changes[target] = 11
    assert not generation.check_node(["0.rng", "2.rng"])


def test_sql_validation_can_be_interrupted():
    import sqlite3

    from preflop_advisor.monker_distribution import _cancellable_sql

    connection = sqlite3.connect(":memory:")
    checks = iter((False, True, True))
    try:
        with pytest.raises(InterruptedError), _cancellable_sql(connection, lambda: next(checks, True)):
            connection.execute(
                "WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<1000000) SELECT sum(x) FROM n"
            ).fetchone()
        assert connection.execute("SELECT 1").fetchone() == (1,)
    finally:
        connection.close()
