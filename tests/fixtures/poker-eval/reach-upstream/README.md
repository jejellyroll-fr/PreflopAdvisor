# Upstream reach report fixtures

`flop-input.json` is the example from poker-eval commit
`01b5f3f7c23837ced2788ced6890c58751e9969f`. `ordered-input.json` is a
synthetic two-card runout with all other cards dead. Both reports were generated
with the upstream CLI at that commit, without editing its output.

```sh
python3 -m research.runout_strategy_reports /path/to/flop-input.json > flop-jobs.json
python3 -m research.runout_strategy_reports /path/to/ordered-input.json > ordered-runout.json
```

The flop example uses target weights 1 and 3. The ordered example uses equal
chance for the two ordered runouts and conditional reach of 0.5 and 1.
Neither fixture represents an independently certified solver policy.
