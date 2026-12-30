# Saved analysis reports

Open **Simulations → Saved analysis reports** to index a local poker-eval JSONL
file. Indexing is explicit and cancellable. The existing user configuration stores
the index; the report stays at its original location. Rescanning changed content
adds a revision and retains the previous entry. Relocation requires the same
artifact digest.

Search matches the recorded context IDs, board mask, source and policy hashes,
report digest, location, UTC file modification time and recorded evidence.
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
