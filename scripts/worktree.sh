#!/usr/bin/env bash
# Fast, parallel-safe git worktree lifecycle for humans and coding agents.
#
# Usage:
#   scripts/worktree.sh bootstrap [--build]
#   scripts/worktree.sh create <branch> [base] [--dir <path>] [--build] [--no-fetch]
#   scripts/worktree.sh pr <number> [--dir <path>] [--bootstrap] [--build]
#   scripts/worktree.sh status
#   scripts/worktree.sh clean [--apply] [--dry-run] [--all-detached] [--include-at-base]
#   scripts/worktree.sh remove <path-or-branch> [--force]
set -euo pipefail

CALLER_PWD="$(pwd -P)"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BOOTSTRAP_MARKER=".chavanni-worktree-bootstrapping"

usage() {
  cat >&2 <<'EOF'
Usage:
  scripts/worktree.sh bootstrap [--build]
  scripts/worktree.sh create <branch> [base] [--dir <path>] [--build] [--no-fetch]
  scripts/worktree.sh pr <number> [--dir <path>] [--bootstrap] [--build]
  scripts/worktree.sh status
  scripts/worktree.sh clean [--apply] [--dry-run] [--all-detached] [--include-at-base]
  scripts/worktree.sh remove <path-or-branch> [--force]
EOF
}

sanitize_name() {
  printf '%s' "$1" | tr '/: ' '---' | tr -cd 'A-Za-z0-9._-' | sed 's/^-*//; s/-*$//'
}

resolve_caller_path() {
  local raw="$1"
  case "$raw" in
    /*) printf '%s\n' "$raw" ;;
    *) printf '%s/%s\n' "$CALLER_PWD" "$raw" ;;
  esac
}

canonical_existing_dir() {
  (cd "$1" && pwd -P)
}

main_worktree_root() {
  local line
  while IFS= read -r line; do
    case "$line" in
      "worktree "*)
        printf '%s\n' "${line#worktree }"
        return 0
        ;;
    esac
  done < <(git -C "$ROOT_DIR" worktree list --porcelain)
  printf '%s\n' "$ROOT_DIR"
}

default_worktree_dir() {
  local label="$1"
  local slug
  slug="$(sanitize_name "$label")"
  if [ -z "$slug" ]; then
    slug="worktree"
  fi
  if [ -n "${CHAVANNI_WORKTREE_ROOT:-}" ]; then
    printf '%s/%s\n' "${CHAVANNI_WORKTREE_ROOT%/}" "$slug"
    return
  fi
  local main_root parent repo_name
  main_root="$(main_worktree_root)"
  parent="$(dirname "$main_root")"
  repo_name="$(basename "$main_root")"
  printf '%s/%s-wt-%s\n' "$parent" "$repo_name" "$slug"
}

run_offline_then_online() {
  # Try --offline first so warm-cache worktree bootstraps finish in ~1-2s without network calls.
  if "$@" --offline; then
    return 0
  fi
  "$@"
}

is_bootstrapping_active() {
  local marker="$1/$BOOTSTRAP_MARKER"
  if [ ! -f "$marker" ]; then
    return 1
  fi
  local pid
  pid="$(cat "$marker" 2>/dev/null || true)"
  case "$pid" in
    ''|*[!0-9]*) return 1 ;;
  esac
  kill -0 "$pid" 2>/dev/null
}

bootstrap_dir() (
  dir="$(canonical_existing_dir "$1")"
  do_build="${2:-0}"
  log_dir="$(mktemp -d "${TMPDIR:-/tmp}/chavanni-wt-boot.XXXXXX")"
  marker="$dir/$BOOTSTRAP_MARKER"
  printf '%s\n' "$$" >"$marker"

  cleanup() {
    if [ -n "${marker:-}" ]; then
      rm -f "$marker"
    fi
    if [ -n "${log_dir:-}" ]; then
      rm -rf "$log_dir"
    fi
  }
  trap cleanup EXIT

  start_s="$(date +%s)"

  py_pid=""
  if [ -f "$dir/pyproject.toml" ] && [ -f "$dir/uv.lock" ]; then
    (
      cd "$dir"
      run_offline_then_online uv sync --locked
    ) >"$log_dir/py.log" 2>&1 &
    py_pid=$!
  fi

  imap_pid=""
  if [ -f "$dir/apps/imap-cas/pyproject.toml" ]; then
    (
      cd "$dir"
      run_offline_then_online uv --directory apps/imap-cas sync --extra dev --locked
    ) >"$log_dir/imap.log" 2>&1 &
    imap_pid=$!
  fi

  fe_pid=""
  if [ -f "$dir/frontend/package.json" ]; then
    (
      cd "$dir"
      run_offline_then_online pnpm --dir frontend install --frozen-lockfile
      if [ "$do_build" -eq 1 ]; then
        pnpm --dir frontend build
      fi
    ) >"$log_dir/fe.log" 2>&1 &
    fe_pid=$!
  fi

  failed=0
  py_rc=0
  imap_rc=0
  fe_rc=0
  if [ -n "$py_pid" ]; then
    wait "$py_pid" || py_rc=$?
  fi
  if [ -n "$imap_pid" ]; then
    wait "$imap_pid" || imap_rc=$?
  fi
  if [ -n "$fe_pid" ]; then
    wait "$fe_pid" || fe_rc=$?
  fi

  if [ "$py_rc" -ne 0 ]; then
    echo "FAIL python (.venv):" >&2
    cat "$log_dir/py.log" >&2
    failed=1
  fi
  if [ "$imap_rc" -ne 0 ]; then
    echo "FAIL apps/imap-cas (.venv):" >&2
    cat "$log_dir/imap.log" >&2
    failed=1
  fi
  if [ "$fe_rc" -ne 0 ]; then
    echo "FAIL frontend (node_modules${do_build:+ + build}):" >&2
    cat "$log_dir/fe.log" >&2
    failed=1
  fi

  if [ "$failed" -ne 0 ]; then
    exit 1
  fi
  elapsed=$(( $(date +%s) - start_s ))
  echo "Bootstrapped $dir in ${elapsed}s" >&2
)

cmd_bootstrap() {
  local do_build=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --build) do_build=1 ;;
      -h|--help) usage; exit 0 ;;
      *) echo "Unknown option for bootstrap: $1" >&2; usage; exit 2 ;;
    esac
    shift
  done
  bootstrap_dir "$ROOT_DIR" "$do_build"
}

cmd_create() {
  local branch="" base="" dir="" do_build=0 no_fetch=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dir)
        shift
        [ "$#" -gt 0 ] || { echo "Missing value for --dir" >&2; exit 2; }
        dir="$1"
        ;;
      --build) do_build=1 ;;
      --no-fetch) no_fetch=1 ;;
      -h|--help) usage; exit 0 ;;
      -*) echo "Unknown option for create: $1" >&2; usage; exit 2 ;;
      *)
        if [ -z "$branch" ]; then
          branch="$1"
        elif [ -z "$base" ]; then
          base="$1"
        else
          echo "Unexpected argument: $1" >&2; usage; exit 2
        fi
        ;;
    esac
    shift
  done

  if [ -z "$branch" ]; then
    echo "ERROR: branch name is required." >&2
    usage
    exit 2
  fi

  if [ -z "$base" ]; then
    if git -C "$ROOT_DIR" remote get-url origin >/dev/null 2>&1; then
      if [ "$no_fetch" -eq 0 ]; then
        git -C "$ROOT_DIR" fetch -q origin main
      fi
      base="origin/main"
    else
      base="main"
    fi
  fi

  if [ -z "$dir" ]; then
    dir="$(default_worktree_dir "$branch")"
  else
    dir="$(resolve_caller_path "$dir")"
  fi
  if [ -e "$dir" ]; then
    echo "ERROR: target directory already exists: $dir" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$dir")"

  if git -C "$ROOT_DIR" show-ref --verify --quiet "refs/heads/$branch"; then
    git -C "$ROOT_DIR" worktree add -q "$dir" "$branch"
  else
    git -C "$ROOT_DIR" worktree add -q --no-track -b "$branch" "$dir" "$base"
  fi

  dir="$(canonical_existing_dir "$dir")"
  bootstrap_dir "$dir" "$do_build"
  printf '%s\n' "$dir"
}

cmd_pr() (
  pr_num=""
  dir=""
  do_bootstrap=0
  do_build=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dir)
        shift
        [ "$#" -gt 0 ] || { echo "Missing value for --dir" >&2; exit 2; }
        dir="$1"
        ;;
      --bootstrap) do_bootstrap=1 ;;
      --build)
        do_bootstrap=1
        do_build=1
        ;;
      -h|--help) usage; exit 0 ;;
      -*) echo "Unknown option for pr: $1" >&2; usage; exit 2 ;;
      *)
        if [ -z "$pr_num" ]; then
          pr_num="$1"
        else
          echo "Unexpected argument: $1" >&2; usage; exit 2
        fi
        ;;
    esac
    shift
  done

  case "$pr_num" in
    ''|*[!0-9]*) echo "ERROR: PR number must be an integer." >&2; exit 2 ;;
  esac

  if [ -z "$dir" ]; then
    dir="$(default_worktree_dir "pr-$pr_num")"
  else
    dir="$(resolve_caller_path "$dir")"
  fi
  if [ -e "$dir" ]; then
    echo "ERROR: target directory already exists: $dir" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$dir")"

  # Fetch into a dedicated per-invocation ref so concurrent `pr` checkouts never race on FETCH_HEAD.
  tmp_ref="refs/chavanni-pr-review/pr-${pr_num}-$$"
  cleanup_ref() {
    git -C "$ROOT_DIR" update-ref -d "$tmp_ref" 2>/dev/null || true
  }
  trap cleanup_ref EXIT

  git -C "$ROOT_DIR" fetch -q origin "+refs/pull/${pr_num}/head:${tmp_ref}"
  sha="$(git -C "$ROOT_DIR" rev-parse --verify "${tmp_ref}^{commit}")"
  git -C "$ROOT_DIR" worktree add -q --detach "$dir" "$sha"
  dir="$(canonical_existing_dir "$dir")"

  if [ "$do_bootstrap" -eq 1 ]; then
    bootstrap_dir "$dir" "$do_build"
  else
    echo "Checked out PR #$pr_num at $sha (dependencies not installed; inspect the diff first, then run ./scripts/worktree.sh bootstrap or pass --bootstrap)" >&2
  fi
  printf '%s\n' "$dir"
)

cmd_status() {
  local wt="" branch="" head="" detached=0
  emit_row() {
    [ -n "$wt" ] || return 0
    local state="missing" venv="-" imap="-" nm="-" st="-"
    if [ -d "$wt" ]; then
      local status_out=""
      if ! status_out="$(git -C "$wt" status --porcelain 2>/dev/null)"; then
        state="error"
      elif [ -n "$status_out" ]; then
        state="dirty"
      elif is_bootstrapping_active "$wt"; then
        state="booting"
      else
        state="clean"
      fi
      [ -d "$wt/.venv" ] && venv="py"
      [ -d "$wt/apps/imap-cas/.venv" ] && imap="imap"
      [ -d "$wt/frontend/node_modules" ] && nm="fe"
      [ -f "$wt/src/chavanni/web/static/index.html" ] && st="built"
    fi
    local ref="$branch"
    if [ "$detached" -eq 1 ] || [ -z "$ref" ]; then
      ref="detached@${head:0:8}"
    fi
    printf '%-7s %-28s [%s %s %s %s] %s\n' "$state" "$ref" "$venv" "$imap" "$nm" "$st" "$wt"
  }

  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      "worktree "*)
        emit_row
        wt="${line#worktree }"
        branch=""
        head=""
        detached=0
        ;;
      "HEAD "*) head="${line#HEAD }" ;;
      "branch refs/heads/"*) branch="${line#branch refs/heads/}" ;;
      "detached") detached=1 ;;
    esac
  done < <(git -C "$ROOT_DIR" worktree list --porcelain)
  emit_row
}

cmd_clean() {
  # Preview-only by default so parallel agents never accidentally remove a sibling worktree.
  local apply=0 all_detached=0 include_at_base=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --apply) apply=1 ;;
      --dry-run) apply=0 ;;
      --all-detached) all_detached=1 ;;
      --include-at-base) include_at_base=1 ;;
      -h|--help) usage; exit 0 ;;
      *) echo "Unknown option for clean: $1" >&2; usage; exit 2 ;;
    esac
    shift
  done

  if [ "$apply" -eq 1 ]; then
    git -C "$ROOT_DIR" worktree prune
  fi

  local base_ref="" base_rev="" base_first_parents=""
  if git -C "$ROOT_DIR" show-ref --verify --quiet refs/remotes/origin/main; then
    base_ref="origin/main"
  elif git -C "$ROOT_DIR" show-ref --verify --quiet refs/heads/main; then
    base_ref="main"
  fi
  if [ -n "$base_ref" ]; then
    # Snapshot the base ref to an immutable SHA so a concurrent fetch cannot skew ancestry vs
    # first-parent checks mid-run.
    base_rev="$(git -C "$ROOT_DIR" rev-parse --verify "${base_ref}^{commit}")"
    base_first_parents=$'\n'"$(git -C "$ROOT_DIR" rev-list --first-parent "$base_rev")"$'\n'
  fi

  is_on_base_first_parent() {
    [ -n "$base_rev" ] || return 1
    case "$base_first_parents" in
      *$'\n'"$1"$'\n'*) return 0 ;;
    esac
    return 1
  }

  local current_wt main_wt=""
  current_wt="$(canonical_existing_dir "$ROOT_DIR")"

  local wt="" branch="" head="" detached=0 locked=0
  process_wt() {
    [ -n "$wt" ] || return 0
    local real_wt="$wt"
    if [ -d "$wt" ]; then
      real_wt="$(canonical_existing_dir "$wt")"
    fi
    if [ -z "$main_wt" ]; then
      main_wt="$real_wt"
      return 0
    fi
    if [ "$real_wt" = "$current_wt" ]; then
      echo "skip (current): $wt"
      return 0
    fi
    if [ "$locked" -eq 1 ]; then
      echo "skip (locked): $wt"
      return 0
    fi
    if [ ! -d "$wt" ]; then
      echo "pruneable (missing): $wt"
      return 0
    fi
    if is_bootstrapping_active "$wt"; then
      echo "skip (bootstrapping): $wt"
      return 0
    fi
    local status_out=""
    if ! status_out="$(git -C "$wt" status --porcelain 2>/dev/null)"; then
      echo "skip (git status failed): $wt"
      return 0
    fi
    if [ -n "$status_out" ]; then
      echo "skip (dirty): $wt"
      return 0
    fi

    local removable=0 reason=""
    if [ "$detached" -eq 1 ]; then
      if [ "$all_detached" -eq 1 ]; then
        removable=1
        reason="detached"
      elif [ -n "$base_rev" ] && ! is_on_base_first_parent "$head" && git -C "$ROOT_DIR" merge-base --is-ancestor "$head" "$base_rev" 2>/dev/null; then
        removable=1
        reason="detached+merged"
      else
        echo "skip (detached; pass --all-detached to remove): $wt"
        return 0
      fi
    elif [ -n "$base_rev" ] && is_on_base_first_parent "$head"; then
      if [ "$include_at_base" -eq 1 ]; then
        removable=1
        reason="on $base_ref"
      else
        echo "skip (no branch commits beyond $base_ref; pass --include-at-base or use remove): $wt"
        return 0
      fi
    elif [ -n "$base_rev" ] && git -C "$ROOT_DIR" merge-base --is-ancestor "$head" "$base_rev" 2>/dev/null; then
      removable=1
      reason="merged into $base_ref"
    else
      echo "skip (unmerged branch $branch): $wt"
      return 0
    fi

    if [ "$removable" -eq 1 ]; then
      if [ "$apply" -eq 0 ]; then
        echo "would remove ($reason): $wt"
      else
        git -C "$ROOT_DIR" worktree remove "$wt"
        echo "removed ($reason): $wt"
      fi
    fi
  }

  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      "worktree "*)
        process_wt
        wt="${line#worktree }"
        branch=""
        head=""
        detached=0
        locked=0
        ;;
      "HEAD "*) head="${line#HEAD }" ;;
      "branch refs/heads/"*) branch="${line#branch refs/heads/}" ;;
      "detached") detached=1 ;;
      "locked"*) locked=1 ;;
    esac
  done < <(git -C "$ROOT_DIR" worktree list --porcelain)
  process_wt
}

cmd_remove() {
  local target="" force=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --force) force=1 ;;
      -h|--help) usage; exit 0 ;;
      -*) echo "Unknown option for remove: $1" >&2; usage; exit 2 ;;
      *)
        if [ -z "$target" ]; then
          target="$1"
        else
          echo "Unexpected argument: $1" >&2; usage; exit 2
        fi
        ;;
    esac
    shift
  done

  if [ -z "$target" ]; then
    echo "ERROR: worktree path or branch name is required." >&2
    usage
    exit 2
  fi

  local resolved_target=""
  local candidate_path
  candidate_path="$(resolve_caller_path "$target")"
  if [ -d "$candidate_path" ]; then
    resolved_target="$(canonical_existing_dir "$candidate_path")"
  fi

  local current_wt main_wt=""
  current_wt="$(canonical_existing_dir "$ROOT_DIR")"

  local wt="" branch=""
  local matches=()
  check_match() {
    [ -n "$wt" ] || return 0
    local real_wt="$wt"
    if [ -d "$wt" ]; then
      real_wt="$(canonical_existing_dir "$wt")"
    fi
    if [ -z "$main_wt" ]; then
      main_wt="$real_wt"
      return 0
    fi
    if { [ -n "$resolved_target" ] && [ "$real_wt" = "$resolved_target" ]; } || [ "$wt" = "$target" ] || [ "$branch" = "$target" ]; then
      matches+=("$wt")
    fi
  }

  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      "worktree "*)
        check_match
        wt="${line#worktree }"
        branch=""
        ;;
      "branch refs/heads/"*) branch="${line#branch refs/heads/}" ;;
    esac
  done < <(git -C "$ROOT_DIR" worktree list --porcelain)
  check_match

  if [ "${#matches[@]}" -eq 0 ]; then
    echo "ERROR: no secondary worktree matches '$target'." >&2
    exit 1
  fi
  if [ "${#matches[@]}" -gt 1 ]; then
    echo "ERROR: '$target' matches multiple worktrees; pass an exact path:" >&2
    local m
    for m in "${matches[@]}"; do
      echo "  $m" >&2
    done
    exit 1
  fi
  local matched="${matches[0]}"

  local real_matched="$matched"
  if [ -d "$matched" ]; then
    real_matched="$(canonical_existing_dir "$matched")"
  fi
  if [ "$real_matched" = "$current_wt" ]; then
    echo "ERROR: refusing to remove the current worktree: $matched" >&2
    exit 1
  fi
  if [ -d "$matched" ] && is_bootstrapping_active "$matched" && [ "$force" -eq 0 ]; then
    echo "ERROR: worktree is actively bootstrapping: $matched" >&2
    exit 1
  fi

  if [ "$force" -eq 1 ]; then
    git -C "$ROOT_DIR" worktree remove --force "$matched"
  else
    git -C "$ROOT_DIR" worktree remove "$matched"
  fi
  echo "removed: $matched"
}

SUBCMD="${1:-}"
if [ "$#" -gt 0 ]; then
  shift
fi

case "$SUBCMD" in
  bootstrap) cmd_bootstrap "$@" ;;
  create) cmd_create "$@" ;;
  pr) cmd_pr "$@" ;;
  status) cmd_status "$@" ;;
  clean) cmd_clean "$@" ;;
  remove) cmd_remove "$@" ;;
  -h|--help|"") usage; [ -n "$SUBCMD" ] && exit 0 || exit 2 ;;
  *) echo "Unknown command: $SUBCMD" >&2; usage; exit 2 ;;
esac
