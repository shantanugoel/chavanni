"""Schedule FA and foreign tax worksheets.

Prices and rates are made up, so each expected figure can be checked by hand from the test itself.
"""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
from random import Random

import pytest

from chavanni.core import clock
from chavanni.core.analytics.income import compute_income
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds import historical_equity
from chavanni.core.fx import load_fx_store
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.models import Ledger
from chavanni.core.ledger.reported_sales import BenefitHistory, ListedSale
from chavanni.core.settings import create_mcp_token, set_app_settings
from chavanni.core.tax.foreign_assets import (
    ForeignAssetRow,
    ForeignAssetsWorksheet,
    ForeignTaxWorksheet,
    foreign_assets_worksheet,
    foreign_tax_worksheet,
    foreign_worksheets_payload,
    split_paise,
)
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.pack import PACK_FILES, RULES_CSV, TaxPackResult, build_tax_pack
from chavanni.core.us_market_days import is_us_trading_day, last_us_trading_day
from tests.tax.test_foreign_share_tax import PAN_A, PAN_B, Book, _csv_rows, _summary, open_lot_terms

FY = "2025-26"
AFTER = date(2026, 1, 5)
D = Decimal


class AssetBook(Book):
    """Made-up daily closes and rates on top of the foreign share ledger."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self._keys = count(1)
        self.second = self.account(PAN_A)
        self.resident(fy=FY)

    def account(self, pan: str) -> int:
        with write_tx(self.conn):
            return int(
                self.conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                    " VALUES ('broker', 'Other Broker', ?, ?, '2020-01-01')",
                    (f"OTHER-{next(self._keys)}", pan),
                ).lastrowid
            )

    def prices(
        self,
        inst: int,
        price: str,
        start: str = "2024-12-31",
        end: str = "2025-12-31",
        **days: str | None,
    ) -> None:
        """A flat close on every trading day, except `d0203="300"` or None for no close."""
        day, last = date.fromisoformat(start), date.fromisoformat(end)
        with write_tx(self.conn):
            while day <= last:
                close = days.get(f"d{day:%m%d}", price) if day.year == last.year else price
                if is_us_trading_day(day) and close is not None:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, currency)"
                        " VALUES (?, ?, 'yahoo_us', ?, 'USD')",
                        (inst, day.isoformat(), close),
                    )
                day += timedelta(days=1)

    def move(self, inst: int, out: str, into: str, qty: str, **detail: str) -> None:
        self.add(inst, "TRANSFER_OUT", out, qty, "0", detail=dict(detail))
        first = self.accounts[PAN_A]
        self.accounts[PAN_A] = self.second
        try:
            self.add(inst, "TRANSFER_IN", into, qty, "0", detail=dict(detail))
        finally:
            self.accounts[PAN_A] = first

    def assets(
        self, fy: str = FY, as_of: date = AFTER, pan: str = PAN_A
    ) -> ForeignAssetsWorksheet:
        found = self.maybe_assets(fy, as_of, pan)
        assert found is not None
        return found

    def maybe_assets(
        self, fy: str = FY, as_of: date = AFTER, pan: str = PAN_A
    ) -> ForeignAssetsWorksheet | None:
        ledger = self.ledger(as_of)
        native = load_ledger(self.conn, as_of=as_of, basis="native")
        return foreign_assets_worksheet(ledger, native, fy, pan, replay_lots(ledger))

    def assets_pack(self, fy: str = FY, as_of: date = AFTER) -> TaxPackResult:
        ledger = self.ledger(as_of)
        return build_tax_pack(
            ledger=ledger,
            gains=realized_gains(ledger, fy, PAN_A),
            income=compute_income(ledger, fy, pan=PAN_A),
            foreign_assets=self.maybe_assets(fy, as_of),
        )

    def tax(self, fy: str) -> ForeignTaxWorksheet | None:
        return foreign_tax_worksheet(compute_income(self.ledger(), fy, pan=PAN_A))


@pytest.fixture
def book(tmp_path: Path):
    b = AssetBook(tmp_path)
    yield b
    b.conn.close()


def _only(sheet: ForeignAssetsWorksheet) -> ForeignAssetRow:
    [row] = sheet.rows
    return row


def _amounts(row: ForeignAssetRow) -> tuple[Decimal | None, ...]:
    return tuple(
        f.amount for f in (row.first, row.highest, row.closing, row.dividends, row.proceeds)
    )


def _missing(sheet: ForeignAssetsWorksheet) -> dict[str, tuple[str, ...]]:
    return {m.kind: m.columns for m in sheet.missing}


# --- US market days ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("year", "closed"),
    [
        (2021, "0101 0118 0215 0402 0531 0705 0906 1125 1224"),
        (2022, "0117 0221 0415 0530 0620 0704 0905 1124 1226"),
        (2023, "0102 0116 0220 0407 0529 0619 0704 0904 1123 1225"),
        (2025, "0101 0109 0120 0217 0418 0526 0619 0704 0901 1127 1225"),
        (2026, "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225"),
        (2027, "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224"),
    ],
)
def test_weekdays_the_us_market_was_closed(year: int, closed: str) -> None:
    days = (date(year, 1, 1) + timedelta(days=n) for n in range(365))
    found = [f"{d:%m%d}" for d in days if d.weekday() < 5 and not is_us_trading_day(d)]
    assert " ".join(found) == closed


def test_a_saturday_new_year_leaves_the_friday_open() -> None:
    assert is_us_trading_day(date(2021, 12, 31))
    assert is_us_trading_day(date(2027, 12, 31))
    assert is_us_trading_day(date(2021, 6, 18))
    assert last_us_trading_day(date(2022, 1, 2)) == date(2021, 12, 31)


# --- The worked example --------------------------------------------------------------------------


def _worked_example(book: AssetBook) -> int:
    inst = book.share("Example Inc")
    # Closes: $290, $300 on 3 February; after the split $150, $170 on 3 November, $168 on
    # 1 December and $160 on 31 December.
    book.prices(inst, "290", end="2025-06-09", d0203="300")
    book.prices(inst, "150", start="2025-06-10", d1103="170", d1201="168", d1231="160")
    book.split(inst, "2025-06-10")
    for day, rate in {
        "2022-03-15": "76",
        "2023-03-15": "80",
        "2025-02-12": "86.50",
        "2025-08-20": "87",
        "2025-08-22": "87.50",
        "2025-09-15": "88",
        "2025-11-03": "88",
        "2025-12-01": "90.10",
        "2025-12-31": "90",
    }.items():
        book.rate(day, rate)
    book.add(inst, "BUY", "2022-03-15", "4", "90")
    book.add(inst, "BUY", "2023-03-15", "10", "100")
    book.add(inst, "SELL", "2025-02-12", "4", "310")
    book.add(inst, "RSU_VEST", "2025-08-20", "5", "155", detail={"rsu_vest_key": "V1"})
    book.add(inst, "SELL", "2025-08-22", "2", "157", detail={"linked_vest_key": "V1"})
    book.add(inst, "DIVIDEND", "2025-09-15", "0", "0", amount="8.50")
    return inst


def test_each_lot_has_its_own_first_highest_closing_dividend_and_proceeds(book: AssetBook) -> None:
    _worked_example(book)
    sheet = book.assets()
    assert sheet.missing == ()
    sold, held, vest = sheet.rows
    # 4 x 90 x 76; 1,240 x 86.50 on the day it was sold; nothing left; 1,240 x 90.
    assert _amounts(sold) == (D("27360.00"), D("107260.00"), D(0), D(0), D("111600.00"))
    # 1,000 x 80; 20 x 170 x 88, not the higher rupee day 20 x 168 x 90.10; 20 x 160 x 90.
    assert _amounts(held) == (D("80000.00"), D("299200.00"), D("288000.00"), D("665.22"), D(0))
    assert held.highest.on == date(2025, 11, 3)
    # 775 x 87; 785 x 87.50; 3 x 160 x 90; 314 x 90.
    assert _amounts(vest) == (
        D("67425.00"), D("68687.50"), D("43200.00"), D("99.78"), D("28260.00"),
    )
    assert (vest.units_first, vest.units_end) == (D(5), D(3))
    assert sheet.dividends_total.amount == D("765.00")
    assert sheet.proceeds_total.amount == D("139860.00")
    assert sheet.closing_total.amount == D("331200.00")
    # The dividend at its own day's rate: 8.50 x 88 = 748.
    own_day = [p.own_day_amount for r in sheet.rows for p in r.dividend_payments]
    assert sum(a for a in own_day if a is not None) == D("748.00")
    assert (sheet.year_over, sheet.year_confirmed) == (True, True)


def test_a_highest_value_below_another_value_says_why_on_its_row(book: AssetBook) -> None:
    inst = book.share("Example Inc")
    book.prices(inst, "100", d0203="110")
    book.rate("2024-01-15", "80")
    book.rate("2025-02-03", "80")
    book.rate("2025-12-31", "90")
    book.add(inst, "BUY", "2024-01-15", "10", "90")
    row = _only(book.assets())
    # $1,100 x 80 is less than $1,000 x 90.
    assert (row.highest.amount, row.closing.amount) == (D("88000.00"), D("90000.00"))
    note = (
        "The highest value is found in USD and converted at that day's rate, so a later rate can "
        "make another value larger."
    )
    assert row.notes == (note,)
    [listed] = _csv_rows(book.assets_pack(), "schedule_fa.csv")[:1]
    assert note in listed.values()
    shared = foreign_worksheets_payload(FY, book.assets(), None)
    assert shared["assets"]["rows"][0]["notes"] == [note]

    book.rate("2025-02-03", "90")
    assert _only(book.assets()).notes == ()


def test_units_before_a_split_are_not_valued_as_units_after_it(book: AssetBook) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2023-03-15", "10", "100")
    book.split(inst, "2025-06-10")
    book.prices(inst, "100", end="2025-06-09", d0203="300")
    book.prices(inst, "50", start="2025-06-10")
    row = _only(book.assets())
    assert (row.highest.on, row.highest.native) == (date(2025, 2, 3), D("3000.00"))


# --- Which lots are listed -----------------------------------------------------------------------


def test_lots_bought_or_sold_inside_the_year_are_listed(book: AssetBook) -> None:
    for name, buy, sell in (
        ("A early", "2024-05-15", "2025-01-02"),
        ("B inside", "2025-03-03", "2025-05-05"),
        ("C one day", "2025-03-03", "2025-03-03"),
        ("D before", "2024-05-15", "2024-12-31"),
        ("E after", "2026-01-02", None),
    ):
        inst = book.share(name)
        book.prices(inst, "100")
        book.add(inst, "BUY", buy, "2", "100")
        if sell:
            book.add(inst, "SELL", sell, "2", "120")
    sheet = book.assets()
    assert [r.instrument_name for r in sheet.rows] == ["A early", "B inside", "C one day"]
    assert all(r.highest.native == D("240.00") for r in sheet.rows)
    assert all((r.units_end, r.closing.amount) == (D(0), D(0)) for r in sheet.rows)


def test_a_lot_sold_in_parts_keeps_the_units_it_had_on_1_january(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.add(inst, "SELL", "2024-11-15", "4", "90")
    row = _only(book.assets())
    assert (row.units_first, row.first.native) == (D(6), D("480.00"))


def test_a_same_day_move_between_own_accounts_does_not_count_the_shares_twice(
    book: AssetBook,
) -> None:
    inst = book.share()
    book.prices(inst, "100", d0801="150")
    book.add(inst, "BUY", "2024-05-15", "12", "80")
    book.move(inst, "2025-08-01", "2025-08-01", "12")
    row = _only(book.assets())
    assert row.highest.native == D("1800.00")
    assert row.closing.native == D("1200.00")
    assert (row.units_first, row.units_end) == (D(12), D(12))
    assert row.proceeds.amount == D(0)


def test_shares_in_transit_on_31_december_are_still_held(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100", d1231="150")
    book.add(inst, "BUY", "2024-05-15", "12", "80")
    book.move(inst, "2025-12-30", "2026-01-02", "12")
    sheet = book.assets()
    row = _only(sheet)
    assert (row.closing.native, row.highest.native) == (D("1800.00"), D("1800.00"))
    assert sheet.missing == ()
    # Next year they are one holding too, from 1 January.
    book.resident(fy="2026-27")
    book.prices(inst, "150", start="2026-01-01", end="2026-12-31")
    following = _only(book.assets("2026-27", date(2027, 1, 5)))
    assert (following.units_first, following.first.native) == (D(12), D("960.00"))


@pytest.mark.parametrize("arrives", ["2025-12-31", "2026-01-01"])
def test_a_move_on_the_last_day_leaves_the_closing_value(book: AssetBook, arrives: str) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "12", "80")
    book.move(inst, "2025-12-31", arrives, "12")
    assert _only(book.assets()).closing.native == D("1200.00")


def test_a_transfer_out_with_no_match_has_no_closing_or_highest_value(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "12", "80")
    book.move(inst, "2025-12-29", "2026-01-03", "12")
    sheet = book.assets()
    row = _only(sheet)
    assert (row.closing.state, row.highest.state, row.units_end) == ("missing", "missing", None)
    assert row.first.native == D("960.00")
    [missing] = sheet.missing
    assert (missing.kind, missing.dates) == ("transfer", (date(2025, 12, 29),))
    assert sheet.closing_total is not None and sheet.closing_total.amount is None


@pytest.fixture
def moved_out(book: AssetBook) -> int:
    """12 shares that left on 10 June, with nothing to say where they went."""
    inst = book.share(isin="US0000000001")
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "12", "80")
    book.add(inst, "TRANSFER_OUT", "2025-06-10", "12", "0")
    [missing] = book.assets().missing
    assert missing.kind == "transfer"
    return inst


def _add_by_hand(book: AssetBook, inst: int, pan: str, day: str) -> None:
    with book.client() as client:
        added = client.post(
            "/api/manual-events",
            json={
                "pan": pan, "kind": "equity", "currency": "USD", "name": "Example Inc",
                "existing_instrument_id": inst, "isin": "US0000000001",
                "account_institution": "Third Broker", "event_type": "TRANSFER_IN",
                "trade_date": day, "quantity": "12", "price": "0", "amount": "0", "fees": "0",
            },
            headers=HDRS,
        )
    assert added.status_code == 200, added.text


def test_adding_the_transfer_into_ones_own_account_clears_the_prompt(
    book: AssetBook, moved_out: int
) -> None:
    _add_by_hand(book, moved_out, PAN_A, "2025-06-12")
    sheet = book.assets()
    assert sheet.missing == ()
    assert _only(sheet).units_end == D(12)


def test_adding_the_transfer_into_another_persons_account_clears_the_prompt(
    book: AssetBook, moved_out: int
) -> None:
    _add_by_hand(book, moved_out, PAN_B, "2025-06-12")
    sheet = book.assets()
    assert sheet.missing == ()
    row = _only(sheet)
    assert (row.closing.amount, row.highest.native) == (D(0), D("1200.00"))
    assert "2025-06-10" in " ".join(row.notes)


@pytest.mark.parametrize("out_type", ["TRANSFER_OUT", "SWITCH_OUT_MERGER"])
def test_recording_the_merger_instead_of_its_transfers_clears_the_prompt(
    book: AssetBook, january: None, out_type: str
) -> None:
    old, new = book.share(isin="US0000000001"), book.share("New Inc", isin="US0000000002")
    book.prices(old, "100")
    book.prices(new, "200")
    book.add(old, "BUY", "2024-05-15", "12", "80")
    out = book.add(old, out_type, "2025-06-10", "12", "0")
    into = book.add(new, "TRANSFER_IN", "2025-06-10", "6", "0")
    [asked] = [m for m in book.assets().missing if m.kind == "transfer"]
    assert "merger" in asked.what_to_do
    with book.client() as client:
        for event in (out, into):
            gone = client.request(
                "DELETE", f"/api/events/{event}", json={"confirm_shortfall": False}, headers=HDRS
            )
            assert gone.status_code == 200, gone.text
        saved = client.post(
            "/api/corporate-actions",
            json={
                "instrument_id": old, "action_kind": "MERGER", "ex_date": "2025-06-10",
                "ratio_num": "1", "ratio_den": "2", "new_instrument_id": new,
            },
            headers=HDRS,
        )
        assert saved.status_code == 200, saved.text
    sheet = book.assets()
    assert not [m for m in sheet.missing if m.kind == "transfer"]
    rows = {r.instrument_id: r for r in sheet.rows}
    assert rows[old].closing.amount == D(0)
    assert (rows[new].units_end, rows[new].closing.native) == (D(6), D("1200.00"))


def test_shares_given_away_have_a_nil_closing_value(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "12", "80")
    book.add(
        inst, "TRANSFER_OUT", "2025-06-10", "12", "0", detail={"transfer_reason": "gift"}
    )
    sheet = book.assets()
    row = _only(sheet)
    assert (row.closing.amount, row.highest.native) == (D(0), D("1200.00"))
    assert row.proceeds.amount == D(0)
    assert "2025-06-10" in " ".join(row.notes)
    assert sheet.missing == ()


def test_a_reinvested_dividend_is_income_and_a_lot_of_its_own(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.add(inst, "DIVIDEND_REINVEST", "2025-06-12", "0.2", "100")
    old, new = book.assets().rows
    assert (old.dividends.native, new.dividends.native) == (D("20.00"), D(0))
    assert (new.acquired, new.first.native) == (date(2025, 6, 12), D("20.00"))


def test_bonus_shares_ask_for_a_first_value(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.split(inst, "2025-06-10", new="1", old="2", kind="BONUS")
    bought, bonus = book.assets().rows
    assert (bought.first.native, bought.closing.native) == (D("800.00"), D("1000.00"))
    assert (bonus.first.state, bonus.closing.native) == ("missing", D("500.00"))


def test_an_espp_purchase_starts_at_its_market_value(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    detail = {"plan_type": "ESPP", "purchase_date_fmv": "100", "purchase_price": "85"}
    book.add(inst, "BUY", "2024-05-15", "10", "85", detail=detail)
    row = _only(book.assets())
    assert (row.first.native, row.acquired_as) == (D("1000.00"), "ESPP purchase")


def test_an_unknown_purchase_date_or_cost_is_never_a_zero(book: AssetBook) -> None:
    dated, undated = book.share("Dated"), book.share("Undated")
    for inst in (dated, undated):
        book.prices(inst, "100")
    book.add(dated, "OPENING_LOT", "2024-05-15", "10", "0", detail={"cost_known": False})
    book.add(
        undated, "OPENING_LOT", "2025-06-10", "10", "0",
        detail={"cost_known": False, "acquired_known": False},
    )
    known, unknown = book.assets().rows
    assert (known.first.state, known.closing.native) == ("missing", D("1000.00"))
    assert (unknown.acquired, unknown.first.state, unknown.highest.state) == (
        None, "missing", "missing",
    )


def test_etfs_are_listed_with_a_warning_about_the_table(book: AssetBook) -> None:
    inst = book.share("Example ETF", kind="etf")
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    row = _only(book.assets())
    assert row.kind == "fund" and row.closing.native == D("1000.00")
    assert any("A3" in note for note in row.notes)


def test_a_currency_without_rates_is_listed_with_no_figures(book: AssetBook) -> None:
    inst = book.share("Euro SA", currency="EUR")
    book.add(inst, "BUY", "2024-05-15", "10", "80", currency="EUR")
    sheet = book.assets()
    assert _amounts(_only(sheet)) == (None,) * 5
    assert "by_hand" in _missing(sheet)


# --- Prices, rates and dates ---------------------------------------------------------------------


def test_one_missing_day_hides_the_highest_value_and_is_named(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100", d0514=None)
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    sheet = book.assets()
    row = _only(sheet)
    assert (row.highest.state, row.highest.amount) == ("missing", None)
    assert row.closing.native == D("1000.00")
    [missing] = sheet.missing
    assert (missing.kind, missing.columns, missing.dates) == (
        "price", ("highest",), (date(2025, 5, 14),),
    )


def test_only_days_the_lot_was_held_need_a_price(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100", end="2025-02-12")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.add(inst, "SELL", "2025-02-12", "10", "90")
    sheet = book.assets()
    assert _only(sheet).highest.native == D("1000.00")
    assert sheet.missing == ()


def test_closing_value_is_never_an_earlier_days_price(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100", end="2025-12-30")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    row = _only(book.assets(as_of=date(2026, 1, 1)))
    assert (row.closing.state, row.closing.amount) == ("missing", None)


@pytest.mark.parametrize(
    ("year", "traded"), [(2022, date(2022, 12, 30)), (2023, date(2023, 12, 29))]
)
def test_a_weekend_31_december_uses_the_last_close_and_says_so(
    book: AssetBook, year: int, traded: date
) -> None:
    fy = f"{year}-{(year + 1) % 100}"
    book.resident(fy=fy)
    inst = book.share()
    book.prices(inst, "100", start=f"{year - 1}-12-28", end=f"{year}-12-31")
    book.add(inst, "BUY", "2021-05-14", "10", "80")
    sheet = book.assets(fy)
    row = _only(sheet)
    assert (row.closing.native, row.closing.price_date) == (D("1000.00"), traded)
    assert row.closing.on == date(year, 12, 31)
    assert sheet.year_confirmed is False


def test_a_missing_rate_is_listed_and_its_figure_left_unknown(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2019-05-15", "10", "80")
    sheet = book.assets()
    row = _only(sheet)
    assert (row.first.state, row.first.native, row.first.amount) == ("missing", D("800.00"), None)
    [missing] = sheet.missing
    assert (missing.kind, missing.dates) == ("rate", (date(2019, 5, 15),))
    # SBI's published rates start later, so a sync can't bring this one.
    assert "Sync" not in missing.what_to_do and "Settings" in missing.what_to_do
    book.rate("2019-05-15", "69.50")
    assert book.assets().missing == ()


def test_a_missing_rate_a_sync_can_bring_says_so(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    # The first day since SBI's rates start with none within a week before it.
    store = load_fx_store(book.conn)
    day = date(2020, 2, 1)
    while store.lookup("USD", day) is not None:
        day += timedelta(days=1)
    book.add(inst, "BUY", day.isoformat(), "10", "80")
    [missing] = [m for m in book.assets().missing if m.kind == "rate"]
    assert missing.what_to_do.startswith("Sync exchange rates")


def test_an_older_rate_waits_for_a_later_one_before_it_stands_in(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100", start="2027-12-28", end="2027-12-31")
    book.add(inst, "BUY", "2027-12-28", "10", "80")
    book.resident(fy="2027-28")
    book.rate("2027-12-28", "95")
    book.rate("2027-12-29", "96")
    waiting = _only(book.assets("2027-28", date(2028, 1, 1)))
    assert (waiting.closing.state, waiting.closing.amount) == ("missing", None)
    # A rate typed for a later day doesn't show what SBI published for 31 December.
    book.rate("2028-01-03", "97")
    typed = _only(book.assets("2027-28", date(2028, 1, 4)))
    assert (typed.closing.state, typed.closing.amount) == ("missing", None)
    book.rate("2028-01-03", "97", source="sbi_tt_buy")
    settled = _only(book.assets("2027-28", date(2028, 1, 4)))
    assert (settled.closing.rate, settled.closing.rate_date) == (D("96"), date(2027, 12, 29))


@pytest.mark.parametrize(
    ("as_of", "state"),
    [(date(2025, 12, 30), "not_due"), (date(2025, 12, 31), "not_due"), (date(2026, 1, 1), "known")],
)
def test_nothing_that_needs_31_december_shows_before_it_is_over(
    book: AssetBook, as_of: date, state: str
) -> None:
    held, gone = book.share("Held"), book.share("Sold")
    for inst in (held, gone):
        book.prices(inst, "100")
        book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.add(held, "DIVIDEND", "2025-06-12", "0", "0", amount="5")
    book.add(gone, "SELL", "2025-02-12", "10", "90")
    sheet = book.assets(as_of=as_of)
    first, second = sheet.rows
    assert {first.closing.state, first.highest.state, first.dividends.state} == {state}
    assert first.dividends.native == D("5.00")
    assert first.first.state == "known"
    # A lot that is already gone has had its highest day.
    assert (second.highest.native, second.closing.amount) == (D("1000.00"), D(0))
    assert second.proceeds.state == state
    assert sheet.missing == ()


# --- Splitting payments --------------------------------------------------------------------------


def test_split_parts_always_add_up() -> None:
    rng = Random(335)
    for _ in range(500):
        total = D(rng.randint(1, 10**9)) / 100
        weights = [D(rng.randint(1, 10**9)) / 10000 for _ in range(rng.randint(1, 30))]
        parts = split_paise(total, weights)
        assert sum(parts) == total
        whole = sum(weights)
        assert all(abs(p - total * w / whole) < D("0.01") for p, w in zip(parts, weights, strict=True))


def test_a_dividend_goes_to_the_lots_held_the_day_before_in_that_account(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.add(inst, "RSU_VEST", "2025-06-12", "10", "100")
    book.add(inst, "DIVIDEND", "2025-06-12", "0", "0", amount="7")
    old, vest = book.assets().rows
    assert (old.dividends.native, vest.dividends.native) == (D("7.00"), D(0))


def test_a_dividend_paid_after_the_last_sale_is_kept_apart_and_counted(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.rate("2025-12-31", "90")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.add(inst, "SELL", "2025-02-12", "10", "90")
    book.add(inst, "DIVIDEND", "2025-03-10", "0", "0", amount="7")
    sheet = book.assets()
    assert _only(sheet).dividends.amount == D(0)
    [loose] = sheet.untied
    assert (loose.column, loose.figure.amount) == ("dividends", D("630.00"))
    assert sheet.dividends_total.amount == D("630.00")


def test_payments_across_many_lots_add_up_to_the_ledger(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.rate("2025-12-31", "90.37")
    for month in range(1, 8):
        book.add(inst, "BUY", f"2024-0{month}-15", f"{month}.3331", "80")
    book.add(inst, "DIVIDEND", "2025-02-10", "0", "0", amount="13.37")
    book.add(inst, "SELL", "2025-03-10", "17.7717", "0", amount="1777.77")
    book.add(inst, "DIVIDEND", "2025-06-12", "0", "0", amount="0.05")
    sheet = book.assets()
    assert sum(r.dividends.native or 0 for r in sheet.rows) == D("13.42")
    assert sum(r.proceeds.native or 0 for r in sheet.rows) == D("1777.77")
    # 13.37 x 90.37 = 1,208.25; 0.05 x 90.37 = 4.52; 1,777.77 x 90.37 = 160,657.07
    assert sum(r.dividends.amount or 0 for r in sheet.rows) == D("1212.77")
    assert sum(r.proceeds.amount or 0 for r in sheet.rows) == D("160657.07")
    assert sheet.proceeds_total.amount == D("160657.07")


@pytest.mark.parametrize(
    ("amount", "says"),
    [("-4", "delete this row"), ("0", "No amount is recorded"), ("0.001", "No amount is recorded")],
)
def test_a_dividend_without_a_usable_amount_leaves_dividends_unknown(
    book: AssetBook, amount: str, says: str
) -> None:
    inst, other = book.share(), book.share("Sample Corp")
    for share in (inst, other):
        book.prices(share, "100")
        book.add(share, "BUY", "2025-01-02", "10", "80")
        book.add(share, "DIVIDEND", "2025-06-02", "0", "0", amount="10")
    book.rate("2025-12-31", "89.47")
    assert book.assets().dividends_total.amount == D("1789.40")
    book.add(inst, "DIVIDEND", "2025-06-20", "0", "0", amount=amount)

    sheet = book.assets()
    rows = {r.instrument_id: r for r in sheet.rows}
    assert (rows[inst].dividends.state, rows[inst].dividend_payments) == ("missing", ())
    assert rows[inst].closing.state == "known"
    assert rows[other].dividends.amount == D("894.70")
    assert (sheet.dividends_total.state, sheet.dividends_total.amount) == ("missing", None)
    [missing] = sheet.missing
    assert (missing.columns, missing.dates) == (("dividends",), (date(2025, 6, 20),))
    assert says in missing.what_to_do

    ledger = book.ledger(AFTER)
    income = compute_income(ledger, FY, pan=PAN_A)
    [listed] = [e for e in income.events if e.trade_date == date(2025, 6, 20)]
    assert (listed.amount, listed.taxable_amount) == (None, None)
    assert income.quality.state == "incomplete"
    tax = foreign_tax_worksheet(income)
    assert tax is not None
    [group] = tax.rows
    assert (group.income, group.native_income, tax.tax_total) == (None, None, None)
    [left_out] = tax.left_out
    assert "2025-06-20" in left_out and says in left_out
    [item] = [m for m in book.assets_pack().missing if m.kind == "foreign_income"]
    assert says in item.what_to_enter


def test_a_negative_dividend_on_a_share_with_no_lots_is_still_listed(book: AssetBook) -> None:
    inst = book.share()
    book.add(inst, "DIVIDEND", "2025-06-02", "0", "0", amount="10")
    book.add(inst, "DIVIDEND", "2025-06-20", "0", "0", amount="-4")
    sheet = book.assets()
    assert [u.figure.state for u in sheet.untied] == ["missing"]
    assert sheet.dividends_total.amount is None
    assert [m.columns for m in sheet.missing] == [("dividends",)]


def test_a_zero_rupee_dividend_stays_out_of_the_income_report(book: AssetBook) -> None:
    inst = book.share("Indian Ltd", currency="INR")
    for amount in ("0", "-4"):
        book.add(inst, "DIVIDEND", "2025-06-20", "0", "0", amount=amount, currency="INR")
    income = compute_income(book.ledger(AFTER), FY, pan=PAN_A)
    assert (income.events, income.quality.state) == ([], "exact")


def test_correcting_the_original_dividend_as_asked_clears_the_list(
    book: AssetBook, january: None
) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2025-01-02", "10", "80")
    original = book.add(inst, "DIVIDEND", "2025-06-02", "0", "0", amount="10")
    correction = book.add(inst, "DIVIDEND", "2025-06-20", "0", "0", amount="-4")
    with book.client() as client:
        edited = client.patch(f"/api/events/{original}", json={"amount": "6"}, headers=HDRS)
        assert edited.status_code == 200, edited.text
        gone = client.request(
            "DELETE", f"/api/events/{correction}", json={"confirm_shortfall": False}, headers=HDRS
        )
        assert gone.status_code == 200, gone.text
    sheet = book.assets()
    assert sheet.missing == ()
    assert sheet.dividends_total.state == "known"
    assert _only(sheet).dividends.native == D("6.00")


def test_a_sale_with_no_purchase_is_kept_apart_and_asked_about(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.rate("2025-12-31", "90")
    book.add(inst, "BUY", "2024-05-15", "6", "80")
    book.add(inst, "SELL", "2025-02-12", "10", "100")
    sheet = book.assets()
    row = _only(sheet)
    assert (row.proceeds.native, row.highest.native) == (D("600.00"), D("600.00"))
    [loose] = sheet.untied
    assert (loose.column, loose.figure.native) == ("proceeds", D("400.00"))
    assert sheet.proceeds_total.amount == D("90000.00")
    assert "purchase" in _missing(sheet)


# --- Sales that may be missing -------------------------------------------------------------------


def _lists_a_sale(book: AssetBook, inst: int, day: date) -> tuple[BenefitHistory, ...]:
    """E*TRADE lists a sale of 3 shares."""
    return (
        BenefitHistory(
            import_file_id=1,
            account_id=book.accounts[PAN_A],
            read_on=AFTER,
            instrument_ids=(("EXMP", inst),),
            sales=(ListedSale("EXMP", "RS", None, day, D(3)),),
            balances=(),
        ),
    )


def _with_missing_sale(book: AssetBook, inst: int, day: date) -> ForeignAssetsWorksheet:
    """The worksheet when E*TRADE lists a sale of 3 shares the ledger doesn't have."""
    ledger = book.ledger(AFTER)
    native = load_ledger(book.conn, as_of=AFTER, basis="native")
    native.benefit_histories = _lists_a_sale(book, inst, day)
    sheet = foreign_assets_worksheet(ledger, native, FY, PAN_A, replay_lots(ledger))
    assert sheet is not None
    return sheet


@pytest.mark.parametrize(
    ("day", "states"),
    [
        (date(2024, 9, 10), ["missing"] * 5),
        (date(2025, 9, 10), ["known"] + ["missing"] * 4),
        (date(2026, 1, 2), ["known"] * 5),
    ],
)
def test_a_missing_sale_never_leaves_a_confident_closing_value(
    book: AssetBook, day: date, states: list[str]
) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "RSU_VEST", "2024-05-15", "10", "80")
    book.add(inst, "DIVIDEND", "2025-10-10", "0", "0", amount="7")
    sheet = _with_missing_sale(book, inst, day)
    row = _only(sheet)
    found = [f.state for f in (row.first, row.highest, row.closing, row.dividends, row.proceeds)]
    assert found == states
    # The person was still paid this much, whichever lots it was for.
    assert sheet.dividends_total.native is None and sheet.dividends_total.state == "known"


@pytest.mark.parametrize(("listed", "missing"), [("2025-09-10", True), ("2026-01-02", False)])
def test_an_open_lot_has_no_term_once_a_listed_sale_is_missing(
    book: AssetBook, listed: str, missing: bool
) -> None:
    inst = book.share()
    book.add(inst, "RSU_VEST", "2024-05-15", "10", "80")
    today = date(2025, 12, 15)

    def ledger() -> Ledger:
        found = book.ledger(today)
        found.benefit_histories = _lists_a_sale(book, inst, date.fromisoformat(listed))
        return found

    reason = "Earlier sales may not be recorded, so it isn't known which shares are left. See Quality."
    assert open_lot_terms(ledger(), D(8000)) == [(None, reason) if missing else ("STCG", None)]
    sale = book.add(inst, "SELL", today.isoformat(), "10", "100")
    report = realized_gains(ledger(), FY, PAN_A)
    assert [r.term for r in report.rows] == ([] if missing else ["STCG"])
    left_out = [r.reasons for r in report.incomplete_rows if r.sell_event_id == sale]
    assert left_out == ([("earlier_sales_missing",)] if missing else [])


def test_a_lot_gone_before_the_missing_sale_keeps_its_figures(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "RSU_VEST", "2024-05-15", "10", "80")
    book.add(inst, "RSU_VEST", "2024-08-15", "10", "80")
    book.add(inst, "SELL", "2025-02-12", "10", "90")
    gone, held = _with_missing_sale(book, inst, date(2025, 9, 10)).rows
    assert gone.highest.state == "known" and gone.proceeds.native == D("900.00")
    assert held.closing.state == "missing"


def test_a_short_sale_leaves_later_purchases_alone(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "6", "80")
    book.add(inst, "SELL", "2025-02-12", "10", "100")
    book.add(inst, "BUY", "2025-06-10", "5", "100")
    old, new = book.assets().rows
    assert old.proceeds.native == D("600.00")
    assert new.closing.native == D("500.00")


# --- Residency, people and years -----------------------------------------------------------------


def test_figures_need_a_yes_for_the_same_tax_year(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "100")
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    for answer, residency in ((None, "unknown"), (False, "no")):
        book.resident(answer, fy=FY)
        book.resident(True, fy="2026-27")
        sheet = book.assets()
        assert (sheet.residency, sheet.rows, sheet.missing) == (residency, (), ())
        ledger = book.ledger(AFTER)
        payload = foreign_worksheets_payload(
            FY, sheet, foreign_tax_worksheet(compute_income(ledger, FY, pan=PAN_A))
        )
        # A total of 0.00 here would read as "nothing held", which nobody has worked out.
        assert {k: v for k, v in payload["assets"].items() if k.endswith("_total")} == {
            "closing_total": None,
            "dividends_total": None,
            "proceeds_total": None,
        }
        assert payload["tax"] is None


def test_someone_who_sold_out_before_april_is_still_asked(book: AssetBook) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.add(inst, "SELL", "2025-02-12", "10", "90")
    book.resident(None, fy=FY)
    assert book.gains(FY).foreign_tax is None
    assert book.assets().residency == "unknown"


def test_only_this_persons_lots_are_listed(book: AssetBook) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-05-15", "10", "80", pan=PAN_B)
    assert book.maybe_assets() is None
    book.resident(fy=FY, pan=PAN_B)
    assert len(book.assets(pan=PAN_B).rows) == 1


def test_a_rupee_only_ledger_has_no_worksheet(book: AssetBook) -> None:
    inst = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    book.add(inst, "BUY", "2024-05-15", "10", "80", currency="INR")
    assert book.maybe_assets() is None


# --- Foreign tax ---------------------------------------------------------------------------------


def _paid(book: AssetBook, inst: int, day: str, amount: str, **detail: object) -> None:
    book.add(inst, "DIVIDEND", day, "0", "0", amount=amount, detail=detail)


def test_foreign_tax_is_grouped_by_country_and_by_whether_it_is_known(book: AssetBook) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.rate("2025-05-31", "85")
    # Taken in April 2026, but it counts in the dividend's own year.
    book.rate("2026-03-31", "90")
    _paid(book, inst, "2025-06-12", "100", foreign_tax_withheld="25", dividend_tax_country="US")
    _paid(
        book, inst, "2025-06-13", "40", foreign_tax_withheld="10",
        dividend_tax_country="United States", dividend_tax_date="2026-04-02",
    )
    # Nothing withheld is nil in rupees, though SBI's rates don't reach this day.
    _paid(
        book, inst, "2025-06-14", "10", foreign_tax_withheld="0", dividend_tax_country="US",
        dividend_tax_date="2019-07-10",
    )
    _paid(book, inst, "2025-06-15", "20")
    sheet = book.tax(FY)
    assert sheet is not None
    found = [(r.country, r.tax_status, r.dividends, r.income, r.tax) for r in sheet.rows]
    assert found == [
        ("US", "none", 1, D("850.00"), D("0.00")),
        ("US", "taxed", 2, D("11900.00"), D("3025.00")),
        (None, "not_recorded", 1, D("1700.00"), None),
    ]
    assert (sheet.form, sheet.tax_total, sheet.accountant) == ("Form 67", None, None)
    following = book.tax("2026-27")
    assert following is None or following.rows == ()


def test_the_foreign_tax_worksheet_names_each_day_a_rate_is_missing_for(book: AssetBook) -> None:
    inst = book.share()
    book.resident(fy="2026-27")
    # The bundled rates stop before 31 December, so January payments have no rate.
    _paid(
        book, inst, "2027-01-05", "100", foreign_tax_withheld="25", dividend_tax_date="2026-12-10"
    )
    _paid(
        book, inst, "2027-01-06", "40", foreign_tax_withheld="10", dividend_tax_date="2026-12-11"
    )
    first = "Example Inc: Enter the USD exchange rate for 2026-12-31 in Settings."
    second = "Example Inc: Enter the USD exchange rate for 2027-01-31 in Settings."

    def worksheet() -> tuple[ForeignTaxWorksheet, list[str], list[str], dict[str, list[str]]]:
        ledger = book.ledger(date(2027, 2, 15))
        income = compute_income(ledger, "2026-27", pan=PAN_A)
        sheet = foreign_tax_worksheet(income)
        assert sheet is not None
        payload = foreign_worksheets_payload("2026-27", None, sheet)["tax"]
        assert isinstance(payload, dict)
        pack = build_tax_pack(
            ledger=ledger, gains=realized_gains(ledger, "2026-27", PAN_A), income=income
        )
        with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as zf:
            lines = zf.read("foreign_tax.csv").decode().splitlines()
        asked: dict[str, list[str]] = {}
        for item in pack.missing:
            if item.status == "needs_fx_rate":
                asked.setdefault(item.instrument_name, []).append(item.what_to_enter)
        return (
            sheet,
            [n for n in payload["notes"] if "Enter the" in n],
            [line.removeprefix("# ") for line in lines if "Enter the" in line],
            asked,
        )

    # Only the income is unknown: the tax in rupees and the accountant answer stand.
    sheet, shared, filed, _asked = worksheet()
    assert shared == filed == [first]
    [row] = sheet.rows
    assert (row.income, sheet.left_out, sheet.accountant) == (None, (), "not_reached")
    assert sheet.tax_total == row.tax and row.tax is not None and row.tax > 0

    # Tax taken on the same day adds no line; a payment needing another day does.
    _paid(
        book, inst, "2026-06-12", "10", foreign_tax_withheld="1", dividend_tax_date="2027-01-07"
    )
    _paid(
        book, inst, "2027-02-05", "20", foreign_tax_withheld="2", dividend_tax_date="2027-01-07"
    )
    sheet, shared, filed, asked = worksheet()
    assert shared == filed == [first, second]
    assert (sheet.left_out, sheet.tax_total, sheet.accountant) == ((), None, "unknown")
    # The pack's list names both days when the income and its tax wait for different ones.
    assert (
        "Enter the USD exchange rate for 2026-12-31 and 2027-01-31 in Settings."
        in asked["Example Inc"]
    )

    # Settings takes USD rates only, so no other currency is asked for there.
    euro = book.share("Euro SA", currency="EUR")
    book.add(euro, "DIVIDEND", "2027-02-05", "0", "0", amount="5", currency="EUR")
    sheet, _shared, _filed, asked = worksheet()
    [note] = [n for n in sheet.notes if n.startswith("Euro SA")]
    [wanted] = asked["Euro SA"]
    for text in (note, wanted):
        assert "only USD rates are supported" in text and "Settings" not in text


@pytest.mark.parametrize(
    ("withheld", "extra", "accountant"),
    [
        ("999.99", False, "not_reached"),
        ("1000.00", False, "needed"),
        ("999.99", True, "unknown"),
        ("1000.00", True, "needed"),
    ],
)
def test_form_44_needs_an_accountant_from_one_lakh_of_foreign_tax(
    book: AssetBook, withheld: str, extra: bool, accountant: str
) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    book.rate("2026-05-31", "100")
    _paid(
        book, inst, "2026-06-12", "5000", foreign_tax_withheld=withheld, dividend_tax_country="US"
    )
    if extra:
        _paid(book, inst, "2026-06-15", "20")
    book.resident()
    sheet = book.tax("2026-27")
    assert sheet is not None
    assert (sheet.form, sheet.accountant) == ("Form 44", accountant)


def test_tax_on_a_share_with_a_payment_to_correct_cannot_reach_the_accountant_limit(
    book: AssetBook,
) -> None:
    inst = book.share()
    book.resident(True, fy="2026-27")
    book.add(
        inst, "DIVIDEND", "2026-06-02", "0", "0", amount="20000",
        detail={"foreign_tax_withheld": "5000", "dividend_tax_country": "US"},
    )
    certain = book.tax("2026-27")
    assert certain is not None and certain.accountant == "needed"
    book.add(inst, "DIVIDEND", "2026-06-20", "0", "0", amount="-15000")
    unsure = book.tax("2026-27")
    assert unsure is not None
    assert (unsure.accountant, unsure.tax_total, unsure.rows[0].tax) == ("unknown", None, None)


def test_no_foreign_tax_figures_without_a_yes_on_residency(book: AssetBook) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-05-15", "10", "80")
    _paid(book, inst, "2026-06-12", "50", foreign_tax_withheld="5")
    assert book.tax("2026-27") is None


# --- The tax pack, the Web API and MCP -----------------------------------------------------------


def test_pack_has_both_worksheets_with_the_rates_used(book: AssetBook) -> None:
    _worked_example(book)
    pack = book.assets_pack()
    assert {"schedule_fa.csv", "foreign_tax.csv"} <= set(pack.files)
    sheet = book.assets()
    rows = _csv_rows(pack, "schedule_fa.csv")
    assert [(r["First Value"], r["Closing Value"]) for r in rows] == [
        (f"{r.first.amount:.2f}", f"{r.closing.amount:.2f}") for r in sheet.rows
    ]
    assert sum(D(r["Dividends"]) for r in rows) == D("8.50") * 90
    assert {r["Dividends Rate Date"] for r in rows if D(r["Dividends"])} == {"2025-12-31"}
    assert sum(D(r["Dividends At Each Payment Day's Rate"]) for r in rows) == D("8.50") * 88
    assert {r["Evidence"] for r in rows} == {"Not verified"}
    assert rows[0]["Country Code (fill in)"] == ""
    rules = {r["Rule ID"] for r in _csv_rows(pack, RULES_CSV)}
    assert {"schedule_fa_rates", "schedule_fa_income_rate", "schedule_fa_highest_value"} <= rules
    assert "2025-01-01 to 2025-12-31" in _summary(pack)


def test_a_payment_day_without_a_rate_is_named_and_leaves_the_pack_complete(
    book: AssetBook,
) -> None:
    inst = book.share()
    book.resident(fy="2020-21")
    book.prices(inst, "100", start="2019-12-31", end="2020-12-31", d0603="120")
    book.add(inst, "BUY", "2020-02-14", "10", "80")
    # SBI published no rate from 13 May to 1 June 2020, too long to carry one to the 25th.
    _paid(book, inst, "2020-05-25", "10", foreign_tax_withheld="0")

    sheet = book.assets("2020-21")
    row = _only(sheet)
    assert row.dividends.amount is not None and sheet.missing == ()
    assert [p.own_day_amount for p in row.dividend_payments] == [None]
    [note] = [n for n in sheet.notes if "2020-05-25" in n]
    assert note.startswith("Example Inc: ")
    payload = foreign_worksheets_payload("2020-21", sheet, None)["assets"]
    assert isinstance(payload, dict) and note in payload["notes"]
    pack = book.assets_pack("2020-21")
    assert pack.complete and pack.missing == ()
    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as zf:
        assert f"# {note}" in zf.read("schedule_fa.csv").decode()


def test_pack_leaves_a_missing_figure_unknown_and_is_incomplete(book: AssetBook) -> None:
    inst = book.share()
    book.prices(inst, "150", d0603=None)
    book.rate("2025-01-02", "85")
    book.rate("2025-12-31", "90")
    book.add(inst, "BUY", "2025-01-02", "10", "100")
    pack = book.assets_pack()
    [row] = _csv_rows(pack, "schedule_fa.csv")
    assert (row["Highest Value"], row["Closing Value"]) == ("unknown", "135000.00")
    assert not pack.complete
    [item] = [m for m in pack.missing if m.kind == "foreign_assets"]
    assert "2025-06-03" in item.detail


def test_pack_before_31_december_says_not_due_and_asks_for_nothing(book: AssetBook) -> None:
    inst = book.share()
    book.rate("2025-01-02", "85")
    book.add(inst, "BUY", "2025-01-02", "10", "100")
    pack = book.assets_pack(as_of=date(2025, 7, 1))
    [row] = _csv_rows(pack, "schedule_fa.csv")
    assert row["First Value"] == "85000.00"
    assert (row["Highest Value"], row["Closing Value"]) == ("not due yet", "not due yet")
    assert not [m for m in pack.missing if m.kind == "foreign_assets"]


def test_pack_asks_the_residency_question_and_adds_no_worksheet_without_a_yes(
    book: AssetBook,
) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2025-01-02", "10", "100")
    book.resident(None, fy=FY)
    unanswered = book.assets_pack()
    assert "schedule_fa.csv" not in unanswered.files
    assert [m.status for m in unanswered.missing if m.kind == "foreign_assets"] == [
        "needs_residency"
    ]
    book.resident(False, fy=FY)
    no = book.assets_pack()
    assert "schedule_fa.csv" not in no.files
    assert not [m for m in no.missing if m.kind == "foreign_assets"]


def test_pack_without_foreign_shares_has_no_new_files_or_rules(book: AssetBook) -> None:
    inst = book.share("Indian Ltd", currency="INR")
    book.add(inst, "BUY", "2025-01-02", "10", "100", currency="INR")
    pack = book.assets_pack()
    assert set(pack.files) == set(PACK_FILES)
    assert "Schedule FA" not in _summary(pack)


def test_worksheet_text_cannot_break_the_csv_or_show_a_pan(book: AssetBook) -> None:
    inst = book.share(f'=HYPERLINK("x")\n{PAN_B}, Inc')
    book.prices(inst, "150")
    book.rate("2025-01-02", "85")
    book.rate("2025-12-31", "90")
    book.add(inst, "BUY", "2025-01-02", "10", "100")
    book.add(
        inst, "DIVIDEND", "2025-06-02", "0", "0", amount="10",
        detail={"foreign_tax_withheld": "1", "dividend_tax_country": f"=1+1 {PAN_B}"},
    )
    pack = book.assets_pack()
    for name, column in (("schedule_fa.csv", "Instrument"), ("foreign_tax.csv", "Country")):
        [row] = _csv_rows(pack, name)
        assert not row[column].startswith("=")
        assert not any(PAN_B in cell for cell in row.values())


def _pan_id(book: AssetBook, pan: str = PAN_A) -> str:
    return str(book.conn.execute("SELECT pan_id FROM pans WHERE pan = ?", (pan,)).fetchone()[0])


@pytest.fixture
def january(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's clock, a few days after the calendar year closed."""
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 1, 5, 6, tzinfo=UTC))


HDRS = {"Origin": "https://localhost"}


def test_the_tab_api_apps_and_mcp_give_the_same_figures(book: AssetBook, january: None) -> None:
    _worked_example(book)
    params = {"fy": FY, "pan_id": _pan_id(book)}
    with book.client() as client:
        resp = client.get("/api/tax/foreign-worksheets", params=params)
        assert resp.status_code == 200, resp.text
        assert resp.headers["cache-control"] == "no-store"
        tab = resp.json()
        assert client.get("/api/gains", params=params).json()["foreign_worksheets"] is True
        set_app_settings(book.conn, {"mcp_http_enabled": "true"})
        _, _, token = create_mcp_token(book.conn, "Only one", allowed_pan_ids=[params["pan_id"]])
        ext = client.get(
            "/api/ext/foreign-tax-worksheets",
            params={"fy": FY},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert ext.status_code == 200, ext.text
    ledger = book.ledger(AFTER)
    core = foreign_worksheets_payload(
        FY, book.assets(), foreign_tax_worksheet(compute_income(ledger, FY, pan=PAN_A))
    )
    assert tab == core
    app = ext.json()
    assert app.pop("scope") == "******234F"
    assert app["assets"].pop("total_count") == len(tab["assets"]["rows"])
    assert app["assets"].pop("truncated") is False
    assert app == tab


def test_a_family_token_has_to_name_one_person(book: AssetBook) -> None:
    _worked_example(book)
    set_app_settings(book.conn, {"mcp_http_enabled": "true"})
    _, _, token = create_mcp_token(book.conn, "Family")
    with book.client() as client:
        resp = client.get(
            "/api/ext/foreign-tax-worksheets", headers={"Authorization": f"Bearer {token}"}
        )
    assert resp.status_code == 400
    assert "one person" in resp.json()["detail"]


def test_get_missing_prices_asks_only_for_shares_with_missing_days(
    book: AssetBook, january: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[dict[str, object]] = []

    def fake(conn, **kwargs):  # noqa: ANN001, ANN202
        asked.append(kwargs)
        return {"prices_upserted": 1, "failed_tickers": []}

    monkeypatch.setattr(historical_equity, "sync_us_equity_prices", fake)
    holed, whole = book.share("Example Inc"), book.share("Sample Corp")
    with write_tx(book.conn):
        book.conn.execute("UPDATE instruments SET ticker = 'EXMP', exchange = 'NASDAQ'")
    book.prices(holed, "150", d0603=None)
    book.prices(whole, "150")
    for inst in (holed, whole):
        book.add(inst, "BUY", "2025-01-02", "10", "100")
    body = {"fy": FY, "pan_id": _pan_id(book)}
    with book.client() as client:
        got = client.post("/api/tax/foreign-worksheets/prices", json=body, headers=HDRS)
        assert got.status_code == 200, got.text
        assert got.json() == {"asked": 1, "prices_saved": 1, "message": None}
        assert asked == [{"instrument_ids": {holed}, "refetch_history": True}]
        book.prices(holed, "150")
        again = client.post("/api/tax/foreign-worksheets/prices", json=body, headers=HDRS)
        assert again.json()["asked"] == 0
        with write_tx(book.conn):
            book.conn.execute("DELETE FROM prices WHERE as_of = '2025-06-03'")
        set_app_settings(book.conn, {"per_holding_lookups_enabled": "false"})
        off = client.post("/api/tax/foreign-worksheets/prices", json=body, headers=HDRS).json()
        assert off["asked"] == 0
        assert "lookups are off" in off["message"]
    assert len(asked) == 1
    # The daily job isn't held back by this one.
    names = [r[0] for r in book.conn.execute("SELECT job_name FROM job_runs")]
    assert names == ["us-price-history"]
