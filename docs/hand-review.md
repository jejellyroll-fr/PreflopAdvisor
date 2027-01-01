# Hand review payloads

PreflopAdvisor reads FPDB hand reviews as facts about a hand and compares a decision only
when the selected simulation can model those facts. The parser is in
`preflop_advisor/hand_review.py`; the query and compatibility rules are in
`preflop_advisor/simulation_catalog.py`.

## Version 1 contract

The current payload identifier is `fpdb-3/preflop-hand-review`, version `1`:

```json
{
  "schema": "fpdb-3/preflop-hand-review",
  "version": 1,
  "hands": [
    {
      "hand_id": "example-1",
      "hero": "SB",
      "hero_cards": "AsAdAh2h",
      "game": "PLO",
      "table_size": 2,
      "effective_stack_bb": 100,
      "blinds": {"sb_bb": 0.4, "bb_bb": 1.0},
      "seats": ["SB", "BB"],
      "actions": [
        {"index": 0, "seat": "SB", "action": "Raise", "to_bb": 3.0, "pot_before_bb": 1.4},
        {"index": 1, "seat": "BB", "action": "Fold", "amount_bb": 0}
      ],
      "selected_decision": 0
    }
  ]
}
```

Each hand needs a hero, readable hero cards, and at least one action by that hero. Each action
needs a seat and action name. Numeric amounts must be finite and nonnegative. Concrete cards
must be legal and distinct; supported abstraction keys are validated against the declared
variant. If player details are present, their positions must be unique and agree with the
table and action seats.

`selected_decision` is a zero-based index into `actions`, including index `0`; it must point
to a hero action. If an action supplies `index`, it must match its position in that array.
`to_bb` is a total street commitment. `amount_bb` is the amount added. For a raise with only
`amount_bb`, the reader derives the total only when the prior contribution is known. Calls,
short all-ins and pot reconstruction use the same total-versus-added distinction. Producer
values such as `pot_before_bb`, `effective_stack_bb` and `to_call_bb` remain attached to the
decision and are checked against independent reconstruction.

The player list can supply per-seat initial stacks and, when its length is the only table-size
fact, the stated table size. An explicit `table_size` must agree with the list. The effective
stack may come from `effective_stack_bb`, then `stack_bb`, or from a complete equal-stack
player list. Unequal or incomplete seat stacks are never collapsed into a made-up starting
depth.

## Unknowns, limits and batch errors

Missing game, table size, stack depth, blinds, ante, rake and cash/tournament context remain
unknown for compatibility decisions. Display placeholders are not used to make an EV claim.
EV pricing requires a positively matched cash or tournament context; tournament hands also
need a matching payout model (`chip_ev` or `icm`). Unknown rake is not treated as zero. A
manually selected simulation still cannot bridge a variant mismatch. For multiway decisions,
the selected provider must resolve the complete public action prefix; a missing node or
unsupported line receives no score. Unsupported additional posts or dead money and an
unmodeled ante structure are shown as unsupported.

A malformed hand is reported with its hand index while other valid hands in the same `hands`
array remain readable. A document without a hand array is refused. PreflopAdvisor does not
silently convert a whole-hand FPDB v2 document into this preflop schema; v2 needs a separate
adapter that extracts and validates its preflop prefix.

## Legacy v1 path

Early v1 documents omitted `schema`, and some omitted `version`. For backwards compatibility,
the parser reads those as v1 only when they still contain the v1 `hands` array and per-hand
shape. A supplied schema must equal `fpdb-3/preflop-hand-review`; a supplied version must be
the integer `1`. Other versions and schemas are rejected with an explanation. New producers
should always write both identifiers. No unknown field is backfilled as a factual game value.


## Legacy strategy folders in reviewed training

A reviewed Monker folder without a publication manifest is identified from its
range-file contents, location and interpretation. The identity is local and
unverified. It cannot certify solver completion or enable economic grading.
The reader copies the range files into a private snapshot while hashing them.
Reviewed reads use that snapshot, including when a source rewrite preserves file
metadata. The snapshot is released with the reader. A reviewed training queue
refuses to continue when a source change is detected. Review the hands again
or publish a versioned generation.

The copy runs when a legacy source is first selected for review or a new queue
starts. Subsequent checks compare source metadata without rereading every
range. Legacy snapshots cannot establish that the producer completed a
consistent solve. Ordinary standalone access remains available.
