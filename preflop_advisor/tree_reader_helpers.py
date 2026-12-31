#!/usr/bin/env python3

import logging
import math
import os
import sqlite3
import threading
from collections import OrderedDict
from typing import Any

from . import sqlite_store
from .errors import InvalidRaiseSizing
from .hand_convert_helper import convert_hand, normalize_monker_hand
from .path_identity import canonical_resource_path
from .paths import resolve_range_folder
from .rng_format import parse_values
from .settings import ConfigSource, normalize
from .strategy import DISTRIBUTION_TOLERANCE
from .strategy_generation import GenerationError, PinnedGeneration
from .types import ActionSequence, Result

logger = logging.getLogger(__name__)

#: Shared across processors that read the same tree, so switching position or hand does
#: not re-read files. Keyed by canonical file identity and checked against the file's
#: device, inode, size, and nanosecond modification/change times before use.
FileVersion = tuple[int, int, int, int, int]
CACHE: OrderedDict[str, tuple[FileVersion, dict[str, str]]] = OrderedDict()

#: Monker 2 view of the cached files, keyed the same way and tagged with the same file
#: version. Built once a direct lookup has missed; dropped on reload or eviction.
NORMALIZED_CACHE: dict[str, tuple[FileVersion, dict[str, str]]] = {}
_CACHE_LOCK = threading.RLock()
_DECISION_READ_ATTEMPTS = 3
_FREQUENCY_SUM_TOLERANCE = DISTRIBUTION_TOLERANCE


def clear_cache() -> None:
    """Drop every cached range file."""
    with _CACHE_LOCK:
        CACHE.clear()
        NORMALIZED_CACHE.clear()


def _file_version(filename: str) -> FileVersion | None:
    """Identity of one range file version for cache validation."""
    try:
        stat = os.stat(filename)
    except OSError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


# Default Monker codes, used when the configuration does not supply them.
DEFAULT_ACTION_CODES = {
    "fold": "0",
    "call": "1",
    "raisepot": "2",
    "all_in": "3",
}
DEFAULT_RAISE_SIZE_LIST = "RaisePot"
DEFAULT_VALID_ACTIONS = "Fold, Call, Raise"
DEFAULT_ENDING = ".rng"

# Keys of the [TreeReader] section that drive the reader itself and are therefore not
# action codes.
_META_KEYS = frozenset({"positions", "raisesizelist", "validactions", "cachesize", "ending", "gametype", "usedatabase"})


def action_code_names(settings: ConfigSource) -> dict[str, str]:
    """The configuration's action names, keyed by the code each one is written as.

    The reverse of what the reader builds for itself, made public because the import
    wizard has to answer the same question -- which code is which action -- for a folder
    it has not built a processor for, and answering it a second way would let the two
    disagree about a tree the application can read.
    """
    names: dict[str, str] = {}
    for key, value in normalize(settings).items():
        if key in _META_KEYS or key.startswith("positions"):
            continue
        names[str(value).strip()] = key
    return names


def is_action_name(name: str, settings: ConfigSource) -> bool:
    """Whether a configuration key may name an action, rather than drive the reader.

    Used on what a user types into the import wizard: a name that collides with
    ``CacheSize`` or ``Positions`` would silently reconfigure the reader instead of
    naming a code.
    """
    key = name.strip().lower()
    if not key or key in _META_KEYS or key.startswith("positions"):
        return False
    if key in normalize(settings):
        return True
    return key.replace("_", "").isalnum()


class ActionProcessor:
    """
    Class to process actions and interact with poker range files.
    """

    def __init__(self, position_list: list[str], tree_infos: dict[str, Any], configs: ConfigSource) -> None:
        """
        Initializes the ActionProcessor with positions, tree information, and configurations.

        :param position_list: List of active positions.
        :param tree_infos: Information about the range tree.
        :param configs: Application configurations.
        """
        self.position_list = position_list
        self.tree_infos = tree_infos
        self.configs = configs
        # A missing folder is not fatal here: the node index simply comes back empty and
        # every cell reads as unavailable. TreeReader is the layer that refuses to build.
        self.path: str = resolve_range_folder(tree_infos["folder"]) or tree_infos["folder"]
        self.tree_infos["folder"] = self.path
        pinned = tree_infos.get("_pinned_generation")
        self._pinned_generation = pinned if isinstance(pinned, PinnedGeneration) else None
        if self._pinned_generation and canonical_resource_path(self.path) != canonical_resource_path(
            str(self._pinned_generation.directory)
        ):
            raise GenerationError("Pinned generation does not match the selected range folder.")
        self._snapshot_lock = threading.RLock()
        self._navigation_cache: tuple[FileVersion, frozenset[str], set[str]] | None = None
        self._source_names_cache: OrderedDict[tuple[tuple[tuple[str, str], ...], str], list[str]] = OrderedDict()
        self._source_names_config: tuple[Any, ...] | None = None
        self._diagnostic_local = threading.local()

        self._settings = normalize(configs)

        self.cache_size: int = int(self._setting("CacheSize", 100))
        self.ending: str = str(self._setting("Ending", DEFAULT_ENDING))
        self.valid_actions = [
            action.strip()
            for action in self._setting("ValidActions", DEFAULT_VALID_ACTIONS).split(",")
            if action.strip()
        ]
        self.action_codes = self._build_action_codes()
        self.raise_size_keys = self._build_raise_size_keys()
        # Which line of play exists is still answered from the folder index: the range
        # files stay, and that lookup is already O(1). Only reading a hand out of one of
        # them is worth handing to a database.
        self.store = None
        if self._use_database():
            if self._pinned_generation is not None:
                self.store = sqlite_store.get_store(
                    self.path, self.ending, published_manifest_digest=self._pinned_generation.manifest_digest
                )
            else:
                self.store = sqlite_store.get_store(self.path, self.ending)
        if self.store is not None:
            self._file_names = self.store.range_filenames
            self._nodes = self._index_tree_nodes(self.store.range_filenames)
            self._nodes_fingerprint = self.store.fingerprint
        elif self._pinned_generation is not None:
            # The publication already has a verified inventory. Build the index once
            # from that inventory instead of scanning the directory per decision.
            self._file_names = frozenset(
                name for name in self._pinned_generation.file_hashes if name.endswith(self.ending)
            )
            self._nodes = self._index_tree_nodes(self._file_names)
            self._nodes_fingerprint = self._pinned_generation.identity
        else:
            self._file_names = frozenset()
            self._nodes = set()
            self._nodes_fingerprint = self._refresh_nodes()

        logger.debug(
            "ActionProcessor ready: %s, sizings=%s, %d indexed nodes",
            self.path,
            self.raise_size_keys,
            len(self._nodes),
        )

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def _setting(self, name: str, default: Any = None) -> Any:
        """Read a setting regardless of key casing."""
        return self._settings.get(name.lower(), default)

    @property
    def last_diagnostic(self) -> str | None:
        """Diagnostic for the calling thread's most recent unavailable decision."""
        return getattr(self._diagnostic_local, "message", None)

    @last_diagnostic.setter
    def last_diagnostic(self, message: str | None) -> None:
        self._diagnostic_local.message = message

    def _use_database(self) -> bool:
        """Whether this tree should be read through its SQLite store."""
        return str(self._setting("UseDatabase", "no")).strip().lower() in ("yes", "true", "1")

    def _build_action_codes(self) -> dict[str, str]:
        """Map every action name to the numeric code used in range file names.

        ``Positions`` and its per-table-size variants name seats, not actions, so the
        whole family is skipped rather than each spelling being listed.
        """
        codes = dict(DEFAULT_ACTION_CODES)
        for key, value in self._settings.items():
            if key not in _META_KEYS and not key.startswith("positions"):
                codes[key] = value
        return codes

    def _build_raise_size_keys(self) -> list[str]:
        """Order the candidate raise sizings declared in ``RaiseSizeList``.

        Each entry of the list *is* the name of a configuration key: ``Raise75`` must
        exist and hold the matching Monker code (``40075``). An unknown entry is a
        configuration error, not a value to invent -- that silent auto-fill is exactly
        what used to make the application go mute.
        """
        raw = self._setting("RaiseSizeList", DEFAULT_RAISE_SIZE_LIST)
        keys, unknown = [], []
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if entry.lower() in self.action_codes:
                keys.append(entry)
            else:
                unknown.append(entry)

        if unknown:
            available = sorted(k for k in self.action_codes if k not in DEFAULT_ACTION_CODES)
            raise InvalidRaiseSizing(
                f"RaiseSizeList references unknown sizings: {', '.join(unknown)}. "
                f"Declare them in [TreeReader] together with their Monker code "
                f"(known sizings: {', '.join(available) or 'none'})."
            )
        if not keys:
            raise InvalidRaiseSizing("RaiseSizeList is empty: no raise sizing declared.")
        return keys

    # ------------------------------------------------------------------
    # Tree index
    # ------------------------------------------------------------------

    def _range_file_names(self) -> frozenset[str]:
        """Snapshot the range file names without retaining an alias-specific path key."""
        try:
            with os.scandir(self.path) as entries:
                return frozenset(
                    entry.name for entry in entries if entry.name.endswith(self.ending) and entry.is_file()
                )
        except OSError as error:
            logger.warning("Range folder unreadable (%s): %s", self.path, error)
            return frozenset()

    def _navigation_index(self, *, refresh: bool = False) -> tuple[frozenset[str], set[str]]:
        """Cache directory names for navigation; decisions still verify file contents."""
        if self._pinned_generation is not None:
            return self._file_names, self._nodes
        version = _file_version(self.path)
        with self._snapshot_lock:
            cached = self._navigation_cache
            if not refresh and version is not None and cached is not None and cached[0] == version:
                return cached[1], cached[2]
        names = self._range_file_names()
        nodes = self._index_tree_nodes(names)
        if version is not None and _file_version(self.path) == version:
            with self._snapshot_lock:
                self._navigation_cache = (version, names, nodes)
        return names, nodes

    def _index_tree_nodes(self, filenames: frozenset[str] | None = None) -> set[str]:
        """Index every reachable node of the tree.

        An intermediate node does not always own a file, but it always prefixes the
        files of its descendants, so every prefix is recorded. This makes testing a line
        of play an O(1) lookup instead of one disk access per displayed cell.
        """
        nodes: set[str] = set()
        names = self._range_file_names() if filenames is None else filenames
        for name in names:
            if not name.endswith(self.ending):
                continue
            parts = name[: -len(self.ending)].split(".")
            for depth in range(1, len(parts) + 1):
                nodes.add(".".join(parts[:depth]))
        return nodes

    def _refresh_nodes(self) -> str | None:
        """Publish a node index only when its folder fingerprint stayed stable."""
        for _ in range(_DECISION_READ_ATTEMPTS):
            try:
                before = sqlite_store.tree_fingerprint(self.path, self.ending)
            except OSError as error:
                logger.warning("Cannot fingerprint range folder %s (%s)", self.path, error)
                self._nodes = set()
                return None
            filenames = self._range_file_names()
            nodes = self._index_tree_nodes(filenames)
            try:
                after = sqlite_store.tree_fingerprint(self.path, self.ending)
            except OSError as error:
                logger.warning("Cannot fingerprint range folder %s (%s)", self.path, error)
                continue
            if before == after:
                with self._snapshot_lock:
                    self._nodes = nodes
                    self._file_names = filenames
                    self._nodes_fingerprint = after
                return after
        logger.warning("Range folder %s changed while its action index was being read", self.path)
        return None

    def _stem(self, action_sequence: ActionSequence) -> str:
        """File name of a sequence, without the extension."""
        return ".".join(self.action_codes[action.lower()] for _, action in action_sequence)

    def has_node(self, action_sequence: ActionSequence, node_index: set[str] | None = None) -> bool:
        """Whether an action sequence maps to a line that exists in the tree."""
        try:
            nodes = self._nodes if node_index is None else node_index
            return self._stem(action_sequence) in nodes
        except KeyError:
            return False

    def read_file_into_hash(self, filename: str) -> dict[str, str]:
        """
        Reads a range file and returns its content as a dictionary.

        :param filename: Path to the file to read.
        :return: Dictionary containing hands and their associated information.
        """
        logger.debug("Reading file and creating hash: %s", filename)
        hand_info_hash = {}
        try:
            with open(filename, "r", encoding="utf-8-sig") as file:
                lines = file.readlines()
                for i in range(0, len(lines), 2):
                    hand = lines[i].strip()
                    if hand:
                        info = lines[i + 1].strip() if i + 1 < len(lines) else ""
                        hand_info_hash[hand] = info
        except FileNotFoundError:
            logger.error("Specified file not found: %s", filename)
            return {}
        except OSError as error:
            logger.error("Error reading file %s: %s", filename, error)
            raise
        return hand_info_hash

    def hands_at(self, action_sequence: ActionSequence) -> list[str]:
        """The hands a node holds, as its file stores them.

        Asked when a hand has to be one the node actually has, rather than one dealt at
        random and hoped for -- which a truncated export does not answer.
        """
        filename = os.path.join(self.path, self.get_filename(action_sequence))
        return list(self.read_file_into_hash(filename))

    def get_action_sequence(self, action_list: ActionSequence) -> ActionSequence:
        """
        Generates a complete action sequence by filling in with 'Fold'.

        :param action_list: List of actions to analyze.
        :return: Complete list of actions.
        """
        logger.debug("Generating action sequence for: %s", action_list)
        full_action_list = []
        start_index = 0
        position_already_folded = []

        for action in action_list:
            for index in range(len(self.position_list)):
                position_index = (index + start_index) % len(self.position_list)
                position = self.position_list[position_index]
                if position != action[0]:
                    if position not in position_already_folded:
                        full_action_list.append((position, "Fold"))
                        position_already_folded.append(position)
                else:
                    full_action_list.append((position, action[1]))
                    start_index = position_index + 1
                    break
        logger.debug("Complete action sequence generated: %s", full_action_list)
        return full_action_list

    def get_results(
        self,
        hand: str,
        action_before_list: ActionSequence,
        position: str,
        *,
        require_complete: bool = False,
    ) -> list[Result]:
        """
        Retrieves results for a given hand and action sequence.

        One entry per action the tree holds at this decision, in the order the actions
        are declared -- which for a raise is one entry per *bet size* that exists here,
        not one for the generic name: see :meth:`action_sequences_at`.

        :param hand: Hand to analyze.
        :param action_before_list: Actions taken before the current position.
        :param position: Current position.
        :param require_complete: Validate this Monker ``.rng`` vector before returning
            it to a consumer that may score it. Low-level readers may still inspect
            partial ranges or source weights by leaving this false.
        :return: Results as a list.
        """
        self.last_diagnostic = None
        if position not in self.position_list:
            logger.error("%s is not a valid position in the selected tree.", position)
            return []

        hand = convert_hand(hand)
        logger.debug("Analyzing results for hand: %s and position: %s", hand, position)
        for attempt in range(1, _DECISION_READ_ATTEMPTS + 1):
            store = self.store
            with self._snapshot_lock:
                node_index = self._nodes
                node_fingerprint = self._nodes_fingerprint
            if store is not None and store.fingerprint == node_fingerprint:
                sequences = self.action_sequences_at(
                    action_before_list,
                    position,
                    node_index=node_index,
                    range_filenames=store.range_filenames,
                )
                source_names = self._explicit_source_names(action_before_list, position)
                available, results = self._read_store_decision(store, sequences, hand, require_complete, source_names)
                if available:
                    return results

            stable, results = self._read_file_decision(hand, action_before_list, position, attempt, require_complete)
            if stable:
                return results

        if self.last_diagnostic is None:
            self.last_diagnostic = "Range files did not stabilize; this decision is unavailable."
        logger.error("Decision for %s in %s is unavailable: %s", hand, self.path, self.last_diagnostic)
        return []

    def _read_store_decision(
        self,
        store: sqlite_store.TreeStore,
        sequences: list[ActionSequence],
        hand: str,
        require_complete: bool,
        source_names: list[str] | None,
    ) -> tuple[bool, list[Result]]:
        generation = self._pinned_generation
        names = [self.get_filename(sequence) for sequence in sequences] if generation else []

        def source_changed() -> bool:
            if generation is None:
                # A session can retain a store after its legacy source is
                # re-exported. Validate around the complete lookup, then fall
                # back to a coherent file read if the cache is stale.
                try:
                    if source_names is not None:
                        return not store.source_files_unchanged(source_names)
                    return sqlite_store.tree_fingerprint(self.path, self.ending) != store.fingerprint
                except OSError:
                    return True
            issue = generation.node_issue(names)
            if issue:
                self.last_diagnostic = f"Published generation {generation.identity}: {issue}"
                return True
            return False

        # A valid cache alone does not establish that its source publication is
        # still the one pinned by the caller. Discard the whole decision if it moves.
        if source_changed():
            return (True, []) if generation is not None else (False, [])
        # A valid source can have been restored after the cache was built from
        # different bytes. Retry from verified files when its index is stale.
        if generation is not None and not store.source_files_unchanged(names):
            return False, []
        try:
            rows = store.lookup_hands((self.get_filename(sequence), hand) for sequence in sequences)
        except sqlite3.Error as error:
            logger.warning(
                "SQLite decision read failed in %s (%s); retrying the complete decision from files",
                self.db_label(),
                error,
            )
            self.store = None
            sqlite_store.forget(self.path, expected_store=store)
            return False, []
        if source_changed():
            return (True, []) if generation is not None else (False, [])
        if generation is not None and not store.source_files_unchanged(names):
            return False, []
        results = [
            [sequence[-1][1], row[0], row[1]] if row is not None else ["", 0.0, 0.0]
            for sequence, row in zip(sequences, rows, strict=True)
        ]
        if self._reject_incomplete_distribution(results, hand, require_complete, sequences):
            return True, []
        logger.debug("Results retrieved from one SQLite generation: %s", results)
        return True, results

    def _read_file_decision(
        self,
        hand: str,
        action_before_list: ActionSequence,
        position: str,
        attempt: int,
        require_complete: bool,
    ) -> tuple[bool, list[Result]]:
        if self._pinned_generation is not None:
            return self._read_pinned_file_decision(
                hand, action_before_list, position, require_complete, self._pinned_generation
            )
        # File fallback is one decision-level snapshot. The fingerprint is checked
        # around every action read; if any range moved, discard all rows and retry.
        try:
            before = sqlite_store.tree_fingerprint(self.path, self.ending)
        except OSError as error:
            logger.warning("Cannot read a stable range snapshot from %s (%s)", self.path, error)
            self.last_diagnostic = f"Range folder is unavailable: {error}"
            return False, []
        with self._snapshot_lock:
            cached = before == self._nodes_fingerprint
            filenames = self._file_names
            nodes = self._nodes
        if not cached:
            filenames = self._range_file_names()
            nodes = self._index_tree_nodes(filenames)
        sequences = self.action_sequences_at(action_before_list, position, node_index=nodes, range_filenames=filenames)
        results = self._read_file_actions(hand, sequences, require_complete)
        if results is None:
            return True, []
        try:
            after = sqlite_store.tree_fingerprint(self.path, self.ending)
        except OSError as error:
            logger.warning("Cannot validate range snapshot from %s (%s)", self.path, error)
            self.last_diagnostic = f"Range folder is unavailable: {error}"
            return False, []
        if before != after:
            self.last_diagnostic = "Range files did not stabilize; this decision is unavailable."
            logger.warning(
                "Range files of %s changed during decision read (attempt %d of %d); discarding partial rows",
                self.path,
                attempt,
                _DECISION_READ_ATTEMPTS,
            )
            return False, []
        if self._reject_incomplete_distribution(results, hand, require_complete, sequences):
            return True, []
        self.last_diagnostic = None
        with self._snapshot_lock:
            self._nodes = nodes
            self._file_names = filenames
            self._nodes_fingerprint = after
        logger.debug("Results retrieved from one stable file generation: %s", results)
        return True, results

    def _read_pinned_file_decision(
        self,
        hand: str,
        action_before_list: ActionSequence,
        position: str,
        require_complete: bool,
        generation: PinnedGeneration,
    ) -> tuple[bool, list[Result]]:
        """Read only the pinned node's files, checking their versions around the read."""
        sequences = self.action_sequences_at(
            action_before_list, position, node_index=self._nodes, range_filenames=self._file_names
        )
        names = [self.get_filename(sequence) for sequence in sequences]
        issue = generation.node_issue(names)
        if issue:
            self.last_diagnostic = f"Published generation {generation.identity}: {issue}"
            return True, []
        results = self._read_file_actions(hand, sequences, require_complete)
        issue = generation.node_issue(names)
        if issue:
            self.last_diagnostic = f"Published generation {generation.identity}: {issue}"
            return True, []
        if results is None or self._reject_incomplete_distribution(results, hand, require_complete, sequences):
            return True, []
        return True, results

    def _read_file_actions(
        self, hand: str, sequences: list[ActionSequence], require_complete: bool
    ) -> list[Result] | None:
        """Read all actions, preserving errors separately from missing hands."""
        self.last_diagnostic = None
        try:
            results = []
            for sequence in sequences:
                result = self.read_hand_from_files(hand, sequence)
                if require_complete and self.last_diagnostic:
                    return None
                results.append(result)
            return results
        except (OSError, UnicodeError) as error:
            self.last_diagnostic = f"Range action could not be read: {error}"
            logger.error("Decision for %s is unavailable: %s", hand, self.last_diagnostic)
            return None

    def _reject_incomplete_distribution(
        self, results: list[Result], hand: str, require_complete: bool, sequences: list[ActionSequence]
    ) -> bool:
        diagnostic = self._distribution_diagnostic(results) if require_complete else None
        if diagnostic is None:
            return False
        actions = ", ".join(f"{sequence[-1][1]}={self.get_filename(sequence)}" for sequence in sequences)
        self.last_diagnostic = f"{diagnostic} source={self.path} actions=[{actions}]"
        logger.error("Decision for %s in %s is unavailable: %s", hand, self.path, self.last_diagnostic)
        return True

    def _distribution_diagnostic(self, results: list[Result]) -> str | None:
        """Reject non-finite/out-of-range values and incomplete Monker distributions.

        An empty action name is the legacy placeholder for a hand absent from one file.
        A partially missing vector is unavailable. An entirely absent hand remains
        distinguishable through the caller's normal no-strategy path.
        """
        if self.ending.lower() != ".rng":
            return None
        present = [result for result in results if result[0]]
        if not present:
            return None
        if len(present) != len(results):
            missing = [str(index) for index, result in enumerate(results) if not result[0]]
            return f"Missing hand rows for expected action positions: {', '.join(missing)}."
        total = 0.0
        for action, frequency, ev in present:
            diagnostic = self._distribution_value_diagnostic(action, frequency, ev)
            if diagnostic is not None:
                return diagnostic
            total += frequency
        return self._distribution_sum_diagnostic(total)

    @staticmethod
    def _distribution_value_diagnostic(action: str, frequency: float, ev: float | None) -> str | None:
        if not math.isfinite(frequency) or not 0.0 <= frequency <= 1.0:
            return f"Action {action} has an invalid frequency ({frequency!r})."
        if ev is not None and not math.isfinite(ev):
            return f"Action {action} has a non-finite EV ({ev!r})."
        return None

    @staticmethod
    def _distribution_sum_diagnostic(total: float) -> str | None:
        # Compare against explicit inclusive bounds to avoid rounding at the boundary.
        if not 1.0 - _FREQUENCY_SUM_TOLERANCE <= total <= 1.0 + _FREQUENCY_SUM_TOLERANCE:
            return (
                f"Strategy frequencies sum to {total:.6g}; expected 1.0 within "
                f"the Monker .rng precision tolerance ({_FREQUENCY_SUM_TOLERANCE:g})."
            )
        return None

    def action_sequences_at(
        self,
        action_before_list: ActionSequence,
        position: str,
        node_index: set[str] | None = None,
        range_filenames: frozenset[str] | None = None,
    ) -> list[ActionSequence]:
        """Every action this decision offers, as complete action sequences.

        A generic ``Raise`` becomes one entry per declared sizing whose file is there,
        rather than one entry resolved to the first sizing that exists: a Monker export
        writes a file per bet size, so a node offering two sizes offers two raises, and
        keeping only the first would hide the rest of the node from the grid and from
        the trainer. Everything else keeps its single declared name.

        Existence is the file, not the prefix index: the index also records the prefixes
        of *deeper* lines, so a sizing it mentions can lead nowhere while the next one
        holds the whole node.

        :param action_before_list: Actions taken before the current position.
        :param position: Current position.
        :return: One complete action sequence per action available here.
        """
        check_navigation = False
        if node_index is None:
            with self._snapshot_lock:
                node_index = self._nodes
                node_fingerprint = self._nodes_fingerprint
            store = self.store
            if store is not None and store.fingerprint == node_fingerprint:
                range_filenames = store.range_filenames
            else:
                # A generic raise is resolved using descendant prefixes, which
                # may exist without a file at the prefix itself. On a mutable
                # legacy tree only a new inventory can detect such additions
                # when directory timestamps have not advanced.
                resolve_raises = self._pinned_generation is None and any(
                    action == "Raise" for _, action in action_before_list
                )
                range_filenames, node_index = self._navigation_index(refresh=resolve_raises)
                check_navigation = self._pinned_generation is None
        prefix = self.find_valid_raise_sizes(self.get_action_sequence(action_before_list), node_index)
        sequences = []
        for candidate in self._action_candidates(position):
            sequence = self.get_action_sequence([*prefix, candidate])
            indexed = self.test_action_sequence(sequence, range_filenames)
            # Directory timestamps may not advance for a new or removed action.
            if check_navigation and indexed != self.test_action_sequence(sequence):
                filenames, nodes = self._navigation_index(refresh=True)
                return self.action_sequences_at(action_before_list, position, nodes, filenames)
            if indexed:
                sequences.append(sequence)
        return sequences

    def _action_candidates(self, position: str) -> ActionSequence:
        candidates: ActionSequence = []
        for action in self.valid_actions:
            if action == "Raise":
                candidates.extend((position, size_key) for size_key in self.raise_size_keys)
            else:
                candidates.append((position, action))
        return candidates

    def _explicit_source_names(self, actions: ActionSequence, position: str) -> list[str] | None:
        """List all possible files for an explicit prefix, including absent actions.

        Generic raises depend on descendant inventory, so they require a full
        fingerprint when validating a legacy store.
        """
        if self._pinned_generation is not None or any(action == "Raise" for _, action in actions):
            return None
        # Cache only name construction. The store still checks each file version
        # before and after the lookup, including names absent from the inventory.
        key = (tuple(actions), position)
        for _ in range(_DECISION_READ_ATTEMPTS):
            with self._snapshot_lock:
                config = self._source_names_configuration()
                if config != self._source_names_config:
                    self._source_names_cache.clear()
                    self._source_names_config = (
                        self.position_list.copy(),
                        self.valid_actions.copy(),
                        self.raise_size_keys.copy(),
                        self.action_codes.copy(),
                        self.ending,
                    )
                snapshot = self._source_names_config
                cached = self._source_names_cache.get(key)
                if cached is not None:
                    self._source_names_cache.move_to_end(key)
                    return cached
            prefix = self.get_action_sequence(actions)
            names = [
                self.get_filename(self.get_action_sequence([*prefix, candidate]))
                for candidate in self._action_candidates(position)
            ]
            with self._snapshot_lock:
                # Another reader may have invalidated the cache while we built
                # the names. Never publish or use a mixed configuration.
                if snapshot != self._source_names_config or snapshot != self._source_names_configuration():
                    continue
                self._source_names_cache[key] = names
                self._source_names_cache.move_to_end(key)
                if len(self._source_names_cache) > 256:
                    self._source_names_cache.popitem(last=False)
                return names
        # A changing configuration cannot safely use the per-file shortcut.
        return None

    def _source_names_configuration(self) -> tuple[Any, ...]:
        return self.position_list, self.valid_actions, self.raise_size_keys, self.action_codes, self.ending

    def find_valid_raise_sizes(
        self, full_action_sequence: ActionSequence, node_index: set[str] | None = None
    ) -> ActionSequence:
        """
        Substitutes every generic 'Raise' by a sizing that exists in this tree.

        Each entry of ``RaiseSizeList`` is tried in order and kept as soon as the
        resulting line of play is present in the tree. Probing matters because trees do
        not all use the same sizings: taking the first entry unconditionally yields a
        file name that does not exist, and the cell silently comes back empty.

        :param full_action_sequence: Complete action sequence.
        :return: New sequence with concrete raise sizings.
        """
        if node_index is None:
            with self._snapshot_lock:
                node_index = self._nodes
        resolved = []
        for position, action in full_action_sequence:
            if action != "Raise":
                resolved.append((position, action))
                continue

            for size_key in self.raise_size_keys:
                if self.has_node(resolved + [(position, size_key)], node_index):
                    resolved.append((position, size_key))
                    break
            else:
                # No sizing leads anywhere; keep the first one so the caller still gets a
                # well-formed sequence, and let test_action_sequence reject it.
                logger.debug("No valid raise sizing for %s after %s in %s", position, resolved, self.path)
                resolved.append((position, self.raise_size_keys[0]))

        logger.debug("Sequence after sizing resolution: %s", resolved)
        return resolved

    def test_action_sequence(
        self, action_sequence: ActionSequence, range_filenames: frozenset[str] | None = None
    ) -> bool:
        """
        Checks if a file for a given action sequence exists.

        :param action_sequence: Action sequence.
        :return: Boolean indicating file existence.
        """
        if range_filenames is not None:
            return self.get_filename(action_sequence) in range_filenames
        filename = os.path.join(self.path, self.get_filename(action_sequence))
        exists = os.path.isfile(filename)
        logger.debug("Testing existence of file %s: %s", filename, exists)
        return exists

    def read_hand(self, hand: str, action_sequence: ActionSequence) -> Result:
        """
        Reads hand data directly from a file.

        :param hand: Hand to read.
        :param action_sequence: Action sequence.
        :return: Hand information.
        """
        filename = os.path.join(self.path, self.get_filename(action_sequence))
        logger.debug("Reading data for hand: %s from file: %s", hand, filename)
        try:
            with open(filename, "r", encoding="utf-8-sig") as handle:
                # Range files are strict line pairs: hand, then "frequency;ev". Read them
                # as pairs and compare hands for equality -- a substring match would let
                # "AA(2A)" be found inside a longer line, and the previous length guard
                # silently excluded the longer PLO5 hand strings.
                for line in handle:
                    info_line = handle.readline()
                    if line.strip() == hand:
                        return self._parse_entry(info_line, action_sequence, filename)
                    if not info_line:
                        break
        except FileNotFoundError:
            logger.error("File not found: %s", filename)
            raise
        except OSError as error:
            logger.error("Error reading file %s: %s", filename, error)
            raise
            return ["", 0.0, 0.0]

        normalized = self._normalized_entries(self.read_file_into_hash(filename)).get(hand)
        if normalized is None:
            return ["", 0.0, 0.0]
        return self._parse_entry(normalized, action_sequence, filename)

    def _normalized_entries(self, entries: dict[str, str]) -> dict[str, str]:
        """Indexes one file's entries by their canonical hand, for a Monker 2 tree.

        Built only once a direct lookup has missed. Normalizing every stored hand up
        front makes reading a range file roughly seven times slower (2.7ms to 18.5ms for
        the 16432 hands of a file in the shipped tree), for a case a Monker 1 tree never
        has.

        :param entries: ``{stored hand: info line}`` for one range file.
        :return: ``{canonical hand: info line}``.
        """
        index: dict[str, str] = {}
        for stored, info in entries.items():
            # This walks a file that nothing has validated, so a line the converter
            # cannot make sense of is skipped rather than allowed to end the lookup.
            try:
                index.setdefault(normalize_monker_hand(stored), info)
            except (AttributeError, IndexError, KeyError):
                logger.debug("Skipping unreadable entry %r while indexing a range file", stored)
        return index

    def _cached_normalized_entries(
        self, filename: str, version: FileVersion, entries: dict[str, str]
    ) -> dict[str, str]:
        """The Monker 2 index of a cached file, built on its first miss and kept.

        A Monker 2 tree misses the direct lookup every single time, so rebuilding the
        index per action and per hand would put that 18.5ms back on every one of them --
        seconds across a grid. It is kept next to the file it indexes and dropped with it.
        """
        key = canonical_resource_path(filename)
        with _CACHE_LOCK:
            cached = NORMALIZED_CACHE.get(key)
            if cached is not None and cached[0] == version:
                return cached[1]
        index = self._normalized_entries(entries)
        with _CACHE_LOCK:
            cached_file = CACHE.get(key)
            if cached_file is not None and cached_file[0] == version:
                NORMALIZED_CACHE[key] = (version, index)
        return index

    def read_hand_from_files(self, hand: str, action_sequence: ActionSequence) -> Result:
        """Reads hand data from the range file itself, through the cache or not."""
        if self.cache_size == 0:
            return self.read_hand(hand, action_sequence)
        return self.read_hand_with_cache(hand, action_sequence)

    def read_hand_from_store(self, hand: str, action_sequence: ActionSequence) -> Result:
        """
        Reads hand data from the SQLite store instead of the range file.

        Hands are stored canonically, so the Monker 2 fallback of the file reader has no
        equivalent here -- the ordering was resolved when the database was built.

        A database that becomes unusable mid-session -- deleted, corrupted, a failing
        disk -- costs this reader its store and nothing else: the range files it was built
        from are still there, and the request is served from them.

        :param hand: Hand to read.
        :param action_sequence: Action sequence.
        :return: Hand information.
        """
        basename = self.get_filename(action_sequence)
        store = self.store
        if store is None:  # pragma: no cover - get_results only calls this with a store
            return self.read_hand_from_files(hand, action_sequence)
        try:
            row = store.lookup_hand(basename, hand)
        except sqlite3.Error as error:
            logger.error("Lookup failed in %s (%s); reading range files instead", self.db_label(), error)
            self.store = None
            sqlite_store.forget(self.path, expected_store=store)
            return self.read_hand_from_files(hand, action_sequence)
        if row is None:
            logger.debug("Hand %s not found in %s of %s", hand, basename, self.db_label())
            return ["", 0.0, 0.0]
        frequency, ev = row
        return [action_sequence[-1][1], frequency, ev]

    def db_label(self) -> str:
        """The store's database, for log lines."""
        if self.store is not None:
            return self.store.db_path
        return os.path.join(self.path, sqlite_store.DB_NAME)

    def _parse_entry(self, info_line: str, action_sequence: ActionSequence, filename: str) -> Result:
        """Turn a ``frequency;ev`` line into a ``[action, frequency, ev]`` result.

        The EV is optional. Monker leaves it out for a hand the board makes
        impossible, writing the frequency alone — about one hand in twenty on a
        preflop export with a board applied. Requiring it dropped those hands to
        a zero frequency, which reads as "never played" rather than "played, EV
        unknown".
        """
        last_action = action_sequence[-1][1]
        values = parse_values(info_line)
        if values is None:
            logger.error("Malformed entry %r in %s", info_line.strip(), filename)
            self.last_diagnostic = f"Malformed entry for {last_action} in {filename}."
            return ["", 0.0, 0.0]
        frequency, ev = values
        return [last_action, frequency, ev]

    def read_hand_with_cache(self, hand: str, action_sequence: ActionSequence) -> Result:
        """
        Reads hand data using a cache.

        :param hand: Hand to read.
        :param action_sequence: Action sequence.
        :return: Hand information.
        """
        filename = os.path.join(self.path, self.get_filename(action_sequence))
        logger.debug("Reading data for hand: %s with cache from file: %s", hand, filename)
        key = canonical_resource_path(filename)

        for _ in range(_DECISION_READ_ATTEMPTS):
            version = _file_version(filename)
            if version is None:
                raise FileNotFoundError(filename)
            with _CACHE_LOCK:
                cached = CACHE.get(key)
                if cached is not None and cached[0] == version:
                    CACHE.move_to_end(key)
                    entries = cached[1]
                else:
                    entries = None

            if entries is None:
                entries = self.read_file_into_hash(filename)
                if _file_version(filename) != version:
                    continue
                with _CACHE_LOCK:
                    current = CACHE.get(key)
                    if current is None and self.cache_size > 0:
                        while len(CACHE) >= self.cache_size:
                            evicted, _ = CACHE.popitem(last=False)
                            NORMALIZED_CACHE.pop(evicted, None)
                    if current is None or current[0] != version:
                        CACHE[key] = (version, entries)
                        CACHE.move_to_end(key)
                        NORMALIZED_CACHE.pop(key, None)
                    else:
                        entries = current[1]

            hand_info = entries.get(hand)
            if hand_info is None:
                hand_info = self._cached_normalized_entries(filename, version, entries).get(hand)
            if _file_version(filename) != version:
                continue
            if hand_info is None:
                logger.debug("Hand %s not found in file %s", hand, filename)
                return ["", 0.0, 0.0]
            return self._parse_entry(hand_info, action_sequence, filename)

        logger.warning("Range file %s changed during lookup; the hand is unavailable", filename)
        raise OSError(f"Range file changed during lookup: {filename}")

    def get_filename(self, action_sequence: ActionSequence) -> str:
        """
        Generates a filename based on the action sequence.

        :param action_sequence: Action sequence.
        :return: Filename, or "" if an action has no configured code.
        """
        try:
            stem = self._stem(action_sequence)
        except KeyError as error:
            logger.error("Missing code for action %s in configuration.", error)
            return ""
        filename = stem + self.ending
        logger.debug("Generated filename: %s", filename)
        return filename
