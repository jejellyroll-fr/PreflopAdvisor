"""Small synthetic native solution and explicit game for producer replay tests."""

import hashlib
import struct
from pathlib import Path

from preflop_advisor.poker_eval_replay import ReplayInputs


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def make_replay_fixture(root: Path, tool: Path, *, portable: bool = False) -> tuple[ReplayInputs, Path, list[str]]:
    solution = root / "solution.pe_sol"
    solution.write_bytes(
        struct.pack("<8sIIQQ", b"PESOL001", 1, 0, 2, 0)
        + struct.pack("<QIHH", 1, 2, 32768, 32767)
        + struct.pack("<QIHH", 2, 2, 65535, 0)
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
    context_hash = sha(b"replay-test-context")
    hashes = {}
    artifacts = root / "context-artifacts.tsv"
    manifest = ["schema\tpe-strategy-context-artifacts/v1\n", "decision_context_hash\trole\tartifact_path\n"]
    for role in roles:
        artifact = root / (role + ".bin")
        artifact.write_bytes(solution.read_bytes() if role == "frozen_policy" else role.encode())
        hashes[role] = sha(artifact.read_bytes())
        manifest.append(f"{context_hash}\t{role}\t{artifact.name if portable else artifact}\n")
    artifacts.write_text("".join(manifest), encoding="utf-8")
    columns = (
        "decision_context_hash,game_id,variant_id,deck_card_count,street_id,acting_seat,seat_count,"
        "board_card_count,board_mask,legal_action_count," + ",".join(role + "_hash" for role in roles)
    )
    values = [context_hash, "1", "4", "52", "1", "0", "2", "3", "0x7", "2", *hashes.values()]
    contexts = root / "contexts.csv"
    contexts.write_text("schema,pe-strategy-context/v1\n" + columns + "\n" + ",".join(values) + "\n", encoding="utf-8")
    metadata = root / "metadata.csv"
    metadata.write_text(
        "key,street,board,weight,flop,runout,actions,context_id,policy_hash,tree_hash\n"
        + "".join(
            f"{key},flop,AsKd2c,1.0,AsKd2c,,fold|call,{context_hash},{hashes['frozen_policy']},{hashes['game_tree']}\n"
            for key in (1, 2)
        ),
        encoding="utf-8",
    )
    game = root / "reach-game.tsv"
    game.write_text(
        "pe-external-game/v2\nplayers=2\nroot=0\n"
        f"source_sha256={sha(solution.read_bytes())}\ntree_sha256={hashes['game_tree']}\n"
        f"range_provenance_sha256={hashes['range_provenance']}\n"
        f"chance_provenance_sha256={hashes['chance_provenance']}\nhand_card_count=4\nnodes=7\n"
        "node\t0\tchance\t0.25|0.75\t1,2\n"
        f"node\t1\tdecision\t1\t0\t{context_hash}\t{context_hash}\tfold|call\t3,4\t0xf00\n"
        f"node\t2\tdecision\t2\t0\t{context_hash}\t{context_hash}\tfold|call\t5,6\t0xf000\n"
        "node\t3\tterminal\nnode\t4\tterminal\nnode\t5\tterminal\nnode\t6\tterminal\n",
        encoding="utf-8",
    )
    inputs = ReplayInputs(tool, solution, metadata, contexts, artifacts, game)
    output = root / "analysis.jsonl"
    command = [
        str(tool),
        "--solution",
        str(solution),
        "--metadata",
        str(metadata),
        "--contexts",
        str(contexts),
        "--context-artifacts",
        str(artifacts),
        "--reach-game",
        str(game),
        "--analysis-context",
        context_hash,
        "--analysis-jsonl",
        str(output),
    ]
    return inputs, output, command
