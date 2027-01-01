"""Rescanning a publication discovers CURRENT without discarding history."""

import shutil
from dataclasses import replace

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import save_analysis, saved_analyses, saved_from_publication
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog
from preflop_advisor.strategy_generation import publish_generation


def test_rescan_adds_current_publication_and_keeps_old_generation(tmp_path, qtbot):
    source = tmp_path / "source"
    source.mkdir()
    rng = source / "0.rng"
    rng.write_text("(3K)(4A)\n1;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    context = {"game": "PLO4", "seats": 2, "seat_order": ["SB", "BB"]}
    provenance = {"source": "synthetic", "format": "Monker .rng"}
    first = publish_generation(source, repository, context=context, provenance=provenance)
    entry = saved_from_publication(repository)
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    rng.write_text("(3K)(4A)\n1;25\n", encoding="utf-8")
    second = publish_generation(source, repository, context=context, provenance=provenance)

    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    dialog.rescan()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    entries = saved_analyses(config)
    assert {item.evidence["Generation"] for item in entries} == {first, second}
    assert entry in entries


def test_rescan_standalone_manifest_keeps_its_location(tmp_path, qtbot):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n1;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    generation = publish_generation(
        source, repository, context={"game": "PLO4"}, provenance={"source": "synthetic", "format": "Monker .rng"}
    )
    standalone = tmp_path / "standalone"
    shutil.copytree(repository / "generations" / generation, standalone)
    entry = saved_from_publication(standalone / "generation.json")
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    dialog.rescan()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert saved_analyses(config) == [entry]


def test_rescan_refreshes_legacy_historical_generation(tmp_path, qtbot):
    source = tmp_path / "source"
    source.mkdir()
    rng = source / "0.rng"
    rng.write_text("(3K)(4A)\n1;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    context = {"game": "PLO4", "seat_order": ["SB", "BB"], "stack_bb": 100, "chips_per_bb": 100}
    provenance = {"source": "synthetic", "format": "Monker .rng"}
    first = publish_generation(source, repository, context=context, provenance=provenance)
    entry = saved_from_publication(repository)
    legacy = replace(entry, evidence={k: v for k, v in entry.evidence.items() if k != "Explorer availability"})
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, legacy)
    rng.write_text("(3K)(4A)\n1;25\n", encoding="utf-8")
    second = publish_generation(source, repository, context=context, provenance=provenance)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    dialog.rescan()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    entries = {item.evidence["Generation"]: item for item in saved_analyses(config)}
    assert set(entries) == {first, second}
    assert entries[first].evidence["Explorer availability"] == "Available"
