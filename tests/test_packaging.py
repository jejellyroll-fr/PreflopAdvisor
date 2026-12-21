import json

from preflop_advisor.paths import package_file


def test_bundled_aurora_artwork_has_provenance_and_packaged_layers():
    folder = package_file("table-skins/aurora")
    manifest_path = f"{folder}/skin.json"
    with open(manifest_path, encoding="utf-8") as source:
        manifest = json.load(source)
    assert {"author", "source", "license", "changes"} <= manifest.keys()
    assert manifest["license"] == "MIT"
    for layer in ("background", "table_felt", "table_frame", "player_frame", "player_active_frame"):
        with open(f"{folder}/{layer}.svg", encoding="utf-8") as source:
            assert "<svg" in source.read()
