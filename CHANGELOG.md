# Changelog

Notable, user-readable changes for each Chavanni release, newest first. Each version's section is also used as the GitHub Release notes.

## [Unreleased]

### Added
- **Fixed deposit interest payout:** in **Edit FD details**, set **When bank credits interest**. With **Monthly** or **Quarterly**, **Quality** flags the deposit after 61 or 122 days without a recorded credit, instead of 395, and it's marked estimated and left out of XIRR and TWR until you record one. With **At maturity**, **Quality** stops asking you to record interest before the deposit matures, but the holding stays marked estimated and out of XIRR and TWR. Also returned by MCP, by [shikharvaish28](https://github.com/shikharvaish28) (#622, #627).

### Fixed
- **Dismissing a result message:** the ✕ now sits at the message's top right, not under the text in the Lime theme, or on phones in Glaze, Quartz and Sodium, by [shikharvaish28](https://github.com/shikharvaish28) (#624).
- **Gold bond prices:** Sovereign Gold Bonds are now valued at NSE's published closing price. Chavanni used to take accrued interest out of it, so value and gains were slightly too low. Nothing to do after updating. Reported by [Andy Sen](https://github.com/andy-sen) (#614).
- **Total amount in Add manual transaction:** the **Total amount** box now shows quantity × price as you type, instead of looking like nothing was calculated. You can still type your own total over it, by [shikharvaish28](https://github.com/shikharvaish28) (#619).
- **IBKR statements:** tax on an ADR's dividend, such as a Taiwanese company's, now goes under the country that took it, not the US (left blank with a notice if the statement isn't clear). Split notices show the ex-date, and the statement's total row is no longer listed. Importing the file again doesn't correct dividends already saved, so edit their tax country by hand. By [shikharvaish28](https://github.com/shikharvaish28) (#623).

Other contributors: [Vipanshu Suman](https://github.com/vipu18) (#631)

## [0.8.0] - 2027-01-01

### Added
- **Bonds that repay part of their principal:** add a **Principal repayment** on a bond or debenture with its face value before and after. Your units and purchase dates stay the same and the cost falls in the same proportion. You can now also enter a debenture's **Interest** by hand. Tax on both sales and repayments of bonds is still yours to work out. Suggested by [bhatprshntpm](https://github.com/bhatprshntpm) (#595).
- **Same security, shown twice:** when a broker file without ISINs saved a bond, gold bond or share as its own holding, link it to the one that has the ISIN. Open the holding, choose **Same security → Link to a holding with an ISIN**, and compare units and cost in **Inbox → To review** before you approve. No transaction is changed, and you can undo it. AI agents can propose it through MCP too. Reported by [bhatprshntpm](https://github.com/bhatprshntpm) (#594).
- **If invested in Nifty 50:** **Overview → Your Money (XIRR)** now shows a one-line all-history comparison using the exact same external cashflows and counted value as XIRR (for example `If invested in Nifty 50: 8.3% p.a. · ₹6.75 L ahead`), also returned by `/api/overview` and MCP `get_overview`. Shows `—` with a reason when TRI prices are missing within 15 days, only the price index without dividends is available, or withdrawals pushed simulated units below zero, by [Jatin Rungta](https://github.com/urdarinda) (#590).
- **Gifts between family members:** when both people's demat statements show the same transfer, **Enter cost & date** on the receiver's units now offers the giver's cost and purchase date for you to confirm (#198).
- **NPS:** Import a change to several schemes in the same tier when all credits settle together. Chavanni carries the original purchase dates, costs and fees to each scheme, by [Himanshu Garg](https://github.com/himanshugarg574) (#532).
- **INDmoney US stocks import:** upload the US Stocks Transaction Report as downloaded; a bundled broker recipe reads it in dollars. Recipes can now say `currency = "USD"`, by [shikharvaish28](https://github.com/shikharvaish28) (#478).
- **Exit-load terms in Tax harvesting:** each mutual fund suggestion shows the fund's published exit-load terms word for word, with their source and date, or why they aren't shown. The estimate still doesn't include exit load. Suggested by [pveleneni](https://github.com/pveleneni) (#484).
- **Missed splits:** after you import a share sale with no matching purchase, Chavanni looks through NSE's files for a split that changed the share's ISIN and puts it in your **Inbox** to approve. It stops looking if you turn off corporate-action sync (#464).
- **Dividends announced on shares you held:** a new list under **Tax → Dividends & Interest** shows dividends from NSE's daily files for shares you held before the ex-date, and which ones aren't in your ledger yet. Enter the date received to add one or several at once. It starts from the first file read after you update, by [Rakshith Nettar](https://github.com/RakshithNM) (#522).
- **Look-through ETF overlap and Top pairs view:** disclosed ETFs now appear alongside mutual funds in pairwise overlap (using the same Σ min(wA, wB) formula and ≥40% Summary warning), and you can switch between the full **Matrix** and a ranked **Top pairs** list, by [Kaarthik Rao Bekal Radhakrishna](https://github.com/karthikraobr) (#520).
- **Look-through per-company source breakdown:** expand any underlying company to see the exact rupee amount and share held directly and through each fund or ETF, on desktop and phone, by [Kaarthik Rao Bekal Radhakrishna](https://github.com/karthikraobr) (#527).
- **Look-through fund and ETF drill-down:** expand any covered fund or ETF row to see its top disclosed holdings (with rupee stake and weight) and sector mix, on desktop and phone, by [Kaarthik Rao Bekal Radhakrishna](https://github.com/karthikraobr) (#530).
- **Loss left to carry forward (Schedule CFL):** **Tax → Realized gains**, `/api/gains`, MCP and the tax pack now report unused short-term capital, long-term capital and speculation losses left after set-off, how many years each can be carried (8 years for capital losses, 4 for speculative), the existing "Not verified" set-off note, and `—` / unknown when a sale of the year has no known figure, by [Tejesh](https://github.com/tejavision) (#510).
- **Bulk delete and edit in transaction views:** **Holding detail → Transactions** now has a **Select** toggle for bulk deleting rows (with the same NPS scheme-change, RSU cover-sale and shortfall warnings as Ledger events), and both **Holdings → Ledger events** and **Holding detail → Transactions** now offer **Edit selected** to preview and apply uniform edits (`event_type`, fees, marking cost unknown, purchase date, RSU vest link, grant number and foreign dividend tax country) with an **Undo** option (#535).
- **Interactive Brokers (IBKR) Activity Statement CSV import:** upload USD stock and ETF Activity Statement CSVs (`Performance & Reports → Statements → Activity → CSV`) to import trades, dividends paired with withholding tax (including reversals), and long open positions for reconciliation; non-USD rows, short positions, special codes (`Ca`, `A`, `Ex`), fee rebates, non-equity trades and corporate actions are listed for you to handle by hand, by [Jatin Rungta](https://github.com/urdarinda) (#574).
- **Overview Cashflows by financial year:** the **Cashflows** card on **Overview** now lets you switch between **12M** and **By FY** (Indian Apr–Mar financial years, defaulting to the last 5 FYs with a **5Y** / **All** toggle when there are more) and between **In / Out** and **Net**, marking unclear periods with their backend reason notes and surfacing scope-level notes for unplaced items, by [Jatin Rungta](https://github.com/urdarinda) (#573).

### Changed
- **Market caps for smaller companies:** Look-through and the Summary's market-cap mix now use AMFI's half-yearly list for shares that NSE's index lists leave out, so less of your equity shows as **Unclassified**. Takes effect at the next sync. Suggested by [bhatprshntpm](https://github.com/bhatprshntpm) (#592).
- **Inbox → To review** shows every request in the same order, without boxes inside boxes. Its buttons stay in one place, holdings and transactions in it are links, and on a phone it opens over the list. By [Vijay Singh](https://github.com/vijayksingh) (#498).
- **Summary, Quality and Look-through:** headline KPIs, movers, legends and coverage cards now use compact Indian formatting (`L` / `Cr`, whole rupees below ₹1 L) with exact rupee hover tooltips, and Look-through margin notes use the same compact format, while Net worth, 1D change, tables, detail panels and Tax remain exact, by [Ishpreet S](https://github.com/raro123) (#521).

### Fixed
- **Quality:** a feed you switched off now shows **Off** instead of a green **Fresh** badge, even if it has never run, and tax notes no longer show an internal documentation path (#565).
- **Shares of a company that merged:** the "Price is old" warning on an Indian share now also says to check whether the company merged or stopped trading, and where to record a merger, instead of only telling you to run the price sync (#603).
- **`chavanni mcp --read-only`** no longer offers AI apps the three tools that submit statements or propose changes. They were already refused when called (#564).
- **Manual transactions:** blank totals now round to the nearest paisa from the exact quantity and price, including NPS contributions. You can enter fees or brokerage when recording a trade, by [zhishuo](https://github.com/papiloon) (#601).
- **Inbox with reduced motion:** a request with a long title no longer flickers between two sizes when your system is set to reduce motion.
- **London (`LSEETF`) and Xetra (`IBIS`, `IBIS2`) USD ETF prices:** `sync-us-prices` now queries Yahoo Finance `.L` tickers for `LSEETF` holdings (never the bare US ticker, keeping USD and own-price checks), skips `IBIS` and `IBIS2` so you're prompted to enter prices by hand, and clears previously saved `yahoo_us` prices, mismatch flags and split notes for those venues while keeping hand-entered prices, by [Jatin Rungta](https://github.com/urdarinda) (#587).
- **Clearer labels and a missing button:** importing a file with only closing balances now says **Commit 2 snapshots** instead of **Commit 0 transactions**, the **Source** column in **Holdings → Ledger events** shows names such as **Entered by hand** instead of codes, and a missing rate under **Tax → Foreign assets** has an **Enter exchange rate** button, by [crank4giri](https://github.com/crank4giri) (#584).
- **File errors in Inbox:** an old `.xls` workbook, also one renamed to `.csv`, and a `.csv` that isn't text now say to save the file as `.xlsx` or `.csv` instead of offering column matching, which couldn't read them. A PDF that opens with your password but isn't a CAS no longer says it's locked, Chavanni CSV errors name the line once, and `statement-v1` errors name the field again (#558).
- **Zerodha tradebook:** two rows with the same trade ID but a different quantity or price are now both kept, with a warning in the preview, instead of the second being dropped as a repeat. A Zerodha Holdings CSV now says to download the Tradebook instead of offering column matching, and an unknown status in a workbook with several sheets names the right column (#557).
- **Family members:** the person you choose at the top stays chosen when you refresh the page, instead of going back to **Family (All PANs)** (#555).
- **Settings → Family & PANs:** renaming the Primary person no longer removes their Primary role, and the page says when a PAN you type is already in your family. Foreign broker accounts (E\*TRADE, Charles Schwab, INDmoney US) no longer ask which Indian demat they settle into, an account named only after its broker shows the name once, and full PANs are no longer kept in the page behind the owner list (#554).
- **Phones and laptops:** the theme menu on the sign-in screen no longer goes off the top of a phone, percentages under the Look-through sector chart no longer run together, and Holdings and NPS tables show every figure up to XIRR on a 1280px screen, also NPS beside an open holding, by [crank4giri](https://github.com/crank4giri) (#578).
- **Holdings:** the NPS section no longer stays above **Open lots** and **Ledger events**, and when deleting a transaction would leave a sale without enough purchases, the page now moves to the warning instead of leaving it off screen, by [crank4giri](https://github.com/crank4giri) (#577).
- **Foreign holdings:** a share or ETF priced in a foreign currency no longer offers to mark it as listed in India when its ISIN is missing, by [zhishuo](https://github.com/papiloon) (#602).
- **Foreign ETFs in Look-through and Overview:** a foreign equity marked as **ETF or fund** now moves out of direct company exposure and **Direct Stocks** into **ETFs** (or **Gold & SGB** for gold and silver ETFs) across Look-through, Overview Asset Mix, and plugin views (#547).
- **Overview allocation quality and flat XIRR:** asset allocation rows with snapshot-only fixed deposits or unknown-cost holdings now show an incomplete badge, note the balance left out of invested and gain, and mark partial gains as costed holdings only; flat 0% returns now display `0.0%` instead of `-0.0%` (#548).
- **Fractional share units:** Holdings, Open FIFO lots, and Transactions now keep exact unit precision from the API so fractional shares round once consistently instead of double-rounding (#549).
- **Figures in tables** now line up: units, gains and returns in Holdings, NPS and the asset allocation summary, and the total row in the Glaze and Quartz themes. By [Vijay Singh](https://github.com/vijayksingh) (#516).
- **Empty section on Overview:** selecting an empty Stocks, ETFs, NPS, Fixed/Gold or Mutual Funds view (or an empty person when your ledger already has accounts) now shows guidance for that view instead of the new-user CAMS mutual fund setup panel. Reported by [Prateek Sharma](https://github.com/pratts) (#508).
- **US shares with a split recorded a few days off:** TWR now leaves out just that share and names it, instead of showing `—` for the whole portfolio when money moved between the two dates (#463).
- **Holdings total weight:** when you search or filter, the total row now shows how much of the total value those holdings make up, instead of always 100% for a search or `—` for a filter.
- **E*TRADE reversals and skipped rows:** a day whose Cash Transactions rows take back a dividend or return tax is now left out with a warning to enter it by hand, instead of being added wrong, and a skipped RSU vest or cover sale is no longer counted as a holding change or a duplicate (#451).
- **Missing exchange rates:** a holding with a saved price but no exchange rate is no longer reported as having no price, rows waiting only on a rate link to it instead of **Enter cost** (only for currencies whose rate you can enter), and quality notes give one instruction instead of two (#450).
- **Look-through:** ETFs imported before the first **Sync feeds** are now matched by their AMFI name instead of showing **No portfolio disclosure**. Takes effect at the next sync. Reported by [Prateek Sharma](https://github.com/pratts) (#492).
- **US shares:** when the split ratio you recorded differs from Yahoo Finance's on the same day or a few days apart, Holdings shows both ratios so you can check the existing split, by [zhishuo](https://github.com/papiloon) (#496).
- **Column matching by keyboard:** a key typed as soon as a dropdown gets focus is no longer ignored when matching a file's columns. These dropdowns now open as your browser's own list (#466).
- **Damaged UTF-8 files:** a CSV marked as UTF-8 that has a damaged character is now refused, naming the line, instead of being read with other names garbled (#454).
- **NPS withdrawal fees:** `/api/gains` and the tax pack's `sales_left_out.csv` now show the fee you recorded instead of 0.00, or say it's unknown when none is recorded (#460).
- **Plan audit:** the yearly extra cost of Regular plans now comes from published Regular and Direct expense ratios, downloaded weekly, instead of an assumed 0.75%, and the 10-year figure is gone. A cost that isn't known shows `—` with the reason. **All Direct** shows only when every fund is known to be Direct; other funds show as Unknown, and Regular funds with no price are listed. Proposed by [pveleneni](https://github.com/pveleneni) (#476).
- **On phones,** Recent activity no longer cuts off the units and amount, and Reconcile no longer cuts off the units it compares, the difference and **Inspect / fix**. By [Vijay Singh](https://github.com/vijayksingh) (#473).
- **WSL:** When no Linux browser is available, local sign-in opens in the Windows browser, by [Ashish Agrawal](https://github.com/ashishagrwl) (#604).
- **Holdings:** a share's price chart no longer shows a false crash after a split or bonus. Earlier prices are shown per share as shares are today, by [AjanRaj](https://github.com/ajanraj) (#469).
- **Splits that change the ISIN:** **Backfill history** now finds the split and the ISIN change together whichever day you start from, also when an earlier backfill missed one, and says when an NSE file couldn't be read. An Indian share sale with no matching purchase now says a split may be missing and where to look. Reported by [Rishi Chhabra](https://github.com/rishichhabra08) (#464).
- **Prices:** filling a gap in a share's price history no longer replaces right prices with wrong ones when Yahoo Finance leaves out a consolidation (a reverse split). **Sync feeds** tries again next time, by [AjanRaj](https://github.com/ajanraj) (#467).
- **Indian shares with an unrecorded split or bonus:** shares held before it keep their price from before it, with a note to record it, instead of the new price on the old number of units. With more bought since, their value shows — until you record it. Statements that already count the new shares need nothing (#482).
- **Indian prices after fixing a split or bonus:** when you correct or remove a wrong ratio, the next **Sync feeds** lowers the past prices the mistake had raised. If some are still too high, run `chavanni run sync-historical-equity` to reload them (#449).
- **Get missing prices:** a run cut short by stopping Chavanni is no longer left marked as running (#449).
- **Imports with a blank ISIN:** a file with the same symbol on rows with and without an ISIN no longer saves them as two shares. It's now refused before anything is saved, naming the symbol and ISIN to fill in. Reported by [pratts](https://github.com/pratts) (#479).
- **US shares with an unrecorded split:** after you buy, sell or receive more, their value shows — until you record the split, instead of a figure several times too high, and the chart and returns no longer use it. Reported by [shikharvaish28](https://github.com/shikharvaish28) (#477).
- **EPF, PPF and FD amounts in privacy mode:** file previews, **Read this file again** and undo no longer show these balances' amounts as units, and the sample rows in column matching are masked too (#472).
- **Tiny unit changes:** a change in the fifth decimal place or beyond now shows before and after in **Inbox → To review** instead of **No change** (#472).
- **Proposed edits on phones:** long field changes, such as an RSU's employer value, now wrap instead of running off the screen (#472).
- **Editing an RSU vest:** clearing **Vested shares** or **Withheld shares** no longer says it saved while changing nothing. It's cleared, or refused with the reason when the other figures wouldn't add up (#452).
- **File errors about vests and cover sales:** CSV and `statement-v1` errors now name the row at fault instead of the first row (#452).
- **Set price** now shows for a share, ETF, mutual fund or gold bond held in rupees that has no price (#452).
- **Foreign dividends:** the **Tax date** you're adding is no longer cut off, on a phone or in the side panel on a wider screen (#452).
- **KFintech CAS stamp duty:** a stamp duty row that the PDF prints again at the top of the next page is no longer counted twice. To correct an earlier import, choose **Read this file again**. By [Akash Agarwal](https://github.com/akash2991) (#501).
- **Holdings:** after a split or bonus, **Enter price by hand** no longer starts with the adjusted price. Saving it unchanged used to divide the price again, by [AjanRaj](https://github.com/ajanraj) (#511).
- **Corporate actions:** the preview of a split or bonus no longer shows notes about unrelated mergers, or another person's account in one person's view, by [AjanRaj](https://github.com/ajanraj) (#512).
- **E\*TRADE imports:** universal CSV and `statement-v1` rows for `E*TRADE` / `STOCK-PLAN` now reuse the existing `broker` account instead of creating a duplicate `demat` account, by [Jatin Rungta](https://github.com/urdarinda) (#523).
- **Schedule 112A CSV:** the standalone download now masks PANs in share names and rounds amounts to paise (`ROUND_HALF_UP`) the same way as the tax pack (#550).
- **Tax pack ESPP warning:** when an ESPP employer value is below the price paid, the warning shown on **Tax** now also appears in `foreign_sales.csv`, `capital_gains.csv`, and `summary.html` (#551).
- **Secret and sign-in validation errors:** HTTP 422 responses no longer echo submitted values or validation context, keeping secrets, recovery keys, sign-in codes, and passphrases out of error replies (#552).
- **Phone webhook URL validation:** saving a custom or `ntfy` webhook now rejects disallowed literal IP targets (such as cloud metadata addresses, or local IPs when **Allow local address** is off) immediately instead of storing them (#552).
- **Consistent masked PAN display:** **Quality** now shows the household member's label alongside a six-bullet masked PAN (`••••••XXXX`), matching **Summary** margin notes and the rest of the app (#553).
- **Settings:** saving, pausing or running one job in **Sync & Backups** no longer throws away the other schedules and day limits you've changed but not saved, by [AjanRaj](https://github.com/ajanraj) (#534).
- **Indian prices after a wrong split or bonus:** daily syncs no longer raise saved Yahoo closes when Yahoo Finance omits an earlier consolidation or shifts a split's date by a few days (#513).
- **Repeated rows in broker and column-matched files:** imports now skip exact repeats with the same trade or transaction ID, as in an Upstox tradebook, instead of doubling your units, and warn about other rows that share an ID. To correct an earlier import, choose **Read this file again**. By [Himanshu Garg](https://github.com/himanshugarg574) (#576).
- **Secrets on the command line:** `chavanni secret set` now refuses names the web app doesn't accept, and reads a piped value instead of waiting for you to type it. New `chavanni secret delete <name>`, and secrets saved earlier under names with spaces, slashes or punctuation can now be deleted in **Settings** too (#562).

Other contributors: [Jatin](https://github.com/jatingodnani) (#519, #537), [Tejesh](https://github.com/tejavision) (#515), [Rakshith Nettar](https://github.com/RakshithNM) (#506)

## [0.7.0] - 2026-12-27

### Added
- **Indian tax on foreign shares:** once you say on **Tax** that a person was resident and ordinarily resident for the year, foreign company share sales, RSU and ESPP sales, and foreign dividends count in their gains, income and tax pack, using SBI month-end rates, with the other common method shown beside each sale and foreign tax shown in rupees. Everything foreign is marked "Not verified"; foreign ETFs and funds and sales before 23 July 2024 stay "work this out by hand".
- **Schedule FA and foreign tax:** **Tax → Foreign assets** and the tax pack list each foreign purchase's first, highest and closing value, dividends and sale proceeds for the calendar year, and foreign dividends and tax by country for Form 67 or 44. What's missing is named, and everything is marked "Not verified". Connected apps get the same from `get_foreign_tax_worksheets` and `GET /api/ext/foreign-tax-worksheets`.
- **Charles Schwab import:** upload the brokerage history and Equity Awards CSVs as downloaded, in any order, to add trades, dividends and tax withheld. Vests, ESPP purchases, transfers and splits are listed in **Inbox → History** for you to enter, and an award sale names the vests it needs before its gain is worked out. The Equity Awards file names no account, so each new upload asks whose it is.
- **Kotak Neo import:** upload the Transaction Statement CSV as downloaded; a bundled broker recipe reads it, by [shikharvaish28](https://github.com/shikharvaish28) (#404).
- **E\*TRADE Stock Plan imports:** import E\*TRADE At Work Excel exports directly in **Inbox** — `BenefitHistory.xlsx` (RSU vests with net-share withholding or gross-with-tax warnings, ESPP purchases at purchase-date FMV, and explicit notices for unsupported Options), `G&L_Expanded.xlsx` (RSU/ESPP sales with order grouping and exact Vest Date FMV recovery), and `Cash_Transactions_*.xlsx` (US dividends paired with same-day non-resident tax withholding and holding linking). Wrong reports (`ByBenefitType.xlsx` and 90-day statement PDFs) show At Work export guidance, **Quality** reminds you if a companion `G&L_Expanded.xlsx` or `BenefitHistory.xlsx` is missing, and the built-in parser takes over automatically from any earlier saved column mapping for these reports. The files name no account, so each new upload asks whose it is.
- **RSU vests & sell-to-cover:** record RSU vests in rupees or US dollars via **Add transaction**, Chavanni CSV, and `statement-v1`, with net-share withholding (recording only shares received, never as a sale), linked cover sales drawn directly from their vest's lot (even alongside older lots, same-day trades, or splits in between), optional employer rupee FMV per share for tax, and a sample RSU holding in Sample Data mode.
- **US prices & dollar holding detail:** daily US closing prices via Yahoo Finance (behind **Per-holding price lookups**), hand-entered closing prices for any stock, ETF, mutual fund, or SGB, dollar price/cost/value/day-change figures and share-price vs. rupee (FX) gain split on foreign holdings, and a sample US share in Sample Data mode.
- **Foreign-currency trades:** record USD shares, trades, fractional quantities, and dividends (with foreign tax withheld, tax date, and country) via **Add transaction**, Chavanni CSV, and `statement-v1` (MCP and connected apps). **Inbox** previews show the original amount, SBI exchange rate with its date, and rupee equivalent, and returns use cash received after withholding.
- **Exchange rates:** daily USD → INR rates from State Bank of India's TT buying rate (via `sbi-fx-ratekeeper`, with a bundled copy and manual overrides in **Settings → Sync & Backups**), downloaded only when your ledger has a foreign-currency trade.
- **NPS:** Import a scheme change from several schemes into one, even when the credit arrives up to 30 days later, and the ledger CSV export keeps each row's rupees in a new `change_amount` column, by [Himanshu Garg](https://github.com/himanshugarg574) (#370).

### Changed
- **Sample data:** now also shows government and matured gold bonds, a fund switch, an intraday trade, a split, a demerger, a gift, US shares with ESPP, dividends and a full Schedule FA year, a goal projection, a balance that doesn't match, and more to approve in **Inbox**. Leave and reopen it to see the new examples.
- **Settings:** now opens on a new **General** tab holding Theme and restoring dismissed margin notes.
- **Inbox → To review** says what changes when you approve: each figure before and after, with the difference, and "No change" where a total stays the same. By [Vijay Singh](https://github.com/vijayksingh) (#399).

### Fixed
- **Privacy mode:** amounts that still showed in a tax harvesting warning, in notes on holdings and sales (bonus stripping, a cost you entered, stated EPF or PPF balances) and in notices about an imported file are now hidden.
- **Errors:** a database that can't be read now gives an error instead of zero alerts, a file read without your saved columns or broker recipes, or holdings missing earlier import choices, and **Sectors and market caps** shows as failed when none of NSE's lists could be downloaded.
- **Holdings & Summary:** government bonds, state loans and Treasury bills that a broker file lists as shares now count under **Fixed/Gold**, not **Stocks**.
- **Inbox:** a file with no PAN now asks whose a new account is, even when only one person is saved, instead of giving it to them.
- **Inbox:** two dividends that NSE lists in one row, such as an interim and a special dividend, no longer ask for corporate-action details.
- **Prices:** government bonds, state loans and Treasury bills now get an NSE price, by [shikharvaish28](https://github.com/shikharvaish28) (#409).
- **Feeds, Imports & Storage:** Protean NPS NAV downloads now use the safe-egress direct-HTTPS path and fail cleanly on invalid HTTP 200 error pages instead of skipping them, Zerodha and CDSL statements in UTF-16 or Windows-1252 decode cleanly without mangling non-ASCII names (and reject undecodable bytes with a clear message), and a disk-full error while writing a pre-migration backup fingerprint cleans up both its temp file and unused backup copy.
- **Tax & Ledger:** multi-lot FIFO sales and partial lot disposals now conserve exact paise without ±₹0.01 rounding drift (and dividend/income rounding now uses half-up to match tax), segregated-fund cost warnings travel with affected lots across own transfers without leaking to new purchases, cancelled-unit NPS charge cost now carries into incoming scheme changes as well as contributions, and post-2026 SGB maturity exemption checks a 30-day pre-issue lower bound.
- **CDSL Easi statements:** rows that leave a share's balance unchanged, such as an early pay-in mark and its release around a sale, are no longer asked about as extra credits and debits, by [Himanshu Garg](https://github.com/himanshugarg574) (#405).
- **Government bonds:** ordinary government bonds in CDSL and CAS statements are no longer treated as Sovereign Gold Bonds or taxed as such, and ones already saved that way are corrected when you update. Like other bonds, their sales are left for you to work out.
- **NPS NAVs:** a daily Protean file that also lists some NAVs from an earlier day is now read, with each NAV saved under its own date, instead of being refused.
- **Quality:** restoring a backup no longer shows that backup as a failed run.
- **Tax pack:** each statement in the accounts list now shows its own date, not the newest statement's, by [AjanRaj](https://github.com/ajanraj) (#397).
- **Summary:** TWR now reports a total wipeout as -100.0% instead of skipping it (and marks zero-price gaps as unknown), hides the Nifty 50 headline when benchmark history covers only a short tail of the period, and XIRR finds close/extreme roots without warning when only one real root exists.
- **Summary:** selling one holding and buying another the same day no longer dilutes Portfolio TWR: a 10% gain before the switch shows as 10%, not 4.8%.
- **Summary:** same-day NPS scheme changes involving a scheme with missing purchase history or missing NAV no longer distort portfolio TWR.
- **Summary:** Portfolio TWR no longer shows a large false gain or loss when you buy much more than you already held, or trade within a day, by [Karan Sharma](https://github.com/mr-karan) (#369).
- **Tax & Holdings:** shares and ETFs without an Indian ISIN no longer get Indian listed-share tax rates (s.111A/s.112A), intraday speculative matching, or Indian price/sector lookups until you confirm whether they are listed in India. You will be asked once in **Quality** for any holding saved without an ISIN (price updates pause for those until answered), and if you previously entered a foreign share by a ticker that also exists on NSE (such as `INFY`), check it in **Holdings** (and any saved column mappings in **Settings → Sync & Backups**) in case it was matched to the Indian company.
- **Summary:** Portfolio TWR no longer shows a large false gain after a split and a bonus on the same day, when Yahoo Finance lists only one of them. Once you've recorded both, **Sync feeds** corrects the older prices, by [AjanRaj](https://github.com/ajanraj) (#418).
- **Holdings:** a warning that a bonus doesn't match the statement now shows only on that share, not on every holding, by [AjanRaj](https://github.com/ajanraj) (#395).
- **Summary:** Monthly Cashflows no longer counts a repeat statement with unchanged holdings as new money in, by [AjanRaj](https://github.com/ajanraj) (#348).
- **Look-through:** a Regular mutual fund whose name in your statement doesn't say "Regular" is now marked Regular after a price update, with its estimated extra yearly cost, not Direct, by [AjanRaj](https://github.com/ajanraj) (#408).
- **Inbox:** in Quartz, Glaze and Sodium, the note saying what an import still needs is readable again instead of one letter per line.
- **Imports:** a statement with an impossibly large number, such as an account number in the quantity column, is now refused with a message instead of being saved and breaking the ledger export for good.
- **Ledger export:** no longer fails when a trade has an STT credit, or for some bonds in a CDSL or NSDL statement.
- **Column matching:** headings such as "Unit Price" and "NAV per unit" are now suggested as the price, not the quantity, by [AjanRaj](https://github.com/ajanraj) (#357).
- **Summary:** hovering over a long sector name in Top Sectors shows its full name and amount, not a cut-off name and ₹0, by [AjanRaj](https://github.com/ajanraj) (#359).
- **Linux:** the sign-in page opens in your default web browser, not in the app set for `.html` files, by [jains99](https://github.com/jains99) (#352).
- **On phones,** Summary, Asset allocation and Look-through no longer cut off the figures you opened them for, a list's search box fills the width, and a row of tabs fades at the edge that has more. By [Vijay Singh](https://github.com/vijayksingh) (#398).

Other contributors: [AjanRaj](https://github.com/ajanraj) (#388, #415), [Tejesh](https://github.com/tejavision) (#400), [Himanshu Garg](https://github.com/himanshugarg574) (#351)

## [0.6.0] - 2026-12-25

### Added
- **Seven built-in themes**, each in light and dark: Passbook (the default), Graphite, Quartz, Glaze, Lime, Sodium and High contrast. Pick one from the **Theme** button or **Settings → Sync & Backups**. By [Vijay Singh](https://github.com/vijayksingh) (#248), with Graphite following a design by [ayush-that](https://github.com/ayush-that) (#205).
- **Encrypted second backup folder:** set a passphrase in **Settings → Sync & Backups** and copies in that folder become encrypted full backups that restore on a new computer with only the passphrase.
- **Update notice:** **Summary** says when a new version is out and shows how to update the way you installed Chavanni, including Docker and source installs. Docker and source installs now also ask GitHub about once a day; `CHAVANNI_NO_UPDATE_CHECK=1` turns that off.
- **After an update,** a tab that was left open says so and offers **Reload**, from the update after this one.
- **Mac app: update in one click.** Choose **Update and restart** from the menu bar icon, and Chavanni downloads the new version, closes and opens again. If you have 0.5.0, install this version by hand once.
- **Original statements:** choose not to keep imported statement files, and delete the ones already saved.
- **Duplicate** on a transaction in a holding opens a new entry with the same account and amounts, one month later. EPF, PPF and fixed deposit entries can repeat every month until a date you pick, so a year of contributions is one save.
- **Sample data** shows more of the app: trades and a bonus wait in the Inbox to approve, reject or undo, with a fixed deposit, a plugin card and alerts.
- **Settings → Sync & Backups** can change after how many days corporate-action announcements count as old.

### Changed
- **For apps that use REST or MCP:** `holdings`, `lots` and `events` now return `rows`, `total_count` and `truncated` instead of a plain list, so an app can tell when there is more. REST refuses misspelt names and wrong corporate-action filters instead of ignoring them, and its errors are always one `detail` text. In the corporate-action feed, `ex_date` is empty when NSE gave only a record date. An app written for 0.5.0 that reads these lists needs a small change.
- Making and restoring encrypted full backups needs much less memory.

### Fixed
- Data made with 0.1.0 or 0.2.0 can be upgraded and its backups restored. Before, Chavanni called it too new.
- **Command line:** a busy database, a full disk or a read-only folder gives one clear line, and `mcp-token revoke` no longer says "not found" for a token that is still active. `chavanni --version` is new, and `chavanni import --source` lists what it accepts.
- **Docker:** a second backup folder that is only inside the container is refused instead of shown as "Healthy", a data folder that can't be written is named with the setting to change, and the log shows the address you set up. **Diagnostics** now includes the lines of a separate scheduler.
- **Mac:** `chavanni web` says that its port is in use instead of starting beside another program on the same port.
- When another change keeps the database busy, the web app says to try again instead of "Internal Server Error", and a full disk or a read-only database is named.
- When you are locked out, `chavanni auth create-session` prints a link that signs you in once. Scripts that need the session ID now use `--id`.
- A PAN column in a mapped CSV or Excel file is no longer suggested as the account number.
- Selling or moving every share after a consolidation such as 1:3 no longer leaves a sale of "0.0000" units without a cost.
- The Tax page says which sales the estimate leaves out and which it counts unverified, and counts each sale once.
- The same transactions in two files are counted once in more cases: a renamed Zerodha tradebook, the DPC9 and UDiFF files of one CDSL statement, and CAMS or KFintech next to MFCentral. If you already imported both copies, undo one of them.
- A SIP that bounced after one CAS and was reversed in the next no longer stays in your holdings. If you already imported both, use **Read this file again** on the later one. The same button corrects a segregated portfolio's payout, which an MFCentral CAS added as units instead of taking them out.
- **Replace existing** asks for a new preview if you changed or deleted the old row in the meantime, instead of adding the new one beside it.
- **Summary** and **Holdings** figures are easier to read correctly: charts space dates by time, Summary says how much of the net worth is FD balances with no known cost, lots show their cost with purchase charges, and the Nifty 50 label says when dividends aren't in it. A single failed download no longer swaps the Nifty 50 figures for ones without dividends.
- Matching columns finds the one that says buy or sell, such as "B/S", and warns if you import every row as a purchase while a column says that some are sales.
- A Chavanni CSV that Excel saved with semicolons, tabs or another encoding can be imported again, and a date or account number that Excel changed is named.
- The preview warns when an MFCentral PDF lacks a closing balance, because a damaged file can miss transactions. A rejected SIP no longer gives a false warning.
- A CSV or Excel file from a connected app that Chavanni doesn't know can be opened in **Import** from **To review** to match its columns, or downloaded.
- Portfolio TWR and XIRR say "Estimated" when a value you entered by hand isn't from near the dates they need.
- **Look-through** leaves out bonds that a broker lists as shares, as the page says.
- **MF Monthly Holdings (Look-through)** reads a fund's newest list of holdings when the fund house has printed the fund's name differently over the years. Such a fund could keep a list that was months or years old, and **Data Health** said "Disclosure too old" after every sync. It also tells apart funds whose names differ only in a word such as Quarterly or Annual. By [Sharath Patali](https://github.com/patali) (#286). It also finds the newest list when the feed puts a code before the name, as it now does for Groww's funds (#290). A dividend option named "Income Distribution cum capital withdrawal" instead of IDCW now gets its fund's holdings too (#293).
- **Summary**, **Holdings**, **Inbox** and **Settings** open faster with a large ledger. After each change, Summary is ready about four times sooner with 5,000 transactions, and more with 20,000.
- An AI app connected over MCP can no longer send something to your real Inbox while you are looking at sample data.
- `chavanni export-openapi` describes the token, the errors and the file upload, so an app can be written from it.
- Leaving the Inbox no longer throws away the import you were reviewing, and closing a panel asks first if you typed something in it.
- **Reverse** in **Inbox → History** names the changes you made by hand that would be lost before you confirm.
- A preview that expired is read again when you press Commit, instead of asking you to start over. If the connection drops during a commit, pressing Commit again shows what was added.
- **Read this file again** also works in **Import**, for a file you added again and for people who don't keep statement files, and it is the place to add rows that were skipped as possible duplicates.
- `chavanni import` names each row it skipped as a possible duplicate and how to add it.
- **Mail fetcher** (`chavanni-imap-cas`) opens folders with spaces or other alphabets in their names, keeps running with `--watch` when the mail server or Chavanni drops the connection, and logs each check. A mistake in its config file, such as a misspelt setting, now stops it with a message instead of being ignored.
- Approved changes to the same transaction, or to transactions of the same day, can be undone one after another in **To review**, newest first.
- **Plugins:** cards update when you open Summary after your data changed, and an alert closes once it is no longer true or its plugin is off. A new version of your own plugin can be installed over the old one and keeps its settings, and removing one asks first. ZIP files made on a Mac install, a crash says what went wrong, and the preview shows proposals and logs.
- **To review** no longer says that nothing is waiting when the list couldn't be loaded, stops offering an item that was handled in another tab, and shows the whole impact table on a laptop.
- **Holdings** says when NPS couldn't be loaded, instead of "0 schemes".
- Approving the last waiting item in the Inbox no longer jumps to **Alerts** and hides **Undo**, and **Import statements** always opens **Import**.
- An alert about a corporate action closes when you approve or reject it, and the number on **Inbox** counts the two once. A dismissed alert returns if its problem goes away and comes back.
- **Phone webhook:** `{link}` is a full address that a phone can open, when Chavanni knows its own (`CHAVANNI_ORIGIN`). If your template puts an address before `{link}`, remove it. A server on your own network can use a certificate from your own authority. **Send test** waits until your changes are saved.
- Alert times are in IST and say so, and messages about a rule's settings use the names on the page.
- **Sync feeds** and `chavanni run sync-all` carry on when one source fails, and name what wasn't updated. A scheduled sync that fails, for example before Wi-Fi is up, is tried again within minutes.
- A share consolidation, capital reduction or merger that NSE lists with only a record date now appears in **To review** as "needs details". More of NSE's short forms, such as `CNSLDATN` for a consolidation, are recognised.
- **Linux app:** its icon shows the coin instead of an empty square, it appears at once and opens Chavanni in about half the time, and its window comes back if the tray goes away. `install.sh --prefix` accepts an empty folder.
- Connected apps can use `http://127.0.0.1:8765` with `chavanni start` and the desktop apps, because not every program on Linux finds `chavanni.localhost`. **Settings → Connected apps & AI** shows that address.
- `chavanni start` and the desktop apps no longer take a port that another program uses. When 8765 is busy they take the next free one, so the address that connected apps saved is less likely to change.
- **Mac app:** it starts faster, and so does each later **Open Chavanni**.
- Quitting the Mac app while it starts works at once.
- Opening a newly installed version while the old one is still running asks you to quit the old one first. Before, it could open the old version without saying so. For a source install, `chavanni --version` and **Diagnostics** also name the commit.
- Checking for updates while offline, and a data folder that Chavanni has no permission for, give a plain message.
- Restoring an encrypted backup on a second computer no longer makes both replace each other's copies in the second backup folder. After moving to a new computer, press **Use this folder for this installation** once in **Settings → Sync & Backups**.
- `chavanni backup-encrypted --overwrite` replaces only an earlier encrypted backup, never the database or another file.
- Partial copies left by a backup, upgrade or restore that was stopped are deleted.
- **Holdings:** **Ledger events** lists every transaction instead of the newest 1,000, and its filter searches all of them. On a laptop screen the names, **P&L** and **XIRR** fit without scrolling. With sample data on, the ✕ of a holding is no longer hidden under **Leave**.
- When your session ends, the page and what you typed are still there after you sign in again. The browser's Back button returns to the page you came from.
- When Chavanni has stopped, pages say that it can't be reached instead of asking you to update.
- **Tax pack:** the printable page writes amounts as ₹6,27,150.00, uses plain words instead of internal names, and prints a year with a few sales on about 4 pages instead of 13.
- Units and amounts have Indian commas everywhere, and transactions, accounts and kinds of holding are named in plain words, such as "Opening lot" instead of `OPENING_LOT`. Files you export keep the codes.
- **Asset Mix** and the **Dividends & Interest** chart no longer give two parts the same colour, removing a broker recipe asks first, and the browser tab has an icon.
- **Accessibility:** the browser tab and screen readers name the page you are on, the chosen tab and switches stay visible with Windows high contrast, and controls in the header no longer cover each other on phones and tablets.
- **Quick jump** (Cmd/Ctrl+K) finds imports, alerts, the phone webhook, plugins, recipes, tokens and each part of **Settings**.
- **Enter cost & date** opens the form itself, from **Quality** and from the note beside a figure. "Price not from today" has a link to enter a newer value.
- **Add transaction** finds shares by company name, and shares that were listed only by ticker get their name at the next price sync.
- The warning about old statements shows in **Inbox** whichever page you came from, and messages use the page names in the menu.
- Buttons, tabs and switches show the hand cursor in every theme, by [Karan Sharma](https://github.com/mr-karan) (#295).

## [0.5.0] - 2026-12-24

### Added
- **In-app backup restore and diagnostics** under **Settings → Sync & Backups**, with pre-restore safety snapshots and automatic pausing of webhooks, connected-app tokens, and user plugins on restore.
- **Broker recipes** (bundled and custom TOML mappings) with synthetic format contribution for community broker CSV/XLSX statements.
- **Built-in MFCentral Detailed CAS PDF parser** supporting Detailed CAS statements from 1 Jan 2023 onwards.
- **Inbox review queue** for reviewing, approving, rejecting, and undoing statement imports, corporate-action proposals, and **bulk transaction edits and deletions**.
- **NSE/BSE corporate-action data feeds** (under **Settings → Sync & Backups**) and the **built-in corporate-action proposer** (under **Settings → Extensions**). Both are on by default. Chavanni now downloads NSE's daily corporate-action file, and BSE's price file if you hold a share that only BSE lists. Proposals wait in Inbox for your approval.
- **Inbox alert rules and phone webhooks** with safe-egress HTTP validation (HTTPS/TLS checks and private/metadata address blocking).
- **Summary fixed-deposit balance snapshots** (`event_type=VALUATION`) and a bundled Chavanni CSV import template, by [Yash Sharan](https://github.com/yashsharan0805) (#230).
- **Connected apps REST API**, opt-in CAS auto-apply, and the `apps/imap-cas` email-to-Chavanni companion app. [Yash Sharan](https://github.com/yashsharan0805) made it queue statements whose email headers aren't fully signed for your review (#246).
- The official CDSL UDiFF CSV files, for transactions and for holdings, can be imported.
- **Pulley64 WASM plugin sandbox** under **Settings → Extensions**, with demo Asset Drift and Goal Projection plugins and `chavanni ext` CLI tooling.

### Changed
- **AI apps that run `chavanni mcp` on your computer can now submit statements and propose changes.** Before, they could only read. Everything waits in Inbox for your approval. Add `--read-only` to the command to keep it as it was.
- The first start upgrades the database from version 2 to 8 and saves a copy first. Chavanni 0.4.0 can't open an upgraded database, so you need that copy to go back.
- Quit an older Chavanni before you open the new version.
- `chavanni mcp-token create` makes tokens that work for 365 days unless you say otherwise. It was 90.
- **Settings → MCP & AI Agents** is now **Connected apps & AI**.
- If you use `deploy/Caddyfile`, copy the new one. The old one refuses encrypted backups over 54 MB when you restore them in the app.

### Fixed
- Prices of shares and ETFs from Yahoo Finance load again. Without them, TWR and the performance chart could be wrong and still say "Exact". TWR now says "Estimated" when older prices are missing.
- On Ubuntu, the desktop app signs you in with the Firefox that comes with it, and with other browsers installed as snaps.
- A connected-app token limited to some PANs no longer sees, in the job status, which shares the other PANs hold.
- The AI app configuration that you copy from Settings works in the desktop apps and in Docker.
- An import preview keeps the PAN that you chose, and offers a new preview when it is out of date.
- The form for editing a transaction shows the right fields for each type of transaction.
- Pages no longer show old figures after an import or an edit.
- Statement previews no longer say a balance "removes" units when it is already counted.
- A share first seen in the NSE price list takes its full name from the next statement or CSV that gives one.
- **Reconcile** points out a broker marked as settling outside Chavanni whose units the person's only demat statement may already include.
- A CSV whose damaged quotation marks join the last heading to the next row is refused instead of losing that row.
- Credits between a person's own demats: "Skip" is no longer suggested after an earlier debit with contradictory words, and the question says when **Add** keeps the recorded cost.
- Large broker tradebooks preview much faster: a 100,000-row file takes less than half the time.
- A purchase that was only partly settled on one demat statement is no longer counted twice after several bonuses and splits with rounded-down shares, after a merger, or when some shares were sold before the next statement. Sales, purchase dates and bonus shares are worked out from the shares really held.
- A trade in a file with a share's old ISIN is no longer recorded under the new ISIN when both have the same ticker. The units and value were wrong after a split. Undo and import such a file again to correct it.
- **Overview → Recent activity** shows `—` instead of made-up units for dividends, SGB interest and EPF, PPF and fixed-deposit entries.
- Editing a transaction whose cost and purchase date are known no longer says the amount will not be marked as known, and the sidebar no longer shows a fixed "Saved here · 20 Dec" date.

## [0.4.0] - 2026-12-22

### Added
- Native desktop apps for macOS (Apple Silicon menu-bar launcher distributed as a signed, notarized `.dmg`) and Linux (`x86_64` GTK3/AppIndicator tray launcher distributed as `.deb` and `.tar.gz`), with bundled backend runtime, automatic pre-upgrade backups, update checks, and first-run onboarding.
- `chavanni start` CLI command for single-command local startup with dual-stack loopback binding, automatic browser handoff, RP-scoped passkeys, and streamlined local auth/settings UX.

## [0.3.4] - 2026-12-22

### Added
- Track cumulative fixed deposits by FD account or receipt reference, with optional annual interest rate and maturity date, editable FD details, and CSV import via `fd_reference`; FD ledger events display as cash amounts.
- Settings now expose all staleness thresholds, including Chavanni CSV and MF portfolio disclosures, with `config.toml` defaults honored and Data Health using the configured MF portfolio limit.

### Changed
- Rewrote the documentation for concision and accuracy.

### Fixed
- Raise the historical mutual-fund archive decompression limit to 4 GiB.
- Show clearer PDF import errors and MFCentral guidance: MFCentral CAS PDFs are not supported yet, so request Detailed CAS PDFs from CAMS or KFintech.

## [0.3.3] - 2026-12-21

### Changed
- Redesigned the manual transaction form so asset kind and event type come first, catalog search appears only for market assets, and the fields shown match the selected asset and event.
- Switching portfolio scope keeps the current page and state, caches each scope and prefetches sibling scopes in the background.
- Cached report/lot computations and faster Holdings/Quality loads keep pages responsive, and open tabs revalidate when the server ledger changes.

### Fixed
- Docker builds now install `git`, fixing dependency installation for the pinned `casparser` package.

## [0.3.2] - 2026-12-21

### Fixed
- Import demat CAS statements with the latest `casparser` fixes pinned from upstream: NSDL e-CAS statements no longer lose all demat accounts (and therefore equity holdings) to shifted duplicate text or drop Sovereign Gold Bond holdings.
- Refuse unreadable demat CAS statements with no accounts instead of accepting an empty import, and give NPS-only statements a specific explanation; warn when a CDSL account reports a balance but no holdings rows were read.
- Keep demat ETF and fund-of-funds classifications accurate through import and ledger reload, including truncated depository scheme names.
- On a fresh instance, use the PAN detected in a statement rather than showing a manual PAN field for every account, and when several accounts need a PAN show one shared field that can apply to all of them.

## [0.3.1] - 2026-12-21

### Fixed
- Signed-in API requests no longer return `401` when the browser has an unrelated `localhost` cookie containing JSON, such as Google's `g_state` cookie.
