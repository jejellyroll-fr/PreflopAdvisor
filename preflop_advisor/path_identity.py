"""Canonical identities for filesystem resources used as cache keys.

Keep the configured or displayed path separately. This module returns an internal key
that folds lexical aliases and symlink aliases for the current operating system.
"""

import os


def canonical_resource_path(path: str | os.PathLike[str]) -> str:
    """Return the platform-native canonical identity for *path*.

    Relative components, ``.``/``..``, and redundant separators are normalized; existing
    symlinks are resolved; and ``normcase`` applies only the case/separator rules of the
    running platform. In particular, this does not lowercase paths on POSIX because a
    filesystem's case sensitivity can vary by volume. ``realpath`` also handles a path
    whose final component does not exist by resolving its existing prefix.

    The result is intended for internal registry, lock, and cache keys. Callers should
    retain the original configured path for display and user-facing messages.
    """
    raw_path = os.fspath(path)
    if not raw_path:
        raise ValueError("resource path must not be empty")
    absolute = os.path.abspath(os.path.normpath(raw_path))
    return os.path.normcase(os.path.realpath(absolute))
