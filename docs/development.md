# Development & verification

What to propose, and what a PR needs, is in [Contributing](../CONTRIBUTING.md).

## Set up

Install the [direct-install requirements](getting-started.md#requirements-source--docker-installs), then:

```bash
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend test:e2e:install
pnpm --dir frontend build
```

## Worktrees

When running multiple branches or coding agents side by side, give each task its own worktree instead of sharing the main checkout. Use **T3 Code worktree isolation** if available (`t3_worktree_handoff`, `delegate_task(..., isolation="worktree")`, or `t3_thread_launch` with `workspaceStrategy`); otherwise create a worktree directly with `git worktree add` in your preferred location. Then use `scripts/worktree.sh` to sync dependencies and manage cleanup:

```bash
./scripts/worktree.sh bootstrap [--build]            # sync .venv, apps/imap-cas/.venv and frontend/node_modules in parallel
./scripts/worktree.sh status                         # list worktrees, dirty state and installed deps
./scripts/worktree.sh clean [--apply] [--all-detached]  # preview (or with --apply, remove) clean merged worktrees
./scripts/worktree.sh remove <path-or-branch>        # remove one finished secondary worktree explicitly
```

`bootstrap` tries `--offline` first against your local `uv` and `pnpm` caches (about 2 seconds on a warm machine) and falls back to online sync only on cache misses. `clean` is preview-only by default and skips fresh branches sitting at `origin/main` so parallel agents do not remove each other's new worktrees. `.gitattributes` sets `CHANGELOG.md merge=union` so parallel branches appending under `[Unreleased]` merge cleanly locally (review `git diff CHANGELOG.md` after merging in case two branches edited the same existing line).

## Run it on throwaway data

`chavanni` uses your real ledger by default, and `chavanni start` upgrades it to the branch's database version. To spin up an isolated server on a free ephemeral port with temporary data/config folders and automatic cleanup of only its own PID (safe for parallel runs, with no hardcoded port `8765` or `pkill`):

```bash
./scripts/throwaway.sh --seed-demo                   # stay attached; prints CHAVANNI_URL and CHAVANNI_SESSION_ID
./scripts/throwaway.sh --seed-demo -- sh -c 'curl -sf "$CHAVANNI_URL/api/health"'
```

Or run `chavanni start` directly with both throwaway folders set (reusing the same two in any other terminal) and choose **Explore with sample data** for screenshots:

```bash
export CHAVANNI_DATA_DIR="$(mktemp -d)" CHAVANNI_CONFIG_DIR="$(mktemp -d)"
uv run chavanni start
```

## Run the checks

While working, run only the tests near your change (use `./scripts/pytest.sh` instead of bare `uv run pytest` for multi-file or full Python runs so pytest runs in parallel):

```bash
./scripts/check.sh static                                    # parallel ruff, privacy, unused code, copies, imap-cas, OpenAPI, tsc, Vitest, build + size
./scripts/pytest.sh tests/tax                                # parallel pytest (set CHAVANNI_PYTEST_WORKERS=4 if running side by side)
pnpm --dir frontend exec vitest run src/lib
./scripts/check.sh browser e2e/review-queue.spec.ts          # pass --no-build as first arg to reuse a fresh build
./scripts/update-openapi.sh                                  # regenerate frontend/src/api/schema.d.ts safely
```

The static checks fail on code nothing uses, copied functions and hidden errors, so they don't pile up:

- **Python code nothing uses** (`scripts/check_dead_code.py`): delete it. Code only tests use counts as unused. If a library or a name in a string calls it, add `# noqa: V103 -- why` with the code from the output.
- **Copied Python functions** (`scripts/check_copied_functions.py`): keep one copy and import it. Shared test helpers go in `tests/support/`. After removing an old copy from `tests/`, run it with `--shrink`.
- **Hidden Python errors** (`scripts/check_hidden_errors.py`): code that catches a database error, or any error at all, must raise, log or use it, or say in a comment there why losing it is safe.
- **Unused Python parameters** (ruff's `ARG` rules): remove them. If a caller needs the shape, start the name with `_`, or add `# noqa: ARG001 -- why` where a framework reads it.
- **Frontend files, exports and packages nothing uses** (`pnpm --dir frontend unused`): delete them. Mark a deliberate export `/** @public why */`; list a package that only a script uses in `frontend/knip.jsonc`.

Before opening a PR, run the full check suite — static checks in parallel, then non-speed pytest and Playwright browser tests side by side, then speed tests alone:

```bash
./scripts/check.sh
```

`pnpm --dir frontend build` stages Vite's output into a sibling temporary directory and replaces `src/chavanni/web/static` via two instant same-filesystem renames under an ownership-checked swap lock, keeping the previous build intact if Vite fails and avoiding the multi-second empty-directory window of `emptyOutDir`.

## Frontend commands

```bash
pnpm --dir frontend dev                # Vite dev server (proxies /api to http://127.0.0.1:8765)
pnpm --dir frontend test               # Vitest component and helper tests
pnpm --dir frontend test:e2e           # build, then Playwright browser tests
pnpm --dir frontend test:e2e:install   # install Chromium into the Playwright cache if missing
pnpm --dir frontend build && node scripts/check_frontend_size.mjs  # first-page size check (limit 250 KB)
```

When running the Vite dev server alongside a backend on a non-default port or host, override the `/api` proxy target with `CHAVANNI_API_URL` (for example `CHAVANNI_API_URL=http://127.0.0.1:9000 pnpm --dir frontend dev`) or `CHAVANNI_API_PORT` (for example `CHAVANNI_API_PORT=9000 pnpm --dir frontend dev`). If `/api` requests return HTTP `501` (Not Implemented), another local server (such as `python3 -m http.server`) is likely listening on port `8765` instead of Chavanni; stop that process or point the proxy at Chavanni using one of those variables.

Browser tests start their own servers on free ports and use temporary databases under temporary `CHAVANNI_DATA_DIR`, `CHAVANNI_CONFIG_DIR`, `HOME`, and XDG folders. Coverage includes:

- Shared servers for an empty database, one PAN, two PANs, and the journey dataset; every page is checked in each.
- Sample mode opened in two tabs, checked for no outside requests, and left in one click.
- Phone layout at 360, 390, 768, and 1280 px for sideways scrolling or protruding elements.
- Axe (`@axe-core/playwright`, development dependency only) on every page and tab in light and dark themes, plus open panels, dialogs, menus, popups, and forms, failing on serious or critical findings.
- Keyboard-only statement import, phone holding cards, focus handling, command palette, and pop-up notes.
- Child Python processes block and record outside network calls; tests never touch your real data folder or call AMFI, NSE, or Yahoo.

The size check counts both first-page route chunks (`AuthScreen` and `OverviewPage`) and their static imports/preloads, not dynamically loaded pages or ECharts.

## Test policy

Tests assert behaviour, data, privacy, and accessibility contracts. Do not pin prose, docs wording, comments, source strings, or CSS class names unless that wording or format is the product (for example the tax disclaimer, privacy masks, or export/status codes). Locate UI through roles, labels, URLs, and stable `data-testid` hooks rather than copy.

## Privacy scan

`scripts/check_private_data.py` fails if any git-tracked file contains:

- PAN-shaped text in any case, including glued to other letters/digits, other than allow-listed made-up sample PANs
- a home-folder path (`/home/<user>/`, `/Users/<user>/`)
- a private hostname or address (`.lan`, `.local`, `.internal`, `.home.arpa`, `.ts.net`, RFC 1918, and Tailscale IPs)

Findings are printed masked. Sample PANs, public hosts, and skipped files go in `scripts/privacy-allowlist.txt`; a line can carry `privacy-scan: allow`. Pass `--include-untracked` to scan new untracked (non-ignored) files before staging them. A personal domain the scan cannot recognise can be listed as a regular expression in the untracked file `.git/info/private-patterns`. Binary files (a NUL byte in the first 8 KB: PDF, XLSX, images, UTF-16 text) are skipped, so do not rely on this to protect committed statements.

## CI

GitHub Actions (`.github/workflows/ci.yml`) runs the parts of `scripts/check.sh` side by side, plus direct and Docker fresh-install checks, on every pull request and push to `main`. The full Python suite runs sharded in `TZ=UTC` (with speed tests run once unsharded); `TZ=Asia/Kolkata` runs the full suite on `main` and releases and the clock/core/feeds/MCP/web/column-mapping subset on pull requests, while Playwright shards run across both timezones. You can run one part locally with `./scripts/check.sh static`, `python`, `browser` or `docs`.

A pull request that changes only `docs/`, top-level `.md` files (except `README.md` and `THIRD_PARTY_NOTICES.md`, which are build inputs), or the issue and PR templates runs just the `docs` part. Test-only pull requests whose changed files are all ignored by `.dockerignore` skip the redundant Docker image rebuild. `main` requires a single check, **CI passed**, which fails unless every job that should have run passed. **Author checklist** runs separately on outside contributors' pull requests and fails until they tick "I've tested this change myself" in the description.

Pull requests also get GitHub's dependency review, which fails when one adds a package version with a known high or critical vulnerability.

Pin every action to a full commit SHA with its version in a comment (`uses: owner/action@<sha> # v1.2.3`), because a tag can be moved to different code.

`scripts/pytest.sh` runs the suite in parallel and then tests marked `speed` alone, because alongside other tests they measure machine load rather than the code.

## Releases

Releases are created by pushing a version tag; nothing is published from a branch. Update `CHANGELOG.md` with a concise release section for the version (crediting external PR contributors by name/handle on the changes they contributed, since that section is used as the GitHub Release notes), keep the version in sync in `pyproject.toml`, `uv.lock`, `src/chavanni/__init__.py`, and `frontend/package.json`, commit to `main` after CI passes, then push the tag:

```bash
git tag -a v0.8.0 -m "Chavanni 0.8.0"
git push origin v0.8.0
```

Pushing a `vMAJOR.MINOR.PATCH` tag runs `.github/workflows/release.yml`, which:

1. Refuses unless the tag matches all version declarations and `CHANGELOG.md` has a bulleted section for that version.
2. Runs the full `CI` workflow (`.github/workflows/ci.yml`) on the tagged commit in parallel with desktop builds, gating GHCR image publishing and the final GitHub Release on CI passing.
3. Builds and pushes a multi-arch (`linux/amd64`, `linux/arm64`) image to `ghcr.io/shantanugoel/chavanni`, tagged with version, `MAJOR.MINOR`, and `latest` (prerelease tags skip `latest`), and verifies anonymous pullability.
4. Builds, signs/notarizes, and smoke-tests the macOS arm64 DMG (`Chavanni-<version>-macos-arm64.dmg`) and builds/smoke-tests the Linux x86_64 `.deb` and `.tar.gz` packages. It also signs the DMG for **Update and restart** and writes `appcast.xml`, which tells the Mac app where the new version is. The frontend is built in a separate job without secrets, and the Apple keys are deleted before the smoke test runs. The Python build and dependency install still run beside those keys.
5. Creates the GitHub Release with that version's changelog highlights, download links, desktop artifacts, and `SHA256SUMS.txt`. Read the notes first with `python3 scripts/release_notes.py <version>`.

A failed verification, CI, image, or desktop packaging job stops the release before the GitHub Release is created.

### Desktop packaging

Packaging scripts build self-contained desktop bundles with a standalone `uv`-managed Python 3.12 runtime and the compiled frontend:

- **macOS (arm64):** `desktop/macos/build_macos.sh` builds `dist/macos/Chavanni.app` and `dist/macos/Chavanni-<version>-macos-arm64.dmg`. Pass `--adhoc` for local unsigned testing, or `--sign-identity "<identity>" --notarize` for Developer ID signing and Apple notarization.
- **Linux (x86_64):** `desktop/linux/build_linux.sh` builds `dist/linux/Chavanni-<version>-linux-x86_64.tar.gz` and `dist/linux/Chavanni-<version>-linux-x86_64.deb` (pass `--tar-only` to skip `.deb`).

Third-party Linux packages that launch Chavanni through a wrapper can set
`CHAVANNI_AUTOSTART_COMMAND` before executing the native desktop launcher.
Set it to a shell-quoted absolute executable path with optional arguments,
for example `export CHAVANNI_AUTOSTART_COMMAND='/usr/bin/chavanni-desktop'`.
It is parsed into arguments (not executed as shell code), and **Start at login**
saves that command with `--no-browser` appended. The wrapper must forward that
argument to the launcher. An unset or empty value keeps the default native
launcher path. Turn Start at login off and on again to replace existing entries.
This lets wrappers preserve settings such as `CHAVANNI_NO_UPDATE_CHECK=1`.


Signed and notarized macOS releases in `.github/workflows/release.yml` require these GitHub Actions repository secrets:

- `MACOS_CERTIFICATE_P12_BASE64` — base64-encoded Developer ID Application `.p12` certificate
- `MACOS_CERTIFICATE_PASSWORD` — password for the `.p12` certificate
- `MACOS_CODESIGN_IDENTITY` — signing identity string (e.g., `Developer ID Application: ...`)
- `APPLE_NOTARY_KEY_BASE64` — base64-encoded App Store Connect API `.p8` private key
- `APPLE_NOTARY_KEY_ID` — App Store Connect API Key ID
- `APPLE_NOTARY_ISSUER_ID` — App Store Connect API Issuer ID (UUID)
- `SPARKLE_PRIVATE_KEY` — signs Mac updates. Its public half is `SUPublicEDKey` in `desktop/macos/Info.plist.template`. The maintainer's login Keychain has the original, as account `chavanni_sparkle`; print the public half with Sparkle's `generate_keys --account chavanni_sparkle -p`

The Mac app updates itself with [Sparkle](https://sparkle-project.org). `build_macos.sh` pins its version and checksum. A new minimum macOS version goes in both `Info.plist.template` and `scripts/mac_appcast.py`.
