"""Fix round for PR #127 (issues #22 and #63): clean SGB prices on load, unknown/known EPF splits,
opening-balance taxable part, one PAN limit, quality per instrument, CSV status and link fixes.
All PANs, names, accounts and statements are made up.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.income import compute_income, export_income_csv
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.nse_bhavcopy import sync_nse_bhavcopy
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.models import FyInterestSplit
from chavanni.core.ledger.quality import (
    EPF_EMPLOYEE_AMOUNT_MISSING,
    EPF_SPLIT_UNKNOWN,
    SGB_PRICE_ESTIMATED,
)
from chavanni.core.pans import pan_ids
from chavanni.core.sgb import (
    clean_sgb_exchange_prices,
    effective_sgb_details,
    sgb_accrued_interest,
    sgb_clean_price,
)
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "QQQQQ1111Q"
TODAY = date(2026, 12, 18)
ORIGIN = {"Origin": "https://localhost"}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC).replace(hour=6)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _setup(base: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=base / "data", config_dir=base / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, '2026-01-01')",
            (PAN,),
        )
    return cfg, conn


def _client(cfg: Config, conn: sqlite3.Connection) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _pid(conn: sqlite3.Connection) -> str:
    return pan_ids(conn)[PAN]


def _account(conn: sqlite3.Connection, kind: str = "demat", ext: str = "D1", pan: str = PAN) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES (?, ?, ?, ?, '2026-01-01')",
                (kind, "Broker" if kind == "demat" else "EPFO", ext, pan),
            ).lastrowid
        )


def _instrument(
    conn: sqlite3.Connection,
    kind: str,
    name: str,
    *,
    isin: str | None = None,
    ticker: str | None = None,
    metadata: dict | None = None,
) -> int:
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, metadata) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    kind,
                    isin,
                    ticker,
                    "NSE" if kind in ("sgb", "equity") else None,
                    name,
                    json.dumps(metadata or {}),
                ),
            ).lastrowid
        )


def _event(
    conn: sqlite3.Connection,
    acc: int,
    inst: int,
    event_type: str,
    on: str,
    amount: str,
    *,
    quantity: str = "1",
    price: str = "1",
    detail: dict | None = None,
    dedup: str | None = None,
) -> int:
    detail = detail or {}
    dedup = dedup or (
        f"{inst}:{event_type}:{on}:{amount}:{quantity}:{price}:"
        f"{json.dumps(detail, sort_keys=True)}:{id(detail)}"
    )
    with write_tx(conn):
        return int(
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
                "quantity, price, amount, fees, source_kind, dedup_key, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, '0', 'manual', ?, ?, '2026-01-01')",
                (event_type, acc, inst, on, quantity, price, amount, dedup, json.dumps(detail)),
            ).lastrowid
        )


def _bhavcopy(rows: list[str]) -> bytes:
    header = "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,ClsPric,PrvsClsgPric\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("bhav.csv", header + "\n".join(rows) + "\n")
    return buf.getvalue()


def _manual_epf(client: TestClient, **overrides: object):
    body: dict[str, object] = {
        "pan": PAN,
        "account_institution": "EPFO",
        "account_external_id": "EPF-1",
        "kind": "epf",
        "ticker": "",
        "name": "EPF Account",
        "event_type": "CONTRIBUTION",
        "trade_date": "2024-05-01",
        "quantity": "1",
        "price": "1",
        "amount": "600000",
        "fees": "0",
        "employee_amount": "300000",
        "employer_amount": "300000",
    }
    body.update(overrides)
    if str(body.get("event_type")) == "OPENING_LOT" and "price" not in overrides:
        body["price"] = str(body.get("amount", "1"))
    return client.post("/api/manual-events", json=body, headers=ORIGIN)


# ---------------------------------------------------------------------------
# 1. Gold bond prices: stored raw for every exchange source, cleaned only when loaded
# ---------------------------------------------------------------------------


def test_sgb_exchange_prices_are_stored_raw_and_cleaned_once_at_load(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    acc = _account(conn)
    feb = _instrument(conn, "sgb", "SGB 2.50% Feb 2032", isin="IN0020230184", ticker="SGBFEB32IV")
    sep = _instrument(conn, "sgb", "SGB 2.50% Sep 2028", isin="IN0020200195", ticker="SGBSEP28VI")
    for inst in (feb, sep):
        _event(conn, acc, inst, "BUY", "2026-12-01", "100000", quantity="10", price="10000")
    sync_nse_bhavcopy(
        conn,
        zip_bytes=_bhavcopy(
            [
                "2026-12-18,2026-12-18,CM,NSE,STK,1,IN0020230184,SGBFEB32IV,GB,13500.00,13400.00",
                "2026-12-18,2026-12-18,CM,NSE,STK,2,IN0020200195,SGBSEP28VI,GB,15000.00,15000.00",
            ]
        ),
    )
    # What the source published is stored unchanged.
    raw = {
        r["isin"]: (Decimal(r["price"]), Decimal(r["prev_close"]))
        for r in conn.execute(
            "SELECT i.isin, p.price, p.prev_close FROM prices p JOIN instruments i ON i.id = p.instrument_id"
        )
    }
    assert raw["IN0020230184"] == (Decimal("13500.00"), Decimal("13400.00"))
    assert raw["IN0020200195"] == (Decimal("15000.00"), Decimal("15000.00"))

    ledger = load_ledger(conn, as_of=TODAY)
    holdings = {h.isin: h for h in compute_holdings(ledger, replay_lots(ledger), pan=PAN)}
    # SGBFEB32IV: 2026-12-18 accrued = 51.05, 2026-12-17 accrued = 50.62.
    # close 13500 -> 13448.95; prev 13400 -> 13349.38; 10 units -> +995.70.
    h = holdings["IN0020230184"]
    assert h.latest_price == Decimal("13448.95")
    assert h.prev_close == Decimal("13349.38")
    assert h.day_change == Decimal("995.70")
    assert h.market_value == Decimal("134489.50")
    # SGBSEP28VI flat dirty 15000/15000: 2026-12-18 accrued 35.40, 17 Dec 35.05.
    # Clean 14964.60 vs 14964.95, 10 units -> -3.50 (near zero, not -3505).
    h2 = holdings["IN0020200195"]
    assert h2.latest_price == Decimal("14964.60")
    assert h2.prev_close == Decimal("14964.95")
    assert h2.day_change == Decimal("-3.50")
    # A 30-rupee dirty rise on the same flat previous close is about +3000 clean on 100 units.
    sync_nse_bhavcopy(
        conn,
        zip_bytes=_bhavcopy(
            ["2026-12-18,2026-12-18,CM,NSE,STK,2,IN0020200195,SGBSEP28VI,GB,15030.00,15000.00"]
        ),
    )
    ledger_rise = load_ledger(conn, as_of=TODAY)
    h2_rise = {
        h.isin: h for h in compute_holdings(ledger_rise, replay_lots(ledger_rise), pan=PAN)
    }["IN0020200195"]
    assert h2_rise.latest_price == Decimal("14994.60")
    assert h2_rise.prev_close == Decimal("14964.95")
    assert (h2_rise.latest_price - h2_rise.prev_close) * 100 == Decimal("2965.00")

    # Same close and previous close: only the one-day accrued coupon shows, -4.30 on 10 units.
    sync_nse_bhavcopy(
        conn,
        zip_bytes=_bhavcopy(
            ["2026-12-18,2026-12-18,CM,NSE,STK,1,IN0020230184,SGBFEB32IV,GB,13400.00,13400.00"]
        ),
    )
    ledger2 = load_ledger(conn, as_of=TODAY)
    h3 = {h.isin: h for h in compute_holdings(ledger2, replay_lots(ledger2), pan=PAN)}["IN0020230184"]
    assert h3.latest_price == Decimal("13348.95")
    assert h3.prev_close == Decimal("13349.38")
    assert h3.day_change == Decimal("-4.30")

    # A user-typed price is not an exchange price and is not cleaned.
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
            "VALUES (?, '2026-12-16', 'manual', '13500.00', NULL, 'INR')",
            (feb,),
        )
    ledger3 = load_ledger(conn, as_of=TODAY)
    manual_pt = next(
        p for p in ledger3.prices_by_inst[feb] if p.source == "manual" and p.as_of == date(2026, 12, 16)
    )
    assert manual_pt.price == Decimal("13500.00")
    assert manual_pt.sgb_price_estimated is False
    conn.close()


def test_sgb_yahoo_historical_prices_use_the_same_cleaning_basis(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    acc = _account(conn)
    inst = _instrument(conn, "sgb", "SGB 2.50% Feb 2032", isin="IN0020230184", ticker="SGBFEB32IV")
    _event(conn, acc, inst, "BUY", "2026-12-01", "100000", quantity="10", price="10000")
    with write_tx(conn):
        for day, close, prev in (
            ("2026-12-17", "15000", "15000"),
            ("2026-12-18", "15000", "15000"),
        ):
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
                "VALUES (?, ?, 'yahoo_historical', ?, ?, 'INR')",
                (inst, day, close, prev),
            )
    ledger = load_ledger(conn, as_of=TODAY)
    p17, p18 = ledger.prices_by_inst[inst]
    assert p17.price == Decimal("14949.38")  # 15000 - accrued to 17 Dec (50.62)
    assert p17.prev_close == Decimal("14949.81")  # prev weekday 16 Dec accrued 50.19
    assert p18.price == Decimal("14948.95")
    # Previous close of 18 Dec is accrued to the newest earlier held exchange date, 17 Dec.
    assert p18.prev_close == Decimal("14949.38")
    conn.close()


def test_sgb_details_saved_later_clean_existing_prices_and_missing_details_are_estimated(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    acc = _account(conn)
    unknown_id = _instrument(conn, "sgb", "Unknown SGB", isin="IN0020999999", ticker="SGBUNK")
    _event(conn, acc, unknown_id, "BUY", "2024-03-01", "50000", quantity="10", price="5000")
    sync_nse_bhavcopy(
        conn,
        zip_bytes=_bhavcopy(
            ["2026-12-18,2026-12-18,CM,NSE,STK,1,IN0020999999,SGBUNK,GB,13500.00,13400.00"]
        ),
    )
    with _client(cfg, conn) as client:
        holding = client.get(f"/api/holdings?pan_id={_pid(conn)}").json()[0]
        assert holding["latest_price"] == "13500.00"  # as published until details are known
        assert holding["quality"]["state"] == "estimated"
        assert any(r["code"] == SGB_PRICE_ESTIMATED for r in holding["quality"]["reasons"])
        assert holding["sgb_details"]["has_user_details"] is False
        assert holding["sgb_details"]["can_edit"] is True
        # Save details without a new sync: stored price stays raw, loaded figures become clean.
        patch = client.patch(
            f"/api/instruments/{unknown_id}/sgb-details",
            json={
                "issue_date": "2024-02-21",
                "maturity_date": "2032-02-21",
                "face_value": "6263",
                "coupon_pct": "2.50",
            },
            headers=ORIGIN,
        )
        assert patch.status_code == 200, patch.text
        assert patch.json()["has_user_details"] is True
        held = client.get(f"/api/holdings/{unknown_id}?pan_id={_pid(conn)}").json()["holding"]
        assert held["latest_price"] == "13448.95"
        assert held["day_change"] == "995.70"
        assert not any(
            r["code"] == SGB_PRICE_ESTIMATED for r in held["quality"]["reasons"]
        )
        stored = Decimal(
            conn.execute(
                "SELECT price FROM prices WHERE instrument_id = ? AND as_of = '2026-12-18'",
                (unknown_id,),
            ).fetchone()[0]
        )
        assert stored == Decimal("13500.00")
        # Coupon 0 is valid (no arbitrary upper limit either).
        zero = client.patch(
            f"/api/instruments/{unknown_id}/sgb-details",
            json={"coupon_pct": "0"},
            headers=ORIGIN,
        )
        assert zero.status_code == 200
        assert Decimal(zero.json()["coupon_pct"]) == Decimal("0")
        held_zero = client.get(f"/api/holdings/{unknown_id}?pan_id={_pid(conn)}").json()["holding"]
        assert held_zero["latest_price"] == "13500.00"
        assert not any(
            r["code"] == SGB_PRICE_ESTIMATED for r in held_zero["quality"]["reasons"]
        )
        high = client.patch(
            f"/api/instruments/{unknown_id}/sgb-details",
            json={"coupon_pct": "20"},
            headers=ORIGIN,
        )
        assert high.status_code == 200
        for bad_coupon in ("-1", "20.01"):
            bad = client.patch(
                f"/api/instruments/{unknown_id}/sgb-details",
                json={"coupon_pct": bad_coupon},
                headers=ORIGIN,
            )
            assert bad.status_code == 400, bad_coupon
        # Clearing the coupon makes the clean basis unknown again -> estimated, raw price.
        cleared = client.patch(
            f"/api/instruments/{unknown_id}/sgb-details",
            json={"coupon_pct": ""},
            headers=ORIGIN,
        )
        assert cleared.status_code == 200
        assert cleared.json()["coupon_pct"] is None
        held_est = client.get(f"/api/holdings/{unknown_id}?pan_id={_pid(conn)}").json()["holding"]
        assert held_est["latest_price"] == "13500.00"
        assert held_est["quality"]["state"] == "estimated"
        assert any(r["code"] == SGB_PRICE_ESTIMATED for r in held_est["quality"]["reasons"])
    conn.close()


def test_sgb_missing_coupon_is_never_assumed_to_be_2_5() -> None:
    details = effective_sgb_details(
        "IN0020999999",
        {"issue_date": "2024-01-01", "maturity_date": "2032-01-01", "face_value": "1000"},
    )
    assert details.coupon_pct is None
    assert not details.complete
    assert not details.price_basis_known
    assert sgb_accrued_interest(details, date(2024, 3, 14)) == Decimal("0")
    price, known = sgb_clean_price(details, Decimal("1020"), date(2024, 3, 14))
    assert price == Decimal("1020") and known is False
    zero = effective_sgb_details(
        "IN0020999999",
        {
            "issue_date": "2024-01-01",
            "maturity_date": "2032-01-01",
            "face_value": "1000",
            "coupon_pct": "0",
        },
    )
    assert zero.coupon_pct == Decimal("0")
    assert zero.price_basis_known is True
    assert clean_sgb_exchange_prices(
        "IN0020999999",
        {
            "issue_date": "2024-01-01",
            "maturity_date": "2032-01-01",
            "face_value": "1000",
            "coupon_pct": "0",
        },
        [(date(2024, 3, 14), "nse_bhavcopy", Decimal("1020"), Decimal("1019"))],
    ) == ([(Decimal("1020"), Decimal("1019"))], False)


# ---------------------------------------------------------------------------
# 2. EPF split unknown, never 0; opening balance taxable part; withdrawal edge cases
# ---------------------------------------------------------------------------


def test_epf_post_2021_opening_balance_without_taxable_part_is_unknown_until_given(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    acc = _account(conn, kind="fixed_income", ext="EPF-OPEN")
    inst = _instrument(conn, "epf", "EPF Open")
    opening_id = _event(conn, acc, inst, "OPENING_LOT", "2024-04-01", "3000000")
    _event(conn, acc, inst, "INTEREST", "2025-03-31", "240000")
    ledger = load_ledger(conn, as_of=date(2026, 6, 30))
    inc = compute_income(ledger, "2024-25", pan=PAN)
    assert inc.events[0].taxable_amount is None
    assert inc.events[0].exempt_amount is None
    assert inc.events[0].tax_bucket == "unknown"
    assert (inc.taxable_interest, inc.exempt_interest) == (None, None)
    assert inc.unknown_interest == Decimal("240000.00")
    assert inc.quality.state == "incomplete"
    assert any(r.code == EPF_SPLIT_UNKNOWN for r in inc.quality.reasons)
    assert inc.events[0].quality.state == "unknown"

    with _client(cfg, conn) as client:
        patch = client.patch(
            f"/api/events/{opening_id}",
            json={"taxable_corpus": "500000"},
            headers=ORIGIN,
        )
        assert patch.status_code == 200, patch.text
        assert patch.json()["taxable_corpus"] == "500000.00"
        inc2 = client.get(f"/api/income?fy=2024-25&pan_id={_pid(conn)}").json()
        assert inc2["events"][0]["taxable_amount"] == "40000.00"
        assert inc2["events"][0]["exempt_amount"] == "200000.00"
        assert inc2["taxable_interest"] == "40000.00"
        assert inc2["exempt_interest"] == "200000.00"
        assert inc2["unknown_interest"] == "0.00"
        assert inc2["quality"]["state"] == "exact"
        # Validation: over the balance, negative, and on non-opening/non-EPF are refused.
        new_opening_id = patch.json()["id"]
        for bad_body in (
            {"taxable_corpus": "3000001"},
            {"taxable_corpus": "-1"},
        ):
            bad = client.patch(
                f"/api/events/{new_opening_id}", json=bad_body, headers=ORIGIN
            )
            assert bad.status_code == 400, bad.text
        bad_other = client.patch(
            f"/api/events/{new_opening_id}",
            json={"event_type": "CONTRIBUTION", "taxable_corpus": "10"},
            headers=ORIGIN,
        )
        assert bad_other.status_code == 400
        # Clearing it returns to unknown.
        cleared = client.patch(
            f"/api/events/{new_opening_id}",
            json={"taxable_corpus": ""},
            headers=ORIGIN,
        )
        assert cleared.status_code == 200
        inc3 = client.get(f"/api/income?fy=2024-25&pan_id={_pid(conn)}").json()
        assert inc3["unknown_interest"] == "240000.00"
        assert inc3["quality"]["state"] == "incomplete"
    conn.close()


def test_epf_pre_2021_opening_balance_stays_known_non_taxable(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    acc = _account(conn, kind="fixed_income", ext="EPF-OLD")
    inst = _instrument(conn, "epf", "EPF Old")
    _event(conn, acc, inst, "OPENING_LOT", "2020-04-01", "300000")
    _event(conn, acc, inst, "INTEREST", "2025-03-31", "50000")
    ledger = load_ledger(conn, as_of=date(2026, 6, 30))
    inc = compute_income(ledger, "2024-25", pan=PAN)
    assert inc.events[0].taxable_amount == Decimal("0.00")
    assert inc.events[0].exempt_amount == Decimal("50000.00")
    assert inc.exempt_interest == Decimal("50000.00")
    assert inc.unknown_interest == Decimal("0.00")
    assert inc.quality.state == "exact"
    conn.close()


def test_epf_interest_after_full_withdrawal_is_unknown_and_before_is_known(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    acc = _account(conn, kind="fixed_income", ext="EPF-WD")
    inst = _instrument(conn, "epf", "EPF WD")
    _event(
        conn, acc, inst, "CONTRIBUTION", "2025-04-30", "600000",
        detail={"employee_amount": "500000", "employer_amount": "100000"},
    )
    _event(conn, acc, inst, "WITHDRAWAL", "2026-01-30", "600000")
    _event(conn, acc, inst, "INTEREST", "2026-03-31", "30000")
    ledger = load_ledger(conn, as_of=date(2026, 6, 30))
    inc = compute_income(ledger, "2025-26", pan=PAN)
    assert inc.events[0].taxable_amount is None
    assert inc.events[0].exempt_amount is None
    assert (inc.taxable_interest, inc.exempt_interest) == (None, None)
    assert inc.unknown_interest == Decimal("30000.00")
    assert inc.quality.state == "incomplete"
    assert any(r.code == EPF_SPLIT_UNKNOWN for r in inc.quality.reasons)

    # Withdrawal one rupee short leaves a known taxable corpus of ₹1: interest is fully taxable.
    acc2 = _account(conn, kind="fixed_income", ext="EPF-WD2")
    inst2 = _instrument(conn, "epf", "EPF WD2")
    _event(
        conn, acc2, inst2, "CONTRIBUTION", "2025-04-30", "600000",
        detail={"employee_amount": "500000", "employer_amount": "100000"},
    )
    _event(conn, acc2, inst2, "WITHDRAWAL", "2026-01-30", "599999")
    _event(conn, acc2, inst2, "INTEREST", "2026-03-31", "30000")
    ledger2 = load_ledger(conn, as_of=date(2026, 6, 30))
    inc2 = compute_income(ledger2, "2025-26", pan=PAN)
    row = next(e for e in inc2.events if e.instrument_name == "EPF WD2")
    assert (row.taxable_amount, row.exempt_amount) == (Decimal("30000.00"), Decimal("0.00"))
    conn.close()


def test_epf_opening_balance_taxable_part_entry_and_csv(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        r = _manual_epf(
            client,
            event_type="OPENING_LOT",
            trade_date="2024-04-01",
            amount="3000000",
            employee_amount=None,
            employer_amount=None,
            taxable_corpus="500000",
        )
        assert r.status_code == 200, r.text
        ev = next(
            e
            for e in client.get(f"/api/events?pan_id={_pid(conn)}").json()
            if e["event_type"] == "OPENING_LOT"
        )
        assert ev["taxable_corpus"] == "500000.00"
    raw = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,employee_amount,employer_amount,taxable_corpus\n"
        f"EPF-CSV,{PAN},epf,,,EPF CSV,OPENING_LOT,2024-04-01,1,3000000,3000000,0,,,500000\n"
    ).encode()
    parsed = parse_chavanni_csv(raw)
    assert parsed.events[0].detail == {"taxable_corpus": "500000"}
    bad = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,taxable_corpus\n"
        f"EPF-CSV,{PAN},epf,,,EPF CSV,OPENING_LOT,2020-04-01,1,3000000,3000000,0,500000\n"
    ).encode()
    with pytest.raises(Exception) as exc:
        parse_chavanni_csv(bad)
    assert "before 1 April 2021" in str(exc.value)
    conn.close()


def test_epf_same_day_entries_apply_contribution_then_interest_then_withdrawal(tmp_path: Path) -> None:
    def run(base: Path, order: list[str]) -> FyInterestSplit:
        _cfg, conn = _setup(base)
        acc = _account(conn, kind="fixed_income", ext="EPF-SAME")
        inst = _instrument(conn, "epf", "EPF Same Day")
        events = {
            "contribution": ("CONTRIBUTION", "600000", {"employee_amount": "500000", "employer_amount": "100000"}),
            "interest": ("INTEREST", "30000", {}),
            "withdrawal": ("WITHDRAWAL", "600000", {}),
        }
        ids = {}
        for key in order:
            ev_type, amount, detail = events[key]
            ids[key] = _event(conn, acc, inst, ev_type, "2025-04-30", amount, detail=detail, dedup=key)
        ledger = load_ledger(conn, as_of=date(2026, 6, 30))
        state = replay_lots(ledger).cash_balances[(acc, inst)]
        split = state.epf_interest_splits[ids["interest"]]
        conn.close()
        return split

    first = run(tmp_path / "a", ["contribution", "interest", "withdrawal"])
    second = run(tmp_path / "b", ["withdrawal", "interest", "contribution"])
    # Contribution creates taxable corpus 250k/600k; interest before withdrawal: 30k * 250/600.
    assert first == FyInterestSplit(taxable=Decimal("12500.00"), exempt=Decimal("17500.00"))
    assert second == first


# ---------------------------------------------------------------------------
# 3/6. One PAN limit across accounts, missing split only in its year and later
# ---------------------------------------------------------------------------


def test_epf_limit_is_one_per_pan_across_two_accounts_and_insertion_order_independent(
    tmp_path: Path,
) -> None:
    def run(base: Path, reverse_insert: bool) -> Decimal:
        _cfg, conn = _setup(base)
        acc_a = _account(conn, kind="fixed_income", ext="EPF-A")
        acc_b = _account(conn, kind="fixed_income", ext="EPF-B")
        inst_a = _instrument(conn, "epf", "EPF A")
        inst_b = _instrument(conn, "epf", "EPF B")
        entries = [
            (acc_a, inst_a, {"employee_amount": "200000", "employer_amount": "100000"}, "A"),
            (acc_b, inst_b, {"employee_amount": "200000", "employer_amount": "100000"}, "B"),
        ]
        if reverse_insert:
            entries.reverse()
        for acc, inst, detail, tag in entries:
            _event(conn, acc, inst, "CONTRIBUTION", "2024-04-01", "300000", detail=detail, dedup=f"c{tag}")
            _event(conn, acc, inst, "INTEREST", "2025-03-31", "50000", dedup=f"i{tag}")
        ledger = load_ledger(conn, as_of=date(2026, 6, 30))
        inc = compute_income(ledger, "2024-25", pan=PAN)
        # Employee 4L total, threshold 2.5L: account A (sorted first) all exempt; B 1.5L taxable
        # of 3L corpus -> 25k taxable of 50k interest. Total 25k, not 0 per account.
        assert inc.taxable_interest == Decimal("25000.00")
        assert inc.exempt_interest == Decimal("75000.00")
        by_inst = {r.instrument_name: r for r in inc.by_instrument}
        assert by_inst["EPF A"].taxable_amount == Decimal("0.00")
        assert by_inst["EPF B"].taxable_amount == Decimal("25000.00")
        state_a = replay_lots(ledger).cash_balances[(acc_a, inst_a)]
        state_b = replay_lots(ledger).cash_balances[(acc_b, inst_b)]
        assert state_a.taxable_interest == Decimal("0.00")
        assert state_b.taxable_interest == Decimal("25000.00")
        conn.close()
        return inc.taxable_interest

    assert run(tmp_path / "a", False) == run(tmp_path / "b", True) == Decimal("25000.00")


def test_epf_five_lakh_limit_is_checked_over_all_accounts_of_one_pan(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    acc_a = _account(conn, kind="fixed_income", ext="EPF-A")
    acc_b = _account(conn, kind="fixed_income", ext="EPF-B")
    inst_a = _instrument(conn, "epf", "EPF A")
    inst_b = _instrument(conn, "epf", "EPF B")
    _event(
        conn, acc_a, inst_a, "CONTRIBUTION", "2024-04-01", "400000",
        detail={"employee_amount": "400000", "employer_amount": "0"}, dedup="a",
    )
    _event(conn, acc_a, inst_a, "INTEREST", "2025-03-31", "40000", dedup="ai")
    _event(
        conn, acc_b, inst_b, "CONTRIBUTION", "2024-04-01", "300000",
        detail={"employee_amount": "200000", "employer_amount": "100000"}, dedup="b",
    )
    _event(conn, acc_b, inst_b, "INTEREST", "2025-03-31", "30000", dedup="bi")
    ledger = load_ledger(conn, as_of=date(2026, 6, 30))
    inc = compute_income(ledger, "2024-25", pan=PAN)
    # Account B has an employer amount, so the whole year uses 2.5L across both accounts:
    # A gets 250k exempt + 150k taxable; B gets 0 exempt + 200k taxable.
    # A interest 40k * 150/400 = 15k; B interest 30k * 200/300 = 20k; total 35k.
    assert inc.taxable_interest == Decimal("35000.00")
    assert inc.exempt_interest == Decimal("35000.00")
    conn.close()


def test_epf_missing_split_affects_its_fy_and_later_not_earlier_and_by_instrument_quality(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        r = _manual_epf(
            client,
            event_type="OPENING_LOT",
            trade_date="2020-04-01",
            amount="100000",
            employee_amount=None,
            employer_amount=None,
        )
        assert r.status_code == 200
        r2 = _manual_epf(
            client,
            event_type="INTEREST",
            trade_date="2022-03-31",
            amount="10000",
            employee_amount=None,
            employer_amount=None,
        )
        assert r2.status_code == 200
        r3 = _manual_epf(
            client,
            event_type="CONTRIBUTION",
            trade_date="2024-05-01",
            amount="500000",
            employee_amount=None,
            employer_amount=None,
        )
        assert r3.status_code == 200
        r4 = _manual_epf(
            client,
            event_type="INTEREST",
            trade_date="2025-03-31",
            amount="50000",
            employee_amount=None,
            employer_amount=None,
        )
        assert r4.status_code == 200
        early = client.get(f"/api/income?fy=2021-22&pan_id={_pid(conn)}").json()
        assert early["quality"]["state"] == "exact"
        assert early["events"][0]["quality"]["state"] == "exact"
        assert all(
            x["code"] != EPF_EMPLOYEE_AMOUNT_MISSING for x in early["quality"]["reasons"]
        )
        late = client.get(f"/api/income?fy=2024-25&pan_id={_pid(conn)}").json()
        assert late["quality"]["state"] == "estimated"
        assert late["by_instrument"][0]["quality"]["state"] == "estimated"
        assert any(
            x["code"] == EPF_EMPLOYEE_AMOUNT_MISSING
            for x in late["by_instrument"][0]["quality"]["reasons"]
        )
        assert any(x["code"] == EPF_EMPLOYEE_AMOUNT_MISSING for x in late["quality"]["reasons"])
    conn.close()


def test_epf_missing_split_link_points_to_the_contribution_in_its_own_account(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        rst = _manual_epf(
            client,
            account_external_id="EPF-MISSING",
            name="EPF Missing",
            event_type="CONTRIBUTION",
            trade_date="2026-05-01",
            amount="600000",
            employee_amount=None,
            employer_amount=None,
        )
        assert rst.status_code == 200, rst.text
        missing_inst = rst.json()["instrument_id"]
        missing_id = rst.json()["event_id"]
        other = _manual_epf(
            client,
            account_external_id="EPF-OTHER",
            name="EPF Other",
            event_type="CONTRIBUTION",
            trade_date="2026-04-01",
            amount="300000",
            employee_amount="300000",
            employer_amount="0",
        )
        assert other.status_code == 200, other.text
        interest = _manual_epf(
            client,
            account_external_id="EPF-OTHER",
            name="EPF Other",
            event_type="INTEREST",
            trade_date="2026-12-15",
            amount="10000",
            employee_amount=None,
            employer_amount=None,
        )
        assert interest.status_code == 200, interest.text
        inc = client.get("/api/income?fy=2026-27&pan_id=" + _pid(conn)).json()
        reason = next(
            r for r in inc["quality"]["reasons"] if r["code"] == EPF_EMPLOYEE_AMOUNT_MISSING
        )
        assert reason["link_path"] == f"/holdings?instrument={missing_inst}&edit_event={missing_id}"
        detail = client.get(f"/api/holdings/{missing_inst}?pan_id={_pid(conn)}")
        assert detail.status_code == 200
        assert any(e["id"] == missing_id for e in detail.json()["events"])
    conn.close()


# ---------------------------------------------------------------------------
# 8. A holding whose balance is fully withdrawn can still be opened from a quality link
# ---------------------------------------------------------------------------


def test_emptied_epf_holding_detail_is_reachable_for_edit_links(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        r1 = _manual_epf(
            client,
            event_type="CONTRIBUTION",
            trade_date="2024-05-01",
            amount="600000",
            employee_amount=None,
            employer_amount=None,
        )
        assert r1.status_code == 200
        inst_id = r1.json()["instrument_id"]
        contribution_id = r1.json()["event_id"]
        r2 = _manual_epf(
            client,
            event_type="WITHDRAWAL",
            trade_date="2024-06-01",
            amount="600000",
            employee_amount=None,
            employer_amount=None,
        )
        assert r2.status_code == 200
        r3 = _manual_epf(
            client,
            event_type="INTEREST",
            trade_date="2025-03-31",
            amount="30000",
            employee_amount=None,
            employer_amount=None,
        )
        assert r3.status_code == 200
        inc = client.get(f"/api/income?fy=2024-25&pan_id={_pid(conn)}").json()
        links = [
            r["link_path"]
            for r in inc["quality"]["reasons"]
            if r["code"] == EPF_EMPLOYEE_AMOUNT_MISSING
        ]
        assert links == [f"/holdings?instrument={inst_id}&edit_event={contribution_id}"]
        detail = client.get(f"/api/holdings/{inst_id}?pan_id={_pid(conn)}")
        assert detail.status_code == 200, detail.text
        events = detail.json()["events"]
        assert any(e["id"] == contribution_id for e in events)
    conn.close()


# ---------------------------------------------------------------------------
# 9. Two CSV files for one EPF account land in one account/instrument; undo keeps shared rows
# ---------------------------------------------------------------------------


def test_two_csv_files_for_one_epf_account_share_fund_and_undo_keeps_second_file(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    header = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,"
        "employee_amount,employer_amount\n"
    )
    raw1 = (
        header
        + f"EPF-CSV,{PAN},epf,,,EPF Account,CONTRIBUTION,2024-04-01,1,1,400000,0,200000,200000\n"
    ).encode()
    raw2 = (
        header
        + f"EPF-CSV,{PAN},epf,,,EPF Account,CONTRIBUTION,2024-10-01,1,1,400000,0,200000,200000\n"
        + f"EPF-CSV,{PAN},epf,,,EPF Account,INTEREST,2025-03-31,1,1,80000,0,,\n"
    ).encode()
    p1 = preview_import(conn, raw1, "epf1.csv")
    id1 = commit_import(conn, cfg, p1, raw1).import_file_id
    p2 = preview_import(conn, raw2, "epf2.csv")
    commit_import(conn, cfg, p2, raw2)

    active = conn.execute(
        """
        SELECT le.id, le.account_id, le.instrument_id, le.event_type, le.trade_date, le.amount
        FROM ledger_events le
        WHERE le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        ORDER BY le.id
        """
    ).fetchall()
    assert len(active) == 3
    assert len({r["account_id"] for r in active}) == 1
    assert len({r["instrument_id"] for r in active}) == 1
    assert conn.execute(
        "SELECT count(*) FROM accounts WHERE kind = 'fixed_income' AND external_id = 'EPF-CSV'"
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT count(*) FROM instruments WHERE kind = 'epf' AND name = 'EPF Account'"
    ).fetchone()[0] == 1
    ledger = load_ledger(conn, as_of=date(2026, 6, 30))
    inc = compute_income(ledger, "2024-25", pan=PAN)
    assert inc.taxable_interest == Decimal("15000.00")
    assert inc.exempt_interest == Decimal("65000.00")

    reverse_import(conn, id1)
    active_after = conn.execute(
        """
        SELECT event_type, trade_date, amount FROM ledger_events le
        WHERE le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        ORDER BY le.trade_date
        """
    ).fetchall()
    assert [(r["event_type"], r["trade_date"], r["amount"]) for r in active_after] == [
        ("CONTRIBUTION", "2024-10-01", "400000"),
        ("INTEREST", "2025-03-31", "80000"),
    ]
    conn.close()


def test_two_csv_files_with_same_epf_row_undo_older_keeps_the_row_the_newer_supplied(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    header = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,"
        "employee_amount,employer_amount\n"
    )
    shared = f"EPF-SHARED,{PAN},epf,,,Shared EPF,CONTRIBUTION,2024-04-01,1,1,400000,0,300000,100000\n"
    raw_old = (header + shared + f"EPF-SHARED,{PAN},epf,,,Shared EPF,INTEREST,2025-03-31,1,1,40000,0,,\n").encode()
    raw_new = (header + shared + f"EPF-SHARED,{PAN},epf,,,Shared EPF,CONTRIBUTION,2024-10-01,1,1,100000,0,100000,0\n").encode()
    p_old = preview_import(conn, raw_old, "old.csv")
    old_id = commit_import(conn, cfg, p_old, raw_old).import_file_id
    p_new = preview_import(conn, raw_new, "new.csv")
    commit_import(conn, cfg, p_new, raw_new)
    reverse_import(conn, old_id)
    rows = conn.execute(
        """
        SELECT event_type, trade_date, amount FROM ledger_events le
        WHERE le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        ORDER BY le.trade_date
        """
    ).fetchall()
    # The shared April contribution is still supplied by the newer file; only the older file's
    # own interest row went away.
    assert [(r["event_type"], r["trade_date"], r["amount"]) for r in rows] == [
        ("CONTRIBUTION", "2024-04-01", "400000"),
        ("CONTRIBUTION", "2024-10-01", "100000"),
    ]
    conn.close()


# ---------------------------------------------------------------------------
# 10. Small findings: income CSV status column, SGB script date parsing
# ---------------------------------------------------------------------------


def test_income_csv_has_status_column_with_estimated_unknown_and_not_verified(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    with _client(cfg, conn) as client:
        _manual_epf(
            client,
            event_type="CONTRIBUTION",
            trade_date="2024-05-01",
            amount="600000",
            employee_amount=None,
            employer_amount=None,
        )
        _manual_epf(
            client,
            event_type="INTEREST",
            trade_date="2025-03-31",
            amount="60000",
            employee_amount=None,
            employer_amount=None,
        )
        csv_text = client.get(f"/api/income.csv?fy=2024-25&pan_id={_pid(conn)}").text
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        assert rows and "Status" in rows[0]
        status = {r["Event Type"]: r["Status"] for r in rows}
        assert status["INTEREST"] == "estimated; not verified"
    # Unknown split and non-verified row status are also marked.
    _cfg2, conn2 = _setup(tmp_path / "unknown")
    acc = _account(conn2, kind="fixed_income", ext="EPF-UNK")
    inst = _instrument(conn2, "epf", "EPF Unk")
    _event(conn2, acc, inst, "INTEREST", "2025-03-31", "60000")
    ledger = load_ledger(conn2, as_of=date(2026, 6, 30))
    report = compute_income(ledger, "2024-25", pan=PAN)
    report_rows = list(csv.DictReader(io.StringIO(export_income_csv(report))))
    assert report_rows[0]["Status"] == "unknown; not verified"
    conn.close()
    conn2.close()


def test_check_sgb_table_script_date_parsing_works_on_python_312() -> None:
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "check_sgb_table.py"
    spec = importlib.util.spec_from_file_location("check_sgb_table", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._normal_date_token("30-Nov-2015") == "2015-11-30"
    assert mod._normal_date_token("30-Nov-15") == "2015-11-30"


# ---------------------------------------------------------------------------
# Second check: an unknown split is never shown as a zero
# ---------------------------------------------------------------------------


def test_unknown_epf_interest_is_null_everywhere_and_never_zero(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    acc = _account(conn, kind="fixed_income", ext="EPF-U")
    inst = _instrument(conn, "epf", "EPF U")
    _event(conn, acc, inst, "OPENING_LOT", "2026-04-01", "500000")
    _event(conn, acc, inst, "INTEREST", "2026-09-30", "40000")
    with _client(cfg, conn) as client:
        url = f"/api/income?fy=2026-27&pan_id={_pid(conn)}"
        inc = client.get(url).json()
        (row,) = inc["by_instrument"]
        (month,) = [m for m in inc["monthly_series"] if m["month_key"] == "2026-09"]
        assert (row["taxable_amount"], row["exempt_amount"]) == (None, None)
        assert row["quality"]["state"] == "unknown"
        assert (month["taxable_interest"], month["exempt_interest"]) == (None, None)
        assert (inc["taxable_interest"], inc["exempt_interest"]) == (None, None)
        assert row["unknown_interest"] == inc["unknown_interest"] == "40000.00"

        # A known part stays visible next to the unknown one.
        ppf = _instrument(conn, "ppf", "PPF")
        _event(conn, acc, ppf, "INTEREST", "2026-09-30", "1000", dedup="ppf")
        inc = client.get(url).json()
        assert (inc["taxable_interest"], inc["exempt_interest"]) == (None, "1000.00")
        assert inc["quality"]["state"] == "incomplete"


def test_epf_interest_before_april_2021_is_exempt_even_without_a_balance(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    acc = _account(conn, kind="fixed_income", ext="EPF-OLD")
    inst = _instrument(conn, "epf", "EPF Old")
    _event(conn, acc, inst, "INTEREST", "2020-03-31", "60000", dedup="i1")
    _event(
        conn, acc, inst, "CONTRIBUTION", "2021-04-30", "100000", dedup="c1",
        detail={"employee_amount": "100000", "employer_amount": "0"},
    )
    _event(conn, acc, inst, "INTEREST", "2022-03-31", "8000", dedup="i2")
    ledger = load_ledger(conn, as_of=date(2026, 6, 30))
    old = compute_income(ledger, "2019-20", pan=PAN)
    assert (old.taxable_interest, old.exempt_interest) == (Decimal("0.00"), Decimal("60000.00"))
    later = compute_income(ledger, "2021-22", pan=PAN)
    assert (later.taxable_interest, later.exempt_interest) == (Decimal("0.00"), Decimal("8000.00"))


def test_search_shows_the_clean_gold_bond_price_and_a_zero_face_value_is_refused(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    inst = _instrument(conn, "sgb", "Gold Bond", isin="IN0020230184", ticker="SGBFEB32IV")
    unknown = _instrument(conn, "sgb", "Mystery Bond", isin="IN0020990018", ticker="SGBX")
    acc = _account(conn)
    _event(conn, acc, inst, "BUY", "2026-12-01", "62630", quantity="10")
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, prev_close) "
            "VALUES (?, '2026-12-18', 'nse_bhavcopy', '13500', '13400')",
            (inst,),
        )
    with _client(cfg, conn) as client:
        (found,) = [
            r for r in client.get("/api/instruments/search?q=Gold").json() if r["id"] == inst
        ]
        (holding,) = client.get("/api/holdings").json()
        assert Decimal(found["latest_price"]).quantize(Decimal("0.01")) == Decimal("13448.95")
        assert Decimal(holding["latest_price"]).quantize(Decimal("0.01")) == Decimal("13448.95")
        bad = client.patch(
            f"/api/instruments/{unknown}/sgb-details", json={"face_value": "0"}, headers=ORIGIN
        )
        assert bad.status_code == 400, bad.text
        assert "more than 0" in bad.json()["detail"]


@pytest.mark.parametrize("withdrawn", [False, True])
def test_old_interest_alone_does_not_make_later_interest_known(
    tmp_path: Path, withdrawn: bool
) -> None:
    _cfg, conn = _setup(tmp_path)
    acc = _account(conn, kind="fixed_income", ext="EPF-OLD")
    inst = _instrument(conn, "epf", "EPF Old")
    if withdrawn:
        _event(conn, acc, inst, "CONTRIBUTION", "2018-04-30", "100000", dedup="c0")
        _event(conn, acc, inst, "WITHDRAWAL", "2019-04-30", "100000", dedup="w0")
    _event(conn, acc, inst, "INTEREST", "2020-03-31", "60000", dedup="i1")
    _event(conn, acc, inst, "INTEREST", "2023-03-31", "80000", dedup="i2")
    ledger = load_ledger(conn, as_of=date(2026, 6, 30))
    old = compute_income(ledger, "2019-20", pan=PAN)
    assert (old.taxable_interest, old.exempt_interest) == (Decimal("0.00"), Decimal("60000.00"))
    later = compute_income(ledger, "2022-23", pan=PAN)
    assert (later.taxable_interest, later.exempt_interest) == (None, None)
    assert later.unknown_interest == Decimal("80000.00")
