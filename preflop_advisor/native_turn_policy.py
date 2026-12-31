"""Read-only inspection of the bounded poker-eval native turn policy export."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_RANKS = "23456789TJQKA"
_SUITS = "cdhs"
MAX_POLICY_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
_ORDER = (
    "combo_policy_rows[combo_index] aligns with ranges[actor].combos[combo_index] in ascending numeric "
    "cards_mask order; the exporter applies an explicit permutation from solver-declared range order."
)


@dataclass(frozen=True)
class NativeTurnDecision:
    actor: int
    facing_bet: bool
    cards_mask: str
    range_weight: float
    actions: tuple[str, ...]
    probabilities: tuple[float, ...] | None


@dataclass(frozen=True)
class NativeTurnInspection:
    export_sha256: str
    manifest_sha256: str
    board: str
    pot: float
    bet_size: float
    big_blind: float
    invested: tuple[float, float]
    stacks: tuple[float, float]
    first_to_act: int
    algorithm: str
    seed: int
    iteration_budget: int
    iterations: int
    target_reached: bool
    compatible_pairs: int
    decisions: tuple[NativeTurnDecision, ...]


def _read_json(path: Path, limit: int) -> tuple[dict[str, Any], str]:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("native policy document exceeds size limit")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ValueError(f"invalid JSON number: {value}")

    document = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
    if not isinstance(document, dict):
        raise ValueError("native policy document must be an object")  # noqa: TRY004
    return document, hashlib.sha256(raw).hexdigest()


def _number(value: Any) -> float:
    if type(value) not in (int, float):
        raise ValueError("expected finite native policy number")
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError("expected finite native policy number") from error
    if not math.isfinite(number):
        raise ValueError("expected finite native policy number")
    return number


def _seat(value: Any) -> int:
    if type(value) is not int or value not in (0, 1):
        raise ValueError("invalid native seat")
    return value


def _board_mask(board: Any) -> int:
    if not isinstance(board, str) or len(board) != 8:
        raise ValueError("invalid native turn board")
    mask = 0
    for index in range(0, 8, 2):
        rank, suit = board[index], board[index + 1]
        if rank not in _RANKS or suit not in _SUITS:
            raise ValueError("invalid native turn card")
        bit = 1 << (_SUITS.index(suit) * 13 + _RANKS.index(rank))
        if mask & bit:
            raise ValueError("duplicate native turn card")
        mask |= bit
    return mask


def _range(value: Any, seat: int, board: int) -> list[tuple[str, int, float]]:
    if not isinstance(value, dict) or _seat(value.get("seat")) != seat:
        raise ValueError("native ranges must be seat ordered")
    combos = value.get("combos")
    if not isinstance(combos, list) or not 1 <= len(combos) <= 4096:
        raise ValueError("invalid native range size")
    digest = hashlib.sha256(f"pe-plo4-weighted-range/v1|{len(combos)}|".encode())
    result = []
    previous = -1
    for combo in combos:
        text, mask, weight = _combo(combo, previous, board)
        indices = ",".join(str(bit) for bit in range(52) if mask & (1 << bit))
        bits = struct.pack(">d", weight).hex()
        digest.update(f"[{indices}]:{bits};".encode())
        result.append((text, mask, weight))
        previous = mask
    if value.get("hash") != "sha256:" + digest.hexdigest():
        raise ValueError("native range hash mismatch")
    return result


def _combo(combo: Any, previous: int, board: int) -> tuple[str, int, float]:
    if not isinstance(combo, dict):
        raise ValueError("invalid native combo")  # noqa: TRY004
    text = _mask_text(combo.get("cards_mask"))
    mask = int(text, 16)
    weight = _number(combo.get("weight"))
    if mask <= previous or mask >= 1 << 52 or mask.bit_count() != 4 or mask & board or weight < 0:
        raise ValueError("invalid or unordered native combo")
    return text, mask, weight


def _mask_text(text: Any) -> str:
    if not isinstance(text, str) or len(text) != 18 or not text.startswith("0x"):
        raise ValueError("invalid native mask")
    if any(char not in "0123456789abcdef" for char in text[2:]):
        raise ValueError("invalid native mask")
    return text


@dataclass(frozen=True)
class _TurnSettings:
    board: str
    first: int
    bet: float
    blind: float
    pot: float
    invested: tuple[float, float]
    stacks: tuple[float, float]
    algorithm: str
    seed: int
    budget: int
    iterations: int
    target_reached: bool


def _check_contract(native: dict[str, Any], manifest: dict[str, Any], policy_hash: str) -> None:
    expected = {
        "schema": "pe-plo4-turn-average-policy-rows/v1",
        "producer_status": "native_solver_export",
        "scope": "fixed_bet_turn_state_check_bet_fold_call",
        "chance_semantics": "uniform_legal_river_per_compatible_hand_pair",
    }
    if (
        manifest.get("schema") != "pe-plo4-native-turn-export-demo-manifest/v2"
        or manifest.get("combo_order_contract") != _ORDER
        or manifest.get("export_sha256") != policy_hash
        or any(native.get(key) != value for key, value in expected.items())
        or native.get("combo_order_contract", "canonical_numeric_mask_index/v1") != "canonical_numeric_mask_index/v1"
    ):
        raise ValueError("unsupported or mismatched native policy contract")


def _amounts(native: dict[str, Any], name: str) -> tuple[float, float]:
    values = native.get(name)
    if not isinstance(values, list) or len(values) != 2 or any(_number(value) < 0 for value in values):
        raise ValueError(f"invalid native {name}")
    return _number(values[0]), _number(values[1])


def _progress(native: dict[str, Any], manifest: dict[str, Any]) -> tuple[int, int, bool]:
    budget = native.get("iteration_budget")
    progress = native.get("solver_progress")
    if type(budget) is not int or budget < 1 or not isinstance(progress, dict):
        raise ValueError("invalid or incomplete native solver progress")
    _check_progress_state(progress, budget)
    if (
        manifest.get("iteration_budget") != budget
        or manifest.get("solver_progress") != progress
        or manifest.get("seed") != native.get("solver_seed")
    ):
        raise ValueError("invalid or incomplete native solver progress")
    return budget, progress["iterations"], progress["target_reached"]


def _check_progress_state(progress: dict[str, Any], budget: int) -> None:
    if (
        type(progress.get("iterations")) is not int
        or not 0 <= progress["iterations"] <= budget
        or type(progress.get("complete")) is not bool
        or not progress["complete"]
        or type(progress.get("target_reached")) is not bool
    ):
        raise ValueError("invalid or incomplete native solver progress")


def _settings(native: dict[str, Any], manifest: dict[str, Any]) -> _TurnSettings:
    board = native.get("board")
    _board_mask(board)
    if not isinstance(board, str) or manifest.get("board") != board:
        raise ValueError("native board differs from manifest")
    first = _seat(native.get("first_to_act"))
    bet, blind, pot = (_number(native.get(key)) for key in ("bet_size", "big_blind", "pot"))
    if bet <= 0 or blind <= 0 or pot < 0:
        raise ValueError("invalid native bet, blind or pot")
    algorithm, seed = native.get("algorithm"), native.get("solver_seed")
    if algorithm != "dcfr" or type(seed) is not int:
        raise ValueError("unsupported native solver identity")
    budget, iterations, target = _progress(native, manifest)
    return _TurnSettings(
        board,
        first,
        bet,
        blind,
        pot,
        _amounts(native, "invested"),
        _amounts(native, "stacks"),
        algorithm,
        seed,
        budget,
        iterations,
        target,
    )


def _hands(native: dict[str, Any], board: int) -> list[list[tuple[str, int, float]]]:
    ranges = native.get("ranges")
    if not isinstance(ranges, list) or len(ranges) != 2:
        raise ValueError("two native ranges required")
    hands = [_range(value, seat, board) for seat, value in enumerate(ranges)]
    if len(hands[0]) * len(hands[1]) > 4096:
        raise ValueError("native policy exceeds compatible-pair limit")
    return hands


def _combo_decision(
    policy: Any, index: int, hand: tuple[str, int, float], actor: int, facing: bool, actions: tuple[str, ...]
) -> NativeTurnDecision:
    if (
        not isinstance(policy, dict)
        or type(policy.get("combo_index")) is not int
        or policy["combo_index"] != index
        or type(policy.get("present")) is not bool
    ):
        raise ValueError("invalid native combo index or presence")
    probabilities = _probabilities(policy.get("action_probabilities"))
    return NativeTurnDecision(actor, facing, hand[0], hand[2], actions, probabilities if policy["present"] else None)


def _probabilities(values: Any) -> tuple[float, ...]:
    if not isinstance(values, list) or len(values) != 2:
        raise ValueError("invalid native action vector")
    probabilities = tuple(_number(value) for value in values)
    if any(not 0 <= p <= 1 for p in probabilities) or abs(math.fsum(probabilities) - 1) > 1e-8:
        raise ValueError("invalid native action probabilities")
    return probabilities


def _node_decisions(row: Any, hands: list[list[tuple[str, int, float]]], seen: set[int]) -> list[NativeTurnDecision]:
    actor, facing, actions = _node_identity(row, seen)
    policies = row.get("combo_policy_rows")
    if not isinstance(policies, list) or len(policies) != len(hands[actor]):
        raise ValueError("native policy coverage mismatch")
    return [
        _combo_decision(policy, index, hand, actor, facing, actions)
        for index, (policy, hand) in enumerate(zip(policies, hands[actor]))
    ]


def _node_identity(row: Any, seen: set[int]) -> tuple[int, bool, tuple[str, str]]:
    if not isinstance(row, dict):
        raise ValueError("invalid native policy node")  # noqa: TRY004
    actor = _seat(row.get("actor"))
    facing, key = row.get("facing_bet"), row.get("infoset_key")
    if type(facing) is not bool or type(key) is not int or key != actor * 2 + int(facing) or key in seen:
        raise ValueError("invalid or duplicate native infoset")
    seen.add(key)
    actions = ("fold", "call") if facing else ("check", "bet")
    if row.get("ordered_actions") != list(actions):
        raise ValueError("native action order mismatch")
    return actor, facing, actions


def _decisions(
    native: dict[str, Any], manifest: dict[str, Any], hands: list[list[tuple[str, int, float]]]
) -> tuple[NativeTurnDecision, ...]:
    rows = native.get("rows")
    if not isinstance(rows, list) or len(rows) != 4 or manifest.get("policy_rows") != 4:
        raise ValueError("four native policy nodes required")
    seen: set[int] = set()
    return tuple(decision for row in rows for decision in _node_decisions(row, hands, seen))


def inspect_native_turn_policy(
    policy_path: Path,
    manifest_path: Path,
    *,
    trusted_manifest_sha256: str,
    cancelled: Callable[[], bool] | None = None,
) -> NativeTurnInspection:
    """Inspect one manifest-bound v2 export. This does not certify EV, reach or convergence."""

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise InterruptedError("native policy inspection cancelled")

    check_cancelled()
    manifest, manifest_hash = _read_json(manifest_path, MAX_MANIFEST_BYTES)
    if manifest_hash != trusted_manifest_sha256:
        raise ValueError("native manifest digest mismatch")
    native, policy_hash = _read_json(policy_path, MAX_POLICY_BYTES)
    _check_contract(native, manifest, policy_hash)
    settings = _settings(native, manifest)
    hands = _hands(native, _board_mask(settings.board))
    pairs = 0
    for _, a, wa in hands[0]:
        check_cancelled()
        pairs += sum(not (a & b) and wa > 0 and wb > 0 for _, b, wb in hands[1])
    if not pairs:
        raise ValueError("native ranges have no compatible positive-weight pair")
    decisions = _decisions(native, manifest, hands)
    check_cancelled()
    return NativeTurnInspection(
        policy_hash,
        manifest_hash,
        settings.board,
        settings.pot,
        settings.bet,
        settings.blind,
        settings.invested,
        settings.stacks,
        settings.first,
        settings.algorithm,
        settings.seed,
        settings.budget,
        settings.iterations,
        settings.target_reached,
        pairs,
        decisions,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--manifest-sha256", required=True, help="Independently trusted manifest digest")
    args = parser.parse_args()
    try:
        inspection = inspect_native_turn_policy(
            args.policy, args.manifest, trusted_manifest_sha256=args.manifest_sha256
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(
        json.dumps(
            {
                "inspection": asdict(inspection),
                "capabilities": {
                    "display": True,
                    "verified_reach": False,
                    "economic_grading": False,
                    "tree_navigation": False,
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
