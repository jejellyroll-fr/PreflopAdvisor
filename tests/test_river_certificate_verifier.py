import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from preflop_advisor.native_river_certificate import MAX_BYTES, verify_river_certificate

FIXTURES = Path(__file__).parent / "fixtures/poker-eval/native-river-certificate"


@pytest.mark.parametrize("strategy", ["uniform", "mixed"])
def test_verifies_native_policy_and_both_responses(strategy):
    certificate = json.loads((FIXTURES / f"{strategy}.json").read_bytes())
    values = verify_river_certificate(certificate)
    assert values["policy_value_chips"] == pytest.approx(certificate["policy_value"]["chips"][0])
    assert values["br0_chips"] == pytest.approx(certificate["br_value"]["chips"][0])
    assert values["br1_chips"] == pytest.approx(certificate["br_value"]["chips"][1])
    assert values["nashconv_chips"] == pytest.approx(certificate["nashconv"]["chips"])


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        (None, "board", "2c7dThJsKd"),
        (None, "sampled", True),
        (None, "rake", 1),
        (None, "big_blind", True),
        (None, "br_iterations", [0, 1]),
        (None, "unexpected", 1),
        ("input", "weighted", True),
        ("input", "strategy", "uniform"),
        ("combos", "joint_mass", 4),
        ("br_value", "chips", [0, 0]),
        ("nashconv", "bb", float("nan")),
        ("exploitability", "mbb_per_game", 0),
    ],
)
def test_rejects_mutated_certificate(section, key, value):
    certificate = json.loads((FIXTURES / "mixed.json").read_bytes())
    (certificate[section] if section else certificate)[key] = value
    with pytest.raises(ValueError):
        verify_river_certificate(certificate)


@pytest.mark.parametrize(
    "raw",
    [b'{"input":{},"input":{}}', b"x" * (MAX_BYTES + 1), b"[]"],
    ids=["duplicate-keys", "oversize", "array"],
)
def test_cli_rejects_invalid_input(tmp_path, raw):
    path = tmp_path / "certificate.json"
    path.write_bytes(raw)
    result = subprocess.run(
        [sys.executable, "-m", "preflop_advisor.native_river_certificate", str(path)],
        capture_output=True,
        text=True,
        check=False,
        env=os.environ.copy(),
    )
    assert result.returncode != 0
    assert "error:" in result.stderr


def test_cli_reports_limited_scope():
    output = subprocess.check_output(
        [sys.executable, "-m", "preflop_advisor.native_river_certificate", str(FIXTURES / "mixed.json")],
        text=True,
    )
    assert json.loads(output)["scope"] == "two-combo fixed-policy reference"
