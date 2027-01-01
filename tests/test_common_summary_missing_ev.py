from preflop_advisor.paired_reach_dialog import _common_summary


def test_common_summary_accepts_omitted_ev():
    common = {
        "reference": "baseline",
        "complete": False,
        "matched_exposure": 0.5,
        "reference_exposure": 1.0,
        "baseline": {"frequencies": None},
        "scenario": {"frequencies": None},
    }
    assert _common_summary(common, "bb").count("conditional EVs Unavailable") == 2
