# Risk-based mutation campaign

The campaign checks two high-risk areas without adding work to ordinary pull-request CI:

- `generation`: whole-decision SQLite reads, whole-decision file fallback, and unstable-file refusal.
- `distribution`: Monker `.rng` parsing, finite/range checks, complete-distribution totals, and scoring refusal.

Run one partition locally:

```bash
scripts/run_mutation_partition.sh generation
scripts/run_mutation_partition.sh distribution
```

The script requires `uv` and the project's optional `test` dependencies. It runs pinned `mutmut==3.10.0` with spawn isolation because fork-based mutation workers can fail during macOS Objective-C initialization. It temporarily writes `setup.cfg`, refuses to overwrite an existing one, and removes its file on exit. Mutmut keeps generated state under `/tmp/preflopadvisor-mutants-generation` or `/tmp/preflopadvisor-mutants-distribution`, according to the selected partition; inspect the final `mutmut results` output and generated mutant diffs before classifying survivors.

The GitHub workflow is manual (`Actions` → `Risk-based mutation campaign` → `Run workflow`). Select `all` or one partition. Each partition runs on Linux in a separate matrix job and uploads its text report. It does not gate pull requests or releases.

Classify surviving mutants as a potential user-visible defect, uncovered branch, equivalent mutation, defensive code, or no material business impact. Add a regression test when it expresses an observable invariant; do not add tests solely to kill a mutation. Record killed, survived, no-tests, skipped, timeout, and infrastructure-error counts separately. A mutation percentage alone is not a certification claim.
