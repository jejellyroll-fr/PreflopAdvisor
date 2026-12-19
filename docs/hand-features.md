# Optional PLO4 hand features

PreflopAdvisor keeps its local `hand_classes` taxonomy available on Python 3.10 and
without native dependencies. On Python 3.11 or newer, install the pinned optional native
binding with `uv sync --extra poker-eval` (or `pip install '.[poker-eval]'`). This builds
`pypoker-eval` 1.3.6 from its source tag and requires a C compiler and CMake. Normal
installations and standalone bundles do not include it.

The adapter checks `hand_features_version() == 1` and the batch callable before use. It
accepts only four concrete rank/suit cards per hand and calls the engine on an empty board.
It exposes paired ranks, trips, broadway count, rank gaps, suit shape, suited groups and
connectivity under the separate `poker-eval-hand-features/v1` taxonomy. It does not derive
suits from an abstract key or replace local hand classes. Missing and incompatible engines
have explicit status values. The native integration smoke test checks the real binding
when installed and is skipped in the normal dependency-free test environment.

The adapter and native smoke test are available from the command line and development
environment. Trainer and Analytics filters, persisted taxonomy versioning, and integration
with the application’s history remain follow-up work for issue #59.
