# Reproducible human pilot: PLO4 six-max preflop training

## Purpose and status

This protocol is ready to run once the three study scenarios below have been
bound to a native PLO4 strategy artifact whose decision context and reach are
verified, and item-level export is available. Until those gates are met, use
the protocol to rehearse data entry and the Trainer workflow only. Do not treat
synthetic fixtures or `complete_references_unverified` analysis as an economic
answer key.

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

Run the supported fixed, random, and adaptive schedule policies with an
identical fixed budget per arm. Exact replay and same-node alternate-hand are
Trainer question modes, not schedule policies; define them as item types in
the manifest if they are included. Use the same context and scenario coverage
in each arm. Show the Trainer's selection rationale when available and save it
with the item.
Record answers before feedback. Do not reclassify an item after seeing the
participant's answer.

For a one-player operational pilot, use a counterbalanced arm order generated
from the saved seed. Treat arm comparisons as descriptive because one person
and a small exercise set cannot establish a general training effect.

### D. Delayed blind assessment

Set and record one delay before training starts. The current Trainer defaults
to a one-day delay and does not expose a UI setting for changing it. After the
delay, assess the held-out items without feedback or access to prior answers.
Use the same context and scoring artifact. The
assessment remains unavailable until training is complete and the delay has
elapsed. Record unavailable or interrupted assessment items as missing, not
incorrect.

## Data collection

Use the `preflopadvisor-pilot/v2` manifest. It declares a pseudonymous
participant ID, the fixed, random, and adaptive arms, all expected phases, a positive
per-arm training budget, all three expected scenarios, training completion time,
and an `export_state` (`partial` or `complete`). The pseudonym is an exporter
attestation; the validator does not independently verify identity. A complete
export includes every expected arm × phase × scenario combination. Baseline
must finish before training starts, with one baseline and one delayed assessment
per held-out item and arm. `training_completed_at` must be at or
after the latest training prompt, answer, and feedback event. Partial exports
are not completed-study reports.

Keep one append-only CSV or JSONL export per run with these fields:

```text
run_id,participant_id,presentation_id,artifact_id,arm,phase,seed,budget,delay_seconds,item_id,
scenario_id,family_id,source_id,source_hash,context_id,variant,players,
position,hero_hand,action_prefix,effective_stack,blinds,antes,rake,
eligible,exclusion_reason,response_status,prompted_at,answered_at,feedback_at,chosen_action,
chosen_frequencies,reference_frequencies,frequency_verified,frequency_evidence_id,
reference_evs,ev_verified,ev_evidence_id,reach_verified,reach_evidence_id,feedback_shown,selection_reason
```

Write one record per item presentation, including eligible misses and
exclusions. Use `response_status=missing` or `interrupted` when no answer was
recorded; leave `answered_at`, choices, and feedback empty. Such a presentation
still counts as presented, but not answered or eligible. Presentation IDs must
be unique independently of prompt timestamps. `prompted_at` is required;
provided timestamps must be timezone-aware ISO-8601 values. Keep EV and frequency evidence fields distinct; a missing EV is
blank with `ev_verified=false`, never zero. Preserve the original exported
history and manifest unchanged; make derived summaries as separate files.
Evidence IDs are traceability references, not independent certification. A
boolean plus an evidence reference does not prove its source claim; structural
validation does not upgrade evidence trust.
Validator counts therefore use `claimed` terminology for reference-backed
frequency and economic metrics. No output from this schema is an independent
strategy certification or economic score.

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
  EV denominators. It requires at least two recorded choices for the same
  item/context; one presentation per held-out item is insufficient.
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

## Current implementation boundary

The Trainer persists raw training and delayed-assessment presentations with
unique IDs, prompt and answer timestamps, chosen actions, optional learner
frequency allocations and the target frequencies shown by the provider.
Complete EV vectors are retained only for an eligible pinned publication.
Interrupted prompts remain recorded without an answer. After all three arms
complete their delayed assessments, **Study → Export study presentations**
writes a local `preflopadvisor-study-presentations/v1` JSON file. The export
contains the assignment and generation context alongside each arm's raw rows.
Earlier studies cannot recover responses that were never captured.

For new studies, select **Record a blind baseline before training** to capture
the same held-out items before practice. The saved seed selects one of six arm
orders. Complete each arm's baseline in that order, then train in the same
order. Feedback remains hidden during baseline and delayed assessment.
The shared delay begins after the last arm finishes training. Reopen the study
with the same seed, budget and baseline setting to resume it.

For the three-scenario pilot, select **Balance the three PLO4 pilot scenarios**.
This opt-in mode requires a verified six-max PLO4 publication, a blind
baseline and at least three training items per arm. The Trainer classifies
exact node prefixes, keeps suit-isomorphic families on one side of the split,
and refuses setup if it cannot cover every scenario in both practice and
holdout. Each successive group of three training slots visits every scenario
in a seeded order. Fixed, random and adaptive selection operate within the
current scenario. Resume with the same pilot setting, seed and budget.

The raw export remains incomplete for the pilot v2 contract and is marked
`pilot_v2_complete=false`. Delayed mixed-strategy
fidelity requires repeated choices for the same item and is unavailable for a
single presentation.
An operator can convert the raw export with a separately prepared preflight
manifest. Preserve that manifest before collecting answers. It must use the
v2 schema above, include `environment` with `app_commit`, `os`, `python`, and
`qt`, and identify the same publication as the study. In `context`, set
`artifact_id` to the generation ID, `source_hash` to the publication manifest
digest, `source_id` to the recorded source, and `context_id` to the pinned
context ID. Supply `variant=PLO4`, `players=6`, and `seat_order` in action
order, plus the actual `effective_stack`, blinds, antes and rake.

Each manifest item must use the exact saved `item_id`, its canonical hand
`family_id`, `split`, `scenario_id`, `position`, `hero_hand`, `legal_actions`,
`effective_stack`, and `action_prefix` (the compact JSON array of seat/action
pairs from the item ID). For complete exports also supply the verified
`source_node_id` and `pot`, and `open_size` for BB versus BTN open. Check the
actual source node, stack, pot and sizing against the preflight protocol.
Complete exports require positive finite amounts, expressed as numbers or
numeric strings optionally labeled `bb` or `chips`. The standalone validator
checks these fields and the item stack against the manifest context.
Optional item `evidence` may contain `frequency_id` and `frequency`, or
`ev_id` and `ev`, with vectors matching the captured references, and a
`reach_id` for a separately verified reach claim. Omit claims without supporting
evidence. The converter checks consistency, and cannot certify these claims.

Convert to a **new** directory with the following command. Without `--complete`,
the result is explicitly partial. Use `--complete` only after a real run and
preflight review. The converter derives assignment and timing from captured
events and validates the resulting manifest and rows before writing.

```sh
uv run python scripts/export_trainer_pilot.py --study study.json \
  --manifest preflight.json --output pilot-export --complete
uv run python scripts/validate_trainer_pilot.py \
  --manifest pilot-export/manifest.json --responses pilot-export/responses.csv
```

This offline conversion does not supply missing source metadata or evidence,
and does not establish that a human pilot has taken place. New training
presentations retain their schedule selection rationale in `selection_reason`.
Baseline and delayed assessment rows never include a rationale. Older studies
may have no recorded rationale.
The `scripts/validate_trainer_pilot.py` validator checks an operator-assembled
manifest and item-level CSV; it does not create that export or enable scoring.
The synthetic rehearsal validates the data contract and gates only, not the
Trainer UI or a human study. Do not start a measured pilot or report metrics
until the export path is implemented and these gaps are closed.

Run the synthetic contract and Trainer-plan rehearsal with:

```sh
uv run python scripts/validate_trainer_pilot.py --rehearse
```

Validate an operator-prepared export with:

```sh
uv run python scripts/validate_trainer_pilot.py --manifest input-manifest.json --responses item-responses.csv
```

The validator reports counts and eligibility only; it does not report synthetic
or human performance metrics.

The validator keeps metric eligibility separate: Brier requires a complete
verified frequency reference and a recorded frequency allocation. Economic
scoring requires complete per-action EV plus both `ev_verified` and
`reach_verified`; the validator never calculates EV loss or infers verified
reach.

Each arm must have exactly the manifest's training budget. Baseline and delayed
assessment rows must remain blind (`feedback_shown=false`, no `feedback_at`).
When training feedback is shown, `feedback_at` must be later than `answered_at`.
All supplied timestamps must be timezone-aware ISO-8601 values. Delayed
assessment rows require an explicit `prompted_at`; an answer timestamp cannot
stand in for a missing prompt time. A completed export must contain at least one
training presentation per recorded arm, and incomplete exports should be marked
partial and are not valid for completed-study scoring.

Mix-fidelity denominators include only answered, eligible training responses
with a complete, verified frequency reference. Excluded or unverified responses
cannot make a context eligible for total-variation analysis. Structural
validation checks the export's declarations; it does not independently certify
the underlying strategy references or the truth of `ev_verified` and
`reach_verified` claims.
