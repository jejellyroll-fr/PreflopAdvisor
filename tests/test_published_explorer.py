import hashlib
from dataclasses import replace

import pytest

from preflop_advisor.published_explorer import EXPLORER_AVAILABLE, explorer_availability, published_explorer
from preflop_advisor.saved_analysis_catalog import saved_from_publication
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import GenerationError, pin_saved_generation, publish_generation

from .conftest import REFERENCE_HAND


def publish(source, repository, context):
    return publish_generation(
        source, repository, context=context, provenance={"format": "Monker .rng", "source": "synthetic"}
    )


@pytest.fixture
def publication(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.75;1500\n", encoding="utf-8")
    context = {"game": "PLO4", "seat_order": ["SB", "BB"], "stack_bb": 100, "chips_per_bb": 100}
    repository = tmp_path / "repository"
    publish(source, repository, context)
    return source, repository, context


def test_saved_explorer_pins_selected_revision_after_current_changes(publication, tree_configs):
    source, repository, context = publication
    entry = saved_from_publication(repository)
    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, repository, context)
    generation, manifest = pin_saved_generation(entry.path, entry.artifact_sha256)
    explorer = published_explorer(generation, manifest, tree_configs)
    provider = provider_for(explorer.tree, explorer.configs)
    result = provider.strategy(node_for("SB", []), REFERENCE_HAND)
    assert result
    assert provider.metadata().chips_per_bb == 100
    assert provider.metadata().ante_bb is None
    assert provider.metadata().seats == ("SB", "BB")
    newer = saved_from_publication(repository)
    new_generation, new_manifest = pin_saved_generation(newer.path, newer.artifact_sha256)
    other = published_explorer(new_generation, new_manifest, tree_configs)
    assert provider_for(other.tree, other.configs).strategy(node_for("SB", []), REFERENCE_HAND) != result
    assert provider.strategy(node_for("SB", []), REFERENCE_HAND) == result
    assert not list(generation.directory.glob("*.db"))


def test_published_plo8_opens_without_relabeling_it_as_plo(publication, tree_configs):
    source, repository, context = publication
    publish(source, repository, context | {"game": "PLO8"})
    entry = saved_from_publication(repository)
    generation, manifest = pin_saved_generation(entry.path, entry.artifact_sha256)

    legacy = replace(entry, evidence=entry.evidence | {"Explorer availability": "Unavailable: unsupported game PLO8"})
    assert "Rescan" in legacy.explorer_unavailable_reason
    rescanned = saved_from_publication(repository)
    assert rescanned.explorer_unavailable_reason is None
    assert explorer_availability(manifest) == EXPLORER_AVAILABLE
    explorer = published_explorer(generation, manifest, tree_configs)
    provider = provider_for(explorer.tree, explorer.configs)
    assert provider.metadata().game == "PLO8"
    assert provider.strategy(node_for("SB", []), REFERENCE_HAND)


@pytest.mark.parametrize(
    "changes",
    [
        {"seat_order": None},
        {"seat_order": ["BB", "SB"]},
        {"seat_order": ["SB", "SB", "BB"]},
        {"chips_per_bb": None},
        {"chips_per_bb": True},
        {"stack_bb": -1},
        {"ante_bb": -1},
        {"game": "unknown"},
    ],
)
def test_explorer_refuses_incomplete_context(publication, changes, tree_configs):
    _, repository, _ = publication
    entry = saved_from_publication(repository)
    generation, manifest = pin_saved_generation(entry.path, entry.artifact_sha256)
    manifest["context"].update(changes)
    with pytest.raises(ValueError):
        published_explorer(generation, manifest, tree_configs)


@pytest.mark.parametrize("field", ["stack_bb", "chips_per_bb", "ante_bb"])
def test_oversized_context_numbers_leave_publication_inspectable(publication, field):
    source, repository, context = publication
    publish(source, repository, context | {field: 10**400})
    entry = saved_from_publication(repository)
    assert str(entry.evidence["Explorer availability"]).startswith("Unavailable:")
    assert entry.location_status == "available"


def test_nested_range_files_do_not_enable_explorer(tmp_path):
    source = tmp_path / "source"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "0.rng").write_text("(3K)(4A)\n1;-100\n", encoding="utf-8")
    repository = tmp_path / "repository"
    publish(source, repository, {"game": "PLO4", "seat_order": ["SB", "BB"], "stack_bb": 100, "chips_per_bb": 100})
    entry = saved_from_publication(repository)
    assert "range files at the publication root" in str(entry.evidence["Explorer availability"])


def test_saved_pin_rejects_wrong_digest_and_cancellation(publication):
    _, repository, _ = publication
    entry = saved_from_publication(repository)
    with pytest.raises(GenerationError, match="indexed"):
        pin_saved_generation(entry.path, hashlib.sha256(b"wrong").hexdigest())
    with pytest.raises(InterruptedError):
        pin_saved_generation(entry.path, entry.artifact_sha256, cancelled=lambda: True)


def test_catalog_opens_only_the_selected_publication_read_only(publication, tmp_path, tree_configs, qtbot, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from preflop_advisor.config_store import LayeredConfig
    from preflop_advisor.node_explorer_panel import NodeExplorerPanel
    from preflop_advisor.saved_analysis_catalog import save_analysis
    from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

    _, repository, _ = publication
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    entry = saved_from_publication(repository)
    save_analysis(config, entry)
    dialog = SavedAnalysisDialog(config, None, tree_reader_configs=tree_configs)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.table.selectRow(0)
    assert dialog.explore.isEnabled()
    opened = []

    def inspect_dialog(window):
        panel = window.findChild(NodeExplorerPanel)
        assert panel is not None
        panel.refresh()
        assert panel.tree.topLevelItemCount() == 1
        assert not panel.train_button.isEnabled()
        assert panel.explorer is not None
        assert panel.explorer.provider.generation.identity.endswith(entry.artifact_sha256)
        opened.append(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", inspect_dialog)
    dialog.open_explorer()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert opened == [True]


@pytest.mark.parametrize(
    "changes",
    [
        {"seat_order": None},
        {"seat_order": ["BB", "SB"]},
        {"chips_per_bb": None},
        {"stack_bb": -1},
        {"ante_bb": -1},
        {"game": "unknown"},
    ],
)
def test_catalog_keeps_unsupported_publications_inspectable_without_explorer(
    publication, tmp_path, tree_configs, qtbot, monkeypatch, changes
):
    from preflop_advisor.config_store import LayeredConfig
    from preflop_advisor.saved_analysis_catalog import save_analysis
    from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

    source, repository, context = publication
    publish(source, repository, {**context, **changes})
    entry = saved_from_publication(repository)
    assert str(entry.evidence["Explorer availability"]).startswith("Unavailable:")
    assert entry.explorer_unavailable_reason
    assert entry.location_status == "available"
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    dialog = SavedAnalysisDialog(config, None, tree_reader_configs=tree_configs)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.table.selectRow(0)
    assert not dialog.explore.isEnabled()
    assert "Unavailable:" in dialog.explore.toolTip()
    monkeypatch.setattr(dialog, "start_scan", lambda *args: pytest.fail("Unexpected Explorer scan"))
    dialog.open_explorer()
    assert dialog.selected() == entry


def test_catalog_requires_rescan_for_legacy_or_changed_publications(
    publication, tmp_path, tree_configs, qtbot, monkeypatch
):
    from pathlib import Path

    from preflop_advisor.config_store import LayeredConfig
    from preflop_advisor.saved_analysis_catalog import save_analysis
    from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

    _, repository, _ = publication
    entry = saved_from_publication(repository)
    assert entry.evidence["Explorer availability"] == EXPLORER_AVAILABLE
    legacy = replace(entry, evidence={k: v for k, v in entry.evidence.items() if k != "Explorer availability"})
    assert "Rescan" in legacy.explorer_unavailable_reason
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    dialog = SavedAnalysisDialog(config, None, tree_reader_configs=tree_configs)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.table.selectRow(0)
    assert dialog.explore.isEnabled()
    path = Path(entry.path)
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    # A cached location hint can be stale. Opening still verifies the digest.
    monkeypatch.setattr(dialog, "show_published_explorer", lambda *args: pytest.fail("Unexpected Explorer"))
    dialog.open_explorer()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert "unavailable" in dialog.status.text().lower()
    dialog.reload_catalog()
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.selection_changed()
    assert not dialog.explore.isEnabled()
    monkeypatch.setattr(dialog, "start_scan", lambda *args: pytest.fail("Unexpected Explorer scan"))
    dialog.open_explorer()
