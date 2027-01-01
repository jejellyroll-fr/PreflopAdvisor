# Paired strategy knowledge examples

In **Trainer → Study…**, choose **Open strategy knowledge examples…** and select
a local `pe-strategy-knowledge/v1` JSON bundle. The viewer checks the complete
bundle with the pinned poker-eval verifier before showing any examples.
The bundle can be produced offline with poker-eval's
`research.strategy_knowledge.cli build-native` or `build` command. See the
[producer instructions](https://github.com/jejellyroll-fr/poker-eval/blob/3308dc51534995a8871fd6b9754f02facedce7f8/research/strategy_knowledge/README.md).

Select a pair to compare distinct positive-reach hands within the same decision
context. Each side shows its evidence ID, row, hand mask, reach, action
frequencies, conditional EVs, local loss and the top-two EV gap. The available
categories depend on the supplied evidence. A frequency/EV disagreement is
shown only when the producer selected one. Bundles without two distinct
eligible examples cannot provide a pair.

The viewer is read-only. It does not change Trainer scores, generate grades for
other hands, or establish global exploitability. A matching digest binds the
supplied bytes and does not establish the truth of the underlying solver
results. The bundle's context and digest remain visible for auditing.
