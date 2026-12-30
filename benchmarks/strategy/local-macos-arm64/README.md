# Local macOS strategy benchmark

These are exploratory measurements on an Apple M5, using the shipped
`ranges/HU-100bb-with-limp` tree. The JSON reports record the measured revision,
environment, corpus fingerprints and settings. The first run completed all three
tiers. A repeat completed small and medium. The full-tier repeat failed during
SQLite rebuild because the host ran out of disk space. No full-tier comparison
is available.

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
