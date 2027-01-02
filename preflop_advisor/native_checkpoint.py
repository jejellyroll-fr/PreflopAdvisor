"""Inspect poker-eval checkpoint containers without loading solver state."""

from __future__ import annotations

import hashlib
import os
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from . import file_identity
from .file_identity import read_is_current, read_version

MAGIC = b"PECHKPT2"
FOOTER = b"PEENDV2!"
MAX_CHECKPOINT_BYTES = 8 * 1024**3
HEADER = struct.Struct("<8sII6Q")
FNV_OFFSET = 1469598103934665603
FNV_PRIME = 1099511628211
MASK64 = (1 << 64) - 1


@dataclass(frozen=True)
class CheckpointInspection:
    """Container evidence only. The solver must validate a resume against its game."""

    path: Path
    sha256: str
    version: int
    iteration: int
    entries: int
    config_hash: int
    game_hash: int
    tree_hash: int
    weighted_priors: bool
    file_version: tuple[int, int, int, int, int]
    change_time_ns: int | None = None


def is_native_checkpoint(path: str | Path) -> bool:
    """Recognize the magic without reading a binary file as a text report."""
    try:
        with Path(path).open("rb") as source:
            return source.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def _version(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _checksum_block(checksum: int, block: bytes) -> int:
    # Match the producer's FNV-1a variant, including its nonstandard offset.
    for byte in block:
        checksum = ((checksum ^ byte) * FNV_PRIME) & MASK64
    return checksum


def _read_payload(
    source: BinaryIO,
    remaining: int,
    update_digest: Callable[[bytes], None],
    cancelled: Callable[[], bool] | None,
    *,
    has_weighted_flag: bool,
) -> bool:
    checksum = FNV_OFFSET
    weighted = False
    if has_weighted_flag:
        flag = source.read(4)
        if remaining < 4 or len(flag) != 4 or int.from_bytes(flag, "little") not in (0, 1):
            raise ValueError("Invalid checkpoint weighted-prior flag")
        weighted = bool(int.from_bytes(flag, "little"))
        update_digest(flag)
        checksum = _checksum_block(checksum, flag)
        remaining -= 4
    while remaining:
        if cancelled is not None and cancelled():
            raise InterruptedError("checkpoint inspection cancelled")
        block = source.read(min(64 * 1024, remaining))
        if not block:
            raise ValueError("Truncated checkpoint payload")
        remaining -= len(block)
        update_digest(block)
        checksum = _checksum_block(checksum, block)
    footer = source.read(16)
    if len(footer) != 16 or footer[:8] != FOOTER or int.from_bytes(footer[8:], "little") != checksum:
        raise ValueError("Checkpoint payload checksum or footer differs")
    update_digest(footer)
    return weighted


def _validate_header(header: bytes) -> tuple[int, int, int, int, int, int]:
    if len(header) != HEADER.size:
        raise ValueError("Truncated checkpoint header")
    magic, version, endian, iteration, entries, config, game, tree, _rng = HEADER.unpack(header)
    if magic != MAGIC or version not in (2, 6) or endian != 0x01020304 or entries > 10_000_000:
        raise ValueError("Unsupported or invalid poker-eval checkpoint header")
    return version, iteration, entries, config, game, tree


def inspect_native_checkpoint(path: str | Path, *, cancelled: Callable[[], bool] | None = None) -> CheckpointInspection:
    """Verify a v2 or v6 payload checksum without executing or resuming it.

    The producer checksum excludes the fixed header. A valid checksum does not
    establish entry validity, header authenticity or compatibility with a game.
    """
    location = Path(path).resolve()
    digest = hashlib.sha256()
    path_before = location.stat()
    location_version = file_identity.file_version(location) if file_identity.WINDOWS else None
    version_before = read_version(location)
    with location.open("rb") as source:
        before = os.fstat(source.fileno())
        if not HEADER.size + 16 <= before.st_size <= MAX_CHECKPOINT_BYTES:
            raise ValueError("Invalid checkpoint size")
        header = source.read(HEADER.size)
        version, iteration, entries, config, game, tree = _validate_header(header)
        digest.update(header)
        weighted = _read_payload(
            source, before.st_size - HEADER.size - 16, digest.update, cancelled, has_weighted_flag=version >= 6
        )
        after = os.fstat(source.fileno())
    if cancelled is not None and cancelled():
        raise InterruptedError("checkpoint inspection cancelled")
    if not read_is_current(
        location, path_before, before, after, digest.hexdigest(), cancelled, version_before=version_before
    ):
        raise ValueError("Checkpoint changed during inspection")
    if location_version is not None and file_identity.file_version(location) != location_version:
        raise ValueError("Checkpoint changed during inspection")
    return CheckpointInspection(
        location,
        digest.hexdigest(),
        version,
        iteration,
        entries,
        config,
        game,
        tree,
        weighted,
        _version(path_before),
        location_version[4] if location_version is not None else None,
    )
