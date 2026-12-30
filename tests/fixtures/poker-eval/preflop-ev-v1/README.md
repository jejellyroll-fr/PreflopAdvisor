# Preflop EV diagnostic fixture

Generated with `pe-preflop-solve` from poker-eval commit
`01b5f3f7c23837ced2788ced6890c58751e9969f` using

```sh
pe-preflop-solve --game holdem --range0 AsAh --range1 KcKd \
  --iterations 2 --samples 2 --ev-samples 2 --report-rows 0 \
  --sb 1 --bb 2 --seed 42 --ev-output holdem-seed42.jsonl
```

The export has a game fingerprint, an average policy and empirical EV estimates.
The producer explicitly declares incomplete decision context and no trainer
compatibility. It supplies no verified reach or full tree.
