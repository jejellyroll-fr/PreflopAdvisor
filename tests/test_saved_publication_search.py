"""Published solves remain searchable by their declared context and generation."""

from dataclasses import replace

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import (
    filter_analyses,
    save_analysis,
    saved_analyses,
    saved_from_publication,
)
from preflop_advisor.strategy_generation import publish_generation


def test_publication_search_uses_seat_count_and_generation_after_restart(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n1;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    generation = publish_generation(
        source,
        repository,
        context={"game": "PLO4", "seats": 2, "seat_order": ["SB", "BB"], "rake": None},
        provenance={"source": "synthetic", "format": "Monker .rng"},
    )
    entry = saved_from_publication(repository)
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    restored = saved_analyses(LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini"))
    assert filter_analyses(restored, {"dimension:seat_count": "2", "dimension:generation": generation}) == restored
    assert filter_analyses(restored, {"dimension:rake": None}) == restored
    assert filter_analyses(restored, {"dimension:seat_count": "6"}) == []
    legacy = replace(entry, dimensions={"game": "PLO4", "seats": 2})
    assert filter_analyses([legacy], {"dimension:seat_count": "2", "dimension:generation": generation}) == [legacy]
