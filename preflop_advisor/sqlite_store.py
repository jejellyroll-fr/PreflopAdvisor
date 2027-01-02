#!/usr/bin/env python3
"""Per-tree-folder SQLite hand lookup, as an alternative to reading the range files.

Reading a hand out of a ``.rng`` file means scanning it: the file holds one line pair per
hand, and a Monker PLO5 export runs to tens of thousands of them. The in-memory cache
amortizes that per file, at the price of holding the file in RAM. A ``preflop.db`` next to
the ranges turns the same question into an indexed lookup that costs neither.

Off by default. ``UseDatabase=yes`` in ``[TreeReader]`` turns it on; anything that fails --
an unwritable folder, a corrupt database -- degrades to reading the range files rather
than to an error, since that path is still there and still works.

Two deliberate departures from ksoeze/PreflopAdvisor e88cb01, which this is ported from:

* **Every range file is ingested**, not only the ones a probe run of the grid asked for.
  Partial ingestion makes the database disagree with the folder, and a file that exists on
  disk but not in the database reads as an action the tree does not have -- silently.
* **The range files are kept.** Upstream offers to delete them once the database is built,
  which cannot be reconciled with rebuilding it when they change.
"""

import contextlib
import hashlib
import logging
import math
import os
import sqlite3
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from . import file_identity
from .errors import RangeFilesChanging
from .hand_convert_helper import normalize_monker_hand
from .path_identity import canonical_resource_path
from .rng_format import parse_values
from .strategy_generation import _version_is_stable

logger = logging.getLogger(__name__)


class Progress(Protocol):
    """What reports the progress of a build, as the GUI layer supplies it."""

    def update(self, done: int, total: int) -> None: ...

    def close(self) -> None: ...


class ProgressFactory(Protocol):
    """Builds a :class:`Progress` for one folder and one file count."""

    def __call__(self, folder: str, total: int) -> Progress: ...


class Ingestible(Protocol):
    """The part of a database connection :meth:`TreeStore._ingest` uses.

    Positional-only, because that is how ``sqlite3.Connection`` declares it.
    """

    def executemany(self, statement: str, parameters: Iterable[Any], /) -> Any: ...


DB_NAME = "preflop.db"
RANGE_READER_VERSION = "range-parser-v2"

#: Bumped when the schema or the ingestion changes in a way that invalidates a database
#: built by an earlier version. Version 2 makes ``ev`` nullable and stops dropping the
#: hands whose EV Monker omits, so a version 1 database is missing rows.
SCHEMA_VERSION = "2"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS hands (
    filename TEXT NOT NULL,   -- basename only, e.g. "2.40100.1.rng"
    hand     TEXT NOT NULL,   -- canonical hand string, as convert_hand produces it
    freq     REAL NOT NULL,
    ev       REAL,          -- absent when the board makes the hand impossible
    PRIMARY KEY (filename, hand)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

#: Published cache format, independent of the legacy database format.
PUBLISHED_CACHE_FORMAT_VERSION = "2"
StoreKey = str | tuple[str, str]

#: Published stores also distinguish the reader's filename filter.
_MAX_OPEN_STORES = 64
_MAX_FAILED_FOLDERS = 256
_PUBLISHED_CACHE_LOCK_TIMEOUT = 30.0
_STORES: OrderedDict[StoreKey, "TreeStore"] = OrderedDict()

#: Folders whose build failed, and the fingerprint it failed on. Keeps a failure from
#: being re-lived on every grid refresh.
_FAILED: OrderedDict[StoreKey, str] = OrderedDict()

# The registry lock protects only the dictionaries and generation counters below. A
# per-folder lock serializes fingerprint checks and store construction without holding a
# global lock across range-file I/O or the GUI progress callback.
# Lock order: acquire a folder lock before briefly acquiring the registry lock. Never
# acquire a folder or connection lock while the registry lock is held; close connections
# only after removing them from the registry and releasing its lock.
_REGISTRY_LOCK = threading.RLock()
_FOLDER_LOCKS: dict[str, threading.RLock] = {}
_FOLDER_LOCK_USERS: dict[str, int] = {}
_BUILDING: dict[str, int] = {}
_FOLDER_EPOCHS: dict[str, int] = {}
_REGISTRY_EPOCH = 0

#: Set by the GUI layer to a callable ``(folder, total) -> progress`` where progress has
#: ``update(done, total)`` and ``close()``. Left unset everywhere else, so this module
#: never imports a toolkit and stays usable from tests and scripts.
_PROGRESS_FACTORY: ProgressFactory | None = None
_PROGRESS_THREAD_ID: int | None = None


class _PublishedCacheBusy(sqlite3.OperationalError):
    """Another process holds the published-cache build lock."""


@contextmanager
def _folder_lock(folder: str) -> Iterator[None]:
    """Share one lock among active callers, then prune the idle registry entry."""
    with _REGISTRY_LOCK:
        lock = _FOLDER_LOCKS.setdefault(folder, threading.RLock())
        _FOLDER_LOCK_USERS[folder] = _FOLDER_LOCK_USERS.get(folder, 0) + 1
    try:
        with lock:
            yield
    finally:
        with _REGISTRY_LOCK:
            users = _FOLDER_LOCK_USERS[folder] - 1
            if users:
                _FOLDER_LOCK_USERS[folder] = users
            else:
                _FOLDER_LOCK_USERS.pop(folder, None)
                if _FOLDER_LOCKS.get(folder) is lock:
                    _FOLDER_LOCKS.pop(folder, None)


def set_progress_factory(factory: ProgressFactory | None) -> None:
    """Register a progress callback on the thread that owns the UI."""
    global _PROGRESS_FACTORY, _PROGRESS_THREAD_ID
    _PROGRESS_FACTORY = factory
    _PROGRESS_THREAD_ID = threading.get_ident() if factory is not None else None


def clear_stores() -> None:
    """Close and forget every open store, and every remembered failure."""
    global _REGISTRY_EPOCH
    with _REGISTRY_LOCK:
        stores = tuple(_STORES.values())
        _STORES.clear()
        _FAILED.clear()
        # Builds already in progress may not publish after this clear completes.
        _REGISTRY_EPOCH += 1
        _FOLDER_EPOCHS.clear()
    for store in stores:
        store.close()


def _store_key(folder: str, ending: str) -> StoreKey:
    """Legacy databases share a folder; published databases use a reader contract."""
    return (folder, ending) if _published_manifest(folder) is not None else folder


def _key_folder(key: StoreKey) -> str:
    return key[0] if isinstance(key, tuple) else key


def get_store(folder: str, ending: str, *, published_manifest_digest: str | None = None) -> "TreeStore | None":
    """Open the store of a tree folder, building the database if it is missing or stale.

    :param folder: Tree folder holding the range files.
    :param ending: Range file extension, as configured.
    :return: A ready :class:`TreeStore`, or ``None`` if one could not be provided -- in
        which case the caller reads the range files as before.
    """
    # Registry identity must not depend on path spelling. Keep caller-facing paths in
    # ActionProcessor; the store and all internal registry keys use this physical key.
    if not folder:
        logger.warning("No range folder configured; SQLite is unavailable")
        return None
    display_folder = folder
    folder = canonical_resource_path(folder)
    thread_id = threading.get_ident()
    with _REGISTRY_LOCK:
        # DatabaseProgress pumps Qt events on the building thread. A reentrant request
        # must fall back to range files instead of starting another build on the same path.
        if _BUILDING.get(folder) == thread_id:
            return None

    with _folder_lock(folder):
        try:
            fingerprint = tree_fingerprint(folder, ending)
            effective_digest = published_manifest_digest
            if published_manifest_digest is not None:
                manifest = Path(folder) / "generation.json"
                if _manifest_digest(manifest) != published_manifest_digest:
                    raise RangeFilesChanging(f"Published manifest changed: {manifest}")
                key: StoreKey = (folder, ending)
            else:
                detected_manifest = _published_manifest(folder)
                if detected_manifest is not None:
                    effective_digest = _manifest_digest(detected_manifest)
                    key = (folder, ending)
                else:
                    key = folder
        except (OSError, RangeFilesChanging) as error:
            logger.warning("Range folder %s unreadable (%s); reading range files instead", folder, error)
            forget(folder)
            return None

        with _REGISTRY_LOCK:
            store = _STORES.get(key)
            if store is not None:
                _STORES.move_to_end(key)
        if store is not None:
            # Compared on every use: a re-export while the application is open must not
            # keep serving the previous generation.
            if store.fingerprint == fingerprint and store._cache_manifest_digest == effective_digest and store.is_open:
                # clear_stores()/forget() may have detached and closed this instance
                # after the first registry snapshot. Validate identity once more; a
                # concurrent invalidation after this point is ordered after this cache
                # hit, and readers still handle a later close through file fallback.
                with _REGISTRY_LOCK:
                    if _STORES.get(key) is store:
                        return store
            logger.info("Range files of %s changed; rebuilding its database", folder)
            forget(folder, expected_store=store)

        # A failed build is retried only after the input fingerprint changes.
        with _REGISTRY_LOCK:
            if _FAILED.get(key) == fingerprint:
                _FAILED.move_to_end(key)
                return None
            registry_epoch = _REGISTRY_EPOCH
            folder_epoch = _FOLDER_EPOCHS.get(folder, 0)
            _BUILDING[folder] = thread_id

        store = None
        try:
            store = TreeStore(folder, ending, display_folder=display_folder, published_manifest_digest=effective_digest)
            store.ensure_ready()
        except (OSError, sqlite3.Error, RangeFilesChanging) as error:
            if store is not None:
                store.close()
            with _REGISTRY_LOCK:
                if _BUILDING.get(folder) == thread_id:
                    _BUILDING.pop(folder, None)
                not_invalidated = registry_epoch == _REGISTRY_EPOCH and folder_epoch == _FOLDER_EPOCHS.get(folder, 0)
                _FOLDER_EPOCHS.pop(folder, None)
                if not_invalidated:
                    logger.warning("No SQLite store for %s (%s); reading range files instead", folder, error)
                    # Lock contention is transient and must be retried on the next lookup.
                    retry_pinned = effective_digest is not None and isinstance(
                        error, (FileNotFoundError, RangeFilesChanging)
                    )
                    if not isinstance(error, _PublishedCacheBusy) and not retry_pinned:
                        _FAILED[key] = fingerprint
                        _FAILED.move_to_end(key)
                        while len(_FAILED) > _MAX_FAILED_FOLDERS:
                            _FAILED.popitem(last=False)
            return None
        except BaseException:
            if store is not None:
                store.close()
            with _REGISTRY_LOCK:
                if _BUILDING.get(folder) == thread_id:
                    _BUILDING.pop(folder, None)
                    _FOLDER_EPOCHS.pop(folder, None)
            raise

        retired: list[TreeStore] = []
        with _REGISTRY_LOCK:
            if _BUILDING.get(folder) == thread_id:
                _BUILDING.pop(folder, None)
            current = _STORES.get(key)
            if registry_epoch != _REGISTRY_EPOCH or folder_epoch != _FOLDER_EPOCHS.get(folder, 0):
                published = None
            elif current is None:
                _FOLDER_EPOCHS.pop(folder, None)
                _STORES[key] = store
                _STORES.move_to_end(key)
                _FAILED.pop(key, None)
                published = store
            elif current.fingerprint == fingerprint and current._cache_manifest_digest == effective_digest:
                _FOLDER_EPOCHS.pop(folder, None)
                published = current
                _STORES.move_to_end(key)
            else:
                _FOLDER_EPOCHS.pop(folder, None)
                retired.append(current)
                _STORES[key] = store
                _STORES.move_to_end(key)
                _FAILED.pop(key, None)
                published = store
            while len(_STORES) > _MAX_OPEN_STORES:
                evicted_key, evicted_store = _STORES.popitem(last=False)
                if evicted_key == key and published is evicted_store:
                    published = None
                retired.append(evicted_store)
        for old_store in retired:
            old_store.close()
        if published is not store:
            store.close()
        return published


def forget(folder: str, expected_store: "TreeStore | None" = None) -> None:
    """Close a folder's store, optionally only if it is still *expected_store*.

    Registry identity checks and removal are atomic. An old reader can therefore never
    evict a newer generation that replaced the store it originally held.
    """
    if not folder:
        return
    folder = canonical_resource_path(folder)
    with _REGISTRY_LOCK:
        keys = [
            key
            for key, store in _STORES.items()
            if _key_folder(key) == folder and (expected_store is None or store is expected_store)
        ]
        if expected_store is not None and not keys:
            return
        stores = [_STORES.pop(key) for key in keys]
        if expected_store is None:
            for key in tuple(_FAILED):
                if _key_folder(key) == folder:
                    _FAILED.pop(key, None)
            if folder in _BUILDING:
                _FOLDER_EPOCHS[folder] = _FOLDER_EPOCHS.get(folder, 0) + 1
            else:
                _FOLDER_EPOCHS.pop(folder, None)
        else:
            for key in keys:
                _FAILED.pop(key, None)
    for store in stores:
        store.close()


def _published_manifest(folder: str) -> Path | None:
    """Recognize published generations, including copies moved outside a repository."""
    root = Path(folder)
    manifest = root / "generation.json"
    if manifest.is_file():
        return manifest
    if (
        root.parent.name == "generations"
        and len(root.name) == 32
        and all(char in "0123456789abcdef" for char in root.name)
    ):
        if not manifest.is_file():
            raise FileNotFoundError(f"Published generation manifest is missing: {manifest}")
        return manifest
    return None


def _manifest_digest(manifest: Path) -> str:
    return hashlib.sha256(manifest.read_bytes()).hexdigest()


def _generation_cache_path(manifest: Path, ending: str, manifest_digest: str) -> Path:
    """Include the manifest and ingestion contract in the derived cache identity."""
    identity = f"published-cache-v{PUBLISHED_CACHE_FORMAT_VERSION}\n{manifest.parent.name}\n{manifest_digest}\n{SCHEMA_VERSION}\n{RANGE_READER_VERSION}\n{ending}"
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    generation = manifest.parent
    if (
        generation.parent.name == "generations"
        and len(generation.name) == 32
        and all(char in "0123456789abcdef" for char in generation.name)
    ):
        return generation.parent.parent / "cache" / generation.name / key / DB_NAME
    # A saved publication may have been copied or renamed. Keep its cache
    # beside the copy. Separate copies have different file fingerprints.
    key = hashlib.sha256(f"{identity}\n{generation}".encode()).hexdigest()
    return generation.parent / ".preflopadvisor-cache" / manifest_digest / key / DB_NAME


def _check_generation_cache_path(database: Path) -> None:
    """Keep derived SQLite files out of published trees, including through symlinks."""
    cache_root = database.parents[2]
    directories = (cache_root, database.parent.parent, database.parent)
    files = (database, Path(f"{database}.sha256"), database.parent / "build-lock.db")
    sidecars = tuple(Path(f"{file}{suffix}") for file in files for suffix in ("-journal", "-wal", "-shm"))
    if any(path.is_symlink() for path in (*directories, *files, *sidecars)):
        raise OSError("Published generation cache must not contain symbolic links")
    # SQLite can recover or write a database through a hard link even when
    # the cache path itself is outside the publication.
    for path in (*files, *sidecars):
        try:
            if path.stat().st_nlink > 1:
                raise OSError("Published generation cache must not contain hard links")
        except FileNotFoundError:
            continue
    if any(Path(f"{database}{suffix}").exists() for suffix in ("-journal", "-wal", "-shm")):
        raise OSError("Published generation cache has an active SQLite sidecar")


def _cache_file_version(path: Path) -> tuple[int, int, int, int, int]:
    return file_identity.file_version(path)


def _cache_content_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verified_cache_identity(database: Path) -> tuple[tuple[int, int, int, int, int], str] | None:
    """Verify the published cache against the digest recorded by its builder."""
    try:
        before = _cache_file_version(database)
        with Path(f"{database}.sha256").open(encoding="ascii") as marker:
            expected = marker.read(66).strip()
        if len(expected) != 64 or _cache_content_digest(database) != expected:
            return None
        return (before, expected) if _cache_file_version(database) == before else None
    except (OSError, UnicodeError):
        return None


def _write_cache_digest(database: Path, digest: str) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".cache-digest-", dir=database.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as output:
            output.write(digest + "\n")
        os.replace(temporary, f"{database}.sha256")
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def _read_only_cache_uri(path: str) -> str:
    # Published caches are immutable while open. Ignore any SQLite WAL and
    # never let a reader create journal files beside the cache.
    return Path(path).as_uri() + "?mode=ro&immutable=1"


RangeVersion = tuple[int, int, int, int, int]


def _range_version(stat: os.stat_result) -> RangeVersion:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _range_versions(folder: str, ending: str) -> dict[str, RangeVersion]:
    with os.scandir(folder) as entries:
        return {
            entry.name: _range_version(os.stat(entry.path))
            for entry in entries
            if entry.name.endswith(ending) and entry.is_file()
        }


def tree_fingerprint(folder: str, ending: str) -> str:
    """Identify each range file's name, identity, size and modification/change times.

    Every file, not merely how many there are and which is the newest. Putting one file
    back from an older export leaves both of those untouched, and the stale database
    would go on being accepted -- answering with ranges the solver has replaced, which is
    the one thing nothing here may do.

    :return: An opaque string to compare against the one stored in the database.
    """
    if not folder:
        raise FileNotFoundError("No range folder configured")
    folder = canonical_resource_path(folder)
    return _versions_fingerprint(folder, _range_versions(folder, ending), ending)


def _versions_fingerprint(folder: str, versions: dict[str, RangeVersion], ending: str) -> str:
    digest = hashlib.sha256((RANGE_READER_VERSION + "\n").encode())
    manifest = _published_manifest(folder)
    if manifest is not None:
        digest.update((_manifest_digest(manifest) + "\n").encode())
        # A published cache path includes the ingestion contract. The
        # in-memory registry and stored fingerprint must distinguish it too,
        # even when two filename filters happen to match the same files.
        digest.update(
            f"published-cache:{PUBLISHED_CACHE_FORMAT_VERSION}:{SCHEMA_VERSION}:{len(ending)}:{ending}\n".encode()
        )
    for name, (device, inode, size, mtime, ctime) in sorted(versions.items()):
        digest.update(f"{name}:{device}:{inode}:{size}:{mtime}:{ctime}\n".encode())
    return f"{len(versions)}:{digest.hexdigest()}"


def _strict_range_rows(path: str) -> Iterator[tuple[str, float, float | None]]:
    """Preserve malformed values as invalid rows so strict readers can reject them."""
    with open(path, "r", encoding="utf-8-sig") as handle:
        lines = (line.strip() for line in handle if line.strip())
        for hand in lines:
            values = parse_values(next(lines, ""))
            try:
                key = normalize_monker_hand(hand)
            except (AttributeError, IndexError, KeyError):
                continue
            if values is None:
                yield key, math.inf, None
            else:
                frequency, ev = values
                yield (
                    key,
                    frequency if math.isfinite(frequency) else math.inf,
                    (ev if ev is None or math.isfinite(ev) else math.inf),
                )


def parse_range_file(path: str, normalize: bool = True) -> Iterator[tuple[str, float, float | None]]:
    """Yield ``(hand, frequency, ev)`` from a range file; ``ev`` may be ``None``.

    Tolerant of a header and of stray lines: a line that does not read as values is a
    pending hand, the next one that does is its values, and anything that never pairs up
    is skipped. Hands are stored canonically, so a Monker 2 export is queried like any
    other.

    :param normalize: ``True`` (the default) hands back the canonical key the reader
        looks up. ``False`` hands back the key as the file spells it, which is the only
        way to ask whether a file *needed* normalising -- telling a Monker 2 export from
        a Monker 1 one is a question about exactly the spelling normalisation erases.
    """
    with open(path, "r", encoding="utf-8-sig") as handle:
        pending = None
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            if pending is None:
                pending = line
                continue
            # A line is values when it reads as one, not when it carries a
            # semicolon: Monker omits the EV for a hand the board makes
            # impossible and writes the frequency alone, which the previous
            # test mistook for the next hand — dropping the entry and
            # shifting the pairing behind it.
            values = parse_values(line)
            if values is None:
                pending = line
                continue
            frequency, ev = values
            # SQLite converts NaN to NULL, which would erase the distinction between
            # an invalid non-finite value and Monker's legitimate omitted EV. Keep an
            # infinity marker so scoreable readers can reject the row explicitly.
            if not math.isfinite(frequency):
                frequency = math.inf
            if ev is not None and not math.isfinite(ev):
                ev = math.inf
            if not normalize:
                yield pending, frequency, ev
            else:
                try:
                    yield normalize_monker_hand(pending), frequency, ev
                except (AttributeError, IndexError, KeyError):
                    logger.debug("Skipping unreadable hand %r in %s", pending, path)
            pending = None


class TreeStore:
    """The ``preflop.db`` of one tree folder."""

    #: How many times a build is retried when the range files move under it. A tree being
    #: re-exported settles; one being written to continuously is not worth waiting for.
    BUILD_ATTEMPTS = 3

    def __init__(
        self,
        folder: str,
        ending: str,
        *,
        display_folder: str | None = None,
        published_manifest_digest: str | None = None,
    ) -> None:
        self.folder = canonical_resource_path(folder)
        # Internal paths use physical identity; progress/UI callbacks keep the spelling
        # selected by the caller so normalization never rewrites user-facing settings.
        self.display_folder = folder if display_folder is None else display_folder
        self.ending = ending
        # A pinned relocated publication must never be reclassified as a legacy
        # folder if its manifest disappears between detection and construction.
        manifest = (
            Path(self.folder) / "generation.json"
            if published_manifest_digest is not None
            else _published_manifest(self.folder)
        )
        if manifest is not None:
            # Derived databases must never modify an immutable generation.
            manifest_digest = _manifest_digest(manifest)
            if published_manifest_digest is not None and manifest_digest != published_manifest_digest:
                raise RangeFilesChanging(f"Published manifest changed: {manifest}")
            self._cache_manifest_digest: str | None = manifest_digest
            self.db_path = str(_generation_cache_path(manifest, ending, manifest_digest))
            self._published_cache = True
        else:
            self.db_path = os.path.join(self.folder, DB_NAME)
            self._published_cache = False
            self._cache_manifest_digest = None
        self.fingerprint: str | None = None
        self._conn: sqlite3.Connection | None = None
        self._published_cache_version: tuple[int, int, int, int, int] | None = None
        self._published_cache_digest: str | None = None
        self._published_cache_stable = False
        # Stores are process-wide and can be read by GUI worker threads. Keep one
        # connection per store, but serialize its use and lifecycle explicitly.
        self._conn_lock = threading.RLock()
        self._filenames: frozenset[str] = frozenset()
        self._range_filenames: frozenset[str] = frozenset()
        self._source_versions: dict[str, RangeVersion] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def ensure_ready(self) -> None:
        """Build the database if it is missing or no longer matches the range files."""
        if self._published_cache:
            self._prepare_published_cache()
        else:
            self.fingerprint = self._build_if_needed()
        conn = self._open_cache_connection()
        conn.execute("PRAGMA query_only=ON")
        cursor = conn.execute("SELECT DISTINCT filename FROM hands")
        self._filenames = frozenset(row[0] for row in cursor)
        try:
            self._source_versions = _range_versions(self.folder, self.ending)
            self._range_filenames = frozenset(self._source_versions)
        except OSError:
            self.close()
            raise
        if _versions_fingerprint(self.folder, self._source_versions, self.ending) != self.fingerprint:
            self.close()
            raise RangeFilesChanging(f"Range files of {self.folder} changed while opening the database")
        logger.debug("SQLite store ready: %s, %d files indexed", self.db_path, len(self._filenames))

    def source_files_unchanged(self, names: list[str]) -> bool:
        """Check explicit decision files, including actions absent from the cached inventory."""
        for name in set(names):
            try:
                version = _range_version(os.stat(os.path.join(self.folder, name)))
            except FileNotFoundError:
                version = None
            except OSError:
                return False
            if version != self._source_versions.get(name):
                return False
        return True

    def _prepare_published_cache(self) -> None:
        # A separate SQLite lock coordinates builders across processes.
        cache_dir = os.path.dirname(self.db_path)
        _check_generation_cache_path(Path(self.db_path))
        os.makedirs(cache_dir, exist_ok=True)
        _check_generation_cache_path(Path(self.db_path))
        with contextlib.closing(
            sqlite3.connect(os.path.join(cache_dir, "build-lock.db"), timeout=_PUBLISHED_CACHE_LOCK_TIMEOUT)
        ) as lock:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if str(error).lower() in ("database is locked", "database table is locked"):
                    raise _PublishedCacheBusy(str(error)) from error
                raise
            try:
                self.fingerprint = self._build_if_needed()
            finally:
                lock.rollback()
        manifest = _published_manifest(self.folder)
        if manifest is None or _manifest_digest(manifest) != self._cache_manifest_digest:
            raise RangeFilesChanging(f"Generation manifest changed while building {self.db_path}")

    def _open_cache_connection(self) -> sqlite3.Connection:
        if not self._published_cache:
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            return self._conn
        verified = _verified_cache_identity(Path(self.db_path))
        if verified is None:
            raise RangeFilesChanging(f"Published cache changed while opening {self.db_path}")
        self._published_cache_version, self._published_cache_digest = verified
        self._published_cache_stable = False
        self._conn = sqlite3.connect(_read_only_cache_uri(self.db_path), uri=True, check_same_thread=False)
        self._check_cache_version()
        return self._conn

    def _build_if_needed(self) -> str:
        """Bring the database in step with the range files, and say what it was built from.

        A build reads the files one after another and takes minutes on a large tree, so an
        export landing in the middle of it would leave half of one generation and half of
        the next -- recorded, in that same build, as current. The folder is fingerprinted
        again before publishing, and the attempt discarded if it moved.

        :return: The fingerprint the database now holds.
        :raises RangeFilesChanging: if the files never settled.
        """
        for attempt in range(1, self.BUILD_ATTEMPTS + 1):
            fingerprint = tree_fingerprint(self.folder, self.ending)
            if self._stored_fingerprint() == fingerprint:
                return fingerprint
            if self.build(fingerprint):
                return fingerprint
            logger.warning(
                "Range files of %s changed while its database was being built (attempt %d of %d)",
                self.folder,
                attempt,
                self.BUILD_ATTEMPTS,
            )
        raise RangeFilesChanging(f"Range files of {self.folder} kept changing while the database was being built")

    def _stored_fingerprint(self) -> str | None:
        """What the existing database was built from, or ``None`` if there is none to ask."""
        if not os.path.isfile(self.db_path):
            return None
        if self._published_cache and _verified_cache_identity(Path(self.db_path)) is None:
            logger.warning("Published cache %s has no valid content digest; rebuilding", self.db_path)
            return None
        try:
            # ``closing`` rather than the connection's own context manager, which commits
            # the transaction and leaves the connection open: Windows refuses to rename
            # over a file something still holds open, so the leak silently reduced every
            # rebuild to "no database" there.
            uri = _read_only_cache_uri(self.db_path) if self._published_cache else self.db_path
            with contextlib.closing(sqlite3.connect(uri, uri=self._published_cache)) as conn:
                stored = dict(conn.execute("SELECT key, value FROM meta"))
        except sqlite3.Error as error:
            logger.warning("Unreadable database %s (%s); rebuilding", self.db_path, error)
            return None
        if stored.get("schema_version") != SCHEMA_VERSION:
            logger.debug("Database %s predates schema %s; rebuilding", self.db_path, SCHEMA_VERSION)
            return None
        return stored.get("fingerprint")

    def build(self, fingerprint: str) -> bool:
        """Ingest every range file of the folder, publishing the result atomically.

        The database is written aside and renamed over the old one, so a build that fails
        -- a file that cannot be read, an interrupted run -- leaves the previous database,
        or no database, rather than a half-filled one that would answer with part of the
        tree and record a fingerprint saying it is current.

        :param fingerprint: What the folder held when the build was decided on.
        :return: Whether the result was published, i.e. whether the folder still matches.
        """
        paths = sorted(
            entry.path for entry in os.scandir(self.folder) if entry.name.endswith(self.ending) and entry.is_file()
        )
        logger.info("Building %s from %d range files", self.db_path, len(paths))
        # GUI progress objects must only be created on their owning thread.
        factory = _PROGRESS_FACTORY if threading.get_ident() == _PROGRESS_THREAD_ID else None
        progress = factory(self.display_folder, len(paths)) if factory else None

        if os.path.dirname(self.db_path) != self.folder:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{DB_NAME}.", suffix=".tmp", dir=os.path.dirname(self.db_path)
        )
        os.close(descriptor)

        try:
            self._populate_database(temporary, paths, fingerprint, progress)
            return self._publish_built_database(temporary, fingerprint)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)
            if progress is not None:
                progress.close()

    def _populate_database(self, temporary: str, paths: list[str], fingerprint: str, progress: Progress | None) -> None:
        conn = sqlite3.connect(temporary)
        try:
            conn.executescript(SCHEMA_SQL)
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            with conn:
                for done, path in enumerate(paths, start=1):
                    self._ingest(conn, path)
                    if progress is not None:
                        progress.update(done, len(paths))
                conn.executemany(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    [
                        ("schema_version", SCHEMA_VERSION),
                        ("fingerprint", fingerprint),
                        ("file_count", str(len(paths))),
                    ],
                )
        finally:
            conn.close()

    def _publish_built_database(self, temporary: str, fingerprint: str) -> bool:
        # Checked against the folder one last time: publishing a database assembled
        # from two exports, under a fingerprint claiming it is the newer one, would
        # make it authoritative and wrong at once.
        # Direct TreeStore builds can overlap too. Serialize publication and
        # reuse an identical result so Windows never replaces a database
        # another builder has just opened.
        with _folder_lock(self.folder):
            if tree_fingerprint(self.folder, self.ending) != fingerprint:
                return False
            if self._stored_fingerprint() != fingerprint:
                digest = _cache_content_digest(Path(temporary)) if self._published_cache else None
                os.replace(temporary, self.db_path)
                if digest is not None:
                    _write_cache_digest(Path(self.db_path), digest)
        return True

    def _ingest(self, conn: Ingestible, path: str) -> None:
        """Load one range file into the open database.

        Rows are streamed rather than collected: the files this is meant for run to
        hundreds of megabytes, and holding one of them as Python tuples costs several
        times its size -- the memory the database is there to stop using.

        A file that cannot be read is *not* skipped. Skipping it would publish a database
        missing a node the folder still shows, so the line stays selectable and comes back
        empty. Letting the error out aborts the build, and :func:`get_store` degrades to
        reading the range files, which is where that node still is.
        """
        basename = os.path.basename(path)
        rows = _strict_range_rows(path) if path.lower().endswith(".rng") else parse_range_file(path)
        conn.executemany(
            "INSERT OR REPLACE INTO hands(filename, hand, freq, ev) VALUES (?,?,?,?)",
            ((basename, hand, frequency, ev) for hand, frequency, ev in rows),
        )

    def close(self) -> None:
        """Release the connection."""
        with self._conn_lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _check_cache_version(self) -> None:
        """Reject external changes to an already verified published cache."""
        if not self._published_cache:
            return
        path = Path(self.db_path)
        try:
            version = _cache_file_version(path)
            if version != self._published_cache_version:
                raise sqlite3.DatabaseError("Published cache changed after verification")
            if not self._published_cache_stable or version[4] == -1:
                # Coarse timestamps can conceal an in-place, same-size write.
                # Windows ctime can be creation time, so stat alone cannot
                # establish that the bytes remain unchanged there.
                if _cache_content_digest(path) != self._published_cache_digest or _cache_file_version(path) != version:
                    raise sqlite3.DatabaseError("Published cache changed after verification")
                self._published_cache_stable = _version_is_stable(version)
        except OSError as error:
            raise sqlite3.DatabaseError("Published cache is unavailable") from error

    @property
    def is_open(self) -> bool:
        """Whether this store still owns a live connection."""
        with self._conn_lock:
            return self._conn is not None

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def has_file(self, basename: str) -> bool:
        """Whether the database holds any hand of that range file."""
        return basename in self._filenames

    @property
    def range_filenames(self) -> frozenset[str]:
        """Names of all range files in this immutable database generation."""
        return self._range_filenames

    def lookup_hand(self, basename: str, hand: str) -> tuple[float, float | None] | None:
        """Look a hand up in one range file.

        :return: ``(frequency, ev)`` with ``ev`` possibly ``None``, or ``None`` when the
            file does not hold that hand.
        """
        with self._conn_lock:
            if self._conn is None:
                # Closed under the caller: a processor holds its store, and another one
                # rebuilding the same folder drops it. Raised as the database error it
                # is, so the reader falls back to the range files rather than seeing an
                # attribute error it does not catch.
                raise sqlite3.ProgrammingError(f"The store of {self.folder} is closed")
            self._check_cache_version()
            cursor = self._conn.execute(
                "SELECT freq, ev FROM hands WHERE filename = ? AND hand = ?",
                (basename, hand),
            )
            row = cursor.fetchone()
            self._check_cache_version()
            return (row[0], row[1]) if row else None

    def lookup_hands(self, requests: Iterable[tuple[str, str]]) -> list[tuple[float, float | None] | None]:
        """Look up all requested hands while one connection generation is pinned.

        The connection lock spans the complete decision, so clear/rebuild cannot close
        this store between two action rows. On any SQLite error the caller discards the
        whole result and retries from another coherent source.
        """
        with self._conn_lock:
            if self._conn is None:
                raise sqlite3.ProgrammingError(f"The store of {self.folder} is closed")
            self._check_cache_version()
            rows = []
            for basename, hand in requests:
                row = self._conn.execute(
                    "SELECT freq, ev FROM hands WHERE filename = ? AND hand = ?",
                    (basename, hand),
                ).fetchone()
                rows.append((row[0], row[1]) if row else None)
            self._check_cache_version()
            return rows
