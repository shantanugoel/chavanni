#!/usr/bin/env bash
# Every check, or one part of it. CI runs the parts side by side.
# Usage: scripts/check.sh [all|static|python|browser|docs] [extra-args...]
#
# Environment knobs:
#   CHAVANNI_CHECK_VERBOSE=1   print passing lane logs too (failing lanes always print full logs)
#   CHAVANNI_PYTEST_WORKERS    override xdist worker count passed to scripts/pytest.sh
#   PLAYWRIGHT_WORKERS         override Playwright worker count
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

require_frontend_deps() {
  if [ ! -x "./frontend/node_modules/.bin/openapi-typescript" ] || [ ! -d "./frontend/node_modules" ]; then
    echo "ERROR: frontend dependencies are missing in $ROOT_DIR." >&2
    echo "Run: ./scripts/worktree.sh bootstrap" >&2
    exit 1
  fi
}

check_privacy() {
  echo "==> Scanning tracked files for PANs, home-folder paths and private hostnames..."
  uv run python scripts/check_private_data.py
}

check_openapi() (
  echo "==> Checking OpenAPI TypeScript schema drift..."
  tmp_dir="$(mktemp -d "${TMPDIR:-/tmp}/chavanni-openapi.XXXXXX")"
  cleanup() {
    if [ -n "${tmp_dir:-}" ]; then
      rm -rf "$tmp_dir"
    fi
  }
  trap cleanup EXIT

  tmp_openapi="$tmp_dir/openapi.json"
  tmp_types="$tmp_dir/schema.d.ts"

  uv run chavanni export-openapi --output "$tmp_openapi" &&
    ./frontend/node_modules/.bin/openapi-typescript "$tmp_openapi" -o "$tmp_types"

  if [ ! -f frontend/src/api/schema.d.ts ]; then
    echo "ERROR: frontend/src/api/schema.d.ts missing"
    exit 1
  fi

  if ! diff -u frontend/src/api/schema.d.ts "$tmp_types"; then
    echo "ERROR: OpenAPI TypeScript types drifted. Run:"
    echo "  ./scripts/update-openapi.sh"
    exit 1
  fi
)

build_frontend() {
  echo "==> Building the frontend..."
  pnpm --dir frontend build
}

check_build_and_size() {
  build_frontend &&
    echo "==> Checking first-page JavaScript size..." &&
    node scripts/check_frontend_size.mjs
}

# Run named lanes in parallel inside a subshell, buffering each lane's output so concurrent lanes
# never interleave and measuring each lane's own wall-clock time accurately.
# Note: each lane runs directly (never on the left of `||`) so `set -euo pipefail` stays active
# throughout multi-command lane functions.
# Usage: run_lanes <name1> <fn1> <name2> <fn2> ...
run_lanes() (
  log_dir="$(mktemp -d "${TMPDIR:-/tmp}/chavanni-check.XXXXXX")"
  cleanup() {
    if [ -n "${log_dir:-}" ]; then
      rm -rf "$log_dir"
    fi
  }
  trap cleanup EXIT

  names=()
  pids=()
  idx=0

  while [ "$#" -ge 2 ]; do
    name="$1"
    fn="$2"
    shift 2
    names+=("$name")
    (
      t0="$(date +%s)"
      record_time() {
        local rc=$?
        echo $(( $(date +%s) - t0 )) >"$log_dir/$idx.time"
        exit "$rc"
      }
      trap record_time EXIT
      "$fn"
    ) >"$log_dir/$idx.log" 2>&1 &
    pids+=("$!")
    idx=$((idx + 1))
  done

  failed=0
  i=0
  while [ "$i" -lt "${#pids[@]}" ]; do
    rc=0
    wait "${pids[$i]}" || rc=$?
    elapsed="$(cat "$log_dir/$i.time" 2>/dev/null || echo "?")"
    if [ "$rc" -eq 0 ]; then
      printf '  ok   %-14s (%ss)\n' "${names[$i]}" "$elapsed"
      if [ "${CHAVANNI_CHECK_VERBOSE:-0}" = "1" ]; then
        cat "$log_dir/$i.log"
      fi
    else
      printf '  FAIL %-14s (%ss, exit %s)\n' "${names[$i]}" "$elapsed" "$rc" >&2
      echo "--- ${names[$i]} output ---" >&2
      cat "$log_dir/$i.log" >&2
      echo "--- end ${names[$i]} ---" >&2
      failed=1
    fi
    i=$((i + 1))
  done

  exit "$failed"
)

lane_ruff() { uv run ruff check src tests apps/imap-cas; }
lane_imap_cas() { uv --directory apps/imap-cas run --extra dev pytest -q; }
lane_dead_python() { uv run python scripts/check_dead_code.py; }
lane_copies() { uv run python scripts/check_copied_functions.py; }
lane_hidden_errors() { uv run python scripts/check_hidden_errors.py; }
lane_dead_frontend() { pnpm --dir frontend unused; }
lane_typecheck() { pnpm --dir frontend typecheck; }
lane_vitest() { pnpm --dir frontend test; }
lane_pytest_main() { CHAVANNI_SKIP_SPEED_TESTS=1 ./scripts/pytest.sh; }
lane_playwright() { pnpm --dir frontend exec playwright test; }

check_static() {
  require_frontend_deps
  echo "==> Running static checks in parallel..."
  run_lanes \
    ruff lane_ruff \
    privacy check_privacy \
    dead-python lane_dead_python \
    copies lane_copies \
    dead-frontend lane_dead_frontend \
    hidden-errors lane_hidden_errors \
    imap-cas lane_imap_cas \
    openapi check_openapi \
    typecheck lane_typecheck \
    vitest lane_vitest \
    build+size check_build_and_size
}

check_python() {
  echo "==> Running pytest..."
  ./scripts/pytest.sh "$@"
}

# Needs a built frontend. Pass --no-build as the first arg to reuse an existing build.
check_browser() {
  require_frontend_deps
  local do_build=1
  if [ "${1:-}" = "--no-build" ]; then
    do_build=0
    shift
  fi
  if [ "$do_build" -eq 1 ]; then
    build_frontend
  elif [ ! -f src/chavanni/web/static/index.html ]; then
    echo "ERROR: --no-build was passed, but src/chavanni/web/static/index.html is missing." >&2
    exit 1
  fi
  echo "==> Running browser tests..."
  pnpm --dir frontend exec playwright test "$@"
}

# Full local check suite: static checks in parallel (building the frontend), then pytest
# (non-speed) and Playwright browser tests side by side, then speed tests alone at the end.
check_all() {
  check_static

  echo "==> Running pytest (non-speed) and browser tests in parallel..."
  run_lanes \
    pytest lane_pytest_main \
    browser lane_playwright

  if [ "${CHAVANNI_SKIP_SPEED_TESTS:-0}" != "1" ]; then
    echo "==> Running speed tests alone..."
    CHAVANNI_PYTEST_SHARD="" uv run pytest -n 0 -o tmp_path_retention_policy=failed -m speed
  fi
}

# What a docs change can break: the privacy scan, and the tax tests that read docs/tax-rules.md.
check_docs() {
  check_privacy
  echo "==> Running the tax tests..."
  # Not the speed tests: a docs change can't slow the code, and beside other tests they time out.
  uv run pytest -n "${CHAVANNI_PYTEST_WORKERS:-auto}" --dist worksteal \
    -o tmp_path_retention_policy=failed -m "not speed" tests/tax
}

PART="${1:-all}"
if [ "$#" -gt 0 ]; then
  shift
fi

case "$PART" in
  all) check_all ;;
  static) check_static ;;
  python) check_python "$@" ;;
  browser) check_browser "$@" ;;
  docs) check_docs ;;
  *)
    echo "Usage: scripts/check.sh [all|static|python|browser|docs] [extra-args...]" >&2
    exit 2
    ;;
esac

echo "==> All checks passed!"
