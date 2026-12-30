# Saved analysis reports

Open **Simulations → Saved analysis reports** to index a local poker-eval JSONL
file. Indexing is explicit and cancellable. The existing user configuration stores
the index; the report stays at its original location. Rescanning changed content
adds a revision and retains the previous entry. Relocation requires the same
artifact digest.

Search matches the recorded context IDs, board mask, source and policy hashes,
report digest and location. The index records only dimensions supplied by the
validated artifact. Stack, rake, pot, sizing profile and solver date remain unknown
when the format does not supply them. File timestamps are used only to flag a
possibly changed location; opening revalidates the artifact digest.

These entries are partial analysis reports. **Inspect** revalidates the artifact
digest and opens a read-only preview of up to 100 rows, showing hand identities,
action frequencies and available conditional EVs with their units. The preview
uses the validated snapshot and labels unavailable EVs explicitly.
Inspection provides diagnostics only;
the index does not infer a full policy, navigation, practice or economic grading
from a single context or a producer capability flag.
