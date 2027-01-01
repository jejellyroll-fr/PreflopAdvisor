# Synthetic PLO4 exact-reach contract

This fixture exercises the real `pe-solution-report` producer and local replay
against a deliberately artificial policy and external game. It is not a native
solver result, independently certified game context, or evidence of economic
accuracy. No conditional EVs are supplied.

The root calls with probability 32767/65535. Conditional on calling, the
two target rows receive chance weights 0.25 and 0.75. Their call probabilities
are 0 and 32767/65535 respectively. The reach-weighted call probability over
these supplied rows is therefore 0.75 × 32767/65535. This does not claim
coverage of a full poker range.

The checked-in output was generated with `pe-solution-report` from
`poker-eval` commit `3308dc51534995a8871fd6b9754f02facedce7f8`.
To regenerate, run `python generate.py /absolute/path/to/pe-solution-report`
from this directory. The script constructs the synthetic inputs and invokes the
producer. Review all resulting changes together.

Set `POKER_EVAL_REPORT_TOOL` to a trusted build of that executable to run
the producer replay test. The arithmetic and eligibility test runs without it.
