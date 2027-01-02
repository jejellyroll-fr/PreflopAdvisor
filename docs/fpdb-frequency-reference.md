# FPDB frequency references v2

After importing an `opportunities.json` and its matching `manifest.json` in
Analytics, choose **Export frequency references**. The response is local JSON with
schema `preflopadvisor.fpdb-frequency-reference`, version `2`. The source digest
is the verified FPDB manifest's `content_hash`, which identifies the opportunity
document. A row reference is the SHA-256 of canonical JSON
`{"manifest": "sha256:…", "hand": 1, "action": 0}`, prefixed with `sha256:`.
Canonical encoding uses sorted keys, ASCII escaping and compact separators.
The hand ID retains its original JSON type. This matches FPDB's
`observed_from_export` identity calculation. Version 1 used a different identity
and cannot be matched with the FPDB comparison API.
The action index is the original FPDB index and may be zero.

Each row reports compatibility, publication identity, context identity, legal
action probabilities when eligible, the chosen action and any exclusion reason.
Eligible rows also include action descriptors with raise-to amounts in big
blinds and the source game, seats, stack, ante, actor, prefix and rake.
Only exact matches with a complete distribution, unambiguous action sizes,
known matching rake and a pinned, source-declared complete publication are
frequency eligible. The publication must declare its seat order, stack and
chips per big blind. An observed publication or incomplete context remains
excluded even when its visible frequencies sum to one.
The publication context must also declare the rake used by the solve, for
example `"rake": {"percent": 5.0, "cap": 3.0, "cap_unit": "bb"}`.
The optional `profile` is a label. The declared percentage, cap and unit
must agree with both the catalog and the observed hand. Missing, invalid or
different values exclude the row with `rake_unverified`. A catalog profile
alone cannot establish the rake used to produce a publication.
The provider's game, acting seat order, stack, ante and chips per big blind
must also agree with the publication context. A disagreement excludes the
row with `publication_context_mismatch`.
The serialized decimal probabilities must sum to exactly one for FPDB's
normalized comparison. Vectors that only meet the local floating-point tolerance
are excluded with `frequency_precision_incompatible`; the exporter does not
rescale or invent probabilities.
Legacy sources, unknown rake and approximate matches remain excluded.
The prefix uses the source's action labels. FPDB must independently validate
the public prefix and sizing before joining a response to an observed decision.
EV eligibility is counted separately; the response contains no EV values or
frequency-derived score. Counts refer to submitted decisions, not hands. Each
eligible decision has weight one. An empty eligible set has no frequency rate.
On import, the number of distinct exported hands cannot exceed the declared
eligible hands. Eligible decisions omitted by the selected spots must reconcile
with the `spot_not_matched` exclusion count. Hands with no selected spot may
remain in the eligible-hand count.

The response omits player names, notes, file paths and cards. Publication handles
are checked before the atomic file replacement; cancellation or an unavailable
manifest leaves the destination untouched.
The export also refuses the imported `opportunities.json` and `manifest.json`
as destinations, including filesystem aliases of either input.

## Cross-reader verification

The positive integration probe extends the synthetic FPDB fixture with declared
cash context and rake and uses a synthetic pinned strategy. It checks two exact
references with raise probabilities 0.2 and 0.8, one unmatched decision, reordered
responses, and stale or incomplete references. The FPDB comparator reports an
expected count of 1 and coverage of 2/3. The matched observed rate is 100%,
the expected rate is 50%, and the difference is 50 percentage points. The probe
also checks incompatible contexts, duplicate replies and the absence of a
delta when no replies match. The bridge in
`tests/fpdb_reference_probe.py` is test-only and handles these fixture rules.
It does not establish a production FPDB wire adapter or certify a real solve.

The probe passed against FPDB commit
`96ee3f3271b216d457d62da221d9e9c114fe9e92`, the merge of FPDB PR #2040,
on macOS arm64 with Python 3.12. Both positive and excluded cases passed
in the two test files below. The checkout uses the upstream reader and
comparator; the fixture-specific bridge remains test-only.

The [three-spot probe](../tests/test_fpdb_three_spot_reference.py) also checks
BU unopened, BU facing a CO limp, and BB facing a BU open together. It validates
the source context, exact action descriptors, row identities and generation
through the FPDB comparator. With synthetic raise probabilities of 0.2, 0.8 and
0.6, all three decisions match and the expected raise count is 1.6. This probe
passed against FPDB `7032d6b3c6d5f9ad39f4aa67fe188b53b0ce4f05` on macOS arm64.
Its rules and strategy are synthetic. Production adapter wiring and real
strategy certification remain separate work.

The [synthetic pilot replay](../tests/test_fpdb_pilot_replay.py) extends the
three-spot fixture with explicitly synthetic EVs. It checks each decision's
match and pricing counts, exact replay, resampling of a different holding,
and persisted history scoped by source decision and publication. It also checks
that later actions leave the earlier result unchanged and that a changed or
missing publication is refused. The provider and EVs are test doubles.
These checks do not certify a real solve or establish human learning outcomes.

To run against a prepared FPDB checkout with its dependencies installed
in a separate Python environment, set `FPDB_SOURCE` to the checkout and
`FPDB_PYTHON` to that environment's Python executable.

```sh
FPDB_SOURCE=/path/to/fpdb FPDB_PYTHON=/path/to/fpdb-venv/bin/python \
  uv run pytest --no-cov tests/test_fpdb_positive_reference.py tests/test_fpdb_reference_golden.py \
  tests/test_fpdb_three_spot_reference.py
```

To compare a second FPDB checkout in the same run, also set
`FPDB_COMPAT_SOURCE` and, if needed, `FPDB_COMPAT_PYTHON` to its Python
executable. The three cross-reader probes run against each checkout separately.
The compatibility interpreter defaults to the Advisor test interpreter.
The probes check the synthetic reference contract, not live strategy quality.
FPDB commit `c8c2bb9ea820c06b95b5f3eb8a4385f3a3a9b435` passed these
checks alongside the earlier `9e8738c4` checkout.

Frequency reference export rechecks the exact bytes of both imported FPDB
files before and after writing the temporary response. If either file changed
or disappeared, the export is refused and the existing destination is kept.
Reimport the opportunity export to use the new source.
