# Reproducible human pilot: PLO4 six-max preflop training

## Purpose and status

This protocol is ready to run once the three study scenarios below have been
bound to a native PLO4 strategy artifact whose decision context and reach are
verified. Until that gate is met, use the protocol to rehearse data entry and
the Trainer workflow only. Do not treat synthetic fixtures or
`complete_references_unverified` analysis as an economic answer key.

The pilot measures one player's practice and delayed recall. It does not
estimate population effects, win rate, or causal improvement. Save the raw
answers and denominators so the study can be repeated or audited.

## Study scenarios

Create one scenario record for each row. Use a single strategy source,
variant, effective stack, blind/ante/rake context, and action-sizing
convention throughout the pilot. Record the exact source and artifact hashes
in the run manifest.

| ID | Decision node | Required action prefix | Eligibility checks |
|---|---|---|---|
| `BTN_FIRST_IN` | Six-max cash, BTN first-in | UTG, HJ, and CO fold; SB and BB have posted the configured blinds; hero is BTN | No prior voluntary action; BTN node and hero cards map to the source strategy |
| `BTN_VS_LIMPERS` | Six-max cash, BTN facing limpers | Record each limper in seat/action order; all earlier seats fold or limp as specified; action reaches BTN | At least one limp; exact limper count, positions, pot, and effective stacks match the source |
| `BB_VS_BTN_OPEN` | Six-max cash, BB facing BTN open | Earlier seats fold; BTN opens using a source-supported size; SB response is recorded as fold/call/other supported action | Exact open size and intervening action are represented in the source node |

Use real native ranges and a real supported four-card hand for each exercise.
Do not invent strategy frequencies or EVs to fill missing rows. Store each
scenario's hand, source node ID, action prefix, stack, blinds, antes, rake,
and source identity in a versioned input manifest. Exclude an item and record
the reason if any field cannot be verified.

## Participant and session controls

1. Assign a pseudonymous participant ID. Keep the identity key outside the
   study export and do not enter a player's name in the analysis files.
2. Select one fixed context and strategy source. Start a fresh, isolated
   training history for that context. Do not mix other strategy contexts into
   the pilot history.
3. Before showing feedback, collect the player's action and (when the
   interface supports it) their action-frequency allocation. Save the answer
   and timestamp before revealing the reference.
4. Keep training and assessment items separate by hand-isomorphic family.
   Use the same seeded family split for every schedule arm. Do not expose
   held-out hands during training.
5. Give each arm the same exercise budget. Save the seed, schedule policy,
   budget, item IDs, presentation order, and completion timestamps.
6. If the application is closed or the session is interrupted, resume the
   saved study assignment. Do not silently restart, change the seed, or
   increase the budget; record any restart or missing response.

## Procedure

### A. Preflight

- Record the application commit, operating system, Python/Qt versions, and
  study artifact hashes.
- Load the certified strategy in PreflopAdvisor and confirm all three nodes
  resolve to the intended six-max PLO4 cash context.
- Verify position, action order, effective stack, blinds, antes, rake, pot,
  hand, and candidate actions in each node.
- Check that the scoring capability declares verified EV and reach before
  enabling economic scoring. If not, leave EV scoring unavailable and label
  the run diagnostic; frequency practice can proceed only when its reference
  frequencies are verified.
- Export or preserve the scenario manifest before participant answers begin.

### B. Baseline assessment

Present the held-out baseline items in a seeded, blind order, covering each
scenario. Do not show strategy frequencies, EV, prior answers, or selection
rationales until the baseline is complete. Record one response per item and
the exact denominator of eligible items.

### C. Training

Run the supported schedule arms (exact replay, same-node alternate hand,
random, and adaptive where available) with an identical fixed budget per
arm. Use the same context and scenario coverage in each arm. Show the
Trainer's selection rationale when available and save it with the item.
Record answers before feedback. Do not reclassify an item after seeing the
participant's answer.

For a one-player operational pilot, use a counterbalanced arm order generated
from the saved seed. Treat arm comparisons as descriptive because one person
and a small exercise set cannot establish a general training effect.

### D. Delayed blind assessment

Set and record one delay before training starts (recommended operational
default: 7 days). After the delay, assess the held-out items without feedback
or access to prior answers. Use the same context and scoring artifact. The
assessment remains unavailable until training is complete and the delay has
elapsed. Record unavailable or interrupted assessment items as missing, not
incorrect.

## Data collection

Keep one append-only CSV or JSONL export per run with these fields:

```text
run_id,participant_id,arm,phase,seed,budget,delay_seconds,item_id,
scenario_id,family_id,source_id,source_hash,context_id,variant,players,
position,hero_hand,action_prefix,effective_stack,blinds,antes,rake,
eligible,exclusion_reason,prompted_at,answered_at,chosen_action,
chosen_frequencies,reference_frequencies,frequency_verified,
reference_evs,ev_verified,reach_verified,feedback_shown,selection_reason
```

Write one record per item presentation, including eligible misses and
exclusions. Keep EV and frequency evidence fields distinct; a missing EV is
blank with `ev_verified=false`, never zero. Preserve the original exported
history and manifest unchanged; make derived summaries as separate files.

## Outcomes and denominators

Report baseline, training, and delayed assessment separately, and report each
scenario separately before any pooled summary.

- **Economic loss**: calculate only for eligible decisions with verified EV,
  action coverage, and reach. Report the eligible count and exclusions by
  reason. Otherwise report `not scored`.
- **Frequency Brier score**: score only items with verified reference
  frequencies and a recorded frequency response. State the number of eligible
  items and action categories per item.
- **Mixed-strategy fidelity**: report total variation distance only on the
  same verified frequency set. Keep its denominator separate from Brier and
  EV denominators.
- **Coverage**: report presented, answered, eligible, frequency-scored,
  EV-scored, and delayed-assessed counts for each scenario and arm.
- **Retention**: compare the baseline and delayed assessment on held-out
  families; show raw counts and paired items. Do not infer retention from
  practice answers.
- **Timing and usability**: optionally report response time and participant
  comments as descriptive observations, not evidence of strategy quality.

Never combine economic loss, frequency recall, and strategy-mix fidelity into
one score. Do not impute missing answers or use them as zero-valued outcomes.

## Report template

```text
Run ID / participant pseudonym:
Application commit / OS / Python / Qt:
Strategy artifact and hash:
Context (variant, seats, stack, blinds, antes, rake):
Seed / arm order / budget / delay:

BTN_FIRST_IN: presented __; answered __; eligible __; freq-scored __;
  EV-scored __; delayed __; exclusions by reason __
BTN_VS_LIMPERS: presented __; answered __; eligible __; freq-scored __;
  EV-scored __; delayed __; exclusions by reason __
BB_VS_BTN_OPEN: presented __; answered __; eligible __; freq-scored __;
  EV-scored __; delayed __; exclusions by reason __

Per arm: Brier (n=__), mix TV (n=__), EV loss (n=__), completion (n=__)
Delayed assessment: Brier (n=__), mix TV (n=__), EV loss (n=__)
Missing data and deviations:
Participant comments (verbatim only with consent):
Interpretation / limitations:
```

Do not fill this template with sample or fabricated results. A complete run
must include the raw export, input manifest, seed, application/environment
metadata, and an explanation for every exclusion.
