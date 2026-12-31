"""Read-only view of configured simulations, without opening their sources."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .config_store import LayeredConfig


@dataclass(frozen=True)
class SavedConfiguration:
    key: str
    players: str
    stack_bb: str
    game: str
    folder: str
    description: str
    metadata: tuple[tuple[str, str], ...]

    @property
    def digest(self) -> str:
        """Identify the configuration values, independently of any source file."""
        values = (self.key, self.players, self.stack_bb, self.game, self.folder, self.description, self.metadata)
        return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()

    def matches(self, query: str) -> bool:
        values = (
            self.key,
            self.players,
            self.stack_bb,
            self.game,
            self.folder,
            self.description,
            self.digest,
            *(f"{key}={value}" for key, value in self.metadata),
        )
        return all(term in " ".join(values).lower() for term in query.lower().split())


def saved_configurations(config: LayeredConfig) -> list[SavedConfiguration]:
    """Read the existing simulation configuration without inspecting or executing a folder."""
    entries = []
    for key in sorted(config.tree_keys()):
        raw = config.get("TreeInfos", key, "") or ""
        parts = [part.strip() for part in raw.split(",", 4)]
        parts.extend([""] * (5 - len(parts)))
        metadata = tuple(sorted(config.tree_metadata("TreeInfos", key).items()))
        players, stack_bb, game, folder, description = parts
        entries.append(SavedConfiguration(key, players, stack_bb, game, folder, description, metadata))
    return entries
