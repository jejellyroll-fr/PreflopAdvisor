"""Staged, immutable snapshots for imported strategy trees.

This module validates the integrity of a copied artifact. It does not certify that a
solver export was complete or that its strategy is mathematically valid. Readers must
opt in to resolving the published generation; legacy paths remain unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

MANIFEST_NAME = "generation.json"
CURRENT_NAME = "CURRENT"
SCHEMA_VERSION = 1


class GenerationError(ValueError):
    """A staged strategy generation is malformed or fails integrity checks."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _context_id(context: Mapping[str, Any]) -> str:
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _inventory(root: Path) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise GenerationError(f"symbolic links are not allowed: {path.relative_to(root)}")
        if path.is_file() and path != root / MANIFEST_NAME:
            relative = path.relative_to(root).as_posix()
            files.append({"path": relative, "size": path.stat().st_size, "sha256": _sha256(path)})
    if not files:
        raise GenerationError("generation contains no strategy files")
    return files


def verify_generation(directory: str | os.PathLike[str]) -> dict[str, Any]:
    """Verify a generation manifest and all listed files; return its document."""
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise GenerationError("generation path is not a directory")
    manifest_path = root / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise GenerationError(f"cannot read generation manifest: {error}") from error
    if not isinstance(manifest, dict):
        raise GenerationError("generation manifest must be an object")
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
    context = manifest.get("context")
    provenance = manifest.get("provenance")
    if not isinstance(context, dict) or not context or not all(isinstance(key, str) and key for key in context):
        raise GenerationError("manifest context must be a non-empty object with string keys")
    if (
        not isinstance(provenance, dict)
        or not provenance
        or not all(isinstance(key, str) and key for key in provenance)
    ):
        raise GenerationError("manifest provenance must be a non-empty object with string keys")
    if not all(isinstance(provenance.get(field), str) and provenance[field].strip() for field in ("format", "source")):
        raise GenerationError("manifest provenance requires non-empty format and source identities")
    context_id = manifest.get("context_id")
    if not isinstance(context_id, str) or context_id != _context_id(context):
        raise GenerationError("manifest context_id does not match context")
    if manifest.get("confidence") != "artifact-integrity-verified":
        raise GenerationError("unsupported generation confidence label")
    if manifest.get("source_completion") != "not-established-by-this-manifest":
        raise GenerationError("unsupported source completion claim")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise GenerationError("manifest files must be a non-empty list")
    expected: dict[str, tuple[int, str]] = {}
    for row in files:
        if not isinstance(row, dict):
            raise GenerationError("manifest file entries must be objects")
        relative, size, digest = row.get("path"), row.get("size"), row.get("sha256")
        posix_path = PurePosixPath(relative) if isinstance(relative, str) else None
        windows_path = PureWindowsPath(relative) if isinstance(relative, str) else None
        if (
            not isinstance(relative, str)
            or not relative
            or "\\" in relative
            or ":" in relative
            or posix_path is None
            or posix_path.is_absolute()
            or posix_path.as_posix() != relative
            or windows_path is None
            or windows_path.is_absolute()
            or windows_path.drive
            or any(part in ("", ".", "..") for part in posix_path.parts)
        ):
            raise GenerationError(f"unsafe manifest path: {relative!r}")
        if relative in expected or isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise GenerationError(f"invalid or duplicate manifest entry: {relative}")
        if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise GenerationError(f"invalid sha256 for {relative}")
        expected[relative] = (size, digest)
    actual = _inventory(root)
    actual_map = {row["path"]: (row["size"], row["sha256"]) for row in actual}
    if actual_map != expected:
        raise GenerationError("generation files do not match the manifest inventory")
    return manifest


def publish_generation(
    source: str | os.PathLike[str],
    repository: str | os.PathLike[str],
    *,
    context: dict[str, Any],
    provenance: dict[str, Any],
) -> str:
    """Copy a stable tree into an immutable generation and atomically update CURRENT.

    A source folder without its own completion marker is only an observed snapshot. The
    resulting manifest records integrity of the copy, not completeness of the solver
    export. The function refuses to replace CURRENT if the source changed while copied.
    """
    source_root = Path(source).resolve(strict=True)
    repository_root = Path(repository).resolve()
    if not source_root.is_dir():
        raise GenerationError("source path is not a directory")
    repository_root.mkdir(parents=True, exist_ok=True)
    generations = repository_root / "generations"
    generations.mkdir(exist_ok=True)
    generation_id = uuid.uuid4().hex
    staging = Path(tempfile.mkdtemp(prefix=f".{generation_id}.", suffix=".staging", dir=generations))
    final = generations / generation_id
    pointer_tmp = repository_root / f".{CURRENT_NAME}.{generation_id}.tmp"
    published = False
    try:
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
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "generation_id": generation_id,
            "context_id": _context_id(context),
            "confidence": "artifact-integrity-verified",
            "source_completion": "not-established-by-this-manifest",
            "context": context,
            "provenance": provenance,
            "files": staged_inventory,
        }
        manifest_tmp = staging / f".{MANIFEST_NAME}.tmp"
        with manifest_tmp.open("w", encoding="utf-8", newline="\n") as output:
            json.dump(manifest, output, sort_keys=True, separators=(",", ":"))
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(manifest_tmp, staging / MANIFEST_NAME)
        verify_generation(staging)
        os.replace(staging, final)
        with pointer_tmp.open("w", encoding="ascii", newline="\n") as output:
            output.write(generation_id + "\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(pointer_tmp, repository_root / CURRENT_NAME)
        published = True
        return generation_id
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        pointer_tmp.unlink(missing_ok=True)
        if not published:
            shutil.rmtree(final, ignore_errors=True)
        raise


def current_generation(repository: str | os.PathLike[str]) -> Path:
    """Resolve and verify CURRENT once; old generation directories are retained."""
    repository_root = Path(repository).resolve(strict=True)
    try:
        generation_id = (repository_root / CURRENT_NAME).read_text(encoding="ascii").strip()
    except OSError as error:
        raise GenerationError(f"cannot read CURRENT: {error}") from error
    if not generation_id or Path(generation_id).name != generation_id:
        raise GenerationError("invalid CURRENT generation id")
    directory = repository_root / "generations" / generation_id
    manifest = verify_generation(directory)
    if manifest["generation_id"] != generation_id:
        raise GenerationError("CURRENT does not match generation manifest")
    return directory
