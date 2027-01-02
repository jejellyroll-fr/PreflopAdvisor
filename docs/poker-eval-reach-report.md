# Poker-eval reach reports

For independent flop jobs, the **Any flop family** filter groups boards by
rank and suit pattern. Suit names and card order are ignored. For example,
two rainbow ace-king-queen flops share a family, while a two-tone version
belongs to another family. The displayed suit groups are canonical and do not
identify the original suits. Each row retains its own board and generation.
The filter is disabled for shared-prefix reports, where the parent board is
already fixed by the report contract.

Select one positive-exposure row and choose **Use selected as reference** to
compare other rows against that decision. The delta column sorts by the largest
absolute frequency change in percentage points. Selecting a row also shows
signed changes for each action. The reference stays fixed through sorting and
filtering and resets when a report is loaded. Zero-exposure rows have no delta.
**Clear reference** restores comparison against the full report mean. These
display comparisons do not change the exported source rows or certify them.
When a reference is selected, the selection export also includes a
`comparison` object with the original reference row and signed
`action_deltas_pp` for each selected row. The reference may be outside the
selection. Changes are unavailable for zero-exposure rows. The comparison is
descriptive and retains the source report SHA-256.

Analytics and the Explorer's **Inspect runout report** button can open a
`pe-reach-report/v1` JSON report produced by the offline
`research.runout_strategy_reports` command in poker-eval. The saved analysis
catalog also indexes these reports by their file digest and can reopen a
specific revision. Existing JSONL analysis remains supported.
Closing the report viewer returns to the Explorer's existing tree selection.
The report viewer never replaces that tree or enables training from a report.

The reader distinguishes next cards, ordered turn/river runouts and independent
flop jobs. It checks ordered cards, action identities, generation consistency
where required, conditional reach and weighted totals. Independent jobs retain
their individual tree and generation identities. A source change requires
reindexing before reopening a saved report.

Next-card and ordered-runout reports also accept the producer's
`joint_private_deals_uniform_remaining_deck` chance model. It derives public
chance from weighted private deals and the remaining deck. The viewer retains
that model in selections and uses the reported target mass and conditional
reach once each. The model does not certify the underlying policy. Independent
flop jobs cannot claim this shared-prefix chance model.

The synthetic joint-chance fixtures were generated with poker-eval commit
`6fab91d77d10ce24851cacc0efa8d2af98551376`. To regenerate them, run
`tests/fixtures/poker-eval/reach/generate_joint.py` with that checkout on
`PYTHONPATH`.

Loading is limited to 128 MiB. Cancellation is checked between 1 MiB reads,
during row and coverage validation, and while calculating the initial summary.
The JSON decoding step runs as one operation.

The table displays action IDs and frequencies, conditional reach, exposure,
declared sampling status, conditional EVs and the source utility. Missing EVs
are labeled unavailable. Selecting a row shows its full source identity.
Coverage details retain excluded
and censored targets. Filters use the actor, street, line, supplied texture labels
and board characteristics. Board characteristics use clubs-first card indices.
A straight change means the last card adds a distinct rank to a five-rank
window containing at least two other board ranks, including ace-low windows.
Another window can already contain as many ranks. A flush change means the last
card brings its suit to at least three board cards. These are descriptive
board filters and do not establish strategy or equity.

Opening a covered decision verifies the source digest in the background. If the
file has changed, reopen the report to inspect the new revision. Cancelling
verification leaves the current selection in place.

Sort the `Δ vs report (pp)` column to find rows with the largest absolute
action-frequency difference from the report's exposure-weighted mean. This is
descriptive for the supplied rows and is unavailable for zero-exposure rows.

For the Actions and Conditional EVs columns, choose the action in the numeric
sorting selector, then sort the column header. Unavailable EVs sort before
finite values in ascending order. Changing the action preserves the selected
source rows.
Summary, deviation and export queries require valid source row indices.
Negative indices, booleans and non-integer values are rejected.
The summary switches to the selected rows when a selection is made. It weights
frequencies by exposure and reports conditional EV means only over rows with
EVs, alongside the fraction of exposure covered by those EVs. Independent flop
jobs are labeled separately from cards under a shared prefix. These differences
do not establish a causal effect or an economic grade.

Selected rows can be exported locally as `preflop-reach-selection/v1` with
the source digest, original identities and report assumptions. The additive
`selected_summary` contains exposure-weighted frequencies, EV coverage and
conditional EVs for the selected rows only. The aggregate values in
`assumptions` describe the full source report. Empty or zero-exposure
selections have no frequency or EV estimate. The report is
descriptive. It cannot establish a full continuation or enable economic grading
or training without an independently eligible provider. Missing EVs remain
unavailable.
Cancellation is checked while selecting and summarizing rows as well as while
writing the export. A cancelled export leaves the destination unchanged.
Loading and checking a report verify that its file identity remains stable
during the read. On Windows, uncertain change times require a second digest
check with writes and replacement denied. Source changes prevent inspection
or export of the indexed report.

The synthetic golden fixture in `tests/fixtures/poker-eval/reach` was produced
from `research/runout_strategy_reports/example.json` at poker-eval commit
`7d16ba0cb61858de5018208b90f2d757782ec9a0`. Its target weights 1 and 3
produce a 65% bet frequency.

## Upstream verification

The [upstream fixtures](../tests/fixtures/poker-eval/reach-upstream/) retain
unmodified CLI output from poker-eval commit
`01b5f3f7c23837ced2788ced6890c58751e9969f`. Tests compare the 65% weighted
flop result and the ordered turn/river result against independent arithmetic.
Set `POKER_EVAL_SOURCE` to a prepared checkout of that revision to regenerate
and compare the bytes. The examples are synthetic descriptive reports and do
not establish an independently certified strategy provider.
