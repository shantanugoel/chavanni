"""Schwab brokerage and Equity Awards files. Every row and figure here is made up."""

from __future__ import annotations

import csv
import io
import json
import logging
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.file_guidance import UnknownFileError
from chavanni.core.ingest.models import IngestionError, ParsedStatement
from chavanni.core.ingest.parsers import csv_guard, schwab
from chavanni.core.ingest.parsers.interface import detect
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ingest.pipeline.reread import commit_reread_import, reread_import_preview
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.reported_sales import unheld_dividends
from chavanni.core.pans import pan_ids
from chavanni.core.settings import set_app_settings
from chavanni.core.tax.residency import set_tax_residency
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.ingest.test_etrade_stock_plan import make_benefit_history_xlsx, make_gl_expanded_xlsx

D = Decimal
PAN = "ABCDE1234F"
TEMPLATE = Path(__file__).parents[2] / "frontend/src/assets/chavanni_import_template.csv"
AWARDS_NAME = "EquityAwardsCenter_Transactions_20250601.csv"
BROKERAGE_NAME = "Individual_XXX123_Transactions_20250601.csv"
AWARD_HEADINGS = [
    "Date", "Action", "Symbol", "Description", "Quantity", "FeesAndCommissions",
    "DisbursementElection", "Amount",
]
SALE_HEADINGS = [
    "Type", "Shares", "SalePrice", "SubscriptionDate", "SubscriptionFairMarketValue",
    "PurchaseDate", "PurchasePrice", "PurchaseFairMarketValue", "DispositionType", "GrantId",
    "VestDate", "VestFairMarketValue", "GrossProceeds",
]
BROKERAGE_HEADINGS = [
    "Date", "Action", "Symbol", "Description", "Quantity", "Price", "Fees & Comm", "Amount",
]


def _csv(headings: list[str], rows: list[dict[str, str]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\n")
    writer.writerow(headings)
    for row in rows:
        assert set(row) <= set(headings), row
        writer.writerow([row.get(h, "") for h in headings])
    return out.getvalue().encode()


def award_row(day: str, action: str, amount: str = "", *, symbol: str = "ACME", **more: str) -> dict[str, str]:
    return {"Date": day, "Action": action, "Symbol": symbol, "Amount": amount, **more}


def sold_lot(
    shares: str, proceeds: str, *, vested: str = "01/25/2021", grant: str = "C000001",
    price: str = "$100.0000", kind: str = "RS",
) -> dict[str, str]:
    return {
        "Type": kind, "Shares": shares, "SalePrice": price, "GrantId": grant, "VestDate": vested,
        "VestFairMarketValue": "$80.0000", "GrossProceeds": proceeds,
    }


def award_sale(
    day: str = "05/06/2025", *lots: dict[str, str], quantity: str = "12.5",
    amount: str = "$1,249.90", fees: str = "$0.10",
) -> list[dict[str, str]]:
    """A sale and the lines below it. By default 12.5 shares at $100, all from one 2021 vest."""
    parent = award_row(
        day, "Sale", amount, Description="Share Sale", Quantity=quantity, FeesAndCommissions=fees,
        DisbursementElection="Journal",
    )
    return [parent, *(lots or (sold_lot("2.5", "$250.00"), sold_lot("10", "$1,000.00")))]


def awards_csv(rows: list[dict[str, str]], headings: list[str] | None = None) -> bytes:
    wide = any(set(row) - set(AWARD_HEADINGS) for row in rows)
    extra = [h for row in rows for h in row if h not in (*AWARD_HEADINGS, *SALE_HEADINGS)]
    default = AWARD_HEADINGS + (SALE_HEADINGS if wide else []) + list(dict.fromkeys(extra))
    return _csv(headings or default, rows)


def trade(
    day: str, action: str, quantity: str = "", price: str = "", amount: str = "", *,
    symbol: str = "EXFD", fees: str = "", description: str = "EXAMPLE FUND",
) -> dict[str, str]:
    return {
        "Date": day, "Action": action, "Symbol": symbol, "Description": description,
        "Quantity": quantity, "Price": price, "Fees & Comm": fees, "Amount": amount,
    }


def brokerage_csv(rows: list[dict[str, str]], headings: list[str] | None = None) -> bytes:
    return _csv(headings or BROKERAGE_HEADINGS, rows)


def sample_awards() -> bytes:
    return awards_csv(
        [
            *award_sale(),
            award_row("03/20/2025", "Journal", "-$7.50", Description="Journal To Account ...123"),
            award_row("03/17/2025", "Tax Withholding", "-$2.50", Description="Debit"),
            award_row("03/17/2025", "Dividend", "$10.00", Description="Credit"),
        ]
    )


def sample_brokerage() -> bytes:
    return brokerage_csv(
        [
            trade("05/20/2025", "Credit Interest", amount="$1.20", symbol="", description="SCHWAB1 INT"),
            trade("05/07/2025", "Sell", "1", "$110.00", "$109.95", fees="$0.05"),
            trade("04/16/2025 as of 04/15/2025", "Stock Split", "40", "$25.00", symbol="XMPL"),
            trade("03/31/2025", "Reinvest Shares", "0.075", "$100.00", "-$7.50"),
            trade("03/28/2025", "NRA Tax Adj", amount="-$2.50"),
            trade("03/28/2025", "Reinvest Dividend", amount="$10.00"),
            trade("02/03/2025", "Buy", "3", "$98.00", "-$294.00"),
        ]
    )


class Files:
    """A temporary ledger that files are imported into."""

    def __init__(self, tmp_path: Path) -> None:
        self.cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
        self.cfg.ensure_dirs()
        migrate(self.cfg.db_path)
        self.conn = connect_rw(self.cfg.db_path)

    def preview(self, raw: bytes, name: str | None = None, **more: Any):
        return preview_import(self.conn, raw, name or self.name_of(raw), **more)

    @staticmethod
    def name_of(raw: bytes) -> str:
        return AWARDS_NAME if b"FeesAndCommissions" in raw else BROKERAGE_NAME

    def add(self, raw: bytes, name: str | None = None, *, answer: str = "skip", prev: Any = None, **more: Any):
        prev = prev or self.preview(raw, name)
        return commit_import(
            self.conn, self.cfg, prev, raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            conflict_resolutions={d.row_index: answer for d in prev.diff_events if d.status == "conflict"},
            **more,
        )

    def events(self, *types: str) -> list[tuple[Any, ...]]:
        return [
            (a.external_id, ev.event_type, inst.ticker, ev.trade_date.isoformat(), ev.quantity,
             ev.raw_amount, ev.raw_fees)
            for ledger in [load_ledger(self.conn)]
            for ev in sorted(ledger.events, key=lambda e: (e.trade_date, e.event_type, e.account_id, e.quantity))
            for a, inst in [(ledger.accounts[ev.account_id], ledger.instruments[ev.instrument_id])]
            if not types or ev.event_type in types
        ]

    def held(self) -> dict[tuple[str, str], Decimal]:
        ledger = load_ledger(self.conn)
        out: dict[tuple[str, str], Decimal] = {}
        for lot in replay_lots(ledger).open_lots:
            key = (
                ledger.accounts[lot.account_id].external_id,
                ledger.instruments[lot.instrument_id].ticker or "",
            )
            out[key] = out.get(key, D(0)) + lot.remaining_units
        return out


@pytest.fixture
def files(tmp_path: Path):
    found = Files(tmp_path)
    yield found
    found.conn.close()


def parse(raw: bytes) -> ParsedStatement:
    name = AWARDS_NAME if b"FeesAndCommissions" in raw else BROKERAGE_NAME
    assert detect(raw, "renamed.csv").parser == "schwab"
    return schwab.parse_schwab(raw, name)


def not_added(parsed: ParsedStatement) -> list[str]:
    return parsed.source_facts.get("rows_not_added", [])


# --- Trades, dividends and tax ---------------------------------------------------------------------


def test_each_kind_of_row_becomes_one_event_or_a_named_line() -> None:
    awards, brokerage = parse(sample_awards()), parse(sample_brokerage())
    assert [(e.event_type, e.trade_date.isoformat(), e.quantity, e.amount, e.fees) for e in awards.events] == [
        ("SELL", "2025-05-06", D("12.5"), D("1250.00"), D("0.10")),
        ("DIVIDEND", "2025-03-17", D(0), D("10.00"), D(0)),
    ]
    assert awards.events[1].detail == {
        "foreign_tax_withheld": "2.5",
        "dividend_tax_date": "2025-03-17",
        "dividend_tax_country": "US",
    }
    assert not not_added(awards)
    assert any(note.startswith("Skipped 1 Journal row") for note in awards.info_notes)
    # Reinvested shares take their own row's date and amount, not the dividend's.
    assert [(e.event_type, e.trade_date.isoformat(), e.quantity, e.price, e.amount) for e in brokerage.events] == [
        ("BUY", "2025-02-03", D(3), D(98), D(294)),
        ("BUY", "2025-03-31", D("0.075"), D(100), D("7.50")),
        ("SELL", "2025-05-07", D(1), D(110), D("110.00")),
        ("DIVIDEND", "2025-03-28", D(0), D(0), D("10.00")),
    ]
    split, interest = not_added(brokerage)
    assert split.startswith("2025-04-15 Stock Split XMPL, 40 shares was not added.")
    assert "Credit Interest of $1.20" in interest


def test_a_sale_never_opens_a_lot_from_the_vests_it_names() -> None:
    (sale,) = [e for e in parse(sample_awards()).events if e.event_type == "SELL"]
    assert not {"rsu_vest_key", "linked_vest_key", "vest_date", "trade_id"} & set(sale.detail)
    assert sale.detail["schwab_lots"][0] == {
        "grant": "C000001", "vest_date": "2021-01-25", "vest_price": "80", "shares": "2.5",
        "proceeds": "250",
    }


@pytest.mark.parametrize(
    ("rows", "why"),
    [
        (award_sale()[:1], "doesn't say which vests"),
        (award_sale("05/06/2025", sold_lot("2", "$200.00"), sold_lot("10", "$1,000.00")), "don't add up to its quantity"),
        (
            award_sale("05/06/2025", sold_lot("2.5", "$250.00", kind="ESPP"), sold_lot("10", "$1,000.00")),
            "isn't only restricted stock",
        ),
        (
            award_sale("05/06/2025", sold_lot("12.5", "$1,250.00", vested="13/45/2021")),
            "date can't be read",
        ),
        (
            award_sale("05/06/2025", sold_lot("12.5", "$1,250.00", vested="05/07/2025")),
            "vest date is after the sale",
        ),
        (award_sale(amount="$1,248.90"), "proceeds of its vests don't add up"),
        (
            award_sale("05/06/2025", sold_lot("12.5", "$1,240.00"), amount="$1,239.90"),
            "don't agree",
        ),
    ],
)
def test_a_sale_whose_lots_do_not_prove_it_is_left_out_whole(rows: list[dict[str, str]], why: str) -> None:
    parsed = parse(awards_csv(rows, AWARD_HEADINGS + SALE_HEADINGS))
    assert parsed.events == []
    (line,) = not_added(parsed)
    assert line.startswith("2025-05-06 Sale ACME, 12.5 shares was not added") and why in line


def test_a_detail_line_without_its_sale_is_named() -> None:
    rows = [sold_lot("1", "$100.00"), award_row("03/17/2025", "Dividend", "$10.00"), sold_lot("1", "$100.00")]
    parsed = parse(awards_csv(rows))
    assert [e.event_type for e in parsed.events] == ["DIVIDEND"]
    assert [line.split(" was")[0] for line in not_added(parsed)] == ["Line 2", "Line 4"]


def test_columns_in_any_order_read_the_same() -> None:
    headings = AWARD_HEADINGS + SALE_HEADINGS
    mixed = [h for pair in zip(headings[::2], headings[1::2] + ["Unknown"], strict=True) for h in reversed(pair)]
    rows = [*award_sale(), award_row("03/17/2025", "Dividend", "$10.00")]
    plain, shuffled = parse(awards_csv(rows)), parse(awards_csv(rows, mixed))
    assert shuffled.events == plain.events
    assert "This file has 1 column that Chavanni doesn't use." in shuffled.info_notes


@pytest.mark.parametrize(
    ("amount", "added"), [("$99.95", True), ("$99.94", True), ("$89.95", False)]
)
def test_quantity_times_price_must_be_the_gross_amount(amount: str, added: bool) -> None:
    parsed = parse(brokerage_csv([trade("05/06/2025", "Sell", "2", "$50.00", amount, fees="$0.05")]))
    assert [e.amount for e in parsed.events] == ([D(amount.strip("$")) + D("0.05")] if added else [])
    assert bool(not_added(parsed)) is not added


@pytest.mark.parametrize(
    "cells",
    [
        {"quantity": "1e3"}, {"quantity": "1,23"}, {"quantity": "-2"}, {"quantity": "0"},
        {"quantity": "9" * 11}, {"quantity": ""}, {"price": "($50)"}, {"price": "NaN"},
        {"amount": "$-100.00"}, {"amount": "$100.00"}, {"amount": ""}, {"fees": "-$1.00"},
        {"day": "2025-05-06"}, {"day": "02/30/2025"}, {"day": "01/01/2999"}, {"symbol": ""},
        {"symbol": "XMPL 06/20/2025 100.00 C"},
    ],
)
def test_a_cell_that_cannot_be_read_strictly_leaves_its_row_out(cells: dict[str, str]) -> None:
    good = {"day": "05/06/2025", "action": "Buy", "quantity": "2", "price": "$50.00", "amount": "-$100.00"}
    parsed = parse(brokerage_csv([trade(**{**good, **cells}), trade(**good)]))  # type: ignore[arg-type]
    assert len(parsed.events) == 1
    assert len(not_added(parsed)) == 1


def test_a_date_with_as_of_uses_the_effective_day() -> None:
    raw = brokerage_csv([trade("06/16/2025 as of 06/13/2025", "Buy", "2", "$50.00", "-$100.00")])
    (event,) = parse(raw).events
    assert (event.trade_date.isoformat(), event.detail["posted_date"]) == ("2025-06-13", "2025-06-16")


def test_dividends_seen_only_in_public_samples_are_added_with_their_tax() -> None:
    rows = []
    for symbol, action in (("AAA", "Cash Dividend"), ("BBB", "Qualified Dividend"), ("CCC", "Non-Qualified Div")):
        rows += [
            trade("03/28/2025", action, amount="$10.00", symbol=symbol),
            trade("03/28/2025", "NRA Tax Adj", amount="-$2.50", symbol=symbol),
        ]
    parsed = parse(brokerage_csv(rows))
    assert [e.detail["foreign_tax_withheld"] for e in parsed.events] == ["2.5"] * 3


@pytest.mark.parametrize(
    ("dividends", "taxes", "expected"),
    [
        (["10.00", "20.00"], [], [None, None]),
        (["10.00", "20.00"], ["5.00", "2.50"], ["2.5", "5"]),
        (["10.00", "20.00"], ["2.50"], []),
        (["10.00", "20.00"], ["2.50", "2.50"], []),
        (["10.00"], ["1.00", "1.50"], ["2.5"]),
    ],
)
def test_tax_goes_to_a_dividend_only_when_one_reading_fits(
    dividends: list[str], taxes: list[str], expected: list[str | None]
) -> None:
    parsed = parse(
        brokerage_csv(
            [trade("03/28/2025", "Cash Dividend", amount=f"${d}") for d in dividends]
            + [trade("03/28/2025", "NRA Tax Adj", amount=f"-${t}") for t in taxes]
        )
    )
    by_amount = sorted(parsed.events, key=lambda e: e.amount)
    assert [e.detail.get("foreign_tax_withheld") for e in by_amount] == expected
    assert len(not_added(parsed)) == (0 if expected else len(dividends) + len(taxes))


@pytest.mark.parametrize(("tax", "kept"), [("3.00", "3"), ("3.50", None)])
def test_awards_tax_above_the_dividend_rate_may_be_salary_tax(tax: str, kept: str | None) -> None:
    parsed = parse(
        awards_csv(
            [award_row("03/17/2025", "Tax Withholding", f"-${tax}"), award_row("03/17/2025", "Dividend", "$10.00")]
        )
    )
    (dividend,) = parsed.events
    assert dividend.detail.get("foreign_tax_withheld") == kept
    assert len(not_added(parsed)) == (0 if kept else 1)


def test_a_special_or_prior_year_dividend_is_held_out_with_its_tax() -> None:
    parsed = parse(
        brokerage_csv(
            [
                trade("03/28/2025", "Special Dividend", amount="$10.00", symbol="AAA"),
                trade("03/28/2025", "NRA Tax Adj", amount="-$2.50", symbol="AAA"),
                trade("03/28/2025", "Pr Yr Cash Div", amount="$10.00", symbol="BBB"),
                trade("03/28/2025", "NRA Tax Adj", amount="-$1.00", symbol="CCC"),
            ]
        )
    )
    assert parsed.events == []
    special, tax, prior, orphan = sorted(not_added(parsed), key=lambda t: t.split(" was")[0].split()[-1])
    assert "Special Dividend AAA" in special and "the tax taken from it" in special
    assert "NRA Tax Adj AAA" in tax and "tax on a dividend that was not added" in tax
    assert "Pr Yr Cash Div BBB" in prior
    assert "NRA Tax Adj CCC" in orphan and "no dividend of that share and date" in orphan


@pytest.mark.parametrize(
    "bad",
    [
        trade("03/28/2025", "NRA Tax Adj", amount="$2.50"),
        trade("03/28/2025", "NRA Tax Adj", amount="-$2.5O"),
        trade("03/28/2025", "NRA Tax Adj", "1", amount="-$2.50"),
        trade("03/28/2025", "Qualified Dividend", amount="-$10.00"),
        trade("03/28/2025", "Special Dividend", "2", amount="$10.00"),
    ],
)
def test_a_row_that_cannot_be_used_holds_out_that_shares_whole_day(bad: dict[str, str]) -> None:
    parsed = parse(
        brokerage_csv(
            [
                trade("03/28/2025", "Qualified Dividend", amount="$10.00"),
                trade("03/28/2025", "NRA Tax Adj", amount="-$2.50"),
                bad,
                trade("03/28/2025", "NRA Tax Adj", amount="-$1.50"),
                trade("03/28/2025", "Qualified Dividend", amount="$4.00", symbol="XMPL"),
                trade("06/27/2025", "Qualified Dividend", amount="$5.00"),
            ]
        )
    )
    assert sorted((e.instrument_key, e.amount) for e in parsed.events) == [
        ("EQUITY:EXFD", D(5)), ("EQUITY:XMPL", D(4)),
    ]
    lines = not_added(parsed)
    assert len(lines) == 4 and all(line.startswith("2025-03-28 ") and "EXFD" in line for line in lines)


@pytest.mark.parametrize(
    "bad",
    [
        award_row("03/17/2025", "Tax Withholding", "$2.50"),
        award_row("03/17/2025", "Tax Reversal", "$2.50"),
        award_row("03/17/2025", "Dividend", ""),
    ],
)
def test_an_awards_row_that_cannot_be_used_holds_out_the_whole_day(bad: dict[str, str]) -> None:
    good = [award_row("03/17/2025", "Tax Withholding", "-$2.50"), award_row("03/17/2025", "Dividend", "$10.00")]
    parsed = parse(awards_csv([good[0], bad, good[1]]))
    assert parsed.events == []
    assert len(not_added(parsed)) == 3


@pytest.mark.parametrize(
    ("bad", "added"),
    [
        # The symbol says which share, the date says which day, and with neither it may be any.
        ({"day": "3/28/25"}, [("EXFD", 4)]),
        ({"day": "03/28/2999"}, [("EXFD", 4)]),
        ({"day": "03/28/2025", "symbol": "EX FD"}, [("XMPL", 5)]),
        ({"day": "3/28/25", "symbol": "EX FD"}, []),
    ],
)
@pytest.mark.parametrize("action", ["NRA Tax Adj", "Qualified Dividend"])
def test_a_row_with_an_unreadable_date_or_symbol_holds_out_all_it_could_belong_to(
    bad: dict[str, str], added: list[tuple[str, int]], action: str
) -> None:
    amount = "-$1.50" if action == "NRA Tax Adj" else "$1.50"
    parsed = parse(
        brokerage_csv(
            [
                trade("03/28/2025", "Qualified Dividend", amount="$10.00", symbol="XMPL"),
                trade("03/28/2025", "NRA Tax Adj", amount="-$2.50", symbol="XMPL"),
                trade("06/27/2025", "Qualified Dividend", amount="$5.00", symbol="XMPL"),
                trade("03/28/2025", "Qualified Dividend", amount="$4.00"),
                trade(**{"action": action, "amount": amount, "symbol": "XMPL", **bad}),
            ]
        )
    )
    assert [(e.instrument_key.split(":")[1], e.amount) for e in parsed.events] == added
    held = [line for line in not_added(parsed) if "belong with it" in line or "It is tax" in line]
    assert len(parsed.events) + len(held) == 4
    assert len(not_added(parsed)) == len(held) + 1


def test_tax_without_a_symbol_is_totalled_beside_the_interest() -> None:
    parsed = parse(
        brokerage_csv(
            [
                trade("06/11/2025", "Credit Interest", amount="$1.20", symbol=""),
                trade("06/11/2025", "NRA Tax Adj", amount="-$0.30", symbol=""),
                trade("06/10/2025", "Credit Interest", amount="$0.80", symbol=""),
                trade("06/10/2025", "NRA Tax Adj", amount="-$0.20", symbol=""),
                trade("06/09/2025", "NRA Tax Adj", amount="$0.10", symbol=""),
            ]
        )
    )
    refund, totals = not_added(parsed)
    assert "2025-06-09 NRA Tax Adj" in refund
    assert "$2.00 in total" in totals and "$0.50 in total" in totals
    assert totals in parsed.info_notes


# --- Rows that are held out ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "quantity", "advice"),
    [
        ("Stock Split", "40", "added 40 shares for a split. Record the split for ACME with the ratio"),
        ("Stock Plan Activity", "5", "exactly 5 shares in this account"),
        ("Journal", "5", "Transfer Out"),
        ("Security Transfer", "5", "Transfer Out"),
        ("Journaled Shares", "-5", "Transfer Out"),
        ("Cash In Lieu", "", "sale of the fraction"),
        ("Moon Bonus", "5", "Check it"),
        ("Reverse Split", "-5", "Check it"),
    ],
)
def test_a_brokerage_row_that_needs_a_person_is_held_out_by_name(action: str, quantity: str, advice: str) -> None:
    parsed = parse(
        brokerage_csv([trade("06/16/2025 as of 06/13/2025", action, quantity, symbol="ACME", description="x")])
    )
    assert parsed.events == []
    (line,) = not_added(parsed)
    assert line.startswith(f"2025-06-13 {action} ACME") and advice in line
    assert line in parsed.warnings and line not in parsed.info_notes


@pytest.mark.parametrize(
    ("action", "description", "advice"),
    [
        ("Deposit", "ESPP", "Enter a Buy at the market value"),
        ("Deposit", "Div Reinv", "Enter a Buy for the shares"),
        ("Deposit", "RS", "Add it as an RSU vest"),
        ("Tax Reversal", "Credit", "Correct the tax"),
        ("Adjustment", "Debit", "correction"),
        ("Gift", "", "Transfer Out"),
        ("Quick Sale", "", "Enter the sale"),
        ("Forced Quick Sell", "", "Enter the sale"),
        ("Forced Disbursement", "", "Check it"),
        ("Dividend Reinvested", "", "Enter a Buy"),
        ("Moon Bonus", "", "Check it"),
    ],
)
def test_an_awards_row_that_needs_a_person_is_held_out_by_name(action: str, description: str, advice: str) -> None:
    parsed = parse(awards_csv([award_row("06/13/2025", action, Description=description)]))
    assert parsed.events == []
    (line,) = not_added(parsed)
    assert line.startswith(f"2025-06-13 {action} ACME") and advice in line


def test_one_vest_with_two_rows_is_asked_for_once() -> None:
    rows = [
        award_row("06/16/2025", "Deposit", Description="RS", Quantity="5"),
        {"AwardId": "C000001", "VestDate": "06/13/2025"},
        award_row("06/13/2025", "Lapse", Description="Restricted Stock Lapse", Quantity="8"),
        {"AwardId": "C000001"},
        award_row("06/13/2025", "Lapse", Description="Restricted Stock Lapse", Quantity="8"),
        {"AwardId": "C000002"},
    ]
    lines = not_added(parse(awards_csv(rows)))
    assert sorted(line.split(" was")[0] for line in lines) == [
        "The ACME vest of 2025-06-13 (award C000001)",
        "The ACME vest of 2025-06-13 (award C000002)",
    ]
    assert all("add the vest there instead, once" in line for line in lines)
    assert not any("one vest or more" in line for line in lines)


def test_two_deposits_of_one_vest_are_both_shown() -> None:
    rows = [
        award_row("06/16/2025", "Deposit", Description="RS", Quantity="5"),
        {"AwardId": "C000001", "VestDate": "06/13/2025"},
        award_row("06/16/2025", "Deposit", Description="RS", Quantity="3"),
        {"AwardId": "C000001", "VestDate": "06/13/2025"},
    ]
    (line,) = not_added(parse(awards_csv(rows)))
    assert "Deposit ACME, 5 shares" in line and "Deposit ACME, 3 shares" in line
    assert "one vest or more" in line


def test_only_the_first_twenty_lines_are_shown_before_commit() -> None:
    parsed = parse(brokerage_csv([trade("06/13/2025", f"Moon {n}", "1") for n in range(23)]))
    assert len(not_added(parsed)) == 23
    assert len(parsed.warnings) == 21 and "3 more rows" in parsed.warnings[-1]


def test_card_places_and_other_accounts_never_leave_the_parser(
    files: Files, caplog: pytest.LogCaptureFixture
) -> None:
    secrets = ["Quiet Street Cafe", "...456", "Uncle Bob", "Lakeside Clinic"]
    raw = brokerage_csv(
        [
            trade("05/20/2025", "Visa Purchase", amount="-$5.00", symbol="", description=secrets[0]),
            trade("05/19/2025", "Journal", amount="$5.00", symbol="", description=f"JOURNAL FRM {secrets[1]}"),
            trade("05/18/2025", "Moon Bonus", "1", description=secrets[2]),
            trade("05/17/2025", f"{secrets[3]} — paid: ₹5", "1"),
            trade("05/16/2025", "Buy", "2", "$50.00", "-$100.00"),
        ]
    )
    with caplog.at_level(logging.DEBUG):
        prev = files.preview(raw)
        files.add(raw)
    assert any("unreadable action on line 5" in w for w in prev.warnings)
    stored = "\n".join(files.conn.iterdump())
    for secret in secrets:
        assert secret not in "\n".join(prev.warnings)
        assert secret not in stored
        assert secret not in caplog.text


# --- Which file it is ------------------------------------------------------------------------------


def _equity_details(blank_rows: int) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    for n in range(blank_rows):
        sheet.append([f"Title {n}"])
    sheet.append(["Award Date", "Symbol", "Award ID", "Share Type", "Date Acquired", "Shares", "Available to Sell"])
    sheet.append(["04-03-2020", "ACME", "C000001", "Restricted Stock", "01-25-2021", 20, 13])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("raw", "name", "hint"),
    [
        (_equity_details(0), "EquityDetails.xlsx", "Equity Details"),
        (_equity_details(5), "renamed.xlsx", "Equity Details"),
        (b'"Equity Details"\n\n"Award ID","Share Type","Available to Sell"\n"C1","RS","5"\n', "d.csv", "Equity Details"),
        (b'"Positions for account"\n\n"Symbol","Qty (Quantity)","Price"\n"ACME","5","$1.00"\n', "p.csv", "Positions"),
        (b'"Realized Gain/Loss - Lot Details for Individual"\n"Symbol","Closed Date"\n', "r.csv", "Realized"),
        (b'{"FromDate":"01/01/2025","ToDate":"02/01/2025","Transactions":[]}', "t.json", "Choose CSV"),
        (b'{"FromDate":"01/01/2025","BrokerageTransactions":[]}', "t.json", "Choose CSV"),
        (b"<?xml version='1.0'?><BrokerageTransactions/>", "t.xml", "Choose CSV"),
        (b'"Transactions  for account ...123 as of 01/01/2022"\n"Date","Action"\n', "t.csv", "older layout"),
    ],
)
def test_another_schwab_report_is_refused_with_its_own_guidance(
    files: Files, raw: bytes, name: str, hint: str
) -> None:
    with pytest.raises(UnknownFileError) as refused:
        files.preview(raw, name)
    detail = refused.value.detail()
    assert hint in detail["guidance_note"]
    assert detail["brand"] == "Charles Schwab" and detail["can_match_columns"] is False
    assert "Equity Award Center" in detail["message"]


@pytest.mark.parametrize("heading", ["Quantity", "Amount", "Symbol"])
def test_a_missing_or_repeated_column_refuses_the_file(heading: str) -> None:
    without = [h for h in BROKERAGE_HEADINGS if h != heading]
    row = trade("05/06/2025", "Buy", "2", "$50.00", "-$100.00")
    short = _csv(without, [{k: v for k, v in row.items() if k != heading}])
    for raw, why in ((short, "has no"), (_csv([*BROKERAGE_HEADINGS, heading], [row]), "more than one")):
        with pytest.raises(IngestionError, match=why):
            schwab.parse_schwab(raw, BROKERAGE_NAME)


def test_a_sale_without_its_lot_columns_refuses_the_file() -> None:
    headings = [h for h in AWARD_HEADINGS + SALE_HEADINGS if h != "VestDate"]
    rows = [{k: v for k, v in row.items() if k != "VestDate"} for row in award_sale()]
    with pytest.raises(IngestionError, match="has sales but no"):
        parse(awards_csv(rows, headings))


def test_a_very_large_file_is_refused_before_it_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_args: object) -> None:
        raise AssertionError("read a file above the limit")

    monkeypatch.setattr(schwab, "read_csv_strict", never)
    monkeypatch.setattr(csv_guard, "read_csv_strict", never)
    with pytest.raises(IngestionError, match="larger than 5 MB"):
        schwab.parse_schwab(sample_brokerage() + b"\n" * (5 * 1024 * 1024), BROKERAGE_NAME)


def test_a_very_long_cell_is_refused_without_repeating_it() -> None:
    raw = brokerage_csv([trade("05/06/2025", "Buy", "2", "$50.00", "-$100.00", description="Q" * 301)])
    with pytest.raises(IngestionError, match="more than 300 characters") as refused:
        parse(raw)
    assert "QQQ" not in str(refused.value)


def test_a_renamed_brokerage_file_asks_for_its_account_digits(files: Files) -> None:
    with pytest.raises(IngestionError, match="last 3 digits"):
        files.preview(sample_brokerage(), "download.csv")
    assert files.preview(sample_brokerage(), "Joint-XXX987-Transactions (1).csv").accounts[0].external_id == "BROKERAGE-987"


@pytest.mark.parametrize(
    "name",
    ["Schwab_xxx_2025.csv", "Individual_XXXX1234_Transactions.csv", "Individual_XXX1234.csv",
     "Individual_xxx123.csv", "FOXXX123.csv", "XXX12.csv", "Individual_XXX\u0661\u0662\u0663.csv",
     "Individual_XXX123\u0664.csv"],
)
def test_other_digits_in_the_name_are_not_the_account(name: str) -> None:
    with pytest.raises(IngestionError, match="last 3 digits"):
        schwab.parse_schwab(sample_brokerage(), name)


# --- Importing, again and in any order -------------------------------------------------------------


def test_both_files_give_the_same_ledger_in_either_order(tmp_path: Path) -> None:
    seen = []
    for name, order in (("a", (sample_awards, sample_brokerage)), ("b", (sample_brokerage, sample_awards))):
        found = Files(tmp_path / name)
        for make in order:
            assert found.add(make()).inserted_events
        seen.append((found.events(), found.held()))
        found.conn.close()
    assert seen[0] == seen[1]
    assert seen[0][1] == {("BROKERAGE-123", "EXFD"): D("2.075")}
    assert len(seen[0][0]) == 6


def test_the_same_dividend_in_both_accounts_is_two_dividends(files: Files) -> None:
    files.add(awards_csv([award_row("03/17/2025", "Dividend", "$1.00")]))
    raw = brokerage_csv([trade("03/17/2025", "Cash Dividend", amount="$1.00", symbol="ACME")])
    assert files.preview(raw).conflict_count == 0
    files.add(raw)
    assert len(files.events("DIVIDEND")) == 2


BUY = trade("05/06/2025", "Buy", "2", "$50.00", "-$100.00")
LATER = trade("05/07/2025", "Buy", "1", "$50.00", "-$50.00")


def test_equal_rows_in_one_file_are_separate_trades(files: Files) -> None:
    raw = brokerage_csv([BUY, BUY])
    files.add(raw)
    assert files.held() == {("BROKERAGE-123", "EXFD"): D(4)}
    again = files.preview(brokerage_csv([LATER, BUY, BUY]))
    assert (again.new_count, again.duplicate_count, again.conflict_count) == (1, 2, 0)


def test_equal_award_sales_and_sales_of_other_awards_are_all_kept(files: Files) -> None:
    other = award_sale("05/06/2025", sold_lot("2.5", "$250.00", grant="C000002"), sold_lot("10", "$1,000.00", grant="C000002"))
    raw = awards_csv([*award_sale(), *award_sale(), *other])
    files.add(raw)
    assert [row[4] for row in files.events("SELL")] == [D("12.5")] * 3
    assert files.preview(raw, force_reparse=True).new_count == 0


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_overlapping_files_keep_the_highest_count_of_an_equal_row(files: Files, order: tuple[int, int]) -> None:
    raws = {n: brokerage_csv([LATER] * (n == 2) + [BUY] * n) for n in (1, 2)}
    ids = {n: files.add(raws[n]).import_file_id for n in order}
    assert files.held() == {("BROKERAGE-123", "EXFD"): D(5)}
    reverse_import(files.conn, ids[2])
    assert files.held() == {("BROKERAGE-123", "EXFD"): D(2)}


def test_an_equal_row_added_after_the_preview_is_not_added_twice(files: Files) -> None:
    first, second = brokerage_csv([BUY]), brokerage_csv([LATER, BUY])
    waiting = files.preview(second)
    files.add(first)
    files.add(second, prev=waiting)
    assert files.held() == {("BROKERAGE-123", "EXFD"): D(3)}


def test_undoing_the_other_file_after_skipping_a_conflict_loses_no_trade(files: Files) -> None:
    changed = trade("05/06/2025", "Buy", "3", "$50.00", "-$150.00")
    first = files.add(brokerage_csv([BUY]))
    prev = files.preview(brokerage_csv([LATER, changed]))
    assert prev.conflict_count == 1
    files.add(brokerage_csv([LATER, changed]), prev=prev)
    assert files.held() == {("BROKERAGE-123", "EXFD"): D(3)}
    reverse_import(files.conn, first.import_file_id)
    assert files.held() == {("BROKERAGE-123", "EXFD"): D(4)}


@pytest.mark.parametrize(
    ("first", "later", "saved"),
    [
        (
            [trade("05/06/2025", "Buy", "50", "$10.00", "-$500.00")],
            [trade("05/06/2025", "Buy", "250", "$2.00", "-$500.00")],
            "$500.00)",
        ),
        (
            [trade("03/28/2025", "Cash Dividend", amount="$10.00")],
            [trade("03/28/2025", "NRA Tax Adj", amount="-$2.50"), trade("03/28/2025", "Cash Dividend", amount="$10.00")],
            "$10.00)",
        ),
    ],
)
def test_a_row_that_changed_since_the_last_file_is_asked_about(
    files: Files, first: list[dict[str, str]], later: list[dict[str, str]], saved: str
) -> None:
    files.add(brokerage_csv(first))
    before = files.events()
    raw = brokerage_csv(later)
    assert (files.preview(raw).conflict_count, files.preview(raw).new_count) == (1, 0)
    (asked,) = [d for d in files.preview(raw).diff_events if d.status == "conflict"]
    assert "₹" not in asked.reason
    assert asked.reason.endswith(saved)
    files.add(raw)
    assert files.events() == before


def test_a_trade_saved_in_another_account_is_shown_in_dollars(files: Files) -> None:
    by_hand = _csv(
        ["account", "institution", "pan", "kind", "ticker", "name", "event_type", "trade_date", "quantity", "price", "currency"],
        [
            {
                "account": "HOME", "institution": "Other Broker", "pan": PAN, "kind": "equity",
                "ticker": "EXFD", "name": "EXAMPLE FUND", "event_type": "BUY",
                "trade_date": "2025-05-06", "quantity": "2", "price": "1200", "currency": "USD",
            }
        ],
    )
    files.add(by_hand, "by-hand.csv")
    raw = brokerage_csv([trade("05/06/2025", "Buy", "2", "$1,200.00", "-$2,400.00")])
    owners = {u.account_key: PAN for u in files.preview(raw).unconfirmed_accounts}
    (row,) = files.preview(raw, pan_confirmations=owners).diff_events
    assert row.status == "conflict"
    assert row.reason.startswith("Cross-source match in Other Broker · HOME")
    assert row.reason.endswith("2 units, $2,400.00)")


def test_rows_not_added_stay_listed_after_the_import(files: Files) -> None:
    held_only = brokerage_csv(
        [
            trade("06/13/2025", "Stock Split", "40", "$25.00", symbol="XMPL"),
            trade("06/12/2025", "Buy", "2", "$50.00", "-$1.00"),
            trade("06/11/2025", "Credit Interest", amount="$1.20", symbol=""),
            trade("06/10/2025", "Credit Interest", amount="$0.80", symbol=""),
        ]
    )
    assert files.add(held_only).inserted_events == 0
    session = create_session(files.conn, scope="full")
    client = TestClient(create_app(files.cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(files.cfg), session.session_id)
    (item,) = client.get("/api/imports").json()
    split, bad_buy, interest = sorted(item["rows_not_added"], key=lambda t: ("Stock" not in t, "Buy" not in t))
    assert "Record the split for XMPL" in split
    assert "don't agree" in bad_buy
    assert "$2.00 in total" in interest


def test_reading_the_file_again_changes_nothing(files: Files) -> None:
    done = files.add(brokerage_csv([LATER, BUY, BUY]))
    before = files.events()
    prev, saved, context = reread_import_preview(files.conn, files.cfg, done.import_file_id)
    commit_reread_import(files.conn, files.cfg, prev, saved, context)
    assert files.events() == before


def test_the_saved_file_follows_the_setting(files: Files) -> None:
    with write_tx(files.conn):
        set_app_settings(files.conn, {"keep_statements_enabled": False})
    files.add(sample_brokerage())
    assert not [p for p in files.cfg.imports_dir.rglob("*") if p.is_file()]
    (row,) = files.conn.execute("SELECT content FROM import_commits").fetchall()
    assert "SCHWAB1 INT" not in json.dumps(json.loads(row["content"]))


# --- Entering what the files can't give ------------------------------------------------------------


def _enter(files: Files, account: str, event_type: str, day: str, quantity: str, price: str = "0") -> None:
    """An event entered by hand, through the same route as the form."""
    session = create_session(files.conn, scope="full")
    client = TestClient(create_app(files.cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(files.cfg), session.session_id)
    account_id = files.conn.execute(
        "SELECT id FROM accounts WHERE external_id = ?", (account,)
    ).fetchone()[0]
    body = {
        "pan": PAN, "account_id": account_id, "kind": "equity", "ticker": "ACME", "name": "ACME",
        "event_type": event_type, "trade_date": day, "quantity": quantity, "price": price,
        "amount": str(D(quantity) * D(price)), "currency": "USD",
    }
    made = client.post("/api/manual-events", json=body, headers={"Origin": "https://localhost"})
    assert made.status_code in (200, 201), made.text


def test_the_preview_names_the_vests_a_sale_needs(files: Files) -> None:
    prev = files.preview(sample_awards())
    (request,) = [w for w in prev.warnings if "C000001" in w]
    for fact in ("12.5 shares", "2021-01-25", "$80.00", "isn't in Chavanni yet", "after tax withholding"):
        assert fact in request


def test_a_file_without_a_sale_still_says_vests_are_not_listed(files: Files) -> None:
    prev = files.preview(awards_csv([award_row("03/17/2025", "Dividend", "$10.00")]))
    (note,) = [w for w in prev.warnings if "Equity Details" in w]
    assert "every ACME vest is entered" in note


@pytest.mark.parametrize(("institution", "files_first"), [("Charles Schwab", True), ("charles schwab", False)])
def test_the_csv_template_adds_dollar_vests_to_the_awards_account(
    files: Files, institution: str, files_first: bool
) -> None:
    headings = TEMPLATE.read_text().splitlines()[0].split(",")
    rows = [
        {
            "account": "EQUITY-AWARDS", "institution": institution, "pan": PAN, "kind": "equity",
            "ticker": "ACME", "name": "ACME", "event_type": "RSU_VEST", "trade_date": day,
            "quantity": quantity, "price": "80", "currency": "USD",
        }
        for day, quantity in (("2021-01-25", "13"), ("2022-01-25", "4"))
    ]
    order = [(sample_awards(), None), (_csv(headings, rows), "vests.csv")]
    for raw, name in order if files_first else order[::-1]:
        files.add(raw, name)
    assert files.held() == {("EQUITY-AWARDS", "ACME"): D("4.5")}
    assert files.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
    assert {lot.unit_cost for lot in replay_lots(load_ledger(files.conn, basis="native")).open_lots} == {D(80)}


def test_adding_the_vest_leaves_the_unsold_shares(files: Files) -> None:
    files.add(sample_awards())
    assert files.held() == {}
    _enter(files, "EQUITY-AWARDS", "RSU_VEST", "2021-01-25", "13", "80")
    assert files.held() == {("EQUITY-AWARDS", "ACME"): D("0.5")}


def test_shares_from_the_stock_plan_are_entered_as_the_vest(files: Files) -> None:
    files.add(
        brokerage_csv(
            [
                trade("06/17/2025", "Sell", "2", "$100.00", "$200.00", symbol="ACME"),
                trade("06/16/2025 as of 06/13/2025", "Stock Plan Activity", "5", symbol="ACME"),
            ]
        )
    )
    _enter(files, "BROKERAGE-123", "RSU_VEST", "2025-06-13", "5", "100")
    assert files.held() == {("BROKERAGE-123", "ACME"): D(3)}


@pytest.mark.parametrize("vest_first", [True, False])
def test_shares_moved_to_the_brokerage_keep_their_vest_date_and_price(files: Files, vest_first: bool) -> None:
    files.add(awards_csv([award_row("03/17/2025", "Dividend", "$10.00")]))
    files.add(sample_brokerage())
    steps = [
        ("EQUITY-AWARDS", "RSU_VEST", "2021-01-25", "13", "80"),
        ("EQUITY-AWARDS", "TRANSFER_OUT", "2025-05-01", "13", "0"),
        ("BROKERAGE-123", "TRANSFER_IN", "2025-05-02", "13", "0"),
    ]
    if not vest_first:
        # The old account must hold the shares before they can leave it.
        steps = [steps[2], steps[0], steps[1]]
    for step in steps:
        _enter(files, *step)
    ledger = load_ledger(files.conn, basis="native")
    (lot,) = [lot for lot in replay_lots(ledger).open_lots if ledger.instruments[lot.instrument_id].ticker == "ACME"]
    assert ledger.accounts[lot.account_id].external_id == "BROKERAGE-123"
    assert (lot.acq_date.isoformat(), lot.unit_cost, lot.remaining_units) == ("2021-01-25", D(80), D(13))


def test_a_dividend_on_no_shares_can_be_entered_by_hand_instead(files: Files) -> None:
    raw = sample_awards()
    files.add(raw)
    assert unheld_dividends(load_ledger(files.conn))
    session = create_session(files.conn, scope="full")
    client = TestClient(create_app(files.cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(files.cfg), session.session_id)
    origin = {"Origin": "https://localhost"}
    (row,) = [row for row in client.get("/api/events").json() if row["event_type"] == "DIVIDEND"]
    assert client.delete(f"/api/events/{row['id']}", headers=origin).status_code == 200
    account_id = files.conn.execute("SELECT id FROM accounts").fetchone()[0]
    body = {
        "pan": PAN, "account_id": account_id, "kind": "equity", "ticker": "ACME", "name": "ACME",
        "event_type": "DIVIDEND", "trade_date": "2025-03-17", "quantity": "0", "price": "0",
        "amount": "10.00", "currency": "USD", "foreign_tax_withheld": "2.50",
        "dividend_tax_date": "2025-03-17", "dividend_tax_country": "US",
    }
    assert client.post("/api/manual-events", json=body, headers=origin).status_code == 200
    assert not unheld_dividends(load_ledger(files.conn))

    # The file still has the deleted row. It is named, not added back.
    again = files.preview(raw, force_reparse=True)
    assert again.new_count == 0
    assert "Previously deleted or edited by user" in [d.reason for d in again.diff_events]
    files.add(raw, prev=again)
    assert len(files.events("DIVIDEND")) == 1
    assert not unheld_dividends(load_ledger(files.conn))


# --- One household, two brokers --------------------------------------------------------------------


def test_the_same_share_at_etrade_and_schwab_stays_with_each_person_through_to_the_pack(files: Files) -> None:
    """Bundled SBI rates. Each expected figure was worked out by hand from the dollar amounts."""
    etrade_pan, schwab_pan, fy = PAN, "FGHIJ5678K", "2025-26"
    grant = {"symbol": "ACME", "grant_number": "GR-1"}
    history = make_benefit_history_xlsx(
        rs_rows=[
            {**grant, "record_type": "Grant", "granted_qty": 40, "grant_sellable_qty": 16},
            {**grant, "record_type": "Event", "event_date": "05/16/2022", "event_type": "Shares released", "event_qty": 26},
            {**grant, "record_type": "Event", "event_date": "08/11/2025", "event_type": "Shares sold", "event_qty": 10},
            {**grant, "record_type": "Vest Schedule", "vest_period": "1", "vest_date": "05/16/2022", "released_qty": 40, "released_amount": 0, "total_taxes_paid": 1400},
            {**grant, "record_type": "Tax Withholding", "vest_period": "1", "tax_description": "Fed", "taxable_gain": 4000, "effective_tax_rate": "35%", "withholding_amount": 1400},
        ]
    )
    sales = make_gl_expanded_xlsx(
        [{"symbol": "ACME", "qty": 10, "date_sold": "08/11/2025", "proceeds_per_share": 150, "total_proceeds": 1500, "order_number": "ORD-1"}]
    )

    def add(raw: bytes, name: str, pan: str) -> int:
        preview = files.preview(raw, name)
        owners = {a.account_key: pan for a in preview.unconfirmed_accounts}
        preview = files.preview(raw, name, pan_confirmations=owners)
        return commit_import(files.conn, files.cfg, preview, raw, pan_confirmations=owners).import_file_id

    add(history, "BenefitHistory.xlsx", etrade_pan)
    add(sales, "G&L_Expanded.xlsx", etrade_pan)
    awards = add(sample_awards(), AWARDS_NAME, schwab_pan)
    vest = _csv(
        ["account", "institution", "pan", "kind", "ticker", "name", "event_type", "trade_date", "quantity", "price", "currency"],
        [
            {
                "account": "EQUITY-AWARDS", "institution": "Charles Schwab", "pan": schwab_pan, "kind": "equity",
                "ticker": "ACME", "name": "ACME", "event_type": "RSU_VEST", "trade_date": "2021-01-25",
                "quantity": "13", "price": "80", "currency": "USD",
            }
        ],
    )
    add(vest, "vests.csv", schwab_pan)
    ((share,),) = files.conn.execute("SELECT id FROM instruments WHERE ticker = 'ACME'").fetchall()
    with write_tx(files.conn):
        files.conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency)"
            " VALUES (?, '2025-12-31', 'manual', '162', 'USD')",
            (share,),
        )
    for pan in (etrade_pan, schwab_pan):
        set_tax_residency(files.conn, pan, fy, True)

    session = create_session(files.conn, scope="full")
    client = TestClient(create_app(files.cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(files.cfg), session.session_id)
    ids = pan_ids(files.conn)

    def figures(pan: str) -> tuple[Any, ...]:
        """Gains, then first and closing value, dividends and sale proceeds, on screen and in the pack."""
        params = {"pan_id": ids[pan], "fy": fy}
        gains = client.get("/api/gains", params=params).json()
        sheet = client.get("/api/tax/foreign-worksheets", params=params).json()["assets"]
        screen = (
            [row["gain"] for row in gains["rows"]],
            [
                tuple(row[part]["amount"] for part in ("first", "closing", "dividends", "proceeds"))
                for row in sheet["rows"]
            ],
        )
        with zipfile.ZipFile(io.BytesIO(client.get("/api/tax-pack.zip", params=params).content)) as pack:

            def table(name: str) -> list[dict[str, str]]:
                if name not in pack.namelist():
                    return []
                lines = pack.read(name).decode("utf-8-sig").splitlines()
                return list(csv.DictReader(line for line in lines if not line.startswith("#")))

            packed = (
                [row["Gain"] for row in table("foreign_sales.csv") if row["Row Type"] == "sale"],
                [
                    tuple(row[c] for c in ("First Value", "Closing Value", "Dividends", "Sale Proceeds"))
                    for row in table("schedule_fa.csv")
                    if row["Row"] == "Lot"
                ],
            )
        assert packed == screen
        return screen

    at_etrade = (["54725.00"], [("200070.00", "231906.24", "0.00", "134205.00")])
    at_schwab = (["32514.07"], [("75472.80", "7247.07", "894.70", "111837.50")])
    assert figures(etrade_pan) == at_etrade
    assert figures(schwab_pan) == at_schwab

    # Undoing one person's import and adding it again leaves both as they were.
    reverse_import(files.conn, awards)
    assert figures(etrade_pan) == at_etrade
    assert figures(schwab_pan)[0] == []
    add(sample_awards(), AWARDS_NAME, schwab_pan)
    assert figures(schwab_pan) == at_schwab

    # One person's residency answer never moves the other's figures.
    set_tax_residency(files.conn, etrade_pan, fy, False)
    assert figures(etrade_pan) == ([], [])
    assert figures(schwab_pan) == at_schwab
