#!/usr/bin/env bash
set -euo pipefail

partition="${1:-}"
if [[ "$partition" != "generation" && "$partition" != "distribution" && "$partition" != "scoring" && "$partition" != "chronology" ]]; then
  echo "Usage: $0 generation|distribution|scoring|chronology" >&2
  exit 2
fi

config_path="setup.cfg"
if [[ -e "$config_path" ]]; then
  echo "Refusing to overwrite existing $config_path" >&2
  exit 2
fi
trap 'rm -f "$config_path"' EXIT

# Fresh state prevents results from a different checkout being reused. An
# explicit resume is accepted only for the same tracked and untracked inputs.
state_dir="${MUTATION_RESUME_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/preflopadvisor-mutants-${partition}.XXXXXX")}"
mkdir -p "$state_dir"
fingerprint="$(python3 - <<'PY'
import hashlib
import pathlib
import subprocess

digest = hashlib.sha256()
for command in (["git", "rev-parse", "HEAD"], ["git", "diff", "--binary", "HEAD"]):
    digest.update(subprocess.check_output(command))
names = subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard", "-z"]).split(b"\0")
for name in sorted(filter(None, names)):
    path = pathlib.Path(name.decode())
    digest.update(name + b"\0")
    if path.is_file():
        digest.update(hashlib.sha256(path.read_bytes()).digest())
print(digest.hexdigest())
PY
)"
fingerprint="$partition:$fingerprint"
if [[ -f "$state_dir/input.sha256" ]]; then
  if [[ "$(cat "$state_dir/input.sha256")" != "$fingerprint" ]]; then
    echo "Mutation state belongs to different inputs; start a fresh campaign" >&2
    exit 2
  fi
elif [[ -n "${MUTATION_RESUME_DIR:-}" ]]; then
  echo "Resume directory has no input fingerprint" >&2
  exit 2
else
  printf '%s\n' "$fingerprint" > "$state_dir/input.sha256"
fi
echo "Mutation state: $state_dir"

if [[ "$partition" == "generation" ]]; then
  cat > "$config_path" <<'CONFIG'
[mutmut]
source_paths =
    preflop_advisor/tree_reader_helpers.py
    preflop_advisor/sqlite_store.py
pytest_add_cli_args =
    -q
    --no-cov
pytest_add_cli_args_test_selection =
    tests/test_sqlite_store.py::test_one_decision_never_mixes_sqlite_and_file_generations
    tests/test_sqlite_store.py::test_closed_store_fallback_discards_old_memory_cache_and_retries_whole_decision
    tests/test_sqlite_store.py::test_unreadable_snapshot_retries_and_preserves_cause
    tests/test_sqlite_store.py::test_invalid_sqlite_distribution_does_not_retry_from_files
    tests/test_sqlite_store.py::test_decision_uses_its_pinned_action_index
    tests/test_sqlite_store.py::test_sqlite_decision_keeps_missing_action_as_placeholder
    tests/test_sqlite_store.py::test_failed_store_read_forgets_only_the_failed_generation
    tests/test_sqlite_store.py::test_unstable_file_fallback_is_explicitly_unavailable
    tests/test_sqlite_store.py::test_exhausted_reads_without_a_specific_diagnostic_fail_closed
    tests/test_sqlite_store.py::test_post_read_fingerprint_failure_retries_without_publishing_rows
    tests/test_sqlite_store.py::test_malformed_file_action_cannot_be_hidden_by_a_complete_remaining_frequency
    tests/test_sqlite_store.py::test_refreshed_file_decision_reuses_the_matching_action_index
    tests/test_sqlite_store.py::test_stable_invalid_file_decision_is_not_retried
    tests/test_sqlite_store.py::test_partially_reexported_distribution_is_unavailable_until_complete
    tests/test_sqlite_store.py::test_provider_exposes_partial_distribution_diagnostic_without_inventing_fold
    tests/test_sqlite_store.py::test_batch_lookup_preserves_missing_rows
    tests/test_sqlite_store.py::test_sqlite_node_index_refreshes_after_actions_change
    tests/test_sqlite_store.py::test_explicit_sqlite_decision_checks_only_its_candidate_files
    tests/test_sqlite_store.py::test_inflight_source_names_cannot_overwrite_a_new_configuration
    tests/test_sqlite_store.py::test_unstable_source_configuration_requires_full_fingerprint
    tests/test_sqlite_store.py::test_full_fingerprint_guards_store_reads_without_explicit_source_names
    tests/test_sqlite_store.py::test_store_cannot_publish_a_truncated_batch
    tests/test_sqlite_store.py::test_reading_through_the_store_agrees_with_reading_the_files
    tests/test_monker_distribution.py::test_pinned_store_refuses_changed_generation_without_file_fallback
    tests/test_monker_distribution.py::test_pinned_file_reader_rejects_partial_distribution_when_completeness_is_required
    tests/test_monker_distribution.py::test_pinned_processor_rejects_changes_without_provider_guard
    tests/test_monker_distribution.py::test_pinned_processor_discards_sqlite_rows_if_publication_moves_during_read
    tests/test_monker_distribution.py::test_pinned_reads_hash_only_requested_files_once
    tests/test_sqlite_store.py::test_repeated_file_decisions_keep_the_same_actions
    tests/test_sqlite_store.py::test_concurrent_file_decisions_use_local_node_snapshots
    tests/test_sqlite_store.py::test_closed_store_fallback_discards_old_memory_cache_and_retries_whole_decision
also_copy =
    preflop_advisor
process_isolation = spawn
max_children = 2
CONFIG
  patterns=(
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁget_results*'
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁ_read_store_decision*'
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁ_read_file_decision*'
    'preflop_advisor.sqlite_store.xǁTreeStoreǁlookup_hands*'
  )
elif [[ "$partition" == "distribution" ]]; then
  cat > "$config_path" <<'CONFIG'
[mutmut]
source_paths =
    preflop_advisor/tree_reader_helpers.py
    preflop_advisor/rng_format.py
pytest_add_cli_args =
    -q
    --no-cov
pytest_add_cli_args_test_selection =
    tests/test_sqlite_store.py::test_partially_reexported_distribution_is_unavailable_until_complete
    tests/test_sqlite_store.py::test_provider_exposes_partial_distribution_diagnostic_without_inventing_fold
    tests/test_sqlite_store.py::test_out_of_bounds_action_frequency_is_unavailable
    tests/test_sqlite_store.py::test_non_finite_ev_is_not_confused_with_an_omitted_ev
    tests/test_sqlite_store.py::test_frequency_bounds_are_inclusive_for_complete_distributions
    tests/test_sqlite_store.py::test_frequency_sum_tolerance_is_inclusive_at_decimal_boundary
    tests/test_rng_format.py
also_copy =
    preflop_advisor
process_isolation = spawn
max_children = 2
CONFIG
  patterns=(
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁ_distribution_diagnostic*'
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁ_distribution_value_diagnostic*'
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁ_distribution_sum_diagnostic*'
    'preflop_advisor.rng_format.x_parse_values*'
  )
elif [[ "$partition" == "scoring" ]]; then
  cat > "$config_path" <<'CONFIG'
[mutmut]
source_paths =
    preflop_advisor/scoring.py
    preflop_advisor/monker_distribution.py
pytest_add_cli_args =
    -q
    --no-cov
pytest_add_cli_args_test_selection =
    tests/test_monker_distribution.py
    tests/test_scoring_contract.py
    tests/test_trainer.py::test_the_best_action_costs_nothing
    tests/test_trainer.py::test_the_other_half_of_a_mixed_strategy_is_not_a_mistake
    tests/test_trainer.py::test_a_node_without_evs_cannot_be_graded
    tests/test_trainer.py::test_an_action_without_an_ev_cannot_be_scored
    tests/test_trainer.py::test_invalid_ev_units_cannot_be_graded
    tests/test_trainer.py::test_a_nonfinite_or_duplicate_ev_vector_cannot_be_graded
    tests/test_trainer.py::test_missing_legal_action_makes_an_otherwise_priced_vector_unavailable
also_copy =
    preflop_advisor
process_isolation = spawn
max_children = 2
CONFIG
  patterns=(
    'preflop_advisor.scoring.x_strategy_issue*'
    'preflop_advisor.scoring.x_distribution_issue*'
    'preflop_advisor.scoring.x_score_choice*'
    'preflop_advisor.monker_distribution.x_validate_declaration*'
  )
else
  cat > "$config_path" <<'CONFIG'
[mutmut]
source_paths =
    preflop_advisor/pilot_validation_chronology.py
    preflop_advisor/practice_study.py
pytest_add_cli_args =
    -q
    --no-cov
pytest_add_cli_args_test_selection =
    tests/test_pilot_validation.py
    tests/test_practice_study.py
also_copy =
    preflop_advisor
process_isolation = spawn
max_children = 2
CONFIG
  patterns=(
    'preflop_advisor.pilot_validation_chronology.x_record_presentation*'
    'preflop_advisor.practice_study.x__validate_progress*'
    'preflop_advisor.practice_study.x__validate_assessments*'
  )
fi

printf 'mutants_dir = %s\n' "$state_dir" >> "$config_path"

uv run --extra test --with 'mutmut==3.10.0' mutmut run "${patterns[@]}"
uv run --extra test --with 'mutmut==3.10.0' mutmut results

# Preserve survivor diffs alongside the status report for independent triage.
report_dir="${MUTATION_REPORT_DIR:-$state_dir/report}"
mkdir -p "$report_dir"
cp "$state_dir/input.sha256" "$report_dir/input.sha256"
git rev-parse HEAD > "$report_dir/revision.txt"
uv run --extra test --with 'mutmut==3.10.0' mutmut results --all true > "$report_dir/results.txt"
if [[ -f "$state_dir/mutmut-cicd-stats.json" ]]; then
  cp "$state_dir/mutmut-cicd-stats.json" "$report_dir/"
fi
printf 'mutant\tclassification\treviewer_notes\n' > "$report_dir/triage.tsv"
while IFS= read -r mutant; do
  [[ -n "$mutant" ]] || continue
  printf '%s\tunreviewed\t\n' "$mutant" >> "$report_dir/triage.tsv"
  uv run --extra test --with 'mutmut==3.10.0' mutmut show "$mutant" >> "$report_dir/survivors.diff"
done < <(sed -n 's/^[[:space:]]*\([^[:space:]]*\): survived.*/\1/p' "$report_dir/results.txt")
