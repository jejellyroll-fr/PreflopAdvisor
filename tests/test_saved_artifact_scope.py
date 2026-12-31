from dataclasses import replace

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import (
    filter_analyses,
    save_analysis,
    saved_analyses,
    saved_from_publication,
)
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

from .publication_fixtures import declaration, publish, setup_source


def test_catalog_distinguishes_declared_complete_and_observed_publications(tmp_path, qtbot):
    source = setup_source(tmp_path)
    complete_repo, observed_repo = tmp_path / "complete", tmp_path / "observed"
    publish(source, complete_repo, declaration(source))
    publish(source, observed_repo, None)
    complete = saved_from_publication(complete_repo)
    observed = saved_from_publication(observed_repo)
    legacy = replace(complete, evidence={})

    assert complete.artifact_scope == "source-declared complete publication"
    assert observed.artifact_scope == "observed publication"
    assert legacy.artifact_scope == "publication with unknown completion"
    old_evidence = {key: value for key, value in complete.evidence.items() if key != "Validated hand cards"}
    old_index = replace(complete, evidence=old_evidence)
    assert old_index.artifact_scope == "publication with unverified game"
    save_analysis(config := LayeredConfig(tmp_path / "old-preset.ini", tmp_path / "old-user.ini"), old_index)
    assert saved_analyses(config)[0].artifact_scope == old_index.artifact_scope
    assert filter_analyses([complete, observed], {"artifact_scope": observed.artifact_scope}) == [observed]
    assert "Strategy certification: Not independently certified" in complete.details()

    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, complete)
    save_analysis(config, observed)
    assert {entry.artifact_scope for entry in saved_analyses(config)} == {
        complete.artifact_scope,
        observed.artifact_scope,
    }
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    assert dialog.table.horizontalHeaderItem(1).text() == "Artifact scope"
    index = dialog.filter_field.findData("artifact_scope")
    assert index >= 0
    dialog.filter_field.setCurrentIndex(index)
    dialog.filter_value.setCurrentIndex(dialog.filter_value.findData(observed.artifact_scope))
    dialog.apply_filter()
    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, 1).text() == observed.artifact_scope
