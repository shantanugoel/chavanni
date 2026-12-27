# FAQ

### Is Chavanni fully offline?

Your ledger, statements, and PANs stay local, and there are no paid APIs. Chavanni downloads public market data from AMFI, NSE, BSE (only for shares that only BSE lists), mfapi.in, Yahoo Finance, GitHub, and TigZig (fund expense ratios and exit-load terms). Some requests name what you hold: fund codes go to mfapi.in, and Indian and US tickers to Yahoo Finance. Importing a statement, and **Get missing prices** in **Tax → Foreign assets**, can also send tickers of US shares you've since sold. To stop all of these, turn off **Per-holding price lookups** in **Settings → Sync & Backups**; US share prices can then be typed by hand in Holdings. The NPS bulk NAV download is off by default. A phone webhook or a connected app sends out what you allow, once you set it up. Sample mode makes no network requests. See [What leaves your machine](operations.md#what-leaves-your-machine).

### Where do the expense ratios in the plan audit come from?

From [TigZig](https://www.tigzig.com/apis/mf-nav)'s copy of the filings fund houses send AMFI, downloaded weekly. The same file is fetched for everyone, so it says nothing about your holdings. The extra cost of a Regular plan is its value × (Regular ratio − Direct ratio). Where a ratio is missing, unclear or over 45 days old, you see `—` with the reason.

### Does a harvesting suggestion include exit load?

No. **Tax harvesting** shows the fund's published exit-load terms next to each mutual fund suggestion, from the same TigZig file, so you can check them yourself. Nothing is worked out from them: a load can depend on when each unit was bought, and many funds let you sell some units free of it. The terms are today's, so units bought earlier may have different ones. Where the terms are missing, unclear or from a scheme document over a year old, you see `—` with the reason.

### Why can't I create a passkey on `127.0.0.1` or `http://192.168.x.x`?

WebAuthn allows only `localhost` or a domain name as the relying party, never an IP address. Open `http://localhost:<port>` locally, or configure a hostname and HTTPS as described in [Getting Started](getting-started.md#https-hostname-and-passkeys).

### The bootstrap token expired, or I'm locked out of recovery login.

Run `uv run chavanni auth bootstrap` (Docker: `docker compose exec web chavanni auth bootstrap`) for a new 15-minute token. To get in without a passkey, run `uv run chavanni auth create-session` (Docker: `docker compose exec web chavanni auth create-session`) and open the link it prints. It works once, for 15 minutes.

### Passkeys stopped working after a hostname change or restore.

Passkeys are tied to the WebAuthn relying party (`localhost` or the configured hostname). Sign in with the recovery key under **Settings → Security & Secrets** to register a new passkey, or open the link that `uv run chavanni auth create-session` prints and register one there. Restoring at the same address keeps passkeys working.

### Which statement files can I import? My summary CAS has no dates or prices.

Supported: detailed CAMS/KFintech/MFCentral CAS PDFs (MFCentral Detailed CAS from 1 Jan 2023 onwards), NSDL/CDSL demat CAS PDFs, Zerodha Console Tradebook CSV/XLSX, Groww Stocks Order History, INDmoney US Stocks Transaction Report, Kotak Neo Transaction Statement, Kuvera Mutual Fund Trades and Upstox Equity Tradebook CSV, Charles Schwab brokerage and Equity Awards transactions CSV, E\*TRADE At Work Benefit History, Gains & Losses and Cash Transactions XLSX, CDSL Easi DPC9/UDiFF CSV, Chavanni CSV, and any other CSV or Excel file whose columns you match. Use the **detailed** CAS with transactions and folio dates; a summary CAS lacks dates and prices.

### A figure says "Incomplete", "Cost unknown", "Purchase date unknown", or "can't compare". What do I do?

Chavanni never guesses a missing cost or purchase date; it marks affected sales or units as unknown and excludes them from gains and tax rather than treating them as zero. Open **Quality** to see the item, amount affected, and the screen that fixes it, or **Reconcile** for statement differences. Enter missing cost/date from Holdings when known, or import an earlier statement that contains the purchase.

### Why is a sale not counted as a gain?

A sale with no earlier purchase on record (for example because an earlier statement is missing) is listed under sales needing a cost, date, price, or earlier purchase instead of being treated as a zero-cost gain. Import the missing purchase or statement, or enter it manually, then review again.

### What is the difference between Portfolio TWR and XIRR?

**Portfolio TWR** measures portfolio performance against **Nifty 50 TRI**; the difference is shown in percentage points (`pp`). If only the index without dividends could be downloaded, the label says **Nifty 50 (no dividends)**, and the portfolio looks a little better than it should. **Your Money (XIRR)** reflects the timing and size of your own cashflows. Both show one decimal place, with `p.a.` when annualised.

### Why is my PAN shown as `••••••XXXX`? How do I see it?

PANs are masked by default in screens, logs, and MCP output. Each shown PAN has an eye button that reveals that one PAN; privacy mode (`P`) masks all PANs and rupee amounts. URLs and API filters use opaque `pan_id`s rather than raw PANs.

### Is the tax estimate my actual tax liability?

No. It is a worksheet estimate, not tax advice or a filed return. The Tax screen states the date rules were checked and lists what the estimate leaves out (surcharge, cess, slab-dependent gains, some loss set-off, TDS, and more). Rules and evidence are in [Tax rules](tax-rules.md); worked examples are in [Tax examples](tax-examples.md).

### Does Chavanni support NPS tax or withdrawals?

NPS withdrawals, exit/annuity tax, and Tier II sales are not supported. NPS is left out of realized gains, harvesting, and set-off; Tier I is marked **Locked**. Contributions, scheme changes, charges, and NAVs are supported. See [NPS](nps.md).

### Where is my data stored, and how do I move or back it up?

Data is in `~/.local/share/chavanni` and config in `~/.config/chavanni` by default. Use **Settings → Sync & Backups** for daily/monthly backups, a second backup folder (encrypted if you set a passphrase), and encrypted full backups. A complete move needs `chavanni backup-encrypted` (which includes the master key and raw statements) followed by `chavanni restore`. See [Backups and restore](operations.md#backups-and-restore).

### Is my data encrypted?

The database, local backups, and saved statements are readable files, private to your user account; saved passwords inside the database are encrypted. Turn on disk encryption (FileVault, BitLocker, or LUKS) to protect the computer itself. For copies that leave it, set a passphrase on the [second backup folder](operations.md#encrypting-the-second-folder) or download an encrypted full backup. You can also choose not to keep [original statements](operations.md#original-statements).

### Leave sample data — does it touch my real portfolio?

No. Sample data lives in its own folder with its own database, master key, and backups. Click **Leave** in the sample banner; only the sample folder is deleted. CLI and MCP use real data unless `--sample` is passed.

### Why does a command say "run `chavanni migrate`"?

Only `chavanni migrate` and long-running services (`start`, `web`, `scheduler`, `mcp`) may upgrade the database schema. Other commands refuse an out-of-date database and leave it untouched. Run `uv run chavanni migrate` (or restart the services) as described in [Update or switch](updating.md#how-database-upgrades-work).

### The server fails to start because port 8765 is in use.

`chavanni start` and the desktop apps take the next free port by themselves. With `chavanni web`, choose another port with `--port <number>` and open that URL. Ensure only one web server runs against a data folder; a second refuses to start so in-memory rate limits cannot be split across workers.

### Can an AI client see every PAN?

- `chavanni mcp` over stdio runs as you and can read every PAN.
- HTTP MCP (`/mcp` or `chavanni mcp --http`) requires a Bearer token. Create one with `chavanni mcp-token create --pan-id <id>` to restrict it to selected PANs and optionally set an expiry.
- `chavanni mcp --http` serves plain HTTP; keep it on loopback or put it behind a TLS proxy.

See [CLI & MCP](cli-and-mcp.md#mcp-server).

### How do I develop or run the test suite?

Run `./scripts/check.sh`. See [Development](development.md) for individual commands.
