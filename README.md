# Chavanni

**Chavanni** is a local-first Indian stocks, mutual funds, SGB, and provident-fund portfolio & tax workbench built for a multi-PAN household—with zero paid APIs, your data kept on your own machine, and an immutable append-only SQLite WAL ledger. It is not fully offline: it downloads public market data, and by default two history backfills ask about individual holdings (see [What leaves your machine](#what-leaves-your-machine)).

> **Scope:** Chavanni is an end-of-day tracking and tax-worksheet workbench. It intentionally does not fetch emails, connect broker OAuth, execute trades, stream intraday ticks, or file tax returns.

## Showcase

![Chavanni demo walkthrough](docs/assets/demo.gif)

| Overview | Holdings & Lot Detail |
| --- | --- |
| ![Overview](docs/assets/overview.png) | ![Holdings](docs/assets/holdings.png) |

| Overlap & Look-Through | Tax & Schedule 112A (Dark Theme) |
| --- | --- |
| ![Overlap and Risk](docs/assets/overlap.png) | ![Tax and Schedule 112A](docs/assets/tax-dark.png) |

## Features

- **Multi-PAN Family Ledger (Append-Only SQLite WAL):** Tracks holdings across family PANs (`Family` or per-PAN scope) using `Decimal` arithmetic, immutable `ledger_events` (triggers block `UPDATE`/`DELETE`; edits and deletions append `REVERSAL` rows), and dated reference tables.
- **Two-Step Statement Import & Deduplication:** Parses password-protected **CAMS / KFintech MF CAS** and **NSDL / CDSL Demat CAS PDFs** (`casparser`, auto-unlocking from encrypted saved CAS passwords), **Zerodha Console Tradebook CSV/XLSX**, **CDSL Easi DPC9 & UDiFF CSV**, and universal **Chavanni CSV**. Preview computes `+ New`, `≈ Settles existing broker trades`, `? Needs answer`, `= Duplicate`, `! Conflict`, and PAN routing before an atomic commit. Undo runs the imports that remain again on a scratch copy and applies only the difference, so rows another committed file also supplied stay and rows the import replaced come back. An import saved by an older version, or one that shares an instrument with it, cannot be undone. If you edited or deleted a row and then undid its import, re-importing the file brings back the original row.
- **Depository Statements Settle Broker Trades:** Chavanni stores each CDSL transaction on its demat account and matches it to broker trades when you view your portfolio. It nets broker trades by day and matches depository credits and debits for the same PAN and instrument within five calendar days, with same-day depository rows ordered by row content rather than CSV or file order. Preview is a rolled-back commit: it runs the real import in a SAVEPOINT once with every (PAN, instrument) group answered `add` and once with `skip`, takes a fixed-date (`today_ist()`) snapshot of units, open lots with cost/date flags, realized gains, incomplete rows and every stored depository row's settled state, then rolls back without leaving any rows, files or snapshots behind. Each group with broker trades gets one add/skip question whenever any incoming depository row is not fully settled against broker trades (partial or unmatched rows, including cancelling off-market credit/debit pairs: off-market transfers, IPO allotments, bonus shares at zero cost, or sales) or its `add` snapshot differs from the ledger snapshot beyond fully settled incoming rows, including when stored rows would wake up or a demat opening balance would be superseded; identical add/skip snapshots ask nothing. Unsettled rows are never labelled `settles`. Commit writes the rows, retakes each group snapshot before COMMIT, and rolls back with a clear 4xx if it differs from the preview for the chosen answer; stale previews and missing answers are refused. Same-day CDSL rows from two statements settle through the same rules instead of raising a duplicate conflict. A broker sale, SGB redemption or CDSL debit can draw shares from another demat or broker account under the same PAN, preserving their cost and purchase date; mutual-fund units held in demat/broker accounts pool too, while RTA/CAS folios never pool. An unmatched CDSL Market Sale appears under "Sales that need a cost, date, price or earlier purchase" until matching broker trades provide the price. A taxable sale with no earlier purchase on record is listed there too with the likely cause (an earlier statement may be missing), is never counted as a zero-cost gain, and marks the tax year incomplete until resolved.
- **Manual Entry, Edits & Ignore Rules:** Record Buy, Sell, Dividend, Interest, Bonus, Split, EPF/PPF Deposit, SGB Issue, or Transfer events with live instrument autocomplete, non-destructive event edits/reversals, and per-instrument import ignore lists. Manual entry, event edits and Chavanni CSV rows share one strict validation: numbers must be plain ASCII decimals (optional sign, at most 15 integer digits and 8 decimal places; no exponents, underscores, commas, Unicode digits, inner whitespace or non-finite values; manual adds store plain decimal text, never `1E-8`), trade dates must be `YYYY-MM-DD` and not after today in IST, unit-based events need a quantity greater than zero, and BUY/SELL keep `quantity × price = amount` within `quantity × 0.00005 + price × 0.0005 + ₹0.01`. Other unit-based events with a positive price and amount (redemptions, switches, reinvestments, SGB issues, RSU vests, priced opening lots and transfers) must agree within 2% of the larger side plus that same rounding tolerance, so stamp duty, exit load and statement rounding pass while typos do not; an edit checks this when quantity, price or amount changes or `event_type` changes. REDEMPTION, SWITCH_IN, SWITCH_OUT, DIVIDEND_REINVEST, SGB_ISSUE and RSU_VEST carry the cash value in `amount`, so a positive price with a zero amount is refused on add, CSV and a PATCH that sends quantity, price, amount or `event_type` (“Enter the amount, or leave the price empty”); zero amount stays valid on OPENING_LOT, TRANSFER_IN and TRANSFER_OUT. A Chavanni CSV row with a missing or blank quantity for a unit-based event is refused at preview (never defaulted to 1), and a derived amount that rounds to ₹0.00 is refused. CSV preview refuses an invalid row with its row number and what to fix instead of dropping it. If a manual add, edit, single-event delete or bulk delete would create new unmatched disposal units (a sale larger than the holding on its date, including a back-dated BUY/SELL edit or insert or deleting an earlier purchase that leaves a later sale short), the API refuses it with HTTP 409 and a structured body naming the instrument, account, date and units short; the form shows the shortfall and lets the user confirm (`confirm_shortfall: true`, JSON boolean only), after which the entry or delete is stored as chosen so the missing purchase can be imported later. Editing any form field clears an open shortfall notice, so confirming always sends the form's current values.
- **Unknown Cost & Purchase Date, Never Guessed:** A demat CAS opening balance, a summary CAS without costs, or a CDSL transfer lists units without what you paid or when. Chavanni marks those lots "Cost unknown" or "Purchase date unknown" instead of using the statement value or date, leaves them out of invested, gain, XIRR and every tax total, and lists affected sales under "Sales that need a cost, date, price or earlier purchase" on the Tax page (and with a `Status` column in the Schedule 112A CSV). A CDSL market-sale debit has no price: it stays out of gain and tax totals as "Sale price unknown" until you import the broker's tradebook. Enter the cost and purchase date from Holdings or the Tax page; the edit is appended to the ledger, not written over it. A mutual fund row that reports a real `total_cost`, including an ETF listed under mutual funds, keeps that cost (its purchase date is still unknown). Event edits validate only the fields sent, and stored values (including long CAS division prices) are read as-is so imported opening balances stay editable. Sent numbers must be plain ASCII decimals (optional sign, at most 15 integer digits and 8 decimal places; no exponents, underscores, commas, Unicode digits, inner whitespace or non-finite values), and a sent value numerically equal to the stored one counts as not sent even if it has more than 8 decimal places (so a long CAS division price round-trips unchanged). Derived prices are stored to up to 8 decimals. Dates must be strict `YYYY-MM-DD`, trade dates cannot be after today in IST, and `acquired_on` applies only to `OPENING_LOT`/`TRANSFER_IN` (only an explicit empty string clears it; whitespace-only is an invalid date). An acquisition dated by its own trade date (BUY, SWITCH_IN, DIVIDEND_REINVEST, SGB_ISSUE, RSU_VEST and the other acquisition types except OPENING_LOT/TRANSFER_IN) has no separate purchase date: switching an `OPENING_LOT` or `TRANSFER_IN` to one of them, or changing its trade date, sets the purchase date known and drops any stale original acquisition date. BUY and SELL keep `quantity × price = amount` on the final event: a quantity-only edit keeps the amount and recomputes the price; an amount-only or quantity+amount edit recomputes the price; a price-only edit derives the amount; when all three are given they must agree within `quantity × 0.00005 + price × 0.0005 + ₹0.01` (allowing prices rounded to 4 decimals and units rounded to 3 decimals, whatever was typed), and switching another event type to BUY/SELL without enough fields to resolve a mismatch is refused. The same price-only derivation applies to priced cash-value events (REDEMPTION, SWITCH_IN, SWITCH_OUT, DIVIDEND_REINVEST, SGB_ISSUE, RSU_VEST), and their positive price with a zero amount is refused instead of deriving a zero price. A BUY or SELL with a non-zero amount must have a price greater than zero; a derived price that would round to zero is refused when the amount is non-zero, and a derived amount that would round to zero while quantity and price are non-zero is refused too. Quantity 0 is refused on every unit-based event (acquisitions and disposals), negative zero is stored as zero, and a no-op PATCH (including re-sent stored values) appends no rows. Switching a zero-amount CDSL Market Sale TRANSFER_OUT with unknown proceeds to SELL requires the sale amount or price instead of storing a ₹0 sale. The same rules and messages apply to manual add and Chavanni CSV preview. While any sale is left out (unknown cost, date or sale price, or a taxable unmatched sale with no earlier purchase on record in that FY for the PAN), the tax year has `totals_complete: false`, the tax-free Section 112A room is shown as unknown rather than as a figure (API and MCP `headroom_note`), gain-harvesting candidates are withheld and the Overview shows the headroom-unknown note. Unmatched sales are listed with instrument, account, date, units and the likely cause on the Tax page, on open holdings in `/api/holdings` and MCP `get_holdings` (`unmatched_sales` with `unmatched_disposal` in `quality_reasons`), and in `/api/gains` and MCP `get_realized_gains` `incomplete_rows` with status `needs_earlier_purchase`. A separate read model lists every unmatched sale in scope with instrument, account, date, units, cause and whether the instrument is still held: `GET /api/unmatched-sales` and MCP `get_unmatched_sales`. Sold-out instruments are not position rows and never affect holdings counts, totals or allocation; `GET /api/holdings/{id}` still returns their transactions and unmatched sales with cost, value, gain and XIRR `null` (and no dust lots under the held-units rule, matching `/api/lots` and MCP `get_lots`), and Holdings shows them in a separate “Sales/Transfers/Disposals with no matching purchase” section. Non-taxable unmatched transfers do not mark the tax year incomplete.
- **Statement Reconciliation & Double-Count Detection:** Compares printed CAS and CDSL balances with the ledger at the statement date. Demat and broker statements are reconciled by PAN and instrument across all of that PAN's demat and broker accounts. Reconcile and Overview flag remaining possible double counts for review.
- **Zero-Cost Bulk Feeds & Scheduling:**
  - **AMFI `NAVAll.txt`** daily mutual fund NAVs & categories (6- and 8-column formats).
  - **NSE UDiFF CM Bhavcopy** daily stock, ETF, and SGB EOD closes + **NSE index CSVs** for sector & market-cap metadata.
  - **Historical Backfills:** `captn3m0/historical-mf-data` `.db.zst` + offline `casparser-isin` (31-Jan-2018 FMVs) + `mfapi.in` for MFs; Yahoo chart split-unadjusted closes for equities/ETFs/SGBs.
  - **Monthly MF Portfolios** (`captn3m0/india-mutual-funds-info` `.db.zst`), **Nifty 50 Benchmark**, and online SQLite backups (`PRAGMA integrity_check`, 14 daily / 12 monthly copies).
- **Indian Tax Engine & Income Tracker:** Per-PAN FIFO capital gains with rates, exemptions and labels taken for the selected financial year from the dated rule table in `core/tax/rules.py` and exposed at `/api/tax-labels` (for example FY 2023-24 shows 15%/10%, FY 2024-25 shows both sides of the 23 July 2024 split, and a year the rule table does not cover shows "not verified"; no financial-year label is hard-coded in the frontend), split-adjusted 31-Jan-2018 grandfathering, Section 50AA debt MFs, holding periods from "listed or not", "unit or not" and "equity-oriented or not" (for example, gold bonds held in demat need 12 months, and listed debt ETFs bought before 1 April 2023 need 12 months when sold from 23 July 2024), capital losses set off against the lowest-taxed gains first (the order is not verified and is shown beside the estimate), SGB primary vs secondary exemption, EPF > ₹2.5 L/yr taxable interest split, same-day buys and sells of the same share or ETF in one account matched as a separate **Speculative / intraday** section before FIFO (not verified, not in capital-gains totals, tax estimate, 112A headroom, harvesting or the Schedule 112A CSV; speculation income is taxed at slab rates and its losses can set off only speculation profit; matching changes only tax and lots, while XIRR and TWR keep every fill's real cash flow), **Dividends & Interest tracker** (monthly Apr–Mar chart & CSV export; domestic-company dividends and mutual fund IDCW received before 1 April 2020 are exempt under s.10(34)/s.10(35), and the s.115BBDA excess above ₹10 lakh per PAN per financial year is treated as taxable and labelled "not verified"), **Schedule 112A CSV export**, and **Tax Harvesting** candidates. Tax figures are estimates. The rules, their sources and evidence levels, and the known differences between them and the code are listed in [docs/tax-rules.md](docs/tax-rules.md). AI agents checked them against published sources; no CA or other tax professional has reviewed them.
- **Portfolio Analytics:** **TWR · portfolio** vs **Nifty 50**, **XIRR · your money**, direct + MF look-through equity exposure, **SEBI Feb-2026 pairwise MF overlap** (`Σ min(wA, wB)`, excluding hedged equity), **Effective Stocks (`1 / Σw²`)**, Direct vs Regular plan fee drag audit, and proactive Overview margin notes.
- **Security, Settings & MCP Access:** WebAuthn passkeys with 128-bit base32 recovery key, AES-256-GCM encrypted secrets, family PAN & schedule management in Settings, and a DB-enforced read-only MCP server over **stdio** (`chavanni mcp`) and **Bearer-authenticated Streamable HTTP** (`/mcp` or `chavanni mcp --http`).

## What leaves your machine

Chavanni keeps your ledger, statements and PANs in your own SQLite database and sends none of them anywhere. It does download public market data. These are all the outside services it contacts, and what each one receives:

| Service | When | What it receives | Reveals your holdings? |
| --- | --- | --- | --- |
| AMFI (`portal.amfiindia.com`) | `sync-nav` | A request for `NAVAll.txt`, the same file for everyone | No |
| NSE archives (`nsearchives.nseindia.com`, `niftyindices.com`) | `sync-bhavcopy`, `sync-equity-metadata` | Requests for the daily bhavcopy zip and the index constituent lists | No |
| GitHub (`api.github.com` and release downloads) | `sync-mf-portfolios`, `sync-historical-nav` | Requests for the latest `captn3m0/india-mutual-funds-info` and `captn3m0/historical-mf-data` archives | No |
| mfapi.in | `sync-benchmark` | A request for one fixed index fund (scheme `120716`, the Nifty 50 benchmark proxy). It is sent whether or not you hold that fund and whether per-holding lookups are on, the same request for every user, so it reveals nothing even if you hold it | No |
| Yahoo Finance | `sync-benchmark` (fallback) | A request for the Nifty 50 index (`^NSEI`) | No |
| **mfapi.in** | `sync-historical-nav` (also run by `sync-all`) | **The AMFI scheme code of each mutual fund you hold**, one request per fund | **Yes**, unless per-holding lookups are off |
| **Yahoo Finance** | `sync-historical-equity` (also run by `sync-all`) | **The ticker of each stock, ETF and SGB you hold**, one request per ticker | **Yes**, unless per-holding lookups are off |

Every service also sees your IP address and the time of each request. No request carries a PAN, a name, an amount or a quantity.

**Turning off per-holding lookups:** Settings → Sync & Backups → *Per-holding price lookups*, or the `per_holding_lookups_enabled` app setting (`PATCH /api/settings/preferences` with `{"preferences": {"per_holding_lookups_enabled": "false"}}`). When it is off, no request names a fund or ticker you hold: fund history comes only from the bulk `historical-mf-data` archive (funds missing from it get no back-history), and stock, ETF and SGB history is not backfilled (prices still fill in from the daily bhavcopy from then on). It is on by default.

**PANs in the app:** URLs, API filters, note keys and links identify a PAN only by the opaque `pan_id` from `/api/meta`. Both `chavanni web` and `chavanni mcp --http` refuse any request whose query has a `pan`-like key or a PAN-shaped key or value on any path. The query is split on `&` and `;`; the raw text and every percent-decoded round of keys and values (up to eight rounds; anything still changing after eight is treated as suspicious and refused) are checked. In any round, a key is `pan`-like when stripping `[]`, NUL, `;` and whitespace leaves `pan` in any case, and any key or value containing a PAN-shaped token is refused. They return a plain `400` with `Cache-Control: no-store`, no `Location` and nothing echoed before authentication or any lookup; a `HEAD` refusal carries the same headers and no body. Both servers disable automatic trailing-slash redirects. Unknown API paths return `404`, and unsupported methods such as `HEAD` on GET-only endpoints return `405`. When the SPA loads, it removes `pan`-like keys (including from the fragment base) and any query parameter or fragment base containing a PAN-shaped token in the raw text or any decode round (splitting on `&` and `;` with the same eight-round decode cap; a fragment base with a PAN token is dropped whole, and kept query parameters keep their original raw text) from the query and fragment using `history.replaceState` with a same-origin URL. Normal hash routes and opaque `pan_id` scoping keep working. It applies any opaque scope once signed in. As a safety net, `chavanni web` and `chavanni mcp --http` mask anything PAN-shaped in their logs to `******XXXX`: any case, glued to other characters, written with spaces, dashes or `+` (`ABCDE 1234 F`), or percent-encoded, matched in the raw text and after any full percent-decoding round (up to four rounds; a percent escape is never split across a secret boundary) in a request path or query. Note keys containing a PAN are refused. PAN-shaped labels are masked wherever a label is shown or returned, including MCP `list_pans`. The screens mask PANs to `••••••XXXX`; each one has a reveal button, and privacy mode (`P`) always masks. CSV download URLs and file names never contain a PAN (files are named after the PAN's label). The file contents do: the Schedule 112A, income and full ledger CSVs have a PAN column, because they are records of whose gain, income or transaction each row is.

## Quickstart

You can run Chavanni either **directly** on Linux (`uv` + `pnpm`) or with **Docker Compose** (two containers: `web` + `scheduler`).

### Option 1: Direct (`uv` + `pnpm`)

```bash
uv sync --python 3.12
pnpm --dir frontend install
pnpm --dir frontend build

uv run chavanni migrate
```

Try immediately with the multi-crore 2-PAN family demo portfolio:

```bash
uv run chavanni seed-demo
uv run chavanni auth bootstrap   # prints a 15-minute passkey registration token
CHAVANNI_COOKIE_SECURE=0 uv run chavanni web --host 127.0.0.1 --port 8765
```

Open `http://localhost:8765` (use `localhost`, not `127.0.0.1`: WebAuthn does not allow an IP address as its relying party, so passkeys only work on `localhost` or a domain name). `CHAVANNI_COOKIE_SECURE=0` is for local plain HTTP only; keep the default `Secure` `__Host-` cookie behind HTTPS.

### Option 2: Docker Compose (Web + Scheduler)

Run the workbench (`web`) and DB-backed IST cron scheduler (`scheduler`, configurable in Settings; see [Scheduler behaviour](#scheduler-behaviour)) sharing one image and bind mounts (`~/.local/share/chavanni` and `~/.config/chavanni`):

```bash
mkdir -p ~/.local/share/chavanni ~/.config/chavanni
cp .env.example .env
# Edit .env with your hostname (for rootless Docker/Podman bind mounts, set CHAVANNI_UID=0 and CHAVANNI_GID=0)
docker compose up -d --build
# Optional: seed realistic 2-PAN demo data before registering a passkey
# docker compose exec web chavanni seed-demo
docker compose exec web chavanni auth bootstrap
```

Open `https://chavanni.home.example.com` (the `CHAVANNI_HOSTNAME` you set in `.env`) through Caddy. For a local plain-HTTP trial without Caddy, set `CHAVANNI_COOKIE_SECURE=0` in `.env` and open `http://localhost:8765` (passkeys work on `localhost` or a domain name, never an IP address).

## CLI Commands

| Command | Purpose |
| --- | --- |
| `chavanni migrate [--yes]` | Apply SQLite migrations and enable WAL mode. On an existing older database it prints the from/to schema versions and the `backups/pre-migration` backup folder, asks for confirmation (`--yes` skips the prompt for scripts; non-interactive runs without it refuse), then prints the actual backup file after upgrading. A hot rollback journal is recovered only after an interactive confirmation prompt (or with `--yes`); nothing is written and no lock is taken before confirming. A fresh empty data folder needs no prompt. Backs up an existing database to `backups/pre-migration/` first |
| `chavanni web [--host 127.0.0.1] [--port 8765] [--forwarded-allow-ips ...]` | Serve the SPA, `/api/*`, and `/mcp` Streamable HTTP endpoint; prints the `http://localhost:<port>` URL to open (passkeys require `localhost` or a domain name, never an IP address) |
| `chavanni scheduler [--poll-seconds 20]` | Run the DB-backed IST cron scheduler for sync & backup jobs (the only scheduler; catches up missed runs once at startup) |
| `chavanni mcp [--http] [--host 127.0.0.1] [--port 8766]` | Start the read-only MCP server (stdio by default, or standalone Streamable HTTP with `--http`). The HTTP server binds to loopback and speaks plain HTTP: see [Securing access](#securing-access) before binding it to another address |
| `chavanni mcp-token create [--label "..."] [--expires-in-days N \| --no-expiry] [--pan-id <id> ...] \| list \| revoke <token_id>` | Manage Bearer tokens for remote Streamable HTTP MCP clients (default expiry 90 days, at most 3650; the expiry date is printed in IST, like in Settings; `--pan-id` limits a token to some PANs). `list` is read-only: on a missing database it creates nothing and asks you to run `chavanni migrate`; like `pans` and `secret list`, it uses plain SQLite `?mode=ro` locking and never takes the shared lock or creates `locks/` |
| `chavanni pans` | List each PAN's label, opaque `pan_id` and masked PAN (never the full PAN): the ids `mcp-token create --pan-id` takes. Read-only: it does not migrate, never takes the shared lock or creates `locks/`, and asks you to run `chavanni migrate` if the database is missing or older. On a writable folder, plain `?mode=ro` on a current WAL database may create `-shm`/`-wal` sidecars beside it, as any Chavanni service does. It falls back to `immutable=1` only when the folder is confirmed not writable (`0500`) and no sidecars exist; a SQLite open error on a writable folder is refused without using immutable mode, and a read-only folder with sidecars is refused cleanly |
| `chavanni import <file> [--source ...] [--password ...] [--pan ...] [--include-conflicts] [--unmatched-depository add\|skip] [--force-reparse] [--commit]` | Preview (default) or commit a CAS PDF, Zerodha, CDSL DPC9/CSV, or Chavanni CSV file. `--unmatched-depository` answers every depository question group with `add` or `skip` (no default: commit is refused until every question group has an answer) |
| `chavanni run <job>` | Run `sync-nav`, `sync-bhavcopy`, `sync-historical-nav`, `sync-historical-equity`, `sync-equity-metadata`, `sync-mf-portfolios`, `sync-benchmark`, `sync-all`, or `backup` |
| `chavanni secret set <name> \| list` | Store (from prompt) or list AES-256-GCM encrypted secrets. `list` is read-only: on a missing database it creates nothing and asks you to run `chavanni migrate`; it uses the same plain `?mode=ro` read rules as `pans` (no shared lock or `locks/`; `immutable=1` fallback only when the folder is confirmed not writable and no sidecars exist) |
| `chavanni auth bootstrap \| create-session` | Issue a 15-minute passkey bootstrap token or create a local session |
| `chavanni export-openapi --output <path>` | Write the FastAPI OpenAPI JSON schema (the server itself serves no `/docs`, `/redoc` or `/openapi.json`) |
| `chavanni seed-demo` | Seed a realistic 2-PAN Indian family demo dataset |
| `chavanni restore <file>` | Replace the database with a backup file (checked first; the current database is saved). See [Backups & Restore](#backups--restore) |

## Upgrading

**Only `chavanni migrate` and the long-running services (`web`, `scheduler`, `mcp`, including `mcp --http`) may upgrade the schema.** Every other command that opens an existing out-of-date database refuses: it exits non-zero, tells you to run `chavanni migrate`, and leaves the database folder untouched (byte-identical files, no backup, `locks/database.lock` or SQLite `-shm`/`-wal` sidecars created). This covers read-only commands such as `pans`, `mcp-token list` and `secret list`, as well as `seed-demo`, `import`, `run` (including `run backup`), `auth`, `mcp-token` and `secret`. Current-schema listings (`pans`, `secret list`, `mcp-token list`) use plain SQLite `?mode=ro` locking without taking the shared `locks/database.lock`; on a writable folder that may create `-shm`/`-wal` sidecars beside a current WAL database (as any Chavanni service does). They fall back to `immutable=1` only when the folder is confirmed not writable (`0500`) and no sidecars exist, refusing cleanly if sidecars are present; an open error on a writable folder is refused without using immutable mode. A hot rollback journal is refused by reads with a message to start the app or run `chavanni migrate`; interactive `chavanni migrate` asks before rolling it back, and `chavanni migrate --yes` recovers it non-interactively. Commands that sensibly need a database on a fresh install (`seed-demo`, `import`, `run`, `secret set`, `auth`, `mcp-token create|revoke`) can still create a brand-new one, but they never upgrade an existing older database. The read-only listings (`pans`, `secret list`, `mcp-token list`) only read an existing current-schema database; on a missing database, a 0-byte file, or an empty version-0 SQLite file they print a message telling you to run `chavanni migrate` and create nothing. `export-openapi` does not open the database. `restore` is the explicit recovery path: it replaces the live database with a checked backup and upgrades only an older backup on a staging copy (see [Backups & Restore](#backups--restore)); it does not migrate the live database.

To upgrade:

- **Docker Compose:** `docker compose up -d --build` (or pull the new image and `docker compose up -d`). The `web` and `scheduler` services upgrade on start, backing up first.
- **Systemd:** `systemctl --user restart chavanni-web chavanni-scheduler`. Each service upgrades on start, backing up first.
- **Manual/CLI:** `uv run chavanni migrate` on an existing older database prints the current and target schema versions and the `backups/pre-migration` backup folder, then asks for confirmation. After upgrading it prints the actual pre-migration backup file. It refuses when stdin is not a terminal rather than hanging; pass `--yes` in scripts, cron or other non-interactive runs (`uv run chavanni migrate --yes`). A fresh, empty data folder needs no prompt. In Docker Compose: `docker compose run --rm web chavanni migrate --yes`.

If `CHAVANNI_DATA_DIR` or `CHAVANNI_CONFIG_DIR` is set but empty or only whitespace, Chavanni reports a clear error and exits instead of falling back to the default `~/.local/share/chavanni` or `~/.config/chavanni` folder. Unset the variable or set it to a folder path.

## Securing access

- **Files are private to your user.** The data folder (database and its `-wal`/`-shm` files, `imports/` raw statements, `backups/` including `pre-migration/` and `pre-restore/`, `locks/`) and the config folder are created 0700 and their files 0600. Every `chavanni` command sets a `077` umask first, and at every start (of the CLI, and also of the app when another server runs it) Chavanni removes group and other access from looser modes (0644 / 0755), without changing the owner's permissions: an executable file stays executable and a read-only file stays read-only. It only touches the database files, `config.toml`, `master.key` and what is under `imports/`, `backups/` and `locks/`, never other files that happen to share the folder. If it cannot (a file owned by another user, say), it prints a warning naming the path and carries on. Backups you copy elsewhere keep whatever mode the destination gives them.
- **Browser protections.** Every response carries a Content-Security-Policy (same-origin scripts, styles, fonts and requests only; no framing), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: same-origin`; API responses are also `Cache-Control: no-store`. Error pages (a 500) carry the same headers. Inline `style` attributes (charts) are allowed; `<style>` elements and style sheets from elsewhere are not. The server has no `/docs` or `/openapi.json`: Swagger UI loads its scripts from a CDN, which the policy refuses, so use `chavanni export-openapi` for the schema.
- **Sessions.** The database stores only a SHA-256 hash of each session cookie, so a copy of the database or a backup cannot be used to sign in. Settings → Security & Secrets lists every signed-in browser (when it signed in, last seen, a summary such as "Firefox on Linux", the current one marked) and can sign out one or all others. Removing a passkey also signs out every other session (it may have been removed because a device was lost).
- **First passkey.** You can use a full session from `chavanni auth create-session` to register your first passkey under Settings → Security & Secrets. The registration API returns an initial recovery key if none is active, and Settings shows it once with a copy button and a warning to store it safely. Without a full session, first-passkey registration requires a 15-minute, single-use token from `chavanni auth bootstrap`. Passkeys work only on `localhost` or a domain name: WebAuthn forbids an IP address as the relying party, so opening an IP-address URL such as `http://127.0.0.1:8765` shows a message on the setup and sign-in screens to open `http://localhost:<port>` instead, and the server refuses those passkey requests.
- **Guessing is slowed down.** Wrong recovery keys and wrong bootstrap tokens are counted per address and in total: after 5 mistakes from one address (25 from all addresses together) each further mistake adds a wait that doubles from 30 seconds up to 15 minutes, during which every attempt gets `429` with `Retry-After`, even one with the right key. Failures are forgotten after an hour without any. The counters are kept in memory in one web server process: restarting the server clears them, and a second web server (or worker) on the same data folder refuses to start, so the limits cannot be split across workers. Because the limit is global as well as per address, someone who can reach the app and keeps guessing from any address can keep recovery login refused for everyone while they do; the owner can still get in from a shell on the host with `chavanni auth create-session` (or by restarting the server).
- **Per-address limits behind a proxy.** The Docker image and `docker-compose.yml` set `CHAVANNI_FORWARDED_ALLOW_IPS="*"`, so uvicorn trusts `X-Forwarded-For` from any peer and the per-address limit key uses its **leftmost** entry. A proxy that appends to the header (nginx's `$proxy_add_x_forwarded_for`, for example) therefore lets a client choose that key; use a proxy that overwrites the header (Caddy does by default), or narrow `CHAVANNI_FORWARDED_ALLOW_IPS` to the proxy's addresses. The global limit still applies either way.
- **Recovery key.** Settings → Security & Secrets creates a new recovery key at any time, also after the old one was used. The new key replaces the old one, which stops working. It is shown once.
- **MCP tokens** (Settings → MCP & AI Agents, or `chavanni mcp-token create`) can expire (30 days, 90 days, 1 year or never) and be limited to some PANs. A limited token cannot read, or ask for, any other PAN through any of the 12 tools: family-wide results add up only its PANs, and naming another PAN is refused. Results then say their scope is "Selected PANs", not "Family". Find the `pan_id`s with `chavanni pans`. Expired and revoked tokens get `401`. Token hashes are compared in constant time, and `chv_...` tokens are masked to `chv_***` in logs, including when a client wrongly sends one in the query string or percent-encodes it (matched in the raw text and after any full percent-decoding round, up to four rounds).
- **`chavanni mcp` over stdio has no token and no PAN limit.** It runs as you, reads the database directly (read-only) and can read every PAN. Anyone or anything that can start the command, such as the AI client you configured to launch it, sees the whole household. Tokens and PAN limits apply only to the HTTP routes (`/mcp` and `chavanni mcp --http`); use those, with a limited token, when a client should not see everyone.
- **`chavanni mcp --http` serves plain HTTP.** It now binds to `127.0.0.1` by default. If you bind it to another address, Bearer tokens and portfolio data cross the network unencrypted, and it prints a warning saying so. Put a reverse proxy that terminates TLS in front of it (see `deploy/Caddyfile`), or use the `/mcp` route of `chavanni web` behind Caddy.

## Backups & Restore

Backups live under the data directory (`~/.local/share/chavanni/backups/`, or `$CHAVANNI_DATA_DIR/backups/`):

| Folder | Written by | Kept |
| --- | --- | --- |
| `daily/`, `monthly/` | the `backup` job (`chavanni run backup` or the scheduler) | 14 daily, 12 monthly |
| `pre-migration/` | `chavanni migrate` (after confirmation) or a service starting on an older schema (`web`, `scheduler`, `mcp`), named `chavanni-v<old>-to-v<new>-<time>.db` | all |
| `pre-restore/` | `chavanni restore`, holding the database as it was just before the restore | all |

Every copy is made with SQLite's online backup and passes `PRAGMA integrity_check` before it is kept. The one exception: if the database being replaced by a restore is itself damaged (SQLite reports it corrupt or not a database), its files are copied as found, unchecked, into `pre-restore/chavanni-pre-restore-<time>-unverified/`. A failing schema upgrade that is retried (for example by a service restart loop, or by two services retrying at once) reuses its first pre-migration backup as long as the database has not changed and the copy still passes `PRAGMA integrity_check`, so retries do not fill the disk; a damaged copy is kept but replaced by a fresh one. A command that finds another process in the middle of the upgrade for more than 5 seconds stops with an error without taking a backup. Rows that already broke a foreign key before an upgrade (for example after editing the database in the `sqlite3` shell) do not block it; they are listed in a warning and left as they are. If a schema upgrade fails, that upgrade is rolled back completely and the database stays at its previous version; the error message names the pre-migration backup.

To restore a backup:

1. Stop everything that uses the database: the web server, the scheduler, any `chavanni mcp` process (including one started by an AI client) and running jobs. `chavanni restore` refuses to run while any `chavanni` process has the database open, and other `chavanni` commands refuse to start during a restore.
2. Run the restore:

   ```bash
   uv run chavanni restore ~/.local/share/chavanni/backups/daily/chavanni-2026-12-01.db
   ```

   With Docker Compose: `docker compose stop web scheduler`, then `docker compose run --rm web chavanni restore /data/backups/daily/chavanni-2026-12-01.db`.
3. Start the app again.

Before changing anything, `restore` checks the file: it must be a readable SQLite database, pass `PRAGMA integrity_check`, be a Chavanni database, and not come from a newer version of Chavanni (upgrade Chavanni first in that case). A backup from an older version is upgraded to the current schema as part of the restore. A refused file leaves everything as it was. The current database is then saved to `backups/pre-restore/`, so a restore can itself be undone by restoring that file. Your original backup file is never modified.

## Native Systemd & Internal HTTPS

For bare-metal Linux hosts instead of Docker Compose, `deploy/` provides `deploy/Caddyfile` (LAN HTTPS with Cloudflare DNS-01 TLS and no cloud proxying) and two systemd user units: `chavanni-web.service` and `chavanni-scheduler.service`. The scheduler is the same `chavanni scheduler` that Docker Compose runs, so job times come from **Settings → Sync & Backups** on every install, and changing a time there takes effect without a restart.

The units run `~/.local/bin/chavanni`, so they work wherever you cloned the repo. Point that path at your clone's virtual environment once:

```bash
# in your clone, after `uv sync` and `pnpm --dir frontend build`
mkdir -p ~/.local/bin ~/.config/systemd/user
ln -sf "$PWD/.venv/bin/chavanni" ~/.local/bin/chavanni
cp deploy/systemd/chavanni-web.service deploy/systemd/chavanni-scheduler.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now chavanni-web.service chavanni-scheduler.service
loginctl enable-linger "$USER"   # keep them running when you are logged out
```

Both units read optional `KEY=value` lines (for example `CHAVANNI_DATA_DIR=...` or `CHAVANNI_HOSTNAME=...`) from `~/.config/chavanni/chavanni.env`. To run a `chavanni` installed somewhere else, override `ExecStart` with `systemctl --user edit <unit>`.

**Switching from the old timers.** Earlier versions shipped `chavanni-{sync-nav,sync-bhavcopy,sync-mf-portfolios,backup}.{service,timer}` with the clone path `~/dev/chavanni` built in. They ignored the times in Settings and, run alongside the scheduler, would run jobs twice. Remove them, then install the units as above:

```bash
systemctl --user disable --now chavanni-sync-nav.timer chavanni-sync-bhavcopy.timer \
  chavanni-sync-mf-portfolios.timer chavanni-backup.timer
rm -f ~/.config/systemd/user/chavanni-{sync-nav,sync-bhavcopy,sync-mf-portfolios,backup}.{service,timer}
systemctl --user daemon-reload
```

If you changed a timer's `OnCalendar`, set the same time in Settings. The Docker image no longer contains `supercronic` or `deploy/crontab`; the `scheduler` service in `docker-compose.yml` was already the one in use.

### Scheduler behaviour

- **Missed runs are made up once.** When the scheduler starts, each enabled job whose latest scheduled time came after its last successful run (or that has never succeeded) runs once, one job after another. A machine that was off for five days runs each job once, not five times. A laptop that sleeps through a scheduled time runs the job once on waking. Changing a time to one that has already passed today does not start the job straight away. A job already queued or running is not started again, and a startup catch-up that crosses its next scheduled time counts as covering it, so a slow catch-up cannot run the same job twice back to back. The Inbox Auto-sync cards read their schedule text from this same settings API, so changing a time in Settings changes the card.
- **NSE price gaps are filled.** `sync-bhavcopy` fetches the latest Bhavcopy, then fetches any missing weekday in the last 14 days (never before your first trade) for stocks, ETFs and SGBs in your ledger. A day with no Bhavcopy (a market holiday) is recorded as "no data" and not fetched again; a valid file with no rows is retried up to three runs before being recorded as no-data; network or server errors are retried on the next run. Concurrent `sync-all` and `sync-bhavcopy` updates to the holiday/retry state merge atomically.
- **Data dates.** Each feed run records the date of the data it fetched (`data_date` in the job summary). Overview and Settings use the same data date (including `sync-all` runs, and skipping a `sync-all` part that failed, which is recorded as a failed run against that feed). Overview and Inbox show it as "Prices as of 16 Dec · Last checked 23:30" (IST), and a feed counts as stale by the age of its data, using the thresholds in Settings. A run that succeeds but finds only old prices is shown as old.

## Development & Verification

Run the full check suite (ruff lint, a privacy scan of tracked files, pytest suite, OpenAPI TypeScript schema drift check, TypeScript typecheck, and Vite production build):

```bash
./scripts/check.sh
```

The privacy scan (`scripts/check_private_data.py`) fails if any file tracked by git contains PAN-shaped text (in any case, also glued to other letters or digits, such as a PAN+date-of-birth CAS password) other than the made-up sample PANs, a home-folder path (`/home/<user>/`, `/Users/<user>/`), or a private hostname or address (`.lan`, `.local`, `.internal`, `.home.arpa`, `.ts.net`, RFC 1918 and Tailscale IPs). Findings are printed masked. Sample PANs, public hosts and skipped files go in `scripts/privacy-allowlist.txt`, and a single line can carry `privacy-scan: allow`. A personal domain that the scan cannot recognise can be listed as a regular expression in the untracked file `.git/info/private-patterns` (in a `git worktree`, the main checkout's). Binary files (a NUL byte in the first 8 KB: PDF, XLSX, images, UTF-16 text) are not scanned, so do not rely on it for committed statements.

GitHub Actions (`.github/workflows/ci.yml`) runs the same script on every pull request and push to `main`, installing Python 3.12 dependencies with `uv sync --frozen` and frontend dependencies with `pnpm install --frozen-lockfile`, then repeats the pytest suite with `TZ=Asia/Kolkata` (the main run uses `TZ=UTC`).

## Documentation & Roadmap

- [Architecture](docs/architecture.md) — runtime, SQLite WAL schema, ingestion pipeline, tax/analytics engine, interfaces, and security
- [Tax rules](docs/tax-rules.md) — each Indian tax rule the app uses, with sources, evidence level, and known differences with the code (checked by agents, not reviewed by a CA)
- [Design Language](docs/design-language.md) — tokens, typography, number formatting, layout, and shortcuts
- [GitHub Issues](https://github.com/shantanugoel/chavanni/issues) — pending features, parsers, and enhancements

## License

MIT — see [LICENSE](LICENSE).
