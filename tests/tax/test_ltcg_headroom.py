"""Section 112A headroom with losses, and one holding-term definition across Holdings, Lots, Tax and MCP.

Issue #10. All PANs and names are made up.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from itertools import count, product
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.risk_notes import compute_risk_notes
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import indian_fy, load_ledger
from chavanni.core.pans import pan_ids
from chavanni.core.rounding import to_paisa
from chavanni.core.tax.gains import (
    RealizedGainRow,
    ltcg_112a_headroom,
    realized_gains,
    set_off_losses,
)
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "AAAPZ9999Q"
FY = "2025-26"
LIMIT = Decimal("125000")

_dedup = count(1)


def _db(tmp_path: Path) -> tuple[sqlite3.Connection, int]:
    db_path = tmp_path / "headroom.db"
    migrate(db_path)
    conn = connect_rw(db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2025-01-01')",
            (PAN,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
            " VALUES ('demat', 'TestBroker', 'TB1', ?, '2025-01-01')",
            (PAN,),
        ).lastrowid
    return conn, int(acc)


def _instrument(conn: sqlite3.Connection, *, name: str, kind: str, basis: str) -> int:
    meta = '{"indian_listed": true}' if kind in ("equity", "etf") else "{}"
    inst = conn.execute(
        "INSERT INTO instruments (kind, name, metadata) VALUES (?, ?, ?)",
        (kind, name, meta),
    ).lastrowid
    conn.execute(
        "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source)"
        " VALUES (?, '1990-01-01', ?, 'user')",
        (inst, basis),
    )
    return int(inst)


def _event(conn: sqlite3.Connection, acc: int, inst: int, etype: str, d: date, amount: str) -> None:
    conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
            source_kind, dedup_key, created_at
        ) VALUES (?, ?, ?, ?, '100', ?, ?, '0', 'manual', ?, '2025-01-01')
        """,
        (etype, acc, inst, d.isoformat(), str(Decimal(amount) / 100), amount, f"k{next(_dedup)}"),
    )


def _round_trip(
    conn: sqlite3.Connection, acc: int, *, kind: str, basis: str, buy: date, sell: date, gain: str
) -> None:
    """Buy 100 units for ₹2,00,000 and sell them for ₹2,00,000 + gain."""
    inst = _instrument(conn, name=f"Test {kind} {next(_dedup)}", kind=kind, basis=basis)
    _event(conn, acc, inst, "BUY", buy, "200000")
    _event(conn, acc, inst, "SELL", sell, str(Decimal("200000") + Decimal(gain)))


def _ltcg_112a(conn: sqlite3.Connection, acc: int, gain: str) -> None:
    _round_trip(conn, acc, kind="equity", basis="equity_oriented", buy=date(2023, 4, 3), sell=date(2025, 6, 2), gain=gain)


def _stcg_111a(conn: sqlite3.Connection, acc: int, gain: str) -> None:
    _round_trip(conn, acc, kind="equity", basis="equity_oriented", buy=date(2025, 5, 2), sell=date(2025, 8, 1), gain=gain)


def _ltcg_112(conn: sqlite3.Connection, acc: int, gain: str) -> None:
    _round_trip(conn, acc, kind="mutual_fund", basis="other", buy=date(2021, 4, 5), sell=date(2025, 6, 2), gain=gain)


def _headroom(conn: sqlite3.Connection) -> Decimal:
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 3, 31)), FY, PAN)
    return rep.ltcg_112a_headroom


# --- Headroom: the four cases the issue asks for -------------------------------------------------


def test_headroom_with_net_112a_gain(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        _ltcg_112a(conn, acc, "50000")
    assert _headroom(conn) == Decimal("75000.00")


def test_headroom_with_zero_112a_gain(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    assert _headroom(conn) == Decimal("125000.00")
    # Gains and losses inside 112A that net to exactly zero leave the full exemption.
    with write_tx(conn):
        _ltcg_112a(conn, acc, "40000")
        _ltcg_112a(conn, acc, "-40000")
    assert _headroom(conn) == Decimal("125000.00")


def test_headroom_with_net_112a_loss(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        _ltcg_112a(conn, acc, "-50000")
    # New 112A gains first set off the ₹50,000 loss, then the ₹1,25,000 exemption.
    assert _headroom(conn) == Decimal("175000.00")


def test_headroom_with_short_term_loss_and_no_long_term_gain(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        _stcg_111a(conn, acc, "-30000")
    # The tax estimate sets an unused net short-term loss off against 112A gains.
    assert _headroom(conn) == Decimal("155000.00")


def test_headroom_with_section_112_loss(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        _ltcg_112(conn, acc, "-20000")
        _ltcg_112a(conn, acc, "10000")
    assert _headroom(conn) == Decimal("135000.00")


def test_headroom_counts_only_losses_not_used_by_section_112_gains(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        _ltcg_112a(conn, acc, "-50000")
        _ltcg_112(conn, acc, "30000")
    # ₹30,000 of the 112A loss already covers the 112 gain. A new 112A gain above ₹20,000 would
    # take that loss away from the 112 gain and raise the estimated tax, so only ₹20,000 is tax-free.
    assert _headroom(conn) == Decimal("20000.00")


def test_headroom_is_zero_when_exemption_used_up(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        _ltcg_112a(conn, acc, "200000")
    assert _headroom(conn) == Decimal("0.00")


def test_headroom_note_reads_correctly_above_the_exemption(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        _ltcg_112a(conn, acc, "-50000")
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    ids = pan_ids(conn)
    notes = compute_risk_notes(load_ledger(conn, as_of=date(2026, 3, 31)), cfg, dismissed={}, pan_ids=ids)
    note = next(n for n in notes if n.note_key.startswith(f"tax:headroom:{ids[PAN]}:{FY}:"))
    assert "₹1.75 L" in note.body
    assert "of ₹1.25 L" not in note.body


# --- Headroom agrees with the tax estimate ------------------------------------------------------


def _row(section: str, gain: Decimal) -> RealizedGainRow:
    term = {"112A": "LTCG", "112": "LTCG", "111A": "STCG", "SLAB": "STCG"}[section]
    rate = {"112A": Decimal("12.5"), "112": Decimal("12.5"), "111A": Decimal("20"), "SLAB": None}[section]
    return RealizedGainRow(
        sell_event_id=1,
        lot_id=1,
        account_id=1,
        account_label="TestBroker · TB1",
        instrument_id=1,
        instrument_name="Test",
        isin=None,
        kind="equity",
        scheme_basis="equity_oriented",
        acq_date=date(2023, 4, 3),
        sell_date=date(2025, 6, 2),
        holding_days=791,
        holding_from=date(2023, 4, 3),
        units=Decimal("1"),
        actual_cost=Decimal("0"),
        fmv_2018_total=None,
        grandfathered=False,
        cost_of_acquisition=Decimal("0"),
        sale_consideration=gain,
        transfer_expenses=Decimal("0"),
        stt=Decimal("0"),
        gain=gain,
        term=term,
        section=section,
        tax_rate_pct=rate,
        rule_version="test",
    )


def _cost(rows: list[RealizedGainRow]) -> Decimal:
    """The estimate, plus the slab-rate gain no loss covers at an assumed 30% (it isn't in the estimate)."""
    so = set_off_losses(rows, LIMIT)
    return to_paisa(so.tax_111a) + to_paisa(so.tax_112a) + to_paisa(so.tax_112) + so.slab_left * 30 / 100


AMOUNTS = [Decimal(v) for v in ("-50000", "0", "50000", "200000")]
EXTRA_HEADROOM_CASES = [
    (Decimal("-80000"), Decimal("20000"), Decimal("90000"), Decimal("20000")),
    (Decimal("-30000"), Decimal("-80000"), Decimal("90000"), Decimal("90000")),
    (Decimal("20000"), Decimal("-30000"), Decimal("-30000"), Decimal("90000")),
    (Decimal("-80000"), Decimal("90000"), Decimal("-30000"), Decimal("20000")),
]


@pytest.mark.parametrize(
    ("s111a", "slab", "a112a", "b112"),
    [*product(AMOUNTS, repeat=4), *EXTRA_HEADROOM_CASES],
)
def test_headroom_is_the_most_new_112a_gain_that_adds_no_tax(
    s111a: Decimal, slab: Decimal, a112a: Decimal, b112: Decimal
) -> None:
    rows = [_row(sec, g) for sec, g in (("111A", s111a), ("SLAB", slab), ("112A", a112a), ("112", b112)) if g]
    headroom = ltcg_112a_headroom(rows, LIMIT, Decimal("12.5"))
    assert headroom >= 0
    base = _cost(rows)
    new_gain = _row("112A", headroom)
    assert _cost([*rows, new_gain]) == base
    assert _cost([*rows, replace(new_gain, gain=headroom + Decimal("1"))]) > base


# --- One holding term across Holdings, Lots, Tax and MCP ----------------------------------------

# (label, kind, basis, acquired, anniversary)
BOUNDARY_CASES = [
    # Equity: long-term only after 12 calendar months. 2023-03-01 -> 2024-03-01 spans 366 days.
    ("equity-12m", "equity", "equity_oriented", date(2023, 3, 1), date(2024, 3, 1)),
    # Listed non-equity ETF sold after 23 Jul 2024: 12 months.
    ("etf-12m", "etf", "other", date(2024, 9, 10), date(2025, 9, 10)),
    # Other non-equity fund sold after 23 Jul 2024: 24 months. 2023-09-15 -> 2025-09-15 spans 731 days.
    ("fund-24m", "mutual_fund", "other", date(2023, 9, 15), date(2025, 9, 15)),
    # Issue #60: a gold ETF stored as kind `equity` is still a listed unit (36 months before
    # 23 Jul 2024), and an SGB sold on the exchange is a listed security (12 months).
    ("gold-etf-as-equity-36m", "equity", "other", date(2020, 3, 1), date(2023, 3, 1)),
    ("sgb-12m", "sgb", "other", date(2022, 3, 1), date(2023, 3, 1)),
]


def _pin_today(monkeypatch: pytest.MonkeyPatch, d: date) -> None:
    instant = datetime.combine(d, time(12, 0), tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: instant)


@pytest.mark.parametrize("day_offset", [0, 1], ids=["on-anniversary", "day-after"])
def test_holdings_lots_tax_and_mcp_agree_on_term_at_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day_offset: int
) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)

    cases: list[tuple[str, date, int, int]] = []
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2023-01-01')",
            (PAN,),
        )
        for label, kind, basis, acq, anniversary in BOUNDARY_CASES:
            on = anniversary + timedelta(days=day_offset)
            # Each case gets its own pair of accounts: one keeps the lot open, one sells it on `on`.
            held = conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', ?, ?, '2023-01-01')",
                (f"H-{label}", PAN),
            ).lastrowid
            sold = conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', ?, ?, '2023-01-01')",
                (f"S-{label}", PAN),
            ).lastrowid
            inst = _instrument(conn, name=f"Test {label}", kind=kind, basis=basis)
            _event(conn, int(held), inst, "BUY", acq, "100000")
            _event(conn, int(sold), inst, "BUY", acq, "100000")
            _event(conn, int(sold), inst, "SELL", on, "110000")
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'manual', '1100')",
                (inst, on.isoformat()),
            )
            cases.append((label, on, inst, int(held)))
    sess = create_session(conn, scope="full")
    conn.close()

    # On the anniversary itself the lot is still short-term; it turns long-term the next day.
    expected = "STCG" if day_offset == 0 else "LTCG"

    for label, on, inst, held in cases:
        _pin_today(monkeypatch, on)
        fy = indian_fy(on)
        app = create_app(cfg)
        client = TestClient(app, base_url="https://localhost")
        client.cookies.set(session_cookie_name(cfg), sess.session_id)

        pid = client.get("/api/meta").json()["pans"][0]["pan_id"]
        tax_rows = [r for r in client.get(f"/api/gains?fy={fy}&pan_id={pid}").json()["rows"] if r["instrument_id"] == inst]
        assert len(tax_rows) == 1
        tax_term = tax_rows[0]["term"]

        lots = [lot for lot in client.get("/api/lots").json() if lot["instrument_id"] == inst and lot["account_id"] == held]
        assert len(lots) == 1
        detail = client.get(f"/api/holdings/{inst}").json()["lots"]
        holding_lots = [lot for lot in detail if lot["account_id"] == held]
        assert len(holding_lots) == 1

        mcp = create_mcp_server(cfg)
        res = asyncio.run(mcp.call_tool("get_lots", {"instrument_id": inst}))
        mcp_lots = [lot for lot in _payload(res) if lot["account_label"].endswith(f"H-{label}")]
        assert len(mcp_lots) == 1

        terms = {
            "tax": tax_term,
            "lots": lots[0]["term_status"],
            "holdings": holding_lots[0]["term_status"],
            "mcp": mcp_lots[0]["tax_term"],
        }
        assert terms == dict.fromkeys(terms, expected), (label, on, terms)


def _payload(res: object) -> list[dict]:
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict)
    return sc["rows"]


@pytest.mark.parametrize("fees", ["0", "250.50"], ids=["no-fees", "with-fees"])
def test_mcp_get_lots_unrealized_gain_matches_api_lots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fees: str) -> None:
    """Issue #52: MCP get_lots and /api/lots must show the same unrealized gain, fees included."""
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2025-01-01')",
            (PAN,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
            " VALUES ('demat', 'TestBroker', 'TB1', ?, '2025-01-01')",
            (PAN,),
        ).lastrowid
        inst = _instrument(conn, name="Test fees", kind="equity", basis="equity_oriented")
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('BUY', ?, ?, '2025-01-10', '100', '100', '10000', ?, 'manual', 'fee-lot', '2025-01-10')
            """,
            (acc, inst, fees),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2025-06-01', 'manual', '120')",
            (inst,),
        )
    sess = create_session(conn, scope="full")
    conn.close()
    _pin_today(monkeypatch, date(2025, 6, 1))

    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    api = [lot for lot in client.get("/api/lots").json() if lot["instrument_id"] == inst]
    assert len(api) == 1
    res = asyncio.run(create_mcp_server(cfg).call_tool("get_lots", {"instrument_id": inst}))
    mcp_lots = _payload(res)
    assert len(mcp_lots) == 1

    expected = Decimal("12000") - Decimal("10000") - Decimal(fees)
    assert Decimal(api[0]["unrealized_gain"]) == expected.quantize(Decimal("0.01"))
    assert Decimal(mcp_lots[0]["unrealized_gain"]) == Decimal(api[0]["unrealized_gain"])
