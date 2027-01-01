"""Published inventory evidence is stable across generations and searchable."""

from preflop_advisor.saved_analysis_catalog import filter_analyses, saved_from_publication
from preflop_advisor.strategy_generation import _context_id, publish_generation

from .publication_fixtures import CONTEXT, PROVENANCE, declaration, setup_source


def test_producer_generation_is_preserved(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish_generation(source, repository, context=CONTEXT | {"generation": "producer-v1"}, provenance=PROVENANCE)
    entry = saved_from_publication(repository)
    assert entry.filter_value("evidence:Producer generation") == "producer-v1"
    assert entry.filter_value("dimension:generation") == entry.evidence["Generation"]


def test_inventory_identity_tracks_source_bytes_not_generation(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    context = CONTEXT | {"quality_target": "exploitability <= 0.1 bb"}
    contract = declaration(source) | {"context_id": _context_id(context)}
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=contract)
    first = saved_from_publication(repository)
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=contract)
    second = saved_from_publication(repository)
    digest = first.evidence["Source inventory SHA-256"]
    assert len(digest) == 64
    assert first.artifact_sha256 != second.artifact_sha256
    assert second.evidence["Source inventory SHA-256"] == digest
    assert first.evidence["Inventory files"] == 2
    assert first.evidence["Declared nodes"] == 1
    assert first.evidence["Declared quality target"] == context["quality_target"]
    assert first.source_sha256 == ""
    assert filter_analyses([first, second], {"evidence:Source inventory SHA-256": digest}) == [first, second]

    (source / "2.rng").write_text("(3K)(4A)\n0.75;42\n", encoding="utf-8")
    publish_generation(source, repository, context=CONTEXT, provenance=PROVENANCE)
    changed = saved_from_publication(repository)
    assert changed.evidence["Source inventory SHA-256"] != digest
    assert "Declared nodes" not in changed.evidence
    assert "Declared quality target" not in changed.evidence
    assert filter_analyses([first, changed], {"evidence:Declared quality target": None}) == [changed]
