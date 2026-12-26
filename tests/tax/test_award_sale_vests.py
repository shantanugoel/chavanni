"""Award sales whose file names the vests they sold, when those vests may not be recorded.

The sale here is 12.5 of the 13 shares received from a 2021 vest at $80, sold on 2025-05-06 at $100
with a $0.10 fee. All of it is made up.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.reported_sales import missing_vests
from chavanni.core.rsu import SOLD_AWARD_LOTS_KEY
from tests.tax.test_foreign_assets import AFTER, FY, AssetBook
from tests.tax.test_foreign_share_tax import PAN_A

D = Decimal
VESTED = "2021-01-25"
SOLD = "2025-05-06"


class AwardBook(AssetBook):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.acme = self.share("ACME Corp")
        with write_tx(self.conn):
            self.conn.execute("UPDATE instruments SET ticker = 'ACME' WHERE id = ?", (self.acme,))
        self.prices(self.acme, "100")
        for day in (
            "2019-06-03", VESTED, "2021-01-20", "2021-01-19", "2021-01-30", "2023-01-25", SOLD,
            "2025-06-02", "2025-12-31",
        ):
            self.rate(day, "80")

    def vest(self, day: str = VESTED, qty: str = "13", price: str = "80", **more: object) -> int:
        return self.add(
            self.acme, "RSU_VEST", day, qty, price, detail={"rsu_vest_key": f"V-{day}"}, **more  # type: ignore[arg-type]
        )

    def award_sale(self, day: str = SOLD) -> int:
        return self.add(
            self.acme, "SELL", day, "12.5", "100", fees="0.10",
            detail={
                SOLD_AWARD_LOTS_KEY: [
                    {"grant": "C000001", "vest_date": VESTED, "vest_price": "80",
                     "shares": shares, "proceeds": proceeds}
                    for shares, proceeds in (("2.5", "250"), ("10", "1000"))
                ]
            },
        )

    def in_brokerage(self, event_type: str, day: str, qty: str, price: str, **more: object) -> int:
        first, self.accounts[PAN_A] = self.accounts[PAN_A], self.second
        try:
            return self.add(self.acme, event_type, day, qty, price, **more)  # type: ignore[arg-type]
        finally:
            self.accounts[PAN_A] = first

    def native(self):
        return load_ledger(self.conn, as_of=AFTER, basis="native")

    def request(self) -> str | None:
        """What the award sale asks for, or None when nothing is missing."""
        ledger = self.native()
        found = missing_vests(ledger, replay_lots(ledger))
        assert len(found) <= 1
        return " ".join(found[0].requests()) if found else None

    def cost(self) -> Decimal:
        """The dollar cost of the shares sold."""
        matches = replay_lots(self.native()).closed_matches
        return sum((m.cost_amount for m in matches if m.sell_event_type == "SELL"), D(0))

    def held(self, account: int | None = None) -> dict[tuple[date, Decimal], Decimal]:
        account = self.accounts[PAN_A] if account is None else account
        return {
            (lot.acq_date, lot.unit_cost): lot.remaining_units
            for lot in replay_lots(self.native()).open_lots
            if lot.account_id == account
        }

    def places(self, sale: int) -> dict[str, list[str]]:
        """Each place that explains this sale, with its text."""
        pack, sheet = self.assets_pack(), self.maybe_assets()
        health = build_data_health(self.ledger(AFTER), self.conn, self.cfg, pan=PAN_A)
        rows = self.client().get("/api/events").json()
        return {
            "gains": [r.note or "" for r in self.gains(FY).incomplete_rows if r.sell_event_id == sale],
            "schedule_fa": [
                m.what_to_do for m in (sheet.missing if sheet else ()) if m.kind == "earlier_sales"
            ],
            "pack": [m.what_to_enter for m in pack.missing],
            "quality": [i["detail"] for i in health["items"] if i["code"] == "unmatched_disposal"],
            "transaction": [
                r["note"]
                for row in rows
                if row["id"] == sale
                for r in row["quality"]["reasons"]
                if r["code"] == "unmatched_disposal"
            ],
        }


@pytest.fixture
def book(tmp_path: Path):
    b = AwardBook(tmp_path)
    yield b
    b.conn.close()


def test_a_sale_with_no_vests_on_record_names_the_vest_everywhere(book: AwardBook) -> None:
    sale = book.award_sale()
    request = book.request()
    assert request is not None
    for fact in ("12.5 shares short", "C000001", VESTED, "$80.00", "after tax withholding", "before the split"):
        assert fact in request
    for place, texts in book.places(sale).items():
        assert any(request in text for text in texts), place
    assert book.held() == {}

    book.vest()
    assert book.request() is None
    assert not any(book.places(sale).values())
    assert book.held() == {(date(2021, 1, 25), D(80)): D("0.5")}
    assert book.cost() == D(1000)


def test_an_award_sale_shows_that_it_is_a_company_share(book: AwardBook) -> None:
    book.acme = book.share("Unanswered Inc", company=None)
    sale = book.award_sale()
    (row,) = [r for r in book.gains(FY).incomplete_rows if r.sell_event_id == sale]
    assert row.missing_sales_request == book.request()
    assert "foreign_kind_not_known" not in row.reasons


def test_shares_of_another_vest_do_not_hide_the_missing_one(book: AwardBook) -> None:
    book.vest("2023-01-25", "20", "90")
    sale = book.award_sale()
    request = book.request()
    assert request is not None and "used other purchases" in request and "C000001" in request
    for place, texts in book.places(sale).items():
        # The pack names it for the sale and again for Schedule FA.
        assert sum(request in text for text in texts) == (2 if place == "pack" else 1), place
    assert book.gains(FY).rows == []
    # The 2023 shares are listed, but how many are left isn't known.
    (row,) = book.assets().rows
    assert (row.closing.amount, row.proceeds.amount) == (None, None)

    book.vest()
    assert not any(book.places(sale).values())
    (gain,) = book.gains(FY).rows
    assert gain.sell_event_id == sale
    assert book.cost() == D(1000)
    rows = book.assets().rows
    assert [r.closing.amount is not None and r.proceeds.amount is not None for r in rows] == [True, True]


def test_shares_in_another_account_are_not_used(book: AwardBook) -> None:
    book.in_brokerage("BUY", "2019-06-03", "20", "50")
    book.award_sale()
    assert "12.5 shares short" in (book.request() or "")
    assert book.held(book.second) == {(date(2019, 6, 3), D(50)): D(20)}


def test_later_sales_are_left_out_until_the_vest_is_added(book: AwardBook) -> None:
    book.vest("2023-01-25", "20", "90")
    book.award_sale()
    book.add(book.acme, "BUY", "2025-05-20", "5", "100")
    older = book.add(book.acme, "SELL", "2025-06-02", "7.5", "110")
    newer = book.add(book.acme, "SELL", "2025-06-03", "5", "110")
    for day in ("2025-05-20", "2025-06-03"):
        book.rate(day, "80")

    def left_out() -> set[int]:
        return {r.sell_event_id for r in book.gains(FY).incomplete_rows}

    # The sale took 12.5 of the 20, so 7.5 could have been others; the May purchase came later.
    assert older in left_out() and newer not in left_out()
    book.vest()
    assert left_out() == set()


@pytest.mark.parametrize(("day", "found"), [("2021-01-20", True), ("2021-01-30", True), ("2021-01-19", False)])
def test_a_vest_entered_within_five_days_counts(book: AwardBook, day: str, found: bool) -> None:
    book.vest(day)
    book.award_sale()
    assert (book.request() is None) is found


@pytest.mark.parametrize(("source", "asked"), [("schwab_brokerage", True), ("manual", False)])
def test_a_reinvestment_near_the_vest_date_is_not_the_vest(
    book: AwardBook, source: str, asked: bool
) -> None:
    book.add(book.acme, "BUY", "2021-01-27", "20", "80", source_kind=source)
    book.award_sale()
    assert (book.request() is not None) is asked


@pytest.mark.parametrize("covered", [False, True])
def test_a_vest_in_another_account_asks_for_a_transfer(book: AwardBook, covered: bool) -> None:
    if covered:
        book.vest("2023-01-25", "20", "90")
    book.in_brokerage("RSU_VEST", VESTED, "13", "80", detail={"rsu_vest_key": "V1"})
    sale = book.award_sale()
    request = book.request() or ""
    assert "Other Broker" in request and "Transfer Out" in request
    assert "Don't add it again" in request and "C000001" not in request
    for place, texts in book.places(sale).items():
        assert any(request in text for text in texts), place


@pytest.mark.parametrize("transfer_first", [False, True])
def test_a_transfer_before_the_sale_brings_the_vest_here(book: AwardBook, transfer_first: bool) -> None:
    def moved() -> None:
        book.in_brokerage("TRANSFER_OUT", "2025-05-01", "13", "0")
        book.add(book.acme, "TRANSFER_IN", "2025-05-02", "13", "0")

    book.vest("2023-01-25", "20", "90")
    if transfer_first:
        moved()
    book.in_brokerage("RSU_VEST", VESTED, "13", "80", detail={"rsu_vest_key": "V1"})
    sale = book.award_sale()
    if not transfer_first:
        moved()
    assert book.request() is None
    assert not any(book.places(sale).values())
    # First in, first out by the day shares reached the account: a known difference from Schwab.
    assert book.cost() == D(1125)
    assert book.held()[(date(2021, 1, 25), D(80))] == D(13)


@pytest.mark.parametrize(
    ("out", "into", "qty"), [("2025-05-07", "2025-05-08", "13"), ("2025-05-01", "2025-05-02", "12")]
)
def test_a_late_or_unmatched_transfer_does_not_bring_the_vest(
    book: AwardBook, out: str, into: str, qty: str
) -> None:
    book.vest("2023-01-25", "20", "90")
    book.in_brokerage("RSU_VEST", VESTED, "13", "80", detail={"rsu_vest_key": "V1"})
    book.award_sale()
    book.in_brokerage("TRANSFER_OUT", out, "13", "0")
    book.add(book.acme, "TRANSFER_IN", into, qty, "0")
    assert "Transfer Out" in (book.request() or "")


def test_a_transfer_that_moved_older_shares_still_clears_the_request(book: AwardBook) -> None:
    book.in_brokerage("BUY", "2019-06-03", "20", "50")
    book.in_brokerage("RSU_VEST", VESTED, "13", "80", detail={"rsu_vest_key": "V1"})
    book.in_brokerage("TRANSFER_OUT", "2025-05-01", "13", "0")
    book.add(book.acme, "TRANSFER_IN", "2025-05-02", "13", "0")
    book.award_sale()
    assert book.request() is None
    assert book.cost() == D(625)
    assert book.held() == {(date(2019, 6, 3), D(50)): D("0.5")}


def test_an_old_sale_still_shows_once_in_quality(book: AwardBook) -> None:
    book.rate("2022-05-06", "76")
    book.vest("2021-06-01", "20", "90")
    sale = book.award_sale("2022-05-06")
    (detail,) = book.places(sale)["quality"]
    assert detail.count(book.request() or "missing") == 1


def test_an_ordinary_foreign_sale_without_a_purchase_is_not_complete(book: AwardBook) -> None:
    short = book.add(book.acme, "SELL", SOLD, "5", "100")
    assert book.places(short)["transaction"] != []
    book.add(book.acme, "BUY", "2025-05-05", "5", "100")
    assert book.places(short)["transaction"] == []


def test_an_indian_sale_without_a_purchase_reads_as_before(book: AwardBook) -> None:
    indian = book.share("Indian Co", currency="INR")
    short = book.add(indian, "SELL", SOLD, "5", "100", currency="INR")
    assert book.places(short)["transaction"] == []
