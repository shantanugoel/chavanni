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
        assert got[str(900000 + i)].before_source == _expected_source(h["certainty"]), h["heading"]
        assert got[str(900000 + i)].from_fy2025_source == _expected_source(h["certainty"]), h["heading"]


def test_every_sample_scheme_gets_the_fixture_class_and_certainty() -> None:
    entries = [(s["heading"], s["amfi_code"], s["name"]) for s in FIXTURE["schemes"]]
    got = _classify_all(entries)
    assert len(got) == 419
    wrong: list[str] = []
    for s in FIXTURE["schemes"]:
        cls = got[s["amfi_code"]]
        want = (
            s["fy2023_25"],
            s["fy2025_on"],
            _expected_source(s["fy2023_25_certainty"]),
            _expected_source(s["fy2025_on_certainty"]),
        )
        if (cls.before, cls.from_fy2025, cls.before_source, cls.from_fy2025_source) != want:
            wrong.append(
                f"{s['amfi_code']} {s['name']}: "
                f"{(cls.before, cls.from_fy2025, cls.before_source, cls.from_fy2025_source)} != {want}"
            )
    assert not wrong, f"{len(wrong)} differ from the fixture:\n" + "\n".join(wrong)


def test_single_etf_fund_of_funds_all_follow_decision_1() -> None:
    """Decision 1: a domestic fund of funds holding one Indian equity ETF is a guess, specified before 1 Apr 2025."""
    schemes = {s["amfi_code"]: s for s in FIXTURE["schemes"]}
    twelve = "152459 152718 153192 153453 153908 154187 154200 154474 154505 143904 148822 150390".split()
    for code in [*twelve, "153394"]:
        s = schemes[code]
        assert (s["fy2023_25"], s["fy2025_on"]) == (SPECIFIED_MF, EQUITY_ORIENTED), code
        assert (s["fy2023_25_certainty"], s["fy2025_on_certainty"]) == ("guess", "settled"), code


def test_same_scheme_name_gets_the_same_class_whatever_the_instrument_kind() -> None:
    """ETF or mutual fund, the AMFI heading and name decide; the stored kind only separates shares."""
    for s in FIXTURE["schemes"][:60]:
        head = s["heading"]
        inner = head[head.find("(") + 1 : -1]
        cat, _, sub = inner.partition(" - ")
        a = automatic_class(kind="etf", name=s["name"], category=cat, sub_category=sub or None)
        b = automatic_class(kind="mutual_fund", name=s["name"], category=cat, sub_category=sub or None)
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
        assert (cls.before, cls.from_fy2025, cls.before_source, cls.from_fy2025_source) == (
            EQUITY_ORIENTED, EQUITY_ORIENTED, SOURCE_AMFI, SOURCE_AMFI
        )


def test_balanced_advantage_and_multi_asset_are_a_guess_that_does_not_understate_tax() -> None:
    for sub in ("Dynamic Asset Allocation or Balanced Advantage", "Multi Asset Allocation"):
        cls = automatic_class(kind="mutual_fund", name="Sample Fund", category="Hybrid Scheme", sub_category=sub)
        assert (cls.before, cls.from_fy2025, cls.before_source, cls.from_fy2025_source) == (
            SPECIFIED_MF, SPECIFIED_MF, SOURCE_GUESS, SOURCE_GUESS
        )
        assert cls.guessed_on(date(2025, 1, 1)) and cls.guessed_on(date(2025, 4, 1))


# --- Instruments that are not funds, and funds with no AMFI heading ----------------------------


def test_a_company_share_and_a_gold_bond_are_decided_by_what_they_are() -> None:
    share = automatic_class(kind="equity", name="Sample Industries Ltd")
    assert (share.before, share.from_fy2025, share.before_source, share.from_fy2025_source) == (
        EQUITY_ORIENTED, EQUITY_ORIENTED, SOURCE_KIND, SOURCE_KIND
    )
    bond = automatic_class(kind="sgb", name="SGB 2031 Series I")
    assert (bond.before, bond.from_fy2025, bond.before_source, bond.from_fy2025_source) == (
        OTHER, OTHER, SOURCE_KIND, SOURCE_KIND
    )
    assert not share.guessed_on(date(2025, 1, 1)) and not bond.guessed_on(date(2025, 1, 1))


@pytest.mark.parametrize(
    ("name", "ticker"),
    [
        ("Nippon India ETF Gold BeES", "GOLDBEES"),
        ("GOLDBEES", None),
        ("Sample Liquid Fund", None),
        ("LIQUIDBEES", None),
        ("Sample Nasdaq 100 Fund of Fund", None),
        ("Sample Flexi Cap Fund - Direct Growth", None),
        ("NIFTYBEES", None),
        ("Nippon India ETF Bank BeES", "BANKBEES"),
        ("Sample Arbitrage Fund", None),
        ("Sample Balanced Advantage Fund", None),
        ("Something Unreadable", None),
    ],
)
@pytest.mark.parametrize("category", [None, "EQUITY", "DEBT", "HYBRID"])
def test_no_amfi_category_is_a_specified_fund_guess_whatever_the_name_says(
    name: str, ticker: str | None, category: str | None
) -> None:
    """Without an AMFI category the class is the one with most tax in both periods; the name never makes it milder."""
    kind = "etf" if "ETF" in name or ticker else "mutual_fund"
    cls = automatic_class(kind=kind, name=name, ticker=ticker, category=category)
    assert (cls.before, cls.from_fy2025, cls.before_source, cls.from_fy2025_source) == (
        SPECIFIED_MF, SPECIFIED_MF, SOURCE_GUESS, SOURCE_GUESS
    )
    assert "next time the fund list is fetched" in cls.note


def test_an_unknown_name_gets_the_class_with_most_tax() -> None:
    cls = automatic_class(kind="mutual_fund", name="Quantum Mystery Opportunities", category="NEW CATEGORY")
    assert cls.guessed_on(date(2025, 1, 1)) and cls.guessed_on(date(2025, 4, 1))
    assert (cls.before, cls.from_fy2025) == (SPECIFIED_MF, SPECIFIED_MF)


# --- Review A fixes ----------------------------------------------------------------------------


def test_conservative_hybrid_fof_is_specified_in_both_periods() -> None:
    """A Conservative Hybrid FoF invests 75-90% in debt-oriented schemes (SEBI26 Annexure C).

    The decisions file mentions that band but does not quote the Annexure C entry, so this is kept
    as a guess with the class that does not understate tax.
    """
    for name in (
        "Bandhan Conservative Hybrid Passive FOF - Direct Plan - Growth",
        "Aditya Birla Sun Life Conservative Hybrid Active FOF - Direct Plan - GROWTH",
    ):
        cls = automatic_class(
            kind="mutual_fund", name=name, category="Other Scheme", sub_category="FoF Domestic"
        )
        assert (cls.before, cls.from_fy2025) == (SPECIFIED_MF, SPECIFIED_MF), name
        assert (cls.before_source, cls.from_fy2025_source) == (SOURCE_GUESS, SOURCE_GUESS), name
        assert "conservative hybrid" in cls.note.lower(), name


@pytest.mark.parametrize(
    "name",
    [
        "Mirae Asset Multi Factor Passive FOF",
        "Tata Multi Sector Passive FOF",
        "Sample Multi Factor Passive FOF",
        "Sample Multi Sector Passive FOF",
    ],
)
def test_passive_fof_without_equity_or_debt_is_specified_in_both_periods(name: str) -> None:
    """The last passive FoF fallback, where the name says neither equity nor debt, must not give other."""
    cls = automatic_class(
        kind="mutual_fund", name=name, category="Fund of Funds Scheme (Domestic)",
        sub_category="Fund of Funds Scheme (Domestic)",
    )
    assert (cls.before, cls.from_fy2025) == (SPECIFIED_MF, SPECIFIED_MF), name
    assert (cls.before_source, cls.from_fy2025_source) == (SOURCE_GUESS, SOURCE_GUESS), name


def test_passive_fof_that_names_equity_keeps_other_from_april_2025() -> None:
    cls = automatic_class(
        kind="mutual_fund",
        name="Motilal Oswal Diversified Equity Flexicap Passive Fund of Funds",
        category="Other Scheme",
        sub_category="FoF Domestic",
    )
    assert (cls.before, cls.from_fy2025) == (SPECIFIED_MF, OTHER)
    assert (cls.before_source, cls.from_fy2025_source) == (SOURCE_GUESS, SOURCE_GUESS)


def test_single_etf_fof_has_a_source_for_each_period() -> None:
    """Decision 1: guessed specified before 1 Apr 2025, settled equity-oriented from then on."""
    cls = automatic_class(
        kind="mutual_fund", name="Quantum Nifty 50 ETF FOF", category="Other Scheme",
        sub_category="FoF Domestic",
    )
    assert (cls.before, cls.before_source) == (SPECIFIED_MF, SOURCE_GUESS)
    assert (cls.from_fy2025, cls.from_fy2025_source) == (EQUITY_ORIENTED, SOURCE_AMFI)


def test_ratio_class_note_matches_the_classes_it_gives(monkeypatch: pytest.MonkeyPatch) -> None:
    low = automatic_class(
        kind="etf",
        name="Sample Nifty 50 Plus 8-13 Yr G-Sec 30:70 Index Fund",
        category="Index Funds",
        sub_category="Hybrid Fund",
    )
    assert (low.before, low.from_fy2025) == (SPECIFIED_MF, SPECIFIED_MF)
    assert "neither equity-oriented nor mostly debt" not in low.note
    assert "specified" in low.note.lower() and "both periods" in low.note.lower()

    mid = automatic_class(
        kind="etf",
        name="Sample Nifty 50 Plus 8-13 Yr G-Sec 50:50 Index Fund",
        category="Index Funds",
        sub_category="Hybrid Fund",
    )
    assert (mid.before, mid.from_fy2025) == (OTHER, OTHER)
    assert "neither equity-oriented nor specified" in mid.note.lower()


def test_equity_metadata_uses_the_ist_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """At 20:00 UTC on 31 Mar it is already 1 Apr in IST, so the new period's class applies."""
    from datetime import UTC, datetime

    from chavanni.core import clock
    from chavanni.core.feeds import equity_metadata

    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2025, 3, 31, 20, 0, tzinfo=UTC))

    class FakeDate:
        @staticmethod
        def today():
            return date(2025, 3, 31)

    monkeypatch.setattr(equity_metadata, "date", FakeDate, raising=False)
    assert (
        equity_metadata._is_equity_oriented_etf(
            "Quantum Nifty 50 ETF FOF", None, "Other Scheme", "FoF Domestic"
        )
        is True
    )


def test_a_gold_fund_is_never_called_debt_in_the_allocation() -> None:
    from chavanni.core.ledger.models import classify_asset_label

    assert (
        classify_asset_label(
            kind="mutual_fund", scheme_basis="specified_mf", name="Sample Gold Fund", guessed=False
        )
        == "Gold & SGB"
    )
    assert (
        classify_asset_label(
            kind="mutual_fund", scheme_basis="specified_mf", name="Sample Silver Fund", guessed=False
        )
        == "Gold & SGB"
    )
