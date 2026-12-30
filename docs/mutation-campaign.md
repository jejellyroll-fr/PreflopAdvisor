# Risk-based mutation campaign

The campaign checks two high-risk areas without adding work to ordinary pull-request CI:

- `generation`: whole-decision SQLite reads, whole-decision file fallback, and unstable-file refusal.
- `distribution`: Monker `.rng` parsing, finite/range checks, complete-distribution totals, and scoring refusal.
- `scoring`: economic eligibility, action vectors and producer completion declarations.
- `chronology`: study progress, delayed assessment and pilot presentation chronology.

Run one partition locally:

```bash
bash scripts/run_mutation_partition.sh generation
bash scripts/run_mutation_partition.sh distribution
bash scripts/run_mutation_partition.sh scoring
bash scripts/run_mutation_partition.sh chronology
```

The script requires `uv` and the project's optional `test` dependencies. It runs pinned `mutmut==3.10.0` with spawn isolation. It temporarily writes `setup.cfg`, refuses to overwrite an existing one, and removes its file on exit. Each run creates a fresh state directory and prints its path. To resume an interrupted run on the same inputs and partition, set `MUTATION_RESUME_DIR` to that directory. The script checks the checkout fingerprint before resuming. Inspect the final `mutmut results` output and generated mutant diffs before classifying survivors.

The GitHub workflow runs weekly on Sunday at 04:17 UTC and can also be started
manually through Actions. Select `all` or one partition. Each partition runs
on Linux in a separate matrix job and uploads its report. It does not gate
pull requests or releases. Reports include the revision, input fingerprint,
all mutant statuses, survivor diffs and an unreviewed triage sheet. Reviewers
classify the survivors in the sheet before making any coverage claim.

Classify surviving mutants as a potential user-visible defect, uncovered branch, equivalent mutation, defensive code, or no material business impact. Add a regression test when it expresses an observable invariant; do not add tests solely to kill a mutation. Record killed, survived, no-tests, skipped, timeout, and infrastructure-error counts separately. A mutation percentage alone is not a certification claim.
