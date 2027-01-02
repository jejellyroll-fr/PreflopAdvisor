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

summary = inspection.weighted_summary()  # weighted fields require local replay evidence
print(summary.row_mean_action_probabilities)  # equally averages rows in this artifact
if summary.weighted_action_probabilities is not None:
    print(summary.weighted_action_probabilities, summary.weighted_ev_coverage)
```

In **Saved analyses → Inspect**, use **Next page** and **Previous page** to
inspect all rows in bounded pages. Pages read the same validated snapshot even
if the original file changes after opening. Page loads can be cancelled.
Reopen the report to inspect a newer revision. The viewer remains read-only.
Select a row to inspect its hand mapping, reach status, action probabilities,
conditional EV units and reported standard errors. Producer-declared reach
still requires local replay before weighted aggregation can be used.

Validation copies and hashes at most 64 MiB into a private temporary file in
1 MiB chunks, then checks at most 100,000 rows with a 1 MiB line limit. The
iterator reads from that same validated snapshot, so later file changes cannot
swap in bytes that were not checked. It rejects mixed contexts, changed action order, duplicate hand IDs,
non-finite numbers, invalid masks, incomplete action vectors, numerically duplicate sized actions, and unsupported
schema or evidence states. Rows must share the context artifact manifest and
weight provenance digests. Supplied conditional EVs must also share their
provenance digest, binding status, source-digest verification status and units.
Rows without EV remain valid. The catalogue and Analytics show the producer's
declared verification status and provenance digest. This declaration alone
does not establish local verification or enable grading. The temporary file is released with the inspection.
Duplicate hand IDs are checked using a private temporary SQLite index with a bounded page cache. The index is removed after validation, including on cancellation or failure. The validated byte snapshot remains available for streaming.

Action probabilities must sum to one within the native `1e-6` tolerance used by
`valid_analysis_row` in poker-eval at `6fab91d7`. The reader preserves the supplied
values and rejects sums outside that tolerance.

### Replaying exact-reach evidence

For weighted aggregation, explicitly select a trusted local
`pe-solution-report` executable and the original input artifacts. The replay
must produce byte-identical JSONL after both files pass the normal importer.

```sh
uv run python -m preflop_advisor.poker_eval_replay analysis-rows.jsonl \
  --tool /trusted/bin/pe-solution-report --solution frozen.pe_sol \
  --metadata metadata.csv --contexts contexts.csv \
  --context-artifacts context-artifacts.tsv --reach-game reach-game.tsv
```

Supply `--ev-evidence` and `--ev-source` when those inputs were used in the
original export. The result records the analysis, source, context and executable
identities. It also records SHA-256 digests of the supplied solution, metadata,
contexts, context-artifact manifest, reach game and any supplied EV inputs.
These files and the executable are hashed before and after replay. A changed
digest rejects the result. Referenced files inside a manifest remain subject
to the producer's validation. Hashing supports cancellation.
The command runs the selected executable directly with a timeout
of 60 seconds by default. Only select a binary you trust. A mismatch or failed
replay exits unsuccessfully. This establishes reproducibility with that tool
and the supplied game and context artifacts. It does not independently certify
their poker semantics, the solver algorithm, EV quality or tree navigation.
In Analytics, use **Verify exact reach with local producer…** and select a
directory containing `solution.pe_sol`, `metadata.csv`, `contexts.csv`,
`context-artifacts.tsv` and `reach-game.tsv`, followed by the trusted executable.
The optional files `ev-evidence.tsv` and `ev-source.bin` are used when present.
Relative artifact paths inside the context manifest resolve from the
manifest's directory during replay. Absolute paths remain supported.
The solution, metadata, contexts, manifests and optional EV inputs are copied
to a private temporary directory while their hashes are computed. Allow enough
temporary disk space for these files. The producer verifies referenced context
artifacts against the copied context hashes. Temporary copies are removed after
replay, including on failure or cancellation.
Input copies and identity hashes reject files that change during the read.
On Windows, uncertain change times require a digest check while writes and
replacement are denied.
Replaying runs in a cancellable background job. A changed input or mismatched replay cannot
unlock weighted results.

Programmatic callers can pass the result of `verify_analysis_replay(path, inputs)`
to `inspection.weighted_summary(replay=proof)`. The proof must match the exact
validated analysis, source and context. Without it, the summary returns only
unweighted row means. The CLI result is descriptive and is not accepted as a
proof file by the application.

Abstraction keys stay labeled as abstraction keys and are never counted as
physical combinations. Unit-fallback and caller-declared weights are not
treated as observed reach. Conditional EV values and their declared units, when
present with matching provenance, are preserved for display but remain
diagnostic-only. When a row contains the versioned
`pe-strategy-analysis-eligibility/v1` object, the inspector validates and
preserves its display, weighted-aggregation, economic-grading and full-tree
navigation decisions and refusal reasons. Mixed eligibility across rows is
rejected. The UI refuses to display a context the producer marked ineligible,
and the consumer never enables economic grading or adjacent-tree navigation
from the producer declaration alone. A false weighted-aggregation capability
blocks a weighted summary even if row-level reach fields otherwise look usable.
Rows without the eligibility object remain importable as legacy diagnostic
rows.

Exact joint reach is a probability under the supplied game. The reader rejects
rows whose combined reach in one context exceeds one, allowing a tolerance of
1e-9 for numerical rounding. This bound alone does not verify how reach was
computed or certify the source strategy.

`weighted_summary()` reports the unweighted row mean separately from a weighted
aggregate. It computes the latter only when every row has producer-declared exact realization
reach and local replay evidence matches the inspected artifact. It returns the source, weight kind, zero/positive reach row counts, weighted
action probabilities, and the share of supplied reach mass with a complete conditional
EV vector. Conditional action EV means remain diagnostic-only. Its `coverage_scope` is
always `supplied_rows_only`: the reader does not establish that an artifact contains the
whole range or a population. Abstract rows remain abstract keys; their weights are not
converted into physical-combination counts. When verified reach is absent or
the producer marks weighted aggregation unsupported, the weighted fields are
`None` and the unweighted row mean remains explicitly separate. Zero total reach
mass is reported without division by zero.

## Independent synthetic PLO4 pilot

The byte-identical public native fixture in
`tests/fixtures/poker-eval/plo4_profile_native_v1.jsonl` is checked against
an independent Python Omaha enumeration. The test game, opponent weights,
continuation policies and chip accounting come from the upstream
`test_profile_strategy_row_export` fixture. The upstream test source SHA-256
is `af0d0ef871319f21c86a5a4f9035fe0969ae1d88fca5a85d9c9af3d56b5d5d8f`.
The local calculation gives check 1.8125 chips and bet 6.25 chips for the
specific exported hand. The Analytics view shows the scoped comparison.

The fixture's source references and reach remain unverified. Its numeric
agreement establishes display evidence for this synthetic row only. It does
not enable weighted aggregation, economic grading or navigation. A changed
artifact, a frequency-only row or an abstraction key receives no pilot
evidence. Production certification still requires independently verified
context, units, action ordering, reach and EV provenance.

The saved-analysis catalogue retains this scoped display comparison and its
oracle digest for the byte-identical fixture. It lists the independent
limitations for weighted summaries, grading and navigation separately.
Other artifacts receive no independent pilot evidence.

## Bounded native turn policy inspection

The separate read-only inspector supports the poker-eval
`pe-plo4-turn-average-policy-rows/v1` export paired with its v2 demo manifest.
It checks the policy hash, range hashes, canonical mask ordering, action vectors,
board blockers and the fixed-bet context. The manifest digest must be obtained
from a trusted source independently of the files being inspected.

```sh
uv run python -m preflop_advisor.native_turn_policy policy.json manifest.json --manifest-sha256 TRUSTED_SHA256
```

The [pinned upstream native sample](https://github.com/jejellyroll-fr/poker-eval/tree/86de7b2fd6e9bbd3ce34fd7f6411846483b41f33/research/strategy_generalization/results)
and its manifest are retained under `tests/fixtures/poker-eval/native-turn-v2`.
The manifest binds the corrected index permutation. The sample has five
iterations and `target_reached: false`. Missing solver rows are reported with
no probabilities, even when the producer wrote a fallback distribution.

This inspector exposes frequency diagnostics only. Range weights are not
verified realization reach. The export supplies no conditional action EV,
independent convergence certificate or multi-street policy. It cannot enable
economic grading, weighted reach aggregation or tree navigation. Its format
remains separate from the `pe-strategy-analysis-row/v1` importer.

The Simulations saved-analysis catalog can index this pair with **Index native
turn…**. Select the policy and manifest and enter the manifest SHA-256 obtained
from an independently trusted source. The catalog retains both file locations
and rechecks the digest when opening the diagnostic preview. Relocation
requires the same policy and manifest identity. A missing or changed manifest
is shown in the location status. The preview is read-only and shows at most
100 rows. The reported target status is producer evidence and does not unlock
practice, economic grading or tree navigation.

## Preflop action EV diagnostics

Analytics → Inspect poker-eval analysis also accepts the
`pe-preflop-action-ev/v1` JSONL output from `pe-preflop-solve --ev-output`.
The reader validates the manifest, decision vectors and final row count while
streaming at most 64 MiB, 100,000 rows and 1 MiB per line. The UI pages through
validated decisions in groups of 100 and shows action probabilities, estimated
values in big blinds, standard errors and sample counts. Pages read from a
temporary snapshot, so replacing the source file does not change the displayed
decisions. The artifact SHA-256 identifies the inspected bytes.

The producer declares incomplete context identity and no trainer compatibility.
These estimates cannot enable grading, reach aggregation or tree navigation.
The game fingerprint does not establish a complete decision context. A real
upstream Hold’em export and its generation details are recorded under
`tests/fixtures/poker-eval/preflop-ev-v1/`. It does not certify native PLO4 EV.

The [native PLO4 preflop sample](../tests/fixtures/poker-eval/preflop-plo4-ev-v1/README.md)
also comes from the solver. Its holdings, action labels, probability totals and
fold values are checked independently. All-in and call estimates are compared
with independent sampled and exact fixed-holding Omaha showdown equity. The
exact enumeration is reproducible using the command in the linked fixture
README. The sample has no verified decision identity or reach and cannot
enable grading or navigation.

For the byte-identical PLO4 sample, the diagnostic viewer and saved catalog
also expose the fixed-holding comparison. The viewer shows the independent
reference, producer estimate and comparison tolerance for each non-fold
action. The reference uses the exact showdown counts documented in the
fixture README and the sample's 50/50 response policy. The tolerance includes
the producer's 4,096-board equity estimate and reported continuation error.
Other report bytes receive no pilot evidence. This comparison does not
establish complete context, verified reach, convergence or grading eligibility.

The diagnostic action table also shows the fixed-holding reference beside each
action, including the posted-blind fold value. The comparison label states the
hero's exact showdown equity and the assumed half-fold, half-call shove response.
