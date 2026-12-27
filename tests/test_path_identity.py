"""Canonical identities for paths used as internal resource keys."""

import os

import pytest

from preflop_advisor.path_identity import canonical_resource_path


def test_lexical_aliases_have_one_canonical_identity(tmp_path):
    folder = tmp_path / "ranges"
    folder.mkdir()
    aliases = (
        os.path.join(str(tmp_path), "unused", "..", "ranges", "."),
        str(folder) + os.sep,
    )

    expected = canonical_resource_path(folder)
    assert all(canonical_resource_path(alias) == expected for alias in aliases)


def test_relative_and_absolute_spellings_have_one_identity(tmp_path, monkeypatch):
    folder = tmp_path / "ranges"
    folder.mkdir()
    monkeypatch.chdir(tmp_path)

    assert canonical_resource_path("ranges") == canonical_resource_path(folder)


def test_existing_symlink_and_target_have_one_identity(tmp_path):
    target = tmp_path / "ranges"
    alias = tmp_path / "ranges-alias"
    target.mkdir()
    try:
        alias.symlink_to(target, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"directory symlinks are unavailable: {error}")

    assert canonical_resource_path(alias) == canonical_resource_path(target)


def test_pathlike_input_and_nonexistent_tail_are_supported(tmp_path):
    unresolved = tmp_path / "ranges" / "not-created" / ".." / "future"

    assert canonical_resource_path(unresolved) == canonical_resource_path(tmp_path / "ranges" / "future")


def test_empty_path_is_rejected():
    with pytest.raises(ValueError, match="must not be empty"):
        canonical_resource_path("")


def test_parent_traversal_resolves_symlink_before_normalizing(tmp_path):
    if os.name == "nt":
        pytest.skip("Windows normalizes parent traversal before resolving directory symlinks")
    real_parent = tmp_path / "real"
    target = real_parent / "branch"
    target.mkdir(parents=True)
    (real_parent / "ranges").mkdir()
    (tmp_path / "ranges").mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(target, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"directory symlinks are unavailable: {error}")

    traversed = alias / ".." / "ranges"

    assert canonical_resource_path(traversed) == canonical_resource_path(real_parent / "ranges")
    assert canonical_resource_path(traversed) != canonical_resource_path(tmp_path / "ranges")
