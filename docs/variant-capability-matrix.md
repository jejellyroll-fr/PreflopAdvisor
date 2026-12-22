# Variant and source capability matrix

This matrix records what the current application can identify from each input and what
that evidence allows it to do. A source being importable does not mean its ranges, payout
rules, or EVs are safe to compare with another source.

## Status key

- **Verified**: this repository has a provider or import path and tests for the named
  operation and scope.
- **Partial**: some formats, hands, or streets work, but the operation has not been verified
  for the whole row.
- **Import only**: the source can be read or retained, but this application does not claim
  strategy navigation or grading from it.
- **Diagnostic only**: the reader validates and exposes source metadata, but does not
  provide a strategy provider, hand review, or grade.
- **Unavailable**: there is no supported path in this application.
- **Unverified**: the repository does not establish a safe capability. Treat it as disabled.

## Current matrix

| Variant and card count | Source format | Street | Import | Navigation | Features | Review | EV | Training | Evidence and limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Hold'em high, 2 | Native Monker range folder or `.mkr` | Preflop | Verified | Verified | Verified | Verified when a matching tree is selected | Conditional on provider metadata and the shared scoring policy | Verified for supported catalogue spots | Native axes and hand keys: [MKR tests](../tests/test_mkr_format.py), [hand class tests](../tests/test_trainer.py). |
| PLO high, 4 | Native Monker range folder or `.mkr` | Preflop | Verified | Verified | Verified | Verified when a matching tree is selected | Conditional on provider metadata and the shared scoring policy | Verified for supported catalogue spots | Four card axes and hand keys: [MKR tests](../tests/test_mkr_format.py), [hand class tests](../tests/test_trainer.py). |
| Hold'em high, 2 | CSV strategy tables | Preflop | Verified | Verified | Verified | Verified when the table mapping and tree context are valid | Conditional on CSV EV units and scoring eligibility | Verified for supported catalogue spots | [CSV provider tests](../tests/test_csv_strategy.py) cover indexed tables, action sizing, and EV evidence. |
| PLO high, 4 | CSV strategy tables | Preflop | Verified | Verified | Verified | Verified when the table mapping and tree context are valid | Conditional on CSV EV units and scoring eligibility | Verified for supported catalogue spots | [CSV provider tests](../tests/test_csv_strategy.py) cover PLO keys and imported tables. |
| PLO high, 5 | FPDB v1 hand history; selected converted exports | Preflop | Partial | Partial | Partial | Partial | Unverified until the exact five card tree and EV semantics are validated | Partial | [FPDB v1 fixtures](../tests/test_fpdb_v1_golden.py) and [five card conversion tests](../tests/test_hand_conversion.py) cover selected paths. This does not certify every producer export or strategy tree. |
| PLO8, 4 | FPDB v1 hand history | Preflop | Partial | Unverified | Unverified | Unverified | Unverified | Unverified | [FPDB v1 fixtures](../tests/test_fpdb_v1_golden.py) identify imported hands. Split pot payout and low qualification are not established by that import alone. |
| PLO high, 6 | poker-eval `pe-strategy-analysis-row/v1` JSONL | One decision context | Import only | Unavailable | Diagnostic only | Unavailable | Diagnostic only | Unavailable | The bounded [JSONL inspector](../preflop_advisor/poker_eval_analysis.py) validates a consistent context and hand identity and summarizes only supplied rows. Reach-weighted probabilities require verified exact realization reach; the reader does not establish full-range coverage. Conditional EV remains diagnostic; this is not a StrategyProvider or a grade. [Tests](../tests/test_poker_eval_analysis.py). |
| PLO high, 4 | FPDB v1 known card records | Postflop panels | Unavailable | Unavailable | Unavailable | Unavailable | Unavailable | Unavailable | FPDB issue #1059 adds panels in the producer. This application does not currently import those panels or provide postflop strategy navigation. |
| Any variant | FPDB v2 whole hand | All streets | Unavailable | Unavailable | Unavailable | Unavailable | Unavailable | Unavailable | No whole hand v2 adapter is implemented. Its preflop prefix and all in flags need a separate verified adapter. |
| PLO high, 6 | Native Monker or CSV strategy | Preflop | Unverified | Unverified | Unverified | Unverified | Unverified | Unverified | No matching producer and provider fixture establishes this path. |
| PLO5 high or PLO6 high | Any strategy source | Postflop | Unverified | Unverified | Unverified | Unverified | Unverified | Unverified | No street and variant fixture establishes these paths. |
| Any split pot or low game | Any strategy source | Any street | Unverified | Unverified | Unverified | Unverified | Unverified | Unverified | Importing a variant label is not evidence that payout or low qualification rules are modeled. |

### Rules for interpreting the matrix

1. Select a provider only from the source explicitly declared by the imported tree. Do not
   turn an unknown variant or card count into four card high PLO.
2. Strategy navigation is limited to the streets and card axes tested for that provider.
   A feature library accepting a card count does not establish a usable strategy tree.
3. EV is available only when the provider supplies compatible units, payoff rules, and
   eligible action evidence. A value that can be parsed is not automatically gradeable.
4. Training requires a supported provider path and a decision that maps to a tested spot.
   Imported hand history alone does not make a spot trainable.
5. Keep high only and split pot populations separate. PLO8 and low games remain ungraded
   until low qualification and payout semantics have independent fixtures.
6. Unknown capabilities are disabled. They do not inherit behavior from a similar variant.

## Evidence to add before expanding a row

Each new variant, source, or street needs an independent producer fixture with expected card
count and hand mapping, legal action order, and payoff semantics. Add negative fixtures for
unknown cards, mixed populations, unsupported actions, split pots, and zero coverage. PLO5,
PLO6, Hi/Lo, and whole hand v2 work should remain separate changes so one verified path does
not imply another.

Related backlog: [#59](https://github.com/jejellyroll-fr/PreflopAdvisor/issues/59),
[#60](https://github.com/jejellyroll-fr/PreflopAdvisor/issues/60),
[#63](https://github.com/jejellyroll-fr/PreflopAdvisor/issues/63).
