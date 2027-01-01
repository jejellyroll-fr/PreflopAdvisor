# Paired river reach reports

Open **Analytics → Inspect paired runouts…** and choose a `pe-paired-reach/v1` JSON report. The table can be filtered by actor, text and derived board changes, sorted and used to inspect individual decisions. Select one row and choose **Focus board family** to compare river cards sharing the same turn board, action prefix, actor and response vocabulary. **Back to previous view** restores the earlier filters and row selection. Independent turn boards stay separate. The paired format does not supply declared texture labels. Selecting a row shows action frequencies, conditional EVs and separate chance, reach, bet probability and lock evidence for both studies. Use **Show source JSON** for the original row. Sampling status is unavailable in this schema. Select rows to export their evidence as `preflop-paired-reach-selection/v1`. The export includes the source SHA-256 and the full report assumptions and summaries. Those summaries describe all supplied rows, even when only a subset is exported.

Each study uses its own board chance × conditional decision reach × exact bet probability. The inspector checks row identities, weighted aggregates, missing pairs, policy coverage and reported lock exposure. Conditional action EVs and independently sourced root EVs are displayed separately when available. Missing evidence remains unavailable. Reported lock status and EVs are descriptive and carry no solver certification or grading eligibility.



The **Policy TV** column compares the two supplied conditional action distributions using total variation, half the sum of absolute probability differences. Sort by this column or filter by a minimum distance. The decision detail shows scenario minus baseline for each action in percentage points. Missing vectors make the comparison unavailable. The distance is unweighted and does not measure EV loss or account for differences in study exposure.

## Saved analyses

Index a paired JSON report from **Saved analyses** to keep its source digest, decision contexts, study identities, exposures and warnings in the local catalog. Filter by study, generation, tree or board to find matching evidence. Combined context filters must match the same study and decision. A missing study row does not establish coverage for that board. Inspect opens the paired viewer after verifying that the file still matches the indexed digest. If it changed, rescan to index the new revision. Earlier revisions remain listed. Relocation requires the same artifact bytes. Catalog entries remain descriptive and cannot enable economic grading or tree navigation.

## Fixture provenance

The synthetic fixtures under `tests/fixtures/poker-eval/paired-reach-upstream/` were rendered by the upstream `research.runout_strategy_reports.paired` CLI in [poker-eval commit 100c0ce](https://github.com/jejellyroll-fr/poker-eval/commit/100c0ce138e24864c906ba71f0157c324b54b705). They exercise separate study weights and missing policy and excluded lock evidence. To regenerate from that checkout, run the following for each input file, replacing the output name as appropriate.

```sh
python3 -m research.runout_strategy_reports.paired input.json > output.json
python3 -m research.runout_strategy_reports.paired input-missing-policy.json > output-missing-policy.json
```

The missing-pair fixture was generated from [poker-eval commit d21b165](https://github.com/jejellyroll-fr/poker-eval/commit/d21b16587556fcb1420260fde0c1307c9bdada8b) using the supplied `input-missing-pair.json` and `--reference baseline`. The scenario omits the second decision.
