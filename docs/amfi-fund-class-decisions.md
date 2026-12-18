# Arbiter Decisions: AMFI Fund Tax Classes (Issue #21)

**How this was produced:** Two AI research agents (A and B) separately classified all 104 AMFI category headings and 419 sample schemes from the tax rules in `docs/tax-rules.md` and SEBI's categorisation circular (`SEBI26`). A third AI agent (this arbiter) compared the two sets, checked the official statutory and SEBI texts where they differed, confirmed the shared judgment calls, and spot-checked 50 entries where both agents agreed. **No chartered accountant (CA) or other tax professional has reviewed any of these classifications or decisions.**

**Agreement before arbitration:**
- Headings: **96 of 104 agreed** (8 differences).
- Schemes: **386 of 419 agreed** (33 differences).
- Spot-check corrections to agreed entries: **1 scheme corrected** (`120035`, `HSBC Brazil Fund`); **0 agreed heading classes changed** (3 agreed heading `reason` texts were sharpened for consistency with Decision 1 and real AMFI misfilings under `Equity ETF`).

**Decision rule (from issue #7):** Decide from official evidence (the Acts, Finance Acts, CBDT pages, SEBI circulars). Where the evidence does not settle it, choose the reading that does not understate tax and mark it `guess` / **Unverified** ("not verified").

---

## Official Sources Read

- **CBDT consolidated Income-tax Act, 1961 — s.50AA:** https://wm.incometaxindia.gov.in/w/section-50aa-3
- **CBDT consolidated Income-tax Act, 1961 — s.111A:** https://wm.incometaxindia.gov.in/w/section-111a
- **CBDT consolidated Income-tax Act, 1961 — s.112A:** https://wm.incometaxindia.gov.in/w/section-112a-60
- **Memorandum explaining the Finance (No. 2) Bill, 2024 (`MEMO24`), pp. 35–36:** https://www.indiabudget.gov.in/budget2024-25/doc/memo.pdf
- **SEBI Circular `HO/24/13/15(2)2026-IMD-RAC4/I/5764/2026` dated 26 Feb 2026 (`SEBI26`), including Annexures B & C:** https://www.sebi.gov.in/sebi_data/attachdocs/feb-2026/1772079826878.pdf

---

## Decisions on Differences

### 1. Domestic FoF holding ONE Indian equity ETF, sold in FY 2023-24 or FY 2024-25 (and FY 2025-26+)

- **Affected entries:** 12 schemes (`152459`, `152718`, `153192`, `153453`, `153908`, `154187`, `154200`, `154474`, `154505`, `143904`, `148822`, `150390`). Agent A gave `settled | equity_oriented / equity_oriented`; Agent B gave `guess | specified_mf / equity_oriented`.
- **Official evidence and quotes:**
  - **s.50AA opening words** (`https://wm.incometaxindia.gov.in/w/section-50aa-3`):
    > "Notwithstanding anything contained in clause (42A) of section 2 or section 48, where the capital asset— (a) is a unit of a Specified Mutual Fund acquired on or after the 1st day of April, 2023 ... [computation] shall be deemed to be the capital gains arising from the transfer of a short-term capital asset:"
  - **Old s.50AA Explanation (ii)** (applicable for transfers in FY 2023-24 and FY 2024-25):
    > '"Specified Mutual Fund" means a Mutual Fund by whatever name called, where not more than thirty five per cent of its total proceeds is invested in the equity shares of domestic companies: Provided that the percentage of equity shareholding held in respect of the Specified Mutual Fund shall be computed with reference to the annual average of the daily closing figures.'
  - **s.112A Explanation (a)(i)** (`https://wm.incometaxindia.gov.in/w/section-112a-60`; adopted verbatim by **s.111A Explanation (a)**, `https://wm.incometaxindia.gov.in/w/section-111a`):
    > '(i) in a case where the fund invests in the units of another fund which is traded on a recognised stock exchange,— (A) a minimum of ninety per cent of the total proceeds of such fund is invested in the units of such other fund; and (B) such other fund also invests a minimum of ninety per cent of its total proceeds in the equity shares of domestic companies listed on a recognised stock exchange'
  - **s.111A(1)** (`https://wm.incometaxindia.gov.in/w/section-111a`):
    > "Where the total income of an assessee includes any income chargeable under the head 'Capital gains', arising from the transfer of a short-term capital asset, being ... a unit of an equity oriented fund ... and (b) such transaction is chargeable to securities transaction tax under that Chapter, the tax payable ... shall be ... (a) at the rate of fifteen per cent for any transfer which takes place before the 23rd day of July, 2024; and (b) at the rate of twenty per cent for any transfer which takes place on or after the 23rd day of July, 2024"
  - **MEMO24 (pp. 35–36)** (`https://www.indiabudget.gov.in/budget2024-25/doc/memo.pdf`):
    > "In the case of Fund-of-Funds (FoFs) as well, wherein the underlying fund further invests in other instruments, there is ambiguity as to whether they will be considered Specified Mutual Funds as defined in section 50AA."
    Finance (No. 2) Act, 2024 s.21(b) substituted the new definition only prospectively `"w.e.f. 1-4-2026"` (AY 2026-27 / FY 2025-26 onward). No CBDT circular resolves the FY 2023-25 overlap.
- **Analysis — what happens if BOTH apply:**
  1. A domestic FoF investing >= 95% in one Indian equity ETF (holding >= 95% listed domestic equity shares) literally satisfies **both** old s.50AA Explanation (ii) (it holds ETF units, so 0% <= 35% is directly invested in equity shares of domestic companies, and old s.50AA contains neither an ETF-FoF look-through nor an exclusion for equity-oriented funds) **and** s.112A Explanation (a)(i) (`equity_oriented`).
  2. **Rate if both apply:** Look at s.50AA's opening words: `"Notwithstanding anything contained in clause (42A) of section 2 or section 48"`. Section 50AA overrides **only** the holding-period test (`s.2(42A)`) and computation/indexation (`s.48`). Its sole legal effect is to deem the gain `"to be the capital gains arising from the transfer of a short-term capital asset"`. That knocks out **s.112A LTCG** (10%/12.5% + ₹1 L / ₹1.25 L exemption) even when units are held > 12 months. Crucially, **s.50AA does NOT override s.111A and does NOT prescribe slab rates**. Because s.111A(1) applies to STCG on an STT-paid transfer of a `"unit of an equity oriented fund"` (which via s.111A Expl. (a) -> s.112A Expl. (a)(i) includes a 90%/90% domestic equity ETF FoF), a literal reading of both provisions together yields **STCG at 15% (before 23 Jul 2024) or 20% (from 23 Jul 2024) under s.111A** if STT was paid on redemption/sale — whereas treating s.50AA as displacing s.111A (or where STT is not paid) gives **slab-rate STCG**.
  3. Within Chavanni's 3-class model (`equity_oriented | specified_mf | other`), classifying it `equity_oriented` in FY 2023-25 would give s.112A LTCG (10%/12.5% + ₹1.25 L exemption) on units held > 12 months (e.g. bought Apr 2023 and sold in FY 2024-25), which **understates tax** if old s.50AA applies. Classifying it `specified_mf` (deemed STCG at slab rate) does not understate tax for high-bracket taxpayers (30% > 20% > 12.5%), though for low-bracket taxpayers (0%/5%/10% slab) literal s.111A (15%/20%) could exceed slab rate.
- **Decision:** **`guess` | `fy2023_25: specified_mf`, `fy2025_on: equity_oriented`** (agreeing with Agent B).
  - **FY 2023-25:** Provisional `specified_mf` (**Unverified** — not verified). **How the app should label it:** Show FY 2023-24 and FY 2024-25 sales of post-1-Apr-2023 units of a domestic equity ETF FoF as **`not verified`** (guessed), with a note explaining that old s.50AA and s.112A(a)(i) overlap literally, blocking s.112A LTCG and leaving the rate unsettled between s.111A STCG (15%/20% if STT paid), slab-rate STCG, and ordinary equity-oriented taxation.
  - **FY 2025-26 onward:** **Settled (`Verified`) `equity_oriented`** — under new s.50AA(b) / ITA 2025 s.76(5)(b), the underlying ETF is not a > 65% debt fund, so s.50AA no longer applies and s.112A Expl. (a)(i) / ITA 2025 s.198(8) cleanly governs.
  - **Review fix:** the classifier now keeps a source for each period (`before_source` / `from_fy2025_source`), so a sale from 1 Apr 2025 is `amfi` / settled and is not labelled or excluded as a guess.
  - *(Note on `143904 | ICICI Prudential BHARAT 22 FOF`: SEBI-filed SID confirms 95–100% in BHARAT 22 ETF of domestic listed equities, so it follows this exact rule; because `"ETF"` is omitted from its AMFI name, a classifier needs either a `BHARAT 22` rule or AMC disclosure.)*

- **Correction (issue #21 review):** scheme `153394 | ICICI Prudential Nifty EV & New Age Automotive ETF FOF` was entered as `settled | equity_oriented / equity_oriented`. It is a domestic fund of funds holding one Indian equity ETF, so the entry was corrected to match this decision: `guess | specified_mf / equity_oriented`, like the twelve schemes above.

### 1b. Multi-underlying domestic equity `Passive FOF` without `"ETF"` in the name

- **Affected entries:** 3 schemes (`153816 | Mirae Asset Multi Factor Passive FOF`, `154409 | Tata Multi Sector Passive FOF`, `154112 | Motilal Oswal Diversified Equity Flexicap Passive Fund of Funds`). Both agents gave `specified_mf / other`; A said `guess`, B said `settled`.
- **Official evidence and quotes:**
  - **SEBI26 Annexure C** (Applicability & Options, p. Annexure C): `"The captioned framework is applicable for all Fund of Fund Schemes having more than one underlying funds"` and `"b) Passive option- FOFs investing in multiple passive funds."` "Passive funds" covers both **non-ETF Index Funds** and **ETFs**.
  - In practice, `Mirae Asset Multi Factor Passive FOF` holds a basket of domestic equity ETFs (and Mirae treats it as equity-oriented, relying on singular-includes-plural under the General Clauses Act), whereas `Tata Multi Sector Passive FOF` and `Motilal Oswal Diversified Equity Flexicap Passive FoF` hold non-ETF Index Funds alongside ETFs.
  - Under **s.112A Explanation (a)(i)** (`"units of another fund which is traded on a recognised stock exchange"`), category + name (`Passive FOF` without `ETF`) neither proves >= 90% ETFs nor settles whether multiple ETFs qualify under `"another fund"`.
- **Decision (review fix):** Keep `guess` for all three, but do not give `other` from 1 Apr 2025 to a passive FoF whose name says neither domestic equity nor debt: such a name can be a debt-heavy passive FoF and must stay provisionally `specified_mf` in both periods. So:
  - `153816 | Mirae Asset Multi Factor Passive FOF` and `154409 | Tata Multi Sector Passive FOF` (no equity word in the name) are **`guess` | `specified_mf` / `specified_mf`**.
  - `154112 | Motilal Oswal Diversified Equity Flexicap Passive Fund of Funds` names domestic equity (`Equity`, `Flexicap`), so it stays **`guess` | `specified_mf` / `other`**.
  - Evidence level: **Unverified**. Never assume `equity_oriented`; a passive FoF naming domestic equity cannot exceed 65% debt, so `other` from FY 2025-26, while an unnamed one may hold 65% or more in debt funds and is provisionally specified.

### 1c. Conservative Hybrid Fund of Funds

- **Affected entries:** live schemes under `Other Scheme - FoF Domestic`, such as `118486–118487`, `112327–112328 | Bandhan Conservative Hybrid Passive FOF` and `132178`, `132179`, `132183`, `132184 | Aditya Birla Sun Life Conservative Hybrid Active FOF`.
- **Evidence:** SEBI26 Annexure C (`Hybrid FoF Domestic — Conservative Hybrid FoF`) sets 75%–90% in underlying debt-oriented schemes, which would satisfy new s.50AA Explanation (ii)(b) / ITA 2025 s.76(5)(b) (`>= 65%` in units of debt funds) in both periods. This file mentions SEBI26's 75–90% Conservative Hybrid FoF band in spot-check #39, but does not quote the Annexure C entry itself.
- **Decision (review fix):** **`guess` | `specified_mf` / `specified_mf`** for a Conservative Hybrid FoF. The class is specified in both periods (not understating tax); because the Annexure C text is not quoted in this evidence file, it stays a guess rather than settled `amfi`. The active FoF (`132179` etc.) already had `specified_mf / specified_mf` as a guess; the passive Bandhan FoF changes from `other` from 1 Apr 2025 to `specified_mf` in both periods.

#### Live schemes whose class changes with the review fixes (item 1)

All 26 live AMFI scheme codes that change class (all from `specified_mf / other` to `specified_mf / specified_mf`, source `guess`):
`102133`, `102134`, `112327`, `112328`, `118486`, `118487`, `120242`, `120243` (ICICI Prudential Multi Sector Passive FOF; Bandhan Conservative Hybrid Passive FOF), `149844–149847` (Axis Multi Factor Passive FoF), `153816–153819` (Mirae Asset Multi Factor Passive FOF), `154238–154239` (Motilal Oswal Multi Factor Passive Fund of Funds), `154275–154276` (Kotak Multi Factor Passive FOF), `154405–154410` (Tata Multi Sector Passive FOF). The 13 single-ETF domestic equity FoF families keep the same classes but their source from 1 Apr 2025 changes from `guess` to `amfi` (Decision 1 review fix).

---

### 2. Thematic and sectoral equity funds

- **Affected entries:** 1 heading (`Open Ended Schemes(Equity Schemes - Sectoral Fund)`: A `settled`, B `name`, both default `equity_oriented`) and 5 schemes (`119705 | SBI COMMA FUND`, `120578 | SBI TECHNOLOGY OPPORTUNITIES FUND`, `152470 | Baroda BNP Paribas Innovation Fund`, `152607 | BANDHAN INNOVATION FUND`, `154121 | Mahindra Manulife Innovation Opportunities Fund`: A `settled | equity_oriented`, B `guess | other`).
- **Official evidence and quotes:**
  - **SEBI26 Clause 2.6.3 A, Sr. 11–12** (p. 3):
    - Sectoral Fund: `"Minimum investment in equity & equity related instruments of a particular sector - 80% of total assets."`
    - Thematic Fund: `"Minimum investment in equity & equity related instruments of a particular theme - 80% of total assets."`
  - **SEBI26 Clause 2.6.3.17** (p. 10): `"Foreign securities will not be treated as a separate asset class."`
  - Note that SEBI uses the exact same `"equity & equity related instruments"` language across all equity categories (including Flexi Cap at a thinner 65% floor, which both agents marked `settled | equity_oriented`).
  - Checking real AMFI `NAVAll.txt` shows that direct international equity funds under Sectoral/Thematic always carry an explicit foreign-market name (`Aditya Birla Sun Life International Equity Fund`, `Franklin Asian Equity Fund`, `ICICI Prudential US Bluechip Equity Fund`, `Nippon India Japan Equity Fund`, `Nippon India Taiwan Equity Fund`, `Nippon India US Equity Opportunities Fund`), whereas all 21 schemes under `Equity Schemes - Sectoral Fund` are domestic.
  - Checking SEBI-filed SIDs confirms `SBI Technology Opportunities Fund` caps foreign securities at `<= 35%` of net assets and `Mahindra Manulife Innovation Opportunities Fund` caps foreign securities at `<= 20%`, maintaining >= 65% domestic equity; both agents already marked `HDFC Technology Fund`, `Aditya Birla Sun Life Digital India Fund`, and `Samco Special Opportunities Fund` as `settled | equity_oriented`.
- **Decision:**
  - **Heading `Open Ended Schemes(Equity Schemes - Sectoral Fund)`:** **`name` | `equity_oriented` / `equity_oriented`** (agreeing with Agent B for consistency with `Sectoral/ Thematic` and `Thematic Fund`, guarding against any future foreign-sector fund by checking explicit foreign-market markers only).
  - **5 schemes (`119705`, `120578`, `152470`, `152607`, `154121`):** **`settled` | `equity_oriented` / `equity_oriented`** (agreeing with Agent A). Generic theme words (`Innovation`, `Technology`, `Opportunities`, `COMMA`) are domestic equity themes; only explicit foreign-market markers (`International`, `Global`, `US`, `Japan`, `Taiwan`, `Asian`/`Asia`, `China`, `Europe`, `World`, `Overseas`, `Nasdaq`) take a Sectoral/Thematic fund out of `equity_oriented`.
  - **Evidence level:** **Verified** for SEBI26's 80% equity floor and s.112A/s.198(8); **Supported** for SID overseas caps preserving >= 65% domestic equity.

---

### 3. Retirement and Children's funds (Solution-Oriented schemes)

- **Affected entries:** 2 headings (`Open Ended Schemes(Solution Oriented Scheme - Retirement Fund)` and `Open Ended Schemes(Solution Oriented Schemes ** - Retirement Fund)`: A `guess | specified_mf`, B `name | specified_mf`) and 10 schemes (`120724`, `136090`, `148490`, `115942`, `133566`, `146576`, `146927`, `148685`, `136463`, `147825`: A gave `settled | equity_oriented` for `120724`/`136090` and `guess | specified_mf` for the rest; B gave `guess | other` for all 10).
- **Official evidence and quotes:**
  - **SEBI26 Clause 2.6.3.16** (p. 10):
    > "Solutions oriented scheme category is being discontinued w.e.f the date of the circular. Existing schemes in this category shall stop all subscriptions with immediate effect. Such schemes shall be merged with any other scheme having similar asset allocation and risk profile with prior approval from SEBI."
  - Under the superseded 2017 SEBI categorisation circular (`SEBI/HO/IMD/DF3/CIR/P/2017/114`), Solution-Oriented Retirement and Children's Funds had **only a lock-in requirement** (5 years or till retirement age / majority) and **no mandatory equity or debt allocation band**.
  - Because SEBI sets no floor, plan/marketing labels (`Equity`, `Aggressive`, `Hybrid-Equity`, `Progressive`, `Wealth Creation`, `Investment Plan`, `The 30s Plan`, `The 40s Plan`) do not legally guarantee >= 65% domestic equity, > 35% domestic equity (old s.50AA), or <= 65% debt (new s.50AA). Giving provisional `other` (Agent B) allows 12.5% LTCG after 24 months instead of slab-rate STCG, which understates tax if a plan holds <= 35% domestic equity or > 65% debt.
- **Decision (one simple rule):**
  - All 4 Solution-Oriented headings (`Retirement Fund` x2, `Children's Fund` x2): **`guess` | `specified_mf` / `specified_mf`** (agreeing with Agent A).
  - All 10 contested schemes (including `UTI Children's Equity Fund`, `HDFC Retirement Fund - Equity Plan`, `Aggressive`, `Hybrid-Equity`, `Progressive`, `Wealth Creation`, `Investment Plan`, `The 30s Plan`, `The 40s Plan`): **`guess` | `specified_mf` / `specified_mf`**. Do not infer `equity_oriented` or `other` from plan names without AMC disclosure or user override.
  - Only unambiguous pure-debt plans (`146727 | ICICI Prudential Retirement Fund Pure Debt Plan`, SID 0% equity / up to 100% debt, agreed by both agents) stay `settled | specified_mf / specified_mf`.
  - **Evidence level:** **Verified** that SEBI sets no asset mix -> non-debt Solution-Oriented schemes are **not verified** (`guess`) until confirmed by AMC disclosure/user override.

---

### 4. Overseas Fund-of-Funds and ETFs investing overseas, from FY 2025-26

- **Affected entries:** 3 headings (`Open Ended Schemes(Other Scheme - FoF Overseas)`, `Open Ended Schemes(Overseas Fund of Funds - Fund of Funds investing overseas)`, `Open Ended Schemes(Exchange Traded Funds (ETFs) - ETFs investing overseas)`): A gave `name | specified_mf / specified_mf` for all 3; B gave `name | specified_mf / other` for the 2 FoF headings and `settled | specified_mf / other` for `ETFs investing overseas`. Also reviewed the 2 agreed US Treasury schemes (`151548`, `152240`) and all other overseas sample schemes.
- **Official evidence and quotes:**
  - **New s.50AA Explanation (ii)** (FA24 s.21(b), w.e.f. 1-4-2026; `https://wm.incometaxindia.gov.in/w/section-50aa-3`; mirrored in ITA 2025 s.76(5)(b)):
    > '(ii) "Specified Mutual Fund" means,— (a) a Mutual Fund by whatever name called, which invests more than sixty-five per cent of its total proceeds in debt and money market instruments; or (b) a fund which invests sixty-five per cent or more of its total proceeds in units of a fund referred to in sub-clause (a)'
    > 'Provided further that for the purposes of this clause, "debt and money market instruments" shall include any securities, by whatever name called, classified or regulated as debt and money market instruments by the Securities and Exchange Board of India.'
  - Unlike s.112A Expl. (a) (which specifies `"a mutual fund specified under clause (23D) of section 10"` and `"domestic companies"`), new s.50AA(a)-(b) uses `"a Mutual Fund by whatever name called"` with **no "domestic" and no s.10(23D) qualifier**, and the second proviso uses `"shall include"` (inclusive).
  - **SEBI26 Clause 2.6.3 E Sr. 1** (p. 10): Index Funds / ETFs require >= 95% in securities of the tracked index — it does **not** restrict `ETFs investing overseas` to equity indices.
  - **SEBI26 Annexure C** (Sr. 5, Overseas FoF): explicitly permits **both** `Equity oriented FOF (Overseas)` (Country-specific, Thematic/Sector, Region-specific) **and** `Debt oriented FOF (Overseas)` (Country-specific Debt FoF, Region-specific Debt FoF). Furthermore, Annexure C's `"Applicability"` clause limits Annexure III's mandatory `"Debt"` naming rule to `"Fund of Fund Schemes having more than one underlying funds"` — single-underlying overseas debt FoFs and overseas ETFs are not bound by it.
  - Real AMFI data already has US Treasury / overseas debt FoFs under **both** Overseas FoF headings (`Bandhan US Treasury Bond 0-1 year specific Debt Passive FOF`, `Axis US Specific Treasury Dynamic Debt Passive FOF`, `Aditya Birla Sun Life US Treasury 1-3 / 3-10 Year Bond ETFs Passive FOF`, `DSP US Specific Debt Passive FoF`).
- **Decision:**
  1. **Default when the name has no debt word (and no equity/REIT/stock-index/thematic-equity word):** All 3 headings are **`name` | `specified_mf` / `specified_mf`** (agreeing with Agent A). Always `specified_mf` in FY 2023-25 (0% domestic equity). From FY 2025-26:
     - Debt/fixed-income signals (`Treasury`, `Bond`, `Debt`, `Gilt`, `Fixed Income`, `T-Bill`) -> `settled` **`specified_mf` / `specified_mf`**.
     - Equity / REIT / stock-index / thematic-equity signals (`Equity`, `Stock Market`, `Dividend Yield`, `REITs`, `Real Estate`, `S&P 500`, `Nasdaq`, `Hang Seng`, `NYSE FANG+`, `MSCI`, `Innovation`, `AI & Tech`, `Clean Energy`, `Brand`, `Gold Mining`, etc. — note SEBI26 Annexure C allows Thematic/Sector only under Equity Overseas FoFs, never under Debt Overseas FoFs) -> `settled` **`specified_mf` / `other`**.
     - Bare opaque names with neither signal (e.g. a bare country name like `HSBC Brazil Fund`, `120035`) -> fallback **`guess` | `specified_mf` / `specified_mf`** so tax is not understated.
  2. **US Treasury bond overseas FoFs (`151548`, `152240`):** Confirmed **`settled` | `specified_mf` / `specified_mf`** under the plain text of new s.50AA(a)-(b) (and non-understating rule). *(Caveat: no CBDT circular explicitly confirms whether a foreign Treasury ETF counts as `"a Mutual Fund"` in s.50AA(a), though the statutory wording `"a Mutual Fund by whatever name called"` omits both "domestic" and s.10(23D).)*
  - **Evidence level:** **Verified** for s.50AA(a)-(b) text and SEBI26 Annexure C categories (with the foreign-underlying-ETF nuance noted as not separately clarified by CBDT).

---

### 5. Old `"Growth"` and `"Income"` headings (open and closed ended)

- **Affected entries:** 2 headings (`Open Ended Schemes(Growth)`: A `guess | specified_mf`, B `guess | other`; `Close Ended Schemes(Growth)`: A `guess | specified_mf`, B `name | specified_mf`) and 2 schemes (`103028 | ICICI Prudential Blended Plan A` and `133274 | ICICI Prudential Growth Fund - Series 6`: A `guess | specified_mf`, B `guess | other`). Both agents agreed on `Open Ended Schemes(Income)` and `Close Ended Schemes(Income)` (`name | specified_mf / specified_mf`) and their sample debt/interval schemes (`115022`, `124362`: `settled | specified_mf / specified_mf`).
- **Official evidence and facts:**
  - `"Growth"` and `"Income"` are pre-2017 legacy AMFI headings outside SEBI26's open-ended percentage mandates (SEBI26 covers open-ended categories only).
  - In `NAVAll.txt`, `Open Ended Schemes(Growth)` has only `ICICI Prudential Blended Plan A` (a legacy blended scheme with no statutory equity floor). `Close Ended Schemes(Growth)` has 69 legacy schemes mixing closed-ended equity series (which may shift into cash/debt near maturity), `ICICI Prudential Equity Savings Fund – Series 1`, `UTI - Long Term Advantage Fund Series VII`, and a misfiled debt FMP (`Nippon India Fixed Horizon Fund XXXVI- Series 1`).
  - Provisional `other` (Agent B) understates tax if a legacy scheme holds <= 35% domestic equity (FY 2023-25) or > 65% debt (FY 2025-26+).
- **Decision:**
  - **`Open Ended Schemes(Growth)`**, **`Close Ended Schemes(Growth)`**, `103028`, and `133274`: **`guess` | `specified_mf` / `specified_mf`** (agreeing with Agent A).
  - **`Open Ended Schemes(Income)`** and **`Close Ended Schemes(Income)`**: confirmed **`name` | `specified_mf` / `specified_mf`** (FMP, FTP, Fixed Horizon, Interval, Dynamic Bond, Bond, Gilt, Liquid, Debt settle `specified_mf / specified_mf`; legacy hybrids/mixed schemes such as `Blended Plan B`, `MIP`, `Capital Protection`, `Dual Advantage`, `Multiple Yield` remain `guess | specified_mf / specified_mf`).
  - **Evidence level:** **Verified** that SEBI26 sets no asset-allocation floor on legacy Growth/Income headings -> Growth headings and non-debt Income schemes are **not verified** (`guess`, provisional `specified_mf`).

---

## Confirmation of Shared Points Flagged by Both Agents

1. **Arbitrage, Equity Savings, and Aggressive Hybrid as `settled` `equity_oriented` — CONFIRMED.**
   - **Evidence (SEBI26 Clause 2.6.3 C, pp. 9–10):** Aggressive Hybrid mandates `"Equity & Equity related instruments- between 65% and 80% of total assets; Debt instruments- between 20%-35% of total assets"`. Arbitrage mandates `"Minimum investment in equity & equity related instruments - 65% of total assets"` (cash-futures arbitrage holds >= 65% gross spot domestic listed equity shares hedged by short stock futures; debt limited to < 1 yr G-secs & G-sec repo). Equity Savings mandates `"Minimum investment in equity & equity related instruments- 65% of total assets"`, net equity 15–40%, debt >= 10%. Matches issue #21's explicit expectation for Arbitrage and Aggressive Hybrid.
   - **Evidence level:** **Verified** for SEBI26 bands & s.112A(a)(ii); **Supported** for gross spot equity in cash-futures arbitrage counting toward the 65% statutory test (standard industry treatment, though `docs/tax-rules.md` notes SEBI's `"equity & equity related"` wording and defensive SID allocations as caveats).
2. **Balanced Advantage / Dynamic Asset Allocation, Multi-Asset Allocation, and Life Cycle Funds as `guess` with provisional `specified_mf` / `specified_mf` — CONFIRMED.**
   - **Evidence (SEBI26 Clause 2.6.3 C Sr. 4–5, Clause 2.6.3 D, Annexure B):**
     - Dynamic Asset Allocation / Balanced Advantage: `"Investment in equity/ debt that is managed dynamically"` (0–100%, no floor).
     - Multi-Asset Allocation: `"minimum allocation of at least 10% each in all three asset classes"` (debt can reach 80%, equity can drop to 10%).
     - Life Cycle Funds (Annexure B): glide path from 65–95% equity (15–30 yrs) down to 5–20% equity, 25–65% debt, 0–10% Gold/Silver/ETCDs/InvITs (< 1 yr), leaving >= 5% residual cash/TREPS if optional arbitrage (`"may take equity arbitrage exposure upto 50%"`) is not used — so debt+MMI can exceed 65%, equity can drop <= 35%, the AMFI heading is static across the fund's life, and which year's annual average governs is `Unverified` in `docs/tax-rules.md`.
   - **Evidence level:** **Verified** (SEBI26 mandates do not settle tax class -> `guess`, provisional `specified_mf` in both periods).
3. **Gold and Silver ETFs and Funds as `specified_mf` (FY 2023-24 and FY 2024-25) and `other` (FY 2025-26 onward) — CONFIRMED.**
   - **Evidence:** Old s.50AA (<= 35% domestic equity shares; MEMO24 p. 35 explicitly cites `"Gold Mutual Funds and Gold ETFs"`) makes both Gold and Silver ETFs/FoFs `specified_mf` for sales in FY 2023-24 and FY 2024-25. New s.50AA(a)-(b) (> 65% debt/MMI or >= 65% in such debt funds; applied to all FY 2025-26+ sales per #6 arbiter decision) excludes physical precious metals -> `other`.
   - **Evidence level:** **Verified** (FA23 s.24, FA24 s.21(b), MEMO24, ITA 2025 s.76(5)(b)).
4. **`"Income Plus Arbitrage"` Fund-of-Funds at the 65% boundary as `guess` | `specified_mf` / `specified_mf` — CONFIRMED.**
   - **Evidence:** SEBI26 Annexure C (Sr. 3, Hybrid FoF Domestic) sets `"Investment in underlying Debt oriented schemes – up to 65%. Balance investment in only arbitrage based underlying schemes."` New s.50AA Expl. (ii)(b) catches a fund investing **`"sixty-five per cent or more"`** (`>= 65%`) in debt-oriented funds. Because `"up to 65%"` includes exact 65% (and daily market drift can cross 65%), category + name does not prove `< 65%`. Provisional `specified_mf` avoids understating tax until AMC disclosure/user override confirms `< 65%` debt schemes (`other` from FY 2025-26). (7 schemes in `schemes.json`: `129195`, `153442`, `118408`, `150820`, `153536`, `153598`, `154262`.)
   - **Evidence level:** **Verified** (exact statutory boundary `>= 65%` vs SEBI26 `"up to 65%"` -> `guess`).

---

## Spot-Check of 50 Agreed Entries (Weighted to Mixed Categories)

Every entry below was independently checked against the statutory definitions, SEBI26, `NAVAll.txt`, and (where needed) index/fund disclosures.

| # | Code / Heading | Name | Category Heading | A & B Agreed | Spot-Check Result | Verification Notes |
|---|---|---|---|---|---|---|
| 1 | `120035` | `HSBC Brazil Fund` | `Overseas Fund of Funds - Fund of Funds investing overseas` | `settled \| specified_mf / other` | **CORRECTED -> `guess \| specified_mf / specified_mf`** | Name gives only a country (`Brazil`) with no equity/REIT/theme/debt word; SEBI26 Annexure C allows both Country-specific Equity and Country-specific Debt overseas FoFs. Contradicted the Q4 non-understating fallback. HSBC's disclosure shows it invests in HSBC GIF Brazil Equity (AMC/user override -> `other` from FY 2025-26). |
| 2 | `140095` | `Nippon India ETF Hang Seng BeES` | `Other Scheme - Other  ETFs` | `settled \| specified_mf / other` | Confirmed | Tracks Hang Seng Index (Hong Kong equities): 0% domestic equity -> `specified_mf` FY23-25; equity, not debt -> `other` FY25+. |
| 3 | `142589` | `DSP NIFTY 1D Rate Liquid ETF` | `Other Scheme - Other  ETFs` | `settled \| specified_mf / specified_mf` | Confirmed | `Nifty` brand on a 1D-rate overnight/TREPS liquid index (> 65% MMI, 0% domestic equity). |
| 4 | `150531` | `Kotak Nifty MNC ETF` | `Other Scheme - Other  ETFs` | `settled \| equity_oriented / equity_oriented` | Confirmed | Nifty MNC Index holds NSE-listed domestic Indian companies with foreign promoters, not foreign stocks. |
| 5 | `150556` | `HDFC Silver ETF` | `Other Scheme - Other  ETFs` | `settled \| specified_mf / other` | Confirmed | Physical silver commodity ETF inside mixed `Other ETFs` heading. |
| 6 | `153820` | `Motilal Oswal Silver ETF` | `Other Scheme - Other  ETFs` | `settled \| specified_mf / other` | Confirmed | Physical silver ETF inside `Other ETFs`. |
| 7 | `154003` | `Motilal Oswal BSE Select IPO ETF` | `Other Scheme - Other  ETFs` | `settled \| equity_oriented / equity_oriented` | Confirmed | Tracks BSE Select IPO Index (domestic listed Indian equities, >= 95% replication). |
| 8 | `154062` | `Motilal Oswal Nifty MNC ETF` | `Other Scheme - Other  ETFs` | `settled \| equity_oriented / equity_oriented` | Confirmed | Domestic NSE-listed MNC equity index. |
| 9 | `150620` | `HDFC NIFTY100 QUALITY 30 ETF` | `Other Scheme - Other  ETFs` | `settled \| equity_oriented / equity_oriented` | Confirmed | Domestic Nifty factor equity index. |
| 10 | `154789` | `Nippon India CRISIL-IBX FAR Gilt ETF` | `Exchange Traded Funds (ETFs) - Other ETF` | `settled \| specified_mf / specified_mf` | Confirmed | FAR Gilt = Fully Accessible Route Indian Government Securities (100% sovereign debt). |
| 11 | `152845` | `Groww Nifty India Defence ETF` | `Exchange Traded Funds (ETFs) - Other ETF` | `settled \| equity_oriented / equity_oriented` | Confirmed | Domestic thematic equity ETF (`>= 95%` listed domestic shares). |
| 12 | `153899` | `Groww Nifty Realty ETF` | `Exchange Traded Funds (ETFs) - Other ETF` | `settled \| equity_oriented / equity_oriented` | Confirmed | Pure Nifty Realty equity index (no REITs, unlike `Nifty REITS & Realty`). |
| 13 | `154943` | `Motilal Oswal Nifty REITS & Realty ETF` | `Exchange Traded Funds (ETFs) - Equity ETF` | `guess \| specified_mf / other` | Confirmed | Checked Nifty REITs & Realty Index methodology: free-float cap-weighted (15% cap) mix of Indian REITs (~35–55%+, business-trust units, not corporate equity shares) and Realty stocks. Domestic equity weight floats (< 65%, could dip <= 35% in FY23-25 -> `specified_mf` provisional); debt <= 5% -> `other` FY25+. |
| 14 | `154366` | `360 ONE MSCI India ETF` | `Exchange Traded Funds (ETFs) - Equity ETF` | `settled \| equity_oriented / equity_oriented` | Confirmed | Verified MSCI India Index tracks 150+ listed domestic Indian equities (>= 95% replication). |
| 15 | `154504` | `HDFC Nifty Metal ETF` | `Exchange Traded Funds (ETFs) - Equity ETF` | `settled \| equity_oriented / equity_oriented` | Confirmed | Metal-sector domestic company shares, not physical commodities. |
| 16 | `154492` | `Bajaj Finserv BSE Top 10 Banks ETF` | `Exchange Traded Funds (ETFs) - Equity ETF` | `settled \| equity_oriented / equity_oriented` | Confirmed | Domestic BSE banking equity index. |
| 17 | `154552` | `Motilal Oswal Nifty Oil & Gas ETF` | `Exchange Traded Funds (ETFs) - Equity ETF` | `settled \| equity_oriented / equity_oriented` | Confirmed | Domestic Nifty Oil & Gas equity index. |
| 18 | `149219` | `ICICI Prudential NASDAQ 100 Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / other` | Confirmed | US equity index inside mixed `Other Scheme - Index Funds`. |
| 19 | `150702` | `Aditya Birla Sun Life Crisil IBX 50:50 Gilt Plus SDL Apr 2028 Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | `50:50` ratio is debt:debt (Gilt + SDL), 100% debt. |
| 20 | `150725` | `Kotak Nifty SDL Plus AAA PSU Bond Jul 2028 60 - 40 Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | `Nifty` + `60 - 40` ratio is SDL + AAA PSU Bond (100% debt). |
| 21 | `150846` | `HDFC Nifty G-Sec July 2031 Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | Target-maturity G-Sec debt index (`Nifty` brand). |
| 22 | `152588` | `Tata Nifty500 Multicap India Manufacturing 50:30:20 Index Fund` | `Other Scheme - Index Funds` | `settled \| equity_oriented / equity_oriented` | Confirmed | `50:30:20` is Large:Mid:Small cap split (100% domestic equity). |
| 23 | `152778` | `HDFC NIFTY500 Multicap 50:25:25 Index Fund` | `Other Scheme - Index Funds` | `settled \| equity_oriented / equity_oriented` | Confirmed | `50:25:25` is Large:Mid:Small cap split (100% domestic equity). |
| 24 | `152996` | `Nippon India CRISIL - IBX AAA Financial Services - Jan 2028 Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | No `Debt`/`Bond` word, but `CRISIL - IBX AAA` + maturity date = corporate bond index. |
| 25 | `153030` | `Aditya Birla Sun Life Crisil-IBX AAA Financial Services Index-Sep 2027 Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | Corporate bond target-maturity index despite `Financial Services` label. |
| 26 | `153335` | `Edelweiss CRISIL IBX AAA Bond NBFC HFC Jun 2027 Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | Corporate bond target-maturity index. |
| 27 | `153801` | `DSP Nifty500 Flexicap Quality 30 Index Fund` | `Other Scheme - Index Funds` | `settled \| equity_oriented / equity_oriented` | Confirmed | Tracks Nifty500 Flexicap Quality 30 domestic equity index. |
| 28 | `154252` | `Nippon India CRISIL-IBX Financial Services 9-12 Months Debt Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | Short-maturity corporate debt index. |
| 29 | `154271` | `Nippon India CRISIL-IBX Financial Services 3-6 Months Debt Index Fund` | `Other Scheme - Index Funds` | `settled \| specified_mf / specified_mf` | Confirmed | Short-maturity corporate debt index. |
| 30 | `154321` | `Zerodha CASE Nifty LargeMidcap250 Plus 8-13 Yr G-Sec 70:30 Index Fund` | `Index Funds - Hybrid Fund` | `settled \| equity_oriented / equity_oriented` | Confirmed | Monthly rebalanced 70:30; even at SEBI's 95% replication floor, `95% * 70% = 66.5% >= 65%` domestic listed equity. |
| 31 | `154493` | `Mirae Asset Nifty200 Momentum 30 Plus 8-13yr G-Sec 75:25 Index Fund` | `Index Funds - Hybrid Fund` | `settled \| equity_oriented / equity_oriented` | Confirmed | `95% * 75% = 71.25% >= 65%` domestic listed equity. |
| 32 | `154497` | `Mirae Asset Nifty200 Momentum 30 Plus 8-13 yr G-Sec 50:50 ETF` | `Exchange Traded Funds (ETFs) - Hybrid ETF` | `settled \| other / other` | Confirmed | ~47.5–50% domestic equity (`> 35%`, `< 65%`) and ~50–55% G-Sec+cash (`<= 65%`) -> `other` in both periods under statutory text. |
| 33 | `129199` | `HSBC Aggressive Hybrid Active FOF (erstwhile HSBC Managed Solutions India` | `Fund of Funds Scheme (Domestic)` | `settled \| specified_mf / other` | Confirmed | Active FoF (non-ETF, fails s.112A(a)(i)); SEBI26 Annexure C caps debt schemes at 20–35% (`< 65%` -> `other` FY25+). |
| 34 | `129195` | `HSBC Income Plus Arbitrage Active FOF (erstwhile HSBC Managed Solution India - Conservative Plan)` | `Fund of Funds Scheme (Domestic)` | `guess \| specified_mf / specified_mf` | Confirmed | Ignores `(erstwhile ... Conservative Plan)`; Income Plus Arbitrage cap `"up to 65%"` hits new s.50AA(b) `>= 65%`. |
| 35 | `149170` | `Mirae Asset S&P 500 Top 50 ETF Fund of Fund` | `Fund of Funds Scheme (Domestic)` | `settled \| specified_mf / other` | Confirmed | Indian-domiciled ETF FoF, but underlying ETF holds US equities -> fails s.112A(a)(i)(B) (`domestic companies`). |
| 36 | `145552` | `Motilal Oswal Nasdaq 100 Fund of Fund` | `Other Scheme - FoF Domestic` | `settled \| specified_mf / other` | Confirmed | Domestic FoF of Indian-domiciled Nasdaq 100 ETF -> fails s.112A(a)(i)(B); equity underlying -> `other` FY25+. |
| 37 | `154565` | `ALPHAGREP LIQUID OMNI FOF` | `Fund of Funds Scheme (Domestic)` | `settled \| specified_mf / specified_mf` | Confirmed | Underlying liquid funds (> 65% MMI) -> new s.50AA(b) `specified_mf`. |
| 38 | `150989` | `BHARAT Bond ETF FOF - April 2033` | `Other Scheme - FoF Domestic` | `settled \| specified_mf / specified_mf` | Confirmed | Underlying BHARAT Bond ETF holds AAA PSU corporate bonds -> new s.50AA(b) `specified_mf`. |
| 39 | `148750` | `Motilal Oswal Asset Allocation Fund of Fund- Conservative` | `Other Scheme - FoF Domestic` | `guess \| specified_mf / specified_mf` | Confirmed | Not bound by SEBI26's 75–90% Conservative Hybrid FoF band (name is `Asset Allocation ... Conservative`); SID mixes ~50% debt / equity / gold, so name does not settle. |
| 40 | `112039` | `Quantum Diversified Equity All Cap Active FOF` | `Other Scheme - FoF Domestic` | `settled \| specified_mf / other` | Confirmed | Active FoF of non-ETF domestic equity funds -> fails s.112A(a)(i); 0% debt funds -> `other` FY25+. (`docs/tax-rules.md` line 122 treats FY23-25 as `specified_mf`.) |
| 41 | `148035` | `ICICI Prudential Diversified Equity All Cap Omni FOF` | `Other Scheme - FoF Domestic` | `settled \| specified_mf / other` | Confirmed | SEBI26 Omni FOF invests in multiple active and passive equity funds -> fails s.112A(a)(i); 0% debt funds -> `other` FY25+. |
| 42 | `114758` | `Kotak Gold Fund` | `Other Scheme - FoF Domestic` | `settled \| specified_mf / other` | Confirmed | Gold ETF FoF without `ETF` in name -> `specified_mf` FY23-25, `other` FY25+. |
| 43 | `150618` | `Axis Silver Fund of Fund` | `Fund of Funds Scheme (Domestic)` | `settled \| specified_mf / other` | Confirmed | Silver ETF FoF -> `specified_mf` FY23-25, `other` FY25+. |
| 44 | `154262` | `HDFC INCOME PLUS ARBITRAGE OMNI FOF` | `Other Scheme - FoF Domestic` | `guess \| specified_mf / specified_mf` | Confirmed | SEBI26 `"up to 65%"` debt-scheme cap hits exact 65% (`>= 65%` in new s.50AA(b)). |
| 45 | `148666` | `Nippon India Multi - Asset Omni FoF` | `Fund of Funds Scheme (Domestic)` | `guess \| specified_mf / specified_mf` | Confirmed | SEBI26 Multi-Asset FoF allows up to 80% debt schemes (`>= 65%` in new s.50AA(b)). |
| 46 | `151548` | `Bandhan US Treasury Bond 0-1 year specific Debt Passive FOF` | `Other Scheme - FoF Overseas` | `settled \| specified_mf / specified_mf` | Confirmed | Overseas US Treasury debt FoF -> `specified_mf` under both old s.50AA and new s.50AA(a)-(b). |
| 47 | `149230` | `Mahindra Manulife Asia Pacific REITs FOF` | `Other Scheme - FoF Overseas` | `settled \| specified_mf / other` | Confirmed | Overseas REIT FoF: 0% domestic equity -> `specified_mf` FY23-25; REITs are not debt/MMI -> `other` FY25+. |
| 48 | `148106` | `UTI` | `Hybrid Scheme - Conservative Hybrid Fund` | `settled \| specified_mf / specified_mf` | Confirmed | Truncated AMFI name, but Conservative Hybrid heading mandates 75–90% debt & 10–25% equity -> `specified_mf` in both periods. |
| 49 | `146727` | `ICICI Prudential Retirement Fund Pure Debt Plan` | `Solution Oriented Scheme - Retirement Fund` | `settled \| specified_mf / specified_mf` | Confirmed | Verified SID: 0% equity, up to 100% debt/money-market -> `specified_mf` in both periods. |
| 50 | Heading | `Open Ended Schemes(Exchange Traded Funds (ETFs) - Equity ETF)` | *(Heading)* | `name \| equity_oriented / equity_oriented` | Confirmed *(reason sharpened)* | Verified `NAVAll.txt` lists `Aditya Birla Sun Life Gold ETF`, `Aditya Birla Sun Life Silver ETF`, and `Motilal Oswal Nifty REITS & Realty ETF` under this heading; merged `reason` lists all three exception patterns. |
