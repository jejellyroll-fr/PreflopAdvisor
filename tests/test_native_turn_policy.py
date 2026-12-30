"""The pinned upstream native export remains a bounded frequency-only diagnostic."""

import hashlib
import json
from pathlib import Path

import pytest

from preflop_advisor.native_turn_policy import inspect_native_turn_policy

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/native-turn-v2"
MANIFEST_SHA = "1227afda69359d791099085ea7ccb5e8c3e9d86b57d7902f75090263505a5c78"


def test_native_turn_v2_preserves_canonical_combo_mapping():
    result = inspect_native_turn_policy(
        FIXTURE / "policy.json", FIXTURE / "manifest.json", trusted_manifest_sha256=MANIFEST_SHA
    )
    assert result.board == "Ac8s6d4h"
    assert result.export_sha256 == "be067a0660b9b2d1d8ad27fd3570162985ad797b33fb1e05c262e827976a5965"
    assert result.iterations == 5 and not result.target_reached
    assert result.compatible_pairs > 0
    assert len(result.decisions) == 128
    # The upstream v2 manifest records the solver-index 0 to canonical-index 19 regression.
    actor_zero = [row for row in result.decisions if row.actor == 0 and not row.facing_bet]
    assert actor_zero[19].cards_mask == "0x0001000008000600"
    assert all(row.probabilities is not None and abs(sum(row.probabilities) - 1) < 1e-8 for row in result.decisions)


def rewritten(tmp_path, change):
    policy = json.loads((FIXTURE / "policy.json").read_bytes())
    manifest = json.loads((FIXTURE / "manifest.json").read_bytes())
    change(policy)
    data = json.dumps(policy).encode()
    manifest["export_sha256"] = hashlib.sha256(data).hexdigest()
    manifest_data = json.dumps(manifest).encode()
    (tmp_path / "policy.json").write_bytes(data)
    (tmp_path / "manifest.json").write_bytes(manifest_data)
    return inspect_native_turn_policy(
        tmp_path / "policy.json",
        tmp_path / "manifest.json",
        trusted_manifest_sha256=hashlib.sha256(manifest_data).hexdigest(),
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p["ranges"][0]["combos"].reverse(),
        lambda p: p["ranges"][0].update(hash="sha256:wrong"),
        lambda p: p["rows"][0]["ordered_actions"].reverse(),
        lambda p: p["rows"][0]["combo_policy_rows"][0].update(combo_index=1),
        lambda p: p["rows"][0]["combo_policy_rows"][0].update(action_probabilities=[0.1, 0.1]),
        lambda p: p.update(combo_order_contract="unknown"),
    ],
)
def test_native_turn_rejects_mismatched_mappings_and_vectors(tmp_path, change):
    with pytest.raises(ValueError):
        rewritten(tmp_path, change)


def test_missing_native_policy_is_not_a_learned_uniform_strategy(tmp_path):
    result = rewritten(tmp_path, lambda p: p["rows"][0]["combo_policy_rows"][0].update(present=False))
    assert result.decisions[0].probabilities is None


def test_native_manifest_must_match_trusted_digest():
    with pytest.raises(ValueError, match="manifest digest"):
        inspect_native_turn_policy(FIXTURE / "policy.json", FIXTURE / "manifest.json", trusted_manifest_sha256="0" * 64)


def test_native_policy_must_match_manifest_bytes(tmp_path):
    policy = tmp_path / "policy.json"
    policy.write_bytes((FIXTURE / "policy.json").read_bytes() + b"\n")
    with pytest.raises(ValueError, match="mismatched native policy"):
        inspect_native_turn_policy(policy, FIXTURE / "manifest.json", trusted_manifest_sha256=MANIFEST_SHA)
