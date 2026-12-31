# Strategy read benchmarks

Benchmark reports must be written outside the measured range tree and all
published generations. JSON and CSV reports are replaced atomically, so a
failed write leaves the previous report intact and hard links cannot modify
source files.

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
metrics with fewer samples show `null` percentiles. It verifies the rebuilt store
can serve a representative hand and a strict complete decision after the rebuild
timer stops.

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

Declare a host class when producing reports intended for comparison and keep
the output outside the checkout so the recorded revision stays clean.

```sh
uv run python scripts/benchmark_strategy_reads.py --host-class local-arm64 --output /tmp/before.json
uv run python scripts/compare_strategy_benchmarks.py /tmp/before.json /tmp/after.json
```

Add `--csv-output /tmp/before.csv` to a single-tree run for a spreadsheet-ready
metric summary. Each row includes the revision, host class and corpus fingerprint.
The three-tier command writes both JSON and CSV for each tier. JSON remains the
input to the comparison command because it contains the full environment and
settings. Report paths must be outside the source range tree.

The comparison refuses dirty revisions, missing host or CPU identity, changed
corpus fingerprints, settings, environments or sample counts. It reports
descriptive deltas without asserting a universal regression threshold.
Older reports without the required metadata cannot be compared automatically.

For three bounded sizes, copy deterministic root-first subsets of the same
source tree. These measure different file counts and are not independent
solver runs. The command accepts at most 512 files and 128 MiB of source data.

```sh
uv run python scripts/benchmark_strategy_tiers.py --host-class local-arm64 --output-dir /tmp/strategy-tiers
```

The manual workflow can also enable the three-size run with `size_tiers`.

Both commands enforce the same repetition, iteration and thread limits. The
tier command validates these limits before creating output or copying files.

### Three-size macOS baseline · 30 Dec 2026

The [archived reports](performance/strategy-tiers-2026-12-30/) record clean
revision `290c9baa90acb29034409b9ec3ca7264619731ed` on Apple M5, macOS 27.0.1,
Python 3.12.14 and SQLite 3.53.1. The source was the repository's HU tree.
Temporary corpus paths were replaced with `temporary-copy/<tier>` in the
archived JSON. Content fingerprints and measurements are unchanged.

```sh
uv run python -m scripts.benchmark_strategy_tiers --host-class local-macos-arm64 --output-dir /tmp/preflop-strategy-tiers-20261230 --repetitions 5 --warm-iterations 100 --parallel-iterations 100 --threads 8
```

| Tier | Files | Bytes | Cold build median | Rebuild median | Decision median | Process RSS peak |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Small | 3 | 1,330,967 | 96.78 ms | 98.25 ms | 0.0191 ms | 41,369,600 B |
| Medium | 12 | 5,856,577 | 390.13 ms | 392.33 ms | 0.0191 ms | 42,057,728 B |
| Full | 31 | 15,386,669 | 1,044.96 ms | 1,044.39 ms | 0.0192 ms | 42,319,872 B |

These are nested subsets of one public tree. The full tier is the largest
available in this checkout. RSS is the process high-water mark for each tier,
and the results do not establish production-scale or cross-host thresholds.

The corpus fingerprint hashes sorted range filenames and file contents. Local
runs record the Git HEAD and whether the working tree is dirty when Git is
available. Serial and parallel lock waits are reported separately. Allocation
tracing runs on a separate cold build, outside the wall and CPU timing samples.
The file fallback reports two folder fingerprints, cached action reads, and a
complete decision as separate measurements. The complete decision includes
snapshot verification and may retry if the tree changes.

Temporary tree copies and SQLite databases are removed after each repetition.
Peak disk usage still includes the current tree and its separate allocation
measurement copy. Ensure sufficient space for both before running large trees.

GitHub Actions has a manual `workflow_dispatch` entry for this benchmark. It
does not run on normal pull requests. The JSON result is uploaded as a workflow
artifact for review.

## Historical smoke run

The following measurements predate content fingerprints, separate allocation
tracing, and separate lock samples. They cannot be compared directly with the
current harness.

Five repetitions were run on the currently available 31-file HU tree (15,386,669
bytes; fingerprint `31:9fbd1dac104d296cecc6816f2e9becb1f081270aa16e20add8f0f89ab1360db0`) on
macOS 27 arm64, Python 3.12.14, SQLite 3.53.1, with 8 worker threads and 100
warm/parallel observations per repetition. This is a harness smoke run, not a
dataset-scale certification; only one tree size exists in this checkout.

Exact command: `uv run python scripts/benchmark_strategy_reads.py --tree ranges/HU-100bb-with-limp --repetitions 5 --warm-iterations 100 --parallel-iterations 100 --threads 8 --output /tmp/strategy-benchmark-result.json`.

| Metric | Median | MAD | P95 | P99 | Samples |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cold build | 4,042.06 ms | 107.74 ms | — | — | 5 |
| Cold build CPU | 3,961.65 ms | 64.21 ms | — | — | 5 |
| Warm lookup | 0.0038 ms | 0.0001 ms | 0.0043 ms | 0.0067 ms | 500 |
| Complete decision | 0.0188 ms | 0.0003 ms | 0.0253 ms | 0.0718 ms | 500 |
| 8-thread decision latency | 0.2815 ms | 0.0149 ms | 0.5930 ms | 1.0222 ms | 500 |
| 8-thread throughput | 21,982 decisions/s | 1,195/s | — | — | 5 |
| Invalidation | 0.0958 ms | 0.0019 ms | — | — | 5 |
| Rebuild | 1,146.99 ms | 29.37 ms | — | — | 5 |
| Decision CPU per 100 calls | 2.047 ms | 0.036 ms | — | — | 5 |
| Parallel CPU per 100 calls | 5.546 ms | 0.151 ms | — | — | 5 |
| Lock wait | 0.083 µs | 0.041 µs | 295.542 µs | 598.083 µs | 1,505 |
| Python allocation peak | 36,195 bytes | 183 bytes | — | — | 5 |

The process RSS high-water peak was 32,227,328 bytes, with a 4,849,664-byte
increase over the measured starting high-water mark. This is process-wide
`ru_maxrss`, not live or phase-attributed memory. Prior third-wave timings are
not treated as directly comparable because their timing/sampling methodology
and memory instrumentation differ.

### Published cache benchmark

Measure a privately copied publication separately from the legacy-folder benchmark.

```sh
uv run python -m scripts.benchmark_published_cache --tree ranges/HU-100bb-with-limp --repetitions 5 --lookups 1000 --output /tmp/published-cache.json
```

The report separates cold construction, reopening an existing cache and direct
point lookups. Publication and copying are excluded. The representative hand
must exist in `0.rng`. The report records the corpus fingerprint and environment.
Run on the same host and corpus when assessing changes. Cache verification and
lookup safety checks are included in the measured reader operations. This is
a storage benchmark and does not certify strategy completeness.

For comparisons, declare the same host class in both runs and compare their
reports. The command rejects dirty revisions and mismatched environments,
corpora or settings. Deltas are descriptive percentages of medians.

```sh
uv run python -m scripts.benchmark_published_cache --host-class local-arm64 --output /tmp/before.json
uv run python -m scripts.benchmark_published_cache --host-class local-arm64 --output /tmp/after.json
uv run python -m scripts.benchmark_published_cache --compare /tmp/before.json /tmp/after.json
```

#### macOS measurement of the cache integrity change

The [before](performance/published-cache-2026-12-30/before.json) and
[after](performance/published-cache-2026-12-30/after.json) reports use the same
31-file corpus, Apple M5 host and five repetitions of 1,000 lookups. The
benchmark script from `5560df0` was also run against `9597336`, which adds
published-cache content verification. The measured medians were 1,270 and
1,291 ms for cold builds, 13.1 and 31.6 ms for warm reopens, and 0.0042 and
0.0077 ms for point lookups. These sequential local measurements are descriptive.
They do not establish a cross-platform threshold or full decision latency.

### SQLite source validation on macOS · 31 Dec 2026

The [three-tier reports](../benchmarks/strategy/sqlite-integrity-macos-arm64-20261231/)
and published-cache report were measured on clean revision
`e5ca16e533cf45c7c2601d2cd3d3f223a8235752` from PR #228, which includes #224.
The host was Apple M5, macOS 27.0.1, Python 3.12.14 and SQLite 3.53.1.
Only temporary corpus paths were replaced in the archived tier JSON.
The commands were run from the clean revision.

```sh
PYTHONPATH=. python -m scripts.benchmark_strategy_tiers --host-class local-macos-arm64 --output-dir /tmp/strategy-tiers --repetitions 3 --warm-iterations 100 --parallel-iterations 80 --threads 8
PYTHONPATH=. python -m scripts.benchmark_published_cache --host-class local-arm64 --repetitions 5 --lookups 1000 --output /tmp/published-cache.json
```

The full-tier median complete decision rose from 0.0222 to 0.0384 ms against
the archived three-tier baseline at `6b4881f`. Under eight threads, median
individual decision latency rose from 0.5699 to 1.1004 ms. The amortized time
per decision (inverse throughput) rose from 0.0908 to 0.1481 ms. These measurements include the accumulated
changes since that baseline and cannot isolate the cost of one PR. Cold build
and rebuild medians were 1,213 and 1,172 ms. The full tier contains 31 files.
The published-cache medians were 1,031 ms for cold build, 29.26 ms for warm
reopen and 0.0072 ms for lookup. The comparison with the earlier published-cache
report accepted the host, corpus and settings. These local measurements do
not establish cross-host thresholds or production-scale performance.


### Integrated SQLite name cache on macOS · 31 Dec 2026

The [three-tier reports](../benchmarks/strategy/sqlite-optimized-macos-arm64-20261231/)
measure clean revision `c97026b` after #234, using the same Apple M5,
Python 3.12.14, SQLite 3.53.1 and settings as the #233 reports above.
The JSON corpus paths were sanitized and CSV line endings normalized. The
reports retain measured values. To run the preceding commands against the
recorded revision, create a clean worktree and run them from that directory.

```sh
git worktree add --detach /tmp/preflop-bench-c970 c97026b
cd /tmp/preflop-bench-c970
```

The published-cache series retains the host class `local-arm64` used by its
baseline. The tier series uses `local-macos-arm64`. Both reports identify the
same Apple M5, macOS and software versions. The original published-cache schema does
not record a cache-state field. The archive adds the verified cache state and
equivalent tier host label under `archive_metadata`, preserving the original settings.
Its reader clears the private cache before
each cold build and clears the in-process store before each warm reopen.
The [measurement conditions](../benchmarks/strategy/sqlite-optimized-macos-arm64-20261231/published-cache-conditions.json)
record these details alongside the original report.

The comparison tool accepts all three matching corpora and settings. For the
31-file tier, median complete-decision time was 0.0384 ms before and 0.0882 ms
after, while individual eight-thread latency was 1.1004 and 1.002 ms.
Amortized time per decision was 0.1481 and 0.130 ms. Cold builds were
1,213 and 1,954 ms. Median rebuild time also increased from 1,172 to
2,034 ms. The integrated published-cache report records 1,811 ms
for cold build, 41.8 ms for warm reopen and 0.0083 ms for lookup.

These sequential runs show a serial and build slowdown on this host. The
parallel observations differ. The measurements do not identify the cause or
establish a reproducible end-to-end speedup. Repeat interleaved runs on a quiet host before
setting a performance threshold. The reports also include lock waits,
rebuild times and process-wide peak RSS.

```sh
PYTHONPATH=. python -m scripts.compare_strategy_benchmarks \
  benchmarks/strategy/sqlite-integrity-macos-arm64-20261231/full.json \
  benchmarks/strategy/sqlite-optimized-macos-arm64-20261231/full.json
PYTHONPATH=. python -m scripts.benchmark_published_cache --compare \
  benchmarks/strategy/sqlite-integrity-macos-arm64-20261231/published-cache.json \
  benchmarks/strategy/sqlite-optimized-macos-arm64-20261231/published-cache.json
```

### Interleaved decision measurements on macOS · 31 Dec 2026

The [raw report](../benchmarks/strategy/interleaved-macos-arm64-20261231/decisions.json)
compares `e5ca16e` with `c97026b` using the worker isolation fix in `d745121`.
Each sample uses its own worktree and a private copy of the same 31-file
corpus. The run alternated the order of six pairs on Apple M5, macOS 27.0.1,
Python 3.12.14 and SQLite 3.53.1. Each process warmed up 100 decisions and
measured 2,000. The decision and reader settings matched across samples.

| Metric | Before | After |
| --- | ---: | ---: |
| Median decision latency | 0.040729 ms | 0.036896 ms |
| Median of sample P95 latency | 0.051230 ms | 0.046896 ms |
| CPU per decision | 0.042828 ms | 0.039214 ms |

This interleaved run shows lower median latency for the later revision on
this host and hand. It does not isolate a single change or establish a
production-wide speedup. The earlier sequential results above remain
historical observations.

From the harness checkout, with clean worktrees at the two revisions:

```sh
git worktree add --detach /tmp/preflop-interleaved-before e5ca16e533cf45c7c2601d2cd3d3f223a8235752
git worktree add --detach /tmp/preflop-interleaved-after c97026bb046b62ad04682eb87472d88e056134d7
uv run python -m scripts.benchmark_interleaved_decisions \
  --before /tmp/preflop-interleaved-before --after /tmp/preflop-interleaved-after \
  --tree ranges/HU-100bb-with-limp --pairs 6 --iterations 2000 --warmup 100 \
  --output /tmp/preflop-interleaved-228-234.json
```
