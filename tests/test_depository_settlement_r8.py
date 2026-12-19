"""Issue #14 round-8: cancelling unmatched rows, single-account lot order and PAN privacy.

All PANs, ISINs, accounts and statements here are made-up samples.
"""

from __future__ import annotations

import hashlib
import json
import random
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.cli.main import main as cli_main
from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import ImportPreview, IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.tax.gains import realized_gains
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
OTHER_PAN = "FGHIJ5678K"
REL = "INE002A01018"
INFY = "INE009A01021"
TCS = "INE467B01029"
BO = "1208160012345678"

ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,"
    "order_id,order_execution_time\n"
)


def zerodha(*rows: tuple[str, str, str, str, str, str, str]) -> bytes:
    lines = [ZERODHA_HEADER]
    for sym, isin, day, side, qty, price, tid in rows:
        lines.append(
            f"{sym},{isin},{day},NSE,EQ,EQ,{side},false,{qty},{price},{tid},9{tid},{day}T10:00:00\n"
        )
    return "".join(lines).encode()


def cdsl(
    txns: list[tuple[str, str, str, str, str]],
    holdings: list[tuple[str, str, str]] | None = None,
    *,
    bo: str = BO,
    pan: str = PAN,
    settle_id: str | None = None,
    settle_ids: list[str] | None = None,
) -> bytes:
    rows = []
    for i, (day, isin, drcr, qty, narration) in enumerate(txns):
        if settle_ids is not None:
            sid = settle_ids[i]
        elif settle_id is not None:
            sid = settle_id
        else:
            sid = f"20262{i:02d}"
        rows.append((day, sid, isin, drcr, qty, narration))
    return cdsl_rows(rows, holdings=holdings, bo=bo, pan=pan)


def cdsl_rows(
    rows: list[tuple[str, str, str, str, str, str]],
    holdings: list[tuple[str, str, str]] | None = None,
    *,
    bo: str = BO,
    pan: str = PAN,
) -> bytes:
    """Rows are (day, settlement_id, isin, drcr, qty, narration)."""
    out = [
        f'"BO ID","{bo}"\n"PAN","{pan}"\n"Period","01-11-2026 to 30-11-2026"\n\n',
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n',
    ]
    for day, sid, isin, drcr, qty, narration in rows:
        out.append(
            f'"{day}","{sid}","{isin}","SECURITY {isin}","{drcr}","{qty}","0","1208160000000000","{narration}"\n'
        )
    if holdings:
        out.append("\n")
        out.append(
            '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
            '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
        )
        for isin, name, qty in holdings:
            out.append(f'"{isin}","{name}","{qty}","0","0","0","{qty}","1000.00"\n')
    return "".join(out).encode()


@pytest.fixture
def env(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    yield cfg, conn
    conn.close()


def preview(conn, raw: bytes, name: str, **kwargs) -> ImportPreview:
    return preview_import(conn, raw, name, **kwargs)


def commit(
    env,
    prev: ImportPreview,
    raw: bytes,
    answers: dict[str, str] | None = None,
    *,
    pan: str = PAN,
):
    cfg, conn = env
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: pan for u in prev.unconfirmed_accounts},
        depository_answers=answers or {},
    )


def do_import(
    env,
    raw: bytes,
    name: str,
    *,
    answers: str | None = None,
    pan: str = PAN,
) -> tuple[ImportPreview, int]:
    cfg, conn = env
    prev = preview(conn, raw, name)
    ans = {
        g.group_key: (answers or "add")
        for g in prev.depository_groups
        if g.needs_answer
    }
    res = commit(env, prev, raw, ans, pan=pan)
    return prev, res.import_file_id


def groups(prev: ImportPreview, isin: str, pan: str = PAN):
    found = [g for g in prev.depository_groups if g.isin == isin and g.pan == pan]
    assert len(found) == 1, (
        isin,
        pan,
        [(g.isin, g.pan, g.add_units, g.skip_units, g.question_kind) for g in prev.depository_groups],
    )
    return found[0]


def holding(conn, isin: str, pan: str | None = PAN):
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    rows = [h for h in compute_holdings(ledger, rep, pan=pan) if h.isin == isin]
    return rows[0] if rows else None


def units(conn, isin: str, pan: str | None = PAN) -> Decimal:
    h = holding(conn, isin, pan=pan)
    return h.units if h else Decimal("0")


def realized(conn, fy: str = "2025-26", pan: str = PAN):
    return realized_gains(load_ledger(conn), fy, pan)


def _insert_price(conn, isin: str, day: str, price: str) -> None:
    inst_id = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()[0]
    conn.execute(
        "INSERT INTO prices (instrument_id, as_of, source, price, currency) VALUES (?, ?, 'manual', ?, 'INR')",
        (inst_id, day, price),
    )
    conn.commit()


def _insert_account(conn, kind: str, institution: str, external_id: str, pan: str = PAN) -> int:
    now = today_ist().isoformat()
    cur = conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
        "VALUES (?, ?, ?, ?, 'single', 'active', ?)",
        (kind, institution, external_id, pan, now),
    )
    conn.commit()
    return int(cur.lastrowid)


def _insert_event(
    conn,
    *,
    event_type: str,
    account_id: int,
    instrument_id: int,
    trade_date: str,
    quantity: str,
    price: str = "0",
    amount: str | None = None,
    detail: dict | None = None,
    dedup_key: str | None = None,
) -> int:
    now = today_ist().isoformat()
    if amount is None:
        amount = str(Decimal(quantity) * Decimal(price))
    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, source_kind,
            import_file_id, dedup_key, occurrence_index, detail, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '0', 'INR', 'manual', NULL, ?, 0, ?, ?)
        """,
        (
            event_type,
            account_id,
            instrument_id,
            trade_date,
            trade_date if event_type == "OPENING_LOT" else None,
            quantity,
            price,
            amount,
            dedup_key or f"test-{event_type}-{account_id}-{instrument_id}-{trade_date}-{quantity}",
            json.dumps(detail or {}),
            now,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def _api_client(cfg: Config, conn) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _visible_preview_text(prev: ImportPreview) -> str:
    parts: list[str] = list(prev.warnings)
    for d in prev.diff_events:
        parts.extend([d.reason, d.instrument_name, d.account_label])
    for g in prev.depository_groups:
        parts.extend([g.reason, g.instrument_name])
    for st in prev.settled_depository:
        parts.extend([st.reason, st.account_label])
    return "\n".join(parts)


# --------------------------------------------------------------------------------------
# Blocking #1: cancelling unmatched incoming rows must still ask the group question
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["skip", "add"])
def test_r8_cancelling_gift_rows_ask_question_and_preserve_xirr_and_history(
    env, answer: str
) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("TCS", TCS, "2024-03-01", "buy", "10", "3500.00", "T1")),
        "tb.csv",
    )
    _insert_price(conn, TCS, today_ist().isoformat(), "4200.00")
    before = holding(conn, TCS)
    assert before is not None and before.units == Decimal("10")
    assert before.xirr_pct is not None

    raw = cdsl(
        [
            ("01-02-2024", TCS, "CR", "25", "Gift Credit"),
            ("05-02-2024", TCS, "DR", "25", "Gift Debit"),
        ],
        settle_ids=["G1", "G2"],
    )
    prev = preview(conn, raw, "gift.csv")
    g = groups(prev, TCS)
    assert g.needs_answer, "both unmatched gift rows must trigger the group question"
    assert prev.question_count == 1
    assert [d.status for d in prev.diff_events] == ["question", "question"]
    for d in prev.diff_events:
        assert d.settled_quantity < abs(d.quantity)
        assert "No units are added" not in d.reason

    with pytest.raises(IngestionError):
        commit(env, prev, raw, {})

    commit(env, prev, raw, {g.group_key: answer})
    dep_rows = conn.execute(
        "SELECT count(*) FROM ledger_events WHERE json_extract(detail, '$.cdsl_depository_txn') = 1"
    ).fetchone()[0]
    assert dep_rows == (0 if answer == "skip" else 2)

    today_h = holding(conn, TCS)
    assert today_h is not None and today_h.units == Decimal("10")
    if answer == "skip":
        assert today_h.xirr_pct is not None
    else:
        # Recording an unknown-cost acquisition intentionally takes XIRR out of the active
        # holding's history, but only after the user chose add.
        assert today_h.xirr_pct is None

    hist_ledger = load_ledger(conn, as_of=date(2024, 2, 3))
    hist_holdings = [
        h for h in compute_holdings(hist_ledger, replay_lots(hist_ledger), pan=PAN)
        if h.isin == TCS
    ]
    hist_units = hist_holdings[0].units if hist_holdings else Decimal("0")
    assert hist_units == (Decimal("25") if answer == "add" else Decimal("0"))

    # Later broker trades must reflect the chosen answer: skip keeps the broker's 10 shares,
    # add records the off-market debit as well.
    do_import(
        env,
        zerodha(("TCS", TCS, "2025-01-15", "sell", "5", "4000.00", "S1")),
        "sell.csv",
    )
    after_sell = holding(conn, TCS)
    assert after_sell is not None and after_sell.units == Decimal("5")


@pytest.mark.parametrize("answer", ["skip", "add"])
def test_r8_cancelling_unmatched_rows_and_later_imports(env, answer: str) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-04-01", "buy", "10", "1000.00", "B10")),
        "tb.csv",
    )
    raw = cdsl(
        [
            ("10-04-2025", REL, "CR", "5", "Market Purchase"),
            ("12-04-2025", REL, "DR", "5", "Off-Market Transfer"),
        ],
        settle_ids=["C5", "D5"],
    )
    prev = preview(conn, raw, "cancel.csv")
    g = groups(prev, REL)
    assert g.needs_answer
    assert g.add_units == Decimal("0") and g.skip_units == Decimal("0")
    assert prev.question_count == 1
    assert [d.status for d in prev.diff_events] == ["question", "question"]
    for d in prev.diff_events:
        assert d.settled_quantity < abs(d.quantity)

    with pytest.raises(IngestionError):
        commit(env, prev, raw, {})

    commit(env, prev, raw, {g.group_key: answer})
    dep_rows = conn.execute(
        "SELECT count(*) FROM ledger_events WHERE json_extract(detail, '$.cdsl_depository_txn') = 1"
    ).fetchone()[0]
    assert dep_rows == (0 if answer == "skip" else 2)

    do_import(
        env,
        zerodha(
            ("RELIANCE", REL, "2025-04-09", "buy", "5", "1100.00", "B5"),
            ("RELIANCE", REL, "2025-04-15", "sell", "5", "1300.00", "S5"),
        ),
        "later.csv",
    )
    h = holding(conn, REL)
    if answer == "skip":
        assert h is not None and h.units == Decimal("10")
        assert h.cost_basis == Decimal("10500.00") and h.cost_known is True
    else:
        assert h is not None and h.units == Decimal("5")
        assert h.cost_basis == Decimal("5500.00") and h.cost_known is True


def test_r8_partially_settled_cancelling_rows_ask_question(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-04-10", "buy", "6", "1000.00", "B6")),
        "tb.csv",
    )
    raw = cdsl(
        [
            ("11-04-2025", REL, "CR", "10", "Market Purchase"),
            ("12-04-2025", REL, "DR", "4", "Off-Market Transfer"),
        ],
        settle_ids=["C10", "D4"],
    )
    prev = preview(conn, raw, "partial.csv")
    g = groups(prev, REL)
    assert g.needs_answer
    assert g.add_units == Decimal("0") and g.skip_units == Decimal("0")
    assert [d.status for d in prev.diff_events] == ["question", "question"]
    by_day = {d.trade_date.isoformat(): d for d in prev.diff_events}
    assert by_day["2025-04-11"].settled_quantity == Decimal("6")
    assert by_day["2025-04-12"].settled_quantity == Decimal("0")
    with pytest.raises(IngestionError):
        commit(env, prev, raw, {})
    commit(env, prev, raw, {g.group_key: "skip"})
    assert units(conn, REL) == Decimal("6")


# --------------------------------------------------------------------------------------
# Blocking #2: single-account replay lot order must not depend on CSV row order
# --------------------------------------------------------------------------------------


def _single_account_lot_facts(conn) -> tuple:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    h = holding(conn, REL)
    gains = realized(conn, fy="2025-26")
    open_lots = sorted(
        (
            lot.acq_date.isoformat(),
            lot.remaining_units,
            lot.cost_known,
            lot.acquired_known,
            lot.remaining_cost,
        )
        for lot in rep.open_lots
        if lot.remaining_units > 0
    )
    return (
        h.units if h else Decimal("0"),
        h.cost_basis if h else None,
        h.cost_known if h else None,
        open_lots,
        gains.stcg_111a_gain,
        gains.estimated_stcg_111a_tax,
        gains.totals_complete,
        sorted(
            (r.units, str(r.actual_cost), r.reasons)
            for r in gains.incomplete_rows
        ),
        sorted(
            (r.acq_date.isoformat(), r.sell_date.isoformat(), r.units, r.gain)
            for r in gains.rows
        ),
        sorted(
            (r.isin, r.status, r.computed_units, r.reported_units)
            for r in compute_reconcile(ledger, pan=PAN)
        ),
    )


def test_r8_single_account_bonus_offmarket_transfer_lot_order_independent(env) -> None:
    cfg_base, _ = env
    rows_by_sid = [
        ("10-04-2025", "S-BONUS", REL, "CR", "5", "Bonus Issue"),
        ("10-04-2025", "S-OFF", REL, "CR", "5", "Off-Market Transfer"),
    ]
    outcomes = []
    for idx, order in enumerate([rows_by_sid, list(reversed(rows_by_sid))]):
        cfg_i = Config.load(
            data_dir=Path(cfg_base.data_dir).parent / f"data_r8_lot_{idx}",
            config_dir=Path(cfg_base.config_dir).parent / f"cfg_r8_lot_{idx}",
        )
        cfg_i.ensure_dirs()
        migrate(cfg_i.db_path)
        c = connect_rw(cfg_i.db_path)
        try:
            e = (cfg_i, c)
            raw = cdsl_rows(order)
            prev = preview(c, raw, "cdsl.csv")
            g = groups(prev, REL)
            assert not g.needs_answer
            commit(e, prev, raw, {})
            acc_id = int(
                c.execute(
                    "SELECT id FROM accounts WHERE kind = 'demat' AND institution = 'CDSL' AND external_id = ?",
                    (BO,),
                ).fetchone()[0]
            )
            inst_id = int(c.execute("SELECT id FROM instruments WHERE isin = ?", (REL,)).fetchone()[0])
            _insert_event(
                c,
                event_type="TRANSFER_IN",
                account_id=acc_id,
                instrument_id=inst_id,
                trade_date="2025-04-20",
                quantity="5",
                price="1000",
                amount="5000",
                detail={
                    "original_acq_date": "2025-04-01",
                    "cost_known": True,
                    "acquired_known": True,
                },
                dedup_key="manual-transfer-r8",
            )
            _insert_event(
                c,
                event_type="SELL",
                account_id=acc_id,
                instrument_id=inst_id,
                trade_date="2025-06-01",
                quantity="7",
                price="1500",
                amount="10500",
                dedup_key="manual-sell-r8",
            )
            outcomes.append(_single_account_lot_facts(c))
        finally:
            c.close()

    assert outcomes[0] == outcomes[1]
    units_now, cost_basis, cost_known, open_lots, stcg, tax, complete, incomplete, _rows, _rec = outcomes[0]
    assert units_now == Decimal("8")
    assert cost_known is False
    # The transfer-in lot joins the FIFO queue on its credit date (20 Apr 2025, Circular 768),
    # after the 10 Apr bonus and off-market rows, even though its original date is 1 Apr.
    assert open_lots == [
        ("2025-04-01", Decimal("5"), True, True, Decimal("5000")),
        ("2025-04-10", Decimal("3"), False, False, Decimal("0.0")),
    ]
    # On 10 Apr "Bonus Issue" sorts before "Off-Market Transfer", so the seven sold units are
    # 5 bonus units (cost ₹0) + 2 unknown-cost off-market units. Issue #129: the 5 off-market
    # units may be older than the bonus units, so only 7 - 5 = 2 bonus units are certainly sold
    # (2 × ₹1,500 = ₹3,000 STCG, tax ₹600); the other 5 units are left out (3 bonus + 2 off-market).
    assert stcg == Decimal("3000.00")
    assert tax == Decimal("600.00")
    assert complete is False
    assert incomplete == [
        (Decimal("2"), "None", ("cost_unknown", "purchase_date_unknown")),
        (Decimal("3"), "None", ("cost_unknown", "purchase_date_unknown")),
    ]
    assert cost_basis is None


# --------------------------------------------------------------------------------------
# Blocking #3: raw PANs never appear in errors, HTTP details, CLI output or preview text
# --------------------------------------------------------------------------------------


def _setup_stale_preview(env) -> tuple[ImportPreview, bytes, str]:
    cfg, conn = env
    do_import(
        env,
        zerodha(("INFY", INFY, "2025-01-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw_main = cdsl(
        [
            ("02-01-2025", INFY, "CR", "10", "Market Purchase"),
            ("20-01-2025", INFY, "CR", "5", "Off-Market Transfer"),
        ],
        settle_ids=["S1", "S2"],
    )
    prev = preview(conn, raw_main, "main.csv")
    g = groups(prev, INFY)
    assert g.needs_answer
    return prev, raw_main, g.group_key


def test_r8_stale_commit_error_masks_pan(env) -> None:
    cfg, conn = env
    prev, raw_main, gkey = _setup_stale_preview(env)
    do_import(
        env,
        cdsl([("02-01-2025", INFY, "CR", "10", "Market Purchase")], settle_id="S_INTER"),
        "inter.csv",
    )
    with pytest.raises(IngestionError) as exc:
        commit(env, prev, raw_main, {gkey: "skip"})
    msg = str(exc.value)
    assert PAN not in msg
    assert "preview" in msg.lower()
    assert "******234F" in msg
    assert "INFY" in msg


def test_r8_stale_commit_http_detail_masks_pan(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("INFY", INFY, "2025-01-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw_main = cdsl(
        [
            ("02-01-2025", INFY, "CR", "10", "Market Purchase"),
            ("20-01-2025", INFY, "CR", "5", "Off-Market Transfer"),
        ],
        settle_ids=["S1", "S2"],
    )
    hdrs = {"Origin": "https://localhost"}
    with _api_client(cfg, conn) as client:
        r = client.post(
            "/api/imports/preview",
            files={"file": ("main.csv", raw_main, "text/csv")},
            headers=hdrs,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        token = body["preview_token"]
        qgroup = next(g for g in body["depository_groups"] if g["needs_answer"])
        do_import(
            env,
            cdsl([("02-01-2025", INFY, "CR", "10", "Market Purchase")], settle_id="S_INTER"),
            "inter.csv",
        )
        r2 = client.post(
            "/api/imports/commit",
            json={
                "preview_token": token,
                "depository_answers": {qgroup["group_key"]: "skip"},
            },
            headers=hdrs,
        )
        assert r2.status_code == 400, r2.text
        detail = r2.json()["detail"]
        assert PAN not in detail and PAN not in r2.text
        assert "******234F" in detail
        assert "preview" in detail.lower()


def test_r8_cli_preview_masks_pan(env, monkeypatch, capsys) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw = cdsl(
        [("04-05-2025", REL, "CR", "5", "Off-Market Transfer")],
        settle_id="S-CLI",
    )
    path = Path(cfg.config_dir).parent / "cli_question.csv"
    path.write_bytes(raw)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
    cli_main(["import", str(path), "--pan", PAN])
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert PAN not in output
    assert "******234F" in output
    assert "question" in output


def test_r8_preview_visible_text_has_no_raw_pan(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw = cdsl(
        [
            ("04-05-2025", REL, "CR", "5", "Off-Market Transfer"),
            ("25-05-2025", REL, "DR", "2", "Market Sale"),
        ],
        settle_ids=["S1", "S2"],
    )
    prev = preview(conn, raw, "q.csv")
    assert PAN not in _visible_preview_text(prev)
    assert PAN not in str(prev.diff_events[0].reason)
    assert PAN not in str(prev.depository_groups[0].reason)


# --------------------------------------------------------------------------------------
# Non-blocking fixes
# --------------------------------------------------------------------------------------


def test_r8_nb1_identical_add_skip_snapshots_do_not_ask_question(env) -> None:
    cfg, conn = env
    now = today_ist().isoformat()
    conn.execute(
        "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)",
        (PAN, now),
    )
    conn.execute(
        "INSERT OR IGNORE INTO instruments (kind, isin, exchange, name) VALUES ('equity', ?, 'NSE', 'INFY Ltd')",
        (INFY,),
    )
    acc_id = _insert_account(conn, "demat", "CDSL", BO)
    inst_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (INFY,)).fetchone()[0])
    _insert_event(
        conn,
        event_type="OPENING_LOT",
        account_id=acc_id,
        instrument_id=inst_id,
        trade_date="2025-01-01",
        quantity="10",
        detail={
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
        dedup_key="opening-nb1",
    )
    do_import(
        env,
        zerodha(("INFY", INFY, "2025-02-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw = cdsl(
        [("02-02-2025", INFY, "CR", "10", "Market Purchase")],
        settle_id="S-NB1",
    )
    prev = preview(conn, raw, "nb1.csv")
    g = groups(prev, INFY)
    assert g.add_snapshot == g.skip_snapshot
    assert g.add_units == g.skip_units == Decimal("0")
    assert not g.needs_answer and g.question_kind is None
    assert prev.question_count == 0
    commit(env, prev, raw, {})
    assert units(conn, INFY) == Decimal("20")
    stored = conn.execute(
        "SELECT count(*) FROM ledger_events WHERE json_extract(detail, '$.cdsl_depository_txn') = 1"
    ).fetchone()[0]
    assert stored == 1


def test_r8_nb2_account_order_independent_of_creation_order(env) -> None:
    cfg_base, _ = env
    outcomes = []
    for idx, account_order in enumerate(
        [
            [("broker", "Zerodha", "SAME123"), ("demat", "Zerodha", "SAME123")],
            [("demat", "Zerodha", "SAME123"), ("broker", "Zerodha", "SAME123")],
        ]
    ):
        cfg_i = Config.load(
            data_dir=Path(cfg_base.data_dir).parent / f"data_r8_acc_{idx}",
            config_dir=Path(cfg_base.config_dir).parent / f"cfg_r8_acc_{idx}",
        )
        cfg_i.ensure_dirs()
        migrate(cfg_i.db_path)
        c = connect_rw(cfg_i.db_path)
        try:
            now = today_ist().isoformat()
            c.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)",
                (PAN, now),
            )
            c.execute(
                "INSERT INTO instruments (kind, isin, exchange, name) VALUES ('equity', ?, 'NSE', 'RELIANCE')",
                (REL,),
            )
            c.commit()
            acc_ids = [
                _insert_account(c, kind, inst, ext)
                for kind, inst, ext in account_order
            ]
            other_acc = _insert_account(c, "demat", "CDSL", "OTHER123")
            inst_id = int(c.execute("SELECT id FROM instruments WHERE isin = ?", (REL,)).fetchone()[0])
            by_kind = {kind: aid for (kind, _i, _e), aid in zip(account_order, acc_ids, strict=True)}
            broker_acc = by_kind["broker"]
            demat_acc = by_kind["demat"]
            _insert_event(
                c,
                event_type="BUY",
                account_id=broker_acc,
                instrument_id=inst_id,
                trade_date="2025-01-01",
                quantity="5",
                price="100",
                amount="500",
                dedup_key="nb2-buy-broker",
            )
            _insert_event(
                c,
                event_type="BUY",
                account_id=demat_acc,
                instrument_id=inst_id,
                trade_date="2025-01-01",
                quantity="5",
                price="200",
                amount="1000",
                dedup_key="nb2-buy-demat",
            )
            _insert_event(
                c,
                event_type="SELL",
                account_id=other_acc,
                instrument_id=inst_id,
                trade_date="2025-02-01",
                quantity="5",
                price="300",
                amount="1500",
                dedup_key="nb2-sell",
            )
            rep = realized(c, fy="2024-25")
            outcomes.append(
                (
                    rep.stcg_111a_gain,
                    sorted((r.units, r.actual_cost, r.gain) for r in rep.rows),
                    sorted((lot.remaining_units, lot.remaining_cost) for lot in replay_lots(load_ledger(c)).open_lots),
                )
            )
        finally:
            c.close()
    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] == Decimal("1000.00")


def test_r8_anb1_inbox_diff_filter_bar_wraps_cleanly() -> None:
    source = Path("frontend/src/components/inbox/InboxPreviewItem.tsx").read_text(encoding="utf-8")
    idx = source.index('["all",')
    block = source[idx - 400 : idx + 2200]
    assert "flex-wrap" in block
    assert "whitespace-nowrap" in block


# --------------------------------------------------------------------------------------
# Randomized properties
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_r8_randomized_every_unsettled_incoming_row_asks_question(env, seed: int) -> None:
    cfg, conn = env
    rng = random.Random(seed + 7100)
    buy_qty = rng.randint(5, 15)
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-05-01", "buy", str(buy_qty), "1000.00", f"B-{seed}")),
        "tb.csv",
    )
    rows: list[tuple[str, str, str, str, str]] = []
    if seed % 2 == 0:
        extra = rng.randint(1, 5)
        rows.append(("02-05-2025", REL, "CR", str(buy_qty + extra), "Market Purchase"))
        rows.append(("04-05-2025", REL, "DR", str(extra), "Off-Market Transfer"))
    gift = rng.randint(1, 9)
    rows.append(("10-05-2025", REL, "CR", str(gift), "Off-Market Transfer"))
    rows.append(("12-05-2025", REL, "DR", str(gift), "Off-Market Transfer"))
    if seed % 3 == 0:
        bonus = rng.randint(1, 4)
        rows.append(("14-05-2025", REL, "CR", str(bonus), "Corporate-Action Bonus_Issue"))
        rows.append(("15-05-2025", REL, "DR", str(bonus), "Off-Market Transfer"))
    named = [
        (day, f"S-{seed}-{i}", isin, drcr, qty, narration)
        for i, (day, isin, drcr, qty, narration) in enumerate(rows)
    ]
    rng.shuffle(named)
    raw = cdsl_rows(named)
    prev = preview(conn, raw, f"cancel-{seed}.csv")
    g = groups(prev, REL)
    assert g.has_broker_trades
    for d in prev.diff_events:
        if d.status == "duplicate":
            continue
        if d.settled_quantity < abs(d.quantity):
            assert g.needs_answer, (seed, d)
            assert d.status == "question", (seed, d.status, d.reason, d.settled_quantity)
            assert d.question_kind is not None
            assert "Settles existing broker trades" not in d.reason
    assert g.needs_answer, f"seed {seed} has unsettled cancelling rows"
    with pytest.raises(IngestionError):
        commit(env, prev, raw, {})


@pytest.mark.parametrize("seed", range(16))
def test_r8_randomized_single_account_row_order_includes_bonus_offmarket_market(
    env, seed: int
) -> None:
    cfg_base, _ = env
    rng = random.Random(seed + 8100)
    bonus = rng.randint(3, 8)
    off = rng.randint(3, 8)
    transfer_qty = rng.randint(3, 8)
    sell_qty = transfer_qty + rng.randint(1, min(3, bonus))
    market_qty = rng.randint(1, 3)
    base_rows = [
        ("10-04-2025", "S-BONUS", REL, "CR", str(bonus), "Bonus Issue"),
        ("10-04-2025", "S-OFF", REL, "CR", str(off), "Off-Market Transfer"),
        ("12-04-2025", "S-MKT", REL, "CR", str(market_qty), "Market Purchase"),
    ]
    if seed % 2 == 0:
        base_rows.append(("13-04-2025", "S-SALE", REL, "DR", "1", "Market Sale"))
    outcomes = []
    for idx, order in enumerate(
        [
            base_rows,
            list(reversed(base_rows)),
            rng.sample(base_rows, len(base_rows)),
        ]
    ):
        cfg_i = Config.load(
            data_dir=Path(cfg_base.data_dir).parent / f"data_r8_ord_{seed}_{idx}",
            config_dir=Path(cfg_base.config_dir).parent / f"cfg_r8_ord_{seed}_{idx}",
        )
        cfg_i.ensure_dirs()
        migrate(cfg_i.db_path)
        c = connect_rw(cfg_i.db_path)
        try:
            e = (cfg_i, c)
            raw = cdsl_rows(order)
            prev = preview(c, raw, "cdsl.csv")
            assert not groups(prev, REL).needs_answer
            commit(e, prev, raw, {})
            acc_id = int(
                c.execute(
                    "SELECT id FROM accounts WHERE kind = 'demat' AND institution = 'CDSL' AND external_id = ?",
                    (BO,),
                ).fetchone()[0]
            )
            inst_id = int(c.execute("SELECT id FROM instruments WHERE isin = ?", (REL,)).fetchone()[0])
            _insert_event(
                c,
                event_type="TRANSFER_IN",
                account_id=acc_id,
                instrument_id=inst_id,
                trade_date="2025-04-20",
                quantity=str(transfer_qty),
                price="1000",
                amount=str(transfer_qty * 1000),
                detail={
                    "original_acq_date": "2025-04-01",
                    "cost_known": True,
                    "acquired_known": True,
                },
                dedup_key=f"manual-transfer-r8-{seed}",
            )
            _insert_event(
                c,
                event_type="SELL",
                account_id=acc_id,
                instrument_id=inst_id,
                trade_date="2025-06-01",
                quantity=str(sell_qty),
                price="1500",
                amount=str(sell_qty * 1500),
                dedup_key=f"manual-sell-r8-{seed}",
            )
            outcomes.append(_single_account_lot_facts(c))
        finally:
            c.close()
    assert outcomes[0] == outcomes[1] == outcomes[2], seed


@pytest.mark.parametrize("seed", range(8))
def test_r8_randomized_no_raw_pan_in_error_or_preview_text(
    env, seed: int, monkeypatch, capsys
) -> None:
    cfg, conn = env
    qty = 5 + seed
    do_import(
        env,
        zerodha(("INFY", INFY, "2025-01-01", "buy", "10", "1000.00", f"B{seed}")),
        "tb.csv",
    )
    raw_main = cdsl(
        [
            ("02-01-2025", INFY, "CR", "10", "Market Purchase"),
            (f"{10 + seed:02d}-01-2025", INFY, "CR", str(qty), "Off-Market Transfer"),
        ],
        settle_ids=[f"S1-{seed}", f"S2-{seed}"],
    )
    prev = preview(conn, raw_main, f"main-{seed}.csv")
    g = groups(prev, INFY)
    assert g.needs_answer
    assert PAN not in _visible_preview_text(prev)

    path = Path(cfg.config_dir).parent / f"q-{seed}.csv"
    path.write_bytes(raw_main)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
    cli_main(["import", str(path), "--pan", PAN])
    captured = capsys.readouterr()
    out = captured.out + captured.err
    assert PAN not in out
    assert "******234F" in out

    do_import(
        env,
        cdsl(
            [("02-01-2025", INFY, "CR", "10", "Market Purchase")],
            settle_id=f"INTER-{seed}",
        ),
        "inter.csv",
    )
    with pytest.raises(IngestionError) as exc:
        commit(env, prev, raw_main, {g.group_key: "skip"})
    assert PAN not in str(exc.value)
    assert "******234F" in str(exc.value)


def test_preview_api_no_raw_pan_in_depository_groups_and_group_key(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw = cdsl(
        [("04-05-2025", REL, "CR", "5", "Off-Market Transfer")],
        settle_id="S-PAN",
    )
    hdrs = {"Origin": "https://localhost"}
    with _api_client(cfg, conn) as client:
        r = client.post(
            "/api/imports/preview",
            files={"file": ("pan.csv", raw, "text/csv")},
            headers=hdrs,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["depository_groups"]
        for g in body["depository_groups"]:
            assert PAN not in json.dumps(g)
            assert g["pan"] is None or g["pan"] != PAN
            assert g["pan"].startswith("******") if g["pan"] else True
        for d in body["diff_events"]:
            if d.get("group_key"):
                assert PAN not in d["group_key"]
        group = body["depository_groups"][0]
        # A plain hash of the PAN next to its masked form lets anyone recover the PAN by trying all.
        assert hashlib.sha256(PAN.encode()).hexdigest()[:8] not in group["group_key"]
        again = client.post(
            "/api/imports/preview",
            files={"file": ("pan.csv", raw, "text/csv")},
            headers=hdrs,
        ).json()
        assert again["depository_groups"][0]["group_key"] == group["group_key"]
        unknown = client.post(
            "/api/imports/commit",
            json={
                "preview_token": again["preview_token"],
                "pan_confirmations": {u["account_key"]: PAN for u in again["unconfirmed_accounts"]},
                "depository_answers": {"no-such-group": "add"},
            },
            headers=hdrs,
        )
        assert unknown.status_code == 400, unknown.text
        confirmations = {u["account_key"]: PAN for u in body["unconfirmed_accounts"]}
        c = client.post(
            "/api/imports/commit",
            json={
                "preview_token": body["preview_token"],
                "pan_confirmations": confirmations,
                "depository_answers": {group["group_key"]: "add"},
            },
            headers=hdrs,
        )
        assert c.status_code == 200, c.text


def test_switching_market_sale_transfer_out_to_sell_requires_proceeds(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-01-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw = cdsl(
        [("04-05-2025", REL, "DR", "5", "Market Sale")],
        settle_id="S-MS",
    )
    do_import(env, raw, "ms.csv", answers="add")
    row = conn.execute(
        """
        SELECT le.id FROM ledger_events le
        WHERE le.event_type = 'TRANSFER_OUT'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        """
    ).fetchone()
    ev_id = int(row["id"])
    before = int(conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0])
    hdrs = {"Origin": "https://localhost"}
    with _api_client(cfg, conn) as client:
        r = client.patch(f"/api/events/{ev_id}", json={"event_type": "SELL"}, headers=hdrs)
        assert r.status_code == 400, r.text
        assert "amount or price" in r.json()["detail"].lower()
        assert int(conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]) == before
        r2 = client.patch(
            f"/api/events/{ev_id}", json={"event_type": "SELL", "price": "120"}, headers=hdrs
        )
        assert r2.status_code == 200, r2.text
        body = r2.json()
        assert body["event_type"] == "SELL"
        assert Decimal(body["price"]) == Decimal("120")
        assert Decimal(body["amount"]) == Decimal("600")


def test_overview_recent_events_shows_source_quantity_for_partial_settlement(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1")),
        "tb.csv",
    )
    raw = cdsl(
        [("04-05-2025", REL, "CR", "15", "Market Purchase")],
        settle_id="S-PART",
    )
    do_import(env, raw, "part.csv", answers="add")
    row = conn.execute(
        """
        SELECT le.id FROM ledger_events le
        WHERE le.event_type = 'TRANSFER_IN'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        """
    ).fetchone()
    ev_id = int(row["id"])
    hdrs = {"Origin": "https://localhost"}
    with _api_client(cfg, conn) as client:
        events = client.get("/api/events", headers=hdrs).json()
        listed = next(e for e in events if e["id"] == ev_id)
        assert Decimal(listed["quantity"]) == Decimal("15")
        overview = client.get("/api/overview", headers=hdrs).json()
        recent = next(e for e in overview["recent_events"] if e["id"] == ev_id)
        assert Decimal(recent["quantity"]) == Decimal("15")
