# Risk-based mutation campaign

Each partition copies the complete `preflop_advisor` package into the
mutation workspace before applying mutations. This keeps unmutated imports
and mutated modules in the same checkout, including when an editable
installation points to a different worktree.

The campaign checks two high-risk areas without adding work to ordinary pull-request CI:

- `generation`: whole-decision SQLite reads, whole-decision file fallback, and unstable-file refusal.
- `distribution`: Monker `.rng` parsing, finite/range checks, complete-distribution totals, and scoring refusal.
- `scoring`: economic eligibility, action vectors and producer completion declarations.
- `chronology`: study progress, delayed assessment and pilot presentation chronology.

Run one partition locally:

```bash
bash scripts/run_mutation_partition.sh generation
bash scripts/run_mutation_partition.sh distribution
bash scripts/run_mutation_partition.sh scoring
bash scripts/run_mutation_partition.sh chronology
```

The script requires `uv` and the project's optional `test` dependencies. It runs pinned `mutmut==3.10.0` with spawn isolation. It temporarily writes `setup.cfg`, refuses to overwrite an existing one, and removes its file on exit. Each run creates a fresh state directory and prints its path. To resume an interrupted run on the same inputs and partition, set `MUTATION_RESUME_DIR` to that directory. The script checks the checkout fingerprint before resuming. Inspect the final `mutmut results` output and generated mutant diffs before classifying survivors.

The GitHub workflow runs weekly on Sunday at 04:17 UTC and can also be started
manually through Actions. Select `all` or one partition. Each partition runs
on Linux in a separate matrix job and uploads its report. It does not gate
pull requests or releases. Reports include the revision, input fingerprint,
all mutant statuses, survivor diffs and an unreviewed triage sheet. Reviewers
classify the survivors in the sheet before making any coverage claim.

Classify surviving mutants as a potential user-visible defect, uncovered branch, equivalent mutation, defensive code, or no material business impact. Add a regression test when it expresses an observable invariant; do not add tests solely to kill a mutation. Record killed, survived, no-tests, skipped, timeout, and infrastructure-error counts separately. A mutation percentage alone is not a certification claim.

## Scoring review

The [scoring partition from run 52754662260](https://github.com/jejellyroll-fr/PreflopAdvisor/actions/runs/52754662260)
used revision `0e8d54f899c30919ea397b3326df38d0ce7245ba` and input fingerprint
`c44fbeff9aad80732af309871da442f908b73297f84365a208ea5fda25eef318`.
Its report contained 90 killed, 19 survived and 252 not checked. The last
category includes mutants outside the selected patterns and is not a count of
executed tests. The [review sheet](mutation-reviews/0e8d54f-scoring.tsv) records
the assessment of all 19 survivors. The added scoring contract tests cover
observable refusal reasons, best-action selection and returned EVs. A new
campaign is needed to measure the effect of those tests.

## Generation, distribution and chronology review

The same [Linux campaign](https://github.com/jejellyroll-fr/PreflopAdvisor/actions/runs/52754662260)
completed all four partitions. At revision `0e8d54f899c30919ea397b3326df38d0ce7245ba` the remaining reports contained
the following results.

| Partition | Killed | Survived | Not checked | Reviewed survivors |
| --- | ---: | ---: | ---: | --- |
| Generation | 162 | 78 | 1,473 | [Review](mutation-reviews/0e8d54f-generation.tsv) |
| Distribution | 58 | 0 | 1,034 | None |
| Chronology | 93 | 64 | 882 | [Review](mutation-reviews/0e8d54f-chronology.tsv) |

The input fingerprints are recorded in the workflow artifacts. Not-checked
mutants include functions outside the selected patterns. The review identifies
potential defects and defensive checks for follow-up. New restore tests cover
held-out item leakage, invalid metrics, schedule isolation and completion times.
Their effect on mutation results requires a fresh run.

## Local macOS follow-up

At revision `695d9f020959a9f217955811784467f1cd6cdd49`, all four partitions
completed on macOS arm64 with `mutmut==3.10.0`. The checkout fingerprint was
`44302db235921e608e647959e4fd541e79eb77e4ab83af28ae2ddfa399b1894b`.
The runner copies the entire package into each mutation workspace to prevent
imports from resolving to an unrelated editable installation.

| Partition | Killed | Survived | Not checked | Review |
| --- | ---: | ---: | ---: | --- |
| Scoring | 108 | 1 | 274 | [Review](mutation-reviews/695d9f0-scoring.tsv) |
| Generation | 162 | 78 | 1,497 | [Review](mutation-reviews/695d9f0-generation.tsv) |
| Distribution | 58 | 0 | 1,034 | None |
| Chronology | 119 | 38 | 882 | [Review](mutation-reviews/695d9f0-chronology.tsv) |

Generation classifications carry forward the earlier review for matching
mutant identifiers and unchanged function ASTs and remain provisional pending
a mutation-diff comparison. The [chronology diff comparison](#comparing-the-archived-chronology-diffs)
confirms matching recorded source changes for the 38 macOS survivors. Runtime
equivalence and potential defects remain unverified.
The scoring survivor was inspected directly and changes only the type argument
to `typing.cast`, which leaves the runtime value unchanged. Potential defects
and uncovered branches in the review sheets remain follow-up work. These local
results do not establish Linux results or release certification.

SHA-256 of each `results.txt` and `survivors.diff`, respectively:

| Partition | Results | Survivor diff |
| --- | --- | --- |
| Scoring | `82accca56d29238ef01c3a6b626a65e42ca9cb132a6cd7c9342b43eacd7339eb` | `d09f35d9d52338f7f99964f9b9c1698c3180773fbb10c6b113162e7354b67d10` |
| Generation | `bf30cfb7765d74ad73b741ac6da65e83f58e827c74ec486b41872a71eebcbdae` | `e62ee5279be31632e9856157b0a52aee0c6fb1c473fa0bc78b788ab79013af1f` |
| Distribution | `34170b39e75fac3fe465d9e3cc4623ac331b8510d25f8664f6c91a789ddddeaa` | No survivors |
| Chronology | `305c6816e0025d4e33aa764f05582b1b0d749b8a6e428a5b5ed84bd6abc27bf3` | `8a0af2e4396cf1de838f4d0fef7a41567f95d42d3f2a6a7eb4aa49941af3120d` |

Focused follow-up tests exercise failures of the fingerprint check after action
reads and malformed actions whose remaining frequencies sum to one. A targeted
macOS run killed generation mutants 37, 57 and 58 of
`ActionProcessor._read_file_decision`. This targeted run does not replace a
fresh full campaign or certify the remaining survivors.

## Generation follow-up on macOS

The [full generation report](mutation-reviews/eee618e-generation/) was run on
macOS arm64 at `eee618e24c8ec6bcb0ea3ab33dbc5227b95c1068` with the pinned
`mutmut==3.10.0` runner. The input fingerprint is recorded in `input.sha256`.
The report contains 178 killed, 62 survived and 1,497 not checked. At
`61e1bb8`, before the added file-index and stable-refusal tests, the same
partition had 170 killed and 70 survived. Not checked includes functions outside
the selected patterns.

The archive includes the raw results, survivor diffs and a review sheet.
The 62 remaining diffs match the earlier reviewed mutations after ignoring
diff hunk locations. The sheet carries forward those assessments; potential
defects and uncovered branches still require investigation. This is a local
generation run, not a Linux campaign or release certification.

## Comparing the archived generation diffs

The [Linux generation artifact](mutation-reviews/0e8d54f-generation/) from
[run 52754662260](https://github.com/jejellyroll-fr/PreflopAdvisor/actions/runs/52754662260)
is archived with its revision, input fingerprint, results and compressed diff.
All 62 survivor diffs from the later macOS `eee618e` run match the Linux
diffs after removing hunk coordinates. The Linux run has 16 additional
survivors and the macOS run has no changed or new diffs by mutant ID.

```sh
uv run python -m scripts.compare_mutation_diffs \
  docs/mutation-reviews/0e8d54f-generation/survivors.diff.gz \
  docs/mutation-reviews/eee618e-generation/survivors.diff.gz
```

This verifies the recorded changes, including their surrounding diff context.
It does not prove equivalent execution or resolve the potential defects listed
in the review sheets.

## Comparing the archived chronology diffs

The [Linux artifact](mutation-reviews/0e8d54f-chronology/) from the same
workflow and the [macOS report](mutation-reviews/695d9f0-chronology/) retain
the source revisions, input fingerprints, results and compressed survivor diffs.
All 38 macOS survivor diffs match the Linux diffs after removing hunk offsets.
Linux has 26 additional survivors. The archived Linux results record 93 killed,
64 survived and 882 not checked. They contain no separate timeout, no-tests,
skipped or infrastructure-error statuses, so those outcomes cannot be inferred
from the unchecked count. No shared diff changed and no new survivor
appears in the macOS report. The [comparison](mutation-reviews/chronology-diff-comparison.json)
can be reproduced with the command below.

```sh
uv run python -m scripts.compare_mutation_diffs \
  docs/mutation-reviews/0e8d54f-chronology/survivors.diff.gz \
  docs/mutation-reviews/695d9f0-chronology/survivors.diff.gz
```

Matching diffs establish the recorded source changes only. They do not prove
equivalent execution or resolve the potential defects in the chronology review.


## Targeted generation survivor follow-up

The 13 entries marked as potential defects in the archived
[Linux generation review](mutation-reviews/0e8d54f-generation.tsv) were
replayed individually against clean revision `c97026b`. The historical
expressions were applied to the corresponding current functions in a
disposable checkout. This was a targeted replay of selected changes, not a
new full mutmut campaign.

| Historical mutant IDs | Result with the current SQLite reader tests |
| --- | --- |
| 22, 23, 24, 84, 85, 86 | Detected by index refresh or reuse tests |
| 37, 42, 82 | Detected by malformed or incomplete decision tests |
| 57, 58 | Detected by post-read fingerprint failure and retry tests |
| 64 | Survived the original test run. The new fallback diagnostic test detects it. |
| 60 | Survived. The public reader restores the same generic diagnostic after retries. The internal per-attempt diagnostic differs. |

The baseline passed 97 tests in `tests/test_sqlite_store.py`. Each replay ran
that file with `pytest -q -x -o addopts=`. For 64, the new test also checks that
an exhausted read without a specific diagnostic returns an unavailable result.
The archived [survivor diffs](mutation-reviews/0e8d54f-generation/survivors.diff.gz)
identify the original edits. Apply one corresponding edit at a time in a
disposable checkout and restore it between runs.

## Fresh generation campaign

The [local campaign archive](mutation-reviews/0459d25-generation/) records a
full `generation` partition run on macOS at `0459d25`. It used the updated test
selection, including pinned and concurrent reads. The result was 221 killed,
71 survived and 1,839 not checked. The latter includes mutants outside this
partition. No other statuses were reported. The archive contains the input
fingerprint, revision, raw results, compressed diffs and the reviewed triage
sheet. Of the 71 survivors, 54 were assessed as having no material business
impact, two change only SQL capitalization, and 15 were treated as potential integrity
risks. The [targeted replay](mutation-reviews/0459d25-generation/targeted-replay.tsv)
detects those 15 with the added tests and the existing file/store agreement
test. One additional filename computation has no effect on valid unpinned
decisions. The replay used the archived edits individually in a disposable
checkout and ran the named tests with the new regression tests. This run
does not establish release certification.

## Generation campaign after the regression tests

The [rerun at 160ebb7](mutation-reviews/160ebb7-generation/) recorded 236
killed, 56 survived and 1,839 not checked. Compared with 0459d25, the 15
potential integrity risks are now killed. All 56 remaining survivor diffs
match the earlier archive byte for byte. Their classifications are carried
forward in the new review sheet. There were no new survivors or changed
statuses outside those 15.

The selection uses a synthetic tree for file/store agreement so it also runs
inside the isolated mutation workspace. The 54 no-material-impact assessments
and two SQL case equivalences remain subject to the limits of the selected
partition and tests. The campaign does not establish release certification.
