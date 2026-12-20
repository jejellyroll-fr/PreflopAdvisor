from preflop_advisor.frequency_estimate_dialog import FrequencyEstimateDialog


def test_frequency_estimate_requires_a_complete_distribution(qtbot):
    dialog = FrequencyEstimateDialog(("Call", "Raise"))
    qtbot.addWidget(dialog)

    assert not dialog.submit.isEnabled()
    dialog.inputs["Call"].setValue(60)
    dialog.inputs["Raise"].setValue(39)
    assert not dialog.submit.isEnabled()
    assert dialog.total_label.text() == "Allocated: 99%"

    dialog.inputs["Raise"].setValue(40)

    assert dialog.submit.isEnabled()
    assert dialog.estimate() == {"Call": 0.6, "Raise": 0.4}


def test_frequency_estimate_refuses_duplicate_or_empty_actions():
    import pytest

    with pytest.raises(ValueError):
        FrequencyEstimateDialog(())
    with pytest.raises(ValueError):
        FrequencyEstimateDialog(("Call", "Call"))
