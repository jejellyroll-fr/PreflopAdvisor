from preflop_advisor.saved_analysis_catalog import SavedAnalysis, _publication_dimensions


def test_legacy_null_is_unavailable_and_producer_generation_is_preserved():
    dimensions = _publication_dimensions({"context": {"generation": "producer"}, "generation_id": "id"})
    assert dimensions["generation"] == "producer"
    entry = SavedAnalysis(
        path="manifest",
        artifact_sha256="hash",
        source_sha256="",
        policy_hash="",
        context_hash="",
        dimensions=dimensions | {"rake": "null"},
        rows=0,
        rows_with_ev=0,
        context_status="unknown",
        file_mtime_ns=0,
        file_size=0,
        kind="published strategy generation",
        evidence={"Generation": "id"},
    )
    assert entry.matches_filters({"dimension:rake": None, "dimension:generation": "id"})
