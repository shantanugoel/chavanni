"""Review fixes for event edit validation (#74).

Every test here reproduces a finding from the two reviews of PR #102 (head 48e7fc8).
"""

from __future__ import annotations

import json
import random
import re
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.seed_demo import seed_demo_data
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

ORIGIN = {"Origin": "https://localhost"}
PAN = "ABCDE1234F"


@pytest.fixture
def demo(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    with client:
        yield cfg, conn, client
    conn.close()


def _rows(conn) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0])


def _active_id(conn, event_type: str) -> int:
    row = conn.execute(
        """
        SELECT le.id FROM ledger_events le
        WHERE le.event_type = ?
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        ORDER BY le.id ASC LIMIT 1
        """,
        (event_type,),
    ).fetchone()
    assert row is not None, event_type
    return int(row["id"])


def _manual(client: TestClient, **overrides: object) -> int:
    body: dict[str, object] = {
        "pan": PAN,
        "account_institution": "Manual Test",
        "account_external_id": "EDIT-VALIDATION",
        "kind": "equity",
        "isin": "INE467B01029",
        "name": "TCS Ltd",
        "event_type": "BUY",
        "trade_date": "2025-01-10",
        "quantity": "10",
        "price": "100",
        "amount": "1000.00",
        "fees": "0",
    }
    body.update(overrides)
    r = client.post("/api/manual-events", json=body, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return int(r.json()["event_id"])


def _patch(client: TestClient, event_id: int, body: dict[str, object]):
    return client.patch(f"/api/events/{event_id}", json=body, headers=ORIGIN)


# --------------------------------------------------------------------------------------
# Large/tiny numbers, bounds and no arithmetic 500s
# --------------------------------------------------------------------------------------


def test_patch_large_or_tiny_numbers_are_400_and_overview_stays_up(demo) -> None:
    _cfg, conn, client = demo
    buy = _active_id(conn, "BUY")
    before = _rows(conn)

    bad_bodies = [
        {"amount": "1000000000000000000000000", "quantity": "1"},
        {"quantity": "0.000000000000000000001", "amount": "10000"},
        {"amount": "123456789012345678901234567890", "price": "1"},
        {"amount": "1000000000000000"},  # 16 integer digits
        {"amount": "1.123456789"},  # 9 decimal places
        {"amount": "999999999999999", "quantity": "0.00000001"},  # derived price too large
    ]
    for body in bad_bodies:
        r = _patch(client, buy, body)
        assert r.status_code == 400, (body, r.status_code, r.text)
        assert r.json()["detail"]
        assert _rows(conn) == before
        ov = client.get("/api/overview")
        assert ov.status_code == 200, ov.text

    # Exactly at the bounds is accepted (15 integer digits, 8 decimal places).
    r = _patch(
        client, buy, {"quantity": "1", "amount": "100000000000000", "price": "100000000000000"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert Decimal(body["amount"]) == Decimal("100000000000000")
    assert _rows(conn) == before + 2
    assert client.get("/api/overview").status_code == 200

    # A fresh event can take exactly 8 decimal places.
    ev = _manual(client)
    r = _patch(client, ev, {"fees": "0.12345678"})
    assert r.status_code == 200, r.text
    row = conn.execute("SELECT fees FROM ledger_events WHERE id = ?", (r.json()["id"],)).fetchone()
    assert row["fees"] == "0.12345678"


# --------------------------------------------------------------------------------------
# Plain ASCII decimals only
# --------------------------------------------------------------------------------------


def test_patch_rejects_underscores_unicode_whitespace_and_commas(demo) -> None:
    _cfg, conn, client = demo
    buy = _active_id(conn, "BUY")
    before = _rows(conn)

    cases: list[tuple[str, str, str]] = [
        ("1_0e5", "exponent"),
        ("1e1_0", "exponent"),
        ("1_0e50", "exponent"),
        ("1e5", "exponent"),
        ("1E+5", "exponent"),
        ("1_000", "underscores"),
        ("१२३४५", "ASCII"),
        ("١٢٣٤٥.٥٠", "ASCII"),
        ("１２３４", "ASCII"),
        ("1 000", "spaces"),
        (" 12 .5 ", "spaces"),
        ("12,34", "commas"),
        ("NaN", "finite"),
        ("Infinity", "finite"),
        ("-Infinity", "finite"),
        ("abc", "number"),
    ]
    for raw, needle in cases:
        r = _patch(client, buy, {"amount": raw})
        assert r.status_code == 400, (raw, r.status_code, r.text)
        assert needle in r.json()["detail"], (raw, r.json()["detail"])
        assert _rows(conn) == before

    # Empty values are not plain decimals either.
    for field in ("amount", "quantity", "price", "fees"):
        r = _patch(client, buy, {field: ""})
        assert r.status_code == 400, (field, r.text)
        assert "number" in r.json()["detail"]
        assert _rows(conn) == before

    # Leading/trailing whitespace is trimmed.
    r = _patch(client, buy, {"fees": " 12.50 "})
    assert r.status_code == 200, r.text
    assert _rows(conn) == before + 2


def test_patch_normalizes_negative_zero_in_storage_and_response(demo) -> None:
    _cfg, conn, client = demo
    buy = _active_id(conn, "BUY")

    r = _patch(client, buy, {"amount": "-0", "fees": "-0.00"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["amount"] == "0.00"
    assert body["fees"] == "0.00"
    assert body["price"] == "0.00"
    row = conn.execute(
        "SELECT quantity, price, amount, fees FROM ledger_events WHERE id = ?", (body["id"],)
    ).fetchone()
    for field in ("price", "amount", "fees"):
        assert row[field] == "0", (field, row[field])
        assert "-" not in str(row[field])
    assert "-" not in body["quantity"] and "-" not in body["price"]

    r = _patch(client, body["id"], {"price": "-0.00"})
    assert r.status_code == 200, r.text
    body2 = r.json()
    assert body2["amount"] == "0.00" and body2["price"] == "0.00"
    row2 = conn.execute(
        "SELECT price, amount FROM ledger_events WHERE id = ?", (body2["id"],)
    ).fetchone()
    assert row2["price"] == "0" and row2["amount"] == "0"


def test_unquoted_nan_and_infinity_json_literals_return_4xx(demo) -> None:
    _cfg, conn, client = demo
    buy = _active_id(conn, "BUY")
    before = _rows(conn)
    headers = {**ORIGIN, "Content-Type": "application/json"}
    for raw in (
        b'{"amount": NaN}',
        b'{"amount": Infinity}',
        b'{"fees": -Infinity}',
    ):
        r = client.patch(f"/api/events/{buy}", content=raw, headers=headers)
        assert 400 <= r.status_code < 500, (raw, r.status_code, r.text)
        r.json()  # Error response is valid JSON, never a serialization crash.
        assert _rows(conn) == before


# --------------------------------------------------------------------------------------
# acquired_on and trade_date
# --------------------------------------------------------------------------------------


def test_blank_acquired_on_on_buy_is_rejected_and_does_not_clear_knowledge(demo) -> None:
    _cfg, conn, client = demo
    buy = _active_id(conn, "BUY")
    before = _rows(conn)
    ev_before = next(e for e in client.get("/api/events").json() if e["id"] == buy)
    assert ev_before["acquired_known"] is True

    for blank in ("", "   "):
        r = _patch(client, buy, {"acquired_on": blank})
        assert r.status_code == 400, (blank, r.text)
        assert "purchase date" in r.json()["detail"]
        assert _rows(conn) == before
        ev_after = next(e for e in client.get("/api/events").json() if e["id"] == buy)
        assert ev_after["id"] == buy
        assert ev_after["acquired_known"] is True
        assert ev_after["quality_reasons"] == []


def test_acquired_on_and_trade_date_require_strict_iso_and_store_isoformat(demo) -> None:
    _cfg, conn, client = demo
    transfer = _active_id(conn, "TRANSFER_IN")
    before = _rows(conn)

    for raw in ("20200115", "2020-W03-1"):
        r = _patch(client, transfer, {"acquired_on": raw})
        assert r.status_code == 400, (raw, r.text)
        assert "YYYY-MM-DD" in r.json()["detail"]
        assert _rows(conn) == before

        r = _patch(client, transfer, {"trade_date": raw})
        assert r.status_code == 400, (raw, r.text)
        assert "YYYY-MM-DD" in r.json()["detail"]
        assert _rows(conn) == before

    r = _patch(client, transfer, {"acquired_on": "2020-01-15"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["acquired_on"] == "2020-01-15"
    detail = json.loads(
        conn.execute("SELECT detail FROM ledger_events WHERE id = ?", (body["id"],)).fetchone()[
            "detail"
        ]
    )
    assert detail["original_acq_date"] == "2020-01-15"


# --------------------------------------------------------------------------------------
# No-op PATCH
# --------------------------------------------------------------------------------------


def test_noop_patch_appends_no_rows_and_returns_event_unchanged(demo) -> None:
    _cfg, conn, client = demo
    buy = _active_id(conn, "BUY")
    before = _rows(conn)
    orig = next(e for e in client.get("/api/events").json() if e["id"] == buy)

    r = _patch(client, buy, {})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == buy
    assert body["source_kind"] == orig["source_kind"]
    assert body["amount"] == orig["amount"]
    assert body["quantity"] == orig["quantity"]
    assert _rows(conn) == before

    same = {
        "event_type": orig["event_type"],
        "trade_date": orig["trade_date"],
        "quantity": orig["quantity"],
        "price": orig["price"],
        "amount": orig["amount"],
        "fees": orig["fees"],
        "cost_known": orig["cost_known"],
    }
    r = _patch(client, buy, same)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == buy
    assert _rows(conn) == before


# --------------------------------------------------------------------------------------
# quantity x price = amount for BUY and SELL
# --------------------------------------------------------------------------------------


def test_buy_sell_edit_rules_keep_quantity_times_price_equal_amount(demo) -> None:
    _cfg, conn, client = demo

    # Quantity only: amount stays, price is recomputed.
    ev = _manual(client)
    r = _patch(client, ev, {"quantity": "20"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["amount"] == "1000.00" and b["price"] == "50.00"
    assert b["fees"] == "0.00"

    # Amount only: price is recomputed.
    r = _patch(client, b["id"], {"amount": "2500"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["price"] == "125.00" and b["amount"] == "2500.00"

    # Price only: amount = quantity x price.
    r = _patch(client, b["id"], {"price": "100"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["amount"] == "2000.00" and b["price"] == "100.00"

    # Quantity and price without amount: amount = quantity x price.
    r = _patch(client, b["id"], {"quantity": "4", "price": "125"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["amount"] == "500.00" and b["price"] == "125.00"

    # All three agree within the 4-decimal-price rounding tolerance.
    r = _patch(client, b["id"], {"quantity": "1000", "price": "1.00004", "amount": "1000.04"})
    assert r.status_code == 200, r.text
    row = conn.execute(
        "SELECT quantity, price, amount FROM ledger_events WHERE id = ?", (r.json()["id"],)
    ).fetchone()
    assert Decimal(row["quantity"]) * Decimal(row["price"]) == Decimal(row["amount"])

    # The tolerance is q x 0.00005 (at least 0.01).
    r = _patch(client, r.json()["id"], {"quantity": "1", "price": "100", "amount": "100.01"})
    assert r.status_code == 200, r.text
    ev_tol = r.json()["id"]
    r = _patch(client, ev_tol, {"quantity": "1", "price": "100", "amount": "100.02"})
    assert r.status_code == 400, r.text
    assert "match" in r.json()["detail"].lower()

    # All three disagree: refused, nothing appended.
    before = _rows(conn)
    r = _patch(client, ev_tol, {"quantity": "10", "price": "100", "amount": "1001"})
    assert r.status_code == 400, r.text
    assert "match" in r.json()["detail"].lower()
    assert _rows(conn) == before

    # Quantity 0 on BUY and SELL is refused; negative already is.
    for kind in ("BUY", "SELL"):
        e = _manual(client, event_type=kind, quantity="5")
        before = _rows(conn)
        for qty in ("0", "0.0000", "-1"):
            r = _patch(client, e, {"quantity": qty})
            assert r.status_code == 400, (kind, qty, r.text)
            assert _rows(conn) == before

    # A SELL quantity-only edit keeps amount and recomputes price.
    se = _manual(client, event_type="SELL", quantity="10", price="100", amount="1000", fees="5")
    r = _patch(client, se, {"quantity": "5"})
    assert r.status_code == 200, r.text
    sb = r.json()
    assert sb["amount"] == "1000.00" and sb["price"] == "200.00" and sb["fees"] == "5.00"


def test_patch_404_detail_has_no_extra_quotes(demo) -> None:
    _cfg, _conn, client = demo
    r = _patch(client, 999999, {})
    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Active event #999999 not found."


# --------------------------------------------------------------------------------------
# Seeded property test for arbitrary PATCH payloads
# --------------------------------------------------------------------------------------

PLAIN_DECIMAL = re.compile(r"^[0-9]+(?:\.[0-9]*)?$")


def _check_stored_numbers(conn) -> None:
    for row in conn.execute("SELECT id, quantity, price, amount, fees FROM ledger_events"):
        for field in ("quantity", "price", "amount", "fees"):
            text = str(row[field])
            assert PLAIN_DECIMAL.match(text), (row["id"], field, text)
            int_part, _dot, frac = text.partition(".")
            assert len(int_part) <= 15, (row["id"], field, text)
            assert len(frac) <= 8, (row["id"], field, text)


def _check_buy_sell_consistency(conn) -> None:
    rows = conn.execute(
        """
        SELECT le.id, le.quantity, le.price, le.amount
        FROM ledger_events le
        WHERE le.event_type IN ('BUY', 'SELL')
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        """
    ).fetchall()
    for row in rows:
        q = Decimal(row["quantity"])
        p = Decimal(row["price"])
        a = Decimal(row["amount"])
        # Seed-demo SIP units are rounded to 3 decimals while amount is authoritative, so an
        # untouched seed row can differ by p * 0.0005. Edited rows are tighter, but this still
        # catches gross price/amount desyncs such as the old price-only and quantity-only bugs.
        tolerance = max(q * Decimal("0.00005"), p * Decimal("0.0005"), Decimal("0.01"))
        assert abs(q * p - a) <= tolerance, (row["id"], q, p, a, abs(q * p - a), tolerance)


def test_seeded_patch_payload_property(demo) -> None:
    _cfg, conn, client = demo
    rng = random.Random(20261218)

    numbers = [
        "1",
        "2",
        "10",
        "0",
        "-1",
        "0.00000001",
        "999999999999999",
        "1000000000000000",
        "1.12345678",
        "1.123456789",
        "1e5",
        "1_0e5",
        "1_000",
        "NaN",
        "Infinity",
        "१२३",
        "1 000",
        " 25.50 ",
        "12,34",
        "",
    ]
    dates = ["2025-01-10", "2026-04-01", "2027-01-01", "20260115", "2020-W03-1", "bad"]
    acquired = ["", "   ", "2020-01-15", "20200115", "2030-01-01", "03/06/2024"]

    count_prev = _rows(conn)
    for _ in range(90):
        active = conn.execute(
            """
            SELECT le.id, le.event_type FROM ledger_events le
            WHERE le.event_type != 'REVERSAL'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events r
                  WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
              )
            ORDER BY RANDOM() LIMIT 1
            """
        ).fetchone()
        assert active is not None
        event_id = int(active["id"])
        body: dict[str, object] = {}
        for field in ("quantity", "price", "amount", "fees"):
            if rng.random() < 0.55:
                body[field] = rng.choice(numbers)
        if rng.random() < 0.35:
            body["trade_date"] = rng.choice(dates)
        if rng.random() < 0.25:
            body["event_type"] = rng.choice(
                ["BUY", "SELL", "OPENING_LOT", "TRANSFER_IN", "DIVIDEND"]
            )
        if rng.random() < 0.25:
            body["cost_known"] = rng.choice([True, False])
        if rng.random() < 0.35:
            body["acquired_on"] = rng.choice(acquired)

        r = _patch(client, event_id, body)
        assert r.status_code != 500, (body, r.text)
        assert r.status_code in (200, 400, 404, 422), (body, r.status_code, r.text)

        count_now = _rows(conn)
        assert count_now >= count_prev
        if r.status_code != 200:
            assert count_now == count_prev, (body, r.status_code, r.text)
        count_prev = count_now

        _check_stored_numbers(conn)
        _check_buy_sell_consistency(conn)
        ov = client.get("/api/overview")
        assert ov.status_code == 200, ov.text
