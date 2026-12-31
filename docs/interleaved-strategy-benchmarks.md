# Interleaved strategy decision benchmarks

The benchmark compares warm, complete decisions in two clean Git worktrees
using separate processes. It copies the selected range corpus to a temporary
directory separately for each process and alternates the order of each pair.
The source tree is never opened for SQLite writes. Both worktrees must use
the same reader settings and return the same complete decision. Each read
must use SQLite without a file fallback.

Run from the repository root with the two revisions checked out separately.

```sh
PYTHONPATH=. python -m scripts.benchmark_interleaved_decisions \
  --before /path/to/before-worktree --after /path/to/after-worktree \
  --tree ranges/HU-100bb-with-limp --pairs 4 --iterations 2000 --warmup 50 \
  --output /tmp/strategy-decisions.json
```

The [macOS report](../benchmarks/strategy/sqlite-interleaved-macos-arm64-20261231.json)
compares `e5ca16e` with `c97026b` on Apple M5, Python 3.12.14 and SQLite 3.53.1.
It retains each process measurement. Across four pairs the median CPU cost
was 0.0437 and 0.0393 ms per decision, and the median of process median
latencies was 0.0415 and 0.0377 ms. The median of process p95 latencies was
0.0469 and 0.0414 ms.

Backend and decision checks are included in the timed calls. This measures
one warm decision on one host. It does not measure cold builds,
concurrent throughput or production-scale performance. The separate
[three-tier reports](strategy-read-benchmarks.md) retain those measurements
and their variability. Repeat on a quiet host before setting a threshold.
