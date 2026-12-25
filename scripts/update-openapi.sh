#!/usr/bin/env bash
# Regenerate frontend/src/api/schema.d.ts from the live FastAPI OpenAPI schema using
# isolated temp files and an atomic rename, so parallel worktrees never collide on /tmp.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

OPENAPI_TS="./frontend/node_modules/.bin/openapi-typescript"
if [ ! -x "$OPENAPI_TS" ]; then
  echo "ERROR: $OPENAPI_TS is missing. Run: ./scripts/worktree.sh bootstrap" >&2
  exit 1
fi

tmp_dir="$(mktemp -d "${TMPDIR:-/tmp}/chavanni-openapi.XXXXXX")"
tmp_types="$(mktemp "$ROOT_DIR/frontend/src/api/.schema.XXXXXX")"
cleanup() {
  rm -rf "$tmp_dir"
  rm -f "$tmp_types"
}
trap cleanup EXIT

tmp_openapi="$tmp_dir/openapi.json"
uv run chavanni export-openapi --output "$tmp_openapi"
"$OPENAPI_TS" "$tmp_openapi" -o "$tmp_types"
chmod 0644 "$tmp_types"
mv -f "$tmp_types" "$ROOT_DIR/frontend/src/api/schema.d.ts"
echo "Updated frontend/src/api/schema.d.ts"
