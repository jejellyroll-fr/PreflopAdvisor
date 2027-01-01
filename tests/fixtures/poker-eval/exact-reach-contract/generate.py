"""Generate a small synthetic PLO4 native-format reach contract with a trusted producer.

Usage: python generate.py /absolute/path/to/pe-solution-report
The binary solution and external game are artificial contract inputs, not a solve.
"""

import hashlib
import struct
import subprocess
import sys
from pathlib import Path


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def generate(root, tool):
    solution = root / "solution.pe_sol"
    solution.write_bytes(
        struct.pack("<8sIIQQ", b"PESOL001", 1, 0, 3, 0)
        + struct.pack("<QIHH", 1, 2, 32768, 32767)
        + struct.pack("<QIHH", 2, 2, 65535, 0)
        + struct.pack("<QIHH", 3, 2, 32768, 32767)
    )
    roles = (
        "canonical_game",
        "game_tree",
        "frozen_policy",
        "ordered_history",
        "seat_state",
        "pot_commitments_stacks",
        "rules",
        "payoff",
        "rake",
        "antes",
        "legal_actions",
        "range_provenance",
        "chance_provenance",
    )
    root_context = digest(b"synthetic PLO4 root context")
    context = digest(b"synthetic PLO4 target context")
    hashes = {}
    manifest = ["schema\tpe-strategy-context-artifacts/v1\n", "decision_context_hash\trole\tartifact_path\n"]
    for role in roles:
        name = f"context-{role}.bin"
        content = solution.read_bytes() if role == "frozen_policy" else role.encode()
        (root / name).write_bytes(content)
        hashes[role] = digest(content)
        for context_id in (root_context, context):
            manifest.append(f"{context_id}\t{role}\t{name}\n")
    (root / "context-artifacts.tsv").write_text("".join(manifest), encoding="utf-8")
    columns = (
        "decision_context_hash,game_id,variant_id,deck_card_count,street_id,"
        "acting_seat,seat_count,board_card_count,board_mask,legal_action_count,"
        "canonical_game_hash,game_tree_hash,frozen_policy_hash,ordered_history_hash,"
        "seat_state_hash,pot_commitments_stacks_hash,rules_hash,payoff_hash,rake_hash,"
        "antes_hash,legal_actions_hash,range_provenance_hash,chance_provenance_hash"
    )
    values = [context, "1", "4", "52", "1", "0", "2", "3", "0x7", "2"]
    values.extend(hashes[role] for role in roles)
    root_values = [root_context, *values[1:]]
    (root / "contexts.csv").write_text(
        "schema,pe-strategy-context/v1\n" + columns + "\n" + ",".join(root_values) + "\n" + ",".join(values) + "\n",
        encoding="utf-8",
    )
    header = "key,street,board,weight,flop,runout,actions,context_id,policy_hash,tree_hash\n"
    suffix = f"flop,2c3c4c,1.0,2c3c4c,,fold|call,{context},{hashes['frozen_policy']},{hashes['game_tree']}\n"
    root_suffix = suffix.replace(context, root_context)
    (root / "metadata.csv").write_text(header + "1," + root_suffix + "2," + suffix + "3," + suffix, encoding="utf-8")
    game = (
        "pe-external-game/v2\nplayers=2\nroot=0\n"
        f"source_sha256={digest(solution.read_bytes())}\ntree_sha256={hashes['game_tree']}\n"
        f"range_provenance_sha256={hashes['range_provenance']}\n"
        f"chance_provenance_sha256={hashes['chance_provenance']}\n"
        "hand_card_count=4\nnodes=9\n"
        f"node\t0\tdecision\t1\t0\t{root_context}\t{root_context}\tfold|call\t1,2\t0xf00\n"
        "node\t1\tterminal\nnode\t2\tchance\t0.25|0.75\t3,4\n"
        f"node\t3\tdecision\t2\t0\t{context}\t{context}\tfold|call\t5,6\t0xf000\n"
        f"node\t4\tdecision\t3\t0\t{context}\t{context}\tfold|call\t7,8\t0xf00000\n"
        "node\t5\tterminal\nnode\t6\tterminal\nnode\t7\tterminal\nnode\t8\tterminal\n"
    )
    (root / "reach-game.tsv").write_text(game, encoding="utf-8")
    subprocess.run(
        [
            str(tool.resolve()),
            "--solution",
            "solution.pe_sol",
            "--metadata",
            "metadata.csv",
            "--contexts",
            "contexts.csv",
            "--context-artifacts",
            "context-artifacts.tsv",
            "--reach-game",
            "reach-game.tsv",
            "--analysis-context",
            context,
            "--analysis-jsonl",
            "analysis.jsonl",
        ],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
    )


if __name__ == "__main__":
    generate(Path(__file__).resolve().parent, Path(sys.argv[1]))
