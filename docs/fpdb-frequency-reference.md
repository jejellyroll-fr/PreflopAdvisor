# FPDB frequency references v2

After importing an `opportunities.json` and its matching `manifest.json` in
Analytics, choose **Export frequency references**. The response is local JSON with
schema `preflopadvisor.fpdb-frequency-reference`, version `2`. The source digest
is the verified FPDB manifest's `content_hash`, which identifies the opportunity
document. A row reference is the SHA-256 of canonical JSON
`{"manifest": "sha256:…", "hand": 1, "action": 0}`, prefixed with `sha256:`.
Canonical encoding uses sorted keys, ASCII escaping and compact separators.
The hand ID retains its original JSON type. This matches FPDB's
`observed_from_export` identity calculation. Version 1 used a different identity
and cannot be matched with the FPDB comparison API.
The action index is the original FPDB index and may be zero.

Each row reports compatibility, publication identity, context identity, legal
action probabilities when eligible, the chosen action and any exclusion reason.
Eligible rows also include action descriptors with raise-to amounts in big
blinds and the source game, seats, stack, ante, actor, prefix and rake.
Only exact matches with a complete distribution, unambiguous action sizes,
known matching rake and a pinned publication are frequency eligible.
The serialized decimal probabilities must sum to exactly one for FPDB's
normalized comparison. Vectors that only meet the local floating-point tolerance
are excluded with `frequency_precision_incompatible`; the exporter does not
rescale or invent probabilities.
Legacy sources, unknown rake and approximate matches remain excluded.
The prefix uses the source's action labels. FPDB must independently validate
the public prefix and sizing before joining a response to an observed decision.
EV eligibility is counted separately; the response contains no EV values or
frequency-derived score. Counts refer to submitted decisions, not hands. Each
eligible decision has weight one. An empty eligible set has no frequency rate.

The response omits player names, notes, file paths and cards. Publication handles
are checked before the atomic file replacement; cancellation or an unavailable
manifest leaves the destination untouched.
