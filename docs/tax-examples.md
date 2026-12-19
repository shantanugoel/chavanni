# Indian tax worked examples

These examples were worked out from [the tax rules](tax-rules.md) twice, by two AI agents working independently of the app, and then agreed. **No tax professional has reviewed them.** All people, PANs, accounts and instruments are made up.

The same JSON files under `tests/fixtures/tax_cases/` are loaded into an empty database and checked by `tests/test_tax_cases.py`; the independent calculator in `tests/tax_calculator.py` is checked against them too. This page is generated from those files by `uv run python scripts/tax_cases_doc.py`; edit the JSON files, not this page.

## Contents

- [FY 2023-24 ₹1 lakh exemption: one gain below it and one above it](#annual-exemption-1-lakh-below-and-above) — `annual-exemption-1-lakh-below-and-above`
- [FY 2024-25: gains before and from 23 July, one ₹1.25 lakh exemption](#annual-exemption-both-rates-fy-2024-25) — `annual-exemption-both-rates-fy-2024-25`
- [112A gain below the exemption beside a section 112 gain](#annual-exemption-with-section-112-gain) — `annual-exemption-with-section-112-gain`
- [Annual exemption with a short-term loss and a long-term loss](#annual-exemption-with-short-and-long-term-losses) — `annual-exemption-with-short-and-long-term-losses`
- [Bonus shares have nil cost and their allotment date for holding period](#bonus-shares-nil-cost-own-date) — `bonus-shares-nil-cost-own-date`
- [Bonus stripping: loss on original shares ignored and added to bonus cost](#bonus-stripping) — `bonus-stripping`
- [Debt fund bought 31 March 2023 versus 1 April 2023, sold in June 2025](#debt-fund-31-march-vs-1-april-2023) — `debt-fund-31-march-vs-1-april-2023`
- [Demerger splits old cost 40% to resulting company and 60% retained](#demerger-cost-apportionment) — `demerger-cost-apportionment`
- [Demerger splits purchase charges 40% to resulting company and 60% retained](#demerger-purchase-charges) — `demerger-purchase-charges`
- [Dividend received on 1 April 2020 is taxable at slab rates](#dividend-after-1-april-2020) — `dividend-after-1-april-2020`
- [Dividend received on 31 March 2020 is exempt](#dividend-before-1-april-2020) — `dividend-before-1-april-2020`
- [EPF: own contributions above ₹2.5 lakh over two years with employer amounts](#epf-interest-above-threshold-two-years) — `epf-interest-above-threshold-two-years`
- [Provident fund contributions in a year without an employer's share](#epf-own-share-without-employer) — `epf-own-share-without-employer`
- [Equity-oriented mutual fund held over 12 months: LTCG under s.112A](#equity-fund-ltcg) — `equity-fund-ltcg`
- [FIFO across two purchases with charges and STT recorded separately](#fifo-charges-and-stt) — `fifo-charges-and-stt`
- [Gold ETF and gold fund of funds sold in October 2026](#gold-etf-and-gold-fund-held-18-months) — `gold-etf-and-gold-fund-held-18-months`
- [Gold ETF and gold fund of funds sold in FY 2025-26: outside the new specified definition](#gold-etf-and-gold-fund-of-funds) — `gold-etf-and-gold-fund-of-funds`
- [31 January 2018 purchase gets the value; 1 February 2018 does not](#grandfathering-31-january-cutoff) — `grandfathering-31-january-cutoff`
- [31-Jan-2018 value raises cost and produces a gain](#grandfathering-gain) — `grandfathering-gain`
- [31-Jan-2018 value does not raise cost above a higher actual cost](#grandfathering-loss) — `grandfathering-loss`
- [Sale price between cost and 31-Jan-2018 value caps the step-up](#grandfathering-sale-between-cost-and-value) — `grandfathering-sale-between-cost-and-value`
- [Split after 31 January 2018: no 31-Jan-2018 value, cost spread over split shares](#grandfathering-split-after-jan-2018) — `grandfathering-split-after-jan-2018`
- [Three sales of listed shares in July 2024](#holding-period-12-month-boundary) — `holding-period-12-month-boundary`
- [Aggressive hybrid fund sold in June 2025](#hybrid-fund-with-70-percent-equity) — `hybrid-fund-with-70-percent-equity`
- [Listed shares sold on 22 July 2024: one short-term, one long-term](#listed-share-before-23-july-2024) — `listed-share-before-23-july-2024`
- [Listed shares sold on 23 July 2024: one short-term, one long-term](#listed-share-on-23-july-2024) — `listed-share-on-23-july-2024`
- [Share merger into an Indian company carries old cost and old holding period](#merger-cost-and-holding) — `merger-cost-and-holding`
- [Overseas ETF sold in FY 2024-25 is a specified fund under the old test](#overseas-fund-old-specified-definition) — `overseas-fund-old-specified-definition`
- [Move between own demat accounts keeps original cost and holding date](#own-demat-transfer-cost-and-date) — `own-demat-transfer-cost-and-date`
- [Same-day buy and sell matched as speculative beside long-held shares](#same-day-buy-sell-beside-old-holding) — `same-day-buy-sell-beside-old-holding`
- [Three Sovereign Gold Bond redemptions in tax year 2026-27](#sgb-maturity-and-early-redemption-2026) — `sgb-maturity-and-early-redemption-2026`
- [SGB sold on the exchange: always taxable, LTCG at 12.5%](#sgb-sale-on-exchange) — `sgb-sale-on-exchange`
- [A short-term loss beside long-term gains in shares and a debt fund](#short-term-loss-beside-two-long-term-gains) — `short-term-loss-beside-two-long-term-gains`
- [Unknown cost from an opening balance and a sale with no purchase](#unknown-cost-and-sale-without-purchase) — `unknown-cost-and-sale-without-purchase`
- [Undated statement units beside dated lots: part of a sale is unknown](#unknown-date-with-undated-units) — `unknown-date-with-undated-units`

<a id="annual-exemption-1-lakh-below-and-above"></a>

## FY 2023-24 ₹1 lakh exemption: one gain below it and one above it

`annual-exemption-1-lakh-below-and-above` · **Financial year:** 2023-24 · **Rules:** [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`), Ravi Sample (`FGHIJ5678K`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| demat_ravi | FGHIJ5678K | demat | CDSL | 2201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| ALPHA | equity | Alpha Mills Ltd | INE000A01008 | `listed`=true |
| BETA | equity | Beta Works Ltd | INE000A01009 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2021-01-10 | demat | ALPHA | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2023-12-15 | demat | ALPHA | SELL | 100 | 180000.00 | 0.00 | 180.00 | — |
| t3 | 2021-01-10 | demat_ravi | BETA | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t4 | 2023-12-15 | demat_ravi | BETA | SELL | 100 | 350000.00 | 0.00 | 350.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2021-01-10 | t1 | LTCG | 112A | 180000.00 | 100000.00 | 80000.00 | 10 | Verified |
| t4 | 100 | 2021-01-10 | t3 | LTCG | 112A | 350000.00 | 100000.00 | 250000.00 | 10 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 330000.00 |
| exemption_used | 180000.00 |
| exemption_left | 20000.00 |
| estimated_tax | 15000.00 |

**By PAN:**

| PAN / FY | ltcg_112a | exemption_used | exemption_left | estimated_tax |
| --- | --- | --- | --- | --- |
| ABCDE1234F | 80000.00 | 80000.00 | 20000.00 | 0.00 |
| FGHIJ5678K | 250000.00 | 100000.00 | 0.00 | 15000.00 |

### Working (Agent A)

1. Asha (ABCDE1234F, ALPHA): bought 100 × ₹1,000.00 = ₹100000.00; sold 100 × ₹1,800.00 = ₹180000.00; gain = ₹180000.00 − ₹100000.00 = ₹80000.00. Held over 12 months: LTCG s.112A at 10%. Exemption used = lower of ₹80000.00 and ₹1,00,000.00 = ₹80000.00; taxable gain = ₹80000.00 − ₹80000.00 = ₹0.00; tax = ₹0.00 × 10% = ₹0.00. Exemption left for Asha = ₹20000.00. STT is recorded separately and not used.
2. Ravi (FGHIJ5678K, BETA): bought 100 × ₹1,000.00 = ₹100000.00; sold 100 × ₹3,500.00 = ₹350000.00; gain = ₹350000.00 − ₹100000.00 = ₹250000.00. Held over 12 months: LTCG s.112A at 10%. Exemption used = lower of ₹250000.00 and ₹1,00,000.00 = ₹100000.00; taxable gain = ₹250000.00 − ₹100000.00 = ₹150000.00; tax = ₹150000.00 × 10% = ₹15000.00.
3. The exemption is per PAN per year. Totals across the two people: gains ₹80000.00 + ₹250000.00 = ₹330000.00; exemption used ₹80000.00 + ₹100000.00 = ₹180000.00; exemption left ₹20000.00; estimated tax ₹0.00 + ₹15000.00 = ₹15000.00. Using ₹1,25,000 here would wrongly tax Ravi only ₹12500.00 instead of ₹15000.00.

### Working (Agent B)

1. FY 2023-24: 112A rate 10%, exemption 1,00,000.00 per person.
2. t2: 100 of 100 units sold on 2023-12-15. Sale amount 180000.00 x 100/100 = 180000.00; less selling charges 0.00 x 100/100 = 0.00; net 180000.00 - 0.00 = 180000.00.
3. t2: cost from t1 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
4. t2: STT 180.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t2: held from 2021-01-10 to 2023-12-15; 12 months end on 2022-01-10; 2023-12-15 is after that, so held more than 12 months: long-term.
6. t2: section 112A, transfer before 23 July 2024: 10%.
7. t2: gain = 180000.00 - 100000.00 = 80000.00.
8. t4: 100 of 100 units sold on 2023-12-15. Sale amount 350000.00 x 100/100 = 350000.00; less selling charges 0.00 x 100/100 = 0.00; net 350000.00 - 0.00 = 350000.00.
9. t4: cost from t3 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
10. t4: STT 350.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
11. t4: held from 2021-01-10 to 2023-12-15; 12 months end on 2022-01-10; 2023-12-15 is after that, so held more than 12 months: long-term.
12. t4: section 112A, transfer before 23 July 2024: 10%.
13. t4: gain = 350000.00 - 100000.00 = 250000.00.
14. ABCDE1234F: 112A gain at 10%: 80000.00 - exemption 80000.00 = 0.00; tax 0.00 x 10% = 0.00.
15. ABCDE1234F: Exemption for the year 100000.00: used 80000.00, left 100000.00 - 80000.00 = 20000.00.
16. ABCDE1234F: Estimated tax (no surcharge, cess or slab-rate tax) = 0.00.
17. FGHIJ5678K: 112A gain at 10%: 250000.00 - exemption 100000.00 = 150000.00; tax 150000.00 x 10% = 15000.00.
18. FGHIJ5678K: Exemption for the year 100000.00: used 100000.00, left 100000.00 - 100000.00 = 0.00.
19. FGHIJ5678K: Estimated tax (no surcharge, cess or slab-rate tax) = 15000.00.
20. The exemption is per PAN per year, so each person is worked out alone (totals.by_pan); the flat totals are the two people's figures added up.

<a id="annual-exemption-both-rates-fy-2024-25"></a>

## FY 2024-25: gains before and from 23 July, one ₹1.25 lakh exemption

`annual-exemption-both-rates-fy-2024-25` · **Financial year:** 2024-25 · **Rules:** [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| PRELOT | equity | Pre July Ltd | INE000A01010 | `listed`=true |
| POSTLOT | equity | Post July Ltd | INE000A01011 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2022-01-10 | demat | PRELOT | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2024-07-22 | demat | PRELOT | SELL | 100 | 250000.00 | 0.00 | 250.00 | — |
| t3 | 2022-02-10 | demat | POSTLOT | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t4 | 2024-07-23 | demat | POSTLOT | SELL | 100 | 250000.00 | 0.00 | 250.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2022-01-10 | t1 | LTCG | 112A | 250000.00 | 100000.00 | 150000.00 | 10 | Verified |
| t4 | 100 | 2022-02-10 | t3 | LTCG | 112A | 250000.00 | 100000.00 | 150000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 300000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 21250.00 |

### Working (Agent A)

1. PRELOT: bought 100 × ₹1,000.00 = ₹100000.00; sold on 2024-07-22 at 100 × ₹2,500.00 = ₹250000.00; gain = ₹250000.00 − ₹100000.00 = ₹150000.00. Held over 12 months; sale before 23 July 2024: s.112A at 10%.
2. POSTLOT: bought 100 × ₹1,000.00 = ₹100000.00; sold on 2024-07-23 at 100 × ₹2,500.00 = ₹250000.00; gain = ₹250000.00 − ₹100000.00 = ₹150000.00. Held over 12 months; sale on/after 23 July 2024: s.112A at 12.5%.
3. Total s.112A gain = ₹150000.00 + ₹150000.00 = ₹300000.00. The FY 2024-25 exemption is ₹1,25,000 for the whole year, applied once to the total of gains before and after 23 July 2024 (not separately per sale).
4. Order across rate buckets is not prescribed by the Act (Unverified). Applying the exemption to the lower-rate 10% gain first: pre-23-July gain absorbs ₹125000.00 of exemption and post-23-July gain absorbs ₹0.00.
5. Taxable PRELOT = ₹150000.00 − ₹125000.00 = ₹25000.00; tax = ₹25000.00 × 10% = ₹2500.00.
6. Taxable POSTLOT = ₹150000.00 − ₹0.00 = ₹150000.00; tax = ₹150000.00 × 12.5% = ₹18750.00.
7. Total estimated tax = ₹2500.00 + ₹18750.00 = ₹21250.00. Using ₹1,00,000 exemption would give ₹23750.00; applying the exemption to the 12.5% gain first would give ₹18125.00.

### Working (Agent B)

1. t2: 100 of 100 units sold on 2024-07-22. Sale amount 250000.00 x 100/100 = 250000.00; less selling charges 0.00 x 100/100 = 0.00; net 250000.00 - 0.00 = 250000.00.
2. t2: cost from t1 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
3. t2: STT 250.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
4. t2: held from 2022-01-10 to 2024-07-22; 12 months end on 2023-01-10; 2024-07-22 is after that, so held more than 12 months: long-term.
5. t2: section 112A, transfer before 23 July 2024: 10%.
6. t2: gain = 250000.00 - 100000.00 = 150000.00.
7. t4: 100 of 100 units sold on 2024-07-23. Sale amount 250000.00 x 100/100 = 250000.00; less selling charges 0.00 x 100/100 = 0.00; net 250000.00 - 0.00 = 250000.00.
8. t4: cost from t3 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
9. t4: STT 250.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
10. t4: held from 2022-02-10 to 2024-07-23; 12 months end on 2023-02-10; 2024-07-23 is after that, so held more than 12 months: long-term.
11. t4: section 112A, transfer on or after 23 July 2024: 12.5%.
12. t4: gain = 250000.00 - 100000.00 = 150000.00.
13. One 1,25,000.00 exemption covers the whole of FY 2024-25 (Verified). It is set against the 10% gain first, the reading that does not understate tax (this order is Unverified).
14. 112A gain at 10%: 150000.00 - exemption 125000.00 = 25000.00; tax 25000.00 x 10% = 2500.00.
15. 112A gain at 12.5%: 150000.00 - exemption 0.00 = 150000.00; tax 150000.00 x 12.5% = 18750.00.
16. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
17. Estimated tax (no surcharge, cess or slab-rate tax) = 21250.00.

<a id="annual-exemption-with-section-112-gain"></a>

## 112A gain below the exemption beside a section 112 gain

`annual-exemption-with-section-112-gain` · **Financial year:** 2024-25 · **Rules:** [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [LTCG on other assets and indexation (s.112, s.48 / s.197, s.72)](tax-rules.md#section-112-ltcg), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [Specified mutual funds, MLDs and unlisted bonds (s.50AA / s.76)](tax-rules.md#section-50aa-specified-mutual-fund)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| mf_folio | ABCDE1234F | mf_folio | Example AMC | 3001 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| EQ112A | equity | Exempt Gain Ltd | INE000A01015 | `listed`=true |
| DEBT112 | mutual_fund | Long Held Debt Fund | INF000A01003 | `amfi_category`="Debt Scheme - Corporate Bond Fund"; `fund_class`="specified_mf"; `listed`=false |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2021-01-10 | demat | EQ112A | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2024-08-15 | demat | EQ112A | SELL | 100 | 180000.00 | 0.00 | 180.00 | — |
| t3 | 2022-01-10 | mf_folio | DEBT112 | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t4 | 2024-08-15 | mf_folio | DEBT112 | SELL | 1000 | 250000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2021-01-10 | t1 | LTCG | 112A | 180000.00 | 100000.00 | 80000.00 | 12.5 | Verified |
| t4 | 1000 | 2022-01-10 | t3 | LTCG | 112 | 250000.00 | 100000.00 | 150000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 80000.00 |
| ltcg_112 | 150000.00 |
| exemption_used | 80000.00 |
| exemption_left | 45000.00 |
| estimated_tax | 18750.00 |

### Working (Agent A)

1. EQ112A: bought 100 × ₹1,000.00 = ₹100000.00; sold 100 × ₹1,800.00 = ₹180000.00; gain = ₹180000.00 − ₹100000.00 = ₹80000.00. Held over 12 months; sale after 23 July 2024: LTCG s.112A at 12.5%.
2. DEBT112: bought 1,000 × ₹100.00 = ₹100000.00 on 2022-01-10 (before 1 April 2023, so s.50AA does not apply); sold 1,000 × ₹250.00 = ₹250000.00 on 2024-08-15; gain = ₹250000.00 − ₹100000.00 = ₹150000.00. Held over 24 months; transfer after 23 July 2024: LTCG s.112 at 12.5% without indexation.
3. The ₹1,25,000 annual exemption belongs only to s.112A gains; it cannot be used against the s.112 gain. Exemption used on EQ112A = lower of ₹80000.00 and ₹1,25,000.00 = ₹80000.00; exemption left = ₹45000.00; taxable s.112A gain = ₹80000.00 − ₹80000.00 = ₹0.00; s.112A tax = ₹0.00.
4. s.112 gain is fully taxable: ₹150000.00 × 12.5% = ₹18750.00. Total estimated tax = ₹0.00 + ₹18750.00 = ₹18750.00.
5. Wrongly applying the ₹1,25,000 exemption to total long-term gains of ₹230000.00 would leave ₹105000.00 taxable at 12.5% = ₹13125.00 instead of ₹18750.00.

### Working (Agent B)

1. t2: 100 of 100 units sold on 2024-08-15. Sale amount 180000.00 x 100/100 = 180000.00; less selling charges 0.00 x 100/100 = 0.00; net 180000.00 - 0.00 = 180000.00.
2. t2: cost from t1 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
3. t2: STT 180.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
4. t2: held from 2021-01-10 to 2024-08-15; 12 months end on 2022-01-10; 2024-08-15 is after that, so held more than 12 months: long-term.
5. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
6. t2: gain = 180000.00 - 100000.00 = 80000.00.
7. t4: the debt fund units were bought before 1 April 2023, so section 50AA does not apply; unlisted non-equity fund unit sold from 23 July 2024: 24 months.
8. t4: 1000 of 1000 units sold on 2024-08-15. Sale amount 250000.00 x 1000/1000 = 250000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 250000.00 - 0.00 = 250000.00.
9. t4: cost from t3 = 100000.00 x 1000/1000 = 100000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 100000.00 + 0.00 = 100000.00.
10. t4: held from 2022-01-10 to 2024-08-15; 24 months end on 2024-01-10; 2024-08-15 is after that, so held more than 24 months: long-term.
11. t4: section 112, transfer on or after 23 July 2024: 12.5%.
12. t4: gain = 250000.00 - 100000.00 = 150000.00.
13. 112A gain at 12.5%: 80000.00 - exemption 80000.00 = 0.00; tax 0.00 x 12.5% = 0.00.
14. Exemption for the year 125000.00: used 80000.00, left 125000.00 - 80000.00 = 45000.00.
15. Section 112 gain 150000.00 x 12.5% = 18750.00; the 112A exemption does not apply to it.
16. Estimated tax (no surcharge, cess or slab-rate tax) = 18750.00.

<a id="annual-exemption-with-short-and-long-term-losses"></a>

## Annual exemption with a short-term loss and a long-term loss

`annual-exemption-with-short-and-long-term-losses` · **Financial year:** 2024-25 · **Rules:** [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Setting off capital losses, and the order with the 112A exemption (s.70-74 / s.108-113)](tax-rules.md#loss-set-off), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [STCG on listed equity and equity-oriented funds (s.111A / s.196)](tax-rules.md#section-111a-stcg), [LTCG on other assets and indexation (s.112, s.48 / s.197, s.72)](tax-rules.md#section-112-ltcg), [Specified mutual funds, MLDs and unlisted bonds (s.50AA / s.76)](tax-rules.md#section-50aa-specified-mutual-fund)

### Inputs

**People:** Asha Example (`ABCDE1234F`), Ravi Sample (`FGHIJ5678K`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| demat_ravi | FGHIJ5678K | demat | CDSL | 2201 | — |
| mf_folio_ravi | FGHIJ5678K | mf_folio | Example AMC | 3002 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| A_LTCG | equity | Asha Gain Ltd | INE000A01012 | `listed`=true |
| A_STCLOSS | equity | Asha Loss Ltd | INE000A01013 | `listed`=true |
| R_LTCG | equity | Ravi Gain Ltd | INE000A01014 | `listed`=true |
| R_DEBTFUND | mutual_fund | Ravi Debt Fund | INF000A01002 | `amfi_category`="Debt Scheme - Corporate Bond Fund"; `fund_class`="specified_mf"; `listed`=false |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2021-01-10 | demat | A_LTCG | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2024-08-15 | demat | A_LTCG | SELL | 100 | 350000.00 | 0.00 | 350.00 | — |
| t3 | 2024-01-10 | demat | A_STCLOSS | BUY | 100 | 250000.00 | 0.00 | 250.00 | — |
| t4 | 2024-08-15 | demat | A_STCLOSS | SELL | 100 | 50000.00 | 0.00 | 50.00 | — |
| t5 | 2021-01-10 | demat_ravi | R_LTCG | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t6 | 2024-08-15 | demat_ravi | R_LTCG | SELL | 100 | 350000.00 | 0.00 | 350.00 | — |
| t7 | 2022-01-10 | mf_folio_ravi | R_DEBTFUND | BUY | 1000 | 300000.00 | 0.00 | 0.00 | — |
| t8 | 2024-08-15 | mf_folio_ravi | R_DEBTFUND | SELL | 1000 | 100000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2021-01-10 | t1 | LTCG | 112A | 350000.00 | 100000.00 | 250000.00 | 12.5 | Verified |
| t4 | 100 | 2024-01-10 | t3 | STCG | 111A | 50000.00 | 250000.00 | -200000.00 | 20 | Verified |
| t6 | 100 | 2021-01-10 | t5 | LTCG | 112A | 350000.00 | 100000.00 | 250000.00 | 12.5 | Verified |
| t8 | 1000 | 2022-01-10 | t7 | LTCG | 112 | 100000.00 | 300000.00 | -200000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 500000.00 |
| stcg_111a | -200000.00 |
| ltcg_112 | -200000.00 |
| exemption_used | 100000.00 |
| exemption_left | 150000.00 |
| loss_carried_forward | 0.00 |
| estimated_tax | 0.00 |

**By PAN:**

| PAN / FY | ltcg_112a | stcg_111a | loss_carried_forward | exemption_used | exemption_left | estimated_tax | ltcg_112 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ABCDE1234F | 250000.00 | -200000.00 | 0.00 | 50000.00 | 75000.00 | 0.00 | null |
| FGHIJ5678K | 250000.00 | null | 0.00 | 50000.00 | 75000.00 | 0.00 | -200000.00 |

### Working (Agent A)

1. Asha LTCG (A_LTCG): 100 × ₹1,000.00 = ₹100000.00 cost; 100 × ₹3,500.00 = ₹350000.00 sale; gain = ₹350000.00 − ₹100000.00 = ₹250000.00. Held over 12 months; sale after 23 July 2024: s.112A at 12.5%.
2. Asha short-term loss (A_STCLOSS): 100 × ₹2,500.00 = ₹250000.00 cost; 100 × ₹500.00 = ₹50000.00 sale; gain = ₹50000.00 − ₹250000.00 = −₹200000.00. Held under 12 months; sale after 23 July 2024: STCG s.111A.
3. Asha: a short-term capital loss can be set off against any capital gain, and losses are set off before the s.112A exemption. Set-off: ₹250000.00 − ₹200000.00 = ₹50000.00. Exemption used = lower of ₹50000.00 and ₹1,25,000.00 = ₹50000.00; exemption left = ₹1,25,000.00 − ₹50000.00 = ₹75000.00; taxable gain = ₹50000.00 − ₹50000.00 = ₹0.00. Tax = ₹0.00. The loss is fully used; ₹0.00 carried forward.
4. Ravi LTCG (R_LTCG): 100 × ₹1,000.00 = ₹100000.00 cost; 100 × ₹3,500.00 = ₹350000.00 sale; gain = ₹350000.00 − ₹100000.00 = ₹250000.00. Held over 12 months; sale after 23 July 2024: s.112A at 12.5%.
5. Ravi long-term loss (R_DEBTFUND): bought 1,000 units × ₹300.00 = ₹300000.00 on 2022-01-10; sold 1,000 × ₹100.00 = ₹100000.00 on 2024-08-15; gain = ₹100000.00 − ₹300000.00 = −₹200000.00. Units acquired before 1 April 2023 are not caught by s.50AA; unlisted non-equity fund units held from 2022-01-10 to 2024-08-15 are held more than 24 months for a transfer after 23 July 2024, so the loss is long-term under s.112 at 12.5%.
6. Ravi: a long-term loss may be set off only against long-term gains. Both are long-term, so set-off before exemption: ₹250000.00 − ₹200000.00 = ₹50000.00. Exemption used = lower of ₹50000.00 and ₹1,25,000.00 = ₹50000.00; exemption left = ₹75000.00; taxable gain = ₹50000.00 − ₹50000.00 = ₹0.00. Tax = ₹0.00; loss fully used, ₹0.00 carried forward.
7. Totals across both people (each PAN has its own ₹1,25,000 exemption): ltcg_112a rows = ₹250000.00 + ₹250000.00 = ₹500000.00; stcg_111a row = −₹200000.00; ltcg_112 row = −₹200000.00; exemption used = ₹50000.00 + ₹50000.00 = ₹100000.00; exemption left = ₹150000.00; tax = ₹0.00. If exemption were applied before losses, Ravi and Asha would each show ₹1,00,000 of loss carried forward and exemption used ₹2,50,000 (wrong).

### Working (Agent B)

1. t2: 100 of 100 units sold on 2024-08-15. Sale amount 350000.00 x 100/100 = 350000.00; less selling charges 0.00 x 100/100 = 0.00; net 350000.00 - 0.00 = 350000.00.
2. t2: cost from t1 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
3. t2: STT 350.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
4. t2: held from 2021-01-10 to 2024-08-15; 12 months end on 2022-01-10; 2024-08-15 is after that, so held more than 12 months: long-term.
5. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
6. t2: gain = 350000.00 - 100000.00 = 250000.00.
7. t4: 100 of 100 units sold on 2024-08-15. Sale amount 50000.00 x 100/100 = 50000.00; less selling charges 0.00 x 100/100 = 0.00; net 50000.00 - 0.00 = 50000.00.
8. t4: cost from t3 = 250000.00 x 100/100 = 250000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 250000.00 + 0.00 = 250000.00.
9. t4: STT 50.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
10. t4: held from 2024-01-10 to 2024-08-15; 12 months end on 2025-01-10; 2024-08-15 is not after that, so held not more than 12 months: short-term.
11. t4: section 111A, transfer on or after 23 July 2024: 20%.
12. t4: gain = 50000.00 - 250000.00 = -200000.00.
13. t6: 100 of 100 units sold on 2024-08-15. Sale amount 350000.00 x 100/100 = 350000.00; less selling charges 0.00 x 100/100 = 0.00; net 350000.00 - 0.00 = 350000.00.
14. t6: cost from t5 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
15. t6: STT 350.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
16. t6: held from 2021-01-10 to 2024-08-15; 12 months end on 2022-01-10; 2024-08-15 is after that, so held more than 12 months: long-term.
17. t6: section 112A, transfer on or after 23 July 2024: 12.5%.
18. t6: gain = 350000.00 - 100000.00 = 250000.00.
19. t8: the debt fund units were bought before 1 April 2023, so section 50AA does not apply; unlisted non-equity fund unit sold from 23 July 2024: 24 months.
20. t8: 1000 of 1000 units sold on 2024-08-15. Sale amount 100000.00 x 1000/1000 = 100000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 100000.00 - 0.00 = 100000.00.
21. t8: cost from t7 = 300000.00 x 1000/1000 = 300000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 300000.00 + 0.00 = 300000.00.
22. t8: held from 2022-01-10 to 2024-08-15; 24 months end on 2024-01-10; 2024-08-15 is after that, so held more than 24 months: long-term.
23. t8: section 112, transfer on or after 23 July 2024: 12.5%.
24. t8: gain = 100000.00 - 300000.00 = -200000.00.
25. Totals ltcg_112a, stcg_111a and ltcg_112 are the sums of the rows, before set-off.
26. ABCDE1234F: Loss set-off before the exemption: 200000.00 of section 111A short-term loss against the 250000.00 section 112A gain: 250000.00 - 200000.00 = 50000.00; loss left 200000.00 - 200000.00 = 0.00.
27. ABCDE1234F: 112A gain at 12.5%: 50000.00 - exemption 50000.00 = 0.00; tax 0.00 x 12.5% = 0.00.
28. ABCDE1234F: Exemption for the year 125000.00: used 50000.00, left 125000.00 - 50000.00 = 75000.00.
29. ABCDE1234F: Estimated tax (no surcharge, cess or slab-rate tax) = 0.00.
30. FGHIJ5678K: Loss set-off before the exemption: 200000.00 of section 112 long-term loss against the 250000.00 section 112A gain: 250000.00 - 200000.00 = 50000.00; loss left 200000.00 - 200000.00 = 0.00.
31. FGHIJ5678K: 112A gain at 12.5%: 50000.00 - exemption 50000.00 = 0.00; tax 0.00 x 12.5% = 0.00.
32. FGHIJ5678K: Exemption for the year 125000.00: used 50000.00, left 125000.00 - 50000.00 = 75000.00.
33. FGHIJ5678K: Estimated tax (no surcharge, cess or slab-rate tax) = 0.00.
34. The exemption is per PAN per year, so each person is worked out alone (totals.by_pan); the flat totals are the two people's figures added up.

<a id="bonus-shares-nil-cost-own-date"></a>

## Bonus shares have nil cost and their allotment date for holding period

`bonus-shares-nil-cost-own-date` · **Financial year:** 2024-25 · **Rules:** [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [STCG on listed equity and equity-oriented funds (s.111A / s.196)](tax-rules.md#section-111a-stcg), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| BONUSCO | equity | Bonus Issue Ltd | INE000A01020 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2019-01-01 | demat | BONUSCO | BUY | 100 | 50000.00 | 0.00 | 10.00 | — |
| t2 | 2024-08-01 | demat | BONUSCO | SELL | 150 | 150000.00 | 0.00 | 150.00 | — |

**Corporate actions:**

| id | instrument | kind | ex date | record date | allotment date | ratio | resulting instrument | cost share % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c1 | BONUSCO | BONUS | 2024-01-10 | null | 2024-01-15 | 1:2 | null | null |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2019-01-01 | t1 | LTCG | 112A | 100000.00 | 50000.00 | 50000.00 | 12.5 | Verified |
| t2 | 50 | 2024-01-15 | c1 | STCG | 111A | 50000.00 | 0.00 | 50000.00 | 20 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 50000.00 |
| stcg_111a | 50000.00 |
| exemption_used | 50000.00 |
| exemption_left | 75000.00 |
| estimated_tax | 10000.00 |

### Working (Agent A)

1. Bought 100 shares on 2019-01-01 at ₹500.00 = ₹50000.00 (STT recorded separately and not used). Bonus action c1: 1 bonus for 2 held (ratio 1:2), ex-date 2024-01-10, allotment date 2024-01-15; the 100 shares held before ex-date produce 100 × 1/2 = 50 bonus shares, cost nil, acquisition date 2024-01-15.
2. Sold 150 shares on 2024-08-01 at ₹1,000.00 = ₹150000.00; net sale per unit = ₹150000.00 / 150 = ₹1000.00. FIFO: the 100 original shares are sold first: sale ₹100000.00, cost ₹50000.00, gain ₹50000.00; the 50 bonus shares are sold next: sale ₹50000.00, cost ₹0.00, gain ₹50000.00.
3. Original shares held 2019-01-01 to 2024-08-01, more than 12 months: LTCG s.112A at 12.5%. Exemption used = lower of ₹50000.00 and ₹1,25,000.00 = ₹50000.00; taxable ₹0.00; tax ₹0.00.
4. Bonus shares are held from their own allotment date 2024-01-15 to 2024-08-01, under 12 months: STCG s.111A at 20% = ₹50000.00 × 20% = ₹10000.00. If the bonus shares wrongly took the original 2019 date, they would be LTCG and total LTCG ₹100000.00 would be within the ₹1,25,000 exemption, giving tax ₹0.00 instead of ₹10000.00.

### Working (Agent B)

1. c1: bonus 1 for every 2 held: 100 x 1/2 = 50 bonus shares, cost nil, holding period from the allotment date 2024-01-15. Holding 100 + 50 = 150.
2. FIFO: the 100 shares of 2019-01-01 go first, then the 50 bonus shares.
3. t2: 100 of 150 units sold on 2024-08-01. Sale amount 150000.00 x 100/150 = 100000.00; less selling charges 0.00 x 100/150 = 0.00; net 100000.00 - 0.00 = 100000.00.
4. t2: cost from t1 = 50000.00 x 100/100 = 50000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 50000.00 + 0.00 = 50000.00.
5. t2: STT 150.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
6. t2: held from 2019-01-01 to 2024-08-01; 12 months end on 2020-01-01; 2024-08-01 is after that, so held more than 12 months: long-term.
7. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
8. t2: gain = 100000.00 - 50000.00 = 50000.00.
9. t2: 50 of 150 units sold on 2024-08-01. Sale amount 150000.00 x 50/150 = 50000.00; less selling charges 0.00 x 50/150 = 0.00; net 50000.00 - 0.00 = 50000.00.
10. t2: bonus shares cost nil: 0.00.
11. t2: STT 150.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
12. t2: held from 2024-01-15 to 2024-08-01; 12 months end on 2025-01-15; 2024-08-01 is not after that, so held not more than 12 months: short-term.
13. t2: section 111A, transfer on or after 23 July 2024: 20%.
14. t2: gain = 50000.00 - 0.00 = 50000.00.
15. 112A gain at 12.5%: 50000.00 - exemption 50000.00 = 0.00; tax 0.00 x 12.5% = 0.00.
16. Exemption for the year 125000.00: used 50000.00, left 125000.00 - 50000.00 = 75000.00.
17. Section 111A gain 50000.00 x 20% = 10000.00; the 112A exemption does not apply to it.
18. Estimated tax (no surcharge, cess or slab-rate tax) = 10000.00.

<a id="bonus-stripping"></a>

## Bonus stripping: loss on original shares ignored and added to bonus cost

`bonus-stripping` · **Financial year:** 2024-25 · **Rules:** [Bonus stripping (s.94(8) / s.175(9)-(10))](tax-rules.md#bonus-stripping), [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [STCG on listed equity and equity-oriented funds (s.111A / s.196)](tax-rules.md#section-111a-stcg)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| STRIPCO | equity | Strip Test Ltd | INE000A01021 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2024-02-15 | demat | STRIPCO | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2025-02-15 | demat | STRIPCO | SELL | 100 | 80000.00 | 0.00 | 80.00 | — |
| t3 | 2025-03-01 | demat | STRIPCO | SELL | 50 | 45000.00 | 0.00 | 45.00 | — |

**Corporate actions:**

| id | instrument | kind | ex date | record date | allotment date | ratio | resulting instrument | cost share % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c1 | STRIPCO | BONUS | 2024-05-14 | 2024-05-15 | 2024-05-20 | 1:1 | null | null |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence | loss_ignored | cost_adjustment |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2024-02-15 | t1 | STCG | 111A | 80000.00 | 100000.00 | 0.00 | 20 | Unverified | 20000.00 | null |
| t3 | 50 | 2024-05-20 | c1 | STCG | 111A | 45000.00 | 10000.00 | 35000.00 | 20 | Unverified | null | 10000.00 |

**Totals:**

| Total | Value |
| --- | --- |
| stcg_111a | 35000.00 |
| estimated_tax | 7000.00 |
| units_held | 50 |
| cost_held | 10000.00 |

### Working (Agent A)

1. Bought 100 shares on 2024-02-15 at ₹1,000.00 = ₹100000.00, exactly 3 months before the record date 2024-05-15 (inside the 3-month window; the boundary day is included). Bonus action c1: 1:1 bonus, ex-date 2024-05-14, record date 2024-05-15, allotment 2024-05-20, so 100 bonus shares of nil cost are allotted on 2024-05-20.
2. Sold the 100 original shares on 2025-02-15 at ₹800.00 = ₹80000.00, exactly 9 months after the record date 2024-05-15 (inside the 9-month window; the boundary day is included), while holding all 100 bonus shares. Actual loss = ₹100000.00 − ₹80000.00 = ₹20000.00.
3. Bonus stripping rule (s.94(8); shares covered from FY 2022-23): the loss of ₹20000.00 on the original shares is ignored, so taxable gain on that sale is ₹0.00 (the row shows cost equal to sale amount ₹80000.00). The ignored loss becomes the cost of the 100 bonus shares still held on the sale date: ₹20000.00 / 100 = ₹200.00 per bonus share.
4. Original shares held 2024-02-15 to 2025-02-15 = exactly 12 months, not more than 12 months: STCG s.111A at 20%. Bonus shares held from 2024-05-20. On 2025-03-01 sold 50 bonus shares at ₹900.00 = ₹45000.00; adjusted cost = 50 × ₹200.00 = ₹10000.00; gain = ₹45000.00 − ₹10000.00 = ₹35000.00; held under 12 months: STCG s.111A at 20%.
5. Tax = ₹35000.00 × 20% = ₹7000.00. 50 bonus shares remain held with adjusted cost 50 × ₹200.00 = ₹10000.00. Without the rule, the original loss ₹20000.00 would set off against the bonus gain ₹45000.00 (same rate) leaving ₹25000.00 × 20% = ₹5000.00; if the rule applied but the cost adjustment were forgotten, tax would be ₹9000.00. Both differ from ₹7000.00. Marked Unverified for the boundary/reading.

### Working (Agent B)

1. c1: bonus 1 for every 1 held: 100 x 1/1 = 100 bonus shares, allotted 2024-05-20, cost nil. Holding 100 + 100 = 200.
2. t2 takes the 100 original shares first (FIFO).
3. t2: 100 of 100 units sold on 2025-02-15. Sale amount 80000.00 x 100/100 = 80000.00; less selling charges 0.00 x 100/100 = 0.00; net 80000.00 - 0.00 = 80000.00.
4. t2: cost from t1 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
5. t2: STT 80.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
6. t2: held from 2024-02-15 to 2025-02-15; 12 months end on 2025-02-15; 2025-02-15 is not after that, so held not more than 12 months: short-term.
7. t2: section 111A, transfer on or after 23 July 2024: 20%.
8. t2: gain = 80000.00 - 100000.00 = -20000.00.
9. Bonus stripping, FY 2024-25, shares are covered. Record date 2024-05-15: three months before is 2024-02-15 = purchase date, inside; nine months after is 2025-02-15 = sale date, inside (counting both boundary days as inside is Unverified); 100 bonus shares were still held.
10. t2: the loss 100000.00 - 80000.00 = 20000.00 is ignored; taxable result 0.00. It becomes the cost of the 100 bonus shares: 20000.00 / 100 = 200.00 each.
11. t3: 50 of 50 units sold on 2025-03-01. Sale amount 45000.00 x 50/50 = 45000.00; less selling charges 0.00 x 50/50 = 0.00; net 45000.00 - 0.00 = 45000.00.
12. t3: bonus shares: nil cost 0.00 + ignored loss 20000.00 x 50/100 = 10000.00; cost 10000.00.
13. t3: STT 45.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
14. t3: held from 2024-05-20 to 2025-03-01; 12 months end on 2025-05-20; 2025-03-01 is not after that, so held not more than 12 months: short-term.
15. t3: section 111A, transfer on or after 23 July 2024: 20%.
16. t3: gain = 45000.00 - 10000.00 = 35000.00.
17. Left: 100 - 50 = 50 bonus shares with cost 20000.00 - 10000.00 = 10000.00.
18. Section 111A gain 35000.00 x 20% = 7000.00; the 112A exemption does not apply to it.
19. Estimated tax (no surcharge, cess or slab-rate tax) = 7000.00.

<a id="debt-fund-31-march-vs-1-april-2023"></a>

## Debt fund bought 31 March 2023 versus 1 April 2023, sold in June 2025

`debt-fund-31-march-vs-1-april-2023` · **Financial year:** 2025-26 · **Rules:** [Specified mutual funds, MLDs and unlisted bonds (s.50AA / s.76)](tax-rules.md#section-50aa-specified-mutual-fund), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [LTCG on other assets and indexation (s.112, s.48 / s.197, s.72)](tax-rules.md#section-112-ltcg)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| mf_folio | ABCDE1234F | mf_folio | Example AMC | 3001 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| DEBTOLD | mutual_fund | Steady Debt Fund Old Units | INF000A01004 | `amfi_category`="Debt Scheme - Corporate Bond Fund"; `debt_percent`="100"; `fund_class`="specified_mf"; `listed`=false |
| DEBTNEW | mutual_fund | Steady Debt Fund New Units | INF000A01005 | `amfi_category`="Debt Scheme - Corporate Bond Fund"; `debt_percent`="100"; `fund_class`="specified_mf"; `listed`=false |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-03-31 | mf_folio | DEBTOLD | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t2 | 2025-06-01 | mf_folio | DEBTOLD | SELL | 1000 | 300000.00 | 0.00 | 0.00 | — |
| t3 | 2023-04-01 | mf_folio | DEBTNEW | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t4 | 2025-06-01 | mf_folio | DEBTNEW | SELL | 1000 | 300000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 1000 | 2023-03-31 | t1 | LTCG | 112 | 300000.00 | 100000.00 | 200000.00 | 12.5 | Verified |
| t4 | 1000 | 2023-04-01 | t3 | STCG | SLAB | 300000.00 | 100000.00 | 200000.00 | null | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112 | 200000.00 |
| slab_gains | 200000.00 |
| estimated_tax | 25000.00 |

### Working (Agent A)

1. DEBTOLD bought 2023-03-31: 1,000 × ₹100.00 = ₹100000.00; sold 2025-06-01: 1,000 × ₹300.00 = ₹300000.00; gain = ₹300000.00 − ₹100000.00 = ₹200000.00. Units acquired before 1 April 2023 are never caught by s.50AA.
2. DEBTOLD held 2023-03-31 to 2025-06-01 = 26 months 1 day, more than 24 months for unlisted non-equity fund units on a transfer after 23 July 2024: LTCG s.112 at 12.5% = ₹200000.00 × 12.5% = ₹25000.00.
3. DEBTNEW bought 2023-04-01 (exactly on the acquisition cutoff): 1,000 × ₹100.00 = ₹100000.00; sold 2025-06-01: 1,000 × ₹300.00 = ₹300000.00; gain = ₹300000.00 − ₹100000.00 = ₹200000.00.
4. DEBTNEW is a specified mutual fund: it invests more than 65% in debt/money-market instruments (new definition for FY 2025-26; also within the old <=35% domestic-equity test). Units were acquired on or after 1 April 2023, so s.50AA deems the gain short-term whatever the holding period. It is taxed at slab rates (section SLAB; rate not known, not in estimated_tax).
5. Totals: ltcg_112 = ₹200000.00; slab_gains = ₹200000.00; estimated_tax = ₹25000.00. If the 31 March 2023 purchase were also treated as specified, ltcg_112 would fall to ₹0.00; if the 1 April 2023 purchase were treated as long-term, estimated tax would rise to ₹50000.00.

### Working (Agent B)

1. t2: bought on 2023-03-31, before 1 April 2023, so section 50AA never applies; unlisted non-equity fund unit sold from 23 July 2024: 24 months.
2. t2: 1000 of 1000 units sold on 2025-06-01. Sale amount 300000.00 x 1000/1000 = 300000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 300000.00 - 0.00 = 300000.00.
3. t2: cost from t1 = 100000.00 x 1000/1000 = 100000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 100000.00 + 0.00 = 100000.00.
4. t2: held from 2023-03-31 to 2025-06-01; 24 months end on 2025-03-31; 2025-06-01 is after that, so held more than 24 months: long-term.
5. t2: section 112, transfer on or after 23 July 2024: 12.5%.
6. t2: gain = 300000.00 - 100000.00 = 200000.00.
7. t4: bought on 2023-04-01 and the fund has 100% debt, more than 65%: specified fund, always short-term at slab rates, whatever the holding period.
8. t4: 1000 of 1000 units sold on 2025-06-01. Sale amount 300000.00 x 1000/1000 = 300000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 300000.00 - 0.00 = 300000.00.
9. t4: cost from t3 = 100000.00 x 1000/1000 = 100000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 100000.00 + 0.00 = 100000.00.
10. t4: gain = 300000.00 - 100000.00 = 200000.00.
11. Section 112 gain 200000.00 x 12.5% = 25000.00; the 112A exemption does not apply to it.
12. Slab-rate tax is not part of estimated_tax.
13. Estimated tax (no surcharge, cess or slab-rate tax) = 25000.00.

<a id="demerger-cost-apportionment"></a>

## Demerger splits old cost 40% to resulting company and 60% retained

`demerger-cost-apportionment` · **Financial year:** 2024-25 · **Rules:** [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| PARENT | equity | Parent Industries Ltd | INE000A01022 | `listed`=true |
| NEWCO | equity | Resulting Spinoff Ltd | INE000A01023 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2021-01-05 | demat | PARENT | BUY | 1000 | 1000000.00 | 0.00 | 1000.00 | — |
| t2 | 2024-08-01 | demat | NEWCO | SELL | 500 | 1000000.00 | 0.00 | 1000.00 | — |
| t3 | 2024-08-02 | demat | PARENT | SELL | 1000 | 1200000.00 | 0.00 | 1200.00 | — |

**Corporate actions:**

| id | instrument | kind | ex date | record date | allotment date | ratio | resulting instrument | cost share % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c1 | PARENT | DEMERGER | 2024-02-01 | null | null | 1:2 | NEWCO | 40 |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 500 | 2021-01-05 | t1 | LTCG | 112A | 1000000.00 | 400000.00 | 600000.00 | 12.5 | Verified |
| t3 | 1000 | 2021-01-05 | t1 | LTCG | 112A | 1200000.00 | 600000.00 | 600000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 1200000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 134375.00 |

### Working (Agent A)

1. Bought 1,000 PARENT shares on 2021-01-05 at ₹1,000.00 = ₹1000000.00 (STT recorded separately and not used). Demerger c1: ex-date 2024-02-01, ratio 1:2 (new:old), resulting company NEWCO, cost share to resulting company 40%.
2. Cost of NEWCO shares = old cost ₹1000000.00 × 40 / 100 = ₹400000.00. PARENT cost falls by the same amount: ₹1000000.00 − ₹400000.00 = ₹600000.00. Units: 1,000 old × 1/2 = 500 NEWCO shares; PARENT 1,000 shares unchanged.
3. Sold 500 NEWCO shares on 2024-08-01 at ₹2,000.00 = ₹1000000.00; gain = ₹1000000.00 − ₹400000.00 = ₹600000.00. Sold 1,000 PARENT shares on 2024-08-02 at ₹1,200.00 = ₹1200000.00; gain = ₹1200000.00 − ₹600000.00 = ₹600000.00.
4. Both holdings include the old holding period from 2021-01-05, so both are held more than 12 months: LTCG s.112A at 12.5% after 23 July 2024.
5. Total LTCG = ₹600000.00 + ₹600000.00 = ₹1200000.00. Exemption used = lower of ₹1200000.00 and ₹1,25,000.00 = ₹125000.00; taxable gain = ₹1075000.00; tax = ₹1075000.00 × 12.5% = ₹134375.00.
6. If PARENT cost were not reduced (kept at ₹1000000.00), PARENT gain would be only ₹200000.00, and estimated tax would be ₹84375.00 instead of ₹134375.00.

### Working (Agent B)

1. c1: 1 NEWCO share for every 2 PARENT: 1000 x 1/2 = 500 NEWCO shares.
2. Cost share of NEWCO 40%: 1000000.00 x 40% = 400000.00; PARENT keeps 1000000.00 - 400000.00 = 600000.00.
3. NEWCO's holding period includes the time PARENT was held, so it starts on 2021-01-05.
4. t2: 500 of 500 units sold on 2024-08-01. Sale amount 1000000.00 x 500/500 = 1000000.00; less selling charges 0.00 x 500/500 = 0.00; net 1000000.00 - 0.00 = 1000000.00.
5. t2: cost of the 500 NEWCO shares 400000.00.
6. t2: STT 1000.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
7. t2: held from 2021-01-05 to 2024-08-01; 12 months end on 2022-01-05; 2024-08-01 is after that, so held more than 12 months: long-term.
8. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
9. t2: gain = 1000000.00 - 400000.00 = 600000.00.
10. t3: 1000 of 1000 units sold on 2024-08-02. Sale amount 1200000.00 x 1000/1000 = 1200000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 1200000.00 - 0.00 = 1200000.00.
11. t3: cost of the 1000 PARENT shares after the demerger 600000.00.
12. t3: STT 1200.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
13. t3: held from 2021-01-05 to 2024-08-02; 12 months end on 2022-01-05; 2024-08-02 is after that, so held more than 12 months: long-term.
14. t3: section 112A, transfer on or after 23 July 2024: 12.5%.
15. t3: gain = 1200000.00 - 600000.00 = 600000.00.
16. 112A gain at 12.5%: 1200000.00 - exemption 125000.00 = 1075000.00; tax 1075000.00 x 12.5% = 134375.00.
17. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
18. Estimated tax (no surcharge, cess or slab-rate tax) = 134375.00.

<a id="demerger-purchase-charges"></a>

## Demerger splits purchase charges 40% to resulting company and 60% retained

`demerger-purchase-charges` · **Financial year:** 2024-25 · **Rules:** [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| PARENT | equity | Parent Industries Ltd | INE000A01043 | `listed`=true |
| NEWCO | equity | Resulting Spinoff Ltd | INE000A01044 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2021-01-05 | demat | PARENT | BUY | 1000 | 1000000.00 | 10000.00 | 1000.00 | — |
| t2 | 2024-08-01 | demat | NEWCO | SELL | 500 | 1000000.00 | 0.00 | 1000.00 | — |
| t3 | 2024-08-02 | demat | PARENT | SELL | 1000 | 1200000.00 | 0.00 | 1200.00 | — |

**Corporate actions:**

| id | instrument | kind | ex date | record date | allotment date | ratio | resulting instrument | cost share % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c1 | PARENT | DEMERGER | 2024-02-01 | null | null | 1:2 | NEWCO | 40 |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 500 | 2021-01-05 | t1 | LTCG | 112A | 1000000.00 | 404000.00 | 596000.00 | 12.5 | Verified |
| t3 | 1000 | 2021-01-05 | t1 | LTCG | 112A | 1200000.00 | 606000.00 | 594000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 1190000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 133125.00 |

### Working (Agent A)

1. Bought 1,000 PARENT shares on 2021-01-05 at ₹1,000.00 = ₹1000000.00 plus purchase charges ₹10000.00 (STT ₹1000.00 recorded separately and not used); total cost of acquisition with purchase charges = ₹1010000.00. Demerger c1: ex-date 2024-02-01, ratio 1:2 (new:old), resulting company NEWCO, cost share to resulting company 40%.
2. The cost of acquisition (including purchase charges, following s.49(2C)-(2D) and the cost rules in docs/tax-rules.md) is split in the same 40/60 share. NEWCO cost = ₹1010000.00 × 40 / 100 = ₹404000.00. PARENT cost falls by the same amount: ₹1010000.00 − ₹404000.00 = ₹606000.00. Units: 1,000 old × 1/2 = 500 NEWCO shares; PARENT 1,000 shares unchanged.
3. Sold 500 NEWCO shares on 2024-08-01 at ₹2,000.00 = ₹1000000.00; gain = ₹1000000.00 − ₹404000.00 = ₹596000.00. Sold 1,000 PARENT shares on 2024-08-02 at ₹1,200.00 = ₹1200000.00; gain = ₹1200000.00 − ₹606000.00 = ₹594000.00.
4. Both holdings include the old holding period from 2021-01-05, so both are held more than 12 months: LTCG s.112A at 12.5% after 23 July 2024.
5. Total LTCG = ₹596000.00 + ₹594000.00 = ₹1190000.00. Exemption used = lower of ₹1190000.00 and ₹1,25,000.00 = ₹125000.00; taxable gain = ₹1065000.00; tax = ₹1065000.00 × 12.5% = ₹133125.00.
6. If all purchase charges stayed with the old company, NEWCO cost would be ₹400000.00 (gain ₹600000.00) and PARENT cost ₹610000.00 (gain ₹590000.00). The total gain and tax would happen to be the same, but both rows' costs and gains would be wrong, so this example catches that error.

### Working (Agent B)

1. c1: 1 NEWCO share for every 2 PARENT: 1000 x 1/2 = 500 NEWCO shares.
2. Purchase cost is 1000000.00 + purchase charges 10000.00 = 1010000.00. Cost share of NEWCO 40%: 1010000.00 x 40% = 404000.00; PARENT keeps 1010000.00 - 404000.00 = 606000.00. The purchase charges are split by the same 40/60 cost share.
3. NEWCO's holding period includes the time PARENT was held, so it starts on 2021-01-05.
4. t2: 500 of 500 units sold on 2024-08-01. Sale amount 1000000.00 x 500/500 = 1000000.00; less selling charges 0.00 x 500/500 = 0.00; net 1000000.00 - 0.00 = 1000000.00.
5. t2: cost of the 500 NEWCO shares 404000.00. STT 1000.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
6. t2: held from 2021-01-05 to 2024-08-01; 12 months end on 2022-01-05; 2024-08-01 is after that, so held more than 12 months: long-term. Section 112A, transfer on or after 23 July 2024: 12.5%. Gain = 1000000.00 - 404000.00 = 596000.00.
7. t3: 1000 of 1000 units sold on 2024-08-02. Sale amount 1200000.00 x 1000/1000 = 1200000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 1200000.00 - 0.00 = 1200000.00.
8. t3: cost of the 1000 PARENT shares after the demerger 606000.00. STT 1200.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost. Held from 2021-01-05 to 2024-08-02, more than 12 months: long-term; section 112A, 12.5%. Gain = 1200000.00 - 606000.00 = 594000.00.
9. 112A gain at 12.5%: 1190000.00 - exemption 125000.00 = 1065000.00; tax 1065000.00 x 12.5% = 133125.00. Exemption used 125000.00, left 0.00. Estimated tax (no surcharge, cess or slab-rate tax) = 133125.00.

<a id="dividend-after-1-april-2020"></a>

## Dividend received on 1 April 2020 is taxable at slab rates

`dividend-after-1-april-2020` · **Financial year:** 2020-21 · **Rules:** [Dividends, SGB interest and PPF interest](tax-rules.md#dividends-and-interest)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| DOMCO | equity | Dividend Textiles Ltd | INE000A01032 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| d1 | 2020-04-01 | demat | DOMCO | DIVIDEND | 1000 | 50000.00 | 0.00 | 0.00 | `payer`="domestic_company" |

### Expected

_No gain rows (income only)._

**Totals:**

| Total | Value |
| --- | --- |
| exempt_dividend | 0.00 |
| taxable_dividend | 50000.00 |

### Working (Agent A)

1. Dividend d1 received 2020-04-01 from a domestic Indian company: ₹50,000.00. FA20 s.7(e) withdraws the s.10(34) exemption for dividends received on or after 1 April 2020, so the whole dividend is taxable in the investor's hands at slab rates. The receipt date is exactly the 1 April 2020 boundary day and is therefore taxable.
2. The s.115BBDA ₹10 lakh threshold governs the old pre-April-2020 excess-dividend charge; after 1 April 2020 the dividend is chargeable at slab rates under the normal dividend rule in rules.md. Slab rate is not known and slab-rate tax is not included in estimated_tax.
3. Taxable dividend = ₹50,000.00; exempt dividend = ₹0.00. A receipt one day earlier on 2020-03-31 would be exempt.

### Working (Agent B)

1. Received on 2020-04-01, on or after 1 April 2020: taxable at slab rates in the investor's hands. 50000.00 - 0.00 exempt = 50000.00 taxable.
2. Evidence: Verified. Slab-rate tax is not estimated.

<a id="dividend-before-1-april-2020"></a>

## Dividend received on 31 March 2020 is exempt

`dividend-before-1-april-2020` · **Financial year:** 2019-20 · **Rules:** [Dividends, SGB interest and PPF interest](tax-rules.md#dividends-and-interest)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| DOMCO | equity | Dividend Textiles Ltd | INE000A01032 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| d1 | 2020-03-31 | demat | DOMCO | DIVIDEND | 1000 | 50000.00 | 0.00 | 0.00 | `payer`="domestic_company" |

### Expected

_No gain rows (income only)._

**Totals:**

| Total | Value |
| --- | --- |
| exempt_dividend | 50000.00 |
| taxable_dividend | 0.00 |

### Working (Agent A)

1. Dividend d1 received 2020-03-31 from a domestic Indian company: ₹50,000.00. Under s.10(34), before 1 April 2020 dividends referred to in s.115-O (domestic company dividends) are exempt.
2. s.115BBDA charges 10% only on domestic-company dividends exceeding ₹10,00,000 in the year for a resident individual/HUF/firm; here total domestic-company dividends are ₹50,000.00, below ₹10,00,000.00, so no part is taxable.
3. Exempt dividend = ₹50,000.00; taxable dividend = ₹0.00. The receipt is one day before the 1 April 2020 change (a receipt on 2020-04-01 would be taxable at slab rates).

### Working (Agent B)

1. Received on 2020-03-31, before 1 April 2020, from a domestic company: exempt under section 10(34).
2. The year's dividends 50000.00 are not above 1000000.00, so section 115BBDA taxes nothing: exempt 50000.00, taxable 50000.00 - 50000.00 = 0.00.
3. Evidence: Verified.

<a id="epf-interest-above-threshold-two-years"></a>

## EPF: own contributions above ₹2.5 lakh over two years with employer amounts

`epf-interest-above-threshold-two-years` · **Financial year:** 2021-22 to 2022-23 · **Rules:** [EPF and PF: taxable interest on contributions above the threshold (s.10(11)-(12), Rule 9D / Schedule II, Rule 277)](tax-rules.md#epf-taxable-interest)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| epf | ABCDE1234F | epf | EPFO | EPF-001 | — |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2021-04-05 | epf | null | CONTRIBUTION | 0 | 400000.00 | 0.00 | 0.00 | `employee`="300000.00"; `employer`="100000.00" |
| t2 | 2022-03-31 | epf | null | INTEREST | 0 | 32000.00 | 0.00 | 0.00 | — |
| t3 | 2022-04-05 | epf | null | CONTRIBUTION | 0 | 500000.00 | 0.00 | 0.00 | `employee`="400000.00"; `employer`="100000.00" |
| t4 | 2023-03-31 | epf | null | INTEREST | 0 | 74560.00 | 0.00 | 0.00 | — |

### Expected

_No gain rows (income only)._

**Totals:**

| Total | Value |
| --- | --- |
| epf_taxable_interest | 20320.00 |
| epf_exempt_interest | 86240.00 |

**By financial year:**

| PAN / FY | epf_taxable_interest | epf_exempt_interest |
| --- | --- | --- |
| 2021-22 | 4000.00 | 28000.00 |
| 2022-23 | 16320.00 | 58240.00 |

### Working (Agent A)

1. FY 2021-22 contribution: total ₹400000.00 = employee/person ₹300000.00 + employer ₹100000.00. Employer contribution does not count toward the ₹2,50,000 threshold. Person's contribution above threshold = ₹300000.00 − ₹2,50,000.00 = ₹50000.00 goes to the taxable contribution account.
2. Non-taxable contribution = employee part up to threshold ₹250000.00 + employer ₹100000.00 = ₹350000.00. Opening taxable account ₹0.00; opening non-taxable account ₹0.00.
3. FY 2021-22 interest credited ₹32000.00 on total contribution ₹400000.00. Allocated in proportion to balances: taxable interest = ₹32000.00 × ₹50000.00 / ₹400000.00 = ₹4000.00; exempt interest = ₹32000.00 − ₹4000.00 = ₹28000.00. (Proportional allocation within the year is an assumption; see open_questions.md.)
4. Closing FY 2021-22: taxable account = ₹50000.00 + ₹4000.00 = ₹54000.00; non-taxable account = ₹350000.00 + ₹28000.00 = ₹378000.00.
5. FY 2022-23 contribution: employee ₹400000.00 + employer ₹100000.00 = ₹500000.00. Excess person contribution over ₹2,50,000 = ₹400000.00 − ₹2,50,000.00 = ₹150000.00 to taxable account; non-taxable contribution = ₹250000.00 + ₹100000.00 = ₹350000.00.
6. Balances before FY 2022-23 interest: taxable ₹54000.00 + ₹150000.00 = ₹204000.00; non-taxable ₹378000.00 + ₹350000.00 = ₹728000.00; total ₹204000.00 + ₹728000.00 = ₹932000.00.
7. FY 2022-23 interest credited ₹74560.00. Taxable interest = ₹74560.00 × ₹204000.00 / ₹932000.00 = ₹16320.00; exempt interest = ₹74560.00 − ₹16320.00 = ₹58240.00. The earlier excess contribution and its interest stay in the taxable account, so taxable interest grows from ₹4000.00 (on ₹50,000.00 excess) to ₹16320.00 (on ₹204000.00 taxable corpus). If the earlier taxable corpus were forgotten, allocating by this year's ₹150000.00 excess out of total contributions would give a different figure (proxy ₹22368.00).
8. Totals over two years: taxable interest = ₹4000.00 + ₹16320.00 = ₹20320.00; exempt interest = ₹28000.00 + ₹58240.00 = ₹86240.00. Total interest ₹106560.00 = taxable + exempt. Taxable EPF interest is income at slab rates and is not included in estimated_tax.

### Working (Agent B)

1. The employer contributes, so the yearly limit on the person's own contributions is 250000.00. The balance before t1 is taken as 0.00 because none is recorded.
2. FY 2021-22: own contribution 300000.00 - 250000.00 = 50000.00 above the limit, into the taxable account; employer 100000.00 does not count toward the limit.
3. FY 2021-22: taxable account 0.00 + 50000.00 = 50000.00; non-taxable account 0.00 + 250000.00 + 100000.00 = 350000.00; together 400000.00.
4. FY 2021-22: taxable interest 32000.00 x 50000.00 / 400000.00 = 4000.00; exempt interest 32000.00 - 4000.00 = 28000.00.
5. FY 2021-22: closing taxable account 50000.00 + 4000.00 = 54000.00; closing non-taxable account 350000.00 + 28000.00 = 378000.00.
6. FY 2022-23: own contribution 400000.00 - 250000.00 = 150000.00 above the limit, into the taxable account; employer 100000.00 does not count toward the limit.
7. FY 2022-23: taxable account 54000.00 + 150000.00 = 204000.00; non-taxable account 378000.00 + 250000.00 + 100000.00 = 728000.00; together 932000.00.
8. FY 2022-23: taxable interest 74560.00 x 204000.00 / 932000.00 = 16320.00; exempt interest 74560.00 - 16320.00 = 58240.00.
9. FY 2022-23: closing taxable account 204000.00 + 16320.00 = 220320.00; closing non-taxable account 728000.00 + 58240.00 = 786240.00.
10. Two years, epf_taxable_interest: 4000.00 + 16320.00 = 20320.00.
11. Two years, epf_exempt_interest: 28000.00 + 58240.00 = 86240.00.
12. Evidence: limit, two accounts and cumulative taxable account Verified; splitting a year's interest by the balances is Unverified.

<a id="epf-own-share-without-employer"></a>

## Provident fund contributions in a year without an employer's share

`epf-own-share-without-employer` · **Financial year:** 2021-22 · **Rules:** [EPF and PF: taxable interest on contributions above the threshold (s.10(11)-(12), Rule 9D / Schedule II, Rule 277)](tax-rules.md#epf-taxable-interest)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| epf | ABCDE1234F | epf | EPFO | E-1 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| PF | epf | Provident fund | null | — |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c1 | 2021-04-05 | epf | PF | CONTRIBUTION | 0 | 600000.00 | 0.00 | 0.00 | `employee`="600000.00"; `employer`="0.00" |
| i1 | 2022-03-31 | epf | PF | INTEREST | 0 | 48000.00 | 0.00 | 0.00 | — |

### Expected

_No gain rows (income only)._

**Totals:**

| Total | Value |
| --- | --- |
| epf_taxable_interest | 8000.00 |
| epf_exempt_interest | 40000.00 |

### Working (Agent A)

1. FY 2021-22: Income-tax Act, 1961, s.10(12) first and second provisos and Rule 9D apply (FA21; the 2025 Act does not apply).
2. Contribution c1 on 2021-04-05: employee share = 600000.00, employer share = 0.00; total contribution = 600000.00 + 0.00 = 600000.00.
3. Every contribution of the fund year records both employee and employer amounts and the employer part is 0.00, so the fund has no employer contribution and the threshold is 500000.00 (s.10(12) second proviso; Rule 9D).
4. Excess own contribution that enters the taxable account = 600000.00 - 500000.00 = 100000.00.
5. Contribution in the non-taxable account = 600000.00 - 100000.00 = 500000.00 (total balance = 500000.00 + 100000.00 = 600000.00).
6. Interest i1 on 2022-03-31 = 48000.00 is split using the fund-year balances before the credit: taxable interest = 48000.00 x (100000.00 / 600000.00) = 8000.00; exempt interest = 48000.00 x (500000.00 / 600000.00) = 40000.00.
7. Check: 8000.00 + 40000.00 = 48000.00. No withdrawals or opening balance change either account.
8. Charges and STT on c1 and i1 are 0.00 and do not change these figures.
9. The rules do not prescribe how interest within a year is apportioned (EPFO credits on monthly balances); the balance-proportional split above is the reading used here because the fund's own taxable-interest statement is not in the input.

### Working (Agent B)

1. The contribution of 5 Apr 2021 is on or after 1 Apr 2021, so it counts toward the threshold.
2. The employer's part is 0.00 in the year's only contribution, so the threshold is 5,00,000, not 2,50,000.
3. Taxable account: 600000.00 - 500000.00 = 100000.00.
4. Non-taxable account: 600000.00 - 100000.00 = 500000.00. There is no balance at 31 Mar 2021 on record.
5. Both parts come from one contribution on one day and nothing is withdrawn, so each part earns interest for the same time and the interest is split by amount.
6. Taxable interest: 48000.00 x 100000.00 / 600000.00 = 8000.00.
7. Exempt interest: 48000.00 - 8000.00 = 40000.00.
8. Evidence: threshold and two-account method Verified (s.10(11)-(12), Rule 9D). How interest is apportioned within a year is Unverified in general; the equal timing here leaves no difference.
9. Taxable interest is taxed at slab rates, so no estimated tax is given.

<a id="equity-fund-ltcg"></a>

## Equity-oriented mutual fund held over 12 months: LTCG under s.112A

`equity-fund-ltcg` · **Financial year:** 2024-25 · **Rules:** [Fund classes: equity-oriented, gold, overseas, hybrid, fund-of-funds](tax-rules.md#equity-oriented-fund), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [fund classifier](tax-rules.md#fund-classifier)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| mf_folio | ABCDE1234F | mf_folio | Example AMC | 3001 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| EQUITYFUND | mutual_fund | Blue Ribbon Equity Fund | INF000A01006 | `amfi_category`="Equity Scheme - Large Cap Fund"; `domestic_equity_percent`="80"; `fund_class`="equity_oriented"; `listed`=false |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-01-10 | mf_folio | EQUITYFUND | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t2 | 2024-08-01 | mf_folio | EQUITYFUND | SELL | 1000 | 300000.00 | 0.00 | 300.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 1000 | 2023-01-10 | t1 | LTCG | 112A | 300000.00 | 100000.00 | 200000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 200000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 9375.00 |

### Working (Agent A)

1. Bought 1,000 units × ₹100.00 = ₹100000.00 on 2023-01-10; sold 1,000 units × ₹300.00 = ₹300000.00 on 2024-08-01; gain = ₹300000.00 − ₹100000.00 = ₹200000.00. STT ₹300.00 on transfer is recorded separately and not used (open_questions.md).
2. Fund class: 80% of total proceeds in equity shares of domestic listed companies, at least 65%, so it is an equity-oriented fund under s.112A Explanation (a). It is not a specified fund (domestic equity is more than 35% and debt is not more than 65%).
3. Holding 2023-01-10 to 2024-08-01 is more than 12 months: LTCG s.112A at 12.5% for a transfer on/after 23 July 2024. No indexation.
4. Exemption used = lower of ₹200000.00 and ₹1,25,000.00 = ₹125000.00; taxable gain = ₹200000.00 − ₹125000.00 = ₹75000.00; tax = ₹75000.00 × 12.5% = ₹9375.00.
5. Wrongly treating it as non-equity s.112 would give tax ₹25000.00 with no exemption; wrongly treating it as specified would put ₹200000.00 in slab_gains.

### Working (Agent B)

1. 80% domestic equity, at least 65%: equity-oriented fund, 12 months, listed or not.
2. t2: 1000 of 1000 units sold on 2024-08-01. Sale amount 300000.00 x 1000/1000 = 300000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 300000.00 - 0.00 = 300000.00.
3. t2: cost from t1 = 100000.00 x 1000/1000 = 100000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 100000.00 + 0.00 = 100000.00.
4. t2: STT 300.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t2: held from 2023-01-10 to 2024-08-01; 12 months end on 2024-01-10; 2024-08-01 is after that, so held more than 12 months: long-term.
6. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
7. t2: gain = 300000.00 - 100000.00 = 200000.00.
8. 112A gain at 12.5%: 200000.00 - exemption 125000.00 = 75000.00; tax 75000.00 x 12.5% = 9375.00.
9. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
10. Estimated tax (no surcharge, cess or slab-rate tax) = 9375.00.

<a id="fifo-charges-and-stt"></a>

## FIFO across two purchases with charges and STT recorded separately

`fifo-charges-and-stt` · **Financial year:** 2024-25 · **Rules:** [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [STCG on listed equity and equity-oriented funds (s.111A / s.196)](tax-rules.md#section-111a-stcg), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| FIFOCO | equity | FIFO Supplies Ltd | INE000A01031 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-01-10 | demat | FIFOCO | BUY | 100 | 10000.00 | 100.00 | 10.00 | — |
| t2 | 2024-01-10 | demat | FIFOCO | BUY | 100 | 12000.00 | 100.00 | 12.00 | — |
| t3 | 2024-08-01 | demat | FIFOCO | SELL | 150 | 22500.00 | 150.00 | 20.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t3 | 100 | 2023-01-10 | t1 | LTCG | 112A | 14900.00 | 10100.00 | 4800.00 | 12.5 | Verified |
| t3 | 50 | 2024-01-10 | t2 | STCG | 111A | 7450.00 | 6050.00 | 1400.00 | 20 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 4800.00 |
| stcg_111a | 1400.00 |
| exemption_used | 4800.00 |
| exemption_left | 120200.00 |
| estimated_tax | 280.00 |
| units_held | 50 |
| cost_held | 6050.00 |

### Working (Agent A)

1. Lot 1 (t1, 2023-01-10): 100 × ₹100.00 = ₹10000.00 amount; purchase charges ₹100.00 are added to cost (brokerage etc. without STT) = ₹10100.00 cost, ₹101.00 per unit. STT ₹10.00 is recorded separately and not used (open_questions.md).
2. Lot 2 (t2, 2024-01-10): 100 × ₹120.00 = ₹12000.00 amount; purchase charges ₹100.00 added to cost = ₹12100.00 cost, ₹121.00 per unit. STT ₹12.00 recorded separately and not used.
3. Sale t3 (2024-08-01): 150 × ₹150.00 = ₹22500.00 amount; sale charges ₹150.00 are deducted from sale proceeds = ₹22350.00 net sale, ₹149.00 per unit. STT ₹20.00 recorded separately and not used.
4. FIFO per demat account: the sale takes all 100 units of lot 1 first, then 50 units of lot 2. Lot 1: sale 100 × ₹149.00 = ₹14900.00; cost ₹10100.00; gain = ₹4800.00. Held from 2023-01-10 to 2024-08-01, more than 12 months: LTCG s.112A at 12.5%.
5. Lot 2: sale 50 × ₹149.00 = ₹7450.00; cost 50/100 × ₹12100.00 = ₹6050.00; gain = ₹1400.00. Held from 2024-01-10 to 2024-08-01, under 12 months: STCG s.111A at 20% after 23 July 2024.
6. LTCG exemption used = lower of ₹4800.00 and ₹1,25,000.00 = ₹4800.00; exemption left ₹120200.00; LTCG tax ₹0.00. STCG tax = ₹1400.00 × 20% = ₹280.00. Remaining 50 units from lot 2: cost ₹6050.00.
7. If charges were forgotten: lot 1 cost ₹10000.00, lot 2 cost ₹12000.00, net sale ₹22500.00; lot 1 gain ₹5000.00, lot 2 gain ₹1500.00, STCG tax ₹300.00 instead of ₹280.00. A LIFO order would also change the result.

### Working (Agent B)

1. FIFO: 150 sold = 100 from t1 + 50 from t2. Charges are added to cost and taken off the sale amount, in proportion to units; sale_amount in the rows is after selling charges.
2. t3: 100 of 150 units sold on 2024-08-01. Sale amount 22500.00 x 100/150 = 15000.00; less selling charges 150.00 x 100/150 = 100.00; net 15000.00 - 100.00 = 14900.00.
3. t3: cost from t1 = 10000.00 x 100/100 = 10000.00, plus purchase charges 100.00 x 100/100 = 100.00; cost 10000.00 + 100.00 = 10100.00.
4. t3: STT 20.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t3: held from 2023-01-10 to 2024-08-01; 12 months end on 2024-01-10; 2024-08-01 is after that, so held more than 12 months: long-term.
6. t3: section 112A, transfer on or after 23 July 2024: 12.5%.
7. t3: gain = 14900.00 - 10100.00 = 4800.00.
8. t3: 50 of 150 units sold on 2024-08-01. Sale amount 22500.00 x 50/150 = 7500.00; less selling charges 150.00 x 50/150 = 50.00; net 7500.00 - 50.00 = 7450.00.
9. t3: cost from t2 = 12000.00 x 50/100 = 6000.00, plus purchase charges 100.00 x 50/100 = 50.00; cost 6000.00 + 50.00 = 6050.00.
10. t3: STT 20.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
11. t3: held from 2024-01-10 to 2024-08-01; 12 months end on 2025-01-10; 2024-08-01 is not after that, so held not more than 12 months: short-term.
12. t3: section 111A, transfer on or after 23 July 2024: 20%.
13. t3: gain = 7450.00 - 6050.00 = 1400.00.
14. Left: 100 - 50 = 50 units of t2, cost (12000.00 + 100.00) x 50/100 = 6050.00.
15. 112A gain at 12.5%: 4800.00 - exemption 4800.00 = 0.00; tax 0.00 x 12.5% = 0.00.
16. Exemption for the year 125000.00: used 4800.00, left 125000.00 - 4800.00 = 120200.00.
17. Section 111A gain 1400.00 x 20% = 280.00; the 112A exemption does not apply to it.
18. Estimated tax (no surcharge, cess or slab-rate tax) = 280.00.

<a id="gold-etf-and-gold-fund-held-18-months"></a>

## Gold ETF and gold fund of funds sold in October 2026

`gold-etf-and-gold-fund-held-18-months` · **Financial year:** 2026-27 · **Rules:** [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [gold funds (Fund classes)](tax-rules.md#equity-oriented-fund)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| folio | ABCDE1234F | mf_folio | Example Mutual Fund | 55501 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| GETF | etf | Example Gold ETF | INF000A01029 | `amfi_category`="Other Scheme - Gold ETF"; `listed`=true |
| GFOF | mutual_fund | Example Gold Fund of Fund | INF000A01037 | `amfi_category`="Other Scheme - FoF Domestic"; `listed`=false |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2025-04-01 | demat | GETF | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t2 | 2026-10-05 | demat | GETF | SELL | 1000 | 140000.00 | 0.00 | 0.00 | — |
| t3 | 2025-04-01 | folio | GFOF | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t4 | 2026-10-05 | folio | GFOF | REDEMPTION | 1000 | 140000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 1000 | 2025-04-01 | t1 | LTCG | 112 | 140000.00 | 100000.00 | 40000.00 | 12.5 | Supported |
| t4 | 1000 | 2025-04-01 | t3 | STCG | SLAB | 140000.00 | 100000.00 | 40000.00 | null | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112 | 40000.00 |
| slab_gains | 40000.00 |
| estimated_tax | 5000.00 |

### Working (Agent A)

1. Tax year 2026-27: the Income-tax Act, 2025 applies (s.1(3)); the 1961 Act section names are written in `section` and the 2025 Act sections are named here.
2. GETF t1 buy on 2025-04-01: cost = 100000.00 + 0.00 purchase charges = 100000.00 (1000 units).
3. GETF t2 SELL on 2026-10-05: sale amount = 140000.00 - 0.00 selling charges = 140000.00; STT 0.00 is not deducted. Gain = 140000.00 - 100000.00 = 40000.00.
4. GETF is a listed gold ETF (facts listed true; AMFI category Other Scheme - Gold ETF). For tax year 2026-27 the 2025 Act s.76(5)(b) specified-fund test (same as FY 2025-26) covers funds with more than 65% in debt/money-market instruments or 65% or more in units of such a fund; gold ETFs fall outside it. As a listed unit that is not equity-oriented, its holding period is 12 months from 23 July 2024 and under the 2025 Act s.2(101).
5. Held from 2025-04-01 to 2026-10-05: more than 12 months (18 months and 4 days), so LTCG. 2025 Act s.197 (1961 s.112 in `section`) taxes it at 12.5% without indexation. Evidence Supported: the 12-month period for listed non-equity units from 23 July 2024 is Supported; the rate is Verified.
6. GFOF t3 buy on 2025-04-01: cost = 100000.00 + 0.00 = 100000.00.
7. GFOF t4 REDEMPTION on 2026-10-05: sale amount = 140000.00 - 0.00 = 140000.00; STT 0.00 is not deducted. Gain = 140000.00 - 100000.00 = 40000.00.
8. GFOF is an unlisted non-equity gold fund of funds (listed false; not equity-oriented because a gold fund does not invest 65% in domestic listed equity shares; it also falls outside the new specified-fund definition because it does not invest in debt/money-market instruments, and in any case a specified fund would also be short-term at slab rates).
9. An unlisted non-equity fund unit is held long-term only if held more than 24 months for transfers from 23 July 2024 and under the 2025 Act s.2(101). Held from 2025-04-01 to 2026-10-05: 18 months and 4 days, not more than 24 months, so STCG at slab rates (no fixed rate, so rate_percent is null; slab-rate tax is not in estimated_tax).
10. Totals: ltcg_112 = 40000.00; slab_gains = 40000.00.
11. estimated_tax = 40000.00 x 12.5% = 5000.00 (the slab-rate gain of 40000.00 is left out of estimated_tax).

### Working (Agent B)

1. Sales on 5 Oct 2026 are in tax year 2026-27, so the 2025 Act applies: s.2(101) for the period, s.197 (1961: s.112) for the long-term gain, s.76 (1961: s.50AA) for specified funds.
2. Both were bought on or after 1 Apr 2023, so s.76 must be checked. From FY 2025-26 a specified fund has more than 65% in debt and money-market instruments, or 65% or more in units of such a fund. Gold ETFs and gold funds fall outside, so the holding period decides.
3. Neither is equity-oriented, so s.198 (112A) and s.196 (111A) don't apply.
4. Gold ETF (t2): 140000.00 - 100000.00 = 40000.00. A listed unit needs more than 12 months; 1 Apr 2025 to 5 Oct 2026 is 18 months and 4 days, so long-term at 12.5% without indexation, s.197.
5. Gold fund of funds (t4): 140000.00 - 100000.00 = 40000.00. An unlisted unit that is not equity-oriented needs more than 24 months; 18 months and 4 days is less, so short-term at slab rates (rate null: the slab isn't known).
6. Tax: 40000.00 x 12.5% = 5000.00. The slab gain of 40000.00 is not in the estimate. The 1,25,000 exemption is only for s.198 gains, so none is used.
7. Evidence: t2 Supported, because that listed fund units get the 12-month period is Supported. t4 Verified: the 24-month period is Verified, and the gain would be short-term at slab rates even if the fund were specified.

<a id="gold-etf-and-gold-fund-of-funds"></a>

## Gold ETF and gold fund of funds sold in FY 2025-26: outside the new specified definition

`gold-etf-and-gold-fund-of-funds` · **Financial year:** 2025-26 · **Rules:** [Specified mutual funds, MLDs and unlisted bonds (s.50AA / s.76)](tax-rules.md#section-50aa-specified-mutual-fund), [LTCG on other assets and indexation (s.112, s.48 / s.197, s.72)](tax-rules.md#section-112-ltcg), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [Fund classes: equity-oriented, gold, overseas, hybrid, fund-of-funds](tax-rules.md#equity-oriented-fund)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| mf_folio | ABCDE1234F | mf_folio | Example AMC | 3001 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| GOLDETF | etf | Gold Bullion ETF | INF000A01009 | `amfi_category`="Other Scheme - Gold ETF"; `debt_percent`="0"; `domestic_equity_percent`="0"; `fund_class`="other"; `listed`=true |
| GOLDFOF | mutual_fund | Gold Fund of Funds | INF000A01010 | `amfi_category`="Other Scheme - FoF Domestic"; `debt_percent`="0"; `domestic_equity_percent`="0"; `fund_class`="other"; `listed`=false |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-04-05 | demat | GOLDETF | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t2 | 2025-06-01 | demat | GOLDETF | SELL | 1000 | 300000.00 | 0.00 | 0.00 | — |
| t3 | 2023-04-05 | mf_folio | GOLDFOF | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t4 | 2025-06-01 | mf_folio | GOLDFOF | SELL | 1000 | 300000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 1000 | 2023-04-05 | t1 | LTCG | 112 | 300000.00 | 100000.00 | 200000.00 | 12.5 | Verified |
| t4 | 1000 | 2023-04-05 | t3 | LTCG | 112 | 300000.00 | 100000.00 | 200000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112 | 400000.00 |
| estimated_tax | 50000.00 |

### Working (Agent A)

1. GOLDETF: bought 1,000 listed units × ₹100.00 = ₹100000.00 on 2023-04-05; sold 1,000 × ₹300.00 = ₹300000.00 on 2025-06-01; gain = ₹300000.00 − ₹100000.00 = ₹200000.00.
2. GOLDFOF: bought 1,000 unlisted units × ₹100.00 = ₹100000.00 on 2023-04-05; sold 1,000 × ₹300.00 = ₹300000.00 on 2025-06-01; gain = ₹300000.00 − ₹100000.00 = ₹200000.00.
3. The transfer is in FY 2025-26, so the new s.50AA definition applies to every transfer in the year, even units acquired in 2023. A specified fund now needs more than 65% in debt and money-market instruments, or 65% or more in units of such a fund. Gold ETFs and gold funds fall outside that test (0% debt and not funds of debt funds).
4. GOLDETF is a listed unit that is not equity-oriented; for a transfer after 23 July 2024 the holding period is 12 months. Held 2023-04-05 to 2025-06-01 = 25 months 27 days, more than 12 months: LTCG s.112 at 12.5% = ₹200000.00 × 12.5% = ₹25000.00.
5. GOLDFOF is an unlisted non-equity fund unit; for a transfer after 23 July 2024 the holding period is 24 months. Held 25 months 27 days, more than 24 months: LTCG s.112 at 12.5% = ₹200000.00 × 12.5% = ₹25000.00.
6. Totals: ltcg_112 = ₹200000.00 + ₹200000.00 = ₹400000.00; estimated tax = ₹25000.00 + ₹25000.00 = ₹50000.00. Under the old definition both would have been specified funds and their ₹400000.00 gains would be slab-rate short-term gains instead.

### Working (Agent B)

1. 0% domestic equity: neither is equity-oriented. Both are sold in FY 2025-26, so the new specified-fund test applies whatever the purchase date: 0% debt is not more than 65%: neither is specified.
2. t2: listed unit that is not equity-oriented, sold from 23 July 2024: 12 months (this period for listed units is Supported, but the units were also held more than the general 24 months, so the result does not depend on it).
3. t2: 1000 of 1000 units sold on 2025-06-01. Sale amount 300000.00 x 1000/1000 = 300000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 300000.00 - 0.00 = 300000.00.
4. t2: cost from t1 = 100000.00 x 1000/1000 = 100000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 100000.00 + 0.00 = 100000.00.
5. t2: held from 2023-04-05 to 2025-06-01; 12 months end on 2024-04-05; 2025-06-01 is after that, so held more than 12 months: long-term.
6. t2: section 112, transfer on or after 23 July 2024: 12.5%.
7. t2: gain = 300000.00 - 100000.00 = 200000.00.
8. t4: unlisted non-equity fund unit, sold from 23 July 2024: 24 months.
9. t4: 1000 of 1000 units sold on 2025-06-01. Sale amount 300000.00 x 1000/1000 = 300000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 300000.00 - 0.00 = 300000.00.
10. t4: cost from t3 = 100000.00 x 1000/1000 = 100000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 100000.00 + 0.00 = 100000.00.
11. t4: held from 2023-04-05 to 2025-06-01; 24 months end on 2025-04-05; 2025-06-01 is after that, so held more than 24 months: long-term.
12. t4: section 112, transfer on or after 23 July 2024: 12.5%.
13. t4: gain = 300000.00 - 100000.00 = 200000.00.
14. Section 112 gain 400000.00 x 12.5% = 50000.00; the 112A exemption does not apply to it.
15. Estimated tax (no surcharge, cess or slab-rate tax) = 50000.00.

<a id="grandfathering-31-january-cutoff"></a>

## 31 January 2018 purchase gets the value; 1 February 2018 does not

`grandfathering-31-january-cutoff` · **Financial year:** 2024-25 · **Rules:** [Grandfathering at 31 January 2018 (s.55(2)(ac) / s.90(7)-(8))](tax-rules.md#grandfathering-31-jan-2018), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| CUTOFF | equity | Cutoff Date Ltd | INE000A01042 | `fmv_31_jan_2018`="1500.00"; `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2018-01-31 | demat | CUTOFF | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2018-02-01 | demat | CUTOFF | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t3 | 2024-08-05 | demat | CUTOFF | SELL | 100 | 200000.00 | 0.00 | 200.00 | — |
| t4 | 2024-08-06 | demat | CUTOFF | SELL | 100 | 200000.00 | 0.00 | 200.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t3 | 100 | 2018-01-31 | t1 | LTCG | 112A | 200000.00 | 150000.00 | 50000.00 | 12.5 | Verified |
| t4 | 100 | 2018-02-01 | t2 | LTCG | 112A | 200000.00 | 100000.00 | 100000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 150000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 3125.00 |

### Working (Agent A)

1. Rule from docs/tax-rules.md (s.55(2)(ac)): only an equity asset acquired before 1 February 2018, that is on or before 31 January 2018, gets the 31-Jan-2018 value. Cost = higher of actual cost and lower of fair market value on 31 January 2018 and sale value.
2. t1 bought 100 CUTOFF shares on 2018-01-31 at ₹1,000.00 = ₹100000.00 (STT ₹100.00 recorded separately and not used); the purchase date is on or before 31 January 2018. 31-Jan-2018 value = ₹1,500.00 × 100 = ₹150000.00. t2 bought 100 shares on 2018-02-01 at ₹1,000.00 = ₹100000.00 (STT ₹100.00 recorded separately and not used); the purchase date is after 31 January 2018, so no 31-Jan-2018 value applies.
3. t3 sold 100 shares on 2024-08-05 for 100 × ₹2,000.00 = ₹200000.00 (STT recorded separately and not used); FIFO takes t1. Cost = higher of actual ₹100000.00 and lower of ₹150000.00 and ₹200000.00 = ₹150000.00; gain = ₹200000.00 − ₹150000.00 = ₹50000.00. Held from 2018-01-31 to 2024-08-05, more than 12 months: LTCG s.112A at 12.5% (transfer on or after 23 July 2024).
4. t4 sold 100 shares on 2024-08-06 for 100 × ₹2,000.00 = ₹200000.00 (STT recorded separately and not used); FIFO takes t2. No 31-Jan-2018 value applies, so cost = actual cost ₹100000.00; gain = ₹200000.00 − ₹100000.00 = ₹100000.00. Held from 2018-02-01 to 2024-08-06, more than 12 months: LTCG s.112A at 12.5%.
5. Total s.112A gain = ₹50000.00 + ₹100000.00 = ₹150000.00. Exemption used = min(₹150000.00, ₹1,25,000.00) = ₹125000.00; exemption left = ₹0.00; taxable gain = ₹150000.00 − ₹125000.00 = ₹25000.00; tax = ₹25000.00 × 12.5% = ₹3125.00.
6. If the cutoff were moved one day earlier (only acquisitions before 31 January 2018), t1 would lose the value: cost ₹100000.00, gain ₹100000.00, total gain ₹200000.00, taxable ₹75000.00, tax ₹9375.00. If moved one day later (acquired on or before 1 February 2018), t2 would also get the value: cost ₹150000.00, gain ₹50000.00, total gain ₹100000.00, tax ₹0.00. Both shifts would change the result, so the example pins the cutoff to 31 January 2018.

### Working (Agent B)

1. t1: 100 of 100 units bought on 2018-01-31. Cost = 100000.00 + purchase charges 0.00 = 100000.00. Purchase STT 100.00 is recorded separately and is not added to cost. The date is before 1 February 2018, so the 31-Jan-2018 value applies.
2. t2: 100 of 100 units bought on 2018-02-01. Cost = 100000.00 + purchase charges 0.00 = 100000.00. Purchase STT 100.00 is recorded separately and is not added to cost. The date is on or after 1 February 2018, so no 31-Jan-2018 value applies.
3. t3: 100 of 100 units sold on 2024-08-05. Sale amount 200000.00 x 100/100 = 200000.00; less selling charges 0.00 x 100/100 = 0.00; net 200000.00 - 0.00 = 200000.00. STT 200.00 is not deducted from the sale amount.
4. t3: lower of 31-Jan-2018 value 100 x 1500.00 = 150000.00 and sale value 200000.00 = 150000.00; higher of actual cost 100000.00 and 150000.00 = 150000.00; cost 150000.00.
5. t3: held from 2018-01-31 to 2024-08-05; 12 months end on 2019-01-31; 2024-08-05 is after that, so held more than 12 months: long-term. Section 112A, transfer on or after 23 July 2024: 12.5%. Gain = 200000.00 - 150000.00 = 50000.00.
6. t4: 100 of 100 units sold on 2024-08-06. Sale amount 200000.00 x 100/100 = 200000.00; less selling charges 0.00 x 100/100 = 0.00; net 200000.00 - 0.00 = 200000.00. STT 200.00 is not deducted from the sale amount.
7. t4: no 31-Jan-2018 value because the purchase date 2018-02-01 is not before 1 February 2018; cost = actual cost 100000.00. Held from 2018-02-01 to 2024-08-06; 12 months end on 2019-02-01; 2024-08-06 is after that, so held more than 12 months: long-term. Section 112A, transfer on or after 23 July 2024: 12.5%. Gain = 200000.00 - 100000.00 = 100000.00.
8. 112A gain 50000.00 + 100000.00 = 150000.00. 112A gain at 12.5%: 150000.00 - exemption 125000.00 = 25000.00; tax 25000.00 x 12.5% = 3125.00.
9. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00. Estimated tax (no surcharge, cess or slab-rate tax) = 3125.00.

<a id="grandfathering-gain"></a>

## 31-Jan-2018 value raises cost and produces a gain

`grandfathering-gain` · **Financial year:** 2023-24 · **Rules:** [Grandfathering at 31 January 2018 (s.55(2)(ac) / s.90(7)-(8))](tax-rules.md#grandfathering-31-jan-2018), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| OLDSHARE | equity | Old Economy Ltd | INE000A01016 | `fmv_31_jan_2018`="1500.00"; `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2017-06-01 | demat | OLDSHARE | BUY | 100 | 100000.00 | 0.00 | 10.00 | — |
| t2 | 2023-12-15 | demat | OLDSHARE | SELL | 100 | 300000.00 | 0.00 | 30.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2017-06-01 | t1 | LTCG | 112A | 300000.00 | 150000.00 | 150000.00 | 10 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 150000.00 |
| exemption_used | 100000.00 |
| exemption_left | 0.00 |
| estimated_tax | 5000.00 |

### Working (Agent A)

1. Bought before 1 February 2018: 100 × ₹1,000.00 = ₹100000.00 actual cost (STT recorded separately and not used). 31-Jan-2018 FMV fact = ₹1,500.00 per share × 100 = ₹150000.00. Sold 100 × ₹3,000.00 = ₹300000.00 on 2023-12-15.
2. Cost = higher of actual cost ₹100000.00 and lower of (31-Jan-2018 value ₹150000.00, sale value ₹300000.00) = higher of ₹100000.00 and ₹150000.00 = ₹150000.00.
3. Gain = ₹300000.00 − ₹150000.00 = ₹150000.00. Held over 12 months: LTCG s.112A at 10% (FY 2023-24).
4. Exemption used = lower of ₹150000.00 and ₹1,00,000.00 = ₹100000.00; taxable gain = ₹150000.00 − ₹100000.00 = ₹50000.00; tax = ₹50000.00 × 10% = ₹5000.00. Using actual cost only would give gain ₹200000.00 and tax ₹10000.00, different from ₹5000.00.

### Working (Agent B)

1. Bought on 2017-06-01, before 1 February 2018: value on 31 January 2018 = 100 x 1500.00 = 150000.00.
2. t2: 100 of 100 units sold on 2023-12-15. Sale amount 300000.00 x 100/100 = 300000.00; less selling charges 0.00 x 100/100 = 0.00; net 300000.00 - 0.00 = 300000.00.
3. t2: lower of value 150000.00 and sale value 300000.00 = 150000.00; higher of actual cost 100000.00 and 150000.00 = 150000.00; cost 150000.00.
4. t2: STT 30.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t2: held from 2017-06-01 to 2023-12-15; 12 months end on 2018-06-01; 2023-12-15 is after that, so held more than 12 months: long-term.
6. t2: section 112A, transfer before 23 July 2024: 10%.
7. t2: gain = 300000.00 - 150000.00 = 150000.00.
8. 112A gain at 10%: 150000.00 - exemption 100000.00 = 50000.00; tax 50000.00 x 10% = 5000.00.
9. Exemption for the year 100000.00: used 100000.00, left 100000.00 - 100000.00 = 0.00.
10. Estimated tax (no surcharge, cess or slab-rate tax) = 5000.00.

<a id="grandfathering-loss"></a>

## 31-Jan-2018 value does not raise cost above a higher actual cost

`grandfathering-loss` · **Financial year:** 2024-25 · **Rules:** [Grandfathering at 31 January 2018 (s.55(2)(ac) / s.90(7)-(8))](tax-rules.md#grandfathering-31-jan-2018), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Setting off capital losses, and the order with the 112A exemption (s.70-74 / s.108-113)](tax-rules.md#loss-set-off), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| OLDSHARE2 | equity | Old High Cost Ltd | INE000A01017 | `fmv_31_jan_2018`="1500.00"; `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2017-06-01 | demat | OLDSHARE2 | BUY | 100 | 200000.00 | 0.00 | 20.00 | — |
| t2 | 2024-08-05 | demat | OLDSHARE2 | SELL | 100 | 120000.00 | 0.00 | 12.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2017-06-01 | t1 | LTCG | 112A | 120000.00 | 200000.00 | -80000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | -80000.00 |
| exemption_used | 0.00 |
| exemption_left | 125000.00 |
| loss_carried_forward | 80000.00 |
| estimated_tax | 0.00 |

### Working (Agent A)

1. Bought before 1 February 2018: 100 × ₹2,000.00 = ₹200000.00 actual cost. 31-Jan-2018 FMV fact = ₹1,500.00 × 100 = ₹150000.00. Sold 100 × ₹1,200.00 = ₹120000.00 on 2024-08-05; STT is recorded separately and not used.
2. Cost = higher of actual cost ₹200000.00 and lower of (₹150000.00, sale ₹120000.00) = higher of ₹200000.00 and ₹120000.00 = ₹200000.00. The higher actual cost wins.
3. Gain = ₹120000.00 − ₹200000.00 = −₹80000.00 (a loss). Held over 12 months: long-term loss under s.112A at 12.5%; sale after 23 July 2024.
4. No positive 112A gain, so exemption used = ₹0.00 and the whole ₹1,25,000 exemption is left. Long-term loss of ₹80000.00 can be set off only against long-term gains; with none this year it is carried forward for up to 8 years. Estimated tax = ₹0.00.
5. Using the 31-Jan-2018 value ₹150000.00 as cost would give a loss of ₹30000.00 instead of ₹80000.00; using the capped sale value ₹120000.00 as cost would give ₹0.00.

### Working (Agent B)

1. Bought on 2017-06-01, before 1 February 2018: value on 31 January 2018 = 100 x 1500.00 = 150000.00.
2. t2: 100 of 100 units sold on 2024-08-05. Sale amount 120000.00 x 100/100 = 120000.00; less selling charges 0.00 x 100/100 = 0.00; net 120000.00 - 0.00 = 120000.00.
3. t2: lower of value 150000.00 and sale value 120000.00 = 120000.00; higher of actual cost 200000.00 and 120000.00 = 200000.00; cost 200000.00.
4. t2: STT 12.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t2: held from 2017-06-01 to 2024-08-05; 12 months end on 2018-06-01; 2024-08-05 is after that, so held more than 12 months: long-term.
6. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
7. t2: gain = 120000.00 - 200000.00 = -80000.00.
8. There is no gain this loss can be set off against, so 80000.00 is carried forward (up to 8 years, only against long-term gains).
9. 112A gain at 12.5%: 0.00 - exemption 0.00 = 0.00; tax 0.00 x 12.5% = 0.00.
10. Exemption for the year 125000.00: used 0.00, left 125000.00 - 0.00 = 125000.00.
11. Estimated tax (no surcharge, cess or slab-rate tax) = 0.00.

<a id="grandfathering-sale-between-cost-and-value"></a>

## Sale price between cost and 31-Jan-2018 value caps the step-up

`grandfathering-sale-between-cost-and-value` · **Financial year:** 2024-25 · **Rules:** [Grandfathering at 31 January 2018 (s.55(2)(ac) / s.90(7)-(8))](tax-rules.md#grandfathering-31-jan-2018), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| OLDMID | equity | Middle Value Ltd | INE000A01018 | `fmv_31_jan_2018`="1800.00"; `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2017-06-01 | demat | OLDMID | BUY | 100 | 100000.00 | 0.00 | 10.00 | — |
| t2 | 2024-08-05 | demat | OLDMID | SELL | 100 | 150000.00 | 0.00 | 15.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2017-06-01 | t1 | LTCG | 112A | 150000.00 | 150000.00 | 0.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 0.00 |
| exemption_used | 0.00 |
| exemption_left | 125000.00 |
| estimated_tax | 0.00 |

### Working (Agent A)

1. Bought before 1 February 2018: 100 × ₹1,000.00 = ₹100000.00 actual cost. 31-Jan-2018 FMV fact = ₹1,800.00 × 100 = ₹180000.00. Sold 100 × ₹1,500.00 = ₹150000.00 on 2024-08-05; STT is recorded separately and not used.
2. Cost = higher of actual ₹100000.00 and lower of (₹180000.00, sale ₹150000.00) = higher of ₹100000.00 and ₹150000.00 = ₹150000.00. The sale price caps the value because it is below the 31-Jan-2018 value.
3. Gain = ₹150000.00 − ₹150000.00 = ₹0.00. Held over 12 months: LTCG s.112A at 12.5% after 23 July 2024; gain is nil so exemption used ₹0.00, exemption left ₹1,25,000.00, tax ₹0.00.
4. Using actual cost only would show a gain of ₹50000.00; ignoring the cap and using the full 31-Jan-2018 value ₹180000.00 as cost would show a loss of ₹30000.00; the cap at sale price gives ₹0.00.

### Working (Agent B)

1. Bought on 2017-06-01, before 1 February 2018: value on 31 January 2018 = 100 x 1800.00 = 180000.00.
2. t2: 100 of 100 units sold on 2024-08-05. Sale amount 150000.00 x 100/100 = 150000.00; less selling charges 0.00 x 100/100 = 0.00; net 150000.00 - 0.00 = 150000.00.
3. t2: lower of value 180000.00 and sale value 150000.00 = 150000.00; higher of actual cost 100000.00 and 150000.00 = 150000.00; cost 150000.00.
4. t2: STT 15.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t2: held from 2017-06-01 to 2024-08-05; 12 months end on 2018-06-01; 2024-08-05 is after that, so held more than 12 months: long-term.
6. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
7. t2: gain = 150000.00 - 150000.00 = 0.00.
8. 112A gain at 12.5%: 0.00 - exemption 0.00 = 0.00; tax 0.00 x 12.5% = 0.00.
9. Exemption for the year 125000.00: used 0.00, left 125000.00 - 0.00 = 125000.00.
10. Estimated tax (no surcharge, cess or slab-rate tax) = 0.00.

<a id="grandfathering-split-after-jan-2018"></a>

## Split after 31 January 2018: no 31-Jan-2018 value, cost spread over split shares

`grandfathering-split-after-jan-2018` · **Financial year:** 2024-25 · **Rules:** [Grandfathering at 31 January 2018 (s.55(2)(ac) / s.90(7)-(8))](tax-rules.md#grandfathering-31-jan-2018), [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| SPLITCO | equity | Split Works Ltd | INE000A01019 | `fmv_31_jan_2018`="1600.00"; `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2017-05-01 | demat | SPLITCO | BUY | 100 | 100000.00 | 0.00 | 10.00 | — |
| t2 | 2024-08-01 | demat | SPLITCO | SELL | 100 | 200000.00 | 0.00 | 20.00 | — |

**Corporate actions:**

| id | instrument | kind | ex date | record date | allotment date | ratio | resulting instrument | cost share % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c1 | SPLITCO | SPLIT | 2020-06-01 | null | null | 2:1 | null | null |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence | held_from |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2017-05-01 | t1 | LTCG | 112A | 200000.00 | 50000.00 | 150000.00 | 12.5 | Unverified | 2020-06-01 |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 150000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 3125.00 |

### Working (Agent A)

1. Bought 2017-05-01 before 1 February 2018: 100 × ₹1,000.00 = ₹100000.00 actual cost (STT recorded separately and not used). FMV fact on 31-Jan-2018 = ₹1,600.00 per then share (100 × ₹1,600.00 = ₹160,000.00), but it is not used here.
2. Split action c1 on 2020-06-01 with ratio 2:1 (two new shares for one old): 100 × 2 = 200 shares after the split. Split cost rule: original total cost ₹100000.00 is spread over 200 shares = ₹500.00 per share.
3. Sale on 2024-08-01 of 100 shares × ₹2,000.00 = ₹200000.00; cost of 100 shares = 100 × ₹500.00 = ₹50000.00; gain = ₹200000.00 − ₹50000.00 = ₹150000.00.
4. The split is after 31 January 2018, so the split shares came into existence after that date and get no 31-Jan-2018 value (Unverified reading, decision 2). Held from 2017-05-01: LTCG s.112A at 12.5% after 23 July 2024.
5. Exemption used = lower of ₹150000.00 and ₹1,25,000.00 = ₹125000.00; taxable gain = ₹150000.00 − ₹125000.00 = ₹25000.00; tax = ₹25000.00 × 12.5% = ₹3125.00.
6. If the old value were wrongly divided by the 2:1 split to ₹800.00 per share, 100 shares would get cost ₹80,000.00, gain ₹120,000.00, and with the ₹1,25,000.00 exemption the tax would wrongly be ₹0.00 instead of ₹3125.00.

### Working (Agent B)

1. c1: split 2:1 on 2020-06-01: 100 x 2 = 200 shares; the cost 100000.00 stays and is spread: 100000.00 / 200 = 500.00 a share.
2. Actual result: 200000.00 - 50000.00 = 150000.00, a gain, so the split shares count as acquired on the split ex-date 2020-06-01 (no allotment date is recorded). That is after 31 January 2018, so the value of 1600.00 is not used (Unverified).
3. t2: 100 of 100 units sold on 2024-08-01. Sale amount 200000.00 x 100/100 = 200000.00; less selling charges 0.00 x 100/100 = 0.00; net 200000.00 - 0.00 = 200000.00.
4. t2: cost 100000.00 x 100/200 = 50000.00.
5. t2: STT 20.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
6. t2: held from 2020-06-01 to 2024-08-01; 12 months end on 2021-06-01; 2024-08-01 is after that, so held more than 12 months: long-term.
7. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
8. t2: gain = 200000.00 - 50000.00 = 150000.00.
9. Counted from the original date 2017-05-01 it would be long-term too.
10. Left: 200 - 100 = 100 shares, cost 100000.00 - 50000.00 = 50000.00.
11. 112A gain at 12.5%: 150000.00 - exemption 125000.00 = 25000.00; tax 25000.00 x 12.5% = 3125.00.
12. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
13. Estimated tax (no surcharge, cess or slab-rate tax) = 3125.00.

<a id="holding-period-12-month-boundary"></a>

## Three sales of listed shares in July 2024

`holding-period-12-month-boundary` · **Financial year:** 2024-25 · **Rules:** [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| demat2 | ABCDE1234F | demat | NSDL | 1202 | — |
| demat3 | ABCDE1234F | demat | CDSL | 1203 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| INFY | equity | Infosys | INE009A01021 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| b1 | 2023-07-17 | demat | INFY | BUY | 100 | 100000.00 | 0.00 | 0.00 | — |
| b2 | 2023-07-17 | demat2 | INFY | BUY | 100 | 100000.00 | 0.00 | 0.00 | — |
| b3 | 2023-07-17 | demat3 | INFY | BUY | 100 | 100000.00 | 0.00 | 0.00 | — |
| s1 | 2024-07-16 | demat | INFY | SELL | 100 | 400000.00 | 0.00 | 0.00 | — |
| s2 | 2024-07-17 | demat2 | INFY | SELL | 100 | 400000.00 | 0.00 | 0.00 | — |
| s3 | 2024-07-18 | demat3 | INFY | SELL | 100 | 400000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| s1 | 100 | 2023-07-17 | b1 | STCG | 111A | 400000.00 | 100000.00 | 300000.00 | 15 | Verified |
| s2 | 100 | 2023-07-17 | b2 | STCG | 111A | 400000.00 | 100000.00 | 300000.00 | 15 | Verified |
| s3 | 100 | 2023-07-17 | b3 | LTCG | 112A | 400000.00 | 100000.00 | 300000.00 | 10 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 300000.00 |
| stcg_111a | 600000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 107500.00 |

### Working (Agent A)

1. FY 2024-25: Income-tax Act, 1961. Trade (contract-note) date is the acquisition and sale date (C704); FIFO is per demat account (s.45(2A); C768) and each account holds only its own single lot, so no cross-account FIFO arises.
2. s1: demat bought b1 on 2023-07-17 for 100 units: cost = 100000.00 + 0.00 purchase charges = 100000.00. Sold s1 on 2024-07-16: sale amount = 400000.00 - 0.00 selling charges = 400000.00; STT 0.00 is not deducted. Gain = 400000.00 - 100000.00 = 300000.00.
3. Holding 2023-07-17 to 2024-07-16: 17 July 2023 to 16 July 2024 is less than 12 months (one day before the 12-month anniversary), so not long-term: STCG under s.111A. Transfer is before 23 July 2024, so the s.111A rate is 15%.
4. s2: demat2 bought b2 on 2023-07-17 for 100 units: cost = 100000.00 + 0.00 = 100000.00. Sold s2 on 2024-07-17: sale amount = 400000.00 - 0.00 = 400000.00; STT 0.00 is not deducted. Gain = 400000.00 - 100000.00 = 300000.00.
5. Holding 2023-07-17 to 2024-07-17: exactly 12 months; an asset is long-term only if held MORE than 12 months, so STCG under s.111A at 15% (before 23 July 2024).
6. s3: demat3 bought b3 on 2023-07-17 for 100 units: cost = 100000.00 + 0.00 = 100000.00. Sold s3 on 2024-07-18: sale amount = 400000.00 - 0.00 = 400000.00; STT 0.00 is not deducted. Gain = 400000.00 - 100000.00 = 300000.00.
7. Holding 2023-07-17 to 2024-07-18: 12 months and 1 day, more than 12 months, so LTCG under s.112A. Transfer is on or after 1 April 2024 and before 23 July 2024, so the s.112A rate is 10% with the FY 2024-25 exemption of 125000.00 (the same aggregate limit applies to transfers before and after 23 July in FY 2024-25).
8. Totals before exemption: stcg_111a = 300000.00 + 300000.00 = 600000.00; ltcg_112a = 300000.00.
9. Exemption used against 112A gain = min(300000.00, 125000.00) = 125000.00; exemption left = 125000.00 - 125000.00 = 0.00.
10. STCG 111A tax = 600000.00 x 15% = 90000.00. 112A taxable gain = 300000.00 - 125000.00 = 175000.00; tax = 175000.00 x 10% = 17500.00.
11. estimated_tax = 90000.00 + 17500.00 = 107500.00 (no surcharge, cess, basic-exemption adjustment or slab-rate tax).

### Working (Agent B)

1. FIFO runs per demat account, so each sale uses the purchase in its own account.
2. A listed share is long-term only if held MORE than 12 months, counted from the purchase trade date to the sale trade date. Twelve months from 17 Jul 2023 end on 17 Jul 2024.
3. s1, 16 Jul 2024: one day less than 12 months, short-term.
4. s2, 17 Jul 2024: exactly 12 months, which is not more than 12 months, so short-term.
5. s3, 18 Jul 2024: 12 months and one day, long-term.
6. Gain on each sale: 400000.00 - 100000.00 = 300000.00.
7. All three sales are before 23 Jul 2024: 15% short-term (s.111A) and 10% long-term (s.112A).
8. No STT is recorded (0.00). The shares are listed and the sale is taken as an exchange sale chargeable to STT, so the listed-equity sections apply. STT would change no gain.
9. Short-term: 300000.00 + 300000.00 = 600000.00; x 15% = 90000.00.
10. Long-term: the exemption for the whole of FY 2024-25 is 1,25,000, also for sales before 23 Jul 2024. 300000.00 - 125000.00 = 175000.00; x 10% = 17500.00. Exemption left: 0.00.
11. Estimated tax: 90000.00 + 17500.00 = 107500.00.
12. Evidence: periods, rates and exemption are Verified. The open point on how much of the exemption goes to 10% or 12.5% gains doesn't matter, because there is no 12.5% gain.

<a id="hybrid-fund-with-70-percent-equity"></a>

## Aggressive hybrid fund sold in June 2025

`hybrid-fund-with-70-percent-equity` · **Financial year:** 2025-26 · **Rules:** [Fund classes: equity-oriented, gold, overseas, hybrid, fund-of-funds](tax-rules.md#equity-oriented-fund)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| folio | ABCDE1234F | mf_folio | Example Mutual Fund | 55501 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| HYB | mutual_fund | Example Aggressive Hybrid Fund | INF000A01011 | `amfi_category`="Hybrid Scheme - Aggressive Hybrid Fund"; `domestic_listed_equity_percent`="70" |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-04-03 | folio | HYB | BUY | 1000 | 200000.00 | 0.00 | 0.00 | — |
| t2 | 2025-06-02 | folio | HYB | REDEMPTION | 1000 | 400000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 1000 | 2023-04-03 | t1 | LTCG | 112A | 400000.00 | 200000.00 | 200000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 200000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 9375.00 |

### Working (Agent A)

1. FY 2025-26: Income-tax Act, 1961, s.112A and s.2(42A).
2. Fund classification: HYB is a mutual fund with AMFI category Hybrid Scheme - Aggressive Hybrid Fund; its facts give 70% of total proceeds in domestic listed equity shares. The statutory test for an equity-oriented fund (s.112A Explanation (a)) needs at least 65%; 70% >= 65%, so HYB is an equity-oriented fund. The SEBI aggressive-hybrid band (65-80% equity) is only a hint and does not replace the tax test.
3. Buy t1 on 2023-04-03: cost = 200000.00 + 0.00 purchase charges = 200000.00 for 1000 units.
4. REDEMPTION t2 on 2025-06-02: sale amount = 400000.00 - 0.00 selling charges = 400000.00; STT 0.00 is not deducted. Gain = 400000.00 - 200000.00 = 200000.00.
5. Holding 2023-04-03 to 2025-06-02: more than 12 months (about 2 years 2 months). A unit of an equity-oriented fund is long-term after 12 months whether listed or not (s.2(42A)).
6. Transfer is on 2025-06-02 (FY 2025-26, after 23 July 2024): the s.112A rate is 12.5% and the annual exemption is 125000.00.
7. Exemption used = min(200000.00, 125000.00) = 125000.00; exemption left = 125000.00 - 125000.00 = 0.00; taxable 112A gain = 200000.00 - 125000.00 = 75000.00.
8. estimated_tax = 75000.00 x 12.5% = 9375.00 (without surcharge, cess, slab-rate tax or basic-exemption adjustment).

### Working (Agent B)

1. The fund has 70% in listed shares of domestic companies. An equity-oriented fund needs at least 65%, so it is equity-oriented (s.112A Explanation (a)(ii)). The percentage decides, not the category name.
2. With 70% in shares it can't have more than 65% in debt, so it is not a specified fund under s.50AA for FY 2025-26, though bought after 1 Apr 2023.
3. Bought 3 Apr 2023, sold 2 Jun 2025: more than 12 months, so long-term.
4. Gain: 400000.00 - 200000.00 = 200000.00.
5. No STT is recorded (0.00); the redemption is taken as chargeable to STT, so s.112A applies. STT would change no gain.
6. Exemption: 200000.00 - 125000.00 = 75000.00. Exemption left: 0.00.
7. Tax: 75000.00 x 12.5% = 9375.00.
8. Evidence: the definition, period, rate and exemption are Verified. Which year's average decides a fund's status is Unverified; the 70% is taken as the fund house's figure that applies to this sale.

<a id="listed-share-before-23-july-2024"></a>

## Listed shares sold on 22 July 2024: one short-term, one long-term

`listed-share-before-23-july-2024` · **Financial year:** 2024-25 · **Rules:** [STCG on listed equity and equity-oriented funds (s.111A / s.196)](tax-rules.md#section-111a-stcg), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| SHORTCO | equity | Short Term Textiles Ltd | INE000A01001 | `listed`=true |
| LONGCO | equity | Long Term Motors Ltd | INE000A01002 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2024-01-10 | demat | SHORTCO | BUY | 100 | 10000.00 | 0.00 | 10.00 | — |
| t2 | 2024-07-22 | demat | SHORTCO | SELL | 100 | 15000.00 | 0.00 | 15.00 | — |
| t3 | 2022-01-10 | demat | LONGCO | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t4 | 2024-07-22 | demat | LONGCO | SELL | 100 | 250000.00 | 0.00 | 250.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2024-01-10 | t1 | STCG | 111A | 15000.00 | 10000.00 | 5000.00 | 15 | Verified |
| t4 | 100 | 2022-01-10 | t3 | LTCG | 112A | 250000.00 | 100000.00 | 150000.00 | 10 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 150000.00 |
| stcg_111a | 5000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 3250.00 |

### Working (Agent A)

1. SHORTCO: 100 × ₹100.00 = ₹10000.00 cost; 100 × ₹150.00 = ₹15000.00 sale; charges ₹0.00; gain = ₹15000.00 − ₹10000.00 = ₹5000.00. STT ₹10.00 on purchase and ₹15.00 on sale is recorded separately and not used (open_questions.md).
2. Holding 2024-01-10 to 2024-07-22 is under 12 months, and the sale is before 23 July 2024: STCG under s.111A at 15%. Tax = ₹5000.00 × 15% = ₹750.00.
3. LONGCO: 100 × ₹1,000.00 = ₹100000.00 cost; 100 × ₹2,500.00 = ₹250000.00 sale; charges ₹0.00; gain = ₹250000.00 − ₹100000.00 = ₹150000.00. STT ₹100.00 on purchase and ₹250.00 on sale is recorded separately and not used.
4. Holding 2022-01-10 to 2024-07-22 is more than 12 months: LTCG under s.112A. Sale is before 23 July 2024, so the rate is 10% and the FY 2024-25 exemption is ₹1,25,000 for the whole year.
5. Exemption used = lower of gain ₹150000.00 and ₹1,25,000.00 = ₹125000.00. Taxable LTCG = ₹150000.00 − ₹125000.00 = ₹25000.00. LTCG tax = ₹25000.00 × 10% = ₹2500.00.
6. Total estimated tax = ₹750.00 + ₹2500.00 = ₹3250.00. Using the post-23-July 2024 rates (20% and 12.5%) would change both figures; a ₹1,00,000 exemption would give ₹5000.00 on LONGCO instead of ₹2500.00.

### Working (Agent B)

1. t2: 100 of 100 units sold on 2024-07-22. Sale amount 15000.00 x 100/100 = 15000.00; less selling charges 0.00 x 100/100 = 0.00; net 15000.00 - 0.00 = 15000.00.
2. t2: cost from t1 = 10000.00 x 100/100 = 10000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 10000.00 + 0.00 = 10000.00.
3. t2: STT 15.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
4. t2: held from 2024-01-10 to 2024-07-22; 12 months end on 2025-01-10; 2024-07-22 is not after that, so held not more than 12 months: short-term.
5. t2: section 111A, transfer before 23 July 2024: 15%.
6. t2: gain = 15000.00 - 10000.00 = 5000.00.
7. t4: 100 of 100 units sold on 2024-07-22. Sale amount 250000.00 x 100/100 = 250000.00; less selling charges 0.00 x 100/100 = 0.00; net 250000.00 - 0.00 = 250000.00.
8. t4: cost from t3 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
9. t4: STT 250.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
10. t4: held from 2022-01-10 to 2024-07-22; 12 months end on 2023-01-10; 2024-07-22 is after that, so held more than 12 months: long-term.
11. t4: section 112A, transfer before 23 July 2024: 10%.
12. t4: gain = 250000.00 - 100000.00 = 150000.00.
13. 112A gain at 10%: 150000.00 - exemption 125000.00 = 25000.00; tax 25000.00 x 10% = 2500.00.
14. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
15. Section 111A gain 5000.00 x 15% = 750.00; the 112A exemption does not apply to it.
16. Estimated tax (no surcharge, cess or slab-rate tax) = 3250.00.

<a id="listed-share-on-23-july-2024"></a>

## Listed shares sold on 23 July 2024: one short-term, one long-term

`listed-share-on-23-july-2024` · **Financial year:** 2024-25 · **Rules:** [STCG on listed equity and equity-oriented funds (s.111A / s.196)](tax-rules.md#section-111a-stcg), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| SHORTCO2 | equity | Short Term Pharma Ltd | INE000A01003 | `listed`=true |
| LONGCO2 | equity | Long Term Energy Ltd | INE000A01004 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2024-02-01 | demat | SHORTCO2 | BUY | 100 | 10000.00 | 0.00 | 10.00 | — |
| t2 | 2024-07-23 | demat | SHORTCO2 | SELL | 100 | 20000.00 | 0.00 | 20.00 | — |
| t3 | 2022-02-01 | demat | LONGCO2 | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t4 | 2024-07-23 | demat | LONGCO2 | SELL | 100 | 250000.00 | 0.00 | 250.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2024-02-01 | t1 | STCG | 111A | 20000.00 | 10000.00 | 10000.00 | 20 | Verified |
| t4 | 100 | 2022-02-01 | t3 | LTCG | 112A | 250000.00 | 100000.00 | 150000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 150000.00 |
| stcg_111a | 10000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 5125.00 |

### Working (Agent A)

1. SHORTCO2: 100 × ₹100.00 = ₹10000.00 cost; 100 × ₹200.00 = ₹20000.00 sale; gain = ₹20000.00 − ₹10000.00 = ₹10000.00. STT is recorded separately and not used.
2. Sale is exactly on 23 July 2024, so the rate is 20% (not 15%). Holding is under 12 months, so STCG under s.111A: ₹10000.00 × 20% = ₹2000.00.
3. LONGCO2: 100 × ₹1,000.00 = ₹100000.00 cost; 100 × ₹2,500.00 = ₹250000.00 sale; gain = ₹250000.00 − ₹100000.00 = ₹150000.00. Holding is over 12 months: LTCG under s.112A.
4. Sale is on 23 July 2024, so the LTCG rate is 12.5% (not 10%). FY 2024-25 exemption is ₹1,25,000 for the whole year.
5. Exemption used = lower of ₹150000.00 and ₹1,25,000.00 = ₹125000.00. Taxable LTCG = ₹150000.00 − ₹125000.00 = ₹25000.00. Tax = ₹25000.00 × 12.5% = ₹3125.00.
6. Total estimated tax = ₹2000.00 + ₹3125.00 = ₹5125.00. The 22 July 2024 rates (15% and 10%) would give ₹6500.00, different from ₹5125.00.

### Working (Agent B)

1. t2: 100 of 100 units sold on 2024-07-23. Sale amount 20000.00 x 100/100 = 20000.00; less selling charges 0.00 x 100/100 = 0.00; net 20000.00 - 0.00 = 20000.00.
2. t2: cost from t1 = 10000.00 x 100/100 = 10000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 10000.00 + 0.00 = 10000.00.
3. t2: STT 20.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
4. t2: held from 2024-02-01 to 2024-07-23; 12 months end on 2025-02-01; 2024-07-23 is not after that, so held not more than 12 months: short-term.
5. t2: section 111A, transfer on or after 23 July 2024: 20%.
6. t2: gain = 20000.00 - 10000.00 = 10000.00.
7. t4: 100 of 100 units sold on 2024-07-23. Sale amount 250000.00 x 100/100 = 250000.00; less selling charges 0.00 x 100/100 = 0.00; net 250000.00 - 0.00 = 250000.00.
8. t4: cost from t3 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
9. t4: STT 250.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
10. t4: held from 2022-02-01 to 2024-07-23; 12 months end on 2023-02-01; 2024-07-23 is after that, so held more than 12 months: long-term.
11. t4: section 112A, transfer on or after 23 July 2024: 12.5%.
12. t4: gain = 250000.00 - 100000.00 = 150000.00.
13. 112A gain at 12.5%: 150000.00 - exemption 125000.00 = 25000.00; tax 25000.00 x 12.5% = 3125.00.
14. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
15. Section 111A gain 10000.00 x 20% = 2000.00; the 112A exemption does not apply to it.
16. Estimated tax (no surcharge, cess or slab-rate tax) = 5125.00.

<a id="merger-cost-and-holding"></a>

## Share merger into an Indian company carries old cost and old holding period

`merger-cost-and-holding` · **Financial year:** 2024-25 · **Rules:** [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| OLDCO | equity | Old Co Ltd | INE000A01024 | `listed`=true |
| NEWCO2 | equity | Merged Co Ltd | INE000A01025 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2022-01-10 | demat | OLDCO | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2024-08-01 | demat | NEWCO2 | SELL | 100 | 300000.00 | 0.00 | 300.00 | — |

**Corporate actions:**

| id | instrument | kind | ex date | record date | allotment date | ratio | resulting instrument | cost share % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c1 | OLDCO | MERGER | 2024-02-01 | null | null | 1:1 | NEWCO2 | null |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2022-01-10 | t1 | LTCG | 112A | 300000.00 | 100000.00 | 200000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 200000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 9375.00 |

### Working (Agent A)

1. Bought 100 OLDCO shares on 2022-01-10 at ₹1,000.00 = ₹100000.00 (STT recorded separately and not used). Merger c1: ex-date 2024-02-01, ratio 1:1 (new:old) into Indian company NEWCO2, paid in shares, so 100 OLDCO become 100 NEWCO2 shares.
2. Merger rule (s.47(vii), s.49(2)): cost of old shares ₹100000.00 is carried to NEWCO2 shares (no new cost); holding period includes the time OLDCO was held, so acquisition date remains 2022-01-10.
3. Sold 100 NEWCO2 shares on 2024-08-01 at ₹3,000.00 = ₹300000.00; gain = ₹300000.00 − ₹100000.00 = ₹200000.00. Held from 2022-01-10 (more than 12 months): LTCG s.112A at 12.5% after 23 July 2024.
4. Exemption used = lower of ₹200000.00 and ₹1,25,000.00 = ₹125000.00; taxable gain = ₹200000.00 − ₹125000.00 = ₹75000.00; tax = ₹75000.00 × 12.5% = ₹9375.00.
5. If holding period restarted at the merger date 2024-02-01, the shares would be short-term (under 12 months) and s.111A at 20% would tax ₹200000.00 × 20% = ₹40000.00 instead of ₹9375.00.

### Working (Agent B)

1. c1: merger 1:1 into NEWCO2, paid in its shares: 100 x 1/1 = 100 NEWCO2 shares, cost of the old shares 100000.00 carried over, holding period from 2022-01-10.
2. t2: 100 of 100 units sold on 2024-08-01. Sale amount 300000.00 x 100/100 = 300000.00; less selling charges 0.00 x 100/100 = 0.00; net 300000.00 - 0.00 = 300000.00.
3. t2: cost carried over from OLDCO 100000.00 + charges 0.00 = 100000.00.
4. t2: STT 300.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t2: held from 2022-01-10 to 2024-08-01; 12 months end on 2023-01-10; 2024-08-01 is after that, so held more than 12 months: long-term.
6. t2: section 112A, transfer on or after 23 July 2024: 12.5%.
7. t2: gain = 300000.00 - 100000.00 = 200000.00.
8. 112A gain at 12.5%: 200000.00 - exemption 125000.00 = 75000.00; tax 75000.00 x 12.5% = 9375.00.
9. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
10. Estimated tax (no surcharge, cess or slab-rate tax) = 9375.00.

<a id="overseas-fund-old-specified-definition"></a>

## Overseas ETF sold in FY 2024-25 is a specified fund under the old test

`overseas-fund-old-specified-definition` · **Financial year:** 2024-25 · **Rules:** [Specified mutual funds, MLDs and unlisted bonds (s.50AA / s.76)](tax-rules.md#section-50aa-specified-mutual-fund), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [Fund classes: equity-oriented, gold, overseas, hybrid, fund-of-funds](tax-rules.md#equity-oriented-fund)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| OSETF | etf | Global Overseas Equity ETF | INF000A01008 | `amfi_category`="Other Scheme - FoF Overseas"; `domestic_equity_percent`="0"; `fund_class`="specified_mf"; `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-06-01 | demat | OSETF | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t2 | 2024-08-01 | demat | OSETF | SELL | 1000 | 300000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 1000 | 2023-06-01 | t1 | STCG | SLAB | 300000.00 | 100000.00 | 200000.00 | null | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| slab_gains | 200000.00 |
| estimated_tax | 0.00 |

### Working (Agent A)

1. Bought 1,000 listed ETF units × ₹100.00 = ₹100000.00 on 2023-06-01; sold 1,000 × ₹300.00 = ₹300000.00 on 2024-08-01; gain = ₹300000.00 − ₹100000.00 = ₹200000.00.
2. This is an overseas equity fund (not equity-oriented: it invests no more than 35% in domestic equity shares, in fact 0%). The sale is in FY 2024-25, so the old s.50AA definition applies: a fund with not more than 35% of total proceeds in domestic equity shares is a Specified Mutual Fund. Units were acquired on/after 1 April 2023.
3. Therefore the gain is deemed short-term whatever the holding period and taxed at slab rates (section SLAB; no rate known, not in estimated_tax).
4. Without s.50AA, a listed non-equity ETF unit held from 2023-06-01 to 2024-08-01 (14 months, more than 12 months for a transfer after 23 July 2024) would be LTCG s.112 at 12.5% = ₹200000.00 × 12.5% = ₹25000.00, not slab income.

### Working (Agent B)

1. Sold in FY 2024-25, so the old specified-fund test applies: 0% domestic equity is not more than 35%: specified. Bought on 2023-06-01, after 1 April 2023: always short-term at slab rates, although listed and held more than 12 months.
2. t2: 1000 of 1000 units sold on 2024-08-01. Sale amount 300000.00 x 1000/1000 = 300000.00; less selling charges 0.00 x 1000/1000 = 0.00; net 300000.00 - 0.00 = 300000.00.
3. t2: cost from t1 = 100000.00 x 1000/1000 = 100000.00, plus purchase charges 0.00 x 1000/1000 = 0.00; cost 100000.00 + 0.00 = 100000.00.
4. t2: gain = 300000.00 - 100000.00 = 200000.00.
5. Slab-rate tax is not part of estimated_tax.
6. Estimated tax (no surcharge, cess or slab-rate tax) = 0.00.

<a id="own-demat-transfer-cost-and-date"></a>

## Move between own demat accounts keeps original cost and holding date

`own-demat-transfer-cost-and-date` · **Financial year:** 2024-25 · **Rules:** [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| demat_b | ABCDE1234F | demat | NSDL | 1202 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| MOVECO | equity | Move Between Accounts Ltd | INE000A01026 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2021-01-10 | demat | MOVECO | BUY | 100 | 100000.00 | 0.00 | 100.00 | — |
| t2 | 2024-03-01 | demat | MOVECO | TRANSFER_OUT | 100 | 0.00 | 0.00 | 0.00 | — |
| t3 | 2024-03-02 | demat_b | MOVECO | TRANSFER_IN | 100 | 0.00 | 0.00 | 0.00 | — |
| t4 | 2024-08-01 | demat_b | MOVECO | SELL | 100 | 250000.00 | 0.00 | 250.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t4 | 100 | 2021-01-10 | t1 | LTCG | 112A | 250000.00 | 100000.00 | 150000.00 | 12.5 | Unverified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 150000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 3125.00 |

### Working (Agent A)

1. Bought 100 MOVECO shares in demat account CDSL 1201 on 2021-01-10 at ₹1,000.00 = ₹100000.00 (STT recorded separately and not used).
2. Transferred 100 shares out of demat 1201 on 2024-03-01 and into own demat 1202 (NSDL) on 2024-03-02: same PAN (ABCDE1234F), different accounts, equal 100 units, incoming date 1 day after outgoing (within 3 days), no corporate action between, so the move is a matched own-account transfer.
3. Rule: a move between one's own demat accounts leaves cost unchanged and holding period unchanged (s.45(2A) FIFO; Unverified). The receiving account's FIFO queue date is the credit date 2024-03-02, but acquisition date and cost remain 2021-01-10 and ₹100000.00.
4. Sold 100 shares from demat 1202 on 2024-08-01 at ₹2,500.00 = ₹250000.00; gain = ₹250000.00 − ₹100000.00 = ₹150000.00. Held from 2021-01-10 to 2024-08-01, more than 12 months: LTCG s.112A at 12.5% after 23 July 2024.
5. Exemption used = lower of ₹150000.00 and ₹1,25,000.00 = ₹125000.00; taxable gain = ₹150000.00 − ₹125000.00 = ₹25000.00; tax = ₹25000.00 × 12.5% = ₹3125.00.
6. If the move wrongly restarted the holding period at credit date 2024-03-02, the holding would be under 12 months and STCG s.111A at 20% would tax ₹150000.00 × 20% = ₹30000.00 instead of ₹3125.00. Marked Unverified per rules.md.

### Working (Agent B)

1. t2 and t3: 100 units out of demat on 2024-03-01 and into demat_b on 2024-03-02, same person: not a sale; cost 100000.00 and date 2021-01-10 stay (Unverified: no official text).
2. t4: 100 of 100 units sold on 2024-08-01. Sale amount 250000.00 x 100/100 = 250000.00; less selling charges 0.00 x 100/100 = 0.00; net 250000.00 - 0.00 = 250000.00.
3. t4: cost from t1 = 100000.00 x 100/100 = 100000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 100000.00 + 0.00 = 100000.00.
4. t4: STT 250.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t4: held from 2021-01-10 to 2024-08-01; 12 months end on 2022-01-10; 2024-08-01 is after that, so held more than 12 months: long-term.
6. t4: section 112A, transfer on or after 23 July 2024: 12.5%.
7. t4: gain = 250000.00 - 100000.00 = 150000.00.
8. 112A gain at 12.5%: 150000.00 - exemption 125000.00 = 25000.00; tax 25000.00 x 12.5% = 3125.00.
9. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
10. Estimated tax (no surcharge, cess or slab-rate tax) = 3125.00.

<a id="same-day-buy-sell-beside-old-holding"></a>

## Same-day buy and sell matched as speculative beside long-held shares

`same-day-buy-sell-beside-old-holding` · **Financial year:** 2024-25 · **Rules:** [Intraday trades (s.43(5), s.73 / s.66(31), s.113)](tax-rules.md#intraday-speculative), [Cost and dates after bonus, rights, split, merger, demerger, gift and moves between own accounts](tax-rules.md#corporate-actions-and-transfers), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| SAMEOLD | equity | Same Day Ltd | INE000A01027 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2020-01-15 | demat | SAMEOLD | BUY | 100 | 50000.00 | 0.00 | 50.00 | — |
| t2 | 2024-08-01 | demat | SAMEOLD | BUY | 20 | 20000.00 | 0.00 | 20.00 | — |
| t3 | 2024-08-01 | demat | SAMEOLD | SELL | 20 | 24000.00 | 0.00 | 24.00 | — |
| t4 | 2024-08-02 | demat | SAMEOLD | SELL | 100 | 200000.00 | 0.00 | 200.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t3 | 20 | 2024-08-01 | t2 | SPECULATIVE | null | 24000.00 | 20000.00 | 4000.00 | null | Unverified |
| t4 | 100 | 2020-01-15 | t1 | LTCG | 112A | 200000.00 | 50000.00 | 150000.00 | 12.5 | Unverified |

**Totals:**

| Total | Value |
| --- | --- |
| speculative | 4000.00 |
| ltcg_112a | 150000.00 |
| exemption_used | 125000.00 |
| exemption_left | 0.00 |
| estimated_tax | 3125.00 |

### Working (Agent A)

1. Bought 100 SAMEOLD shares on 2020-01-15 at ₹500.00 = ₹50000.00 (STT recorded separately and not used). On 2024-08-01 bought 20 shares at ₹1,000.00 = ₹20000.00 and sold 20 shares at ₹1,200.00 = ₹24000.00 in the same account.
2. Same-day matching rule (Unverified): same-day buy and sell of the same share in the same account (20 units bought t2, 20 units sold t3) are matched first as a speculative transaction. Speculative profit = ₹24000.00 − ₹20000.00 = ₹4000.00, taxed at slab rates as business income (not in estimated_tax); only the net delivered quantity is matched FIFO against older lots.
3. Next day 2024-08-02: sold 100 shares at ₹2,000.00 = ₹200000.00. Because the same-day 20 shares were matched together, the old 2020 lot of 100 shares is still intact and sold here: cost ₹50000.00, gain = ₹200000.00 − ₹50000.00 = ₹150000.00. Held from 2020-01-15, more than 12 months: LTCG s.112A at 12.5%.
4. Exemption used = lower of ₹150000.00 and ₹1,25,000.00 = ₹125000.00; taxable gain = ₹150000.00 − ₹125000.00 = ₹25000.00; estimated tax = ₹25000.00 × 12.5% = ₹3125.00.
5. Totals: speculative ₹4000.00; ltcg_112a ₹150000.00; exemption used ₹125000.00; estimated tax ₹3125.00. If same-day matching were ignored and FIFO applied to the 2020 lot, the same-day sale would take 20 old shares at cost ₹10000.00, gain ₹14000.00, and the next day's sale would mix 80 old and 20 new shares, changing both the speculative and LTCG figures.

### Working (Agent B)

1. On 2024-08-01, 20 bought and 20 sold in the same account: matched with each other first, speculation business income, not a capital gain (Unverified matching). Net delivered 20 - 20 = 0, so the old 100 shares are untouched.
2. t3: 20 of 20 units sold on 2024-08-01. Sale amount 24000.00 x 20/20 = 24000.00; less selling charges 0.00 x 20/20 = 0.00; net 24000.00 - 0.00 = 24000.00.
3. t3: cost from t2 = 20000.00 x 20/20 = 20000.00, plus purchase charges 0.00 x 20/20 = 0.00; cost 20000.00 + 0.00 = 20000.00.
4. t3: STT 24.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
5. t3: gain = 24000.00 - 20000.00 = 4000.00.
6. t4: 100 of 100 units sold on 2024-08-02. Sale amount 200000.00 x 100/100 = 200000.00; less selling charges 0.00 x 100/100 = 0.00; net 200000.00 - 0.00 = 200000.00.
7. t4: cost from t1 = 50000.00 x 100/100 = 50000.00, plus purchase charges 0.00 x 100/100 = 0.00; cost 50000.00 + 0.00 = 50000.00.
8. t4: STT 200.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
9. t4: held from 2020-01-15 to 2024-08-02; 12 months end on 2021-01-15; 2024-08-02 is after that, so held more than 12 months: long-term.
10. t4: section 112A, transfer on or after 23 July 2024: 12.5%.
11. t4: gain = 200000.00 - 50000.00 = 150000.00.
12. t4 is marked Unverified too, because its lots depend on the same-day matching.
13. 112A gain at 12.5%: 150000.00 - exemption 125000.00 = 25000.00; tax 25000.00 x 12.5% = 3125.00.
14. Exemption for the year 125000.00: used 125000.00, left 125000.00 - 125000.00 = 0.00.
15. Slab-rate tax is not part of estimated_tax.
16. Estimated tax (no surcharge, cess or slab-rate tax) = 3125.00.

<a id="sgb-maturity-and-early-redemption-2026"></a>

## Three Sovereign Gold Bond redemptions in tax year 2026-27

`sgb-maturity-and-early-redemption-2026` · **Financial year:** 2026-27 · **Rules:** [Sovereign Gold Bond redemption (s.47(viic) / s.70(1)(x))](tax-rules.md#sgb-redemption-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| certificate | ABCDE1234F | other | RBI certificate | C-1 | `form_of_holding`="certificate, not in demat" |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| SGB1 | gold_bond | Sovereign Gold Bond 2018-19 Series A | IN0000SGB001 | `sgb_issue_date`="2018-10-01"; `sgb_maturity_date`="2026-10-01"; `sgb_series`="2018-19" |
| SGB2 | gold_bond | Sovereign Gold Bond 2018-19 Series B | IN0000SGB002 | `sgb_issue_date`="2018-11-01"; `sgb_maturity_date`="2026-11-01"; `sgb_series`="2018-19" |
| SGB3 | gold_bond | Sovereign Gold Bond 2018-19 Series C | IN0000SGB003 | `sgb_issue_date`="2018-12-03"; `sgb_maturity_date`="2026-12-03"; `sgb_series`="2018-19" |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2018-10-01 | demat | SGB1 | SGB_ISSUE | 10 | 50000.00 | 0.00 | 0.00 | — |
| t2 | 2026-10-01 | demat | SGB1 | SGB_MATURITY | 10 | 65000.00 | 0.00 | 0.00 | — |
| t3 | 2018-11-01 | certificate | SGB2 | SGB_ISSUE | 10 | 50000.00 | 0.00 | 0.00 | — |
| t4 | 2026-04-01 | certificate | SGB2 | SGB_PREMATURE | 10 | 68000.00 | 0.00 | 0.00 | — |
| t5 | 2023-06-01 | demat | SGB3 | BUY | 10 | 55000.00 | 0.00 | 0.00 | `bought_on_exchange`=true |
| t6 | 2026-06-03 | demat | SGB3 | SGB_PREMATURE | 10 | 71000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 10 | 2018-10-01 | t1 | EXEMPT | EXEMPT | 65000.00 | 50000.00 | 15000.00 | 0 | Verified |
| t4 | 10 | 2018-11-01 | t3 | STCG | SLAB | 68000.00 | 50000.00 | 18000.00 | null | Unverified |
| t6 | 10 | 2023-06-01 | t5 | LTCG | 112 | 71000.00 | 55000.00 | 16000.00 | 12.5 | Unverified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112 | 16000.00 |
| slab_gains | 18000.00 |
| estimated_tax | 2000.00 |

### Working (Agent A)

1. Tax year 2026-27: the Income-tax Act, 2025 applies; s.70(1)(x) as substituted by Finance Act, 2026 s.43 (with effect from 1 April 2026) exempts redemption of a Sovereign Gold Bond only if an individual held it from the date of original issue till maturity. The 1961 Act section names are written in `section`, and the 2025 Act section is named here.
2. SGB1 t1 SGB_ISSUE on 2018-10-01: original subscriber, issue date is 2018-10-01 (same date), cost = 50000.00 + 0.00 purchase charges = 50000.00 for 10 units.
3. SGB1 t2 SGB_MATURITY on 2026-10-01: redemption on the maturity date 2026-10-01; held from original issue 2018-10-01 till maturity 2026-10-01. Exempt under 2025 Act s.70(1)(x) as substituted by FA26 s.43. Sale amount = 65000.00 - 0.00 = 65000.00; STT 0.00 is not deducted. Gain shown = 65000.00 - 50000.00 = 15000.00; term EXEMPT, section EXEMPT, rate 0%, no tax.
4. SGB2 t3 SGB_ISSUE on 2018-11-01: original subscriber, issue date 2018-11-01, cost = 50000.00 + 0.00 = 50000.00; account is an RBI certificate not in demat (facts form_of_holding).
5. SGB2 t4 SGB_PREMATURE on 2026-04-01: early redemption before maturity 2026-11-01, in tax year 2026-27. Under 2025 Act s.70(1)(x) as substituted, early redemption is taxable even for the original subscriber. Sale amount = 68000.00 - 0.00 = 68000.00; gain = 68000.00 - 50000.00 = 18000.00.
6. Because SGB2 is held only as an RBI certificate (not in demat), it is treated as not listed (Unverified, holding periods); a taxable redemption on or after 23 July 2024 falls under the unlisted bond limb of s.50AA / 2025 Act s.76(2)(b): always short-term, taxed at slab rates. Term STCG, section SLAB, rate_percent null; slab-rate tax is not in estimated_tax. Evidence Unverified.
7. SGB3 t5 BUY on 2023-06-01: bought on the exchange (facts bought_on_exchange true), cost = 55000.00 + 0.00 = 55000.00 for 10 units; held in demat (listed security).
8. SGB3 t6 SGB_PREMATURE on 2026-06-03: early redemption before maturity 2026-12-03 and not the original subscriber, so taxable in tax year 2026-27 under 2025 Act s.70(1)(x) as substituted. Sale amount = 71000.00 - 0.00 = 71000.00; gain = 71000.00 - 55000.00 = 16000.00.
9. Held in demat from 2023-06-01 to 2026-06-03 (over 3 years, more than 12 months), so LTCG. Section 112 in `section` (1961 name); 2025 Act s.197 taxes it at 12.5% without indexation. Every taxable SGB row carries the listed/not-listed 'not verified' note, so evidence is Unverified.
10. Totals: ltcg_112 = 16000.00; slab_gains = 18000.00; the exempt gain on t2 (15000.00) is not a taxable total.
11. estimated_tax = 16000.00 x 12.5% = 2000.00 (the slab-rate gain on t4 of 18000.00 is left out of estimated_tax; no surcharge, cess or basic-exemption adjustment).

### Working (Agent B)

1. All three redemptions are on or after 1 Apr 2026, so the 2025 Act applies. Under s.70(1)(x) as replaced by the Finance Act, 2026, a redemption is exempt only if the individual held the bond from original issue till maturity. It covers later series too.
2. SGB1 (t2): subscribed on the issue date 1 Oct 2018 and redeemed on the maturity date 1 Oct 2026, so exempt. 65000.00 - 50000.00 = 15000.00, which is not taxed and is in no total.
3. SGB2 (t4): the original subscriber redeemed on 1 Apr 2026, before maturity on 1 Nov 2026, so taxable. 68000.00 - 50000.00 = 18000.00.
4. SGB2 is held only as an RBI certificate, so it is treated as not listed. A taxable redemption of an unlisted bond from 23 Jul 2024 is always short-term at slab rates (s.76(2)(b); 1961: s.50AA), though it was held more than 7 years. Rate null: the slab isn't known.
5. SGB3 (t6): bought on the exchange on 1 Jun 2023 and redeemed on 3 Jun 2026, before maturity on 3 Dec 2026, so taxable for both reasons. 71000.00 - 55000.00 = 16000.00.
6. SGB3 is held in demat, so it is treated as listed and needs more than 12 months; 1 Jun 2023 to 3 Jun 2026 is more: long-term at 12.5% without indexation, s.197 (1961: s.112).
7. Tax: 16000.00 x 12.5% = 2000.00. The slab gain of 18000.00 is not in the estimate. The 1,25,000 exemption is only for s.198 gains.
8. Evidence: the exemption and its limits are Verified. Whether a certificate or a demat bond counts as listed is marked not verified, so t4 and t6 are Unverified.

<a id="sgb-sale-on-exchange"></a>

## SGB sold on the exchange: always taxable, LTCG at 12.5%

`sgb-sale-on-exchange` · **Financial year:** 2024-25 · **Rules:** [Sovereign Gold Bond redemption (s.47(viic) / s.70(1)(x))](tax-rules.md#sgb-redemption-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [LTCG on other assets and indexation (s.112, s.48 / s.197, s.72)](tax-rules.md#section-112-ltcg)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| SGB2020 | gold_bond | Sovereign Gold Bond 2020-21 Series VI | IN0000SGB003 | `listed`=true; `sgb_issue_date`="2020-09-01"; `sgb_maturity_date`="2028-09-01"; `sgb_series`="2020-21" |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-06-01 | demat | SGB2020 | BUY | 10 | 58000.00 | 0.00 | 0.00 | — |
| t2 | 2024-08-01 | demat | SGB2020 | SELL | 10 | 65000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 10 | 2023-06-01 | t1 | LTCG | 112 | 65000.00 | 58000.00 | 7000.00 | 12.5 | Unverified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112 | 7000.00 |
| estimated_tax | 875.00 |

### Working (Agent A)

1. Bought on the exchange 2023-06-01: 10 units × ₹5,800.00 = ₹58000.00; sold on the exchange 2024-08-01: 10 × ₹6,500.00 = ₹65000.00; gain = ₹65000.00 − ₹58000.00 = ₹7000.00.
2. A sale on the exchange is a transfer and is always taxable; the redemption exemption in s.47(viic) / s.70(1)(x) does not apply. The bond is held in demat (listed), so the holding period is 12 months. Held 2023-06-01 to 2024-08-01 = 14 months, more than 12 months.
3. Sale on/after 23 July 2024: LTCG under s.112 at 12.5% without indexation. Tax = ₹7000.00 × 12.5% = ₹875.00. Marked Unverified because every taxable SGB row carries the listed/not-listed not-verified note in rules.md.

### Working (Agent B)

1. A sale on the exchange is a transfer and always taxable. The bond is listed and held in demat: 12 months (marked Unverified); no indexation from 23 July 2024.
2. t2: 10 of 10 units sold on 2024-08-01. Sale amount 65000.00 x 10/10 = 65000.00; less selling charges 0.00 x 10/10 = 0.00; net 65000.00 - 0.00 = 65000.00.
3. t2: cost from t1 = 58000.00 x 10/10 = 58000.00, plus purchase charges 0.00 x 10/10 = 0.00; cost 58000.00 + 0.00 = 58000.00.
4. t2: held from 2023-06-01 to 2024-08-01; 12 months end on 2024-06-01; 2024-08-01 is after that, so held more than 12 months: long-term.
5. t2: section 112, transfer on or after 23 July 2024: 12.5%.
6. t2: gain = 65000.00 - 58000.00 = 7000.00.
7. Section 112 gain 7000.00 x 12.5% = 875.00; the 112A exemption does not apply to it.
8. Estimated tax (no surcharge, cess or slab-rate tax) = 875.00.

<a id="short-term-loss-beside-two-long-term-gains"></a>

## A short-term loss beside long-term gains in shares and a debt fund

`short-term-loss-beside-two-long-term-gains` · **Financial year:** 2025-26 · **Rules:** [Setting off capital losses, and the order with the 112A exemption (s.70-74 / s.108-113)](tax-rules.md#loss-set-off), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |
| folio | ABCDE1234F | mf_folio | Example Mutual Fund | 55501 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| INFY | equity | Infosys | INE009A01021 | `listed`=true |
| TCS | equity | TCS | INE467B01029 | `listed`=true |
| DEBT | mutual_fund | Example Corporate Bond Fund | INF000A01045 | `amfi_category`="Debt Scheme - Corporate Bond Fund" |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-01-10 | demat | INFY | BUY | 100 | 100000.00 | 0.00 | 0.00 | — |
| t2 | 2025-08-04 | demat | INFY | SELL | 100 | 280000.00 | 0.00 | 0.00 | — |
| t3 | 2025-05-05 | demat | TCS | BUY | 100 | 300000.00 | 0.00 | 0.00 | — |
| t4 | 2025-08-04 | demat | TCS | SELL | 100 | 240000.00 | 0.00 | 0.00 | — |
| t5 | 2022-06-01 | folio | DEBT | BUY | 1000 | 100000.00 | 0.00 | 0.00 | — |
| t6 | 2025-08-04 | folio | DEBT | REDEMPTION | 1000 | 190000.00 | 0.00 | 0.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 100 | 2023-01-10 | t1 | LTCG | 112A | 280000.00 | 100000.00 | 180000.00 | 12.5 | Verified |
| t4 | 100 | 2025-05-05 | t3 | STCG | 111A | 240000.00 | 300000.00 | -60000.00 | 20 | Verified |
| t6 | 1000 | 2022-06-01 | t5 | LTCG | 112 | 190000.00 | 100000.00 | 90000.00 | 12.5 | Verified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 180000.00 |
| stcg_111a | -60000.00 |
| ltcg_112 | 90000.00 |
| exemption_used | 120000.00 |
| exemption_left | 5000.00 |
| loss_carried_forward | 0.00 |
| estimated_tax | 11250.00 |

### Working (Agent A)

1. FY 2025-26: Income-tax Act, 1961, s.111A, s.112, s.112A, s.50AA and the loss set-off rules in s.70-74.
2. INFY t1 buy on 2023-01-10: cost = 100000.00 + 0.00 purchase charges = 100000.00. SELL t2 on 2025-08-04: sale amount = 280000.00 - 0.00 selling charges = 280000.00; STT 0.00 is not deducted. Gain = 280000.00 - 100000.00 = 180000.00. Held from 2023-01-10 to 2025-08-04, more than 12 months, so LTCG under s.112A at 12.5%.
3. TCS t3 buy on 2025-05-05: cost = 300000.00 + 0.00 = 300000.00. SELL t4 on 2025-08-04: sale amount = 240000.00 - 0.00 = 240000.00; STT 0.00 is not deducted. Gain = 240000.00 - 300000.00 = -60000.00 (a loss of 60000.00). Held from 2025-05-05 to 2025-08-04, not more than 12 months, so STCG under s.111A; transfer is after 23 July 2024, so the s.111A rate is 20%.
4. DEBT t5 buy on 2022-06-01: cost = 100000.00 + 0.00 = 100000.00. REDEMPTION t6 on 2025-08-04: sale amount = 190000.00 - 0.00 = 190000.00; STT 0.00 is not deducted. Gain = 190000.00 - 100000.00 = 90000.00.
5. DEBT was acquired on 2022-06-01, before the 1 April 2023 acquisition cutoff in s.50AA, so it is never caught by the specified mutual fund rule even though it is a debt fund. As an unlisted non-equity fund unit sold on or after 23 July 2024, its holding period is 24 months; held from 2022-06-01 to 2025-08-04 (over 3 years), more than 24 months, so LTCG under s.112 at 12.5% (no indexation after 23 July 2024).
6. Netting inside term and rate: the only short-term result is the 111A loss of 60000.00; 112A gain 180000.00 and s.112 gain 90000.00 are both long-term gains in the 12.5% group (no long-term loss to net).
7. Losses are set off before the s.112A exemption. A short-term loss may be set off against long-term gains. The Act prescribes no order across rate buckets (Unverified); the app puts each loss against the lowest-taxed eligible gains first, with 112A gain first: 112A gain after set-off = 180000.00 - 60000.00 = 120000.00; s.112 gain remains 90000.00; short-term loss left = 60000.00 - 60000.00 = 0.00 (loss_carried_forward = 0.00).
8. 112A exemption on the gain left after set-off: exemption used = min(120000.00, 125000.00) = 120000.00; exemption left = 125000.00 - 120000.00 = 5000.00; taxable 112A gain = 120000.00 - 120000.00 = 0.00.
9. Tax: 112A = 0.00 x 12.5% = 0.00; s.112 = 90000.00 x 12.5% = 11250.00; 111A = 0.00 x 20% = 0.00. estimated_tax = 0.00 + 11250.00 + 0.00 = 11250.00 (without surcharge, cess, slab-rate tax or basic-exemption adjustment).
10. Note: the loss is larger than the 112A gain left above the exemption had the exemption been applied first (180000.00 - 125000.00 = 55000.00); because losses are set off before the exemption, the full 60000.00 loss reduces the 112A gain to 120000.00 and no loss is carried forward. Setting the loss against the s.112 gain first would give 10625.00 (Unverified order), while the app's order gives 11250.00, which does not understate tax.

### Working (Agent B)

1. Infosys (t2): 280000.00 - 100000.00 = 180000.00. 10 Jan 2023 to 4 Aug 2025 is more than 12 months: long-term, s.112A, 12.5%.
2. TCS (t4): 240000.00 - 300000.00 = -60000.00. 5 May 2025 to 4 Aug 2025 is less than 12 months: a short-term loss, s.111A.
3. Corporate bond fund (t6): 190000.00 - 100000.00 = 90000.00. Bought 1 Jun 2022, before 1 Apr 2023, so s.50AA doesn't apply. An unlisted non-equity unit needs more than 24 months; 1 Jun 2022 to 4 Aug 2025 is more: long-term, s.112, 12.5% without indexation.
4. No STT is recorded (0.00). The shares are listed and the sale is taken as an exchange sale chargeable to STT, so the listed-equity sections apply. STT would change no gain.
5. The totals ltcg_112a, stcg_111a and ltcg_112 are the sums of the rows, before set-off.
6. There is no other short-term result to net the loss with, so a net short-term loss of 60000.00 goes to other gains. A short-term loss can be set off against any capital gain, and before the exemption.
7. The loss goes to the lowest-taxed gains first, and s.112A gains come first: 180000.00 - 60000.00 = 120000.00. Nothing is left for the s.112 gain, which stays 90000.00.
8. Exemption: 120000.00 of the remaining s.112A gain is below 1,25,000, so 120000.00 is used, 5000.00 is left and the s.112A tax is 0.00. The exemption can't be used for the s.112 gain.
9. Tax: 90000.00 x 12.5% = 11250.00. Loss carried forward: 0.00.
10. Check with the loss against the s.112 gain first: (180000.00 - 125000.00) x 12.5% + (90000.00 - 60000.00) x 12.5% = 10625.00, which is lower, so the order used doesn't understate tax.
11. Evidence: every row's own figures are Verified, and so is taking losses before the exemption for FY 2025-26. The order across sections is Unverified, so estimated_tax, exemption_used and exemption_left are Unverified.

<a id="unknown-cost-and-sale-without-purchase"></a>

## Unknown cost from an opening balance and a sale with no purchase

`unknown-cost-and-sale-without-purchase` · **Financial year:** 2024-25 · **Rules:** [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [Which Act applies to which year](tax-rules.md#which-act-applies)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| UNKCOST | equity | Unknown Cost Holdings Ltd | INE000A01028 | `listed`=true |
| NOPURCHASE | equity | No Purchase Records Ltd | INE000A01029 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2024-04-01 | demat | UNKCOST | OPENING_BALANCE | 100 | 0.00 | 0.00 | 0.00 | `acquired_known`=true; `acquired_on`="2022-05-01"; `cost_known`=false |
| t2 | 2024-08-01 | demat | UNKCOST | SELL | 50 | 150000.00 | 0.00 | 150.00 | — |
| t3 | 2024-08-02 | demat | NOPURCHASE | SELL | 10 | 4000.00 | 0.00 | 4.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2 | 50 | 2022-05-01 | t1 | LTCG | 112A | 150000.00 | null | null | 12.5 | Verified |
| t3 | 10 | null | null | UNKNOWN | null | 4000.00 | null | null | null | Unverified |

**Totals:**

_No totals are asserted for this example._

### Working (Agent A)

1. UNKCOST: opening balance on 2024-04-01 adds 100 units with cost_known=false and acquired_on=2022-05-01 (acquisition date known, cost unknown). Sold 50 units on 2024-08-01 at ₹3,000.00 = ₹150000.00; sale proceeds known and the purchase date is known, held from 2022-05-01 to 2024-08-01, more than 12 months, so term LTCG and section 112A at 12.5% (corrected, see issue #28). The cost is unknown, so gain is null. Never invent a cost; the remaining 50 units also have unknown cost. STT ₹150.00 is recorded separately and not used.
2. NOPURCHASE: sold 10 units on 2024-08-02 at ₹400.00 = ₹4000.00 with no purchase, opening balance or transfer-in on record. Cost and acquisition date are unknown; gain null, term UNKNOWN. Do not invent a purchase price or date. STT ₹4.00 is recorded separately and not used.
3. No known capital gain, exemption or tax can be computed for either sale. Both rows are kept out of gain totals (totals empty); they must be completed with the missing cost/date before a gain can be worked out.

### Working (Agent B)

1. t2: sale amount for 50 of 50 units = 150000.00 x 50/50 = 150000.00 (charges 0.00). STT 150.00 is recorded separately and not deducted from the sale amount.
2. t2: the purchase date is known (2022-05-01) and held until 2024-08-01, more than 12 months, so term LTCG and section 112A at 12.5%; purchase STT is not added to the cost. The cost is not known, so cost and gain are unknown, not 0.00 (corrected, see issue #28).
3. t3: sale amount for 10 of 10 units = 4000.00 x 10/10 = 4000.00 (charges 0.00). STT 4.00 is recorded separately and not deducted from the sale amount.
4. t3: no purchase or balance was ever recorded, so date, cost, gain and term are unknown.
5. Both sales are left out of every gain total: 0.00 is the sum of the known gains only, and the totals and the estimated tax are incomplete.
6. UNKCOST left: 100 - 50 = 50 units, cost unknown. NOPURCHASE left: 0.

<a id="unknown-date-with-undated-units"></a>

## Undated statement units beside dated lots: part of a sale is unknown

`unknown-date-with-undated-units` · **Financial year:** 2024-25 · **Rules:** [Differences with the code](tax-rules.md#differences-with-the-code), [Holding periods: shares, fund units, gold ETFs and funds, bonds (s.2(42A) / s.2(101))](tax-rules.md#holding-periods), [LTCG on listed equity and equity-oriented funds, and the annual exemption (s.112A / s.198)](tax-rules.md#section-112a-exemption)

### Inputs

**People:** Asha Example (`ABCDE1234F`)

**Accounts:**

| id | PAN | kind | institution | number | facts |
| --- | --- | --- | --- | --- | --- |
| demat | ABCDE1234F | demat | CDSL | 1201 | — |

**Instruments:**

| id | kind | name | ISIN | facts |
| --- | --- | --- | --- | --- |
| DATEDCO | equity | Dated Holding Ltd | INE000A01030 | `listed`=true |

**Transactions:**

| id | date | account | instrument | type | units | amount | charges | STT | facts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t1 | 2023-01-10 | demat | DATEDCO | BUY | 10 | 10000.00 | 0.00 | 10.00 | — |
| t2 | 2024-04-01 | demat | DATEDCO | OPENING_BALANCE | 4 | 0.00 | 0.00 | 0.00 | `acquired_known`=false; `acquired_on`=null; `cost_known`=false |
| t3 | 2024-08-01 | demat | DATEDCO | SELL | 5 | 10000.00 | 0.00 | 10.00 | — |

### Expected

| sale | units | acquired | bought_by | term | section | sale_amount | cost | gain | rate_percent | evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t3 | 4 | null | null | UNKNOWN | null | 8000.00 | null | null | null | Unverified |
| t3 | 1 | 2023-01-10 | t1 | LTCG | 112A | 2000.00 | 1000.00 | 1000.00 | 12.5 | Unverified |

**Totals:**

| Total | Value |
| --- | --- |
| ltcg_112a | 1000.00 |
| exemption_used | 1000.00 |
| exemption_left | 124000.00 |
| estimated_tax | 0.00 |
| units_held | 9 |
| cost_held | null |

### Working (Agent A)

1. Dated lot: bought 10 DATEDCO shares on 2023-01-10 at ₹1,000.00 = ₹10000.00 (₹1000.00 per share; STT recorded separately and not used). Statement balance on 2024-04-01 adds 4 units with cost and purchase date unknown (acquired_known=false, cost_known=false), so the account has 10 + 4 = 14 units.
2. Sold 5 units on 2024-08-01 at ₹2,000.00 = ₹10000.00 (₹2000.00 per unit). The 4 undated units may be older than the dated lot, so they could have filled up to 4 units of this sale; the remaining 1 unit must have come from the dated lot. The sale row is split: 4 units unknown (sale ₹8000.00, cost/gain null, term UNKNOWN) and 1 unit known from the dated lot (sale ₹2000.00, cost ₹1000.00, gain ₹1000.00).
3. The app never moves undated units to a guessed place; units held never depend on the order rule: 14 − 5 = 9 units held. Cost held is unknown because it depends on which units were sold. No more than 4 units across sales can be in doubt (the number of undated units).
4. Known 1 unit: held from 2023-01-10 to 2024-08-01, more than 12 months: LTCG s.112A at 12.5%; gain ₹1000.00 is below the ₹1,25,000.00 exemption, so exemption used ₹1000.00, exemption left ₹124000.00, estimated tax ₹0.00. Marked Unverified because the sale-order rule is an app reading (differences-with-the-code #129).

### Working (Agent B)

1. Holding before the sale: 10 dated (t1) + 4 undated (t2) = 14; after it 14 - 5 = 9.
2. The 4 undated units may be older than t1, and FIFO would then sell them first. So min(5 sold, 4 undated still held) = 4 units of the sale are unknown; 5 - 4 = 1 unit comes from t1 in every possible order.
3. t3: 1 of 5 units sold on 2024-08-01. Sale amount 10000.00 x 1/5 = 2000.00; less selling charges 0.00 x 1/5 = 0.00; net 2000.00 - 0.00 = 2000.00.
4. t3: cost from t1 = 10000.00 x 1/10 = 1000.00, plus purchase charges 0.00 x 1/10 = 0.00; cost 1000.00 + 0.00 = 1000.00.
5. t3: STT 10.00 is not deducted from the sale amount, and STT on the purchase is not added to the cost.
6. t3: held from 2023-01-10 to 2024-08-01; 12 months end on 2024-01-10; 2024-08-01 is after that, so held more than 12 months: long-term.
7. t3: section 112A, transfer on or after 23 July 2024: 12.5%.
8. t3: gain = 2000.00 - 1000.00 = 1000.00.
9. t3: sale amount for 4 of 5 units = 10000.00 x 4/5 = 8000.00 (charges 0.00).
10. t3: these may have been the undated units of t2 or units of t1; date, cost and gain are unknown until the date and cost of t2 are entered.
11. Only the known gain of 1000.00 is in the totals, so they are incomplete. Cost of the 9 units left is unknown.
12. 112A gain at 12.5%: 1000.00 - exemption 1000.00 = 0.00; tax 0.00 x 12.5% = 0.00.
13. Exemption for the year 125000.00: used 1000.00, left 125000.00 - 1000.00 = 124000.00.
14. Estimated tax (no surcharge, cess or slab-rate tax) = 0.00.
