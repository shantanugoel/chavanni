"""Award sales whose file names the vests they sold, when those vests may not be recorded.

The sale here is 12.5 of the 13 shares received from a 2021 vest at $80, sold on 2025-05-06 at $100
with a $0.10 fee. All of it is made up.
"""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core import clock
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.quality import reason_spec
from chavanni.core.ledger.reported_sales import missing_vests, unheld_dividends
from chavanni.core.rsu import SOLD_AWARD_LOTS_KEY, check_vests_note
from chavanni.core.settings import create_mcp_token, set_app_settings
from tests.tax.test_foreign_assets import AFTER, FY, AssetBook
from tests.tax.test_foreign_share_tax import PAN_A, open_lot_terms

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

    def dividend(self, day: str, source: str = "schwab_awards_transactions") -> int:
        self.rate(day, "80")
        return self.add(self.acme, "DIVIDEND", day, "0", "0", amount="10", source_kind=source)

    def unheld(self) -> tuple[str, list[str]] | None:
        """What dividends paid on no recorded shares ask for, and the days they were paid."""
        found = unheld_dividends(self.native())
        assert len(found) <= 1
        if not found:
            return None
        return " ".join(found[0].requests()), [day.isoformat() for _id, day in found[0].paid]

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


VEST_MAY_BE_MISSING = "A vest may be missing, so it isn't known which shares are left. See Quality."


def _sale_agrees_with_the_open_lots(
    book: AwardBook, qty: str, shown: list[tuple[str | None, str | None]]
) -> None:
    """Open lots read this way, and selling them that day gives a row only for each with a term."""
    day = "2025-12-15"
    book.rate(day, "80")
    assert open_lot_terms(book.ledger(date.fromisoformat(day)), D(8000)) == shown
    sale = book.add(book.acme, "SELL", day, qty, "110")
    rows = [r.term for r in book.gains(FY).rows if r.sell_event_id == sale]
    assert rows == [term for term, _reason in shown if term is not None]


@pytest.mark.parametrize("vest_entered", [False, True])
def test_an_open_lot_has_no_term_while_a_sold_vest_is_missing(
    book: AwardBook, vest_entered: bool
) -> None:
    book.rate("2019-05-31", "70")
    book.vest("2019-06-03", "20")
    book.award_sale()
    if vest_entered:
        book.vest(qty="12.5")
    _sale_agrees_with_the_open_lots(
        book,
        "20" if vest_entered else "7.5",
        [("LTCG", None)] * 2 if vest_entered else [(None, VEST_MAY_BE_MISSING)],
    )


@pytest.mark.parametrize("unheld", [False, True])
def test_an_open_lot_has_no_term_after_a_dividend_on_no_shares(book: AwardBook, unheld: bool) -> None:
    if unheld:
        book.dividend("2025-03-14")
    book.rate("2025-09-02", "80")
    book.vest("2025-09-02", "13", "90")
    _sale_agrees_with_the_open_lots(
        book, "13", [(None, VEST_MAY_BE_MISSING)] if unheld else [("STCG", None)]
    )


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


QUARTERS = [f"{year}-{day}" for year in (2024, 2025) for day in ("03-14", "06-13", "09-12", "12-12")]


def test_dividends_after_every_recorded_share_was_sold_ask_for_vests(book: AwardBook) -> None:
    book.vest(qty="12.5")
    book.award_sale("2024-05-06")
    for day in QUARTERS:
        book.dividend(day)
    # June's was paid 38 days after the sale, so those shares may have earned it.
    asked = book.unheld()
    assert asked is not None and asked[1] == QUARTERS[2:]
    assert "every ACME RSU vest" in asked[0] and "Equity Details" in asked[0]

    book.vest("2023-01-25", "20", "90")
    assert book.unheld() is None


@pytest.mark.parametrize(("sold", "asked"), [("2025-04-14", False), ("2025-04-13", True)])
def test_shares_sold_within_sixty_days_may_have_earned_the_dividend(
    book: AwardBook, sold: str, asked: bool
) -> None:
    book.vest(qty="12.5")
    book.award_sale(sold)
    book.dividend("2025-06-13")
    assert (book.unheld() is not None) is asked


def test_only_the_awards_file_pays_dividends_on_vests_alone(book: AwardBook) -> None:
    book.dividend("2025-06-13", "manual")
    book.dividend("2025-06-13", "schwab_brokerage")
    assert book.unheld() is None


def test_a_dividend_on_no_shares_puts_the_year_and_later_sales_in_doubt(book: AwardBook) -> None:
    first = book.dividend("2025-03-14")
    book.vest("2025-09-02", "13", "90")
    book.rate("2025-09-02", "80")
    book.dividend("2025-12-12")

    # Nothing left the lot, so only its part of the year's dividends isn't known.
    sheet = book.assets()
    (row,) = sheet.rows
    assert row.dividends.amount is None and row.closing.amount is not None
    assert sheet.dividends_total is not None and sheet.dividends_total.amount == D(1600)

    book.rate("2025-12-15", "80")
    sale = book.add(book.acme, "SELL", "2025-12-15", "5", "110")
    asked = book.unheld()
    assert asked is not None and asked[1] == ["2025-03-14"]
    found = book.places(sale)
    # The sale has its shares. The dividend is what shows the gap in the transaction list.
    assert found.pop("transaction") == []
    found["transaction"] = book.places(first)["transaction"]
    for place, texts in found.items():
        assert any(asked[0] in text for text in texts), place
    assert book.gains(FY).rows == []
    (row,) = book.assets().rows
    assert (row.closing.amount, row.dividends.amount, row.proceeds.amount) == (None, None, None)

    book.vest()
    assert book.unheld() is None
    assert not any(book.places(sale).values()) and not any(book.places(first).values())
    assert [g.sell_event_id for g in book.gains(FY).rows] == [sale]
    assert all(r.dividends.amount is not None for r in book.assets().rows)


@pytest.mark.parametrize("sold_vest_entered", [False, True])
def test_the_closing_total_is_not_known_while_vests_are_missing(
    book: AwardBook, monkeypatch: pytest.MonkeyPatch, sold_vest_entered: bool
) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 1, 5, 6, tzinfo=UTC))
    other = book.share("Certain Inc")
    book.prices(other, "50")
    book.add(other, "BUY", VESTED, "10", "40")
    if sold_vest_entered:
        book.vest(qty="12.5")
    book.award_sale()
    book.dividend("2025-09-12")

    sheet = book.assets()
    assert sheet.closing_total is not None and sheet.closing_total.amount is None
    (certain,) = [r for r in sheet.rows if r.instrument_id == other]
    assert certain.closing.amount == D(40000)
    with zipfile.ZipFile(io.BytesIO(book.assets_pack().zip_bytes)) as made:
        assert "Add every ACME RSU vest" in made.read("schedule_fa.csv").decode()
    pan_id = book.conn.execute("SELECT pan_id FROM pans WHERE pan = ?", (PAN_A,)).fetchone()[0]
    set_app_settings(book.conn, {"mcp_http_enabled": "true"})
    _, _, token = create_mcp_token(book.conn, "One person", allowed_pan_ids=[pan_id])
    with book.client() as client:
        tab = client.get("/api/tax/foreign-worksheets", params={"fy": FY, "pan_id": pan_id})
        app = client.get(
            "/api/ext/foreign-tax-worksheets", params={"fy": FY},
            headers={"Authorization": f"Bearer {token}"},
        )
    for answer in (tab, app):
        assert answer.json()["assets"]["closing_total"]["amount"] is None

    book.vest()
    book.vest("2023-01-25", "20", "90")
    sheet = book.assets()
    assert sheet.closing_total is not None and sheet.closing_total.amount is not None


def test_a_year_after_the_dividend_still_asks_for_the_vests(book: AwardBook) -> None:
    book.dividend("2024-06-14")
    # Nothing recorded is held in 2025, but the missing vests may be.
    sheet = book.assets()
    assert (sheet.rows, sheet.untied) == ((), ())
    assert sheet.closing_total is not None and sheet.closing_total.amount is None
    assert [m.kind for m in sheet.missing] == ["earlier_sales"]
    assert "schedule_fa.csv" in book.assets_pack().files


def test_a_dividend_on_the_day_shares_arrive_is_not_questioned(book: AwardBook) -> None:
    book.vest("2025-06-13")
    book.dividend("2025-06-13")
    assert book.unheld() is None


def test_the_dividends_transaction_links_to_its_holding(book: AwardBook) -> None:
    paid = book.dividend("2025-06-13")
    (row,) = [row for row in book.client().get("/api/events").json() if row["id"] == paid]
    (reason,) = row["quality"]["reasons"]
    assert reason["link_label"] == "Open holding"
    assert reason["link_path"].startswith(f"/holdings?instrument={book.acme}")
    asked = book.unheld()
    assert asked is not None and reason["note"].startswith(asked[0])


def test_quality_says_once_where_the_vests_are_listed(book: AwardBook) -> None:
    book.dividend("2025-03-14")
    sale = book.award_sale()
    (detail,) = book.places(sale)["quality"]
    assert "2025-03-14" in detail and "C000001" in detail
    assert detail.count("Equity Details") == 1


def test_a_sale_before_the_dividend_is_not_in_doubt(book: AwardBook) -> None:
    book.vest(qty="12.5")
    sale = book.award_sale()
    book.dividend("2025-12-12")
    assert book.unheld() is not None
    assert [g.sell_event_id for g in book.gains(FY).rows] == [sale]


def test_a_partly_entered_list_of_vests_gets_only_a_reminder(book: AwardBook) -> None:
    book.vest()
    book.dividend("2025-03-14")
    note = check_vests_note(["ACME"])
    sheet, pack = book.assets(), book.assets_pack()
    assert note in sheet.notes
    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as made:
        assert note in made.read("schedule_fa.csv").decode()
    assert book.unheld() is None
    assert sheet.missing == () and not [m for m in pack.missing if "ACME" in m.what_to_enter]
    (row,) = sheet.rows
    assert row.dividends.amount == D(800)


def test_people_without_schwab_awards_get_no_reminder(book: AwardBook) -> None:
    book.vest()
    book.dividend("2025-03-14", "manual")
    assert not any("Schwab" in note for note in book.assets().notes)


def test_a_vest_entered_after_its_sale_gives_one_explanation(book: AwardBook) -> None:
    book.vest("2025-05-08", qty="12.5")
    sale = book.add(
        book.acme, "SELL", SOLD, "12.5", "100",
        detail={SOLD_AWARD_LOTS_KEY: [{
            "grant": "C000001", "vest_date": SOLD, "vest_price": "80", "shares": "12.5", "proceeds": "1250",
        }]},
    )
    (note,) = book.places(sale)["transaction"]
    assert "vest is recorded" in note and "on or before the sale" in note
    assert "No earlier purchase" not in note
    # Another share, short of purchases with no vest to name.
    other = book.share("Other Corp")
    book.rate(SOLD, "80")
    book.add(other, "SELL", SOLD, "5", "100")
    items = {
        i["instrument_id"]: i
        for i in build_data_health(book.ledger(AFTER), book.conn, book.cfg, pan=PAN_A)["items"]
        if i["code"] == "unmatched_disposal"
    }
    # The vests' heading gives no instruction of its own: each request has one.
    assert items[book.acme]["explanation"] == (
        "Schwab stock-award sales or dividends don't match the vests recorded."
    )
    assert "No earlier purchase" not in items[book.acme]["detail"]
    assert items[other]["explanation"] == "No matching purchase is on record."
    assert items[other]["detail"] == (
        f"{reason_spec('unmatched_disposal').explanation} A split may also not be recorded."
    )
