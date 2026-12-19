# Hand review performance baseline

Run the repeatable synthetic benchmark from the repository root:

```bash
uv run --extra test python scripts/benchmark_hand_review.py \
  --tree-folder ranges/HU-100bb-with-limp \
  --tree-folder ranges/HU-100bb-with-limp \
  --tree-folder ranges/HU-100bb-with-limp
```

The recorded run used macOS 27.0.1, Apple arm64, Python 3.12.14, one synthetic 100bb HU
PLO tree registered as three candidates, and 100, 1,000 and 10,000 synthetic decisions.
Hands alternate between two decision nodes and use independently generated legal four-card
holdings. Each file includes one malformed row. The three candidates intentionally point at
the same demo tree so the run measures catalog setup and multi-candidate matching without
requiring private solver exports. The first run and later runs share the OS file cache; each
still constructs fresh providers.

| Decisions | First useful batch, first/later run | Total, first/later run | Matching, first/later run | Peak process RSS |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 70 / 49 ms | 70 / 49 ms | 21 / 13 ms | 127 MB |
| 1,000 | 72 / 66 ms | 191 / 185 ms | 133 / 133 ms | 138 MB |
| 10,000 | 302 / 259 ms | 1.66 / 1.60 s | 1.37 / 1.35 s | 202 MB |

At 10,000 decisions the file read and parse stage took 254 ms on the first run and 211 ms on
the later run; three-provider catalog setup took 34 ms. The Qt heartbeat fired 165 and 159
times, showing that the GUI event loop remained schedulable during matching. Rendering the
first 500 rows took 26 ms. Cancellation requested after the first delivered 100-decision
batch was acknowledged in 15 ms. The first 100-decision page is therefore available well
before the full analysis finishes.

Use the same machine and tree when comparing changes. Treat a repeated 2x increase in the
10,000-decision first-result time, first-page rendering time or cancellation latency as a
regression to investigate. The benchmark reports peak process RSS as context; it is a
high-water mark for the whole process, not an allocation measurement for one run. Results
vary with solver files, filesystem cache, machine and Qt build, so this local baseline is not
a cross-platform CI threshold.
