"""Staged, immutable snapshots for imported strategy trees.

This module validates the integrity of a copied artifact. It does not certify that a
solver export was complete or that its strategy is mathematically valid. Readers must
opt in to resolving the published generation; legacy paths remain unchanged.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from . import file_identity
from .errors import PreflopAdvisorError
from .monker_distribution import (
    DistributionError,
    declared_hand_card_count,
    validate_declaration,
    validate_distributions,
)

MANIFEST_NAME = "generation.json"
CURRENT_NAME = "CURRENT"
SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 64 * 1024 * 1024
_VALIDATED_DISTRIBUTIONS: OrderedDict[str, None] = OrderedDict()
_VALIDATION_LOCK = threading.Lock()
_MAX_VALIDATED_DISTRIBUTIONS = 32


class GenerationError(ValueError, PreflopAdvisorError):
    """A staged strategy generation is malformed or fails integrity checks."""


def require_output_outside_publications(path: str | os.PathLike[str]) -> None:
    """Prevent exports from modifying a published generation or its CURRENT pointer."""
    destination = Path(path)
    # Check both the directory entry being replaced and any existing link target.
    candidates = (destination.parent.resolve() / destination.name, destination.resolve())
    for candidate in candidates:
        if candidate.name == CURRENT_NAME and (candidate.parent / "generations").is_dir():
            raise GenerationError("Export destination is a publication pointer.")
        for parent in candidate.parents:
            canonical_generation = (
                parent.parent.name == "generations"
                and len(parent.name) == 32
                and all(char in "0123456789abcdef" for char in parent.name)
            )
            if canonical_generation or (parent / MANIFEST_NAME).is_file():
                raise GenerationError("Export destination is inside a strategy publication.")


@dataclass(frozen=True)
class PinnedGeneration:
    """A verified publication selected once for a batch or study."""

    directory: Path
    generation_id: str
    manifest_digest: str
    context_id: str
    source_complete: bool = False
    node_files: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False, compare=False)
    file_hashes: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    file_versions: dict[str, tuple[int, int, int, int, int]] = field(default_factory=dict, repr=False, compare=False)
    manifest_version: tuple[int, int, int, int, int] | None = field(default=None, repr=False, compare=False)
    source: str = field(default="", compare=False)
    declared_context: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def identity(self) -> str:
        return f"{self.generation_id}:{self.manifest_digest}"

    @property
    def economic_eligible(self) -> bool:
        return self.source_complete and publication_economic_context_complete(self.declared_context)

    def check_available(self) -> None:
        """Check the pinned manifest without rescanning the strategy tree."""
        if not self._directory_is_canonical():
            raise GenerationError("Pinned strategy directory is unavailable or redirected; start a new study.")
        path = self.directory / MANIFEST_NAME
        try:
            version = _file_version(path)
            unchanged = self.manifest_version == version and self._matches_file(path, self.manifest_digest, version)
        except OSError as error:
            raise GenerationError("Pinned strategy generation is unavailable; start a new study.") from error
        if not unchanged:
            raise GenerationError("Pinned strategy manifest changed; start a new study.")

    def manifest_unchanged(self) -> bool:
        """Check the pinned manifest, including files with coarse timestamps."""
        if not self._directory_is_canonical():
            return False
        try:
            path = self.directory / MANIFEST_NAME
            version = _file_version(path)
            return self.manifest_version == version and self._matches_file(path, self.manifest_digest, version)
        except OSError:
            return False

    def _directory_is_canonical(self) -> bool:
        """Reject redirection of the pinned directory or any of its parents."""
        try:
            return self.directory.resolve(strict=True) == self.directory
        except (OSError, RuntimeError):
            return False

    def check_node(self, names: list[str]) -> bool:
        """Check that the requested action files still match the pinned publication."""
        return not self.node_issue(names)

    def node_issue(self, names: list[str]) -> str:
        """Identify the first failed publication invariant for this node."""
        if not self.manifest_unchanged():
            return f"manifest changed or unavailable: {MANIFEST_NAME}"
        if not names or any(not name.endswith(".rng") for name in names):
            return f"invalid action files: {names!r}"
        prefix = names[0][:-4].rpartition(".")[0]
        expected = set(self.node_files.get(prefix, ()))
        if len(set(names)) != len(names) or set(names) != expected:
            return f"action inventory mismatch: missing={sorted(expected - set(names))!r}, unexpected={sorted(set(names) - expected)!r}"
        for name in names:
            try:
                if not self._check_file(name):
                    return f"action file changed: {name}"
            except OSError:
                return f"action file unavailable: {name}"
        return ""

    def _check_file(self, name: str) -> bool:
        path = self.directory / name
        version = _file_version(path)
        return self._matches_file(path, self.file_hashes.get(name), version)

    def _matches_file(self, path: Path, digest: str | None, version: tuple[int, int, int, int, int]) -> bool:
        # A publication must never resolve an action or manifest outside its
        # verified directory, even if a symlink points to identical bytes.
        if path.is_symlink():
            return False
        name = path.name
        previous = self.file_versions.get(name)
        # Windows ctime can be the creation time. A same-size rewrite with
        # restored mtime can therefore preserve every field in the stat tuple.
        if previous is not None and version[4] != -1:
            return previous == version
        stable = _version_is_stable(version)
        if _sha256(path) != digest or _file_version(path) != version:
            return False
        # Some filesystems give successive same-size writes identical mtime and
        # ctime values. Recheck recent files until the timestamp window has
        # passed, then cache the verified version for subsequent hand reads.
        if stable:
            self.file_versions[name] = version
        return True


def verified_publication_identity(tree: Mapping[str, Any]) -> bool:
    """Accept history identity only from the matching, available publication."""
    generation = tree.get("_pinned_generation")
    if not isinstance(generation, PinnedGeneration) or not generation.economic_eligible:
        return False
    if tree.get("strategy_revision") != generation.identity or tree.get("economic_context_id") != generation.context_id:
        return False
    try:
        generation.check_available()
    except GenerationError:
        return False
    return True


def _file_version(path: Path) -> tuple[int, int, int, int, int]:
    return file_identity.file_version(path)


def _version_is_stable(version: tuple[int, int, int, int, int]) -> bool:
    """Wait past coarse filesystem timestamp ticks before trusting metadata."""
    return version[4] != -1 and time.time_ns() - max(version[3:]) >= 3_000_000_000


def pin_current_generation(
    repository: str | os.PathLike[str], *, cancelled: Callable[[], bool] | None = None
) -> PinnedGeneration:
    """Resolve CURRENT and verify its inventory once before a unit of work."""
    directory, manifest, digest, version = _verified_current_generation(repository, cancelled)
    return _pin_verified_generation(directory, manifest, digest, version, cancelled)


def pin_saved_generation(
    manifest_path: str | os.PathLike[str], expected_digest: str, *, cancelled: Callable[[], bool] | None = None
) -> tuple[PinnedGeneration, dict[str, Any]]:
    """Verify and pin the indexed manifest itself, independently of CURRENT."""
    path = Path(manifest_path).resolve(strict=True)
    if path.name != MANIFEST_NAME:
        raise GenerationError("Select a generation manifest")
    version = _file_version(path)
    manifest, digest = _verify_generation_with_digest(path.parent, cancelled=cancelled)
    if _file_version(path) != version or digest != expected_digest:
        raise GenerationError("Generation manifest differs from the indexed report; rescan it.")
    return _pin_verified_generation(path.parent, manifest, digest, version, cancelled), manifest


def _pin_verified_generation(
    directory: Path,
    manifest: dict[str, Any],
    digest: str,
    version: tuple[int, int, int, int, int],
    cancelled: Callable[[], bool] | None = None,
) -> PinnedGeneration:
    if cancelled and cancelled():
        raise InterruptedError("Generation verification cancelled")
    contract = manifest.get("distribution_contract", {})
    nodes = {prefix: tuple(names) for prefix, names in contract.get("nodes", {}).items()}
    hashes = contract.get("files", {})
    if not publication_source_complete(manifest):
        # An observed publication has an artifact inventory even when it has no
        # producer declaration of strategy completeness. Use it for integrity
        # checks without granting economic eligibility.
        grouped: dict[str, list[str]] = {}
        hashes = {}
        for item in manifest["files"]:
            if cancelled and cancelled():
                raise InterruptedError("Generation verification cancelled")
            name = item["path"]
            if "/" in name or not name.endswith(".rng"):
                continue
            prefix = name[:-4].rpartition(".")[0]
            grouped.setdefault(prefix, []).append(name)
            hashes[name] = item["sha256"]
        nodes = {prefix: tuple(names) for prefix, names in grouped.items()}
    return PinnedGeneration(
        directory,
        str(manifest["generation_id"]),
        digest,
        str(manifest["context_id"]),
        publication_source_complete(manifest),
        nodes,
        hashes,
        file_versions={MANIFEST_NAME: version} if _version_is_stable(version) else {},
        manifest_version=version,
        source=str(manifest["provenance"]["source"]),
        declared_context=dict(manifest["context"]),
    )


def _seats_in_acting_order(seats: list[str] | tuple[str, ...]) -> bool:
    """Compare positions using a shared index for the button aliases."""
    order = ("UTG", "UTG1", "UTG2", "UTG3", "MP", "HJ", "CO", "BTN", "SB", "BB")
    positions = {seat: index for index, seat in enumerate(order)}
    positions["BU"] = positions["BTN"]
    if not all(isinstance(seat, str) and seat in positions for seat in seats):
        return False
    if tuple(seats[-2:]) != ("SB", "BB"):
        return False
    indices = [positions[seat] for seat in seats]
    return all(first < second for first, second in pairwise(indices))


def publication_seats_valid(context: Mapping[str, Any]) -> bool:
    """Validate distinct positions in preflop acting order, treating BU and BTN as aliases."""
    seats = context.get("seat_order")
    if not isinstance(seats, (list, tuple)) or not 2 <= len(seats) <= 9:
        return False
    if not _seats_in_acting_order(seats):
        return False
    count = context.get("seats", len(seats))
    return type(count) is int and count == len(seats)


def _finite_context_number(value: Any, *, allow_zero: bool = False) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and (value >= 0 if allow_zero else value > 0)
    except OverflowError:
        return False


def publication_economic_context_complete(context: Mapping[str, Any]) -> bool:
    """Require the producer to declare the seats and units used to price EVs."""
    return (
        publication_seats_valid(context)
        and _finite_context_number(context.get("stack_bb"))
        and _finite_context_number(context.get("chips_per_bb"))
        and _finite_context_number(context.get("ante_bb"), allow_zero=True)
    )


def publication_source_complete(manifest: dict[str, Any]) -> bool:
    """Require the game-aware validation marker for economic eligibility.

    Older manifests did not validate hand size against the declared game.
    They remain inspectable and can be republished to establish that evidence.
    """
    if manifest.get("source_completion") != "source-declared-validated":
        return False
    try:
        count = declared_hand_card_count(manifest["context"])
    except (DistributionError, KeyError, TypeError):
        return False
    return type(manifest.get("validated_hand_card_count")) is int and manifest["validated_hand_card_count"] == count


def _publication_folder(tree: dict[str, Any]) -> Path | None:
    from .paths import resolve_range_folder

    if str(tree.get("kind", "")).lower() not in {"", "monker"}:
        return None
    resolved = resolve_range_folder(str(tree.get("folder", "")))
    if resolved is None:
        return None
    folder = Path(resolved)
    return folder if (folder / CURRENT_NAME).exists() or (folder / "generations").is_dir() else None


def pin_monker_tree(
    tree: dict[str, Any], *, cancelled: Callable[[], bool] | None = None
) -> tuple[dict[str, Any], PinnedGeneration | None]:
    """Resolve a Monker publication repository, leaving legacy folders untouched."""
    if cancelled and cancelled():
        raise InterruptedError("Generation verification cancelled")
    pinned = tree.get("_pinned_generation")
    if isinstance(pinned, PinnedGeneration):
        pinned.check_available()
        return tree, pinned
    folder_name = str(tree.get("folder", ""))
    folder = _publication_folder(tree)
    if folder is None:
        return tree, None
    try:
        generation = pin_current_generation(folder, cancelled=cancelled)
    except InterruptedError:
        raise
    except OSError as error:
        raise GenerationError(f"Cannot pin strategy generation: {error}") from error
    return {
        **tree,
        "folder": str(generation.directory),
        "table_key": tree.get("table_key") or folder_name,
        "strategy_revision": generation.identity,
        "economic_context_id": generation.context_id,
        "_pinned_generation": generation,
    }, generation


def _sha256(path: Path, cancelled: Callable[[], bool] | None = None) -> str:
    """Hash a stable file, denying Windows writes and replacement during the scan."""
    digest = hashlib.sha256()
    before = file_identity.stat_version(path.stat())
    opener = file_identity._open_windows_locked(path) if file_identity.WINDOWS else path.open("rb")
    with opener as source:
        descriptor_before = file_identity.stat_version(os.fstat(source.fileno()))
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            if cancelled and cancelled():
                raise InterruptedError("Generation verification cancelled")
            digest.update(chunk)
        descriptor_after = file_identity.stat_version(os.fstat(source.fileno()))
        after = file_identity.stat_version(path.stat())
        if (
            before != after
            or descriptor_before != descriptor_after
            or (not file_identity.WINDOWS and descriptor_after != after)
        ):
            raise OSError(f"File changed during generation verification: {path}")
    return digest.hexdigest()


def _context_id(context: Mapping[str, Any]) -> str:
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _inventory_entry(
    root: Path, path: Path, published: bool, cancelled: Callable[[], bool] | None
) -> dict[str, Any] | None:
    if cancelled and cancelled():
        raise InterruptedError("Generation verification cancelled")
    if path.is_symlink():
        raise GenerationError(f"symbolic links are not allowed: {path.relative_to(root)}")
    if path == root / MANIFEST_NAME:
        if published and path.is_file():
            return None
        raise GenerationError(f"reserved manifest name in source: {MANIFEST_NAME}")
    if path.is_dir():
        return None
    if not path.is_file():
        raise GenerationError(f"unsupported source entry: {path.relative_to(root)}")
    digest = _sha256(path, cancelled) if cancelled else _sha256(path)
    return {"path": path.relative_to(root).as_posix(), "size": path.stat().st_size, "sha256": digest}


def _directory_children(directory: Path, cancelled: Callable[[], bool] | None) -> list[Path]:
    if cancelled and cancelled():
        raise InterruptedError("Generation verification cancelled")
    children = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if cancelled and cancelled():
                raise InterruptedError("Generation verification cancelled")
            children.append(Path(entry.path))
    return sorted(children, reverse=True)


def _walk_inventory(root: Path, cancelled: Callable[[], bool] | None) -> Iterator[Path]:
    """Visit paths in manifest order while allowing cancellation during discovery."""
    pending = _directory_children(root, cancelled)
    while pending:
        if cancelled and cancelled():
            raise InterruptedError("Generation verification cancelled")
        path = pending.pop()
        yield path
        if not path.is_symlink() and path.is_dir():
            pending.extend(_directory_children(path, cancelled))


def _inventory(
    root: Path, *, published: bool = False, cancelled: Callable[[], bool] | None = None
) -> list[dict[str, Any]]:
    files = []
    for path in _walk_inventory(root, cancelled):
        entry = _inventory_entry(root, path, published, cancelled)
        if entry is not None:
            files.append(entry)
    if not files:
        raise GenerationError("generation contains no strategy files")
    return files


def _read_manifest(root: Path) -> tuple[dict[str, Any], str]:
    try:
        path = root / MANIFEST_NAME
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise GenerationError("Generation manifest exceeds the size limit")
        with path.open("rb") as source:
            raw = source.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise GenerationError("Generation manifest exceeds the size limit")
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise GenerationError(f"cannot read generation manifest: {error}") from error
    if not isinstance(document, dict):
        raise GenerationError("generation manifest must be an object")
    return document, hashlib.sha256(raw).hexdigest()


def _validate_schema_and_generation_id(manifest: dict[str, Any]) -> None:
    schema_version = manifest.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version != SCHEMA_VERSION:
        raise GenerationError("unsupported generation manifest schema")
    generation_id = manifest.get("generation_id")
    if not isinstance(generation_id, str) or Path(generation_id).name != generation_id:
        raise GenerationError("invalid generation_id")
    try:
        if uuid.UUID(hex=generation_id).hex != generation_id.lower():
            raise ValueError
    except ValueError as error:
        raise GenerationError("invalid generation_id") from error


def _validate_context(manifest: dict[str, Any]) -> dict[str, Any]:
    context = manifest.get("context")
    if not isinstance(context, dict) or not context or not all(isinstance(key, str) and key for key in context):
        raise GenerationError("manifest context must be a non-empty object with string keys")
    context_id = manifest.get("context_id")
    if not isinstance(context_id, str) or context_id != _context_id(context):
        raise GenerationError("manifest context_id does not match context")
    return context


def _validate_provenance(manifest: dict[str, Any]) -> None:
    provenance = manifest.get("provenance")
    if (
        not isinstance(provenance, dict)
        or not provenance
        or not all(isinstance(key, str) and key for key in provenance)
    ):
        raise GenerationError("manifest provenance must be a non-empty object with string keys")
    if not all(isinstance(provenance.get(field), str) and provenance[field].strip() for field in ("format", "source")):
        raise GenerationError("manifest provenance requires non-empty format and source identities")


def _validate_manifest_claims(manifest: dict[str, Any]) -> None:
    if manifest.get("confidence") != "artifact-integrity-verified":
        raise GenerationError("unsupported generation confidence label")
    claim = manifest.get("source_completion")
    if claim == "not-established-by-this-manifest" and not {
        "distribution_contract",
        "validated_hand_card_count",
    }.intersection(manifest):
        return
    if claim != "source-declared-validated":
        raise GenerationError("unsupported source completion claim")
    try:
        if "validated_hand_card_count" in manifest and not publication_source_complete(manifest):
            raise DistributionError("validated hand card count does not match the declared game")
        validate_declaration(
            manifest.get("distribution_contract"),
            manifest["files"],
            manifest["context_id"],
            manifest["provenance"]["source"],
        )
    except (DistributionError, KeyError, TypeError) as error:
        raise GenerationError(f"invalid distribution contract: {error}") from error


def _validate_manifest_identity(manifest: dict[str, Any]) -> None:
    _validate_schema_and_generation_id(manifest)
    _validate_context(manifest)
    _validate_provenance(manifest)
    _validate_manifest_claims(manifest)


def _has_safe_posix_spelling(relative: str) -> bool:
    path = PurePosixPath(relative)
    return (
        not path.is_absolute() and path.as_posix() == relative and not any(part in (".", "..") for part in path.parts)
    )


def _has_safe_windows_spelling(relative: str) -> bool:
    path = PureWindowsPath(relative)
    return not path.is_absolute() and not path.drive


def _safe_relative_path(relative: Any) -> str:
    if not isinstance(relative, str) or not relative:
        raise GenerationError(f"unsafe manifest path: {relative!r}")
    if "\\" in relative or ":" in relative:
        raise GenerationError(f"unsafe manifest path: {relative!r}")
    if not _has_safe_posix_spelling(relative) or not _has_safe_windows_spelling(relative):
        raise GenerationError(f"unsafe manifest path: {relative!r}")
    return relative


def _manifest_file_record(row: Any, expected: dict[str, tuple[int, str]]) -> tuple[str, tuple[int, str]]:
    if not isinstance(row, dict):
        raise GenerationError("manifest file entries must be objects")
    relative = _safe_relative_path(row.get("path"))
    size, digest = row.get("size"), row.get("sha256")
    if relative in expected or isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise GenerationError(f"invalid or duplicate manifest entry: {relative}")
    if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise GenerationError(f"invalid sha256 for {relative}")
    return relative, (size, digest)


def _expected_files(manifest: dict[str, Any]) -> dict[str, tuple[int, str]]:
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise GenerationError("manifest files must be a non-empty list")
    expected: dict[str, tuple[int, str]] = {}
    for row in files:
        relative, metadata = _manifest_file_record(row, expected)
        expected[relative] = metadata
    return expected


def _validate_inventory(root: Path, manifest: dict[str, Any], cancelled: Callable[[], bool] | None = None) -> None:
    expected = _expected_files(manifest)
    actual = _inventory(root, published=True, cancelled=cancelled)
    actual_map = {row["path"]: (row["size"], row["sha256"]) for row in actual}
    if actual_map != expected:
        raise GenerationError("generation files do not match the manifest inventory")


def verify_generation(
    directory: str | os.PathLike[str], *, cancelled: Callable[[], bool] | None = None
) -> dict[str, Any]:
    """Verify a generation manifest and all listed files; return its document."""
    manifest, _ = _verify_generation_with_digest(directory, cancelled=cancelled)
    return manifest


def _verify_generation_with_digest(
    directory: str | os.PathLike[str], *, cancelled: Callable[[], bool] | None = None
) -> tuple[dict[str, Any], str]:
    """Bind the parsed manifest to its exact bytes throughout verification."""
    try:
        root = Path(directory).resolve(strict=True)
    except OSError as error:
        raise GenerationError(f"cannot locate generation: {error}") from error
    if not root.is_dir():
        raise GenerationError("generation path is not a directory")
    manifest, digest = _read_manifest(root)
    _validate_manifest_identity(manifest)
    _validate_inventory(root, manifest, cancelled)
    if publication_source_complete(manifest):
        _verify_complete_distributions(root, manifest, cancelled)
    if _sha256(root / MANIFEST_NAME, cancelled) != digest:
        raise GenerationError("Strategy manifest changed while verifying the generation.")
    return manifest, digest


def _verify_complete_distributions(root: Path, manifest: dict[str, Any], cancelled: Callable[[], bool] | None) -> None:
    """Recheck imported claims against the actual, digest-bound action bytes once per contract."""
    if cancelled and cancelled():
        raise InterruptedError("Generation verification cancelled")
    declaration = manifest["distribution_contract"]
    hand_size = declared_hand_card_count(manifest["context"])
    key = _context_id({"declaration": declaration, "hand_size": hand_size})
    with _VALIDATION_LOCK:
        if key in _VALIDATED_DISTRIBUTIONS:
            _VALIDATED_DISTRIBUTIONS.move_to_end(key)
            return
    try:
        validate_distributions(root, declaration, hand_size, cancelled)
    except DistributionError as error:
        source = manifest["provenance"]["source"]
        generation = manifest["generation_id"]
        raise GenerationError(
            f"invalid distribution contract: {error} (source={source}, generation={generation})"
        ) from error
    if cancelled and cancelled():
        raise InterruptedError("Generation verification cancelled")
    with _VALIDATION_LOCK:
        _VALIDATED_DISTRIBUTIONS[key] = None
        _VALIDATED_DISTRIBUTIONS.move_to_end(key)
        while len(_VALIDATED_DISTRIBUTIONS) > _MAX_VALIDATED_DISTRIBUTIONS:
            _VALIDATED_DISTRIBUTIONS.popitem(last=False)


def _copy_stable_source(source_root: Path, staging: Path) -> list[dict[str, Any]]:
    source_before = _inventory(source_root)
    for row in source_before:
        relative = Path(row["path"])
        destination = staging / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_root / relative, destination)
    source_after = _inventory(source_root)
    staged_inventory = _inventory(staging)
    if source_before != source_after or source_before != staged_inventory:
        raise GenerationError("source changed while generation was staged")
    return staged_inventory


def _write_manifest(staging: Path, manifest: dict[str, Any]) -> None:
    manifest_tmp = staging / f".{MANIFEST_NAME}.tmp"
    with manifest_tmp.open("w", encoding="utf-8", newline="\n") as output:
        json.dump(manifest, output, sort_keys=True, separators=(",", ":"))
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(manifest_tmp, staging / MANIFEST_NAME)


def _replace_current(repository_root: Path, generation_id: str, pointer_tmp: Path) -> None:
    with pointer_tmp.open("w", encoding="ascii", newline="\n") as output:
        output.write(generation_id + "\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(pointer_tmp, repository_root / CURRENT_NAME)


def _generation_directory(root: Path, generation_id: str | None = None) -> Path:
    """Keep generation storage inside the repository and reject linked directories."""
    generations = root / "generations"
    if generations.is_symlink():
        raise GenerationError("generations directory must not be a symbolic link")
    directory = generations if generation_id is None else generations / generation_id
    if directory.is_symlink():
        raise GenerationError("generation directory must not be a symbolic link")
    if directory.resolve().parent != (root if generation_id is None else generations):
        raise GenerationError("generation directory escapes the repository")
    return directory


def saved_generation_manifest(repository: str | os.PathLike[str], generation_id: str) -> Path:
    """Locate a historical generation without changing the repository's CURRENT pointer."""
    try:
        if uuid.UUID(hex=generation_id).hex != generation_id:
            raise ValueError()
    except (ValueError, AttributeError) as error:
        raise GenerationError("invalid generation_id") from error
    return _generation_directory(Path(repository).resolve(), generation_id) / MANIFEST_NAME


def publish_generation(
    source: str | os.PathLike[str],
    repository: str | os.PathLike[str],
    *,
    context: dict[str, Any],
    provenance: dict[str, Any],
    completion: dict[str, Any] | None = None,
) -> str:
    """Copy a stable tree into an immutable generation and atomically update CURRENT.

    Without a producer completion declaration the copy remains an observed snapshot.
    An optional declaration is checked against the copied files and their distributions.
    The producer is responsible for the truth of its completion assertion.
    """
    source_root = Path(source).resolve(strict=True)
    repository_root = Path(repository).resolve()
    if not source_root.is_dir():
        raise GenerationError("source path is not a directory")
    if (
        repository_root == source_root
        or source_root in repository_root.parents
        or repository_root in source_root.parents
    ):
        raise GenerationError("repository must be outside the source tree and must not contain it")
    repository_root.mkdir(parents=True, exist_ok=True)
    generations = _generation_directory(repository_root)
    generations.mkdir(exist_ok=True)
    generation_id = uuid.uuid4().hex
    staging = Path(tempfile.mkdtemp(prefix=f".{generation_id}.", suffix=".staging", dir=generations))
    final = generations / generation_id
    pointer_tmp = repository_root / f".{CURRENT_NAME}.{generation_id}.tmp"
    try:
        staged_inventory = _copy_stable_source(source_root, staging)
        manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "generation_id": generation_id,
            "context_id": _context_id(context),
            "confidence": "artifact-integrity-verified",
            "source_completion": "not-established-by-this-manifest",
            "context": context,
            "provenance": provenance,
            "files": staged_inventory,
        }
        if completion is not None:
            try:
                declaration = validate_declaration(
                    completion, staged_inventory, manifest["context_id"], str(provenance.get("source", ""))
                )
                hand_size = declared_hand_card_count(context)
            except DistributionError as error:
                raise GenerationError(f"invalid distribution contract: {error}") from error
            manifest["source_completion"] = "source-declared-validated"
            manifest["validated_hand_card_count"] = hand_size
            manifest["distribution_contract"] = declaration
        _write_manifest(staging, manifest)
        verify_generation(staging)
        os.replace(staging, final)
        _replace_current(repository_root, generation_id, pointer_tmp)
        return generation_id
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        pointer_tmp.unlink(missing_ok=True)
        # A failed or interrupted pointer update cannot prove that no reader has
        # observed this generation. Keep the immutable directory and defer
        # garbage collection until reader-aware retention is available.
        raise


def _verified_current_generation(
    repository: str | os.PathLike[str],
    cancelled: Callable[[], bool] | None = None,
) -> tuple[Path, dict[str, Any], str, tuple[int, int, int, int, int]]:
    """Return the manifest and identity from the same verified file version."""
    if cancelled and cancelled():
        raise InterruptedError("Generation verification cancelled")
    repository_root = Path(repository).resolve(strict=True)
    try:
        generation_id = (repository_root / CURRENT_NAME).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError) as error:
        raise GenerationError(f"cannot read CURRENT: {error}") from error
    try:
        if uuid.UUID(hex=generation_id).hex != generation_id:
            raise ValueError
    except ValueError as error:
        raise GenerationError("invalid CURRENT generation id") from error
    directory = _generation_directory(repository_root, generation_id)
    manifest_path = directory / MANIFEST_NAME
    try:
        version = _file_version(manifest_path)
        manifest, digest = _verify_generation_with_digest(directory, cancelled=cancelled)
        if _file_version(manifest_path) != version:
            raise GenerationError("Strategy manifest changed while verifying the generation.")
    except InterruptedError:
        raise
    except OSError as error:
        raise GenerationError(f"Cannot verify strategy manifest: {error}") from error
    if manifest["generation_id"] != generation_id:
        raise GenerationError("CURRENT does not match generation manifest")
    return directory, manifest, digest, version


def current_generation(repository: str | os.PathLike[str], *, cancelled: Callable[[], bool] | None = None) -> Path:
    """Resolve and verify CURRENT once; old generation directories are retained."""
    directory, _, _, _ = _verified_current_generation(repository, cancelled)
    return directory


def current_generation_manifest(
    repository: str | os.PathLike[str], *, cancelled: Callable[[], bool] | None = None
) -> tuple[Path, dict[str, Any]]:
    """Return the verified current directory and its manifest from one verification pass."""
    directory, manifest, _, _ = _verified_current_generation(repository, cancelled)
    return directory, manifest


def select_generation(
    repository: str | os.PathLike[str],
    generation_id: str,
    *,
    expected_manifest_digest: str | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Path:
    """Atomically select a verified retained generation, including for rollback."""
    root = Path(repository).resolve(strict=True)
    try:
        if uuid.UUID(hex=generation_id).hex != generation_id:
            raise ValueError
    except (ValueError, AttributeError) as error:
        raise GenerationError("invalid generation_id") from error
    directory = _generation_directory(root, generation_id)
    manifest_path = directory / MANIFEST_NAME
    version = _file_version(manifest_path)
    manifest, digest = _verify_generation_with_digest(directory, cancelled=cancelled)
    if manifest["generation_id"] != generation_id:
        raise GenerationError("generation directory does not match manifest")
    if expected_manifest_digest is not None and digest != expected_manifest_digest:
        raise GenerationError("Generation manifest differs from the indexed report; rescan it.")
    if _file_version(manifest_path) != version:
        raise GenerationError("Generation manifest changed during selection.")
    if cancelled and cancelled():
        raise InterruptedError("Generation selection cancelled")
    pointer_tmp = root / f".{CURRENT_NAME}.{uuid.uuid4().hex}.tmp"
    try:
        _replace_current(root, generation_id, pointer_tmp)
    finally:
        pointer_tmp.unlink(missing_ok=True)
    return directory
