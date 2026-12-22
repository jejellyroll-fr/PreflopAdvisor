# Strategy read benchmarks

Run the offline harness from the repository root:

```sh
uv run python scripts/benchmark_strategy_reads.py --tree ranges/HU-100bb-with-limp --repetitions 5 --warm-iterations 1000 --parallel-iterations 800 --threads 8 --output benchmark.json
```

The harness copies the selected tree into temporary directories before building
or invalidating SQLite, so it never writes to the supplied range tree. It records
the repository revision, OS, Python and SQLite versions, corpus fingerprint,
range file count and bytes, repeated cold builds, warm point lookups, complete
decisions, concurrent decisions, invalidation/rebuild, CPU time, lock wait,
Python allocation peak and process RSS peak. For each metric it prints median
and MAD. P95/P99 are reported only with at least 100 individual observations;
metrics with fewer samples show `null` percentiles.

RSS uses `getrusage` process high-water mark, so the reported increase is a
change in whole-process peak, not live/incremental memory, and cannot be
attributed to an individual phase. This metric is supported on Linux and macOS;
Windows is not supported by the local harness. `tracemalloc` excludes native
SQLite allocations. Corpus size is reported from the exact selected tree; the
repository currently supplies only `ranges/HU-100bb-with-limp`, so absent
dataset sizes are not synthesized or presented as equivalent production data.
For comparisons, use the same tree fingerprint, parameters, host class and
software environment. Do not compare unlike corpora or claim cross-machine
thresholds from one run.

GitHub Actions has a manual `workflow_dispatch` entry for this benchmark. It
does not run on normal pull requests. The JSON result is uploaded as a workflow
artifact for review.

## Captured smoke run

Five repetitions were run on the currently available 31-file HU tree (15,386,669
bytes; fingerprint `31:9fbd1dac104d296cecc6816f2e9becb1f081270aa16e20add8f0f89ab1360db0`) on
macOS 27 arm64, Python 3.12.14, SQLite 3.53.1, with 8 worker threads and 100
warm/parallel observations per repetition. This is a harness smoke run, not a
dataset-scale certification; only one tree size exists in this checkout.

Exact command: `uv run python scripts/benchmark_strategy_reads.py --tree ranges/HU-100bb-with-limp --repetitions 5 --warm-iterations 100 --parallel-iterations 100 --threads 8 --output /tmp/strategy-benchmark-result.json`.

| Metric | Median | MAD | P95 | P99 | Samples |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cold build | 4,108.32 ms | 239.66 ms | — | — | 5 |
| Cold build CPU | 3,923.25 ms | 115.52 ms | — | — | 5 |
| Warm lookup | 0.0039 ms | 0.0001 ms | 0.0049 ms | 0.0094 ms | 500 |
| Complete decision | 0.0189 ms | 0.0005 ms | 0.0242 ms | 0.0628 ms | 500 |
| 8-thread decision latency | 0.2842 ms | 0.0164 ms | 0.5771 ms | 1.2543 ms | 500 |
| 8-thread throughput | 22,279 decisions/s | 380/s | — | — | 5 |
| Invalidation | 0.0936 ms | 0.0020 ms | — | — | 5 |
| Rebuild | 1,071.44 ms | 28.78 ms | — | — | 5 |
| Decision CPU per 100 calls | 2.037 ms | 0.052 ms | — | — | 5 |
| Parallel CPU per 100 calls | 5.612 ms | 0.068 ms | — | — | 5 |
| Lock wait | 0.083 µs | 0.041 µs | 285.667 µs | 553.583 µs | 1,505 |
| Python allocation peak | 35,427 bytes | 512 bytes | — | — | 5 |

The process RSS high-water peak was 31,637,504 bytes, with a 4,325,376-byte
increase over the measured starting high-water mark. This is process-wide
`ru_maxrss`, not live or phase-attributed memory. Prior third-wave timings are
not treated as directly comparable because their timing/sampling methodology
and memory instrumentation differ.
