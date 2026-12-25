#!/usr/bin/env bash
# Start an isolated throwaway Chavanni web server on an ephemeral free port with temporary data,
# config, and home folders. Strips inherited CHAVANNI_* overrides, disables scheduled background
# feeds by default (no unexpected network calls), never collides on port 8765, and only stops its
# own server process on exit (never pkill).
#
# Usage:
#   scripts/throwaway.sh [--seed-demo] [--build] [--enable-scheduler] [--host 127.0.0.1] [--port <n>] [--keep] [-- <cmd...>]
#
# When a command follows `--`, it runs with CHAVANNI_URL, CHAVANNI_PORT, CHAVANNI_SESSION_ID,
# CHAVANNI_DATA_DIR, CHAVANNI_CONFIG_DIR, HOME, XDG_DATA_HOME, XDG_CONFIG_HOME,
# CHAVANNI_COOKIE_SECURE=0, and CHAVANNI_NO_UPDATE_CHECK=1 exported, then stops the server and
# removes the temporary folders. Without `--`, prints those variables and stays running until
# Ctrl-C / SIGTERM.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

usage() {
  cat >&2 <<'EOF'
Usage: scripts/throwaway.sh [--seed-demo] [--build] [--enable-scheduler] [--host 127.0.0.1] [--port <n>] [--keep] [-- <cmd...>]
EOF
}

SEED_DEMO=0
DO_BUILD=0
ENABLE_SCHEDULER=0
HOST="127.0.0.1"
EXPLICIT_PORT=""
KEEP=0
CMD_ARGS=()

while [ "$#" -gt 0 ]; do
  case "$1" in
    --seed-demo) SEED_DEMO=1 ;;
    --build) DO_BUILD=1 ;;
    --enable-scheduler) ENABLE_SCHEDULER=1 ;;
    --host)
      shift
      [ "$#" -gt 0 ] || { echo "Missing value for --host" >&2; exit 2; }
      HOST="$1"
      ;;
    --port)
      shift
      [ "$#" -gt 0 ] || { echo "Missing value for --port" >&2; exit 2; }
      EXPLICIT_PORT="$1"
      ;;
    --keep) KEEP=1 ;;
    -h|--help) usage; exit 0 ;;
    --)
      shift
      CMD_ARGS=("$@")
      break
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage
      exit 2
      ;;
  esac
  shift
done

if [ "$DO_BUILD" -eq 1 ]; then
  pnpm --dir frontend build >&2
fi

# Clear inherited CHAVANNI_* overrides so a shell's real ledger/origin/RP/proxy settings never leak
# into the throwaway instance (matching frontend/e2e/fixtures.ts).
while IFS= read -r var; do
  if [ -n "$var" ]; then
    unset "$var"
  fi
done < <(compgen -v CHAVANNI_ || true)

if [ -x "$ROOT_DIR/.venv/bin/chavanni" ]; then
  CHAVANNI_BIN=("$ROOT_DIR/.venv/bin/chavanni")
  PYTHON_BIN=("$ROOT_DIR/.venv/bin/python")
else
  CHAVANNI_BIN=(uv run chavanni)
  PYTHON_BIN=(uv run python)
fi

pick_free_port() {
  "${PYTHON_BIN[@]}" - "$HOST" <<'PY'
import socket, sys
host = sys.argv[1]
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind((host, 0))
    print(s.getsockname()[1])
PY
}

TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/chavanni-throwaway.XXXXXX")"
WEB_PID=""
CHILD_PID=""

cleanup() {
  if [ -n "$CHILD_PID" ]; then
    kill "$CHILD_PID" 2>/dev/null || true
    wait "$CHILD_PID" 2>/dev/null || true
    CHILD_PID=""
  fi
  if [ -n "$WEB_PID" ]; then
    kill "$WEB_PID" 2>/dev/null || true
    wait "$WEB_PID" 2>/dev/null || true
    WEB_PID=""
  fi
  if [ "$KEEP" -eq 0 ] && [ -n "$TEMP_ROOT" ]; then
    rm -rf "$TEMP_ROOT"
  fi
}

on_signal() {
  local sig="$1"
  local code="$2"
  if [ -n "$CHILD_PID" ]; then
    kill "-$sig" "$CHILD_PID" 2>/dev/null || true
  fi
  if [ -n "$WEB_PID" ]; then
    kill "-$sig" "$WEB_PID" 2>/dev/null || true
  fi
  exit "$code"
}

trap cleanup EXIT
trap 'on_signal INT 130' INT
trap 'on_signal TERM 143' TERM

export CHAVANNI_DATA_DIR="$TEMP_ROOT/data"
export CHAVANNI_CONFIG_DIR="$TEMP_ROOT/config"
export HOME="$TEMP_ROOT/home"
export XDG_DATA_HOME="$TEMP_ROOT/xdg-data"
export XDG_CONFIG_HOME="$TEMP_ROOT/xdg-config"
export CHAVANNI_COOKIE_SECURE="0"
export CHAVANNI_NO_UPDATE_CHECK="1"
mkdir -m 0700 "$CHAVANNI_DATA_DIR" "$CHAVANNI_CONFIG_DIR" "$HOME" "$XDG_DATA_HOME" "$XDG_CONFIG_HOME"

"${CHAVANNI_BIN[@]}" migrate --yes >/dev/null
if [ "$SEED_DEMO" -eq 1 ]; then
  "${CHAVANNI_BIN[@]}" seed-demo >/dev/null
fi
if [ "$ENABLE_SCHEDULER" -eq 0 ]; then
  # Disable scheduled background feeds so throwaway runs never trigger unexpected network requests.
  "${PYTHON_BIN[@]}" - <<'PY'
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.scheduler import SCHEDULED_JOBS, scheduler_setting_keys
from chavanni.core.settings import set_app_settings

cfg = Config.load()
conn = connect_rw(cfg.db_path)
try:
    set_app_settings(conn, {scheduler_setting_keys(spec)[0]: "false" for spec in SCHEDULED_JOBS})
finally:
    conn.close()
PY
fi

SESSION_ID="$("${CHAVANNI_BIN[@]}" auth create-session --id | tail -n 1)"

PORT=""
URL=""
ready=0
max_attempts=3
if [ -n "$EXPLICIT_PORT" ]; then
  max_attempts=1
fi

attempt=1
while [ "$attempt" -le "$max_attempts" ]; do
  if [ -n "$EXPLICIT_PORT" ]; then
    PORT="$EXPLICIT_PORT"
  else
    PORT="$(pick_free_port)"
  fi
  URL="http://${HOST}:${PORT}"
  "${CHAVANNI_BIN[@]}" web --host "$HOST" --port "$PORT" >"$TEMP_ROOT/web.log" 2>&1 &
  WEB_PID=$!

  for _ in $(seq 1 150); do
    if ! kill -0 "$WEB_PID" 2>/dev/null; then
      break
    fi
    body="$(curl -sf --noproxy '*' --connect-timeout 1 --max-time 2 \
      -H "Cookie: chavanni_session=${SESSION_ID}" "${URL}/api/auth/status" 2>/dev/null || true)"
    case "$body" in
      *'"authenticated":true'*)
        ready=1
        break
        ;;
    esac
    sleep 0.1
  done

  if [ "$ready" -eq 1 ]; then
    break
  fi
  kill "$WEB_PID" 2>/dev/null || true
  wait "$WEB_PID" 2>/dev/null || true
  WEB_PID=""
  if [ "$attempt" -lt "$max_attempts" ] && grep -qiE "address already in use|port .* in use|EADDRINUSE" "$TEMP_ROOT/web.log" 2>/dev/null; then
    attempt=$((attempt + 1))
    continue
  fi
  break
done

if [ "$ready" -ne 1 ]; then
  echo "ERROR: chavanni web failed to become ready at $URL" >&2
  cat "$TEMP_ROOT/web.log" >&2 || true
  exit 1
fi

export CHAVANNI_URL="$URL"
export CHAVANNI_PORT="$PORT"
export CHAVANNI_SESSION_ID="$SESSION_ID"

if [ "${#CMD_ARGS[@]}" -gt 0 ]; then
  rc=0
  "${CMD_ARGS[@]}" &
  CHILD_PID=$!
  wait "$CHILD_PID" || rc=$?
  CHILD_PID=""
  exit "$rc"
fi

cat <<EOF
CHAVANNI_URL=$CHAVANNI_URL
CHAVANNI_PORT=$CHAVANNI_PORT
CHAVANNI_SESSION_ID=$CHAVANNI_SESSION_ID
CHAVANNI_DATA_DIR=$CHAVANNI_DATA_DIR
CHAVANNI_CONFIG_DIR=$CHAVANNI_CONFIG_DIR
CHAVANNI_PID=$WEB_PID
EOF

wait "$WEB_PID"
