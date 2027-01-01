"""Read-only validation of poker-eval paired river reach reports."""

from __future__ import annotations

# JSON field type errors are invalid documents.
# ruff: noqa: TRY004
import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .reach_report import (
    MAX_BYTES,
    _cards,
    _is_finite_number,
    _number,
    _read_report_bytes,
    _same_mass,
    _validate_ev,
    _weighted_ev,
)

SCHEMA = "pe-paired-reach/v1"
WEIGHT = "board chance * conditional decision reach * exact bet probability"


@dataclass(frozen=True)
class PairedReachReport:
    path: Path
    sha256: str
    document: dict[str, Any]
    rows: tuple[dict[str, Any], ...]
    selected_path: Path | None = None

    def unchanged(self, cancelled: Callable[[], bool] = lambda: False) -> bool:
        """Check the selected location and bytes without loading the report again."""
        selected = self.selected_path or self.path
        try:
            if selected.resolve(strict=True) != self.path:
                return False
            digest = _report_digest(self.path, cancelled)
            return digest == self.sha256 and selected.resolve(strict=True) == self.path
        except InterruptedError:
            raise
        except OSError:
            return False


def _report_digest(path: Path, cancelled: Callable[[], bool]) -> str | None:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as source:
        while True:
            if cancelled():
                raise InterruptedError()
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BYTES:
                return None
            digest.update(chunk)
    if cancelled():
        raise InterruptedError()
    return digest.hexdigest()


def paired_selection_summary(
    report: PairedReachReport, indices: list[int], cancelled: Callable[[], bool] = lambda: False
) -> dict[str, Any]:
    """Summarize selected decisions using each study's own exposure."""
    rows = []
    seen: set[int] = set()
    for index in indices:
        if cancelled():
            raise InterruptedError()
        if type(index) is not int or not 0 <= index < len(report.rows):
            raise ValueError("Invalid selected row.")
        if index not in seen:
            rows.append(report.rows[index])
            seen.add(index)
    result = {
        "scope": "selected_rows",
        "rows": len(rows),
        "baseline": _selection_study(rows, "baseline", cancelled),
        "scenario": _selection_study(rows, "scenario", cancelled),
    }
    common = report.document.get("common_reference")
    if common is not None:
        result["common_reference"] = _selection_common(rows, common["reference"], cancelled)
    return result


def _common_row(row: dict[str, Any], reference: str) -> tuple[float | None, dict[str, Any] | None]:
    ref = row.get(reference)
    if ref is None:
        return None, None
    weight = ref["chance"] * ref["reach"] * ref["bet_probability"]
    if any(row.get(name) is None or row[name].get("frequencies") is None for name in ("baseline", "scenario")):
        return weight, None
    weights = {key: ref[key] for key in ("chance", "reach", "bet_probability")}
    return weight, {name: row[name] | weights for name in ("baseline", "scenario")}


def _selection_common(rows: list[dict[str, Any]], reference: str, cancelled: Callable[[], bool]) -> dict[str, Any]:
    reference_weights = []
    matched = []
    complete = True
    for row in rows:
        if cancelled():
            raise InterruptedError()
        weight, pair = _common_row(row, reference)
        if weight is None:
            complete = False
        else:
            reference_weights.append(weight)
            if pair is not None:
                matched.append(pair)
            elif weight > 0:
                complete = False
    return {
        "reference": reference,
        "reference_exposure": math.fsum(reference_weights),
        "matched_exposure": math.fsum(
            row["baseline"]["chance"] * row["baseline"]["reach"] * row["baseline"]["bet_probability"] for row in matched
        ),
        "complete": complete,
        "baseline": _selection_study(matched, "baseline", cancelled),
        "scenario": _selection_study(matched, "scenario", cancelled),
    }


def _selection_policy(
    policies: list[tuple[dict[str, Any], float]], mass: float, cancelled: Callable[[], bool]
) -> tuple[list[float] | None, list[float] | None, float]:
    if not mass:
        return None, None, 0.0
    count = len(policies[0][0]["frequencies"])
    frequencies = [
        math.fsum(weight / mass * value["frequencies"][i] for value, weight in policies) for i in range(count)
    ]
    priced = [{"exposure": weight, "ev": value["ev"]} for value, weight in policies if value.get("ev") is not None]
    ev_mass = math.fsum(row["exposure"] for row in priced)
    evs = [_weighted_ev(priced, i, ev_mass, cancelled) for i in range(count)] if ev_mass else None
    return frequencies, evs, ev_mass


def _selection_study(rows: list[dict[str, Any]], study: str, cancelled: Callable[[], bool]) -> dict[str, Any]:
    evidence = []
    for row in rows:
        if cancelled():
            raise InterruptedError()
        value = row.get(study)
        if value is not None:
            weight = value["chance"] * value["reach"] * value["bet_probability"]
            evidence.append((value, weight))
    exposure = math.fsum(weight for _, weight in evidence)
    policies = [(value, weight) for value, weight in evidence if weight > 0 and value.get("frequencies") is not None]
    policy_mass = math.fsum(weight for _, weight in policies)
    frequencies, evs, ev_mass = _selection_policy(policies, policy_mass, cancelled)
    return {
        "exposure": exposure,
        "policy_exposure": policy_mass,
        "ev_exposure": ev_mass,
        "ev_coverage_of_policy": ev_mass / policy_mass if policy_mass else None,
        "frequencies": frequencies,
        "conditional_action_ev": evs,
    }


def paired_policy_deltas(row: dict[str, Any]) -> tuple[float, ...] | None:
    """Return scenario minus baseline probabilities for a validated decision."""
    baseline, scenario = row.get("baseline"), row.get("scenario")
    if baseline is None or scenario is None:
        return None
    left, right = baseline.get("frequencies"), scenario.get("frequencies")
    if left is None or right is None:
        return None
    return tuple(b - a for a, b in zip(left, right, strict=True))


def paired_policy_distance(row: dict[str, Any]) -> float | None:
    """Total variation between the two supplied conditional action policies."""
    deltas = paired_policy_deltas(row)
    return None if deltas is None else min(1.0, math.fsum(abs(delta) for delta in deltas) / 2)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON value {value}")


def _valid_prefix(prefix: Any) -> bool:
    def valid_pair(pair: Any) -> bool:
        return (
            isinstance(pair, list)
            and len(pair) == 2
            and type(pair[0]) is int
            and pair[0] in (0, 1)
            and isinstance(pair[1], str)
            and bool(pair[1])
        )

    return isinstance(prefix, list) and all(valid_pair(pair) for pair in prefix)


def _check_board_actor(value: dict[str, Any]) -> list[int]:
    board = _cards(value.get("board"))
    actor = value.get("actor")
    if len(board) != 5 or type(actor) is not int or actor not in (0, 1):
        raise ValueError("invalid paired board or actor")
    return board


def _check_actions(actions: Any) -> None:
    if not isinstance(actions, list) or not actions:
        raise ValueError("invalid paired actions")
    if any(not isinstance(action, str) or not action for action in actions):
        raise ValueError("invalid paired actions")
    if len(set(actions)) != len(actions):
        raise ValueError("duplicate paired actions")


def _key(value: Any) -> str:
    if not isinstance(value, dict):
        raise ValueError("invalid paired decision key")
    board = _check_board_actor(value)
    prefix, actions = value.get("prefix"), value.get("actions")
    if not _valid_prefix(prefix):
        raise ValueError("invalid paired action prefix")
    _check_actions(actions)
    return json.dumps([board, value["actor"], prefix, actions], separators=(",", ":"), ensure_ascii=False)


def _check_frequencies(frequencies: Any, actions: list[str]) -> None:
    if frequencies is None:
        return
    if not isinstance(frequencies, list) or len(frequencies) != len(actions):
        raise ValueError("invalid paired frequency vector")
    if abs(math.fsum(_number(p, "frequency", maximum=1) for p in frequencies) - 1) > 1e-9:
        raise ValueError("paired frequencies do not sum to one")


def _check_lock(value: dict[str, Any]) -> None:
    lock, reason = value.get("lock"), value.get("reason")
    if lock not in ("none", "enforced", "excluded"):
        raise ValueError("invalid paired lock status")
    if lock == "excluded" and (not isinstance(reason, str) or not reason):
        raise ValueError("missing paired exclusion reason")


def _evidence(value: Any, key: dict[str, Any]) -> float | None:
    if value is None:
        return None
    if not isinstance(value, dict) or _key(value.get("key")) != _key(key):
        raise ValueError("paired evidence key mismatch")
    mass = math.prod(_number(value.get(field), field, maximum=1) for field in ("chance", "reach", "bet_probability"))
    _check_frequencies(value.get("frequencies"), key["actions"])
    _validate_ev(value.get("ev"), key["actions"])
    _check_lock(value)
    return mass


def _check_number(actual: Any, expected: float, field: str) -> None:
    if not _is_finite_number(actual) or not _same_mass(float(actual), expected):
        raise ValueError(f"paired {field} does not match rows")


def _check_study_identity(study: Any) -> None:
    if not isinstance(study, dict) or any(
        not isinstance(study.get(k), str) or not study[k] for k in ("tree", "generation")
    ):
        raise ValueError("missing paired study identity")
    root = study.get("root_ev")
    if root is not None and (
        not _is_finite_number(root) or not isinstance(study.get("root_ev_source"), str) or not study["root_ev_source"]
    ):
        raise ValueError("root EV requires independent source")


def _check_ev_aggregate(study: dict[str, Any], known: list[tuple[dict[str, Any], float]], observed: float) -> None:
    positive = [(row, w) for row, w in known if w > 0]
    if any(row.get("ev") is None for row, _ in positive):
        if study.get("conditional_action_ev") is not None:
            raise ValueError("paired EV aggregate lacks evidence")
        return
    size = len(known[0][0]["key"]["actions"])
    ev = [math.fsum(w * row["ev"][i] for row, w in positive) / observed for i in range(size)]
    _check_vector(study.get("conditional_action_ev"), ev, "conditional EV")


def _check_policy_aggregate(study: dict[str, Any], evidence: list[tuple[dict[str, Any], float]]) -> None:
    known = [(row, w) for row, w in evidence if row.get("frequencies") is not None]
    observed = math.fsum(w for _, w in known)
    _check_number(study.get("policy_exposure"), observed, "policy exposure")
    if not observed:
        if study.get("frequencies") is not None or study.get("conditional_action_ev") is not None:
            raise ValueError("zero paired exposure cannot have a policy aggregate")
        return
    size = len(known[0][0]["key"]["actions"])
    frequencies = [math.fsum(w * row["frequencies"][i] for row, w in known) / observed for i in range(size)]
    _check_vector(study.get("frequencies"), frequencies, "frequencies")
    _check_ev_aggregate(study, known, observed)


def _exclusion_reason(item: Any, keys: set[str]) -> tuple[str, str | None]:
    if not isinstance(item, dict):
        raise ValueError("invalid paired lock exclusion")
    key = _key(item.get("key"))
    if key not in keys:
        if item.get("reason") != "outside_selection" or item.get("lock") not in ("enforced", "excluded"):
            raise ValueError("invalid outside-selection lock")
        return key, None
    reason = item.get("reason")
    if not isinstance(reason, str):
        raise ValueError("invalid paired lock exclusion reason")
    return key, reason


def _check_exclusions(study: dict[str, Any], evidence: list[tuple[dict[str, Any], float]], keys: set[str]) -> None:
    excluded = study.get("excluded_locks")
    if not isinstance(excluded, list):
        raise ValueError("missing paired lock exclusions")
    selected = {_key(row["key"]): row["reason"] for row, _ in evidence if row["lock"] == "excluded"}
    found: dict[str, str] = {}
    seen: set[str] = set()
    for item in excluded:
        key, reason = _exclusion_reason(item, keys)
        if key in seen:
            raise ValueError("duplicate paired lock exclusion")
        seen.add(key)
        if reason is not None:
            found[key] = reason
    if found != selected:
        raise ValueError("paired lock exclusions do not match rows")


def _check_study(study: Any, evidence: list[tuple[dict[str, Any], float]], keys: set[str]) -> None:
    _check_study_identity(study)
    _check_number(study.get("exposure"), math.fsum(w for _, w in evidence), "exposure")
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
    _check_policy_aggregate(study, evidence)
    _check_exclusions(study, evidence, keys)


def _check_vector(actual: Any, expected: list[float], field: str) -> None:
    if not isinstance(actual, list) or len(actual) != len(expected):
        raise ValueError(f"invalid paired {field} aggregate")
    for value, target in zip(actual, expected, strict=True):
        _check_number(value, target, field)


def _check_paired_chance(row: dict[str, Any]) -> None:
    baseline, scenario = row.get("baseline"), row.get("scenario")
    if baseline is None or scenario is None:
        return
    if not isinstance(baseline, dict) or not isinstance(scenario, dict):
        raise ValueError("invalid paired evidence")
    a = _number(baseline.get("chance"), "chance", maximum=1)
    b = _number(scenario.get("chance"), "chance", maximum=1)
    if not math.isclose(a, b, rel_tol=1e-9, abs_tol=0.0):
        raise ValueError("paired chance weights differ")


def _collect_evidence(row: dict[str, Any], evidence: dict[str, list[tuple[dict[str, Any], float]]]) -> bool:
    missing_policy = False
    _check_paired_chance(row)
    for study, entries in evidence.items():
        value = row.get(study)
        mass = _evidence(value, row["key"])
        if mass is not None and isinstance(value, dict):
            entries.append((value, mass))
            missing_policy |= value.get("frequencies") is None
    return missing_policy


def _collect_rows(
    rows: list[Any], cancelled: Callable[[], bool]
) -> tuple[set[str], set[str], bool, dict[str, list[tuple[dict[str, Any], float]]]]:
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
        missing_policy |= _collect_evidence(row, evidence)
    return seen, missing, missing_policy, evidence


def _common_weights(
    rows: list[dict[str, Any]], reference: str, cancelled: Callable[[], bool]
) -> tuple[float, list[tuple[float, dict[str, Any]]], bool]:
    weights = []
    matched = []
    complete = True
    for row in rows:
        if cancelled():
            raise InterruptedError()
        ref = row.get(reference)
        if ref is None:
            complete = False
            continue
        weight = ref["chance"] * ref["reach"] * ref["bet_probability"]
        weights.append(weight)
        known = all(
            row.get(study) is not None and row[study].get("frequencies") is not None
            for study in ("baseline", "scenario")
        )
        if known:
            matched.append((weight, row))
        elif weight > 0:
            complete = False
    return math.fsum(weights), matched, complete


def _common_vector(positive: list[tuple[float, dict[str, Any]]], field: str, mass: float) -> list[float]:
    size = len(positive[0][1]["key"]["actions"])
    return [math.fsum(w * row[field][i] for w, row in positive) / mass for i in range(size)]


def _check_common_evs(study: dict[str, Any], positive: list[tuple[float, dict[str, Any]]], mass: float) -> None:
    if any(row.get("ev") is None for _, row in positive):
        if study.get("conditional_action_ev") is not None:
            raise ValueError("common EV aggregate lacks evidence")
        return
    _check_vector(study.get("conditional_action_ev"), _common_vector(positive, "ev", mass), "common conditional EV")


def _check_common_study(study: Any, name: str, matched: list[tuple[float, dict[str, Any]]], mass: float) -> None:
    if not isinstance(study, dict):
        raise ValueError("invalid common reference study")
    if not mass:
        if study.get("frequencies") is not None or study.get("conditional_action_ev") is not None:
            raise ValueError("zero common exposure cannot have an aggregate")
        return
    positive = [(weight, row[name]) for weight, row in matched if weight > 0]
    _check_vector(study.get("frequencies"), _common_vector(positive, "frequencies", mass), "common frequencies")
    _check_common_evs(study, positive, mass)


def _check_common_reference(
    document: dict[str, Any], rows: list[dict[str, Any]], cancelled: Callable[[], bool]
) -> None:
    common = document.get("common_reference")
    if common is None:
        return
    if not isinstance(common, dict) or common.get("reference") not in ("baseline", "scenario"):
        raise ValueError("invalid common reference")
    if common.get("scope") != "matched policies under reference exposure":
        raise ValueError("invalid common reference scope")
    total, matched, complete = _common_weights(rows, common["reference"], cancelled)
    covered = math.fsum(weight for weight, _ in matched)
    _check_number(common.get("reference_exposure"), total, "reference exposure")
    _check_number(common.get("matched_exposure"), covered, "matched exposure")
    if type(common.get("complete")) is not bool or common["complete"] != complete:
        raise ValueError("common reference completeness does not match rows")
    for name in ("baseline", "scenario"):
        _check_common_study(common.get(name), name, matched, covered)


def _check_header(document: Any) -> None:
    if not isinstance(document, dict):
        raise ValueError("unsupported paired reach report")
    if document.get("schema") != SCHEMA or document.get("certified") is not False:
        raise ValueError("unsupported paired reach report")
    if document.get("weight_definition") != WEIGHT:
        raise ValueError("unsupported paired reach report")
    if any(not isinstance(document.get(k), str) or not document[k] for k in ("utility", "averaging")):
        raise ValueError("missing paired utility or averaging")


def _check_warnings(document: dict[str, Any], missing: set[str], missing_policy: bool) -> None:
    declared_missing = document.get("missing_pairs")
    if not isinstance(declared_missing, list):
        raise ValueError("paired missing-pair list does not match rows")
    if len(declared_missing) != len(missing) or {_key(k) for k in declared_missing} != missing:
        raise ValueError("paired missing-pair list does not match rows")
    warnings = (["missing_pairs"] if missing else []) + (["missing_policy"] if missing_policy else [])
    if document.get("warnings") != warnings:
        raise ValueError("paired warnings do not match rows")


def load_paired_reach(path: str | Path, cancelled: Callable[[], bool] = lambda: False) -> PairedReachReport:
    """Validate both studies independently; no solver enforcement is inferred."""
    selected = Path(path).absolute()
    resolved = selected.resolve(strict=True)
    raw, digest = _read_report_bytes(resolved, cancelled)
    document = json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_constant)
    _check_header(document)
    rows = document.get("rows")
    if not isinstance(rows, list):
        raise ValueError("missing paired rows")
    seen, missing, missing_policy, evidence = _collect_rows(rows, cancelled)
    _check_warnings(document, missing, missing_policy)
    for study, entries in evidence.items():
        if cancelled():
            raise InterruptedError()
        _check_study(document.get(study), entries, seen)
    if document["baseline"]["tree"] != document["scenario"]["tree"]:
        raise ValueError("paired tree identities differ")
    _check_common_reference(document, rows, cancelled)
    if selected.resolve(strict=True) != resolved:
        raise ValueError("Report location changed while loading.")
    return PairedReachReport(resolved, digest, document, tuple(rows), selected)
