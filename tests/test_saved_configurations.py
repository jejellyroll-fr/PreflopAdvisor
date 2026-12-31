"""Configured simulations remain declarations without verified artifacts."""

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_configuration_dialog import SavedConfigurationDialog
from preflop_advisor.saved_configurations import saved_configurations


def test_configuration_identity_and_search(tmp_path):
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    config.set("TreeInfos", "Table2", "6,1,PLO,missing/path,Example, with comma")
    config.set("TreeInfos", "Table2.ante", "0.1")
    config.set("TreeInfos", "Table1", "2,1,NL,other/path,Heads up")
    entries = saved_configurations(config)
    assert [entry.key.lower() for entry in entries] == ["table1", "table2"]
    entry = entries[1]
    assert entry.description == "Example, with comma"
    assert entry.matches("plo ante=0.1")
    assert not entry.matches("plo NL")
    assert len(entry.digest) == 64
    config.set("TreeInfos", "Table2.ante", "0.2")
    assert saved_configurations(config)[1].digest != entry.digest


def test_configuration_browser_is_read_only(tmp_path, qtbot):
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    config.set("TreeInfos", "Table1", "6,100,PLO,missing/path,Example")
    dialog = SavedConfigurationDialog(config, None)
    qtbot.addWidget(dialog)
    assert dialog.table.rowCount() == 1
    assert dialog.table.horizontalHeaderItem(3).text() == "Stack (bb)"
    assert dialog.table.item(0, 3).text() == "100"
    dialog.table.selectRow(0)
    assert "Configuration SHA-256" in dialog.details.toPlainText()
    dialog.search.setText("not present")
    assert dialog.table.rowCount() == 0
    assert dialog.details.toPlainText() == ""
    dialog.search.setText("PLO")
    assert dialog.table.rowCount() == 1
