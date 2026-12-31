# Native checkpoint fixture

`holdem-v6.ckpt` was produced by `pe-preflop-solve` from poker-eval
commit `01b5f3f7c23837ced2788ced6890c58751e9969f`, using the arguments
in `SOLVE_ARGS` in `tests/test_native_checkpoint.py` and
`--checkpoint holdem-v6.ckpt --output report.json`. Its report declared
game fingerprint `0x6d4ffe65c1ccbe4d`.

The optional test uses `POKER_EVAL_SOLVE` to check that the original
solver resumes this fixture with the matching game.

The catalog verifies the v6 payload checksum and records the file SHA-256.
The producer checksum excludes the fixed header. The catalog does not
validate solver state, authenticate the header or establish resume
compatibility. The original solver checks the configuration, game and tree
when resuming.
