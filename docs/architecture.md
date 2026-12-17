# Architecture

Chavanni is a local-first portfolio and Indian tax workbench for a multi-PAN household on Linux. Multiple thin Python processes (`chavanni.web`, `chavanni.mcp`, `chavanni.cli`) share one pure-Python domain library (`chavanni.core`) backed by a single SQLite WAL database. Keeping business logic in `chavanni.core` ensures all financial math is tested once and lets the stdio MCP server and background jobs run even when the web server is stopped.

## System Overview & Runtime

```mermaid
flowchart LR
  owner["Owner in browser"] -->|LAN HTTPS + passkey| caddy["Caddy (Cloudflare DNS-01 TLS)"]
  caddy --> web["chavanni.web (FastAPI + SPA + /mcp)"]
  ai_net["Remote AI client"] -->|HTTPS + Bearer token| caddy
  ai_local["Local AI client"] -->|stdio| mcp["chavanni.mcp"]
  sched["chavanni scheduler / systemd timers"] --> cli["chavanni.cli"]
  web & mcp & cli --> core["chavanni.core"]
  core --> db[("SQLite WAL (chavanni.db)")]
  cli & web --> feeds["Public market & portfolio feeds"]
```

### Processes & Repository Layout

| Process | Entry Point | DB Mode | Purpose |
| --- | --- | --- | --- |
| Web workbench | `chavanni web` (uvicorn) | Read-write + `LedgerCache` | Serves built SPA, `/api/*`, and Streamable HTTP `/mcp` |
| MCP server | `chavanni mcp [--http]` | DB-enforced read-only (`?mode=ro` + `query_only=ON`) | Exposes portfolio/tax tools via stdio or standalone HTTP |
| Cron scheduler | `chavanni scheduler` | Read-write | Polls `app_settings` IST cron expressions (used by Docker Compose) |
| Job / CLI runner | `chavanni run <job>` / `import` | Read-write (`flock`) | One-shot feed syncs, backups, imports, secrets, and auth bootstrap |
| Restore | `chavanni restore <file>` | Exclusive `flock` on `locks/database.lock` | Replaces the database with a checked backup after saving the current one |

- **Repository layout:** `src/chavanni/core/` (`db/`, `ledger/`, `ingest/`, `feeds/`, `tax/`, `analytics/`, `jobs.py`, `scheduler.py`, `secrets.py`, `settings.py`, `config.py`), `src/chavanni/web/` (`app.py`, `auth.py`, `schemas.py`, built `static/`), `src/chavanni/mcp/server.py`, `src/chavanni/cli/main.py` (stdlib `argparse`), `frontend/` (React 19 + Vite SPA; Node is build-time only), `deploy/` (`Caddyfile`, `crontab`, `systemd/` units), `scripts/check.sh` (also run by GitHub Actions in `.github/workflows/ci.yml` on pull requests and `main`, with pytest under both `TZ=UTC` and `TZ=Asia/Kolkata`), and `tests/`.

### Database, Caching & Backups

- **Storage paths:** Data lives in `~/.local/share/chavanni/` (`chavanni.db`, `imports/`, `backups/`, `locks/`), overridable via `CHAVANNI_DATA_DIR`. Non-secret config lives in `~/.config/chavanni/config.toml` (`CHAVANNI_CONFIG_DIR`), read via stdlib `tomllib`.
- **SQLite WAL discipline:** Plain stdlib `sqlite3` is used without an ORM so WAL tuning and read-only enforcement stay explicit. Every connection sets `foreign_keys = ON` and `busy_timeout = 5000`. All writes wrap in `BEGIN IMMEDIATE` (`write_tx`). `chavanni migrate` enables `journal_mode = WAL`, applies numbered SQL migrations (`001_initial.sql`, `002_settings_and_mcp_tokens.sql`), and verifies `PRAGMA user_version` (currently schema v2); processes refuse to start on version mismatch.
- **Migrations (`core/db/migrate.py`):** Before an existing database is upgraded, `migrate()` writes a checked copy (online backup API + `PRAGMA integrity_check`, written to a temp file, fsynced, then renamed) to `backups/pre-migration/chavanni-v<old>-to-v<new>-<IST timestamp>.db`; a brand-new database (no tables, `user_version` 0) is not backed up, and pre-migration copies are never pruned. The migration connection first takes the write lock (`BEGIN IMMEDIATE`, waiting at most `LOCK_TIMEOUT_SECONDS`, 5 s); if another process holds it longer (typically another `chavanni` command inside the same slow migration), `migrate()` stops with a one-line "Another process is writing to the database … Nothing was backed up or applied" error before hashing or copying anything. With the lock held, a second connection runs a PASSIVE `wal_checkpoint` and the copy is taken from it, and the same transaction then runs the first migration, so the copy is exactly the state the migration starts from. A SHA-256 fingerprint of the main database file (plus only the committed WAL frames a reader kept from being checkpointed; leftover pages of rolled-back transactions are not hashed) is stored beside the copy as `.db.fingerprint`. If that checkpoint cannot run because another connection holds the WAL checkpoint lock (for example a `wal_checkpoint(TRUNCATE)` from the `sqlite3` shell or Litestream waiting for the write lock), the committed WAL content is unknown, so no earlier copy is reused and the fresh copy gets no fingerprint; a retry that finds the database unchanged reuses that copy instead of writing a new one, so a restart loop around a failing migration, or two processes retrying it at once, keeps exactly one backup. Before a copy is reused it is opened read-only and must pass `PRAGMA integrity_check` and be at the expected `user_version`; a copy that fails is logged, loses its fingerprint (the file is kept) and a new copy is written. After every run, fingerprints of `v<old>-to-…` copies are deleted for every `<old>` the database has moved past (including after a partly successful run), so none remain once the upgrade succeeds. The foreign-key warning names the database to inspect (the live path, also when `chavanni restore` upgrades a staging copy). Each migration file runs in one `BEGIN IMMEDIATE` transaction together with its `PRAGMA user_version` bump (statements are split with `sqlite3.complete_statement` and executed one by one on an `autocommit=True` connection, because `executescript()` commits on its own). Foreign keys are turned off on the migration connection before `BEGIN` (SQLite ignores the pragma inside a transaction), so SQLite's table-rebuild procedure works; `PRAGMA foreign_key_check` runs inside each migration's transaction before its first statement and again before `COMMIT`. Only violations the migration added roll it back (the error lists those rows); rows that already broke a foreign key, for example orphans left by edits in the `sqlite3` shell (which has foreign keys off by default), are logged as a warning naming them by table and rowid and are left as they are. Violations are matched by child table, parent table and foreign-key column values, not rowid, so a table rebuild that renumbers rows still recognises an old orphan; a migration that renames such a table or column is treated as adding a violation and is rolled back. Foreign keys are turned back on afterwards. Because they are off during a migration, `ON DELETE`/`ON UPDATE` actions (`CASCADE`, `SET NULL`, `SET DEFAULT`) do not fire: a migration that deletes or re-keys parent rows must handle the child rows itself, or the closing check rolls it back. A failing migration is rolled back whole, leaving the database at the previous version, unchanged and usable; the error names the file, the version and the backup. Migration files must not contain transaction control (`BEGIN`/`COMMIT`/`END`/`ROLLBACK`/`SAVEPOINT`/`RELEASE`), `VACUUM`, `PRAGMA journal_mode` or `PRAGMA foreign_keys`; these are rejected before anything runs. A database newer than the code is refused. The CLI prints migration and schema-version failures as a one-line error with exit status 1.
- **Timestamps vs business dates:** Stored timestamps (`imported_at`, `finished_at`, `created_at`, …) are UTC ISO strings. Every business date — default `as_of`, current FY, statement and feed age, snooze dates, backup file names, feed target dates — is the IST calendar date from `core/clock.py` (`today_ist()`, `to_ist_date()`), never `date.today()` or the first 10 characters of a UTC timestamp, so results do not depend on the server's `TZ` or shift between 00:00 and 05:30 IST. Tests pin the clock by monkeypatching `chavanni.core.clock.now_utc`.
- **Process-wide read cache:** `LedgerCache` (`core/ledger/cache.py`) holds up to 4 parsed `Ledger` snapshots keyed by `as_of` date (default: today in IST) across concurrent FastAPI requests and invalidates automatically via `PRAGMA data_version` whenever any connection or container commits.
- **Jobs & backups:** `run_job()` acquires a non-blocking `fcntl.flock` on `locks/<job>.lock` and logs `running`/`ok`/`failed` rows in `job_runs`. `chavanni run backup` uses `sqlite3.Connection.backup()` via `core/db/backup.py` (`write_checked_backup`: temp file, `PRAGMA integrity_check`, fsync, atomic rename) and retains 14 daily (`backups/daily/`) and 12 monthly (`backups/monthly/`) snapshots.
- **Database lock & restore (`core/db/restore.py`):** Every CLI command that opens the database (`web`, `scheduler`, `mcp`, `run`, `import`, `migrate`, `seed-demo`, `secret`, `auth`, `mcp-token`) holds a shared `flock` on `locks/database.lock` for its lifetime; `chavanni restore <file>` takes it exclusively without waiting, so a restore is refused while any of them runs and they refuse to start during a restore. This does not cover programs that open the file without the CLI (the `sqlite3` shell, ad-hoc Python, a server launched without `chavanni`) or hosts where `flock` is not shared (some NFS setups). Restore copies the file (plus any `-wal`/`-journal` beside it) into a private staging folder, refuses it unless it opens, passes `PRAGMA integrity_check`, has the core Chavanni tables and a `user_version` not newer than the code, upgrades an older-schema copy with the normal migrations (on the staging copy, so a failed upgrade changes nothing), saves the current database as a checked copy to `backups/pre-restore/` (only if SQLite reports it corrupt or not a database, or the copy fails `integrity_check`, are its files copied as found into `backups/pre-restore/...-unverified/`; permission, disk-full or lock errors refuse the restore with nothing changed, and waits on outside locks are bounded), and then writes the staged copy into the live path with the SQLite online backup API (one transaction through SQLite's own locking, so the live `-wal`/`-shm` stay consistent), followed by `wal_checkpoint(TRUNCATE)`. A backup with a different page size is first rewritten on the staging copy with `VACUUM` to the live page size, since the backup API cannot change a WAL database's page size. Only when the live file is damaged is it replaced by renaming the fsynced staged file over it after deleting the old `-wal`/`-shm`. The result is re-opened with the schema check and integrity-checked again.

## Data Model (Schema v2)

```mermaid
erDiagram
  pans ||--o{ accounts : owns
  accounts ||--o{ ledger_events : holds
  instruments ||--o{ ledger_events : about
  import_files ||--o{ ledger_events : from
  import_files ||--o{ import_file_coverage : covers
  import_files ||--o{ statement_snapshots : reports
  instruments ||--o{ prices : priced
  instruments ||--o{ corporate_actions : adjusts
  instruments ||--o{ scheme_classification : classified
  instruments ||--o| nav_2018_01_31 : grandfathered
  instruments ||--o{ mf_portfolio_holdings : holds
```

All tables are `STRICT`, and monetary quantities, prices, and amounts are stored as `TEXT` and parsed into Python `Decimal` to avoid floating-point rounding drift.

- **Append-only ledger (`ledger_events`):** `BEFORE UPDATE` and `BEFORE DELETE` triggers `RAISE(ABORT)` so historical facts are never mutated. Edits (`PATCH /api/events/{id}`), deletions, instrument removals, and import batch reversals append `REVERSAL` rows referencing `related_event_id` (marking `user_deleted` or `user_edited` in `detail` so subsequent re-imports skip user-suppressed rows).
- **Import undo (`POST /api/imports/{id}/reverse`):** In one transaction, undo appends `REVERSAL` rows for the batch's active events, deletes its `statement_snapshots`, marks the file `reversed`, and restores what the batch had replaced. The goal is the state you would have if the batch had never been imported.
  - **What gets restored:** a commit reverses older events when a conflict is resolved with `replace_existing`, or when real transactions supersede a demat opening balance. Those `REVERSAL` rows carry the batch's `import_file_id` and `replaced_by_import_file_id` in `detail`.
    - Only reversals from the batch's latest commit count. These are the rows above the `ledger_id_floor` that the commit stores in `import_files.summary`. A re-imported file keeps its id, so this tells its current commit apart from an earlier, already undone one. A forced re-parse of a still-committed file keeps the floor.
    - Every `replace_existing` row records `replaces_event_id` in its `detail`, so undo can follow chains of replacements. For replacements committed before that link existed, the replacing row is the first non-reversal row of the batch after the conflict's `REVERSAL`.
  - **How:** undo appends a copy of each replaced event. The copy keeps the original `import_file_id`, `source_kind` and `dedup_key`, takes the next free `occurrence_index`, and has `restored_from` and `restored_root` in `detail`.
    - Re-importing the original file therefore still finds duplicates.
    - The ledger engine, the event lists and conflict detection order same-day events by `restored_root`, so a restored event keeps its original FIFO and display position. Re-importing the batch replaces the same row as before.
  - **Not restored:**
    - an event that was already restored once. Undoing twice is a no-op, and a restored copy the user deletes stays deleted.
    - an event whose own import has since been undone.
    - an event with the same dedup identity, other than a restored copy or a row of the batch itself, that was added later and is still active, was deleted or edited by the user, or was itself replaced by this batch. The last case covers files committed before `ledger_id_floor` existed, whose earlier, already undone commits are otherwise indistinguishable.
  - **Still replaced elsewhere:** in these cases the copy is appended and immediately reversed on the other import's behalf, so undoing that import later brings it back:
    - A later committed import replaced the batch's replacement (a chain A ← B ← C with B undone), and its row would also have matched the restored event. Matching means the same identity, or a same-day or cross-source conflict with compatible trade ids. If C's row carries a different trade id from A's, A's row comes back next to it.
    - A later committed import added a `replace_existing` row with the same broker trade id on the same account, day and event type. This happens after the event was replaced, so it is the same trade. A row the user kept alongside with `keep_both` does not count.
    - Other committed transactions still supersede a restored opening balance.

    A restored real trade supersedes active opening balances on its account and instrument, as a commit does.

    Apart from these rules, undo does not re-run later imports. Their rows are not re-matched against restored events, whether they were added as new rows or as replacements of other events.
  - **Known limitation (databases upgraded from releases before this fix):** a file committed before `ledger_id_floor` existed can't tell its current commit from an earlier, already undone one. One rare history on such a database still double-counts when the batch is undone after the upgrade: import A, import B (replacing A's row), undo B, undo A, re-import A, import C (replacing A's row), re-import B (replacing C's row). Undoing B then restores A's original row next to C's. Deleting the extra restored row corrects it (undoing C does not). Histories made entirely on this release are not affected.
  - **Repeat undo:** undoing a batch that is already `reversed` returns at once and writes nothing.
  - **Cost:** lookups are cached for the length of one undo, so undoing thousands of replacements takes well under a second while it holds the write lock.
  - **User changes:** events the user deleted or edited before the undo keep that state, and an edited event is restored as edited. If the user deleted the batch's own replacement row and then undoes the batch, the older version that row had replaced comes back, because undo means "as if this batch was never imported".
  - **Response:** `reversed_events` counts the batch's events that were removed. `restored_events` counts events that are active again; copies that were restored and immediately reversed on another import's behalf are not counted.
- **Event types:** `OPENING_LOT`, `BUY`, `SELL`, `DIVIDEND_REINVEST`, `SWITCH_OUT`, `SWITCH_IN`, `SWITCH_IN_MERGER`, `SWITCH_OUT_MERGER`, `SEGREGATION`, `SGB_ISSUE`, `REDEMPTION`, `TRANSFER_IN`, `TRANSFER_OUT`, `DIVIDEND`, `INTEREST`, `CONTRIBUTION`, `WITHDRAWAL`, `VALUATION`, `RSU_VEST`, and `REVERSAL`.
- **Deduplication (`dedup_key`, `occurrence_index`):** `dedup_key` hashes normalized `(event_type, instrument_key, trade_date, abs(quantity), abs(amount)[, external_ref])`—omitting narrative descriptions and running balances—while `occurrence_index` preserves multiple legitimate same-day transactions (e.g., dual SIPs).
- **Accounts & joint folios:** `accounts` enforces `UNIQUE(kind, institution, external_id) WHERE status = 'active'`. Reassigning a PAN supersedes the old account (`status = 'superseded'`, `superseded_by`) while preserving audit history. Joint folios attribute tax to the first-holder PAN and skip secondary copies during preview.
- **Dated reference tables:** `prices(instrument_id, as_of, source)`, `corporate_actions(instrument_id, action_kind, ex_date)`, `scheme_classification(instrument_id, effective_from)`, `nav_2018_01_31`, and `mf_portfolio_holdings(scheme_id, month, holding_isin, source)` preserve historical point-in-time values so past reports remain reproducible.
- **Operational tables:** `import_files`, `import_file_coverage`, `statement_snapshots`, `job_runs`, `dismissed_notes`, `secrets`, `webauthn_credentials`, `sessions`, `recovery_keys`, `bootstrap_tokens`, `mcp_tokens`, and `app_settings` (scheduler crons, staleness thresholds, `mcp_http_enabled`, and `ignored_instruments`).

## Ingestion & Market Feeds

### Two-Step Statement Pipeline

1. **Preview (`preview_import` / `preview_import_with_auto_unlock`):** Pure read-only analysis that detects format, automatically attempts saved `cas_password*` secrets on locked PDFs, routes PANs, skips `ignored_instruments`, and classifies events into `+ New`, `= Duplicate`, or `! Conflict` (including same-day and ±2-day cross-source conflict detection).
2. **Commit (`commit_import`):** Persists raw bytes by SHA-256 in `imports/` and inserts accounts, instruments, events, `statement_snapshots`, and `import_file_coverage` atomically in one `BEGIN IMMEDIATE` transaction, keyed idempotently on `(sha256, parser_version)`.

| Source | Format | Implementation | Notes |
| --- | --- | --- | --- |
| CAMS / KFintech MF CAS & NSDL / CDSL Demat CAS | Password PDF | `cas_pdf.py` (`casparser`, `casparser-isin`) | Extracts transactions, closing snapshots, switches, mergers, segregations, stamp duty, STT |
| Zerodha Console Tradebook | CSV / XLSX | `zerodha.py` (`csv`, `openpyxl`) | Trade-level equity/MF/ETF/SGB executions with client ID & segment filtering |
| CDSL Easi DPC9 & UDiFF | Tilde text / CSV | `cdsl_dpc9.py` | Demat holdings snapshots and off-market/depository transfers |
| Universal Chavanni CSV | CSV | `chavanni_csv.py` | Manual/bulk imports for `equity`, `etf`, `mutual_fund`, `sgb`, `epf`, `ppf`, `custom` |

### Market & Portfolio Feeds (Bulk-First)

Price and portfolio syncs prefer bulk archives over per-holding queries so third parties do not learn held instruments.

| Job | Source | Writes | Schedule (Default IST) |
| --- | --- | --- | --- |
| `sync-nav` | AMFI `NAVAll.txt` (6- & 8-column formats) | `prices`, `instruments` | Daily `23:30` |
| `sync-bhavcopy` | NSE UDiFF CM Bhavcopy zip | `prices` (stocks, ETFs, SGBs) | Weekdays `19:00` |
| `sync-benchmark` | `mfapi.in` Nifty 50 TRI proxy / Yahoo `^NSEI` | `prices` (benchmark) | Weekdays `23:45` |
| `sync-mf-portfolios` | `captn3m0/india-mutual-funds-info` `.db.zst` | `mf_portfolio_holdings` | Monthly 15th `06:00` |
| `sync-historical-nav` | `captn3m0/historical-mf-data` `.db.zst`, `casparser-isin`, `mfapi.in` | `prices`, `nav_2018_01_31` | On demand / via `sync-all` |
| `sync-historical-equity` | Yahoo Finance chart API (split-unadjusted closes) | `prices` | On demand / via `sync-all` |
| `sync-equity-metadata` | NSE index constituent CSVs | `instruments` (`sector`, `market_cap`) | On demand / via `sync-all` |
| `sync-all` | Orchestrates daily feeds + conditional backfills | All above when gaps exist | Manual / API |
| `backup` | SQLite online backup + `PRAGMA integrity_check` | `backups/{daily,monthly}/` | Daily `03:30` |

## Ledger, Tax & Analytics Engine

All computations in `core/ledger/`, `core/tax/`, and `core/analytics/` are pure Python over an in-memory `Ledger` snapshot and never write to SQLite. Recomputing lots and gains on read guarantees that rule fixes apply uniformly across history without maintaining mutable lot tables.

- **FIFO Lot Replay (`core/ledger/engine.py`):** Replays events per `(account, instrument)` in deterministic date order. Stamp duty is allocated proportionally across lots (conserving total cost); STT is excluded. `SWITCH_OUT`/`SWITCH_IN` models a taxable disposal plus acquisition; `SWITCH_IN_MERGER` preserves original cost and acquisition date; `SEGREGATION` splits cost by NAV ratio; `TRANSFER_IN`/`TRANSFER_OUT` carry lot dates across accounts; market-wide `corporate_actions` rescale splits and insert zero-cost bonus lots. EPF, PPF, and `custom` instruments use cash-ledger buckets (`CONTRIBUTION`, `INTEREST`, `WITHDRAWAL`, `VALUATION`). `compute_reconcile()` compares `statement_snapshots` against FIFO balances at each statement date.
- **Tax Engine (`core/tax/rules.py`, `gains.py`, `analytics/income.py`):** Each rule, with its statutory source, evidence level and known differences with this code, is in [tax-rules.md](tax-rules.md); the code points to its entries with `# See docs/tax-rules.md#...` comments. No CA or other tax professional has reviewed the rules. Dated statutory rule table (`IN-FY2026-27-v1`, with `classify_disposal()` as the single holding-term rule: Holdings, Lots, MCP and harvesting call it through `open_lot_term()` for an open lot as of today, Budget 2024 cutoff `2024-07-23`, Section 50AA cutoff `2023-04-01`) kept in version-controlled code rather than DB edits. Computes per-PAN FIFO realized gains, enforces the ₹1.25 L annual Section 112A equity LTCG exemption across shares and equity MFs (12.5% LTCG, 20% Section 111A STCG), applies 31-Jan-2018 grandfathering (`max(actual, min(fmv_2018, sale))`, adjusted for post-2018 splits), classifies Section 50AA debt funds, exempts primary `SGB_ISSUE` RBI redemptions while taxing secondary SGB sales, splits EPF interest on employee contributions above ₹2.5 L/year into a taxable bucket (keeping PPF EEE), exports Schedule 112A CSVs, reports Section 112A headroom (the most new 112A gain that leaves the estimated tax unchanged: the exemption plus net 112A, short-term and section 112 losses that no other gain already uses; see `ltcg_112a_headroom()`), identifies tax-gain/loss harvesting candidates (the gains totals, tax estimate and 112A headroom always cover all of the PAN's assets; the scope bar's asset filter only limits which disposals and harvest candidates are listed, and the API echoes it as `rows_filter`), and tracks FY Apr–Mar dividends, SGB coupons, and interest.
- **Portfolio Analytics (`core/analytics/`):** Computes **TWR** against the Nifty 50 benchmark and pure-Python bracketed **XIRR** over boundary cashflows (refusing to annualise under 1 year and flagging multi-root flows). Look-through analysis combines direct equity holdings with MF portfolio disclosures (excluding hedged equity) to compute effective stock count (`1 / Σw²`), SEBI Feb-2026 pairwise overlap (`Σ min(wA, wB)`), asset/sector/market-cap splits, Direct vs Regular TER fee drag, and proactive Overview margin risk/tax/freshness notes (dismissible or snoozable via `dismissed_notes`).

## Interfaces (Web API, MCP, CLI)

- **Web (`chavanni.web`):** FastAPI serves the static SPA from `src/chavanni/web/static/`, `/api/*` endpoints (Auth, Meta/Overview, Holdings/Lots/Events/Mutations, Reconcile, Gains/Harvest/112A CSV/Income, Look-through, Imports preview/commit/reverse, Jobs, Settings/PANs/Tokens/Passkeys/Secrets, Full Ledger CSV export), and Streamable HTTP MCP at `/mcp`. `chavanni export-openapi` generates the OpenAPI JSON checked against `frontend/src/api/schema.d.ts` by `./scripts/check.sh` to prevent frontend type drift.
- **MCP (`chavanni.mcp`):** Built on `MCPServer` (`mcp` >= 2.0) using DB-enforced read-only connections over stdio (`chavanni mcp`) or Streamable HTTP (`/mcp` or standalone `chavanni mcp --http`). Exposes 11 read-only tools with masked PANs: `list_pans`, `get_overview`, `get_holdings`, `get_lots`, `list_events`, `get_reconcile_status`, `get_job_status`, `get_realized_gains`, `get_tax_harvesting`, `get_look_through`, and `get_income_summary`.
- **CLI (`chavanni.cli`):** Thin `argparse` dispatcher documented in [README.md](../README.md).

## Security

- **LAN HTTPS & Proxy Trust:** Intended deployment places Caddy in front of `uvicorn` (`127.0.0.1:8765`), using Cloudflare DNS-01 for TLS certificate issuance without proxying LAN traffic through the cloud. `CHAVANNI_FORWARDED_ALLOW_IPS` controls trusted proxy headers (`127.0.0.1` locally, `*` inside the container bridge).
- **Passkey Authentication & CSRF:** Every HTTP route requires a valid session except `GET /api/health` (`{"status": "ok"}`), login shell assets, `/api/auth/*`, and Bearer-authenticated `/mcp`—there is no loopback exemption because Caddy forwards from loopback. Initial setup uses a 15-minute single-use `chavanni auth bootstrap` token to register a WebAuthn passkey and generates a one-time 128-bit base32 recovery key (stored as a `scrypt` hash; recovery login grants a `passkey_recovery_only` session limited to registering a replacement passkey). Full sessions last 7 days via `__Host-chavanni_session` (`Secure; HttpOnly; SameSite=Strict` when `CHAVANNI_COOKIE_SECURE=1`), and unsafe methods enforce `Sec-Fetch-Site` / `Origin` / `Referer` checks.
- **Network MCP Access:** `/mcp` enforces `mcp_http_enabled` from `app_settings` and validates `Authorization: Bearer chv_...` tokens against SHA-256 hashes in `mcp_tokens`.
- **Encrypted Secrets:** Sensitive credentials (saved CAS passwords) are stored in `secrets` encrypted with AES-256-GCM (`AAD = name`) using a 32-byte master key loaded from `$CREDENTIALS_DIRECTORY/chavanni-master-key` (`systemd-creds`) or `~/.config/chavanni/master.key` (rejected if readable by group/others). Encrypting only secrets keeps database backups credential-safe without adding SQLCipher complexity to read-only SQLite WAL connections on an encrypted Linux disk.
- **Input Limits & Log Hygiene:** Uploads cap at 50 MB, Bhavcopy zips at 150 MB uncompressed, historical MF `.zst` archives at 800 MB, and MF portfolio `.zst` archives at 4 GiB. Logs never emit secrets and mask PANs to `******XXXX`.
