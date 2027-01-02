"""Regenerate synthetic joint-chance fixtures with poker-eval at 6fab91d7.

Run with the producer checkout on PYTHONPATH. These are descriptive test data.
"""

from dataclasses import replace
from fractions import Fraction
from itertools import permutations
from pathlib import Path

from research.runout_strategy_reports.joint_chance import (
    JointDeal,
    OrderedJointDeal,
    next_card_joint_report,
    ordered_runout_joint_report,
)
from research.runout_strategy_reports.report import Decision, Identity, report_json


def generate():
    board, dead = (0, 1, 2), tuple(range(13, 52))
    pockets = (((3, 4, 5, 6), (7, 8, 9, 10)), ((3, 4, 5, 11), (7, 8, 9, 12)))
    base = Identity(
        "synthetic-tree",
        "synthetic-family",
        "synthetic-generation",
        "plo4",
        (),
        0,
        "turn",
        board,
        ("check", "bet:1pot"),
        "bb",
        "own_reach",
    )
    for ordered in (False, True):
        template = replace(base, street="river" if ordered else "turn")
        targets = list(permutations(range(3, 13), 2)) if ordered else list(range(3, 13))
        deals = []
        for pocket, weight, reach in zip(pockets, (1, 3), (Fraction(1, 2), Fraction(3, 4)), strict=True):
            private = set(pocket[0] + pocket[1])
            legal = [key for key in targets if not private.intersection(key if ordered else (key,))]
            values = dict.fromkeys(legal, reach)
            deals.append(OrderedJointDeal(pocket, weight, values) if ordered else JointDeal(pocket, weight, values))
        rows = [
            (
                key,
                Decision(
                    replace(template, board=board + (key if ordered else (key,))),
                    (0.25, 0.75) if (key[0] if ordered else key) == 11 else (0.8, 0.2),
                    None,
                ),
            )
            for key in targets
        ]
        report = (ordered_runout_joint_report if ordered else next_card_joint_report)(
            board, dead, template, rows, deals
        )
        name = "joint-ordered-v1.json" if ordered else "joint-next-card-v1.json"
        (Path(__file__).parent / name).write_text(report_json(report) + "\n", encoding="utf-8")


if __name__ == "__main__":
    generate()
