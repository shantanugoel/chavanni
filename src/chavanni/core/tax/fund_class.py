"""The one place that decides a fund's tax class: equity_oriented, specified_mf or other.

Every path that can see a fund (a CAS or broker import, the AMFI feed, NSE data, manual entry, demo
data) gets its class from `automatic_class()`, which reads only what is stored on the instrument. So
the same fund gets the same class whichever path created it, and in whatever order they arrived. A
later sync that fills in the AMFI category simply changes the answer. Nothing automatic is stored.
Only a choice the user makes is stored (`scheme_classification`, source `user`) and it always wins.

The class depends on the date of the SALE, in two periods (see
docs/tax-rules.md#section-50aa-specified-mutual-fund):

- before 1 Apr 2025 (FY 2023-24 and FY 2024-25): a fund with not more than 35% of its money in
  domestic equity shares is "specified" (this includes gold and overseas funds);
- from 1 Apr 2025 (FY 2025-26 on): only a fund with more than 65% in debt and money-market
  instruments (or 65% or more in units of such funds) is "specified".

Who decided, in order of trust: `user`, `amfi` (the AMFI category, and for a mixed category the scheme
name, settle it), `guess` (they do not; a provisional class is shown as "not verified"). A guess
never understates tax: when the evidence leaves a fund between classes, it gets the one with more
tax. A fund with no AMFI category yet gets the specified-fund class in both periods whatever its name
says, until the next fetch of the AMFI list gives it a category. `kind` means the instrument is not a fund (a company share, a gold bond, EPF) and its class
follows from what it is.

The expected classes for every AMFI heading and 419 sample schemes are in
tests/fixtures/amfi_fund_classes.json, with the reasoning in docs/amfi-fund-class-decisions.md. No CA
or other tax professional has reviewed any of them.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from chavanni.core.ledger.disclosure_rows import valid_isin
from chavanni.core.tax.rules import SPECIFIED_FUND_NEW_DEFINITION_FROM

EQUITY_ORIENTED = "equity_oriented"
SPECIFIED_MF = "specified_mf"
OTHER = "other"
BASES = (EQUITY_ORIENTED, SPECIFIED_MF, OTHER)

# Who decided. `user` is stored; the others are worked out from the instrument every time.
SOURCE_USER = "user"
SOURCE_AMFI = "amfi"
SOURCE_GUESS = "guess"
SOURCE_KIND = "kind"

GUESSED_NOTE = (
    "Not verified: this fund's tax class is a guess, and Chavanni uses the class with more tax. "
    "Either no AMFI category is known yet (the class is settled the next time the fund list is "
    "fetched), or the category and name do not settle it. Check the fund's own documents and set "
    "the class on its holding page if you know it."
)


@dataclass(frozen=True, slots=True)
class FundClass:
    """A fund's class for sales before and from `SPECIFIED_FUND_NEW_DEFINITION_FROM`, and who decided each.

    The source is kept for each period: a domestic fund of funds holding one equity ETF is a guess
    before 1 Apr 2025 and settled `amfi` equity-oriented from then on.
    """

    before: str  # sold before 1 Apr 2025
    from_fy2025: str  # sold on or after 1 Apr 2025
    before_source: str  # amfi | guess | kind
    from_fy2025_source: str  # amfi | guess | kind
    note: str

    def basis_on(self, sale_date: date) -> str:
        return self.from_fy2025 if sale_date >= SPECIFIED_FUND_NEW_DEFINITION_FROM else self.before

    def source_on(self, sale_date: date) -> str:
        return self.from_fy2025_source if sale_date >= SPECIFIED_FUND_NEW_DEFINITION_FROM else self.before_source

    def guessed_on(self, sale_date: date) -> bool:
        return self.source_on(sale_date) == SOURCE_GUESS


def _amfi(before: str, after: str, note: str) -> FundClass:
    return FundClass(before, after, SOURCE_AMFI, SOURCE_AMFI, note)


def _guess(before: str, after: str, note: str) -> FundClass:
    return FundClass(before, after, SOURCE_GUESS, SOURCE_GUESS, note)


_EQ = EQUITY_ORIENTED
_SP = SPECIFIED_MF
_OT = OTHER


# --- Reading a name ----------------------------------------------------------------------------


def _norm(*parts: str | None) -> str:
    text = " ".join(p for p in parts if p).lower().replace("’", "'").replace("u.s.", " us ")
    text = re.sub(r"[^a-z0-9&+:%.\- ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _w(*alternatives: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alternatives) + r")(?![a-z0-9])")


# Exchange tickers run words together (GOLDBEES, KOTAKSILV), so for a single token these also match
# inside it.
_GOLD = _w("gold(?:bees|etf|share|case)?", "silver(?:bees|etf|case)?", "silv")
_TICKER_GOLD = re.compile(r"gold|silv")
_FOF = _w("fund of funds?", "fofs?", "fund of fund scheme")
_ETF = _w("etfs?", "exchange traded funds?", r"\w*bees")
_DEBT = _w(
    "debt",
    "bonds?",
    "gilts?",
    "g-?secs?",
    "sdl",
    "liquid",
    "overnight",
    "money market",
    "treasury",
    "t-?bills?",
    "crisil",
    "ibx",
    "fixed maturity",
    "fixed term",
    "fixed horizon",
    "fmp",
    "interval",
    "floating rate",
    "1d rate",
    "target maturity",
    "income plus",
)
_TICKER_DEBT = re.compile(r"liquid|gsec|bond|gilt|sdl|overnight")
_OVERSEAS = _w(
    "nasdaq(?:\\s*100)?",
    "s&p ?500",
    "s&p global",
    "hang ?seng",
    "hngsng\\w*",
    "nyse",
    "fang\\+?",
    "mon100",
    "mafang",
    "overseas",
    "offshore",
    "off-shore",
    "global",
    "international",
    "world",
    "emerging markets?",
    "developed markets?",
    "europe(?:an)?",
    "asia(?:n)?",
    "asean",
    "(?:greater )?china|chinese",
    "japan(?:ese)?",
    "taiwan",
    "brazil",
    "korea",
    "us",
    "usa",
    "united states",
    "msci (?:world|emerging|eafe|acwi|china|japan)",
)
_TICKER_OVERSEAS = re.compile(r"nasdaq|mon100|mafang|hngsng|hangseng|sp500")
# Signs that an overseas fund holds shares or property and not debt.
_OVERSEAS_EQUITY = _w(
    "equity",
    "equities",
    "stock",
    "stocks",
    "dividend yield",
    "reits?",
    "real estate",
    "s&p ?500",
    "nasdaq(?:\\s*100)?",
    "hang ?seng",
    "hngsng\\w*",
    "nyse",
    "fang\\+?",
    "msci",
    "innovation",
    "artificial intelligence",
    "ai",
    "technology",
    "tech",
    "clean energy",
    "brand",
    "mining",
    "electric",
    "autonomous",
    "consumer",
    "healthcare",
    "index",
)
_EQUITY_INDEX = _w(
    "nifty\\w*",
    "sensex",
    "bse",
    "nse",
    "msci india",
    "bharat 22",
    "cpse",
    "nv20",
    "mid ?cap",
    "small ?cap",
    "midsmall",
    "next 50",
    "junior",
    "momentum",
    "low volatility",
    "equal weight",
    "total market",
    "bank(?:ing|s)?",
    "private bank",
    "psu bank",
    "pharma",
    "it",
    "auto",
    "infra(?:structure)?",
    "fmcg",
    "consumption",
    "realty",
    "metal",
    "financial services",
    "capital markets",
    "defen[cs]e",
    "manufacturing",
    "energy",
    "healthcare",
)
_TICKER_EQUITY_INDEX = re.compile(r"nifty|sensex|cpse|nv20|midcap|smallcap|junior|bank|bse")
_EQUITY_CATEGORY = _w(
    "flexi ?cap",
    "multi ?cap",
    "large ?cap",
    "mid ?cap",
    "small ?cap",
    "large (?:&|and) mid ?cap",
    "focused",
    "contra",
    "value",
    "dividend yield",
    "elss",
    "tax saver",
    "tax saving",
    "blue ?chip",
    "equity",
    "bluechip",
)
_GSEC_HYBRID = re.compile(r"plus \d+ ?- ?\d+ ?y(?:r|ear)s? (?:g-?sec|gilt)")
_RATIO = re.compile(r"(?<!\d)(\d{2}) ?: ?(\d{2})(?!\d)")
_REIT = _w("reits?")
_PURE_DEBT = _w("pure debt")
_PASSIVE = _w("passive")
_CONSERVATIVE_HYBRID_NAME = _w("conservative hybrid")
_FOF_AGGRESSIVE = _w("aggressive hybrid")
_MULTI_ASSET = _w("multi[- ]?asset", "asset allocation", "dynamic asset allocation", "income plus arbitrage")
_LEGACY_HYBRID = _w("blended", "mip", "monthly income", "capital protection", "dual advantage", "multiple yield", "balanced")
_FIXED_INCOME_NAME = _w(
    "fmp",
    "fixed",
    "interval",
    "bond",
    "gilt",
    "debt",
    "liquid",
    "income",
    "treasury",
    "cash",
    "savings",
    "short term",
    "floating",
    "duration",
    "money market",
)


class _Name:
    """A name (and ticker) read once: which of the words that matter it holds."""

    def __init__(self, name: str | None, ticker: str | None = None) -> None:
        self.text = _norm(name, ticker)
        single = " " not in self.text
        self.gold = bool(_GOLD.search(self.text) or (single and _TICKER_GOLD.search(self.text)))
        self.fof = bool(_FOF.search(self.text))
        self.etf = bool(_ETF.search(self.text))
        self.debt = bool(_DEBT.search(self.text) or (single and _TICKER_DEBT.search(self.text)))
        self.overseas = bool(_OVERSEAS.search(self.text) or (single and _TICKER_OVERSEAS.search(self.text)))
        self.equity_index = bool(
            _EQUITY_INDEX.search(self.text) or (single and _TICKER_EQUITY_INDEX.search(self.text))
        )

    def has(self, pattern: re.Pattern[str]) -> bool:
        return bool(pattern.search(self.text))


# --- Resolvers: what a name settles inside a mixed category ------------------------------------

_GOLD_NOTE = (
    "Gold and silver funds hold no domestic shares, so they are specified for a sale before "
    "1 Apr 2025 and not specified from then on."
)
_OVERSEAS_EQUITY_NOTE = (
    "A fund of overseas shares holds no domestic shares: specified for a sale before 1 Apr 2025, "
    "and neither specified nor equity-oriented from then on."
)
_DEBT_NOTE = "Mostly debt and money-market instruments and no domestic shares: specified in both periods."
_EQUITY_NOTE = "Domestic listed shares: equity-oriented."


def _ratio_class(name: _Name) -> FundClass:
    """An index fund or ETF that mixes a share index with government bonds, such as "... 70:30"."""
    match = _RATIO.search(name.text)
    if match is None or int(match.group(1)) + int(match.group(2)) != 100:
        return _guess(_SP, _SP, "A share index mixed with government bonds, and the name gives no split.")
    equity = int(match.group(1))
    # At least 95% of the money follows the index, so the share part is at least equity x 0.95.
    if equity * 95 >= 65 * 100:
        return _amfi(_EQ, _EQ, f"{equity}% in a domestic share index: equity-oriented.")
    before = _SP if equity * 95 <= 35 * 100 else _OT
    after = _SP if equity < 35 else _OT
    if before == _SP and after == _SP:
        note = f"{equity}% shares and the rest bonds: mostly debt, so specified in both periods."
    elif before == _SP:
        note = (
            f"{equity}% shares and the rest bonds: under 35% shares, so specified before 1 Apr 2025; "
            "from then on not more than 65% debt, so not specified."
        )
    else:
        note = f"{equity}% shares and the rest bonds: neither equity-oriented nor specified in either period."
    return _amfi(before, after, note)


def _overseas(name: _Name) -> FundClass:
    """An overseas fund of funds or ETF: debt, shares or property, or a name that does not say."""
    if name.debt:
        return _amfi(_SP, _SP, "Overseas debt: specified in both periods (new s.50AA has no 'domestic' limit).")
    if name.has(_OVERSEAS_EQUITY) or name.gold:
        return _amfi(_SP, _OT, _OVERSEAS_EQUITY_NOTE)
    return _guess(_SP, _SP, "An overseas fund whose name does not say whether it holds shares or debt.")


def _etf_or_index(name: _Name, default: FundClass) -> FundClass:
    """An ETF or index fund: the index named decides. `default` applies when the name says nothing."""
    if name.has(_GSEC_HYBRID):
        return _ratio_class(name)
    if name.gold:
        return _amfi(_SP, _OT, _GOLD_NOTE)
    if name.has(_REIT):
        return _guess(
            _SP,
            _OT,
            "A mix of REIT units and shares that may hold under 65% domestic shares: provisionally "
            "specified for a sale before 1 Apr 2025.",
        )
    if name.overseas:
        return _overseas(name)
    if name.debt:
        return _amfi(_SP, _SP, _DEBT_NOTE)
    if name.equity_index:
        return _amfi(_EQ, _EQ, _EQUITY_NOTE)
    return default


_ETF_DEFAULT_EQUITY = _amfi(_EQ, _EQ, _EQUITY_NOTE)
_ETF_DEFAULT_UNSURE = _guess(_SP, _SP, "The name does not say which index or asset the fund follows.")


def _domestic_fof(name: _Name) -> FundClass:
    """A domestic fund of funds: gold, overseas, debt, mixed assets, or Indian equity funds."""
    if name.gold:
        return _amfi(_SP, _OT, _GOLD_NOTE)
    if name.overseas:
        return _overseas(name)
    if name.has(_MULTI_ASSET):
        return _guess(
            _SP,
            _SP,
            "A mix of funds that can hold 65% or more in debt funds: provisionally specified.",
        )
    if name.has(_FOF_AGGRESSIVE):
        return _amfi(_SP, _OT, "Equity and debt schemes with debt capped at 35%: not mostly debt.")
    if name.has(_CONSERVATIVE_HYBRID_NAME):
        return _guess(
            _SP,
            _SP,
            "A Conservative Hybrid fund of funds: SEBI's category puts 75-90% in debt-oriented "
            "schemes, which is specified in both periods. The decisions file mentions that band but "
            "does not quote the Annexure C entry, so this stays a guess with the class that does not "
            "understate tax.",
        )
    if name.debt:
        return _amfi(_SP, _SP, _DEBT_NOTE)
    if name.has(_EQUITY_CATEGORY) or name.equity_index:
        if name.etf or name.has(_w("bharat 22")):
            return FundClass(
                _SP,
                _EQ,
                SOURCE_GUESS,
                SOURCE_AMFI,
                "Holds one Indian equity ETF. Both the old s.50AA and the 90%-in-an-ETF rule fit it "
                "for a sale before 1 Apr 2025, so it is provisionally specified for those years; from "
                "1 Apr 2025 new s.50AA does not apply, so it is settled equity-oriented.",
            )
        if name.has(_PASSIVE):
            return _guess(
                _SP,
                _OT,
                "A passive fund of funds holding several domestic equity funds: whether that counts as "
                "an equity-oriented fund of funds is not settled, so it is provisionally specified "
                "for a sale before 1 Apr 2025.",
            )
        return _amfi(_SP, _OT, "A fund of ordinary equity funds is not equity-oriented and holds no debt funds.")
    if name.has(_PASSIVE):
        return _guess(
            _SP,
            _SP,
            "A passive fund of funds with several underlying funds, which its name does not call "
            "domestic equity or debt: provisionally specified in both periods, because it may hold "
            "65% or more in debt funds.",
        )
    return _guess(_SP, _SP, "The name does not say what the fund of funds holds.")


def _thematic(name: _Name) -> FundClass:
    """Sectoral and thematic funds: domestic shares unless the name points abroad."""
    if name.overseas or name.gold:
        return _etf_or_index(name, _ETF_DEFAULT_EQUITY)
    return _amfi(_EQ, _EQ, "SEBI requires 80% in the sector or theme's equity: equity-oriented.")


def _old_income(name: _Name) -> FundClass:
    """The old "Income" headings: debt schemes, with a few legacy hybrids."""
    if name.has(_LEGACY_HYBRID):
        return _guess(_SP, _SP, "A legacy mixed scheme with no stated share of equity: provisionally specified.")
    if name.has(_FIXED_INCOME_NAME):
        return _amfi(_SP, _SP, _DEBT_NOTE)
    return _guess(_SP, _SP, "An old Income-category scheme whose name does not say what it holds.")


def _solution_oriented(name: _Name) -> FundClass:
    if name.has(_PURE_DEBT):
        return _amfi(_SP, _SP, _DEBT_NOTE)
    return _guess(
        _SP,
        _SP,
        "SEBI set no share of equity for retirement and children's funds, so the name cannot settle it: "
        "provisionally specified.",
    )


def _fixed(before: str, after: str, note: str, *, settled: bool = True) -> Callable[[_Name], FundClass]:
    cls = _amfi(before, after, note) if settled else _guess(before, after, note)
    return lambda name: cls


def _equity_etf(name: _Name) -> FundClass:
    return _etf_or_index(name, _ETF_DEFAULT_EQUITY)


def _other_etf(name: _Name) -> FundClass:
    return _etf_or_index(name, _ETF_DEFAULT_UNSURE)


# --- The AMFI headings --------------------------------------------------------------------------

_DEBT_FUND = _fixed(_SP, _SP, "A debt category: SEBI's asset limits leave no room for domestic shares.")
_EQUITY_FUND = _fixed(_EQ, _EQ, "An equity category: SEBI requires at least 65% in equity and equity-related instruments.")
_ELSS = _fixed(_EQ, _EQ, "ELSS is an equity category: at least 65% in equity.")
_EQUITY_HYBRID = _fixed(
    _EQ,
    _EQ,
    "SEBI requires at least 65% in equity and equity-related instruments for this hybrid category.",
)
_BALANCED_HYBRID = _fixed(_OT, _OT, "40-60% equity: not equity-oriented, and debt is under 65%.")
_CONSERVATIVE_HYBRID = _fixed(_SP, _SP, "75-90% debt and 10-25% equity: specified in both periods.")
_PROVISIONAL_HYBRID = _fixed(
    _SP,
    _SP,
    "SEBI sets no floor for equity or cap for debt in this category, so the category does not settle "
    "the class: provisionally specified.",
    settled=False,
)
_GOLD_FUND = _fixed(_SP, _OT, _GOLD_NOTE)
_GROWTH = _fixed(
    _SP,
    _SP,
    "An old closed-ended Growth heading outside SEBI's asset limits: provisionally specified.",
    settled=False,
)
_LIFE_CYCLE = _fixed(
    _SP,
    _SP,
    "A life cycle fund moves from equity to debt over its life: provisionally specified.",
    settled=False,
)
_CHILDREN = _fixed(
    _SP,
    _SP,
    "SEBI set no share of equity for children's funds: provisionally specified.",
    settled=False,
)

_HEADING_GROUPS: tuple[tuple[object, tuple[str, ...]], ...] = (
    (
        _DEBT_FUND,
        (
            "Debt Scheme - Banking and PSU Fund",
            "Debt Scheme - Corporate Bond Fund",
            "Debt Scheme - Credit Risk Fund",
            "Debt Scheme - Dynamic Bond",
            "Debt Scheme - Gilt Fund",
            "Debt Scheme - Liquid Fund",
            "Debt Scheme - Long Duration Fund",
            "Debt Scheme - Low Duration Fund",
            "Debt Scheme - Medium Duration Fund",
            "Debt Scheme - Medium to Long Duration Fund",
            "Debt Scheme - Money Market Fund",
            "Debt Scheme - Overnight Fund",
            "Debt Scheme - Short Duration Fund",
            "Debt Scheme - Ultra Short Duration Fund",
            "Gilt",
            "Income/Debt Oriented Schemes - 10-year Constant Maturity Gilt Fund",
            "Income/Debt Oriented Schemes - Banking and PSU Debt Fund",
            "Income/Debt Oriented Schemes - Corporate Bond Fund",
            "Income/Debt Oriented Schemes - Credit Risk Fund",
            "Income/Debt Oriented Schemes - Dynamic Term Fund",
            "Income/Debt Oriented Schemes - Floating Interest Rates Fund",
            "Income/Debt Oriented Schemes - Gilt Fund",
            "Income/Debt Oriented Schemes - Liquid Fund",
            "Income/Debt Oriented Schemes - Long Term Fund",
            "Income/Debt Oriented Schemes - Medium Term Fund",
            "Income/Debt Oriented Schemes - Medium to Long Term Fund",
            "Income/Debt Oriented Schemes - Money Market Fund",
            "Income/Debt Oriented Schemes - Overnight Fund",
            "Income/Debt Oriented Schemes - Sectoral Fund",
            "Income/Debt Oriented Schemes - Short Term Fund",
            "Income/Debt Oriented Schemes - Ultra Short Term Fund",
            "Income/Debt Oriented Schemes - Ultra Short to Short Term Fund",
            "Income/Debt Oriented Schemes - Fixed Term Plan",
            "Income/Debt Oriented Schemes - Other Debt Scheme",
            "Exchange Traded Funds (ETFs) - Debt ETF",
            "Index Funds - Debt Funds",
        ),
    ),
    (
        _EQUITY_FUND,
        (
            "Equity Scheme - Contra Fund",
            "Equity Scheme - Dividend Yield Fund",
            "Equity Scheme - Flexi Cap Fund",
            "Equity Scheme - Focused Fund",
            "Equity Scheme - Large & Mid Cap Fund",
            "Equity Scheme - Large Cap Fund",
            "Equity Scheme - Mid Cap Fund",
            "Equity Scheme - Multi Cap Fund",
            "Equity Scheme - Small Cap Fund",
            "Equity Scheme - Value Fund",
            "Equity Schemes - Contra Fund",
            "Equity Schemes - Dividend Yield Fund",
            "Equity Schemes - Flexi Cap Fund",
            "Equity Schemes - Focused Fund",
            "Equity Schemes - Large & Mid Cap Fund",
            "Equity Schemes - Large Cap Fund",
            "Equity Schemes - Mid Cap Fund",
            "Equity Schemes - Multi Cap Fund",
            "Equity Schemes - Small Cap Fund",
            "Equity Schemes - Value Fund",
        ),
    ),
    (
        _ELSS,
        (
            "Equity Scheme - ELSS",
            "Equity Schemes - ELSS- Tax Saver Fund",
            "ELSS",
        ),
    ),
    (
        _thematic,
        (
            "Equity Scheme - Sectoral/ Thematic",
            "Equity Schemes - Sectoral Fund",
            "Equity Schemes - Thematic Fund",
        ),
    ),
    (
        _EQUITY_HYBRID,
        (
            "Hybrid Scheme - Aggressive Hybrid Fund",
            "Hybrid Scheme - Arbitrage Fund",
            "Hybrid Scheme - Equity Savings",
            "Hybrid Schemes - Aggressive Hybrid Fund",
            "Hybrid Schemes - Arbitrage Fund",
            "Hybrid Schemes - Equity Savings Fund",
        ),
    ),
    (
        _BALANCED_HYBRID,
        ("Hybrid Scheme - Balanced Hybrid Fund", "Hybrid Schemes - Balanced Hybrid Fund"),
    ),
    (
        _CONSERVATIVE_HYBRID,
        ("Hybrid Scheme - Conservative Hybrid Fund", "Hybrid Schemes - Conservative Hybrid Fund"),
    ),
    (
        _PROVISIONAL_HYBRID,
        (
            "Hybrid Scheme - Dynamic Asset Allocation or Balanced Advantage",
            "Hybrid Scheme - Multi Asset Allocation",
            "Hybrid Schemes - Balanced Advantage Fund/ Dynamic Asset Allocation",
            "Hybrid Schemes - Multi Asset Allocation Fund",
        ),
    ),
    (
        _LIFE_CYCLE,
        (
            "Life Cycle Funds - Life Cycle Fund with Maturity of 10 Years",
            "Life Cycle Funds - Life Cycle Fund with Maturity of 15 Years",
            "Life Cycle Funds - Life Cycle Fund with Maturity of 30 Years",
            "Life Cycle Funds - Life Cycle Fund with Maturity of 5 Years",
        ),
    ),
    (_CHILDREN, ("Children’s Fund - Childrens' Fund", "Solution Oriented Scheme - Children’s Fund")),
    (
        _solution_oriented,
        (
            "Solution Oriented Scheme - Retirement Fund",
            "Solution Oriented Schemes ** - Retirement Fund",
        ),
    ),
    (
        _GOLD_FUND,
        (
            "Exchange Traded Funds (ETFs) - Gold ETF",
            "Exchange Traded Funds (ETFs) - Silver ETF",
            "Other Scheme - Gold ETF",
        ),
    ),
    (_GROWTH, ("Growth",)),
    (_old_income, ("Income",)),
    (_equity_etf, ("Exchange Traded Funds (ETFs) - Equity ETF", "Index Funds - Equity Funds")),
    (
        _other_etf,
        (
            "Exchange Traded Funds (ETFs) - Hybrid ETF",
            "Exchange Traded Funds (ETFs) - Other ETF",
            "Exchange Traded Funds (ETFs) - ETFs investing overseas",
            "Index Funds - Hybrid Fund",
            "Other Scheme - Index Funds",
            "Other Scheme - Other  ETFs",
        ),
    ),
    (
        _domestic_fof,
        (
            "Fund of Funds Scheme (Domestic) - Fund of Funds Scheme (Domestic)",
            "Other Scheme - FoF Domestic",
        ),
    ),
    (
        _overseas,
        (
            "Other Scheme - FoF Overseas",
            "Overseas Fund of Funds - Fund of Funds investing overseas",
        ),
    ),
)


@lru_cache(maxsize=8192)
def heading_key(category: str | None, sub_category: str | None) -> str:
    """Normalised key for an AMFI heading, as `parse_nav_all` splits it into category and sub-category."""
    return f"{_norm(category)}|{_norm(sub_category)}"


def _split_heading(inner: str) -> tuple[str, str | None]:
    if " - " in inner:
        category, sub = inner.split(" - ", 1)
        return category.strip(), sub.strip()
    return inner.strip(), None


_HEADINGS: dict[str, object] = {}
for _resolver, _names in _HEADING_GROUPS:
    for _inner in _names:
        _HEADINGS[heading_key(*_split_heading(_inner))] = _resolver

# Headings that AMFI uses for fund-of-fund schemes: a scheme under one of these is a mutual fund
# for tax, whatever kind an importer stored, and its holding period is a fund unit's.
_FOF_HEADINGS = {
    heading_key(*_split_heading(_inner))
    for _resolver, _names in _HEADING_GROUPS
    if _resolver in (_domestic_fof, _overseas)
    for _inner in _names
}

# AMFI headings that are ELSS (tax-saving) schemes. An ELSS unit has a three-year lock-in from
# its own purchase date, so harvesting needs to know whether a fund is one without guessing.
_ELSS_HEADINGS = {
    heading_key(*_split_heading(_inner))
    for _resolver, _names in _HEADING_GROUPS
    if _resolver is _ELSS
    for _inner in _names
}


@lru_cache(maxsize=8192)
def is_fof_heading(category: str | None, sub_category: str | None) -> bool:
    """Is this AMFI category/sub-category a fund-of-funds heading?"""
    return heading_key(category, sub_category) in _FOF_HEADINGS


def elss_status(
    *,
    kind: str,
    name: str | None = None,
    category: str | None = None,
    sub_category: str | None = None,
    ticker: str | None = None,
    isin: str | None = None,
) -> bool | None:
    """Whether an instrument is an ELSS fund: True, False, or None when it is not known.

    The AMFI category/sub-category settles it, whatever `kind` an importer stored (a fund unit
    stored as `equity` or `etf` is still ELSS under an AMFI ELSS heading). A known heading is
    True for ELSS and False for every other heading. A fund unit (an INF ISIN, or a stored fund
    kind) with no known heading is unknown (None), never guessed from its name. Non-fund
    instruments are never ELSS.
    """
    _ = (name, ticker)
    key = heading_key(category, sub_category)
    if key in _HEADINGS:
        return key in _ELSS_HEADINGS
    if sub_category is None and category and " - " in category:
        key = heading_key(*_split_heading(category))
        if key in _HEADINGS:
            return key in _ELSS_HEADINGS
    is_fund_unit = bool(isin and str(isin).strip().upper().startswith("INF")) or kind in (
        "mutual_fund",
        "etf",
    )
    if is_fund_unit:
        # ELSS is a tax-saving mutual fund scheme, never an ETF (or an equity unit stored with
        # no AMFI heading), so an ETF with no known AMFI heading is simply not ELSS.
        if kind == "etf":
            return False
        return None
    return False


_NO_CATEGORY_NOTE = (
    "No AMFI category is known for this fund yet, so it gets the class with the most tax (specified fund) "
    "in both periods, whatever its name says. The class is settled the next time the fund list is fetched."
)


def _by_name_only() -> FundClass:
    """No AMFI category to start from: the class with the most tax, always a guess, shown as not verified.

    A name may make a guess stricter but never milder, and a specified fund already has the most tax in
    both periods, so the name changes nothing here.
    """
    return _guess(_SP, _SP, _NO_CATEGORY_NOTE)


_SHARE_NOTE = "A company share: equity-oriented rules."
_NOT_A_FUND_NOTE = "Not a mutual fund or ETF: no fund class applies."
# Company ISIN prefixes, and the security types taxed as shares or REIT/InvIT units: equity shares
# (01, also partly paid), rights entitlements (20) and trust units (23, 25). Every other Indian
# type is a bond, debenture, state loan, commercial paper, warrant, preference share and so on.
_COMPANY_PREFIXES = ("INE", "IN8", "IN9")
_SHARE_TAX_TYPES = frozenset({"01", "20", "23", "25"})

INDIAN_LISTED_METADATA_KEY = "indian_listed"
COMPANY_SHARE_METADATA_KEY = "company_share"
LISTING_STATUS_INDIAN = "listed_in_india"
LISTING_STATUS_NOT_INDIAN = "not_listed_in_india"
LISTING_STATUS_UNKNOWN = "listing_unknown"
LISTING_STATUS_NOT_APPLICABLE = "not_applicable"
# Indian market-data feed sources ignored when a holding is explicitly marked not listed in India.
INDIAN_EQUITY_PRICE_SOURCES = frozenset({"yahoo_historical", "nse_bhavcopy", "bse_bhavcopy"})


def indian_listed_answer(metadata: Mapping[str, object] | None) -> bool | None:
    """Return the user's explicit answer to 'Is this listed in India?', or None if unanswered."""
    if not isinstance(metadata, Mapping):
        return None
    val = metadata.get(INDIAN_LISTED_METADATA_KEY)
    return val if isinstance(val, bool) else None


def company_share_answer(metadata: Mapping[str, object] | None) -> bool | None:
    """The user's answer for a foreign holding: True for a company share, False for an ETF or fund."""
    if not isinstance(metadata, Mapping):
        return None
    val = metadata.get(COMPANY_SHARE_METADATA_KEY)
    return val if isinstance(val, bool) else None


def is_indian_isin(isin: str | None) -> bool:
    """True when `isin` is a valid Indian ISIN (IN...)."""
    code = valid_isin(isin)
    return code is not None and code.startswith("IN")


def is_foreign_isin(isin: str | None) -> bool:
    """True when `isin` is a valid non-Indian ISIN (for example US0378331005)."""
    code = valid_isin(isin)
    return code is not None and not code.startswith("IN")


def is_indian_share_or_etf_isin(isin: str | None) -> bool:
    """True when `isin` is a valid Indian equity/REIT/InvIT share ISIN or Indian fund/ETF ISIN."""
    code = valid_isin(isin)
    if code is None:
        return False
    if code.startswith("INF"):
        return True
    return code.startswith(_COMPANY_PREFIXES) and code[7:9] in _SHARE_TAX_TYPES


def listing_status(
    kind: str | None,
    isin: str | None,
    *,
    metadata: Mapping[str, object] | None = None,
    effective_kind: str | None = None,
    amfi_code: str | None = None,
    currency: str | None = None,
) -> str:
    """Whether an equity or ETF is known to be listed in India, known not to be, or unknown.

    Proof is a valid Indian ISIN given by the person or their file, or the person's explicit answer
    stored in `metadata['indian_listed']`. An unlisted Indian company can have an Indian ISIN too,
    so an explicit `False` overrides an Indian ISIN. A non-Indian ISIN or non-INR currency is never
    Indian-listed. Indian bonds/debentures keep `listed_in_india` here (so they keep Indian price
    feeds) while `manual_tax_reason` separately marks them `custom_asset_tax_unsupported`.
    """
    k_stored = str(kind or "").strip().lower()
    if k_stored in ("custom", "sgb"):
        return LISTING_STATUS_NOT_APPLICABLE
    k_eff = str(effective_kind or kind or "").strip().lower()
    if k_eff not in ("equity", "etf"):
        return LISTING_STATUS_NOT_APPLICABLE
    if k_stored == "mutual_fund" and str(amfi_code or "").strip():
        return LISTING_STATUS_NOT_APPLICABLE

    clean_currency = str(currency or "INR").strip().upper() or "INR"
    if clean_currency != "INR":
        return LISTING_STATUS_NOT_INDIAN

    code = valid_isin(isin)
    ans = indian_listed_answer(metadata)
    if ans is False:
        return LISTING_STATUS_NOT_INDIAN
    if ans is True:
        if code is not None and not code.startswith("IN"):
            return LISTING_STATUS_NOT_INDIAN
        return LISTING_STATUS_INDIAN
    if code is None:
        return LISTING_STATUS_UNKNOWN
    if code.startswith("IN"):
        return LISTING_STATUS_INDIAN
    return LISTING_STATUS_NOT_INDIAN


def manual_tax_reason(
    kind: str | None,
    isin: str | None,
    *,
    metadata: Mapping[str, object] | None = None,
    effective_kind: str | None = None,
    amfi_code: str | None = None,
    currency: str | None = None,
) -> str | None:
    """Return the reason code if this asset must be worked out by hand for tax, else None.

    Returns:
        - `"listing_not_known"` for an equity/ETF without an Indian ISIN and no user answer yet.
        - `"custom_asset_tax_unsupported"` for custom assets, foreign/unlisted shares, or bonds.
        - `None` when Chavanni's Indian tax rules apply.
    """
    k = str(kind or "").strip().lower()
    if k == "custom":
        return "custom_asset_tax_unsupported"
    if k == "sgb":
        return None
    clean_currency = str(currency or "INR").strip().upper() or "INR"
    if clean_currency != "INR":
        return "custom_asset_tax_unsupported"
    status = listing_status(
        kind,
        isin,
        metadata=metadata,
        effective_kind=effective_kind,
        amfi_code=amfi_code,
        currency=currency,
    )
    if status == LISTING_STATUS_UNKNOWN:
        return "listing_not_known"
    if status == LISTING_STATUS_NOT_INDIAN:
        return "custom_asset_tax_unsupported"
    code = valid_isin(isin)
    if code is None or code.startswith("INF"):
        return None
    if code.startswith(_COMPANY_PREFIXES) and code[7:9] in _SHARE_TAX_TYPES:
        return None
    return "custom_asset_tax_unsupported"


def requires_manual_tax(
    kind: str | None,
    isin: str | None,
    *,
    metadata: Mapping[str, object] | None = None,
    effective_kind: str | None = None,
    amfi_code: str | None = None,
    currency: str | None = None,
) -> bool:
    """Whether a sale of this asset has no checked tax rule and is listed 'work this out by hand'.

    One place decides this for every entry path and for already stored rows (issue #190, #327).
    """
    return (
        manual_tax_reason(
            kind,
            isin,
            metadata=metadata,
            effective_kind=effective_kind,
            amfi_code=amfi_code,
            currency=currency,
        )
        is not None
    )


def instrument_listing_status(inst: object) -> str:
    """`listing_status` for an `Instrument` dataclass or SQLite row-like object."""
    return listing_status(
        getattr(inst, "kind", None),
        getattr(inst, "isin", None),
        metadata=getattr(inst, "metadata", None),
        effective_kind=getattr(inst, "effective_kind", None),
        amfi_code=getattr(inst, "amfi_code", None),
        currency=getattr(inst, "currency", None),
    )


def instrument_manual_tax_reason(inst: object) -> str | None:
    """`manual_tax_reason` for an `Instrument` dataclass."""
    return manual_tax_reason(
        getattr(inst, "kind", None),
        getattr(inst, "isin", None),
        metadata=getattr(inst, "metadata", None),
        effective_kind=getattr(inst, "effective_kind", None),
        amfi_code=getattr(inst, "amfi_code", None),
        currency=getattr(inst, "currency", None),
    )


def instrument_requires_manual_tax(inst: object) -> bool:
    """`requires_manual_tax` for an `Instrument` dataclass."""
    return instrument_manual_tax_reason(inst) is not None


def automatic_class(
    *,
    kind: str,
    name: str | None,
    category: str | None = None,
    sub_category: str | None = None,
    ticker: str | None = None,
    isin: str | None = None,
    metadata: Mapping[str, object] | None = None,
    amfi_code: str | None = None,
) -> FundClass:
    """The class Chavanni works out by itself for an instrument. `kind` is `Instrument.effective_kind`.

    A user's own choice is not handled here; it is stored and wins over this (see `scheme_class_on`).
    """
    if requires_manual_tax(kind, isin, metadata=metadata, effective_kind=kind, amfi_code=amfi_code):
        return FundClass(_OT, _OT, SOURCE_KIND, SOURCE_KIND, _NOT_A_FUND_NOTE)
    if kind == "equity":
        return FundClass(_EQ, _EQ, SOURCE_KIND, SOURCE_KIND, _SHARE_NOTE)
    if kind not in ("mutual_fund", "etf"):
        return FundClass(_OT, _OT, SOURCE_KIND, SOURCE_KIND, _NOT_A_FUND_NOTE)
    parsed = _Name(name, ticker)
    resolver = _HEADINGS.get(heading_key(category, sub_category))
    if resolver is None:
        return _by_name_only()
    return resolver(parsed)
