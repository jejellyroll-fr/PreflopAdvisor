# GitHub Ubuntu benchmark smoke run

The three JSON reports are from [workflow run 52743825113](https://github.com/jejellyroll-fr/PreflopAdvisor/actions/runs/52743825113),
at revision `837ae9d149d32dcf356faffec6779dc778015ba8`. The workflow completed
successfully with `repetitions=1`, `warm_iterations=10` and `size_tiers=true`.
The reports identify the runner environment and the corpus fingerprints.

This is a smoke run. One cold sample cannot establish tail latency or a
regression threshold. Compare only reports accepted by
`scripts/compare_strategy_benchmarks.py` with matching environment, settings and
corpus identity. The macOS reports in `../local-macos-arm64/` are not comparable
to these Linux reports.
