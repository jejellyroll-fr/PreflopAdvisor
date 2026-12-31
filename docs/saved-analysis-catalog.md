# Saved analysis reports

Open **Simulations → Saved analysis reports** to index a local poker-eval JSONL
file. Indexing is explicit and cancellable. The existing user configuration stores
the index; the report stays at its original location. Rescanning changed content
adds a revision and retains the previous entry. Relocation requires the same
artifact digest.

Identical publications in different folders retain separate location entries.
Relocating one entry preserves the others, including newer generations saved
from the same repository.

Search matches the recorded context IDs, board mask, source and policy hashes,
report digest, location, UTC file modification time and recorded evidence.
The structured filter controls apply multiple exact indexed values together.
Choose **Unknown / unavailable** to find entries lacking a field. Remove a
filter by selecting its field and choosing **Remove selected filter**.
Context component hashes distinguish exact producer-declared identities.
They do not reveal stack amounts, rake values, sizing profiles or range revisions.
Rescan older entries to record the additional component hashes.
Selecting an entry shows its full source and artifact digests, policy hash,
available EV row count and capability limits. Reach reports also show their
declared generations and coverage masses. The generation list displays the
first 16 names when more are present.

The index records only dimensions supplied by the
validated artifact. Stack, rake, pot, sizing profile and solver date remain unknown
when the format does not supply them. File timestamps identify the indexed
file's modification time and flag a possibly changed location. Opening
revalidates the artifact digest.

Before saving an index entry, a bounded, cancellable digest check binds the
location metadata to the validated report. If the file changes during indexing,
the scan is refused and the user can rescan it.

These entries are partial analysis reports. **Inspect** revalidates the artifact
digest and opens a read-only preview of up to 100 rows, showing hand identities,
action frequencies and available conditional EVs with their units. The preview
uses the validated snapshot and labels unavailable EVs explicitly.
Inspection provides diagnostics only;
the index does not infer a full policy, navigation, practice or economic grading
from a single context or a producer capability flag.

Preflop action EV JSONL exports can also be indexed and reopened in the same
catalog. Their game fingerprint is displayed as evidence, and is not treated as
a complete decision identity or a frozen policy hash. The preview shows the
estimated EVs and uncertainty from the validated artifact. Relocation requires
the same file digest. Grading, navigation and practice remain unavailable.

Poker-eval v6 `.ckpt` files can be indexed through **Index file…**. The catalog
checks the payload checksum, records the file SHA-256 and displays the declared
iteration, infoset count and configuration, game and tree hashes. The native
checksum excludes the fixed header. A checksum match does not validate the
header or solver state. Resume compatibility remains unknown until the original
solver checks the matching game and configuration. The catalog never executes
or resumes a checkpoint.

Inspection streams at most 8 GiB and can be cancelled. Other checkpoint
versions are refused. A checkpoint does not expose a navigable policy or
economic grades through the catalog.
