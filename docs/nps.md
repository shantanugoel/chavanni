# NPS (National Pension System) holdings

Chavanni keeps NPS schemes in the same append-only ledger as other instruments: one `nps` instrument per scheme and tier, one `nps` account per PRAN and tier.

## Model

- **Instrument:** `kind = 'nps'`. `ticker` and `metadata.scheme_code` hold the scheme code; `amc`/`metadata.pension_fund_manager` hold the pension fund manager; `metadata.asset_class` is `E`, `C`, `G`, or `A` when known; `metadata.tier` is `I` or `II`. A scheme is identified by scheme code + tier.
- **Account:** `kind = 'nps'`, `institution` = `NPS Tier I` or `NPS Tier II`, `external_id` = the 12-character PRAN. Screens, previews, logs, errors, and MCP mask PRANs to `******XXXX` (last four only); the raw value stays in the database and full archive so restore works.
- **Contributions:** stored as `BUY` with units and amount = units × NAV. Optional `detail` fields `employee_amount`, `employer_amount`, `voluntary_amount`; if any is entered, all three must add up to the total. Forms, edits, and Chavanni CSV accept the same fields.
- **Scheme changes:** a non-taxable move within a tier or from Tier II to Tier I. The manual form still takes one debit and one credit on the same day. It suggests `units_out × NAV_out ÷ NAV_in` when both NAVs exist. Use the units on your statement if they differ.
- **Statement imports:** in `statement-v1` or Chavanni CSV, give one or more `TRANSFER_OUT` rows and exactly one `TRANSFER_IN` the same `change_id`. Use a different scheme on each row. For multiple debits or a later credit, the ID is required, the PRAN and PAN must match, and the credit must be 0–30 days after **each** debit. A single unambiguous same-day pair can still omit the ID.
- **Amounts:** `change_amount` is the positive rupee value moved, not the purchase cost. For multiple debits, supply it on every row. For one debit, omit it on both rows or supply it on both. The total debits must match the credit within ₹0.01. The ledger stores zero for `amount`, `price` and `fees` on the change rows.
- **Example:** on 2 December, C sends ₹1,850 and G sends ₹920. On 5 December, E receives ₹2,770 for 277 units. Of those units, 185 come from C and 92 from G. Portfolio value excludes the transferred units until 5 December. Time-weighted return accounts for the value leaving and arriving on the actual dates, without treating the gap as a loss or gain.
- **Replay across changes:** `match_nps_scheme_changes` links the rows by ID. Replay splits the credit by the rupees each scheme sent, then by the units taken from each purchase in FIFO order. Each share keeps its original cost, fees and purchase date. Missing history affects only that share. The last share takes the rounding remainder. Backdated changes recompute the lots; chains replay in dependency order and cycles settle with repeated passes.
- **Group integrity:** deleting any row reverses the whole change. To correct it, delete the change and enter it again. Imports check the rows they insert or replace and existing rows of the same change. Archive checks ignore reversed rows. Undo includes all linked schemes, including chains of changes.
- **Charges:** stored as a `TRANSFER_OUT` marked `nps_charge` with zero amount. Units are cancelled without a taxable sale or unvalued transfer, leaving remaining cost on remaining units so gain/loss shows value lost. Unknown cost stays unknown. If all units are cancelled, the cost carries to the next contribution or incoming scheme change in that scheme and tier. Shortfalls use the ordinary 409 confirmation.
- **NAV:** stored in `prices` (`protean_nps_nav` from the official bulk file, or `manual`). One validator handles feed, manual entry, CSV, and archive: plain ASCII decimal, above zero, up to 15 integer / 8 decimal digits, no exponents or underscores. A feed file needs at least one row for its own date; its other rows can be up to 7 days older, and each NAV is saved under its own date. Any later or older row refuses the whole file. Prices load for any NPS instrument with ledger events and travel in the full archive.
- **Returns and health:** after a scheme change, that scheme's own XIRR is left out with reason "units moved between NPS schemes" (`nps_scheme_change`), shown in holding, NPS panel, API, and MCP. Person, family, and whole NPS-bucket returns still count both sides. `DIVIDEND`/`INTEREST` on NPS are refused; a contribution needs NAV > 0. When replay carries cost and dates through a change, rows show no unknown-cost/date/value labels and Quality adds no item; otherwise Quality names the original old scheme and missing contribution with a link to add it (never an edit of the change row). Matched own-account transfers and fund mergers use the same replay-aware event-quality rule.
- **PRAN masking:** follows account kind, never number shape. Fund folios stay as stored. Logs mask PRANs known from the database or following the word "PRAN" (including spaces/dashes and `pran=...`), while unrelated 12-digit numbers such as timestamps stay.

## Tax

NPS withdrawals, exit/annuity tax, and Tier II sales are **not supported**. The app shows **"NPS tax isn't supported yet"** and never a figure or ₹0 as if known. NPS is left out of realized capital gains, loss set-off, harvesting suggestions, and bonus stripping. Tier I is marked **Locked** and no screen offers withdrawals. Holding detail, NPS panel, tax report row, and MCP output use the same wording.

## Official bulk NAV source (off by default)

Automatic download of the daily Protean eGov (NPS CRA) bulk NAV file is **off by default** (`app_settings.nps_nav_feed_enabled = false`):

`https://www.npscra.proteantech.in/download/NAV_File_DDMMYYYY.zip`

Turn it on only in **Holdings → NPS** with "Download NPS NAVs automatically". Nothing is requested before that. The switch sits beside one sentence describing the download and a link to the terms.

### Terms

The Protean CRA Terms of Use (<https://www.npscra.proteantech.in/terms-of-use.php>, checked 19 December 2026) permit downloadable information only for personal, non-commercial informational use, prohibit copying/posting it on a networked computer or broadcasting it, and prohibit modification, reuse on another website or networked environment, or other non-personal use without written consent. Those clauses do not clearly allow a self-hosted server on a network to fetch this file automatically, hence the opt-in. Chavanni makes no claim that the terms allow it; users choose for themselves and should leave it off if unsure or for commercial use.

When enabled, Chavanni sends plain `GET` requests with the generic `User-Agent: Mozilla/5.0`, no cookies or authentication, and nothing about the user or project. It sends no holdings, schemes, PAN, or PRAN list; it matches downloaded scheme codes to local records and leaves the content unmodified locally. A sync makes at most a few requests (one per recent weekday, looking back at most 7 calendar days). HTTP 429/5xx answers are errors and retry next run; a night with no published file does not invent a NAV.

### Format

The ZIP contains a headerless CSV `NAV_File_DDMMYYYY.out` with six columns:

```
NAV date (MM/DD/YYYY), PFM ID, PFM name, scheme ID, scheme name, NAV
```

A file observed 17 December 2026 had 295 rows (ignoring `__MACOSX/._...` metadata) with values such as `12/17/2026,PFM001,SBI PENSION FUNDS PRIVATE LIMITED,SM001003,SBI PENSION FUND SCHEME E - TIER I POP,59.0291`. The 18 December file was not yet published when checked on 19 December morning (HTTP 404), so sync falls back over recent weekdays. The 23 December file had 297 rows for that day and also repeated LIC's 36 rows for 22 December, unchanged. The date-in-filename URL appears stable but is an undocumented website download, not a published API; a change shows up as a failed sync in Quality. Parsing is strict: wrong column count, invalid/future date, a date after the file's or more than 7 days before it, no row for the file's own date, invalid PFM/scheme/name or NAV (plain decimal > 0, at most 8 decimals), duplicate conflicting row, or damaged/empty ZIP refuses the whole file before writing any price. Only schemes already in the ledger receive prices; the catalogue is not created from the feed.

NPS Trust's `https://npstrust.org.in/nav-report-excel` is not used: it has no terms allowing automated download and says "All rights reserved".

### Entering NAVs without the feed

Use **Holdings → NPS → Enter NAV** (`POST /api/nps/schemes/{instrument_id}/nav`, stored with source `manual`), or import a full ledger archive whose `prices.csv` carries `protean_nps_nav`/`manual` rows. Missing or old NAVs appear in Quality as `price_missing`/`price_stale` like other holdings.
