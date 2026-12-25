#!/usr/bin/env bash
# The whole pytest suite. Speed tests run alone at the end: beside other tests they share a
# processor core and measure that instead of the app.
#
# Environment knobs:
#   CHAVANNI_PYTEST_WORKERS     xdist worker count for the parallel phase (default: auto)
#   CHAVANNI_SKIP_SPEED_TESTS=1 skip the serial `-m speed` phase (for fast inner-loop runs)
#   CHAVANNI_PYTEST_SHARD=i/n   run deterministic shard i of n
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

extra_basetemp=()
has_basetemp=0
for arg in "$@"; do
  case "$arg" in
    --basetemp|--basetemp=*) has_basetemp=1 ;;
  esac
done

shm_dir=""
cleanup() {
  if [ -n "$shm_dir" ]; then
    rm -rf "$shm_dir"
  fi
}
trap cleanup EXIT

# On Linux (notably CI VMs), placing pytest's temporary SQLite databases on tmpfs (/dev/shm)
# avoids ext4 fsync stalls while keeping real SQLite WAL, locking, and permissions semantics.
if [ "$has_basetemp" -eq 0 ] && [ "$(uname -s)" = "Linux" ] && [ -d /dev/shm ] && [ -w /dev/shm ]; then
  shm_free_mb="$(df -Pm /dev/shm 2>/dev/null | awk 'NR==2 {print $4}')"
  case "$shm_free_mb" in
    ''|*[!0-9]*) shm_free_mb=0 ;;
  esac
  if [ "$shm_free_mb" -ge 1024 ]; then
    shm_dir="$(mktemp -d /dev/shm/chavanni-pytest.XXXXXX)"
    export TMPDIR="$shm_dir"
    extra_basetemp=("--basetemp=$shm_dir/base")
  fi
fi

workers="${CHAVANNI_PYTEST_WORKERS:-auto}"

main_rc=0
# Retain tmp_path folders only on failure so parallel agent runs do not fill /tmp or /dev/shm
# with thousands of passing tests' SQLite files.
uv run pytest -n "$workers" --dist worksteal -o tmp_path_retention_policy=failed \
  -m "not speed" ${extra_basetemp[@]+"${extra_basetemp[@]}"} "$@" || main_rc=$?

speed_rc=5
if [ "${CHAVANNI_SKIP_SPEED_TESTS:-0}" != "1" ]; then
  speed_rc=0
  # Speed tests are few and run once unsharded and serially (-n 0) so none are skipped or starved.
  CHAVANNI_PYTEST_SHARD="" uv run pytest -n 0 -o tmp_path_retention_policy=failed \
    -m speed ${extra_basetemp[@]+"${extra_basetemp[@]}"} "$@" || speed_rc=$?
fi

# Exit code 5 means "no tests collected": for targeted invocations (extra args), allow either
# phase to be empty as long as the other collected tests. Full runs (no args) require every
# enabled phase to collect and pass.
if [ "$#" -gt 0 ]; then
  if [ "$main_rc" -eq 5 ] && [ "$speed_rc" -eq 5 ]; then
    exit 5
  fi
  if [ "$main_rc" -ne 0 ] && [ "$main_rc" -ne 5 ]; then
    exit "$main_rc"
  fi
  if [ "$speed_rc" -ne 0 ] && [ "$speed_rc" -ne 5 ]; then
    exit "$speed_rc"
  fi
  exit 0
fi
if [ "$main_rc" -ne 0 ]; then
  exit "$main_rc"
fi
if [ "${CHAVANNI_SKIP_SPEED_TESTS:-0}" != "1" ] && [ "$speed_rc" -ne 0 ]; then
  exit "$speed_rc"
fi
exit 0
