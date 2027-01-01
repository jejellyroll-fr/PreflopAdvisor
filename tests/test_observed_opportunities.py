"""The FPDB opportunity export stays separate from example and range analytics."""

import hashlib
import json
import os
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from preflop_advisor import observed_opportunities
from preflop_advisor.hand_review import NodeMatcher
from preflop_advisor.observed_opportunities import load_opportunities
from preflop_advisor.reference_export import write_reference


def export_payload() -> dict[str, object]:
    review = {
        "version": 1,
        "schema": "fpdb-3/preflop-hand-review",
        "hands": [
            {
                "hand_id": "12345",
                "hero": "BU",
                "hero_cards": "AhKs4h3s",
                "game": "PLO",
                "table_size": 6,
                "game_type": "ring",
                "actions": [{"seat": "BU", "action": "Fold"}],
                "selected_decision": 0,
            }
        ],
    }
    return {
        "schema": "fpdb-3.preflop-opportunities",
        "schema_version": 1,
        "kind": "observed_preflop_opportunities",
        "generator": {},
        "selection": {
            "method": "all_eligible",
            "spots": ["bu_unopened"],
            "scope": {"game": "PLO", "table_size": 6, "game_type": "ring"},
            "filters": {},
            "hero": "<redacted>",
        },
        "coverage": {
            "candidate_hands": 1,
            "eligible_hands": 1,
            "eligible_decisions": 1,
            "exported_decisions": 1,
            "exclusions": {},
            "unavailable": 0,
        },
        "decisions": [{"hand_id": 12345, "action_index": 0, "spot": "bu_unopened", "review": review}],
        "redactions": [],
        "limitations": [],
        "disclosure": {},
    }


def write_export(tmp_path, document: dict[str, object]) -> str:
    path = tmp_path / "opportunities.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    digest = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    manifest = {
        "schema": document["schema"],
        "schema_version": document["schema_version"],
        "kind": document["kind"],
        "generator": document["generator"],
        "selection": document["selection"],
        "coverage": document["coverage"],
        "config": document["disclosure"],
        "redactions": document["redactions"],
        "counts": {
            "decisions": len(document["decisions"]),  # type: ignore[arg-type]
            "hands": document["coverage"]["eligible_hands"],  # type: ignore[index]
        },
        "content_hash": digest,
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return str(path)


def test_verified_export_keeps_selection_and_matching_coverage_separate(tmp_path) -> None:
    path = write_export(tmp_path, export_payload())

    report = load_opportunities(path, NodeMatcher([]))

    assert report.candidate_hands == report.eligible_hands == 1
    assert report.eligible_decisions == report.exported_decisions == 1
    assert report.matched == report.priced == 0
    assert report.match_rate == 0
    assert report.ev_coverage == 0
    assert report.error_rate is None
    assert report.decision_spots == ("bu_unopened",)
    assert report.by_spot[0].exported == 1


@pytest.mark.parametrize("version", [True, 1.0])
@pytest.mark.parametrize("location", ["document", "manifest"])
def test_opportunity_schema_version_requires_an_integer(tmp_path, version, location):
    document = export_payload()
    if location == "document":
        document["schema_version"] = version
    path = write_export(tmp_path, document)
    if location == "manifest":
        manifest_path = tmp_path / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["schema_version"] = version
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="version"):
        load_opportunities(path, NodeMatcher([]))


def test_non_string_spot_is_rejected_as_invalid_selection(tmp_path):
    document = export_payload()
    document["selection"]["spots"] = [["bu_unopened"]]
    path = write_export(tmp_path, document)
    with pytest.raises(ValueError, match="unsupported spot"):
        load_opportunities(path, NodeMatcher([]))


def test_reference_export_cannot_replace_its_fpdb_inputs(tmp_path) -> None:
    path = write_export(tmp_path, export_payload())
    report = load_opportunities(path, NodeMatcher([]))
    assert report.reference is not None
    sources = (Path(path), tmp_path / "manifest.json")
    originals = [source.read_bytes() for source in sources]
    for source in sources:
        with pytest.raises(ValueError, match="FPDB opportunity export or manifest"):
            write_reference(report.reference, source)
    alias = tmp_path / "alias.json"
    try:
        os.link(sources[0], alias)
    except OSError:
        pass  # Some filesystems do not support hard links.
    else:
        with pytest.raises(ValueError, match="FPDB opportunity export or manifest"):
            write_reference(report.reference, alias)
    assert [source.read_bytes() for source in sources] == originals
    output = tmp_path / "reference.json"
    write_reference(report.reference, output)
    assert json.loads(output.read_text())["source_manifest_digest"] == report.reference.manifest_digest
    assert str(tmp_path) not in output.read_text()


@pytest.mark.parametrize("name", ["opportunities.json", "manifest.json"])
@pytest.mark.parametrize("change_during_write", [False, True])
def test_reference_rejects_changed_fpdb_inputs_atomically(tmp_path, monkeypatch, name, change_during_write):
    path = write_export(tmp_path, export_payload())
    report = load_opportunities(path, NodeMatcher([]))
    assert report.reference is not None
    source = tmp_path / name
    output = tmp_path / "reference.json"
    output.write_text("previous", encoding="utf-8")

    def change_source():
        source.write_bytes(source.read_bytes() + b" ")

    if change_during_write:
        original = json.JSONEncoder.iterencode

        def encode(self, *args, **kwargs):
            change_source()
            return original(self, *args, **kwargs)

        monkeypatch.setattr(json.JSONEncoder, "iterencode", encode)
    else:
        change_source()
    with pytest.raises(ValueError, match="FPDB source changed"):
        write_reference(report.reference, output)
    assert output.read_text(encoding="utf-8") == "previous"


def test_reference_rejects_missing_fpdb_input_and_honors_cancellation(tmp_path):
    path = write_export(tmp_path, export_payload())
    report = load_opportunities(path, NodeMatcher([]))
    assert report.reference is not None
    with pytest.raises(InterruptedError):
        report.reference.check_available(lambda: True)
    (tmp_path / "manifest.json").unlink()
    with pytest.raises(ValueError, match="FPDB source unavailable"):
        write_reference(report.reference, tmp_path / "reference.json")
    assert not (tmp_path / "reference.json").exists()


@pytest.mark.parametrize("remove", [False, True])
def test_reference_rejects_path_replacement_during_final_hash(tmp_path, monkeypatch, remove):
    from preflop_advisor.reference_export import ReferenceSource

    path = write_export(tmp_path, export_payload())
    report = load_opportunities(path, NodeMatcher([]))
    assert report.reference is not None
    output = tmp_path / "reference.json"
    output.write_text("previous", encoding="utf-8")
    original = ReferenceSource.check_available
    checks = 0

    def check(source, cancelled=None):
        nonlocal checks
        if source.path == Path(path).absolute():
            checks += 1
            if checks == 2:
                replaced = False

                def replace_during_read():
                    nonlocal replaced
                    if not replaced:
                        replaced = True
                        if remove:
                            source.path.unlink()
                        else:
                            replacement = tmp_path / "replacement.json"
                            replacement.write_bytes(source.path.read_bytes())
                            replacement.replace(source.path)
                    return False

                return original(source, replace_during_read)
        return original(source, cancelled)

    monkeypatch.setattr(ReferenceSource, "check_available", check)
    with pytest.raises(ValueError, match="FPDB source (changed|unavailable)"):
        write_reference(report.reference, output)
    assert output.read_text(encoding="utf-8") == "previous"


def test_export_refuses_a_document_that_does_not_match_the_manifest(tmp_path) -> None:
    document = export_payload()
    path = write_export(tmp_path, document)
    document["coverage"]["candidate_hands"] = 2  # type: ignore[index]
    (tmp_path / "opportunities.json").write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError, match="content_hash"):
        load_opportunities(path, NodeMatcher([]))


def test_fpdb_flat_review_entry_is_read_as_a_single_hand(tmp_path) -> None:
    document = export_payload()
    row = document["decisions"][0]  # type: ignore[index]
    row["review"] = row["review"]["hands"][0]
    report = load_opportunities(write_export(tmp_path, document), NodeMatcher([]))
    assert report.exported_decisions == 1
    assert report.decision_spots == ("bu_unopened",)


def test_flat_review_with_an_unknown_version_is_refused(tmp_path) -> None:
    document = export_payload()
    row = document["decisions"][0]  # type: ignore[index]
    row["review"] = {**row["review"]["hands"][0], "version": 999}
    with pytest.raises(ValueError, match="version"):
        load_opportunities(write_export(tmp_path, document), NodeMatcher([]))


def test_export_refuses_duplicate_scoped_decision_ids(tmp_path) -> None:
    document = export_payload()
    document["decisions"].append(dict(document["decisions"][0]))  # type: ignore[index]
    document["coverage"]["eligible_decisions"] = 2  # type: ignore[index]
    document["coverage"]["exported_decisions"] = 2  # type: ignore[index]
    path = write_export(tmp_path, document)

    with pytest.raises(ValueError, match="duplicate observed decision id"):
        load_opportunities(path, NodeMatcher([]))


def test_export_rejects_more_distinct_hands_than_declared_eligible(tmp_path) -> None:
    document = export_payload()
    second = deepcopy(document["decisions"][0])
    second["hand_id"] = 12346
    second["review"]["hands"][0]["hand_id"] = "12346"
    document["decisions"].append(second)
    document["coverage"].update(eligible_decisions=2, exported_decisions=2)
    with pytest.raises(ValueError, match="exported hands exceed"):
        load_opportunities(write_export(tmp_path, document), NodeMatcher([]))


def test_export_reconciles_unmatched_decisions_without_requiring_all_hands_to_export(tmp_path) -> None:
    document = export_payload()
    document["coverage"].update(eligible_hands=2, candidate_hands=2, eligible_decisions=2)
    with pytest.raises(ValueError, match="spot_not_matched"):
        load_opportunities(write_export(tmp_path, document), NodeMatcher([]))
    document["coverage"]["exclusions"] = {"spot_not_matched": 1}
    report = load_opportunities(write_export(tmp_path, document), NodeMatcher([]))
    assert report.eligible_hands == 2 and report.exported_decisions == 1


def test_large_import_can_be_cancelled_between_decision_batches(tmp_path) -> None:
    path = write_export(tmp_path, export_payload())

    with pytest.raises(InterruptedError, match="cancelled"):
        load_opportunities(path, NodeMatcher([]), cancelled=lambda: True)


def test_import_bounds_reads_even_if_file_grows(tmp_path, monkeypatch) -> None:
    path = tmp_path / "opportunities.json"
    path.write_bytes(b"{}")
    monkeypatch.setattr(observed_opportunities, "MAX_EXPORT_BYTES", 64)
    grown = False

    def grow():
        nonlocal grown
        if not grown:
            with path.open("ab") as output:
                output.write(b" " * 100)
            grown = True
        return False

    with pytest.raises(ValueError, match="64 byte import limit"):
        observed_opportunities._read_json(path, grow)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows may deny replacing an open file")
def test_import_rejects_replaced_file_during_read(tmp_path) -> None:
    path = tmp_path / "opportunities.json"
    path.write_text('{"value": 1}', encoding="utf-8")
    calls = 0

    def replace_file():
        nonlocal calls
        calls += 1
        if calls == 2:
            replacement = tmp_path / "replacement.json"
            replacement.write_text('{"value": 2}', encoding="utf-8")
            replacement.replace(path)
        return False

    with pytest.raises(ValueError, match="changed during import"):
        observed_opportunities._read_json(path, replace_file)


def test_import_rejects_in_place_change_during_read(tmp_path) -> None:
    path = tmp_path / "opportunities.json"
    path.write_text('{"value": 1}', encoding="utf-8")
    calls = 0

    def modify_file():
        nonlocal calls
        calls += 1
        if calls == 2:
            path.write_text('{"value": 200}', encoding="utf-8")
        return False

    with pytest.raises(ValueError, match="changed during import"):
        observed_opportunities._read_json(path, modify_file)


def test_import_can_cancel_before_reading(tmp_path) -> None:
    path = tmp_path / "opportunities.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(InterruptedError, match="cancelled"):
        observed_opportunities._read_json(path, lambda: True)


def test_import_can_cancel_during_reference_construction(tmp_path, monkeypatch) -> None:
    from preflop_advisor import reference_export

    path = write_export(tmp_path, export_payload())
    build_row = reference_export._reference_row
    cancelled = False

    def build_and_cancel(*args, **kwargs):
        nonlocal cancelled
        row = build_row(*args, **kwargs)
        cancelled = True
        return row

    monkeypatch.setattr(reference_export, "_reference_row", build_and_cancel)
    with pytest.raises(InterruptedError, match="frequency reference construction cancelled"):
        load_opportunities(path, NodeMatcher([]), cancelled=lambda: cancelled)


def test_import_progress_uses_one_denominator_for_validation_and_matching(tmp_path) -> None:
    path = write_export(tmp_path, export_payload())
    progress: list[tuple[int, int]] = []

    load_opportunities(path, NodeMatcher([]), progress=lambda done, total: progress.append((done, total)))

    assert progress == [(1, 2), (2, 2)]


def test_export_refuses_hand_metadata_outside_declared_selection_scope(tmp_path) -> None:
    document = export_payload()
    row = document["decisions"][0]  # type: ignore[index]
    hand = row["review"]["hands"][0]  # type: ignore[index]
    hand.update(game="NL", hero_cards="AhKs", table_size=2, game_type="tour", tournament=True)
    path = write_export(tmp_path, document)

    with pytest.raises(ValueError, match="conflicts with the PLO4 cash 6-max selection"):
        load_opportunities(path, NodeMatcher([]))


def test_flat_review_accepts_the_hand_id_alias(tmp_path) -> None:
    document = export_payload()
    row = document["decisions"][0]  # type: ignore[index]
    hand = row["review"]["hands"][0]
    hand["id"] = hand.pop("hand_id")
    row["review"] = hand
    assert load_opportunities(write_export(tmp_path, document), NodeMatcher([])).exported_decisions == 1
