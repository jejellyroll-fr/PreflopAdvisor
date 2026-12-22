#!/usr/bin/env bash
set -euo pipefail

partition="${1:-}"
if [[ "$partition" != "generation" && "$partition" != "distribution" ]]; then
  echo "Usage: $0 generation|distribution" >&2
  exit 2
fi

config_path="setup.cfg"
if [[ -e "$config_path" ]]; then
  echo "Refusing to overwrite existing $config_path" >&2
  exit 2
fi
trap 'rm -f "$config_path"' EXIT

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
    tests/test_sqlite_store.py::test_unstable_file_fallback_is_explicitly_unavailable
also_copy =
    preflop_advisor/config.ini
process_isolation = spawn
max_children = 2
mutants_dir = /tmp/preflopadvisor-mutants-generation
CONFIG
  patterns=(
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁget_results*'
    'preflop_advisor.sqlite_store.xǁTreeStoreǁlookup_hands*'
  )
else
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
    preflop_advisor/config.ini
process_isolation = spawn
max_children = 2
mutants_dir = /tmp/preflopadvisor-mutants-distribution
CONFIG
  patterns=(
    'preflop_advisor.tree_reader_helpers.xǁActionProcessorǁ_distribution_diagnostic*'
    'preflop_advisor.rng_format.x_parse_values*'
  )
fi

uv run --extra test --with 'mutmut==3.10.0' mutmut run "${patterns[@]}"
uv run --extra test --with 'mutmut==3.10.0' mutmut results
