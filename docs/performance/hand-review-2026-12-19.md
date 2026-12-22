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

| Decisions | First useful batch, first/later run | Worker total, first/later run | Synchronous reference, first/later run | Matching, first/later run | Peak process RSS |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 61 / 61 ms | 61 / 64 ms | 43 / 43 ms | 19 / 21 ms | 130 MB |
| 1,000 | 62 / 105 ms | 171 / 284 ms | 174 / 173 ms | 122 / 202 ms | 143 MB |
| 10,000 | 232 / 392 ms | 1.46 / 2.14 s | 1.55 / 1.65 s | 1.24 / 1.76 s | 251 MB |

The script recomputes each case synchronously from the same document and candidates, then
asserts equality of the ordered decision identities, statuses, selected simulations, EV
losses, and action mixes. The six cases matched. At 10,000 decisions the worker file-read
and parse stage took 190 ms on the first run and 309 ms later; three-provider catalog setup
took 29 ms and 63 ms. The Qt heartbeat fired 145 and 210 times, showing that the GUI event
loop remained schedulable during matching. Rendering the first 500 rows took 25 ms and 28
ms. Cancellation requested after the first delivered 100-decision batch was acknowledged
in 20 ms. The first 100-decision page is therefore available well before the full analysis
finishes. The later 10,000-decision run was slower on this sample, so use repeated runs on
the same machine before drawing performance conclusions.

Use the same machine and tree when comparing changes. Treat a repeated 2x increase in the
10,000-decision first-result time, first-page rendering time or cancellation latency as a
regression to investigate. The benchmark reports peak process RSS as context; it is a
high-water mark for the whole process, not an allocation measurement for one run. Results
vary with solver files, filesystem cache, machine and Qt build, so this local baseline is not
a cross-platform CI threshold.
