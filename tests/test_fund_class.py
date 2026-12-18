"""The fund classifier against the arbiter's fixture of real AMFI headings and schemes (issue #21).

`tests/fixtures/amfi_fund_classes.json` holds the expected class for 104 AMFI headings and 419 sample
schemes, worked out by two agents from docs/tax-rules.md and reconciled by a third. If the classifier
differs from it, the classifier is wrong. The one exception is named in `KNOWN_FIXTURE_SLIPS`.
All names are real AMFI scheme names; no personal data.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from pathlib import Path

import pytest

from chavanni.core.feeds.amfi import parse_nav_all
from chavanni.core.ledger.models import is_etf_instrument
from chavanni.core.tax.fund_class import (
    EQUITY_ORIENTED,
    OTHER,
    SOURCE_AMFI,
    SOURCE_GUESS,
    SOURCE_KIND,
    SPECIFIED_MF,
    FundClass,
    automatic_class,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "amfi_fund_classes.json").read_text(encoding="utf-8")
)

# The fixture marks 153394 (ICICI Prudential Nifty EV & New Age Automotive ETF FOF) settled
# equity-oriented in both periods, while the twelve ETF funds of funds under Decision 1 are a guess
# (specified) for a sale before 1 Apr 2025. The classifier follows the fixture.
KNOWN_FIXTURE_SLIPS = {"153394"}


def _nav_text(entries: list[tuple[str, str, str]]) -> str:
    """AMFI NAVAll.txt text: (heading, code, name) per scheme, under each heading in order."""
    lines = [
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;"
        "Net Asset Value;Date",
        "",
    ]
    seen: dict[str, int] = {}
    for heading, code, name in entries:
        if heading not in seen:
            seen[heading] = 1
            lines += [heading, "", "Test Mutual Fund"]
        lines.append(f"{code};INF000A{int(code):05d}01;-;{name};Direct;Growth;10.0000;17-Dec-2026")
    return "\n".join(lines) + "\n"


def _classify_all(entries: list[tuple[str, str, str]]) -> dict[str, FundClass]:
    """Classify through the real AMFI parser, so category and sub-category are split as the feed does."""
    out: dict[str, FundClass] = {}
    for row in parse_nav_all(_nav_text(entries)):
        kind = "etf" if is_etf_instrument(
            kind="mutual_fund", name=row.scheme_name, category=row.category, sub_category=row.sub_category
        ) else "mutual_fund"
        out[row.amfi_code] = automatic_class(
            kind=kind,
            name=row.scheme_name,
            category=row.category,
            sub_category=row.sub_category,
            amfi_code=row.amfi_code,
        )
    return out


def _expected_source(certainty: str) -> str:
    return SOURCE_GUESS if certainty == "guess" else SOURCE_AMFI


def test_fixture_covers_every_heading_and_sample() -> None:
    assert len(FIXTURE["headings"]) == 104
    assert len(FIXTURE["schemes"]) == 419
    headings = {h["heading"] for h in FIXTURE["headings"]}
    assert {s["heading"] for s in FIXTURE["schemes"]} == headings


def test_every_heading_gets_the_fixture_class() -> None:
    """A scheme whose name says nothing gets the heading's class; 'name' headings are checked by name below."""
    entries = [(h["heading"], str(900000 + i), "Sample Scheme") for i, h in enumerate(FIXTURE["headings"])]
    got = _classify_all(entries)
    by_key: dict[tuple[str | None, str | None], list[dict]] = defaultdict(list)
    for row in parse_nav_all(_nav_text(entries)):
        by_key[(row.category, row.sub_category)].append(
            next(h for i, h in enumerate(FIXTURE["headings"]) if str(900000 + i) == row.amfi_code)
        )
    wrong: list[str] = []
    for i, h in enumerate(FIXTURE["headings"]):
        cls = got[str(900000 + i)]
        if (cls.before, cls.from_fy2025) != (h["fy2023_25"], h["fy2025_on"]):
            wrong.append(f"{h['heading']}: {cls.before}/{cls.from_fy2025} != {h['fy2023_25']}/{h['fy2025_on']}")
    assert not wrong, "\n".join(wrong)
    # Certainty: only for a heading that no other heading shares (Open/Close Ended and Interval
    # "Income" and "Growth" are one heading once the AMFI prefix is dropped), and not for 'name'
    # headings, whose certainty depends on the name.
    shared = {k for k, v in by_key.items() if len(v) > 1}
    for i, h in enumerate(FIXTURE["headings"]):
        if h["certainty"] == "name":
            continue
        row = next(r for r in parse_nav_all(_nav_text(entries)) if r.amfi_code == str(900000 + i))
        if (row.category, row.sub_category) in shared:
            continue
        assert got[str(900000 + i)].source == _expected_source(h["certainty"]), h["heading"]


def test_every_sample_scheme_gets_the_fixture_class_and_certainty() -> None:
    entries = [(s["heading"], s["amfi_code"], s["name"]) for s in FIXTURE["schemes"]]
    got = _classify_all(entries)
    assert len(got) == 419
    wrong: list[str] = []
    for s in FIXTURE["schemes"]:
        cls = got[s["amfi_code"]]
        want = (s["fy2023_25"], s["fy2025_on"], _expected_source(s["certainty"]))
        if (cls.before, cls.from_fy2025, cls.source) != want:
            wrong.append(f"{s['amfi_code']} {s['name']}: {(cls.before, cls.from_fy2025, cls.source)} != {want}")
    assert not wrong, f"{len(wrong)} differ from the fixture:\n" + "\n".join(wrong)


def test_the_one_fixture_slip_is_named_and_exists() -> None:
    schemes = {s["amfi_code"]: s for s in FIXTURE["schemes"]}
    for code in KNOWN_FIXTURE_SLIPS:
        s = schemes[code]
        assert (s["fy2023_25"], s["fy2025_on"], s["certainty"]) == (EQUITY_ORIENTED, EQUITY_ORIENTED, "settled")
        assert "ETF FOF" in s["name"]


def test_same_scheme_name_gets_the_same_class_whatever_the_instrument_kind() -> None:
    """ETF or mutual fund, the AMFI heading and name decide; the stored kind only separates shares."""
    for s in FIXTURE["schemes"][:60]:
        head = s["heading"]
        inner = head[head.find("(") + 1 : -1]
        cat, _, sub = inner.partition(" - ")
        a = automatic_class(kind="etf", name=s["name"], category=cat, sub_category=sub or None, amfi_code=s["amfi_code"])
        b = automatic_class(kind="mutual_fund", name=s["name"], category=cat, sub_category=sub or None, amfi_code=s["amfi_code"])
        assert a == b


# --- The two periods ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "category", "sub", "before", "after"),
    [
        ("Sample Gold ETF", "Exchange Traded Funds (ETFs)", "Gold ETF", SPECIFIED_MF, OTHER),
        ("Sample Silver ETF FOF", "Fund of Funds Scheme (Domestic)", "Fund of Funds Scheme (Domestic)", SPECIFIED_MF, OTHER),
        ("Sample NASDAQ 100 Index Fund", "Other Scheme", "Index Funds", SPECIFIED_MF, OTHER),
        ("Sample Nifty 50 Equal Weight ETF FOF", "Other Scheme", "FoF Domestic", SPECIFIED_MF, EQUITY_ORIENTED),
        ("Sample Gilt ETF", "Exchange Traded Funds (ETFs)", "Debt ETF", SPECIFIED_MF, SPECIFIED_MF),
        ("Sample Large Cap Fund", "Equity Scheme", "Large Cap Fund", EQUITY_ORIENTED, EQUITY_ORIENTED),
    ],
)
def test_class_changes_on_the_first_day_of_fy_2025_26(
    name: str, category: str, sub: str, before: str, after: str
) -> None:
    cls = automatic_class(kind="etf", name=name, category=category, sub_category=sub)
    assert cls.basis_on(date(2025, 3, 31)) == before
    assert cls.basis_on(date(2025, 4, 1)) == after
    assert cls.basis_on(date(2024, 4, 1)) == before  # FY 2024-25 and FY 2023-24 share the old definition
    assert cls.basis_on(date(2023, 4, 1)) == before
    assert cls.basis_on(date(2026, 12, 18)) == after


# --- What a debt ETF, gold ETF and Nasdaq ETF are (issue #21 'Done when') ------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Nippon India CRISIL-IBX FAR Gilt ETF",
        "DSP NIFTY 1D Rate Liquid ETF",
        "Sample Bharat Bond ETF - April 2033",
        "Sample SDL ETF",
    ],
)
def test_debt_etf_is_specified_in_every_year(name: str) -> None:
    for sub in ("Debt ETF", "Other ETF", None):
        cls = automatic_class(kind="etf", name=name, category="Exchange Traded Funds (ETFs)", sub_category=sub)
        assert (cls.before, cls.from_fy2025) == (SPECIFIED_MF, SPECIFIED_MF), (name, sub)


@pytest.mark.parametrize(
    "name",
    ["Sample Nasdaq 100 ETF", "Nippon India ETF Hang Seng BeES", "Sample S&P 500 Index Fund", "Sample Gold ETF"],
)
def test_nasdaq_gold_and_overseas_etfs_are_never_equity_oriented(name: str) -> None:
    for category, sub in (
        ("Other Scheme", "Other  ETFs"),
        ("Other Scheme", "Index Funds"),
        ("Exchange Traded Funds (ETFs)", "Equity ETF"),
        (None, None),
        ("EQUITY", None),  # a CAS statement's coarse type, not an AMFI heading
    ):
        cls = automatic_class(kind="etf", name=name, category=category, sub_category=sub)
        assert EQUITY_ORIENTED not in (cls.before, cls.from_fy2025), (name, category, sub)


def test_arbitrage_and_aggressive_hybrid_are_equity_oriented() -> None:
    for sub in ("Arbitrage Fund", "Aggressive Hybrid Fund"):
        cls = automatic_class(kind="mutual_fund", name="Sample Fund", category="Hybrid Scheme", sub_category=sub)
        assert (cls.before, cls.from_fy2025, cls.source) == (EQUITY_ORIENTED, EQUITY_ORIENTED, SOURCE_AMFI)


def test_balanced_advantage_and_multi_asset_are_a_guess_that_does_not_understate_tax() -> None:
    for sub in ("Dynamic Asset Allocation or Balanced Advantage", "Multi Asset Allocation"):
        cls = automatic_class(kind="mutual_fund", name="Sample Fund", category="Hybrid Scheme", sub_category=sub)
        assert (cls.before, cls.from_fy2025, cls.source) == (SPECIFIED_MF, SPECIFIED_MF, SOURCE_GUESS)
        assert cls.guessed


# --- Instruments that are not funds, and funds with no AMFI heading ----------------------------


def test_a_company_share_and_a_gold_bond_are_decided_by_what_they_are() -> None:
    share = automatic_class(kind="equity", name="Sample Industries Ltd")
    assert (share.before, share.from_fy2025, share.source) == (EQUITY_ORIENTED, EQUITY_ORIENTED, SOURCE_KIND)
    bond = automatic_class(kind="sgb", name="SGB 2031 Series I")
    assert (bond.before, bond.from_fy2025, bond.source) == (OTHER, OTHER, SOURCE_KIND)
    assert not share.guessed and not bond.guessed


@pytest.mark.parametrize(
    ("name", "ticker", "before", "after"),
    [
        ("Nippon India ETF Gold BeES", "GOLDBEES", SPECIFIED_MF, OTHER),
        ("GOLDBEES", None, SPECIFIED_MF, OTHER),
        ("Sample Liquid Fund", None, SPECIFIED_MF, SPECIFIED_MF),
        ("LIQUIDBEES", None, SPECIFIED_MF, SPECIFIED_MF),
        ("Sample Nasdaq 100 Fund of Fund", None, SPECIFIED_MF, OTHER),
        ("Sample Flexi Cap Fund - Direct Growth", None, EQUITY_ORIENTED, EQUITY_ORIENTED),
        ("NIFTYBEES", None, EQUITY_ORIENTED, EQUITY_ORIENTED),
        ("Sample Arbitrage Fund", None, EQUITY_ORIENTED, EQUITY_ORIENTED),
        ("Sample Balanced Advantage Fund", None, SPECIFIED_MF, SPECIFIED_MF),
        ("Something Unreadable", None, SPECIFIED_MF, SPECIFIED_MF),
    ],
)
def test_no_amfi_heading_means_a_guess_read_from_the_name(
    name: str, ticker: str | None, before: str, after: str
) -> None:
    cls = automatic_class(kind="etf" if "ETF" in name or ticker else "mutual_fund", name=name, ticker=ticker)
    assert (cls.before, cls.from_fy2025) == (before, after)
    assert cls.source == SOURCE_GUESS


def test_an_unknown_name_gets_the_class_with_most_tax() -> None:
    cls = automatic_class(kind="mutual_fund", name="Quantum Mystery Opportunities", category="NEW CATEGORY")
    assert cls.guessed
    assert (cls.before, cls.from_fy2025) == (SPECIFIED_MF, SPECIFIED_MF)
