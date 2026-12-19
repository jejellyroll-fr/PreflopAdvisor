# Inspecting poker-eval strategy analysis

PreflopAdvisor can validate and stream a single `pe-strategy-analysis-row/v1`
JSONL context through `preflop_advisor.poker_eval_analysis`. This is a read-only
inspection path. It does not register the artifact as a `StrategyProvider`: one
decision context does not establish neighboring tree topology.

## Produce the JSONL

Use the versioned `pe-solution-report` command from poker-eval. Supply the
matching solution, metadata and context sidecar, then select the complete
decision context to export:

```sh
pe-solution-report --solution frozen.pe_sol --metadata metadata.csv \
  --contexts contexts.csv --analysis-context sha256:<decision-context-hash> \
  --analysis-jsonl analysis-rows.jsonl
```

The producer documentation describes optional verified context artifacts,
exact realization reach, and matching conditional-EV evidence. The reader does
not infer those capabilities from a filename or from numeric values in a row.

## Validate and stream

```python
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl

inspection = inspect_analysis_jsonl("analysis-rows.jsonl")
print(inspection.decision_context_hash, inspection.action_descriptors)
for row in inspection.iter_rows():
    # Display these frequencies only with the row's hand mapping and status.
    print(row.hand_mapping, row.hand_id, [a.probability for a in row.actions])
```

Validation first captures a capped immutable snapshot of at most 64 MiB, then
checks at most 100,000 rows and reads no more than 1 MiB per row at a time. The
iterator reads from that same validated snapshot, so later file changes cannot
swap in bytes that were not checked. It rejects mixed contexts, changed action order, duplicate hand IDs,
non-finite numbers, invalid masks, incomplete action vectors, and unsupported
schema or evidence states.

Abstraction keys stay labeled as abstraction keys and are never counted as
physical combinations. Unit-fallback and caller-declared weights are not
treated as observed reach. Conditional EV values and their declared units, when present with matching
provenance, are preserved for display but remain diagnostic-only. This reader
does not grade, rank, or claim trainer compatibility. Those capabilities require
the complete source identity and navigation guarantees in issue #60.
