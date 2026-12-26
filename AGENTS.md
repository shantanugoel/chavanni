# AGENTS.md

Rules for coding agents. Each rule lives in one file, so follow the links and don't copy rules between docs.

## Before you code

1. Read [CONTRIBUTING.md](CONTRIBUTING.md). If the change needs an accepted issue and has none, stop and help the user write the proposal. A direct request from the maintainer counts as accepted.
2. Search open issues and PRs. Add to an existing one instead of opening a duplicate.
3. Follow [Development](docs/development.md) for setup, worktrees and tests. Work in an isolated worktree (`./scripts/worktree.sh create` / `bootstrap` / `pr` / `clean`) so parallel agents don't collide in the main checkout. **Never run `chavanni` against the default data folder:** it's the user's real ledger, and starting a branch upgrades it. Use [`./scripts/throwaway.sh`](docs/development.md#run-it-on-throwaway-data) (never hardcode port `8765` or run `pkill -f chavanni`).
4. Run `./scripts/pytest.sh` (parallel) rather than bare `uv run pytest` for multi-file or full Python runs, and `./scripts/check.sh static` for fast inner-loop checks. Run that one before every PR: it also fails on unused code, copied functions and hidden errors.

## Rules the code must keep

- **Money:** store and add up money, prices and quantities as `Decimal`, never `float`.
- **Ledger:** events are append-only. Correct them with reversals, never an update or delete.
- **Unknowns:** show `—` and say what's missing. Never put ₹0 or a guess in its place.
- **Dates:** get business dates from `core/clock.py` (IST), never `date.today()`.
- **One source of figures:** financial rules live in `chavanni.core`, so the web app, CLI, MCP and exports agree. The frontend only displays them.
- **Privacy:** mask PANs in screens, logs and errors. Use only made-up personal data in code, tests, screenshots and issues — pick allow-listed sample PANs (`ABCDE1234F`, `FGHIJ5678K`, `PQRST6789K`; see `scripts/privacy-allowlist.txt`).
- **Migrations:** add a new numbered file. Never edit one that's on `main`.
- **Generated files:** don't hand-edit `frontend/src/api/schema.d.ts` (run `./scripts/update-openapi.sh`), `docs/tax-examples.md`, lockfiles or the [copied theme files](docs/design-system.md#themes) in `frontend/src/systems`.

## Read before changing

| Area | Doc |
| --- | --- |
| Ledger, imports, storage, security | [Architecture](docs/architecture.md) |
| Tax | [Tax rules](docs/tax-rules.md) |
| UI | [Design system](docs/design-system.md), [Design language](docs/design-language.md) |
| Extensions, REST, MCP | [Extending](docs/extending/README.md), [CLI & MCP](docs/cli-and-mcp.md) |
| Feeds and network requests | [What leaves your machine](docs/operations.md#what-leaves-your-machine) |

## Changelog

- Add a line under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md) only for a change worth telling users about. Skip refactors, tests, docs and fixes to unreleased work.
- Write one line per change, not per commit, in plain words. If the feature already has an unreleased line, edit that line.
- Credit an outside contributor on their line: `by [Name](https://github.com/handle) (#123)`. If their PR is too small for its own line (e.g. docs, tests, refactors or minor fixes), add them to a single-line `Other contributors:` entry under `[Unreleased]` with just their link and PR number: `[Name](https://github.com/handle) (#123)`. Check it's there when you review or merge their PR.

## Issues and PRs

- `gh` and the API can skip templates. Fill in every part of [the PR template](.github/pull_request_template.md) or the matching [issue template](.github/ISSUE_TEMPLATE) yourself.
- Upload images with `--attach` on `gh pr create` or `gh issue create`. Don't commit them.
- Have the user read it before you post, unless they're the maintainer and asked you to open it. The three-PR limit doesn't apply to the maintainer.
- Say what you didn't check. Never claim a check you didn't run.
