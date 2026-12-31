"""Read-only validation of poker-eval paired river reach reports."""

from __future__ import annotations

# JSON field type errors are invalid documents.
# ruff: noqa: TRY004
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .reach_report import _cards, _is_finite_number, _number, _read_report_bytes, _same_mass, _validate_ev

SCHEMA = "pe-paired-reach/v1"
WEIGHT = "board chance * conditional decision reach * exact bet probability"


@dataclass(frozen=True)
class PairedReachReport:
    path: Path
    sha256: str
    document: dict[str, Any]
    rows: tuple[dict[str, Any], ...]


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON value {value}")


def _key(value: Any) -> str:
    if not isinstance(value, dict):
        raise ValueError("invalid paired decision key")
    board = _cards(value.get("board"))
    actor, prefix, actions = value.get("actor"), value.get("prefix"), value.get("actions")
    if len(board) != 5 or type(actor) is not int or actor not in (0, 1):
        raise ValueError("invalid paired board or actor")
    if not isinstance(prefix, list) or any(
        not isinstance(p, list)
        or len(p) != 2
        or type(p[0]) is not int
        or p[0] not in (0, 1)
        or not isinstance(p[1], str)
        or not p[1]
        for p in prefix
    ):
        raise ValueError("invalid paired action prefix")
    if not isinstance(actions, list) or not actions or any(not isinstance(a, str) or not a for a in actions):
        raise ValueError("invalid paired actions")
    if len(set(actions)) != len(actions):
        raise ValueError("duplicate paired actions")
    return json.dumps([board, actor, prefix, actions], separators=(",", ":"), ensure_ascii=False)


def _evidence(value: Any, key: dict[str, Any]) -> float | None:
    if value is None:
        return None
    if not isinstance(value, dict) or _key(value.get("key")) != _key(key):
        raise ValueError("paired evidence key mismatch")
    mass = math.prod(_number(value.get(field), field, maximum=1) for field in ("chance", "reach", "bet_probability"))
    frequencies = value.get("frequencies")
    actions = key["actions"]
    if frequencies is not None:
        if not isinstance(frequencies, list) or len(frequencies) != len(actions):
            raise ValueError("invalid paired frequency vector")
        if abs(math.fsum(_number(p, "frequency", maximum=1) for p in frequencies) - 1) > 1e-9:
            raise ValueError("paired frequencies do not sum to one")
    _validate_ev(value.get("ev"), actions)
    lock = value.get("lock")
    reason = value.get("reason")
    if lock not in ("none", "enforced", "excluded") or (lock == "excluded" and not isinstance(reason, str)):
        raise ValueError("invalid paired lock status")
    if lock == "excluded" and not reason:
        raise ValueError("missing paired exclusion reason")
    return mass


def _check_number(actual: Any, expected: float, field: str) -> None:
    if not _is_finite_number(actual) or not _same_mass(float(actual), expected):
        raise ValueError(f"paired {field} does not match rows")


def _check_study(study: Any, evidence: list[tuple[dict[str, Any], float]], keys: set[str]) -> None:
    if not isinstance(study, dict) or any(
        not isinstance(study.get(k), str) or not study[k] for k in ("tree", "generation")
    ):
        raise ValueError("missing paired study identity")
    root = study.get("root_ev")
    if root is not None and (
        not _is_finite_number(root) or not isinstance(study.get("root_ev_source"), str) or not study["root_ev_source"]
    ):
        raise ValueError("root EV requires independent source")
    mass = math.fsum(w for _, w in evidence)
    known = [(row, w) for row, w in evidence if row.get("frequencies") is not None]
    observed = math.fsum(w for _, w in known)
    _check_number(study.get("exposure"), mass, "exposure")
    _check_number(study.get("policy_exposure"), observed, "policy exposure")
    locks = {
        status: math.fsum(w for row, w in evidence if row["lock"] == status)
        for status in ("none", "enforced", "excluded")
    }
    for field, expected in (
        ("attempted_lock_exposure", locks["enforced"] + locks["excluded"]),
        ("enforced_lock_exposure", locks["enforced"]),
        ("excluded_lock_exposure", locks["excluded"]),
    ):
        _check_number(study.get(field), expected, field)
    if not observed:
        if study.get("frequencies") is not None or study.get("conditional_action_ev") is not None:
            raise ValueError("zero paired exposure cannot have a policy aggregate")
    else:
        size = len(known[0][0]["key"]["actions"])
        expected_frequencies = [
            math.fsum(w * row["frequencies"][i] for row, w in known) / observed for i in range(size)
        ]
        _check_vector(study.get("frequencies"), expected_frequencies, "frequencies")
        ev = None
        if all(row.get("ev") is not None for row, w in known if w > 0):
            ev = [math.fsum(w * row["ev"][i] for row, w in known if w > 0) / observed for i in range(size)]
        if ev is None:
            if study.get("conditional_action_ev") is not None:
                raise ValueError("paired EV aggregate lacks evidence")
        else:
            _check_vector(study.get("conditional_action_ev"), ev, "conditional EV")
    excluded = study.get("excluded_locks")
    if not isinstance(excluded, list):
        raise ValueError("missing paired lock exclusions")
    selected_exclusions = {_key(row["key"]): row["reason"] for row, _ in evidence if row["lock"] == "excluded"}
    found: dict[str, str] = {}
    seen: set[str] = set()
    for item in excluded:
        if not isinstance(item, dict):
            raise ValueError("invalid paired lock exclusion")
        key = _key(item.get("key"))
        if key in seen:
            raise ValueError("duplicate paired lock exclusion")
        seen.add(key)
        if key in keys:
            reason = item.get("reason")
            if not isinstance(reason, str):
                raise ValueError("invalid paired lock exclusion reason")
            found[key] = reason
        elif item.get("reason") != "outside_selection" or item.get("lock") not in ("enforced", "excluded"):
            raise ValueError("invalid outside-selection lock")
    if found != selected_exclusions:
        raise ValueError("paired lock exclusions do not match rows")


def _check_vector(actual: Any, expected: list[float], field: str) -> None:
    if not isinstance(actual, list) or len(actual) != len(expected):
        raise ValueError(f"invalid paired {field} aggregate")
    for value, target in zip(actual, expected, strict=True):
        _check_number(value, target, field)


def load_paired_reach(path: str | Path, cancelled: Callable[[], bool] = lambda: False) -> PairedReachReport:
    """Validate both studies independently; no solver enforcement is inferred."""
    resolved = Path(path).resolve()
    raw, digest = _read_report_bytes(resolved, cancelled)
    document = json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_constant)
    if (
        not isinstance(document, dict)
        or document.get("schema") != SCHEMA
        or document.get("certified") is not False
        or document.get("weight_definition") != WEIGHT
    ):
        raise ValueError("unsupported paired reach report")
    if any(not isinstance(document.get(k), str) or not document[k] for k in ("utility", "averaging")):
        raise ValueError("missing paired utility or averaging")
    rows = document.get("rows")
    if not isinstance(rows, list):
        raise ValueError("missing paired rows")
    seen: set[str] = set()
    missing: set[str] = set()
    evidence: dict[str, list[tuple[dict[str, Any], float]]] = {"baseline": [], "scenario": []}
    actions: list[str] | None = None
    missing_policy = False
    for row in rows:
        if cancelled():
            raise InterruptedError()
        if not isinstance(row, dict):
            raise ValueError("invalid paired row")
        key = _key(row.get("key"))
        if key in seen:
            raise ValueError("duplicate paired decision")
        seen.add(key)
        if actions is None:
            actions = row["key"]["actions"]
        if actions != row["key"]["actions"]:
            raise ValueError("conflicting paired action vocabularies")
        if row.get("baseline") is None or row.get("scenario") is None:
            missing.add(key)
        if row.get("baseline") is not None and row.get("scenario") is not None:
            a = (
                _number(row["baseline"].get("chance"), "chance", maximum=1)
                if isinstance(row["baseline"], dict)
                else None
            )
            b = (
                _number(row["scenario"].get("chance"), "chance", maximum=1)
                if isinstance(row["scenario"], dict)
                else None
            )
            if a is None or b is None or abs(a - b) > 1e-12:
                raise ValueError("paired chance weights differ")
        for study, entries in evidence.items():
            value = row.get(study)
            mass = _evidence(value, row["key"])
            if mass is not None and isinstance(value, dict):
                entries.append((value, mass))
                missing_policy |= value.get("frequencies") is None
    declared_missing = document.get("missing_pairs")
    if (
        not isinstance(declared_missing, list)
        or len(declared_missing) != len(missing)
        or {_key(k) for k in declared_missing} != missing
    ):
        raise ValueError("paired missing-pair list does not match rows")
    warnings = (["missing_pairs"] if missing else []) + (["missing_policy"] if missing_policy else [])
    if document.get("warnings") != warnings:
        raise ValueError("paired warnings do not match rows")
    for study, entries in evidence.items():
        if cancelled():
            raise InterruptedError()
        _check_study(document.get(study), entries, seen)
    if document["baseline"]["tree"] != document["scenario"]["tree"]:
        raise ValueError("paired tree identities differ")
    return PairedReachReport(resolved, digest, document, tuple(rows))
