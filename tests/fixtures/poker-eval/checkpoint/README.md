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

`legacy-v2.ckpt` was written by the same poker-eval revision through
`pe_persist_checkpoint_ops_versioned(2)`. The small synthetic state and
its declared hashes are created by `generate_legacy.c`. Compile it against
that revision's headers and `poker_solver` library, then run
`generate_legacy 2 legacy-v2.ckpt`. Its SHA-256 is
`0f2728311d029e95f9a3297979e69d51e6df299da12d875f464e86e63bab1200`.
Version 2 has no weighted-prior flag. The native loader treats it as
unweighted. As with v6, the catalog verifies the payload checksum and
leaves resume compatibility unverified.
