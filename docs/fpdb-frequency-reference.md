# FPDB frequency references v1

After importing an `opportunities.json` and its matching `manifest.json` in
Analytics, choose **Export frequency references**. The response is local JSON with
schema `preflopadvisor.fpdb-frequency-reference`, version `1`. The source digest
is SHA-256 of the canonical JSON manifest: sorted keys, ASCII escaping, and compact
separators. A row reference uses the same encoding of `{"hand_id": "…",
"action_index": 0}`. Hand IDs are strings, including when the input used numbers.
The action index is the original FPDB index and may be zero.

Each row reports compatibility, publication identity, context identity, legal
action probabilities when eligible, the chosen action and any exclusion reason.
Only exact matches with a complete distribution and a pinned publication are
frequency eligible. Legacy sources and approximate matches remain excluded.
EV eligibility is counted separately; the response contains no EV values or
frequency-derived score. Counts refer to submitted decisions, not hands. Each
eligible decision has weight one. An empty eligible set has no frequency rate.

The response omits player names, notes, file paths and cards. Publication handles
are checked before the atomic file replacement; cancellation or an unavailable
manifest leaves the destination untouched.
