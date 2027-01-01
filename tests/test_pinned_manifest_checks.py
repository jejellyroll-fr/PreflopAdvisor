"""Repeated study checks retain publication identity without rehashing stable manifests."""

import pytest

from preflop_advisor import strategy_generation as generation

from .publication_fixtures import declaration, publish, setup_source


def test_stable_manifest_is_not_rehashed_for_each_exercise(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    monkeypatch.setattr(generation, "_version_is_stable", lambda _: True)
    pinned = generation.pin_current_generation(repository)

    def unexpected_hash(*_):
        raise AssertionError("A verified stable manifest should not be rehashed")

    monkeypatch.setattr(generation, "_sha256", unexpected_hash)
    for _ in range(10):
        pinned.check_available()
    manifest = pinned.directory / generation.MANIFEST_NAME
    manifest.write_bytes(manifest.read_bytes() + b" ")
    with pytest.raises(generation.GenerationError, match="changed"):
        pinned.check_available()
    manifest.unlink()
    with pytest.raises(generation.GenerationError, match="unavailable"):
        pinned.check_available()


def test_recent_manifest_is_rehashed_even_with_identical_metadata(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    monkeypatch.setattr(generation, "_version_is_stable", lambda _: False)
    pinned = generation.pin_current_generation(repository)
    manifest = pinned.directory / generation.MANIFEST_NAME
    original = manifest.read_bytes()
    version = pinned.manifest_version
    monkeypatch.setattr(generation, "_file_version", lambda _: version)
    pinned.check_available()
    manifest.write_bytes(b"!" + original[1:])
    with pytest.raises(generation.GenerationError, match="changed"):
        pinned.check_available()
