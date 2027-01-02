"""A pinned publication cannot be redirected through a replaced directory."""

import pytest

from preflop_advisor.strategy_generation import GenerationError, pin_current_generation

from .publication_fixtures import declaration, publish, setup_source


@pytest.mark.parametrize("redirect", ["generation", "generations", "repository"])
def test_pinned_publication_rejects_directory_symlink(tmp_path, redirect):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    original = {
        "generation": generation.directory,
        "generations": generation.directory.parent,
        "repository": repository,
    }[redirect]
    moved = tmp_path / "moved"
    original.rename(moved)
    try:
        original.symlink_to(moved, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    with pytest.raises(GenerationError):
        generation.check_available()
    assert not generation.manifest_unchanged()
    assert generation.node_issue(["0.rng", "2.rng"])
