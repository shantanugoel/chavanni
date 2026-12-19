# NPS (National Pension System) holdings

Chavanni keeps NPS schemes in the same append-only ledger as other instruments. No database
migration is needed: the existing tables already hold the facts in the columns and `detail`
JSON described below.

## Model

- **Instrument (`kind = 'nps'`).** One instrument per scheme. `ticker` and
  `metadata.scheme_code` hold the scheme code, `amc` and `metadata.pension_fund_manager` the
  pension fund manager, `metadata.asset_class` is `E`, `C`, `G` or `A` when known (`null`
  otherwise), and `metadata.tier` is `I` or `II`. A scheme code belongs to one tier. The
  display name is entered by the user or built from the manager, asset class and tier.
- **Account (`kind = 'nps'`).** One account per PRAN and tier. `institution` is `NPS Tier I`
  or `NPS Tier II` and `external_id` is the 12-character PRAN. A PRAN is a personal number:
  screens, previews, logs, errors and MCP output mask it to `******XXXX` (last four
  characters only); the raw value stays in the database and in the full ledger archive so a
  restore brings the account back.
- **Contributions.** Stored as `BUY` events with units (and an amount equal to units × NAV).
  `detail` carries `employee_amount`, `employer_amount` and `voluntary_amount` when the
  contribution split is entered; when any of the three is entered, all three must add up to
  the total amount. The split is optional, and edits and the Chavanni CSV accept the same
  fields.
- **Scheme changes.** Moving units between schemes (within a tier or from Tier II to Tier I)
  is a non-taxable move carrying cost and acquisition dates: one `TRANSFER_OUT` on the source
  scheme and one `TRANSFER_IN` per source lot on the destination scheme, both marked
  `nps_scheme_change` in `detail`. The source account is the PRAN's account for the source
  scheme's tier and the destination account is the PRAN's account for the destination tier,
  created if missing. Cost and fees add up to the paisa; the destination lots keep their
  original acquisition dates.
- **Charges taken by cancelling units.** Stored as a `TRANSFER_OUT` marked `nps_charge`,
  with zero amount, so the units leave the scheme without a taxable sale or an unvalued
  transfer.
- **NAV.** NPS scheme NAVs are stored in `prices` (source `protean_nps_nav` from the official
  bulk file, or `manual` when entered by hand). Like other prices they load for any NPS
  instrument that has ledger events, and the full ledger archive exports and imports them.

## Tax

NPS withdrawals, exit and annuity tax, and Tier II sales are **not supported**. The app
shows **"NPS tax isn't supported yet"** and never a figure or ₹0 as if it were known. NPS is
left out of realized capital gains, loss set-off, harvesting suggestions and bonus stripping.
Tier I is marked **Locked** and no screen offers to take money out of it. The holding detail,
NPS panel, tax report row and MCP output carry the same wording.

## Official bulk NAV source

Chavanni downloads the daily NPS NAV bulk file published by **Protean eGov Technologies
Limited (NPS CRA)**:

`https://www.npscra.proteantech.in/download/NAV_File_DDMMYYYY.zip`

### What its terms say

The Protean CRA Terms of Use (<https://www.npscra.proteantech.in/terms-of-use.php>, checked 19
December 2026) say:

> You may use information on the services purposely made available on the Website for
> downloading, provided that You (1) use such information only for your personal,
> non-commercial informational purpose and do not copy or post such information on any
> networked computer or broadcast it in any media, (2) make no modifications to any such
> information, and (3) do not make any additional representations or warranties relating to
> such documents.

The same terms reserve copying, reproduction, republication and distribution of the site's
content without prior written consent. Chavanni is a self-hosted personal, non-commercial
tool: it downloads this public file for the user's own portfolio, leaves its content
unmodified in the local database, and does not republish it. If you use Chavanni for a
commercial purpose, do not use this automatic feed; enter NAVs by hand or import a full
ledger archive with prices. Chavanni sends plain `GET` requests with the generic
`User-Agent: Mozilla/5.0`, no cookies, no authentication, nothing about the user or the
project, and sends no holding, scheme, PAN or PRAN list: it matches the downloaded file to
local schemes by scheme code in the local database. A sync makes at most a few requests (one
per recent weekday, looking back at most 7 calendar days for the latest published file).
HTTP 429/5xx answers are treated as errors and retried on the next run; a night with no
published file does not invent a NAV.

### Format and how stable it looks

The ZIP contains `NAV_File_DDMMYYYY.out`, a headerless comma-separated text file with six
columns:

```
NAV date (MM/DD/YYYY), PFM ID, PFM name, scheme ID, scheme name, NAV
```

A file observed on 17 December 2026 (`NAV_File_17122026.zip`, fetched 19 December 2026)
contained 295 rows, including a `__MACOSX/._...` metadata entry in the ZIP (ignored) and
values such as `12/17/2026,PFM001,SBI PENSION FUNDS PRIVATE LIMITED,SM001003,SBI PENSION
FUND SCHEME E - TIER I POP,59.0291`. The file for 18 December 2026 was not yet published
when checked on the morning of 19 December 2026 (HTTP 404), so the sync falls back over the
last few weekdays. The date-in-filename URL pattern appears stable (public references use it
for earlier dates), but it is an undocumented website download rather than a published API;
a change to it is detected as a failed sync and reported in Data Health. Parsing is strict:
a wrong number of columns, an invalid date, PFM ID, scheme code or non-positive or
non-finite NAV, a duplicate conflicting row, or a damaged/empty ZIP refuses the whole file
before any price is written, so a bad file changes nothing. Only schemes already in the
ledger get prices; the catalogue is not created from the feed.

### Alternative not shipped

NPS Trust publishes `https://npstrust.org.in/nav-report-excel` (a tab-separated file, about
35 KB and 282 rows on 18 December 2026, columns `ID`, `DATE OF NAV`, `PFM NAME`,
`SCHEME ID`, `SCHEME NAME`, `NAV VALUE`). It is not used: the NPS Trust site has a
Disclaimer and Privacy Policy but no terms allowing automated downloading or reuse, and its
footer says "All rights reserved". Without a clear permission for a private user to download
it automatically, Chavanni does not fetch it.

### Entering a NAV without the feed

Use **Holdings → NPS → Enter NAV** (`POST /api/nps/schemes/{instrument_id}/nav`, stored with
source `manual`), or import a full ledger archive whose `prices.csv` carries
`protean_nps_nav`/`manual` price rows. Missing or old NPS NAVs appear in Data Health as
`price_missing` / `price_stale` through the same quality model as other holdings.
