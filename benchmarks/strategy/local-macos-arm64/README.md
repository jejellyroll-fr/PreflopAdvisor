# Local macOS strategy benchmark

These are exploratory measurements on an Apple M5, using the shipped
`ranges/HU-100bb-with-limp` tree. The JSON reports record the measured revision,
environment, corpus fingerprints and settings. The first run completed all three
tiers. A repeat completed small and medium. The initial full-tier repeat failed
during SQLite rebuild because the host ran out of disk space. After freeing
temporary benchmark storage, the full-tier repeat completed and is archived in
`repeat/full.json`.

The command was run from a clean checkout of revision `6b4881f`.

```sh
PYTHONPATH=. python scripts/benchmark_strategy_tiers.py \
  --output-dir /tmp/strategy-benchmark \
  --host-class local-macos-arm64 --repetitions 3 \
  --warm-iterations 100 --parallel-iterations 80 --threads 8
```

Use `scripts/compare_strategy_benchmarks.py` on a report and its counterpart in
`repeat/` to verify comparability and inspect deltas. Three cold samples and 80
parallel operations per repetition limit interpretation of tail percentiles.
These same-revision runs provide a reproducibility check. They establish no
cross-host regression threshold.

The full repeat used `scripts/benchmark_strategy_reads.py` at revision
`6b4881f49c380d0efd8bba494413ebc542368b5d` with the same host class, three
repetitions, 100 warm iterations, 80 parallel iterations and eight threads.
The comparator accepted the host, settings and corpus fingerprint. Timing
differences between these runs are exploratory and do not establish a regression.
