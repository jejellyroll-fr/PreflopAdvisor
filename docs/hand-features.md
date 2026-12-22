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

The Trainer offers optional PLO4 filters for paired ranks, trips and suit shape. They are
applied only to the concrete holding dealt for that exercise; unavailable engines leave the
native filter disabled while the local hand-class filters remain available.

Analytics can filter by the deterministic example holding attached to each surveyed node,
when that example is a concrete four-card hand and the native engine is available. It does
not estimate a node's full range or conditional reach. Abstract keys never have suits
invented, and the Analytics filter stays disabled when there are no concrete examples.

Answers taken with a native filter store `poker-eval-hand-features/v1` in training history.
Rows without that filter retain no native taxonomy. The adapter caches native results by
taxonomy and concrete cards; clearing the cache also clears engine capability state for
tests or a changed runtime. Wider games, board-dependent features and range-conditional
features are unsupported.
