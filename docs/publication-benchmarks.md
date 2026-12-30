# Publication benchmarks

Run on Linux or macOS with a bounded local range tree containing at least
13 files including `0.rng`.

```sh
uv run python -m scripts.benchmark_publication --tree ranges/HU-100bb-with-limp --host-class local-arm64 --repetitions 5 --output /tmp/publication.json
```

The harness copies root-first subsets of 3, 12 and all range files into a
temporary directory. It measures publication, publication CPU time, full
verification, pinning, first and cached root-node checks, and rollback to a
previously published generation. Publication includes copying and manifest
verification. Rollback includes verification of the retained generation.
Source files are never modified.

Each tier has two independent worker processes. The observed run uses the
selected files without a completion declaration. The synthetic validated run
uses the same file topology with 128 generated hands per action and an explicit
synthetic completion declaration. It measures the validation path and is not
a claim about the original export's completeness or size.

The report includes corpus fingerprints, revision, environment, medians and
MAD. RSS is the worker's process high-water mark before allocation tracing.
Python allocation peaks are measured on a separate publication and exclude
native allocations. The synthetic worker's RSS also includes fixture creation.
Publication and validation need temporary disk space. The tier generator
limits inputs to 512 files and 128 MiB.
