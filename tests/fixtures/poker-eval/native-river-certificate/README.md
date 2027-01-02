# Native PLO4 river reference

`uniform.json` is the unmodified output of `pe-plo4-certify` built from
[poker-eval 3308dc51](https://github.com/jejellyroll-fr/poker-eval/tree/3308dc51534995a8871fd6b9754f02facedce7f8).
Reproduce it with

```sh
pe-plo4-certify --board 2c7dThJsQc --pot 10 --invested 5 \
  --stack 5 --bet-size 5 --big-blind 2 --combos 2 --strategy uniform
```

The native sampler selects `2dJh2s8s` and `Ac6d9h3s` for both ranges.
Only the two ordered deals with distinct holdings are legal. The test
reproduces the sampler, evaluates Omaha hands independently using exactly two
hole cards and three board cards, and computes the fixed-policy value and both
information-set best responses for the one-size betting tree. It compares
those values and NashConv to the native certificate.

`mixed.json` is the output of the same command with `--strategy mixed`.
The mixed policy varies by information set and combo index. Its independent
oracle enumerates all pure responses for each player and checks the native
values. A negative test reverses the showdown winners and confirms that the
mixed certificate fails the comparison. The uniform policy alone cannot
detect this reversal because the two ordered deals have equal weight.

The offline checks also bind the certificate to the declared game, including
rake, weighting, range sizes and betting parameters.

Set `POKER_EVAL_PLO4_CERTIFY` to the trusted native executable to also check
regeneration. This is a fixed uniform policy on a two-combo game. It does not
establish a production solve, a strategy-analysis row binding, or Trainer
grading eligibility.

The offline verifier can check either reference against an independent
enumeration.

```sh
python -m preflop_advisor.native_river_certificate \
  tests/fixtures/poker-eval/native-river-certificate/mixed.json
```

It accepts only the documented board, sampled holdings, betting rules and
uniform or mixed policy. It compares policy value, both best responses,
NashConv and unit conversions. The iteration counts are checked for valid
range only. Successful verification does not imply the policy is an
equilibrium or bind the certificate to an arbitrary solve.
