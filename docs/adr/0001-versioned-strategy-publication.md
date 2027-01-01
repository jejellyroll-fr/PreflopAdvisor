# ADR 0001: Versioned publication of strategy generations

- Status: Proposed
- Date: 2026-12-22
- Scope: imported strategy artifacts in PreflopAdvisor; no changes to Monker, fpdb-3, or poker-eval

## Context

Fingerprinting a directory before and after a read detects many concurrent edits, but it cannot prove that a solver export is complete. A paused exporter can leave a stable mixture of old and new files. A frequency sum check has the same limit: EVs can be mixed while frequencies remain unchanged. The SQLite transaction in PR #127 guarantees one pinned database generation per decision, but it cannot infer a source export boundary that the source format does not expose.

## Decision

New imports use immutable generation directories under an Advisor-owned repository. A generation contains the copied resource tree and a versioned `generation.json` manifest with a UUID generation ID, non-empty context object plus canonical SHA-256 context ID, provenance object with non-empty `format` and `source` identities, confidence label, and exact file inventory (relative path, integer byte size, lowercase SHA-256). Booleans are rejected where integers are required. The importer copies to a staging directory, compares source inventories before and after the copy, writes and syncs the manifest last, verifies the staged directory, then atomically renames it to its immutable generation ID. It publishes the selected generation by atomically replacing a small `CURRENT` pointer file.

Readers resolve `CURRENT` once at the beginning of a batch/session and retain that generation directory for their lifetime. The resolver validates the manifest and inventory before opening data. Existing readers and direct Monker folders continue to use their current path; there is no silent migration or preference rewrite. A source tree with no source-owned completion marker is labeled `not-established-by-this-manifest`: a successful copy proves artifact integrity, not export completeness or strategy validity.

Rollback means atomically pointing `CURRENT` at a previously verified generation. Old generation directories are retained while readers may still reference them. Initial implementation performs no automatic deletion. A later retention policy may delete only generations outside the active-reader grace period and after confirming they are not current or rollback targets.

In **Saved analyses**, select a published generation and choose **Select as current…**.
The confirmation identifies the repository and generation. Advisor verifies the
indexed manifest and inventory before replacing `CURRENT`. Existing pinned
readers keep their generation. A failed or cancelled verification leaves
`CURRENT` unchanged. The operation is available for canonical repository layouts.

## Alternatives considered

| Approach | Benefits | Costs and limits | Decision |
| --- | --- | --- | --- |
| Explicit import into an immutable generation | Clear ownership boundary; hashes and provenance; makes later analysis reproducible; old readers remain valid | Adds disk copy and import time; cannot prove a legacy export complete without source evidence; needs reader opt-in | Chosen for new imports |
| Versioned SQLite snapshot | Existing query path; a DB transaction naturally pins a read generation | Duplicates the complete DB per publication; DB provenance and source inventory still need a manifest; build can be expensive; does not solve source completeness by itself | Use as a derived cache within an immutable generation, not as the publication contract |
| Staging directory with manifest published last | Simple, cross-platform rename protocol; incomplete staging is never selected | Atomicity depends on same-volume rename; a manifest proves copied bytes, not solver semantics; directory durability after power loss needs platform-specific fsync work | Chosen publication mechanism |
| Direct read of historical Monker exports | No migration, no extra disk copy, preserves existing workflows | No source generation token; a paused or partial overwrite can appear stable; only per-decision best-effort snapshot checks are possible | Preserve as compatibility mode with `observed-stable` confidence and restricted economic scoring |

## Confidence levels

These labels describe evidence, not a single Boolean trust flag:

1. **Export incomplete** — staging is absent, source changed during copy, or declared files are missing. Do not select or score.
2. **Export observed stable** — the legacy source inventory matched at copy start/end. This is observational and does not prove a complete export. Permit diagnostic display only; no economic grading that assumes a complete strategy.
3. **Export structurally valid** — a versioned schema and domain validators confirm required files, action topology, numeric bounds, and distribution rules for the declared format. This still does not establish solver correctness.
4. **Generation published and verified** — immutable copied bytes match the published manifest and context/provenance record. This proves artifact integrity. For legacy Monker inputs it does not elevate source completeness beyond observed stable.
5. **Strategy independently certified** — an independent same-run reference or proof validates strategy meaning, action order, reach, and economic values for a stated scope. Certification is scoped to the artifact and scenario; it is not inferred from a manifest.

The first vertical slice in this PR implements manifest verification and atomic publication only. It emits `artifact-integrity-verified` plus `source_completion: not-established-by-this-manifest`, and must not be used by Advisor scoring until an integration supplies appropriate format checks and confidence gating.

## Operational and compatibility consequences

- Publication copies each source file once and hashes files in bounded 1 MiB chunks. Inventory and verification require additional reads. The file inventory consumes memory proportional to the number of files. Publication latency and peak memory have not been benchmarked across tree sizes.
- The staging directory and final directory must be on the same filesystem for atomic rename. Failure before replacing `CURRENT` leaves the old generation selected. A failed pointer replacement leaves an unselected immutable directory that can be cleaned later.
- A reader opens one generation path and keeps it alive. Cleanup cannot delete active generations until reader leases/reference tracking are implemented; the first slice therefore retains all generations. The opt-in `select_generation` operation verifies a retained generation before replacing CURRENT for rollback.
- Existing CSV/native formats and direct Monker folders are unchanged. Importing to a generation is opt-in. The reader integration, per-batch pinning, action/distribution validation, and UI trust presentation are separate work.
- Windows and network filesystems need CI verification because rename/replace and durability semantics differ. The protocol relies only on same-volume replacement, not POSIX symlink behavior.

## Rejected claims

A stable fingerprint, a checksum, a total frequency of 100%, or a copied manifest is not proof of export completion or mathematical strategy validity. No implementation may silently normalize a malformed distribution or promote a legacy source to independently certified.

## Follow-up

Track reader integration and session/batch pinning separately. Before enabling scored consumption, define format-specific required-action and numeric validation, source-completion evidence, rollback UX, and generation retention with active-reader protection. See issue #128.

## SQLite cache location and invalidation

For a published directory, the derived database lives under the repository's
`cache/<generation ID>/<cache key>/` directory. The key includes the manifest's
SHA-256, SQLite schema version, range reader version and file extension. A separate
SQLite lock in that directory serializes builds across processes and is released
on process exit. Cache files and SQLite journals never belong in the generation.
The builder records the database SHA-256 in a sibling `.sha256` file. Opening a
published cache verifies the digest and uses a read-only immutable SQLite
connection. A missing or mismatched digest triggers a rebuild. A file-version
check around each lookup rejects changes made after opening. Unexpected SQLite
sidecars cause file fallback. This detects accidental cache changes and is not a
signature against an actor able to replace both the database and its digest.
If the cache cannot be created or opened, the reader falls back to the range files.
Legacy folders retain their existing `preflop.db` behavior.

A publication copied outside the repository uses a sibling
`.preflopadvisor-cache/<manifest digest>/<cache key>/` directory. The cache key
also includes the copy's physical path, so separate copies do not rebuild one
another's caches. If the sibling directory is not writable, reads fall back to
the range files.

## Study and batch selection

For a Monker tree whose folder is a publication repository, the provider resolves
and verifies `CURRENT` when it is opened. A Trainer study retains the selected
directory and keys its saved state by generation ID and manifest digest. Moving
`CURRENT` does not change an active study. A missing or changed pinned manifest
stops the study. A resumed study selects the current publication and can only load
state with the same identity. Legacy folders have no publication identity; their
study keys are scoped to the current Trainer session and cannot resume after restart.

The saved analysis catalog can open a selected publication in the read-only
Explorer. It verifies the indexed manifest and inventory and pins that exact
generation even if `CURRENT` moves. The context must declare `game` (PLO4,
PLO, PLO5 or NL), `seat_order` (unique seats in acting order ending in SB, BB),
`stack_bb` and `chips_per_bb`. An optional `ante_bb` is preserved when
declared. Incomplete contexts remain available for manifest inspection.
Explorer uses the configured Monker action mappings and cannot launch training
from this view.

The catalog records a source inventory SHA-256 separately from the manifest
digest and any producer source digest. It hashes UTF-8 JSON arrays of
`[relative path, size, sha256]`, sorted by path, with compact separators and
one newline after each array. Republishing identical file inventories therefore
retains this identity even when the generation changes. The catalog displays
the number of inventory files and declared nodes when available. It leaves
hand coverage unquantified and labels any declared quality target as such.

## Economic scoring and source completion

Legacy folders and publications without a completion declaration expose EVs for
inspection and refuse economic scoring with `source_completion_unverified`.
Source-declared complete publications also require a declared seat order, stack,
ante in big blinds and chips per big blind for economic scoring. An unknown
ante remains unknown, even when the local table defaults to zero. Incomplete economic contexts remain
inspectable and refuse scoring with `source_context_unverified`.
Seat labels must follow preflop acting order within
`UTG, UTG1, UTG2, UTG3, MP, HJ, CO, BTN, SB, BB`. `BU` is accepted as
an alternative to `BTN`, and both labels cannot appear in the same order.
A stable fingerprint and a frequency sum cannot detect an EV-only transition.

An exporter may pass its own completion declaration to `publish_generation`.
The optional `monker-complete-rng/v1` contract contains the following fields.

| Field | Meaning |
| --- | --- |
| `schema` | `monker-complete-rng/v1` |
| `source` | The same producer identity as `provenance.source` |
| `export_id` | Producer-owned identity for one finished export |
| `context_id` | SHA-256 of the canonical JSON context used by the publisher |
| `status` | `complete` |
| `ev_policy` | `required-for-all-actions` |
| `files` | Root range filenames mapped to their producer SHA-256 hashes |
| `nodes` | Line prefixes mapped to their complete ordered action filenames, with the root represented by an empty prefix |

For example, the root node can list `0.rng` and `2.rng`, while the node after
action 0 can list `0.0.rng` and `0.2.rng`. The producer must supply its
expected inventory after finishing the export. Constructing a declaration from
an arbitrary legacy folder does not establish completion.

Publication checks the declaration against the copied inventory and validates
every hand across every declared action. Frequencies must be finite and within
0 and 1, EVs must be finite and present, and sums must fall within the
documented Monker precision tolerance of 0.005. Duplicate hands and missing
actions are rejected. Validation never changes frequencies. Failed publication
leaves the previous `CURRENT` selected. The validated declaration is retained
in the manifest and bound to its context and file hashes.

Complete Monker validation currently supports PLO/PLO4/PLO8 and PLO5.
Every hand must have the card count declared by the game. The manifest records
the validated count. Older manifests without this count remain inspectable,
and must be republished to establish game-aware economic eligibility.
Readers also compare the selected tree's game, seats, stack, EV units and ante
with the publication's declared values when present. A mismatch prevents reads
and reports the conflicting field.

The producer remains responsible for the truth of its completion assertion.
The local manifest is unsigned and assumes a trusted publisher. Structural
validation does not independently certify solver quality or source authenticity.

Published Monker read diagnostics include the producer source, pinned generation,
hero and line, and the failed manifest or action-file invariant. An unavailable
decision remains ineligible for scoring.
