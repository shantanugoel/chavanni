"""Indian tax on foreign company shares, employee shares and foreign dividends.

Rates are the bundled SBI TT buying rates, so every expected figure can be checked by hand:
82.78 for 31 Dec 2023, 94.36 for 31 Oct 2026, 86.20 for 31 Jan 2025.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import json
import sqlite3
import zipfile
from datetime import UTC, date, datetime, time
from decimal import Decimal
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.income import compute_income
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.depository import capture_state
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ledger.engine import (
    compute_unmatched_sales,
    load_ledger,
    open_lot_tax_context,
    price_on_status,
    replay_lots,
    tax_basis_ledger,
    tax_basis_replay,
)
from chavanni.core.ledger.listing import set_company_share_batch
from chavanni.core.ledger.models import Ledger
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.ledger.quality import (
    MISSING_SPLIT_HINT,
    UNMATCHED_FOREIGN_SALE_NOTE,
    UNMATCHED_INDIAN_SHARE_SALE_NOTE,
    event_quality,
    incomplete_row_quality,
    quality_payload,
    reason_spec,
)
from chavanni.core.pans import pan_ids
from chavanni.core.rsu import RSU_EMPLOYER_TAX_INR_KEY
from chavanni.core.tax import foreign
from chavanni.core.tax.foreign import FOREIGN_TAX_DISCLAIMER, foreign_lot_no_term_reason
from chavanni.core.tax.gains import GainsReport, realized_gains, tax_harvesting
from chavanni.core.tax.pack import PACK_FILES, TaxPackResult, build_tax_pack
from chavanni.core.tax.residency import set_tax_residency
from chavanni.mcp.server import TokenScope, create_ext_read_service, restrict_ledger
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN_A = "ABCDE1234F"
PAN_B = "FGHIJ5678K"
FY = "2026-27"
AS_OF = date(2026, 12, 20)
HDRS = {"Origin": "https://localhost"}


class Book:
    """A small ledger: one account per person, events added by hand."""

    def __init__(self, tmp_path: Path) -> None:
        self.cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        self.cfg.ensure_dirs()
        migrate(self.cfg.db_path)
        self.conn: sqlite3.Connection = connect_rw(self.cfg.db_path)
        self._seq = count(1)
        self.accounts: dict[str, int] = {}
        for pan, primary in ((PAN_A, 1), (PAN_B, 0)):
            with write_tx(self.conn):
                self.conn.execute(
                    "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, '2020-01-01')",
                    (pan, f"Person {primary}", primary),
                )
                self.accounts[pan] = int(
                    self.conn.execute(
                        "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                        " VALUES ('broker', 'Test Broker', ?, ?, '2020-01-01')",
                        (f"ACC-{primary}", pan),
                    ).lastrowid
                )

    def share(
        self,
        name: str = "Example Inc",
        *,
        kind: str = "equity",
        currency: str = "USD",
        company: bool | None = True,
        isin: str | None = None,
    ) -> int:
        with write_tx(self.conn):
            iid = int(
                self.conn.execute(
                    "INSERT INTO instruments (kind, isin, name, currency) VALUES (?, ?, ?, ?)",
                    (kind, isin, name, currency),
                ).lastrowid
            )
        if company is not None and currency != "INR" and kind == "equity":
            set_company_share_batch(self.conn, [(iid, company)])
        return iid

    def add(
        self,
        inst: int,
        event_type: str,
        day: str,
        qty: str,
        price: str,
        *,
        fees: str = "0",
        amount: str | None = None,
        detail: dict[str, object] | None = None,
        pan: str = PAN_A,
        currency: str = "USD",
        source_kind: str = "manual",
    ) -> int:
        n = next(self._seq)
        with write_tx(self.conn):
            return int(
                self.conn.execute(
                    """
                    INSERT INTO ledger_events (
                        event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                        fees, currency, source_kind, dedup_key, detail, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '2020-01-01')
                    """,
                    (
                        event_type,
                        self.accounts[pan],
                        inst,
                        day,
                        qty,
                        price,
                        amount if amount is not None else str(Decimal(qty) * Decimal(price)),
                        fees,
                        currency,
                        source_kind,
                        f"k{n}",
                        json.dumps(detail or {}),
                    ),
                ).lastrowid
            )

    def resident(self, answer: bool | None = True, *, pan: str = PAN_A, fy: str = FY) -> None:
        set_tax_residency(self.conn, pan, fy, answer)

    def rate(self, day: str, value: str, *, source: str = "manual") -> None:
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT OR REPLACE INTO fx_rates (base, quote, as_of, source, rate)"
                " VALUES ('USD', 'INR', ?, ?, ?)",
                (day, source, value),
            )

    def split(self, inst: int, day: str, new: str = "2", old: str = "1", kind: str = "SPLIT") -> None:
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT INTO corporate_actions (instrument_id, ex_date, action_kind, ratio_num, "
                "ratio_den, source, created_at) VALUES (?, ?, ?, ?, ?, 'manual', ?)",
                (inst, day, kind, new, old, day),
            )

    def ledger(self, as_of: date = AS_OF) -> Ledger:
        return load_ledger(self.conn, as_of=as_of)

    def gains(self, fy: str = FY, pan: str = PAN_A) -> GainsReport:
        return realized_gains(self.ledger(), fy, pan)

    def pack(self, fy: str = FY) -> TaxPackResult:
        ledger = self.ledger()
        return build_tax_pack(
            ledger=ledger,
            gains=realized_gains(ledger, fy, PAN_A),
            income=compute_income(ledger, fy, pan=PAN_A),
        )

    def client(self) -> TestClient:
        sess = create_session(self.conn, scope="full")
        client = TestClient(create_app(self.cfg), base_url="https://localhost")
        client.cookies.set(session_cookie_name(self.cfg), sess.session_id)
        return client


@pytest.fixture
def book(tmp_path: Path):
    b = Book(tmp_path)
    yield b
    b.conn.close()


def _sample_sale(book: Book, *, buy: str = "2024-01-15", sell: str = "2026-11-16") -> int:
    inst = book.share()
    book.add(inst, "BUY", buy, "10", "150")
    book.add(inst, "SELL", sell, "10", "220")
    return inst


def _csv_rows(pack: TaxPackResult, name: str) -> list[dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as zf:
        text = zf.read(name).decode()
    lines = [line for line in text.splitlines() if not line.startswith("#")]
    return list(csv.DictReader(lines))


def _summary(pack: TaxPackResult) -> str:
    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as zf:
        return zf.read("summary.html").decode()


# --- Gains -------------------------------------------------------------------------------------


def test_cost_and_sale_use_their_own_month_end_rates_beside_the_other_method(book: Book) -> None:
    _sample_sale(book)
    book.resident()
    rep = book.gains()
    [row] = rep.rows
    assert (row.cost_of_acquisition, row.sale_consideration) == (
        Decimal("124170.00"),
        Decimal("207592.00"),
    )
    assert row.gain == Decimal("83422.00")
    assert (row.term, row.section, row.tax_rate_pct) == ("LTCG", "112", Decimal("12.5"))
    assert row.rule_evidence == "unverified"
    f = row.foreign
    assert f is not None
    assert (f.purchase_rate, f.purchase_rate_date, f.purchase_rate_for) == (
        Decimal("82.78"),
        date(2023, 12, 30),
        date(2023, 12, 31),
    )
    assert (f.sale_rate, f.sale_rate_for) == (Decimal("94.36"), date(2026, 10, 31))
    assert (f.native_cost, f.native_sale) == (Decimal("1500.00"), Decimal("2200.00"))
    assert (f.other_gain, f.other_term) == (Decimal("66052.00"), "LTCG")
    # Only the first method is taxed, with no s.112A exemption: 12.5% of 83,422.
    assert rep.ltcg_112_gain == Decimal("83422.00")
    assert rep.ltcg_112a_exemption_used == Decimal("0")
    assert rep.estimated_ltcg_112_tax == Decimal("10427.75")
    assert rep.other_method is not None
    assert (rep.other_method.long_gain, rep.other_method.short_gain) == (
        Decimal("66052.00"),
        Decimal("0.00"),
    )


def test_purchase_and_sale_fees_take_their_own_rates(book: Book) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-01-15", "10", "150", fees="10")
    book.add(inst, "SELL", "2026-11-16", "10", "220", fees="5")
    book.resident()
    [row] = book.gains().rows
    assert row.gain == Decimal("82122.40")
    assert row.foreign is not None
    assert row.foreign.other_gain == Decimal("64636.60")


@pytest.mark.parametrize("answer", [True, None], ids=["worked out", "by hand"])
@pytest.mark.parametrize(
    ("fees", "expected"), [("2", None), ("0", Decimal("0.00"))], ids=["fees", "no fees"]
)
def test_sale_fees_are_unknown_without_a_rate_to_convert_them(
    book: Book, answer: bool | None, fees: str, expected: Decimal | None
) -> None:
    # No CHF rate is bundled, so no date here has one.
    inst = book.share(currency="CHF")
    book.add(inst, "BUY", "2024-01-15", "10", "150", currency="CHF")
    book.add(inst, "SELL", "2026-05-12", "15", "220", fees=fees, currency="CHF")
    book.add(inst, "RSU_VEST", "2026-06-10", "10", "150", currency="CHF")
    book.add(inst, "SELL", "2026-07-10", "4", "220", fees=fees, currency="CHF")
    book.resident(answer)

    rows = book.gains().incomplete_rows
    # The matched and unmatched parts of the short sale, and the sale after it.
    assert sorted(r.units for r in rows) == [Decimal("4"), Decimal("5"), Decimal("10")]
    assert [r.transfer_expenses for r in rows] == [expected] * 3

    text = None if expected is None else str(expected)
    pan_id = pan_ids(book.conn)[PAN_A]
    body = book.client().get(f"/api/gains?fy={FY}&pan_id={pan_id}").json()
    assert [r["transfer_expenses"] for r in body["incomplete_rows"]] == [text] * 3
    left_out = _csv_rows(book.pack(), "sales_left_out.csv")
    assert [r["Transfer Expenses"] for r in left_out] == [text or "unknown"] * 3
    # An import compares these rows before and after it.
    capture_state(book.conn, {"share": (PAN_A, inst)}, [inst], as_of=AS_OF)


def test_sale_fees_stay_known_when_only_the_purchase_rate_is_missing(book: Book) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2015-02-20", "10", "150")
    book.add(inst, "SELL", "2026-11-16", "10", "220", fees="2")
    book.resident()
    [row] = book.gains().incomplete_rows
    assert row.fx_missing_date == date(2015, 1, 31)
    # 2 x 94.36
    assert row.transfer_expenses == Decimal("188.72")


@pytest.mark.parametrize(
    ("sold", "term", "section"),
    [("2026-01-15", "STCG", "SLAB"), ("2026-01-16", "LTCG", "112")],
)
def test_long_term_only_after_more_than_24_months(
    book: Book, sold: str, term: str, section: str
) -> None:
    _sample_sale(book, sell=sold)
    book.resident(fy="2025-26")
    [row] = book.gains("2025-26").rows
    assert (row.term, row.section) == (term, section)


def test_share_bought_before_2018_has_no_31_january_2018_value(book: Book) -> None:
    _sample_sale(book, buy="2020-03-16")
    inst = book.share("Older Inc")
    book.add(inst, "BUY", "2017-06-15", "10", "50", currency="USD")
    book.add(inst, "SELL", "2026-11-16", "10", "220")
    with write_tx(book.conn):
        book.conn.execute(
            "INSERT INTO fx_rates (base, quote, as_of, source, rate) "
            "VALUES ('USD', 'INR', '2017-05-31', 'manual', '64.00')"
        )
    book.resident()
    row = next(r for r in book.gains().rows if r.instrument_name == "Older Inc")
    assert row.fmv_2018_total is None and row.grandfathered is False
    assert row.cost_of_acquisition == Decimal("32000.00")
    pack_row = next(
        r for r in _csv_rows(book.pack(), "capital_gains.csv") if r["Instrument"] == "Older Inc"
    )
    assert pack_row["FMV 31-Jan-2018 Total"] == "not applicable"


def test_each_method_takes_its_own_term_after_a_split(book: Book) -> None:
    """A rupee gain counts from the split and a dollar loss from the purchase."""
    inst = book.share()
    book.add(inst, "BUY", "2024-01-15", "10", "100")
    with write_tx(book.conn):
        book.conn.execute(
            "INSERT INTO corporate_actions (instrument_id, ex_date, action_kind, ratio_num, "
            "ratio_den, source, created_at) "
            "VALUES (?, '2025-06-10', 'SPLIT', '2', '1', 'manual', '2025-06-10')",
            (inst,),
        )
    book.add(inst, "SELL", "2026-11-16", "20", "49")
    book.resident()
    [row] = book.gains().rows
    assert (row.gain, row.term) == (Decimal("9692.80"), "STCG")
    assert row.foreign is not None
    assert (row.foreign.other_gain, row.foreign.other_term) == (Decimal("-1887.20"), "LTCG")


@pytest.mark.parametrize(
    ("event_type", "detail", "held_out"),
    [
        ("BUY", {}, True),
        ("BUY", {"plan_type": "ESPP", "purchase_date_fmv": "150"}, False),
        ("RSU_VEST", {}, False),
    ],
)
def test_same_day_loss_is_held_out_only_for_a_market_buy(
    book: Book, event_type: str, detail: dict[str, object], held_out: bool
) -> None:
    inst = book.share()
    book.add(inst, event_type, "2026-11-16", "10", "150", detail=detail)
    book.add(inst, "SELL", "2026-11-16", "10", "140")
    book.resident()
    rep = book.gains()
    [row] = rep.rows
    assert row.gain == Decimal("-9436.00")
    assert row.loss_not_set_off is held_out
    assert rep.stcg_slab_gain == (Decimal("0") if held_out else Decimal("-9436.00"))
    assert rep.speculative_rows == []


def test_foreign_long_term_loss_is_set_off_against_indian_long_term_gains(book: Book) -> None:
    indian = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    book.add(indian, "BUY", "2025-01-15", "100", "1000", currency="INR")
    book.add(indian, "SELL", "2026-11-16", "100", "4000", currency="INR")
    inst = book.share()
    book.add(inst, "BUY", "2024-01-15", "10", "150")
    book.add(inst, "SELL", "2026-11-16", "10", "50")
    book.resident()
    rep = book.gains()
    # 1,500 x 82.78 - 500 x 94.36
    assert rep.ltcg_112_gain == Decimal("-76990.00")
    assert rep.ltcg_112a_gain == Decimal("300000.00")
    # 3,00,000 - 76,990 - 1,25,000 at 12.5%
    assert rep.estimated_total_tax == Decimal("12251.25")


# --- Employee shares ---------------------------------------------------------------------------


def _employee_sale(book: Book, event_type: str, price: str, detail: dict[str, object]) -> None:
    inst = book.share(company=None)
    book.add(inst, event_type, "2025-02-20", "10", price, detail=detail)
    book.add(inst, "SELL", "2026-11-16", "10", "500")
    book.resident()


def test_rsu_cost_is_the_employers_value_or_asks_for_it(book: Book) -> None:
    _employee_sale(book, "RSU_VEST", "420", {"rsu_vest_key": "v1", "vested_shares": "10"})
    [row] = book.gains().rows
    assert (row.cost_of_acquisition, row.gain) == (Decimal("362040.00"), Decimal("109760.00"))
    assert row.foreign is not None
    assert row.foreign.needs_employer_value and row.foreign.other_gain is None
    assert row.rule_note is not None and "Enter the rupee value per share" in row.rule_note

    assert row.foreign.origin_event_id is not None
    edit_event(book.conn, row.foreign.origin_event_id, employer_tax_inr_per_share="36500")
    rep = book.gains()
    [row] = rep.rows
    assert (row.cost_of_acquisition, row.gain) == (Decimal("365000.00"), Decimal("106800.00"))
    assert row.foreign is not None and not row.foreign.needs_employer_value
    assert row.foreign.native_cost is None
    # The other method keeps the same rupee cost for employee shares.
    assert rep.other_method is not None
    assert (rep.other_method.short_gain, rep.other_method.employee_sales) == (
        Decimal("106800.00"),
        1,
    )


def test_espp_cost_is_the_full_market_value_not_the_price_paid(book: Book) -> None:
    inst = book.share(company=None)
    detail = {"plan_type": "ESPP", "purchase_date_fmv": "100", "purchase_price": "85"}
    # The E*TRADE import records the market value as the price.
    book.add(inst, "BUY", "2025-02-20", "20", "100", detail=detail)
    book.add(inst, "SELL", "2026-11-16", "20", "120")
    book.resident()
    [row] = book.gains().rows
    assert row.cost_of_acquisition == Decimal("172400.00")


@pytest.mark.parametrize(
    ("price", "extra"), [("0", {"cost_known": False}), ("85", {"purchase_price": "85"})]
)
def test_espp_with_no_market_value_is_left_out_until_the_employers_value(
    book: Book, price: str, extra: dict[str, object]
) -> None:
    inst = book.share(company=None)
    lot = book.add(
        inst, "BUY", "2025-02-20", "10", price, detail={"plan_type": "ESPP", **extra}
    )
    book.add(inst, "SELL", "2026-11-16", "10", "500")
    book.resident()
    rep = book.gains()
    [left_out] = rep.incomplete_rows
    assert rep.rows == [] and left_out.status == "needs_cost"
    assert left_out.needs_employer_value and left_out.edit_event_id == lot
    assert "salary tax" in book.pack().missing[0].what_to_enter
    # The request is the whole instruction: nothing about typing a cost comes before it.
    (reason,) = quality_payload(
        incomplete_row_quality(left_out)
    )["reasons"]
    assert reason["note"].startswith(f"{left_out.employer_value_request} 1 item affected")

    edit_event(book.conn, lot, employer_tax_inr_per_share="8620")
    rep = book.gains()
    assert rep.incomplete_rows == []
    [row] = rep.rows
    assert row.cost_of_acquisition == Decimal("86200.00")
    kept = json.loads(
        book.conn.execute("SELECT detail FROM ledger_events ORDER BY id DESC LIMIT 1").fetchone()[0]
    )
    assert kept["plan_type"] == "ESPP"


def test_espp_purchase_added_by_hand_uses_the_employers_value(book: Book) -> None:
    client = book.client()
    base = {
        "pan": PAN_A,
        "kind": "equity",
        "currency": "USD",
        "name": "Example Inc",
        "ticker": "EXMP",
        "quantity": "20",
        "fees": "0",
    }
    for extra in (
        {
            "event_type": "BUY",
            "trade_date": "2025-02-20",
            "price": "85",
            "amount": "1700",
            "employer_tax_inr_per_share": "8620",
        },
        {"event_type": "SELL", "trade_date": "2026-11-16", "price": "120", "amount": "2400"},
    ):
        added = client.post("/api/manual-events", json={**base, **extra}, headers=HDRS)
        assert added.status_code == 200, added.text
    book.resident()
    [row] = book.gains().rows
    assert row.cost_of_acquisition == Decimal("172400.00")
    refused = client.post(
        "/api/manual-events",
        json={
            **base,
            "currency": "INR",
            "name": "Indian Ltd",
            "ticker": "INDL",
            "event_type": "BUY",
            "trade_date": "2025-02-20",
            "price": "85",
            "amount": "1700",
            "employer_tax_inr_per_share": "8620",
        },
        headers=HDRS,
    )
    assert refused.status_code in (400, 422) and "foreign currency" in refused.text


def test_vest_cost_follows_its_one_market_value(book: Book) -> None:
    """A vest has no second market value beside its price, so an edited price is the new value."""
    _employee_sale(book, "RSU_VEST", "420", {"rsu_vest_key": "v1", "vested_shares": "10"})
    lot = book.gains().rows[0].lot_id
    edit_event(book.conn, lot, price="400")
    assert book.gains().rows[0].cost_of_acquisition == Decimal("344800.00")
    edit_event(book.conn, book.gains().rows[0].lot_id, quantity="10", amount="4200")
    assert book.gains().rows[0].cost_of_acquisition == Decimal("362040.00")


def test_an_edit_keeps_the_espp_values_and_the_employers_value(book: Book) -> None:
    detail = {
        "plan_type": "ESPP",
        "purchase_date_fmv": "100",
        "purchase_price": "85",
        "employer_tax_inr_per_share": "8620",
    }
    lot = book.add(book.share(company=None), "BUY", "2025-02-20", "20", "85", detail=detail)
    edit_event(book.conn, lot, fees="5")
    saved = json.loads(
        book.conn.execute("SELECT detail FROM ledger_events ORDER BY id DESC LIMIT 1").fetchone()[0]
    )
    assert {key: saved.get(key) for key in detail} == detail


def test_a_rupee_buy_refuses_an_employers_value(book: Book) -> None:
    inst = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    lot = book.add(inst, "BUY", "2025-02-20", "10", "100", currency="INR")
    with pytest.raises(ValueError, match="foreign currency"):
        edit_event(book.conn, lot, employer_tax_inr_per_share="120")


def test_discount_entered_as_the_employers_value_is_questioned(book: Book) -> None:
    detail = {
        "plan_type": "ESPP",
        "purchase_date_fmv": "100",
        "purchase_price": "85",
        "employer_tax_inr_per_share": "1293",
    }
    _employee_sale(book, "BUY", "85", detail)
    [row] = book.gains().rows
    assert row.foreign is not None and row.foreign.warning is not None
    assert "not the discount alone" in row.foreign.warning


def test_employers_value_needs_no_rate_unless_there_are_fees(book: Book) -> None:
    """The lot is older than every bundled rate, so any use of a rate would leave it out."""
    detail = {"rsu_vest_key": "v1", "vested_shares": "10", "employer_tax_inr_per_share": "3000"}
    for name, fees in (("No Fees Inc", "0"), ("With Fees Inc", "5")):
        inst = book.share(name, company=None)
        book.add(inst, "RSU_VEST", "2015-02-20", "10", "50", fees=fees, detail=detail)
        book.add(inst, "SELL", "2026-11-16", "10", "500")
    book.resident()
    rep = book.gains()
    assert [(r.instrument_name, r.cost_of_acquisition) for r in rep.rows] == [
        ("No Fees Inc", Decimal("30000.00"))
    ]
    [left_out] = rep.incomplete_rows
    assert left_out.instrument_name == "With Fees Inc"
    assert (left_out.status, left_out.fx_missing_date) == ("needs_fx_rate", date(2015, 1, 31))


# --- Edge cases of the sale and cost figures ----------------------------------------------------


@pytest.mark.parametrize("fees", ["0", "5"])
def test_sale_for_nothing_is_a_loss_at_the_sales_rate(book: Book, fees: str) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-01-15", "1", "100")
    book.add(inst, "SELL", "2026-11-16", "1", "0", fees=fees)
    book.resident()
    [row] = book.gains().rows
    # 100 x 82.78 and fees x 94.36
    assert row.gain == Decimal("-8278.00") - Decimal(fees) * Decimal("94.36")
    assert row.foreign is not None
    assert (row.foreign.sale_rate, row.foreign.sale_rate_for) == (Decimal("94.36"), date(2026, 10, 31))
    assert row.foreign.other_gain == (Decimal("-100") - Decimal(fees)) * Decimal("94.36")


def test_sale_for_nothing_without_a_rate_is_left_out(book: Book) -> None:
    inst = book.share(currency="CHF")
    book.add(inst, "BUY", "2024-01-15", "1", "0", detail={"cost_known": True}, currency="CHF")
    book.add(inst, "SELL", "2026-11-16", "1", "0", currency="CHF")
    book.resident()
    rep = book.gains()
    assert rep.rows == []
    [left_out] = rep.incomplete_rows
    assert (left_out.status, left_out.fx_missing_date) == ("needs_fx_rate", date(2026, 10, 31))


def test_bonus_shares_have_no_purchase_rate_to_show(book: Book) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-01-15", "1", "0", detail={"cost_known": True})
    book.add(inst, "SELL", "2026-11-16", "1", "100")
    book.resident()
    [sale, *_] = _csv_rows(book.pack(), "foreign_sales.csv")
    assert (sale["Cost (Currency)"], sale["Purchase Rate"]) == ("0.00", "not applicable")


def test_espp_cost_stays_at_market_value_when_the_price_paid_is_entered(book: Book) -> None:
    inst = book.share(company=None)
    detail = {"plan_type": "ESPP", "purchase_date_fmv": "100", "purchase_price": "85"}
    lot = book.add(inst, "BUY", "2025-02-20", "20", "100", fees="10", detail=detail)
    book.add(inst, "SELL", "2026-11-16", "20", "120")
    book.resident()
    expected = Decimal("173262.00")  # (20 x 100 + 10) x 86.20
    assert book.gains().rows[0].cost_of_acquisition == expected
    edit_event(book.conn, lot, price="85")
    [row] = book.gains().rows
    assert row.cost_of_acquisition == expected
    assert row.foreign is not None and row.foreign.native_cost == Decimal("2010.00")


def test_espp_market_value_is_the_cost_when_the_statement_gave_no_amount(book: Book) -> None:
    inst = book.share(company=None)
    detail = {"plan_type": "ESPP", "purchase_date_fmv": "100"}
    book.add(inst, "BUY", "2025-02-20", "20", "0", detail=detail)
    book.add(inst, "SELL", "2026-11-16", "20", "120")
    book.resident()
    assert [r.cost_of_acquisition for r in book.gains().rows] == [Decimal("172400.00")]


def _half_priced_sale(book: Book, name: str = "Example Inc") -> None:
    """One share bought before any bundled rate and one after, sold together."""
    inst = book.share(name)
    book.add(inst, "BUY", "2015-02-20", "1", "50")
    book.add(inst, "BUY", "2024-01-15", "1", "150")
    book.add(inst, "SELL", "2026-11-16", "2", "220")
    book.resident()


def test_both_method_totals_are_unknown_while_part_of_a_sale_is(book: Book) -> None:
    _half_priced_sale(book)
    rep = book.gains()
    assert len(rep.rows) == len(rep.incomplete_rows) == 1
    other = rep.other_method
    assert other is not None
    assert (other.short_gain, other.long_gain, other.missing_sales) == (None, None, 1)
    pack = book.pack()
    totals = [r for r in _csv_rows(pack, "foreign_sales.csv") if r["Row Type"] == "total"]
    assert {(r["Gain"], r["Other Method Gain"]) for r in totals} == {("unknown", "unknown")}
    assert "Not known: Example Inc sold on 2026-11-16" in _summary(pack)


def test_a_share_name_cannot_break_the_pack_csv_or_show_a_pan(book: Book) -> None:
    _half_priced_sale(book, f"Example {PAN_B}\nClass A")
    with zipfile.ZipFile(io.BytesIO(book.pack().zip_bytes)) as zf:
        text = zf.read("foreign_sales.csv").decode()
    comments = text.partition("\n# ")[2]
    assert "Class A sold on 2026-11-16" in comments
    assert all(line.startswith("# ") for line in f"# {comments}".splitlines())
    assert PAN_B not in text


@pytest.mark.parametrize("missing", ["cost", "date", "purchase"])
def test_any_missing_detail_makes_the_other_method_unknown(book: Book, missing: str) -> None:
    _sample_sale(book)
    inst = book.share("Second Inc")
    if missing == "cost":
        book.add(inst, "BUY", "2024-01-15", "1", "0")
    elif missing == "date":
        book.add(inst, "OPENING_LOT", "2024-01-15", "1", "100", detail={"acquired_known": False})
    book.add(inst, "SELL", "2026-11-16", "1", "220")
    book.resident()
    other = book.gains().other_method
    assert other is not None
    assert (other.long_gain, other.missing_sales) == (None, 1)


def test_sales_left_by_hand_do_not_hide_the_other_method(book: Book) -> None:
    _sample_sale(book)
    fund = book.share("Example Fund", company=False)
    book.add(fund, "BUY", "2024-01-15", "1", "100")
    book.add(fund, "SELL", "2026-11-16", "1", "220")
    book.resident()
    other = book.gains().other_method
    assert other is not None
    assert (other.long_gain, other.missing_sales) == (Decimal("66052.00"), 0)
    assert other.note == "Covers worked-out sales only; 1 sale is left to work out by hand."
    assert other.note in _summary(book.pack())


def test_other_method_does_not_drift_when_a_lot_is_sold_in_parts(book: Book) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-01-15", "3", "100", fees="1")
    for day in ("2026-11-16", "2026-11-17", "2026-11-18"):
        book.add(inst, "SELL", day, "1", "125")
    book.resident()
    rep = book.gains()
    assert rep.other_method is not None
    # (375 - 301) x 94.36
    assert rep.other_method.long_gain == Decimal("6982.64")
    for row in rep.rows:
        assert row.foreign is not None and row.foreign.other_gain is not None
        exact = (Decimal("125") - Decimal("301") / 3) * Decimal("94.36")
        assert abs(row.foreign.other_gain - exact) < Decimal("0.01")


def test_another_persons_vest_settles_the_share_kind_for_everyone(book: Book) -> None:
    inst = book.share(company=None)
    book.add(inst, "BUY", "2024-01-15", "10", "150")
    book.add(inst, "SELL", "2026-11-16", "10", "220")
    book.add(inst, "RSU_VEST", "2025-02-20", "1", "100", pan=PAN_B)
    book.resident()
    limited = restrict_ledger(book.ledger(), {PAN_A})
    assert all(ev.event_type != "RSU_VEST" for ev in limited.events)
    [full_row] = book.gains().rows
    [limited_row] = realized_gains(limited, FY, PAN_A).rows
    assert limited_row.gain == full_row.gain == Decimal("83422.00")
    ids = pan_ids(book.conn)
    svc = create_ext_read_service(
        lambda: book.cfg, lambda: TokenScope(allowed_pan_ids=frozenset({ids[PAN_A]}))
    )
    [mcp_row] = svc.get_realized_gains(pan=PAN_A, fy=FY, include_rows=True)["rows"]
    assert mcp_row["gain"] == "83422.00"
    limited_pack = build_tax_pack(
        ledger=limited,
        gains=realized_gains(limited, FY, PAN_A),
        income=compute_income(limited, FY, pan=PAN_A),
    )
    assert _csv_rows(limited_pack, "foreign_sales.csv")[0]["Gain"] == "83422.00"


def test_pack_shows_the_fee_and_its_rate_beside_an_employers_value(book: Book) -> None:
    detail = {"employer_tax_inr_per_share": "8700"}
    for name, fees in (("No Fees Inc", "0"), ("With Fees Inc", "5")):
        inst = book.share(name, company=None)
        book.add(inst, "RSU_VEST", "2025-02-20", "10", "100", fees=fees, detail=detail)
        book.add(inst, "SELL", "2026-11-16", "10", "120")
    book.resident()
    rows = {r["Instrument"]: r for r in _csv_rows(book.pack(), "foreign_sales.csv")}
    with_fees = rows["With Fees Inc"]
    assert (with_fees["Cost (Currency)"], with_fees["Cost"]) == ("not applicable", "87431.00")
    assert (with_fees["Purchase Fees (Currency)"], with_fees["Purchase Rate"]) == ("5.00", "86.2")
    assert with_fees["Purchase Rate For"] == "2025-01-31"
    assert rows["No Fees Inc"]["Purchase Fees (Currency)"] == "0.00"
    assert rows["No Fees Inc"]["Purchase Rate"] == "not applicable"


def test_figures_of_a_sale_left_by_hand_are_said_not_to_be_tax_figures(book: Book) -> None:
    _sample_sale(book)
    note = "These rupee figures use the exchange rate on each trade day. They aren't tax figures."
    [row] = book.gains().incomplete_rows
    assert row.figures_note == note
    pack = book.pack()
    [left_out] = _csv_rows(pack, "sales_left_out.csv")
    assert note in left_out["Note"]
    assert note.replace("'", "&#x27;") in _summary(pack)
    pan_id = pan_ids(book.conn)[PAN_A]
    body = book.client().get(f"/api/gains?fy={FY}&pan_id={pan_id}").json()
    assert body["incomplete_rows"][0]["figures_note"] == note
    # With no residency problem and only a rate missing, the figures shown are month-end ones.
    book.resident()
    _half_priced_sale(book)
    [month_end] = book.gains().incomplete_rows
    assert month_end.figures_note is None


# --- What is left out --------------------------------------------------------------------------


def test_an_open_lot_shows_the_term_a_sale_today_would_get(
    book: Book, monkeypatch: pytest.MonkeyPatch
) -> None:
    noon = datetime.combine(AS_OF, time(12), tzinfo=UTC)
    monkeypatch.setattr("chavanni.core.clock.now_utc", lambda: noon)
    # Exactly 24 months before AS_OF is still short-term; a day earlier is long-term.
    terms = {"2024-12-19": "LTCG", "2024-12-20": "STCG"}
    inst = book.share()
    for day in terms:
        book.add(inst, "BUY", day, "10", "150")
    unknown = book.share("Kind Inc", company=None)
    fund = book.share("Fund ETF", company=False)
    for other in (unknown, fund):
        book.add(other, "BUY", "2024-01-15", "10", "150")
    client = book.client()
    reads = create_ext_read_service(lambda: book.cfg, lambda: TokenScope(allowed_pan_ids=None))

    def lots(inst_id: int) -> list[dict]:
        shown = [x for x in client.get("/api/lots").json() if x["instrument_id"] == inst_id]
        assert client.get(f"/api/holdings/{inst_id}").json()["lots"] == shown
        return sorted(shown, key=lambda x: x["acq_date"])

    question = f"Answer the residency question for FY {FY} on the Tax page."
    assert [(x["term_status"], x["term_unknown_reason"]) for x in lots(inst)] == [
        (None, question), (None, question),
    ]
    [mcp, _] = reads.get_lots(instrument_id=inst)["rows"]
    assert mcp["tax_term"] is None and question in mcp["rule_note"]
    assert "Answer in its Holdings panel" in lots(unknown)[0]["term_unknown_reason"]
    assert lots(fund)[0]["term_unknown_reason"] == "Foreign ETFs and funds are not worked out."

    harvest = tax_harvesting(book.ledger(), FY, PAN_A)
    book.resident()
    assert {x["acq_date"]: x["term_status"] for x in lots(inst)} == terms
    assert all("term_unknown_reason" not in x for x in lots(inst))
    assert {x["acq_date"]: x["tax_term"] for x in reads.get_lots(instrument_id=inst)["rows"]} == terms
    after = tax_harvesting(book.ledger(), FY, PAN_A)
    assert after == harvest

    # The same lots sold today get the same terms on the Tax page.
    book.add(inst, "SELL", AS_OF.isoformat(), "20", "220")
    assert {r.acq_date.isoformat(): r.term for r in book.gains().rows} == terms


def open_lot_terms(ledger: Ledger, price: Decimal | None) -> list[tuple[str | None, str | None]]:
    """Each open lot's term at a rupee price, with the reason when it has none."""
    shown = []
    for lot in replay_lots(ledger).open_lots:
        decision, _note, _cls = open_lot_tax_context(ledger, lot, price=price)
        reason = foreign_lot_no_term_reason(ledger, lot, ledger.as_of)
        assert (decision is None) == (reason is not None)
        shown.append((decision.term if decision else None, reason))
    return shown


def test_a_lot_an_earlier_short_sale_may_have_sold_has_no_term(book: Book) -> None:
    inst = book.share()
    book.resident()
    book.add(inst, "RSU_VEST", "2024-01-15", "10", "100")
    book.add(inst, "SELL", "2025-06-16", "15", "120")
    book.add(inst, "RSU_VEST", "2025-07-15", "10", "100")
    assert open_lot_terms(book.ledger(), Decimal("9000")) == [
        (None, "An earlier sale is short, so it isn't known which shares are left. See Quality.")
    ]
    sale = book.add(inst, "SELL", AS_OF.isoformat(), "10", "120")
    report = book.gains()
    assert report.rows == []
    assert [r.reasons for r in report.incomplete_rows if r.sell_event_id == sale] == [
        ("unmatched_disposal",)
    ]


def test_a_purchase_after_a_short_sale_keeps_its_term(book: Book) -> None:
    inst = book.share()
    book.resident()
    book.add(inst, "BUY", "2024-01-15", "10", "100")
    book.add(inst, "SELL", "2025-06-16", "15", "120")
    book.add(inst, "BUY", "2025-07-15", "10", "100")
    assert open_lot_terms(book.ledger(), Decimal("9000")) == [("STCG", None)]
    book.add(inst, "SELL", AS_OF.isoformat(), "10", "120")
    assert [r.term for r in book.gains().rows] == ["STCG"]


def test_an_open_lot_whose_split_changes_its_term_shows_none(book: Book) -> None:
    book.resident()
    inst = book.share()
    book.rate("2024-01-15", "80")
    book.rate(AS_OF.isoformat(), "94")
    book.rate("2026-11-30", "94")
    book.add(inst, "BUY", "2024-01-15", "10", "100")
    book.split(inst, "2025-06-10")
    reason = "Split on 10 Jun 2025, so the term depends on whether the sale is at a gain."
    # $44 at 94 is above the cost at the trade day's 80 and below it at the month-end 82.78.
    for price in (Decimal(44 * 94), None):
        assert open_lot_terms(book.ledger(), price) == [(None, reason)]
    book.add(inst, "SELL", AS_OF.isoformat(), "20", "44")
    [row] = book.gains().rows
    assert row.gain is not None and row.gain < 0 and row.term == "LTCG"


@pytest.mark.parametrize(
    ("bought", "split", "term"),
    [("2023-01-16", "2024-06-10", "LTCG"), ("2025-01-15", "2025-06-10", "STCG")],
)
def test_an_open_lot_keeps_a_term_its_split_cannot_change(
    book: Book, bought: str, split: str, term: str
) -> None:
    book.resident()
    inst = book.share()
    book.add(inst, "BUY", bought, "10", "100")
    book.split(inst, split)
    for price in (Decimal("9000"), Decimal("100"), None):
        assert open_lot_terms(book.ledger(), price) == [(term, None)]
    book.add(inst, "SELL", AS_OF.isoformat(), "20", "44")
    assert [r.term for r in book.gains().rows] == [term]


def test_an_open_foreign_lot_with_no_owner_asks_for_one(book: Book) -> None:
    inst = book.share()
    with write_tx(book.conn):
        book.conn.execute("UPDATE accounts SET owner_pan = NULL WHERE id = ?", (book.accounts[PAN_A],))
    book.add(inst, "BUY", "2024-01-15", "10", "100")
    assert open_lot_terms(book.ledger(), None) == [(None, "Set the account's owner in Settings.")]


def test_open_lots_share_one_reading_of_what_may_be_missing(
    book: Book, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    real = foreign.holdings_in_doubt

    def counted(*args: Any) -> Any:
        calls.append(args)
        return real(*args)

    monkeypatch.setattr(foreign, "holdings_in_doubt", counted)
    book.resident()
    indian = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    for day in ("2025-01-15", "2025-02-17"):
        book.add(indian, "BUY", day, "10", "100", currency="INR")
    ledger = book.ledger()
    for lot in replay_lots(ledger).open_lots:
        open_lot_tax_context(ledger, lot, price=None)
    assert calls == []
    inst = book.share()
    for day in ("2025-01-15", "2025-02-17", "2025-03-17"):
        book.add(inst, "BUY", day, "10", "100")
    ledger = book.ledger()
    for lot in replay_lots(ledger).open_lots:
        open_lot_tax_context(ledger, lot, price=None)
    assert len(calls) == 1


def test_a_short_foreign_sale_says_a_split_may_be_missing(book: Book) -> None:
    book.resident()
    foreign = book.share()
    indian = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    book.add(foreign, "SELL", "2026-11-16", "10", "220")
    book.add(indian, "SELL", "2026-11-16", "10", "400", currency="INR")
    ledger = book.ledger()
    causes = {u.instrument_id: u.cause for u in compute_unmatched_sales(ledger)}
    assert causes == {foreign: UNMATCHED_FOREIGN_SALE_NOTE, indian: UNMATCHED_INDIAN_SHARE_SALE_NOTE}
    assert {r.instrument_id: r.note for r in book.gains().incomplete_rows} == causes
    details = {
        i["instrument_id"]: i["detail"]
        for i in build_data_health(ledger, book.conn, book.cfg, pan=PAN_A)["items"]
        if i["code"] == "unmatched_disposal"
    }
    assert details == {foreign: "A split may also not be recorded.", indian: MISSING_SPLIT_HINT}
    # A hint follows the instruction for a sale with no purchase; it doesn't replace it.
    general = reason_spec("unmatched_disposal").explanation
    for ev in (ev for ev in ledger.events if ev.instrument_id == foreign):
        said = quality_payload(event_quality(ledger, ev))
        (reason,) = [r for r in said["reasons"] if r["code"] == "unmatched_disposal"]
        assert reason["note"].startswith(f"{general} {details[ev.instrument_id]} 1 item")
        assert f"{general} {details[ev.instrument_id]}" in said["note"]


def test_the_residency_request_names_each_person_and_opens_their_tax_page(book: Book) -> None:
    inst = _sample_sale(book)
    for event_type, day in (("BUY", "2024-01-15"), ("SELL", "2026-11-16")):
        book.add(inst, event_type, day, "10", "150", pan=PAN_B)
    ids = pan_ids(book.conn)

    def asked(pan: str | None) -> dict:
        items = build_data_health(book.ledger(), book.conn, book.cfg, pan=pan)["items"]
        [item] = [i for i in items if i["code"] == "residency_not_known"]
        return item

    both = asked(None)
    assert both["detail"] == (
        f"Not answered for ******234F in FY {FY}. Not answered for ******678K in FY {FY}."
    )
    assert both["link_path"] == f"/tax?fy={FY}&pan_id={ids[PAN_A]}"
    book.resident()
    assert asked(None)["detail"] == f"Not answered for ******678K in FY {FY}."
    assert asked(None)["link_path"] == f"/tax?fy={FY}&pan_id={ids[PAN_B]}"


def test_the_slab_figure_says_when_it_counts_foreign_shares(book: Book) -> None:
    client = book.client()
    params = {"fy": FY, "pan_id": pan_ids(book.conn)[PAN_A]}
    _sample_sale(book)
    book.resident()
    # Held for more than 24 months, so it isn't in the slab figure.
    assert "slab_includes_foreign" not in client.get("/api/gains", params=params).json()
    _sample_sale(book, buy="2026-01-15")
    # An asset filter hides rows, not what the total counts.
    for bucket in ("all", "mutual_funds"):
        body = client.get("/api/gains", params={**params, "bucket": bucket}).json()
        assert body["slab_includes_foreign"] is True


def test_sales_left_by_hand_say_why_and_never_enter_a_total(book: Book) -> None:
    _sample_sale(book)
    [unanswered] = book.gains().incomplete_rows
    assert unanswered.reasons == ("residency_not_known",)
    assert unanswered.status == "work_this_out_by_hand"

    book.resident(False)
    rep = book.gains()
    [not_resident] = rep.incomplete_rows
    assert not_resident.reasons == ("custom_asset_tax_unsupported",)
    assert "Not resident and ordinarily resident" in (not_resident.unsupported_note or "")
    assert rep.foreign_tax is not None and rep.foreign_tax.residency == "no"
    assert rep.other_method is None and rep.ltcg_112_gain == Decimal("0")

    # Another year's answer never stands in for this one.
    book.resident(None)
    book.resident(True, fy="2025-26")
    assert book.gains().incomplete_rows[0].reasons == ("residency_not_known",)


@pytest.mark.parametrize(
    ("kind", "name", "company", "sold", "reason"),
    [
        ("equity", "Example Inc", None, "2026-11-16", "foreign_kind_not_known"),
        ("equity", "Example Inc", False, "2026-11-16", "custom_asset_tax_unsupported"),
        ("etf", "Example World ETF", None, "2026-11-16", "custom_asset_tax_unsupported"),
        ("equity", "Example Inc", True, "2024-07-22", "custom_asset_tax_unsupported"),
    ],
)
def test_funds_unknown_kinds_and_sales_before_23_july_2024_stay_by_hand(
    book: Book, kind: str, name: str, company: bool | None, sold: str, reason: str
) -> None:
    fy = "2024-25" if sold < "2025" else FY
    inst = book.share(name, kind=kind, company=company)
    book.add(inst, "BUY", "2024-01-15", "10", "150")
    book.add(inst, "SELL", sold, "10", "220")
    book.resident(fy=fy)
    rep = book.gains(fy)
    assert rep.rows == []
    assert [r.reasons for r in rep.incomplete_rows] == [(reason,)]


def test_a_missing_rate_names_the_month_end(book: Book) -> None:
    _sample_sale(book, buy="2015-02-20")
    book.resident()
    [row] = book.gains().incomplete_rows
    assert (row.status, row.fx_missing_date) == ("needs_fx_rate", date(2015, 1, 31))
    # The holding's trade-day rate must not stand in for it.
    with write_tx(book.conn):
        book.conn.execute(
            "INSERT INTO fx_rates (base, quote, as_of, source, rate) "
            "VALUES ('USD', 'INR', '2015-02-20', 'manual', '62.00')"
        )
    assert book.gains().incomplete_rows[0].fx_missing_date == date(2015, 1, 31)
    pack = book.pack()
    assert [(m.status, m.what_to_enter) for m in pack.missing if m.kind == "sale"] == [
        ("needs_fx_rate", "Enter the USD exchange rate for 2015-01-31 in Settings.")
    ]


def test_a_vest_sale_asks_for_the_employers_value_and_then_the_sales_own_rate(book: Book) -> None:
    inst = book.share()
    book.resident()
    book.add(inst, "RSU_VEST", "2027-01-04", "2", "150")
    book.add(inst, "SELL", "2027-02-03", "2", "160")
    ledger = book.ledger(date(2027, 2, 15))
    pack = build_tax_pack(
        ledger=ledger,
        gains=realized_gains(ledger, FY, PAN_A),
        income=compute_income(ledger, FY, pan=PAN_A),
    )
    [item] = pack.missing
    assert item.what_to_enter.endswith(
        "This sale also needs a rate. Enter the USD exchange rate for 2027-01-31 in Settings."
    )


def test_foreign_shares_are_left_out_of_harvesting(book: Book) -> None:
    inst = book.share()
    book.add(inst, "BUY", "2024-01-15", "10", "150")
    with write_tx(book.conn):
        book.conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, '2026-12-18', 'manual', '100', 'USD')",
            (inst,),
        )
    book.resident()
    res = tax_harvesting(book.ledger(), FY, PAN_A)
    assert [r.message for left in res.left_out for r in left.reasons] == [
        "Foreign holdings are left out of harvesting suggestions."
    ]


# --- One ledger, two bases ---------------------------------------------------------------------


def test_rupee_rows_are_the_same_with_and_without_foreign_shares(book: Book) -> None:
    indian = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    book.add(indian, "BUY", "2025-01-15", "10", "100", currency="INR")
    book.add(indian, "SELL", "2026-11-16", "10", "400", currency="INR")
    before = book.gains()
    assert before.foreign_tax is None and before.other_method is None
    assert set(book.pack().files) == set(PACK_FILES)
    _sample_sale(book)
    book.resident()
    after = [r for r in book.gains().rows if r.foreign is None]
    assert [dataclasses.asdict(r) for r in after] == [dataclasses.asdict(r) for r in before.rows]


def test_month_end_ledger_holds_only_foreign_shares_and_matches_the_same_lots(book: Book) -> None:
    indian = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    book.add(indian, "BUY", "2025-01-15", "10", "100", currency="INR")
    inst = _sample_sale(book)
    ledger = book.ledger()
    tax_ledger = tax_basis_ledger(ledger)
    assert {ev.instrument_id for ev in tax_ledger.events} == {inst}
    assert tax_basis_ledger(tax_ledger) is tax_ledger

    def key(rep):
        return [
            (m.lot_id, m.sell_event_id, m.units)
            for m in rep.closed_matches
            if m.instrument_id == inst
        ]

    assert key(tax_basis_replay(ledger, None)) == key(replay_lots(ledger))
    # An earlier date replays without the later sale, whatever was replayed first.
    assert tax_basis_replay(ledger, date(2026, 1, 1)).closed_matches == []
    assert len(tax_basis_replay(ledger, None).closed_matches) == 1


# --- Dividends ---------------------------------------------------------------------------------


def _dividend(book: Book, day: str = "2024-08-15", *, tax_date: str | None = "2024-09-03") -> int:
    detail: dict[str, object] = {"foreign_tax_withheld": "25", "dividend_tax_country": "US"}
    if tax_date:
        detail["dividend_tax_date"] = tax_date
    return book.add(book.share(), "DIVIDEND", day, "0", "0", amount="100", detail=detail)


def test_dividend_and_its_foreign_tax_use_their_own_month_ends(book: Book) -> None:
    _dividend(book)
    book.resident(fy="2024-25")
    inc = compute_income(book.ledger(), "2024-25", pan=PAN_A)
    [row] = inc.events
    assert (row.amount, row.taxable_amount) == (Decimal("8332.00"), Decimal("8332.00"))
    assert row.foreign is not None and row.foreign.foreign_tax == Decimal("2087.50")
    assert (inc.taxable_dividend, inc.total_income) == (Decimal("8332.00"), Decimal("8332.00"))
    assert row.rule_evidence == "unverified" and inc.not_verified
    assert inc.foreign_tax is not None and inc.foreign_tax.residency == "yes"


def test_tax_figures_wait_until_sbi_rates_reach_the_month_end(book: Book) -> None:
    inst = book.share()
    book.resident()
    # The bundled rates stop on 23 December and the last synced one is for the 28th.
    book.rate("2026-12-28", "92", source="sbi_tt_buy")
    book.add(inst, "BUY", "2026-05-15", "10", "100")
    sale = book.add(inst, "SELL", "2027-01-04", "4", "150")
    book.add(
        inst, "DIVIDEND", "2027-01-04", "0", "0", amount="10",
        detail={"foreign_tax_withheld": "1.50"},
    )
    vest = {RSU_EMPLOYER_TAX_INR_KEY: "9000"}
    free = book.add(inst, "RSU_VEST", "2027-01-04", "2", "150", detail=vest)
    charged = book.add(inst, "RSU_VEST", "2027-01-04", "2", "150", fees="3", detail=vest)
    wanted = date(2026, 12, 31)

    ledger = book.ledger(date(2027, 1, 15))
    gains = realized_gains(ledger, FY, PAN_A)
    assert gains.rows == []
    [left_out] = gains.incomplete_rows
    assert (left_out.status, left_out.fx_missing_date) == ("needs_fx_rate", wanted)
    pack = build_tax_pack(ledger=ledger, gains=gains, income=compute_income(ledger, FY, pan=PAN_A))
    asked = "Enter the USD exchange rate for 2026-12-31 in Settings."
    assert [m.what_to_enter for m in pack.missing if m.kind == "sale"] == [asked]
    assert [r["What To Enter"] for r in _csv_rows(pack, "sales_left_out.csv")] == [asked]
    [paid] = compute_income(ledger, FY, pan=PAN_A).events
    assert paid.foreign is not None
    assert (paid.foreign.gross, paid.foreign.foreign_tax) == (None, None)
    assert (paid.foreign.gross_missing_for, paid.foreign.foreign_tax_missing_for) == (
        wanted,
        wanted,
    )
    # A vest at the employer's rupee value needs a rate only for its fees.
    taxed = {ev.id: ev for ev in tax_basis_ledger(ledger).events}
    assert (taxed[free].price, taxed[free].fx_missing_date) == (Decimal("9000"), None)
    assert taxed[charged].fx_missing_date == wanted
    assert price_on_status(tax_basis_ledger(ledger), inst, date(2027, 1, 4)) == (None, wanted)
    # What was paid and what it is worth still use the trade day's latest rate.
    [booked] = [ev for ev in ledger.events if ev.id == sale]
    assert (booked.amount, booked.fx_date) == (Decimal("55200"), date(2026, 12, 28))
    value, _missing = price_on_status(ledger, inst, date(2027, 1, 4))
    assert value is not None and value.price == Decimal("13800")

    book.rate("2026-12-31", "93")
    ledger = book.ledger(date(2027, 1, 15))
    [row] = realized_gains(ledger, FY, PAN_A).rows
    assert row.sale_consideration == Decimal("55800.00")
    [paid] = compute_income(ledger, FY, pan=PAN_A).events
    assert paid.foreign is not None
    assert (paid.foreign.gross, paid.foreign.foreign_tax) == (
        Decimal("930.00"),
        Decimal("139.50"),
    )


def test_a_missing_foreign_tax_rate_keeps_the_dividend_and_names_the_date(book: Book) -> None:
    _dividend(book, "2020-02-10", tax_date="2019-12-10")
    with write_tx(book.conn):
        book.conn.execute(
            "INSERT INTO fx_rates (base, quote, as_of, source, rate) "
            "VALUES ('USD', 'INR', '2020-01-31', 'manual', '71.00')"
        )
    book.resident(fy="2019-20")
    ledger = book.ledger()
    store = ledger.fx_store
    assert store is not None
    ledger = dataclasses.replace(ledger, fx_store=dataclasses.replace(store, bundled={}, sbi={}))
    inc = compute_income(ledger, "2019-20", pan=PAN_A)
    [row] = inc.events
    assert row.taxable_amount == inc.taxable_dividend == Decimal("7100.00")
    assert row.foreign is not None and row.foreign.foreign_tax is None
    assert row.foreign.foreign_tax_missing_for == date(2019, 11, 30)
    assert any("2019-11-30" in (r.detail or "") for r in row.quality.reasons)
    pack = build_tax_pack(ledger=ledger, gains=realized_gains(ledger, "2019-20", PAN_A), income=inc)
    assert [m.what_to_enter for m in pack.missing] == [
        "Enter the USD exchange rate for 2019-11-30 in Settings."
    ]


def test_family_income_checks_residency_for_each_person(book: Book) -> None:
    inst = book.share()
    for pan in (PAN_A, PAN_B):
        book.add(inst, "DIVIDEND", "2024-08-15", "0", "0", amount="100", pan=pan)
    book.resident(fy="2024-25", pan=PAN_B)
    inc = compute_income(book.ledger(), "2024-25")
    assert {e.owner_pan: e.tax_bucket for e in inc.events} == {
        PAN_A: "manual_foreign_income",
        PAN_B: "taxable_ifos",
    }
    assert inc.foreign_tax is None


# --- Tax pack ----------------------------------------------------------------------------------


def test_pack_adds_both_methods_and_the_disclaimer(book: Book) -> None:
    _sample_sale(book)
    _dividend(book, "2026-08-14", tax_date="2026-09-03")
    book.resident()
    pack = book.pack()
    assert pack.complete is True
    assert set(pack.files) == {
        *PACK_FILES,
        "foreign_sales.csv",
        "foreign_dividends.csv",
        "foreign_tax.csv",
    }
    rows = _csv_rows(pack, "foreign_sales.csv")
    sale = rows[0]
    assert (sale["Gain"], sale["Other Method Gain"]) == ("83422.00", "66052.00")
    assert (sale["Purchase Rate"], sale["Sale Rate"]) == ("82.78", "94.36")
    assert sale["Evidence"] == "Not verified"
    totals = {r["Term"]: (r["Gain"], r["Other Method Gain"]) for r in rows if r["Row Type"] == "total"}
    assert totals == {"STCG": ("0.00", "0.00"), "LTCG": ("83422.00", "66052.00")}
    [dividend] = _csv_rows(pack, "foreign_dividends.csv")
    assert (dividend["Dividend (Currency)"], dividend["Foreign Tax (Currency)"]) == ("100.00", "25.00")
    assert dividend["Dividend Rate For"] == "2026-07-31"
    assert dividend["Foreign Tax Rate For"] == "2026-08-31"
    page = _summary(pack)
    assert FOREIGN_TAX_DISCLAIMER.replace("'", "&#x27;") in page
    assert PAN_A not in page


def test_pack_says_an_employee_share_keeps_its_rupee_cost_in_the_other_method(book: Book) -> None:
    _employee_sale(book, "RSU_VEST", "420", {"employer_tax_inr_per_share": "36500"})
    pack = book.pack()
    rows = _csv_rows(pack, "foreign_sales.csv")
    assert rows[0]["Other Method Gain"] == "not applicable"
    assert [(r["Term"], r["Other Method Gain"]) for r in rows if r["Row Type"] == "total"] == [
        ("STCG", "106800.00"),
        ("LTCG", "0.00"),
    ]
    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as zf:
        text = zf.read("foreign_sales.csv").decode()
    assert "Includes 1 employee share sale at the same rupee cost." in text


def test_employer_value_is_asked_on_the_vest_after_a_transfer_between_own_accounts(
    book: Book,
) -> None:
    inst = book.share(company=None)
    vest = book.add(inst, "RSU_VEST", "2025-02-20", "10", "100")
    with write_tx(book.conn):
        other = int(
            book.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('broker', 'Second Broker', 'ACC-9', ?, '2020-01-01')",
                (PAN_A,),
            ).lastrowid
        )
    first = book.accounts[PAN_A]
    book.add(inst, "TRANSFER_OUT", "2025-06-10", "10", "0")
    book.accounts[PAN_A] = other
    book.add(inst, "TRANSFER_IN", "2025-06-10", "10", "0")
    book.add(inst, "SELL", "2026-11-16", "10", "120")
    book.accounts[PAN_A] = first
    book.resident()
    rep = book.gains()
    [row] = rep.rows
    assert row.foreign is not None and row.foreign.needs_employer_value
    assert row.foreign.origin_event_id == vest


def test_disclaimer_is_the_agreed_text() -> None:
    assert FOREIGN_TAX_DISCLAIMER == (
        "Best effort, not verified. Tax rules don't clearly say which exchange rate to use for "
        "what you paid. Chavanni uses the month-end rate before each purchase and sale. The tax "
        "pack also shows the other common method. Ask a chartered accountant which to use."
    )


# --- API, Quality and MCP ----------------------------------------------------------------------


def test_answers_and_employer_value_through_the_api(
    book: Book, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("chavanni.core.clock.today_ist", lambda: AS_OF)
    market = book.share("Market Inc", company=None)
    book.add(market, "BUY", "2024-01-15", "10", "150")
    book.add(market, "SELL", "2026-11-16", "10", "220")
    vested = book.share("Employer Inc", company=None)
    vest = book.add(vested, "RSU_VEST", "2025-02-20", "10", "420", detail={"rsu_vest_key": "v1"})
    book.add(vested, "SELL", "2026-11-16", "10", "500")
    client = book.client()
    pan_id = pan_ids(book.conn)[PAN_A]
    params = {"fy": FY, "pan_id": pan_id}

    def gains() -> dict:
        return client.get("/api/gains", params=params).json()

    first = gains()
    assert first["rows"] == []
    assert first["foreign_tax"] == {"residency": "unknown", "disclaimer": FOREIGN_TAX_DISCLAIMER}
    link = next(
        r["quality"]["link_path"]
        for r in first["incomplete_rows"]
        if r["instrument_name"] == "Employer Inc"
    )
    assert f"fy={FY}" in link

    health = build_data_health(book.ledger(), book.conn, book.cfg, pan=PAN_A)
    asked = [i["subject"] for i in health["items"] if i["code"] == "foreign_kind_not_known"]
    assert asked == ["Market Inc"]
    saved = client.put(
        "/api/instruments/company-share/batch",
        json={"answers": [{"instrument_id": market, "company_share": True}]},
        headers=HDRS,
    )
    assert saved.status_code == 200, saved.text
    body = {"pan_id": pan_id, "fy": FY, "resident_ordinarily": True}
    assert client.put("/api/tax/residency", json=body, headers=HDRS).status_code == 200

    rows = {r["instrument_name"]: r for r in gains()["rows"]}
    assert rows["Market Inc"]["foreign"]["other_gain"] == "66052.00"
    assert "lot_event" in rows["Employer Inc"]["foreign"]
    assert rows["Employer Inc"]["foreign"]["lot_event"]["id"] == vest
    patched = client.patch(
        f"/api/events/{vest}", json={"employer_tax_inr_per_share": "36500"}, headers=HDRS
    )
    assert patched.status_code == 200, patched.text
    after = gains()
    rows = {r["instrument_name"]: r for r in after["rows"]}
    assert rows["Employer Inc"]["gain"] == "106800.00"
    assert after["other_method"]["employee_sales"] == 1

    # The same figures reach connected apps, and another person's answer does not.
    reads = create_ext_read_service(
        lambda: book.cfg, lambda: TokenScope(allowed_pan_ids=None)
    )
    shared = reads.get_realized_gains(fy=FY, pan=PAN_A)
    assert shared["foreign_tax"]["residency"] == "yes"

    cleared = client.put(
        "/api/tax/residency", json={**body, "resident_ordinarily": None}, headers=HDRS
    )
    assert cleared.status_code == 200
    assert gains()["foreign_tax"]["residency"] == "unknown"


@pytest.mark.parametrize(
    ("change", "status"),
    [({"pan_id": "missing"}, 404), ({"fy": "2026-28"}, 400), ({"resident_ordinarily": "yes"}, 422)],
)
def test_residency_api_refuses_bad_answers(
    book: Book, change: dict[str, object], status: int
) -> None:
    client = book.client()
    pan_id = pan_ids(book.conn)[PAN_A]
    body = {"pan_id": pan_id, "fy": FY, "resident_ordinarily": True, **change}
    assert client.put("/api/tax/residency", json=body, headers=HDRS).status_code == status
    assert book.conn.execute("SELECT count(*) FROM tax_residency").fetchone()[0] == 0


def test_company_question_is_only_for_foreign_shares(book: Book) -> None:
    indian = book.share("Indian Ltd", currency="INR", isin="INE002A01018")
    with pytest.raises(ValueError, match="foreign currency"):
        set_company_share_batch(book.conn, [(indian, True)])
    with pytest.raises(LookupError):
        set_company_share_batch(book.conn, [(9999, True)])


def test_limited_access_sees_only_its_own_persons_answer(book: Book) -> None:
    _sample_sale(book)
    book.resident(True)
    book.resident(True, pan=PAN_B)
    limited = restrict_ledger(book.ledger(), {PAN_A})
    assert limited.tax_residency == {(PAN_A, FY): True}


def test_statement_takes_the_employers_value_on_a_foreign_buy_only(book: Book) -> None:
    header = (
        "account,pan,kind,ticker,name,event_type,trade_date,quantity,price,amount,fees,currency,"
        "employer_tax_inr_per_share\n"
    )
    row = f"ET-1,{PAN_A},equity,EXMP,Example Inc,BUY,2025-02-20,10,100,1000,0,%s,8620\n"
    [event] = parse_chavanni_csv((header + row % "USD").encode()).events
    assert event.detail["employer_tax_inr_per_share"] == "8620"
    with pytest.raises(IngestionError, match="foreign currency"):
        parse_chavanni_csv((header + row % "INR").encode())
