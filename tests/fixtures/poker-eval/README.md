# poker-eval analysis fixtures

`plo4_profile_native_v1.jsonl` is one concrete PLO4 row emitted by
`pe_plo4_strategy_analysis_on_rows_v1` in poker-eval's
`test_profile_strategy_row_export` test. That producer test checks the policy
probabilities and conditional action values against its independent pairwise
oracle before writing the row.

This is a deterministic native API contract fixture built from a synthetic test
profile, not evidence from a production solve. Its context references and reach
weights are unverified, and its conditional action values are in chips with an
unverified source digest. The test therefore requires diagnostic display only;
it must not enable reach-weighted aggregation or economic grading.
The row's `source_sha256` equals its frozen-policy identity. The hash of the
producer test file is kept separately in the upstream fixture documentation.

The upstream fixture is at
`research/strategy_interop/fixtures/plo4_profile_native_v1.jsonl` in
`jejellyroll-fr/poker-eval`. The copied row is byte-identical.
