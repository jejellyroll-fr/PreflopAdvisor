# Optional PLO4 hand features

PreflopAdvisor keeps its local `hand_classes` taxonomy available on Python 3.10 and
without native dependencies. On Python 3.11 or newer, the optional adapter in
`preflop_advisor.hand_features` can use the `hand_features_batch` API from the
`poker-eval` 1.3.6 source release. That binding is not currently resolvable as a package
from the configured Python package index, so it is intentionally not an install-time
dependency or a default build requirement.

The adapter checks `hand_features_version() == 1` and the batch callable before use. It
accepts only four concrete rank/suit cards per hand and calls the engine on an empty board.
It exposes paired ranks, trips, broadway count, rank gaps, suit shape, suited groups and
connectivity under the separate `poker-eval-hand-features/v1` taxonomy. It does not derive
suits from an abstract key or replace local hand classes. Missing and incompatible engines
have explicit status values.

The adapter currently supplies a Python boundary only. UI filters, persisted taxonomy
versioning and optional-package smoke builds remain follow-up work for issue #59.
