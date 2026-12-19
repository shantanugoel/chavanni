"""Issue #14 round-7: preview is a rolled-back commit with fixed-date group snapshots.

All figures are made-up sample data.
"""

from __future__ import annotations

import hashlib
import random
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import ImportPreview, IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.quality import is_bonus_credit
from chavanni.core.ledger.user_actions import added_origin, record_added_row
from chavanni.core.tax.gains import realized_gains
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
REL = "INE002A01018"
INFY = "INE009A01021"
SGB = "IN0020210228"
BO = "1208160012345678"

ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,"
    "order_id,order_execution_time\n"
)


def zerodha(*rows: tuple[str, str, str, str, str, str, str], segment: str = "EQ") -> bytes:
    lines = [ZERODHA_HEADER]
    for sym, isin, day, side, qty, price, tid in rows:
        lines.append(
            f"{sym},{isin},{day},NSE,{segment},EQ,{side},false,{qty},{price},{tid},9{tid},{day}T10:00:00\n"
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
    out = [
        f'"BO ID","{bo}"\n"PAN","{pan}"\n"Period","01-11-2026 to 30-11-2026"\n\n',
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n',
    ]
    for i, (day, isin, drcr, qty, narration) in enumerate(txns):
        if settle_ids is not None:
            sid = settle_ids[i]
        elif settle_id is not None:
            sid = settle_id
        else:
            sid = f"20262{i:02d}"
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
    if answers is None:
        ans = {
            g.group_key: "add"
            for g in prev.depository_groups
            if g.needs_answer
        }
    else:
        ans = {
            g.group_key: answers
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


def add_split(conn, isin: str, ex_date: str, num: str = "2", den: str = "1") -> None:
    inst_id = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()[0]
    conn.execute(
        "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
        "VALUES (?, 'SPLIT', ?, ?, ?, 'manual', ?)",
        (inst_id, ex_date, num, den, datetime.now(UTC).isoformat()),
    )


def add_demat_opening(conn, *, bo: str = BO, isin: str = INFY, qty: str = "10", day: str = "2024-12-31") -> int:
    conn.execute("INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)", (PAN, datetime.now(UTC).isoformat()))
    cur = conn.execute(
        """
        INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at)
        VALUES ('demat', 'CDSL', ?, ?, 'single', 'active', ?)
        """,
        (bo, PAN, datetime.now(UTC).isoformat()),
    )
    acc_id = int(cur.lastrowid)
    inst_id = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()[0]
    conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, source_kind,
            import_file_id, dedup_key, occurrence_index, detail, created_at
        ) VALUES ('OPENING_LOT', ?, ?, ?, ?, ?, '0', '0', '0', 'INR', 'cas_cdsl',
                  NULL, ?, 0, ?, ?)
        """,
        (
            acc_id,
            inst_id,
            day,
            day,
            qty,
            f"opening-{bo}-{isin}",
            '{"demat_opening_balance": true, "cost_known": false, "acquired_known": false}',
            datetime.now(UTC).isoformat(),
        ),
    )
    return acc_id


def _api_client(cfg: Config, conn) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


# --------------------------------------------------------------------------------------
# Round-6 blocking repros
# --------------------------------------------------------------------------------------


def test_b1_credit_and_debit_displacing_stored_rows_asks_question(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(
            ("INFY", INFY, "2025-01-04", "buy", "10", "1200.00", "B2"),
            ("INFY", INFY, "2025-01-05", "sell", "10", "1300.00", "S2"),
        ),
        "tb.csv",
    )
    do_import(
        env,
        cdsl(
            [
                ("08-01-2025", INFY, "CR", "10", "Market Purchase"),
                ("09-01-2025", INFY, "DR", "10", "Market Sale"),
            ],
            settle_ids=["C1", "D1"],
        ),
        "c1.csv",
        answers="add",
    )
    before_gains = realized(conn, fy="2024-25")
    assert before_gains.incomplete_rows == [] and before_gains.totals_complete

    raw2 = cdsl(
        [
            ("04-01-2025", INFY, "CR", "10", "Market Purchase"),
            ("05-01-2025", INFY, "DR", "10", "Market Sale"),
        ],
        settle_ids=["C2", "D2"],
    )
    prev = preview(conn, raw2, "c2.csv")
    g = groups(prev, INFY)
    assert g.needs_answer, "add wakes the stored credit and debit even though net units stay 0"
    assert g.add_units == Decimal("0") and g.skip_units == Decimal("0")
    assert prev.question_count == 1
    assert g.add_snapshot is not None and g.skip_snapshot is not None
    assert g.add_snapshot != g.skip_snapshot

    # Skip leaves the stored rows settled and creates no incomplete sale.
    commit(env, prev, raw2, {g.group_key: "skip"})
    assert realized(conn, fy="2024-25").incomplete_rows == []
    assert units(conn, INFY) == Decimal("0")

    # Fresh copy: add keeps preview snapshot equal to post-commit snapshot.
    cfg2 = Config.load(
        data_dir=Path(cfg.data_dir).parent / "data_b1_add",
        config_dir=Path(cfg.config_dir).parent / "cfg_b1_add",
    )
    cfg2.ensure_dirs()
    migrate(cfg2.db_path)
    c2 = connect_rw(cfg2.db_path)
    try:
        e2 = (cfg2, c2)
        do_import(
            e2,
            zerodha(
                ("INFY", INFY, "2025-01-04", "buy", "10", "1200.00", "B2"),
                ("INFY", INFY, "2025-01-05", "sell", "10", "1300.00", "S2"),
            ),
            "tb.csv",
        )
        do_import(
            e2,
            cdsl(
                [
                    ("08-01-2025", INFY, "CR", "10", "Market Purchase"),
                    ("09-01-2025", INFY, "DR", "10", "Market Sale"),
                ],
                settle_ids=["C1", "D1"],
            ),
            "c1.csv",
            answers="add",
        )
        prev2 = preview(c2, raw2, "c2.csv")
        g2 = groups(prev2, INFY)
        assert g2.needs_answer
        commit(e2, prev2, raw2, {g2.group_key: "add"})
        assert realized(c2, fy="2024-25").incomplete_rows != []
        assert units(c2, INFY) == Decimal("0")
    finally:
        c2.close()


@pytest.mark.parametrize("credit_day", ["2024-05-01", "2024-07-01"])
def test_a1_b2_split_between_stored_events_and_incoming_credit(env, credit_day: str) -> None:
    _, conn = env
    do_import(env, zerodha(("INFY", INFY, "2024-01-10", "buy", "10", "1000.00", "B1")), "tb.csv")
    add_split(conn, INFY, "2024-06-01", "2", "1")
    before = units(conn, INFY)
    assert before == Decimal("20")
    raw = cdsl([(credit_day, INFY, "CR", "5", "Off-Market Transfer")], settle_id="C1")
    prev = preview(conn, raw, "c.csv")
    g = groups(prev, INFY)
    expected = Decimal("10") if credit_day < "2024-06-01" else Decimal("5")
    assert g.needs_answer
    assert g.add_units == expected and g.skip_units == Decimal("0")
    commit(env, prev, raw, {g.group_key: "add"})
    assert units(conn, INFY) - before == expected


@pytest.mark.parametrize("answer", ["add", "skip"])
def test_b3_demat_opening_balance_stays_in_snapshot(env, answer: str) -> None:
    cfg, conn = env
    do_import(env, zerodha(("INFY", INFY, "2025-01-01", "buy", "5", "1000.00", "B1")), "tb.csv")
    add_demat_opening(conn, bo=BO, isin=INFY, qty="10", day="2024-12-31")
    before = units(conn, INFY)
    assert before == Decimal("15")
    raw = cdsl(
        [
            ("02-01-2025", INFY, "CR", "5", "Market Purchase"),
            ("10-01-2025", INFY, "CR", "2", "Off-Market Transfer"),
        ],
        settle_ids=["S1", "S2"],
    )
    prev = preview(conn, raw, "c.csv")
    g = groups(prev, INFY)
    assert g.needs_answer
    assert g.add_units == Decimal("2") and g.skip_units == Decimal("0")
    commit(env, prev, raw, {g.group_key: answer})
    expected = Decimal("17") if answer == "add" else Decimal("15")
    assert units(conn, INFY) == expected
    assert units(conn, INFY) - before == (g.add_units if answer == "add" else g.skip_units)


def test_b4_same_day_bonus_and_off_market_credit_row_order_independent(env) -> None:
    cfg, conn = env
    do_import(
        env,
        zerodha(("INFY", INFY, "2025-02-01", "sell", "10", "1500.00", "S1")),
        "tb.csv",
    )
    rows = [
        ("05-01-2025", INFY, "CR", "10", "Bonus Issue"),
        ("05-01-2025", INFY, "CR", "10", "Off-Market Transfer"),
    ]
    outcomes = []
    for idx, order in enumerate([rows, list(reversed(rows))]):
        cfg_i = Config.load(
            data_dir=Path(cfg.data_dir).parent / f"data_b4_{idx}",
            config_dir=Path(cfg.config_dir).parent / f"cfg_b4_{idx}",
        )
        cfg_i.ensure_dirs()
        migrate(cfg_i.db_path)
        c = connect_rw(cfg_i.db_path)
        try:
            e = (cfg_i, c)
            do_import(e, zerodha(("INFY", INFY, "2025-02-01", "sell", "10", "1500.00", "S1")), "tb.csv")
            prev, _ = do_import(e, cdsl(order, settle_ids=["S1", "S2"]), "cdsl.csv")
            rep = realized(c, fy="2024-25")
            open_lots = sorted(
                (lot.acq_date.isoformat(), lot.remaining_units, lot.cost_known)
                for lot in replay_lots(load_ledger(c)).open_lots
            )
            outcomes.append(
                (
                    units(c, INFY),
                    rep.stcg_111a_gain,
                    rep.estimated_stcg_111a_tax,
                    rep.totals_complete,
                    len(rep.incomplete_rows),
                    open_lots,
                )
            )
        finally:
            c.close()
    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] == Decimal("10")
    # One demat and one broker share one queue by queue date: the off-market transfer credit
    # queues on 5 Jan, the same day as the bonus credit; the replay's content order sells the
    # known bonus first (issue #129).
    assert outcomes[0][1] == Decimal("15000.00")
    assert outcomes[0][2] == Decimal("3000.00")
    assert outcomes[0][3] is True and outcomes[0][4] == 0
    _ = conn


def test_seed_2045_sgb_same_day_credits_row_order_independent(env) -> None:
    cfg, _conn = env
    rows = [
        ("25-04-2024", SGB, "CR", "1", "Off-Market Transfer"),
        ("25-04-2024", SGB, "CR", "3", "Off-Market Transfer"),
        ("28-06-2024", SGB, "DR", "2", "Redemption"),
    ]
    outcomes = []
    for idx, (order, ids) in enumerate(
        [
            ([rows[0], rows[1], rows[2]], ["S1", "S2", "R1"]),
            ([rows[1], rows[0], rows[2]], ["S2", "S1", "R1"]),
        ]
    ):
        cfg_i = Config.load(
            data_dir=Path(cfg.data_dir).parent / f"data_2045_{idx}",
            config_dir=Path(cfg.config_dir).parent / f"cfg_2045_{idx}",
        )
        cfg_i.ensure_dirs()
        migrate(cfg_i.db_path)
        c = connect_rw(cfg_i.db_path)
        try:
            e = (cfg_i, c)
            prev = preview(c, cdsl(order, settle_ids=ids), "cdsl.csv")
            g = groups(prev, SGB)
            assert g.needs_answer is False
            commit(e, prev, cdsl(order, settle_ids=ids), {})
            rep = realized(c, fy="2024-25")
            rep_ledger = load_ledger(c)
            lots = sorted(
                (lot.acq_date.isoformat(), lot.remaining_units, lot.cost_known)
                for lot in replay_lots(rep_ledger).open_lots
            )
            outcomes.append(
                (
                    units(c, SGB),
                    lots,
                    sorted((r.units, r.actual_cost) for r in rep.incomplete_rows),
                )
            )
        finally:
            c.close()
    assert outcomes[0] == outcomes[1]


def test_b4_single_account_same_day_debits_row_order_independent(env) -> None:
    cfg, _conn = env
    credit_rows = [
        ("01-01-2025", INFY, "CR", "10", "Bonus Issue"),
        ("02-01-2025", INFY, "CR", "10", "Off-Market Transfer"),
    ]
    debit_rows = [
        ("01-02-2025", INFY, "DR", "10", "Off-Market Transfer"),
        ("01-02-2025", INFY, "DR", "10", "Market Sale"),
    ]
    outcomes = []
    for idx, order in enumerate([debit_rows, list(reversed(debit_rows))]):
        cfg_i = Config.load(
            data_dir=Path(cfg.data_dir).parent / f"data_b4c_{idx}",
            config_dir=Path(cfg.config_dir).parent / f"cfg_b4c_{idx}",
        )
        cfg_i.ensure_dirs()
        migrate(cfg_i.db_path)
        c = connect_rw(cfg_i.db_path)
        try:
            e = (cfg_i, c)
            all_rows = credit_rows + order
            prev = preview(c, cdsl(all_rows, settle_ids=["C1", "C2", "D1", "D2"]), "cdsl.csv")
            commit(e, prev, cdsl(all_rows, settle_ids=["C1", "C2", "D1", "D2"]), {})
            rep = realized(c, fy="2024-25")
            outcomes.append(
                (
                    units(c, INFY),
                    sorted((r.units, r.actual_cost, r.note) for r in rep.incomplete_rows),
                    [(r.units, r.gain) for r in rep.rows],
                    rep.totals_complete,
                )
            )
        finally:
            c.close()
    assert outcomes[0] == outcomes[1]


def test_b5a_stale_commit_empty_groups_refuses_cleanly(env) -> None:
    cfg, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1")), "tb.csv")
    raw1 = cdsl([("04-05-2025", REL, "CR", "5", "Off-Market Transfer")], settle_id="S99")
    prev1 = preview(conn, raw1, "c1.csv")
    g = groups(prev1, REL)
    assert g.needs_answer
    raw2 = raw1 + b"\n"
    do_import(env, raw2, "c2.csv", answers="add")
    count_before = conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0]
    with pytest.raises(IngestionError) as exc:
        commit(env, prev1, raw1, {})
    assert "gkey" not in str(exc.value) and "preview" in str(exc.value).lower() or "answer" in str(exc.value).lower()
    assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] == count_before


def test_b5b_stale_skip_preview_refused(env) -> None:
    cfg, conn = env
    do_import(env, zerodha(("INFY", INFY, "2025-01-01", "buy", "10", "1000.00", "B1")), "tb.csv")
    raw_main = cdsl(
        [
            ("02-01-2025", INFY, "CR", "10", "Market Purchase"),
            ("20-01-2025", INFY, "CR", "5", "Off-Market Transfer"),
        ],
        settle_ids=["S1", "S2"],
    )
    prev_main = preview(conn, raw_main, "c_main.csv")
    g = groups(prev_main, INFY)
    assert g.needs_answer and g.add_units == Decimal("5") and g.skip_units == Decimal("0")

    raw_inter = cdsl(
        [("02-01-2025", INFY, "CR", "10", "Market Purchase")],
        settle_id="S_INTER",
    )
    do_import(env, raw_inter, "c_inter.csv", answers="add")
    before = conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0]
    with pytest.raises(IngestionError, match="preview"):
        commit(env, prev_main, raw_main, {g.group_key: "skip"})
    assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] == before


def test_a4_stale_commit_via_web_is_400_not_500(env) -> None:
    cfg, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1")), "tb.csv")
    raw1 = cdsl([("04-05-2025", REL, "CR", "5", "Off-Market Transfer")], settle_id="S99")
    raw2 = raw1 + b"\n"
    hdrs = {"Origin": "https://localhost"}
    with _api_client(cfg, conn) as client:
        p1 = client.post("/api/imports/preview", files={"file": ("c1.csv", raw1, "text/csv")}, headers=hdrs)
        assert p1.status_code == 200, p1.text
        body1 = p1.json()
        conf1 = {u["account_key"]: PAN for u in body1["unconfirmed_accounts"]}
        p2 = client.post("/api/imports/preview", files={"file": ("c2.csv", raw2, "text/csv")}, headers=hdrs)
        body2 = p2.json()
        conf2 = {u["account_key"]: PAN for u in body2["unconfirmed_accounts"]}
        g2 = body2["depository_groups"][0]
        c2 = client.post(
            "/api/imports/commit",
            json={
                "preview_token": body2["preview_token"],
                "pan_confirmations": conf2,
                "depository_answers": {g2["group_key"]: "add"},
            },
            headers=hdrs,
        )
        assert c2.status_code == 200, c2.text
        stale = client.post(
            "/api/imports/commit",
            json={"preview_token": body1["preview_token"], "pan_confirmations": conf1},
            headers=hdrs,
        )
        assert stale.status_code == 400, stale.text
        assert "Internal Server Error" not in stale.text


def test_a2_b6_bonus_underscore_separator_and_tax(env) -> None:
    for text in (
        "Corporate-Action Bonus_Issue",
        "BONUS_ISSUE",
        "Bonus-Issue",
        "Bonus Issue",
    ):
        assert is_bonus_credit({"narration": text}) is True
    assert is_bonus_credit({"narration": "Off-Market Transfer"}) is False

    _, conn = env
    do_import(
        env,
        zerodha(
            ("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1"),
            ("RELIANCE", REL, "2025-06-01", "sell", "15", "1200.00", "S1"),
        ),
        "tb.csv",
    )
    raw = cdsl(
        [("10-05-2025", REL, "CR", "5", "Corporate-Action Bonus_Issue")],
        settle_id="BONUS1",
    )
    prev = preview(conn, raw, "bonus.csv")
    g = groups(prev, REL)
    assert g.question_kind == "bonus"
    assert "cost \u20b90" in g.reason
    commit(env, prev, raw, {g.group_key: "add"})
    rep = realized(conn, fy="2025-26")
    # One demat and one broker are one FIFO queue: the sale takes the 10 bought units and the
    # 5 known bonus units (gain 5*1200 + 10*(1200-1000) = 8,000).
    assert rep.stcg_111a_gain == Decimal("8000.00")
    assert rep.estimated_stcg_111a_tax == Decimal("1600.00")
    assert rep.excluded_sales_count == 0
    assert rep.incomplete_rows == []


def test_preview_leaves_no_trace_and_uses_one_as_of(env) -> None:
    cfg, conn = env
    do_import(env, zerodha(("INFY", INFY, "2024-01-10", "buy", "10", "1000.00", "B1")), "tb.csv")
    add_split(conn, INFY, "2024-06-01", "2", "1")
    tables = (
        "ledger_events",
        "import_files",
        "import_file_coverage",
        "statement_snapshots",
        "accounts",
        "instruments",
        "pans",
    )
    before = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    raw = cdsl([("01-07-2024", INFY, "CR", "5", "Off-Market Transfer")], settle_id="S-NEW")
    prev = preview(conn, raw, "preview.csv")
    after = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    assert after == before
    assert groups(prev, INFY).add_units == Decimal("5")


def test_frontend_inbox_masks_pan_in_aria_label_and_autoexpands_questions() -> None:
    source = "\n".join(
        Path(rel).read_text(encoding="utf-8")
        for rel in (
            "frontend/src/components/inbox/InboxPreviewItem.tsx",
            "frontend/src/hooks/useInboxImport.ts",
        )
    )
    assert 'aria-label={`Depository answer for ${g.instrument_name} ${g.pan ? maskPan(g.pan) : ""}`}' in source
    assert 'g.pan ?? ""}' not in source
    assert "res.question_count > 0" in source
    assert "No question: no broker trades exist" in source


# --------------------------------------------------------------------------------------
# Round-7 randomized property test: corporate actions, opening balances, shuffled rows,
# snapshot equality, stale previews and undo restoration
# --------------------------------------------------------------------------------------


def _facts(conn) -> tuple:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    holdings = sorted(
        (
            h.isin,
            h.units,
            h.cost_basis,
            h.cost_known,
            h.acquired_known,
            h.cost_unknown_units,
        )
        for h in compute_holdings(ledger, rep, pan=PAN)
    )
    lots = sorted(
        (
            lot.instrument_id,
            lot.acq_date.isoformat(),
            lot.event_type,
            lot.remaining_units,
            lot.remaining_cost,
            lot.cost_known,
            lot.acquired_known,
        )
        for lot in rep.open_lots
        if lot.remaining_units > 0
    )
    gains = []
    for fy in ("2024-25", "2025-26"):
        gr = realized_gains(ledger, fy, PAN, replay=rep)
        gains.append(
            (
                fy,
                sorted((r.isin, r.units, r.actual_cost, r.sale_consideration, r.gain, r.term) for r in gr.rows),
                sorted(
                    (r.isin, r.units, str(r.actual_cost), str(r.sale_consideration), r.reasons)
                    for r in gr.incomplete_rows
                ),
                gr.stcg_111a_gain,
                gr.ltcg_112a_gain,
                gr.estimated_stcg_111a_tax,
                gr.estimated_ltcg_112a_tax,
            )
        )
    rec = sorted(
        (r.isin, r.status, r.computed_units, r.reported_units)
        for r in compute_reconcile(ledger, pan=PAN)
    )
    return holdings, lots, gains, rec


def _setup_scenario(conn) -> None:
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)",
        (PAN, now),
    )
    for isin, name, kind in ((INFY, "INFY Ltd", "equity"), (SGB, "SGB 2030", "sgb")):
        conn.execute(
            "INSERT OR IGNORE INTO instruments (kind, isin, exchange, name) VALUES (?, ?, 'NSE', ?)",
            (kind, isin, name),
        )
    conn.execute(
        """
        INSERT OR IGNORE INTO accounts (
            kind, institution, external_id, owner_pan, holding_pattern, status, created_at
        ) VALUES ('demat', 'CDSL', ?, ?, 'single', 'active', ?)
        """,
        (BO, PAN, now),
    )
    acc_id = int(
        conn.execute(
            "SELECT id FROM accounts WHERE kind = 'demat' AND institution = 'CDSL' AND external_id = ?",
            (BO,),
        ).fetchone()[0]
    )
    sgb_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (SGB,)).fetchone()[0])
    infy_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (INFY,)).fetchone()[0])
    # Demat opening balance on the CDSL account: a later non-opening row supersedes it.
    conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, source_kind,
            import_file_id, dedup_key, occurrence_index, detail, created_at, origin
        ) VALUES ('OPENING_LOT', ?, ?, '2025-04-01', '2025-04-01', '10', '0', '0', '0',
                  'INR', 'cas_cdsl', NULL, ?, 0, ?, ?, ?)
        """,
        (
            acc_id,
            sgb_id,
            f"opening-{SGB}",
            '{"demat_opening_balance": true, "cost_known": false, "acquired_known": false}',
            now,
            added_origin(conn),
        ),
    )
    # (a row with no file is a row entered by hand, as far as an undo is concerned)
    record_added_row(
        conn, conn.execute("SELECT * FROM ledger_events WHERE dedup_key = ?", (f"opening-{SGB}",)).fetchone()
    )
    # Split and bonus between early broker rows and later CDSL rows.
    conn.execute(
        "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
        "VALUES (?, 'SPLIT', '2025-05-10', '2', '1', 'manual', ?)",
        (infy_id, now),
    )
    conn.execute(
        "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
        "VALUES (?, 'BONUS', '2025-05-12', '1', '1', 'manual', ?)",
        (sgb_id, now),
    )


def _scenario_rows(seed: int) -> tuple[list[tuple], list[tuple]]:
    rng = random.Random(seed)
    infy_buy = rng.randint(4, 12)
    sgb_buy = rng.randint(4, 10)
    infy_sell = rng.randint(1, max(1, infy_buy - 1))
    broker_rows = [
        ("INFY", INFY, "2025-05-01", "buy", str(infy_buy), "1000.00", f"B-INFY-{seed}"),
        ("SGB", SGB, "2025-05-02", "buy", str(sgb_buy), "5000.00", f"B-SGB-{seed}"),
        ("INFY", INFY, "2025-05-20", "sell", str(infy_sell), "1200.00", f"S-INFY-{seed}"),
    ]
    cdsl_rows = [
        ("03-05-2025", INFY, "CR", str(infy_buy), "Market Purchase", f"C-INFY-{seed}"),
        ("06-05-2025", INFY, "CR", str(rng.randint(1, 5)), "Off-Market Transfer", f"O-INFY-{seed}"),
        ("13-05-2025", INFY, "CR", str(rng.randint(1, 4)), "Corporate-Action Bonus_Issue", f"BN-INFY-{seed}"),
        ("15-05-2025", INFY, "DR", str(rng.randint(1, 3)), "Market Sale", f"D-INFY-{seed}"),
        ("04-05-2025", SGB, "CR", str(sgb_buy), "Market Purchase", f"C-SGB-{seed}"),
        ("07-05-2025", SGB, "CR", str(rng.randint(1, 3)), "Off-Market Transfer", f"O-SGB-{seed}"),
        ("22-05-2025", SGB, "DR", str(rng.randint(1, 2)), "Off-Market Transfer", f"D-SGB-{seed}"),
    ]
    return broker_rows, cdsl_rows


def _scenario_files(seed: int, *, reverse: bool) -> dict[str, bytes]:
    broker_rows, cdsl_rows = _scenario_rows(seed)
    rng = random.Random(seed + (999 if reverse else 0))
    rng.shuffle(broker_rows)
    rng.shuffle(cdsl_rows)
    broker_raw = zerodha(*[(s, i, d, side, q, p, t) for s, i, d, side, q, p, t in broker_rows])
    out = [
        f'"BO ID","{BO}"\n"PAN","{PAN}"\n"Period","01-05-2025 to 31-05-2025"\n\n',
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n',
    ]
    for day, isin, drcr, qty, narration, sid in cdsl_rows:
        out.append(
            f'"{day}","{sid}","{isin}","SECURITY {isin}","{drcr}","{qty}","0","1208160000000000","{narration}"\n'
        )
    return {"broker.csv": broker_raw, "cdsl.csv": "".join(out).encode()}


def _facts_from_base(base_conn) -> tuple:
    with closing(connect_rw(Path(":memory:"), check_version=False)) as clone:
        base_conn.backup(clone)
        return _facts(clone)


def _run_scenario(env, prepared, files: dict[str, bytes], rng):
    from chavanni.core.clock import today_ist
    from chavanni.core.ingest.depository import capture_state

    cfg, _ = env
    with closing(connect_rw(Path(":memory:"), check_version=False)) as conn:
        prepared.backup(conn)
        case_env = (cfg, conn)
        order = list(files)
        rng.shuffle(order)
        facts_before: dict[str, tuple] = {}
        import_ids: dict[str, int] = {}
        for key in order:
            raw = files[key]
            prev = preview(conn, raw, key)
            assert prev == preview(conn, raw, key)
            qgroups = [g for g in prev.depository_groups if g.needs_answer]
            answers = {
                g.group_key: (
                    "add"
                    if hashlib.sha256(f"{key}:{g.group_key}".encode()).digest()[0] % 2 == 0
                    else "skip"
                )
                for g in qgroups
            }
            facts_before[key] = _facts(conn)
            res = commit(case_env, prev, raw, answers)
            import_ids[key] = res.import_file_id
            specs = {}
            for g in prev.depository_groups:
                iid_row = conn.execute(
                    "SELECT id FROM instruments WHERE isin = ?", (g.isin,)
                ).fetchone()
                specs[g.group_key] = (g.pan or PAN, int(iid_row["id"]) if iid_row else None)
            instrument_ids = [iid for _pan, iid in specs.values() if iid is not None]
            post = capture_state(conn, specs, instrument_ids, as_of=today_ist())
            for g in prev.depository_groups:
                chosen = answers.get(g.group_key, "add")
                expected = g.add_snapshot if chosen == "add" else g.skip_snapshot
                assert expected is not None
                assert post.snapshots[g.group_key] == expected, (key, g.group_key, chosen)
        final_facts = _facts(conn)
        for key in reversed(order):
            reverse_import(conn, import_ids[key])
            assert _facts(conn) == facts_before[key], key
        assert _facts(conn) == _facts_from_base(prepared)
        return final_facts


@pytest.mark.parametrize("seed", range(20))
def test_randomized_snapshots_corporate_actions_opening_balances_and_row_order(env, seed: int) -> None:
    from chavanni.core.db.connect import write_tx

    _cfg, base = env
    with closing(connect_rw(Path(":memory:"), check_version=False)) as prepared:
        base.backup(prepared)
        with write_tx(prepared):
            _setup_scenario(prepared)
        files_a = _scenario_files(seed + 11, reverse=False)
        files_b = _scenario_files(seed + 11, reverse=True)
        # Different CSV row order and file import order; answers are per (file, group) so the
        # same groups get the same answers in both runs.
        facts_a = _run_scenario(env, prepared, files_a, random.Random(seed + 31))
        facts_b = _run_scenario(env, prepared, files_b, random.Random(seed + 37))
        assert facts_a == facts_b, seed


@pytest.mark.parametrize("seed", range(12))
def test_randomized_stale_preview_is_refused(env, seed: int) -> None:
    cfg, conn = env
    rng = random.Random(seed + 9000)
    do_import(env, zerodha(("INFY", INFY, "2025-01-01", "buy", "10", "1000.00", "B1")), "tb.csv")
    qty = rng.randint(2, 8)
    raw_main = cdsl(
        [
            ("02-01-2025", INFY, "CR", "10", "Market Purchase"),
            ("25-01-2025", INFY, "CR", str(qty), "Off-Market Transfer"),
        ],
        settle_ids=[f"S1-{seed}", f"S2-{seed}"],
    )
    prev = preview(conn, raw_main, "main.csv")
    g = groups(prev, INFY)
    assert g.needs_answer
    raw_inter = cdsl(
        [("02-01-2025", INFY, "CR", "10", "Market Purchase")],
        settle_id=f"INTER-{seed}",
    )
    do_import(env, raw_inter, "inter.csv", answers="add")
    before = conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0]
    for answer in ("add", "skip"):
        with pytest.raises(IngestionError, match="preview"):
            commit(env, prev, raw_main, {g.group_key: answer})
        assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] == before


def test_nb2_no_cdsl_multi_account_same_day_buys_follow_main_order(env) -> None:
    """Two broker accounts, same-day buys across files without order_execution_time."""
    cfg, _conn = env
    header = (
        "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id\n"
    )

    def tradebook(rows: list[tuple[str, str, str]]) -> bytes:
        return (
            header
            + "".join(
                f"RELIANCE,{REL},2025-05-05,NSE,EQ,EQ,buy,false,{qty},{price},{tid}\n"
                for qty, price, tid in rows
            )
        ).encode()

    file1 = tradebook([("10", "100.00", "T-A1")])
    file2 = tradebook([("10", "110.00", "T-A2")])
    file_other = tradebook([("5", "200.00", "T-OTHER")]).replace(
        b"2025-05-05", b"2025-05-04"
    )
    expected_by_order = [
        {"ZERODHA-AB1234": [Decimal("1000"), Decimal("1100")], "ZERODHA-CD5678": [Decimal("1000")]},
        {"ZERODHA-AB1234": [Decimal("1100"), Decimal("1000")], "ZERODHA-CD5678": [Decimal("1000")]},
    ]
    for order_idx, files in enumerate(
        [
            [
                ("tradebook-AB1234.csv", file1),
                ("tradebook-AB1234-2.csv", file2),
                ("tradebook-CD5678.csv", file_other),
            ],
            [
                ("tradebook-AB1234-2.csv", file2),
                ("tradebook-AB1234.csv", file1),
                ("tradebook-CD5678.csv", file_other),
            ],
        ]
    ):
        cfg_i = Config.load(
            data_dir=Path(cfg.data_dir).parent / f"data_nb2_{order_idx}",
            config_dir=Path(cfg.config_dir).parent / f"cfg_nb2_{order_idx}",
        )
        cfg_i.ensure_dirs()
        migrate(cfg_i.db_path)
        c = connect_rw(cfg_i.db_path)
        try:
            for name, raw in files:
                prev = preview(c, raw, name)
                if prev.already_imported or (prev.new_count == 0 and prev.duplicate_count > 0):
                    continue
                commit_import(
                    c,
                    cfg_i,
                    prev,
                    raw,
                    pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
                )
            rep = replay_lots(load_ledger(c))
            got: dict[str, list[Decimal]] = {}
            for lot in sorted(
                rep.open_lots,
                key=lambda lot: (lot.account_id, lot.recorded_on or lot.acq_date),
            ):
                acc = c.execute(
                    "SELECT external_id FROM accounts WHERE id = ?", (lot.account_id,)
                ).fetchone()
                got.setdefault(str(acc["external_id"]), []).append(lot.remaining_cost)
            assert got == expected_by_order[order_idx], (order_idx, got)
        finally:
            c.close()
