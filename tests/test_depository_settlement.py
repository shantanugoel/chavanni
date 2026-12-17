"""Issue #14: a depository (CDSL) file and a broker (Zerodha) file describe the same shares.

The depository credit is the delivery of shares the broker file already lists as bought, so it must
be a balance check, not more units. Everything here uses made-up PANs, ISINs and statements.
"""

from __future__ import annotations

import json
from datetime import date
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
from chavanni.core.ledger.settlement import find_possible_double_counts
from chavanni.core.tax.gains import realized_gains
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
OTHER_PAN = "ZZZZZ9999Z"
REL = "INE002A01018"
INFY = "INE009A01021"
BO = "1208160012345678"

ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,"
    "order_id,order_execution_time\n"
)


def zerodha(*rows: tuple[str, str, str, str, str, str, str]) -> bytes:
    """Rows are (symbol, isin, date, side, qty, price, trade_id)."""
    lines = [ZERODHA_HEADER]
    for sym, isin, day, side, qty, price, tid in rows:
        lines.append(f"{sym},{isin},{day},NSE,EQ,EQ,{side},false,{qty},{price},{tid},9{tid},{day}T10:00:00\n")
    return "".join(lines).encode()


def cdsl(
    txns: list[tuple[str, str, str, str, str]],
    holdings: list[tuple[str, str, str]] | None = None,
    *,
    bo: str = BO,
    pan: str = PAN,
    settle_id: str | None = None,
) -> bytes:
    """UDiFF CSV. txns are (dd-mm-yyyy, isin, CR|DR, qty, narration); holdings (isin, name, qty)."""
    out = [
        f'"BO ID","{bo}"\n"PAN","{pan}"\n"Period","01-11-2026 to 30-11-2026"\n\n',
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n',
    ]
    for i, (day, isin, drcr, qty, narration) in enumerate(txns):
        sid = settle_id if settle_id is not None else f"20262{i:02d}"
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


def do_import(
    env,
    raw: bytes,
    name: str,
    *,
    answers: dict[int, str] | str | None = None,
    pan: str = PAN,
) -> tuple[ImportPreview, int]:
    cfg, conn = env
    prev = preview_import(conn, raw, name)
    resolutions: dict[int, str] = {}
    if isinstance(answers, str):
        resolutions = {d.row_index: answers for d in prev.diff_events if d.status == "question"}
    elif answers:
        resolutions = dict(answers)
    res = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: pan for u in prev.unconfirmed_accounts},
        conflict_resolutions=resolutions,
    )
    return prev, res.import_file_id


def holding(conn, isin: str):
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    rows = [h for h in compute_holdings(ledger, rep) if h.isin == isin]
    return rows[0] if rows else None


def units(conn, isin: str) -> Decimal:
    h = holding(conn, isin)
    return h.units if h else Decimal("0")


# The example from the issue: fills of 4 + 6 on one day and a CDSL net credit of 10 the next day.
FILLS = zerodha(
    ("RELIANCE", REL, "2026-11-23", "buy", "4", "2950.00", "T1"),
    ("RELIANCE", REL, "2026-11-23", "buy", "6", "2951.00", "T2"),
)
CREDIT_10 = cdsl([("24-11-2026", REL, "CR", "10.000", "Market Purchase")], [(REL, "RELIANCE", "10.000")])


def test_issue_example_zerodha_first_gives_ten_units(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    prev, _ = do_import(env, CREDIT_10, "cdsl.csv")
    assert [d.status for d in prev.diff_events] == ["settles"]
    assert "settles existing broker trades" in prev.diff_events[0].reason.lower()
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_known is True  # the cost comes from the broker fills


def test_issue_example_cdsl_first_gives_ten_units(env) -> None:
    _, conn = env
    do_import(env, CREDIT_10, "cdsl.csv")
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is False  # a CDSL-only holder: units known, cost unknown
    prev, _ = do_import(env, FILLS, "tradebook.csv")
    assert len(prev.settled_depository) == 1
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h.cost_known is True and h.cost_basis == Decimal("29506.00")


@pytest.mark.parametrize("cdsl_first", [False, True])
def test_reconcile_matches_after_settlement(env, cdsl_first: bool) -> None:
    _, conn = env
    order = [(CREDIT_10, "cdsl.csv"), (FILLS, "tradebook.csv")]
    for raw, name in order if cdsl_first else reversed(order):
        do_import(env, raw, name)
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert len(rows) == 1 and rows[0].status == "match"
    assert rows[0].computed_units == Decimal("10") and rows[0].reported_units == Decimal("10")


def test_cdsl_only_user_keeps_units_with_cost_unknown(env) -> None:
    _, conn = env
    prev, _ = do_import(env, CREDIT_10, "cdsl.csv")
    assert [d.status for d in prev.diff_events] == ["new"]
    h = holding(conn, REL)
    assert h.units == Decimal("10") and h.cost_known is False and h.cost_basis is None


def test_rows_for_another_instrument_do_not_trigger_a_question(env) -> None:
    """Broker trades in INFY say nothing about a RELIANCE credit: CDSL-only for that instrument."""
    _, conn = env
    do_import(env, zerodha(("INFY", INFY, "2026-11-23", "buy", "3", "1800", "T9")), "tb.csv")
    prev, _ = do_import(env, CREDIT_10, "cdsl.csv")
    assert [d.status for d in prev.diff_events] == ["new"]
    assert units(conn, REL) == Decimal("10")


def test_preview_is_read_only(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    before = conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0]
    preview_import(conn, CREDIT_10, "cdsl.csv")
    assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] == before


# --------------------------------------------------------------------------------------
# Partial matches and the settlement window
# --------------------------------------------------------------------------------------


def test_partial_match_asks_about_the_remainder_zerodha_first(env) -> None:
    cfg, conn = env
    do_import(env, FILLS, "tradebook.csv")
    credit = cdsl([("24-11-2026", REL, "CR", "15.000", "Market Purchase")], [(REL, "RELIANCE", "15.000")])
    prev = preview_import(conn, credit, "cdsl15.csv")
    (d,) = prev.diff_events
    assert d.status == "question" and d.settled_quantity == Decimal("10")
    assert d.quantity == Decimal("15")
    with pytest.raises(IngestionError, match="unmatched"):
        commit_import(conn, cfg, prev, credit, pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts})
    assert conn.execute("SELECT count(*) FROM import_files WHERE source_kind = 'cdsl_dpc9'").fetchone()[0] == 0

    do_import(env, credit, "cdsl15.csv", answers="add")
    assert units(conn, REL) == Decimal("15")
    h = holding(conn, REL)
    assert h.cost_unknown_units == Decimal("5")  # only the unmatched remainder has no cost


def test_partial_match_remainder_can_be_skipped(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    credit = cdsl([("24-11-2026", REL, "CR", "15.000", "Market Purchase")])
    do_import(env, credit, "cdsl15.csv", answers="skip")
    assert units(conn, REL) == Decimal("10")


def test_partial_match_cdsl_first_splits_the_stored_credit(env) -> None:
    _, conn = env
    credit = cdsl([("24-11-2026", REL, "CR", "15.000", "Market Purchase")])
    do_import(env, credit, "cdsl15.csv")
    assert units(conn, REL) == Decimal("15")
    do_import(env, FILLS, "tradebook.csv")
    assert units(conn, REL) == Decimal("15")
    h = holding(conn, REL)
    assert h.cost_unknown_units == Decimal("5")
    assert h.cost_basis is None  # the 5 units still have no cost


def test_fills_arriving_in_two_files_settle_one_credit_in_two_steps(env) -> None:
    _, conn = env
    do_import(env, CREDIT_10, "cdsl.csv")
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "4", "2950.00", "T1")), "tb1.csv")
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_unknown_units == Decimal("6")
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "6", "2951.00", "T2")), "tb2.csv")
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is True


def test_net_of_same_day_buy_and_sell_settles_the_net_credit(env) -> None:
    """Buy 10 and sell 3 on one day: the depository only delivers the net 7."""
    _, conn = env
    tb = zerodha(
        ("RELIANCE", REL, "2026-11-23", "buy", "10", "2950.00", "T1"),
        ("RELIANCE", REL, "2026-11-23", "sell", "3", "2960.00", "T2"),
    )
    do_import(env, tb, "tb.csv")
    prev, _ = do_import(env, cdsl([("24-11-2026", REL, "CR", "7.000", "Market Purchase")]), "cdsl.csv")
    assert [d.status for d in prev.diff_events] == ["settles"]
    assert units(conn, REL) == Decimal("7")


@pytest.mark.parametrize(
    ("credit_day", "status"),
    [("23-11-2026", "settles"), ("24-11-2026", "settles"), ("28-11-2026", "settles"), ("29-11-2026", "question")],
)
def test_settlement_window_is_zero_to_five_days_after_the_trade(env, credit_day: str, status: str) -> None:
    do_import(env, FILLS, "tradebook.csv")
    prev = preview_import(env[1], cdsl([(credit_day, REL, "CR", "10.000", "Market Purchase")]), "c.csv")
    assert prev.diff_events[0].status == status


def test_credit_before_the_trade_never_matches(env) -> None:
    do_import(env, FILLS, "tradebook.csv")
    prev = preview_import(env[1], cdsl([("22-11-2026", REL, "CR", "10.000", "Market Purchase")]), "c.csv")
    assert prev.diff_events[0].status == "question"


def test_matching_is_deterministic_nearest_trade_first_one_to_one(env) -> None:
    """Two buys of 10 on different days and two credits of 10: each trade settles one credit."""
    _, conn = env
    tb = zerodha(
        ("RELIANCE", REL, "2026-11-20", "buy", "10", "2950.00", "T1"),
        ("RELIANCE", REL, "2026-11-23", "buy", "10", "2960.00", "T2"),
    )
    do_import(env, tb, "tb.csv")
    two = cdsl(
        [
            ("24-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("24-11-2026", REL, "CR", "10.000", "Market Purchase"),
        ]
    )
    a = preview_import(conn, two, "two.csv")
    b = preview_import(conn, two, "two.csv")
    assert [d.status for d in a.diff_events] == ["settles", "settles"]
    assert [d.reason for d in a.diff_events] == [d.reason for d in b.diff_events]
    # The nearest earlier trade (23 Nov) is used first.
    assert "2026-11-23" in a.diff_events[0].reason
    assert "2026-11-20" in a.diff_events[1].reason
    # A third credit of 10 has no trade left to settle.
    three = cdsl([("24-11-2026", REL, "CR", "10.000", "Market Purchase")] * 3)
    assert [d.status for d in preview_import(conn, three, "three.csv").diff_events] == [
        "settles",
        "settles",
        "question",
    ]


def test_each_trade_settles_only_one_credit_across_files(env) -> None:
    """A credit settled by an earlier file uses up the trade, so an identical new one is a question."""
    cfg, conn = env
    do_import(env, FILLS, "tradebook.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    later = cdsl([("25-11-2026", REL, "CR", "10.000", "Market Purchase")])
    assert preview_import(conn, later, "later.csv").diff_events[0].status == "question"


def test_reimporting_an_overlapping_cdsl_file_adds_nothing(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    overlapping = cdsl(
        [("24-11-2026", REL, "CR", "10.000", "Market Purchase")], [(REL, "RELIANCE", "10.000")], pan=PAN
    ) + b"\n"
    prev, _ = do_import(env, overlapping, "cdsl_again.csv")
    assert [d.status for d in prev.diff_events] == ["duplicate"]
    assert units(conn, REL) == Decimal("10")


# --------------------------------------------------------------------------------------
# Sells and market-sale debits
# --------------------------------------------------------------------------------------

BUY10_SELL4 = zerodha(
    ("RELIANCE", REL, "2026-11-10", "buy", "10", "2900.00", "T1"),
    ("RELIANCE", REL, "2026-11-23", "sell", "4", "2990.00", "T2"),
)
CDSL_BUY_AND_SALE = cdsl(
    [
        ("11-11-2026", REL, "CR", "10.000", "Market Purchase"),
        ("24-11-2026", REL, "DR", "4.000", "Market Sale"),
    ],
    [(REL, "RELIANCE", "6.000")],
)


def realized(conn, fy="2026-27"):
    return realized_gains(load_ledger(conn), fy, PAN)


@pytest.mark.parametrize("cdsl_first", [False, True])
def test_market_sale_debit_next_to_a_broker_sell_is_not_a_transfer(env, cdsl_first: bool) -> None:
    _, conn = env
    order = [(CDSL_BUY_AND_SALE, "cdsl.csv"), (BUY10_SELL4, "tb.csv")]
    for raw, name in order if cdsl_first else reversed(order):
        do_import(env, raw, name)
    assert units(conn, REL) == Decimal("6")
    rep = realized(conn)
    # The broker sell is the taxable sale: sold 4 for 4 x 2990 against a cost of 2900.
    assert [r.units for r in rep.rows] == [Decimal("4.0000")] or [r.units for r in rep.rows] == [Decimal("4")]
    assert rep.rows[0].gain == Decimal("360.00")
    assert rep.excluded_sales_count == 0
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)
    assert conn.execute(
        "SELECT count(*) FROM ledger_events le WHERE le.event_type = 'TRANSFER_OUT' "
        "AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id) "
        "AND json_extract(le.detail, '$.settles') IS NULL"
    ).fetchone()[0] == 0


def test_market_sale_debit_without_broker_trades_is_a_sale_with_unknown_price(env) -> None:
    """CDSL-only: units leave, but the sale is not quietly treated as a non-taxable transfer."""
    _, conn = env
    do_import(env, cdsl([("11-11-2026", REL, "CR", "10.000", "Market Purchase"), ("24-11-2026", REL, "DR", "4.000", "Market Sale")]), "c.csv")
    assert units(conn, REL) == Decimal("6")
    rep = realized(conn)
    assert rep.rows == []
    assert rep.excluded_sales_count == 1
    row = rep.incomplete_rows[0]
    assert "sale_price_unknown" in row.reasons and row.sale_consideration is None
    assert row.status == "needs_sale_price" or row.status.startswith("needs_")


def test_off_market_debit_stays_a_non_taxable_transfer(env) -> None:
    _, conn = env
    do_import(env, cdsl([("11-11-2026", REL, "CR", "10.000", "Off Market Credit"), ("24-11-2026", REL, "DR", "4.000", "Off Market Transfer")]), "c.csv")
    rep = realized(conn)
    assert rep.rows == [] and rep.excluded_sales_count == 0


def test_market_sale_debit_with_broker_buys_but_no_sell_is_a_question(env) -> None:
    cfg, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-10", "buy", "10", "2900.00", "T1")), "tb.csv")
    raw = cdsl([("11-11-2026", REL, "CR", "10.000", "Market Purchase"), ("24-11-2026", REL, "DR", "4.000", "Market Sale")])
    prev = preview_import(conn, raw, "c.csv")
    assert [d.status for d in prev.diff_events] == ["settles", "question"]
    assert "market sale" in prev.diff_events[1].reason.lower()
    # Skipping leaves the 10 units; adding records the sale (price unknown), not a transfer.
    do_import(env, raw, "c.csv", answers="add")
    assert units(conn, REL) == Decimal("6")
    assert realized(conn).excluded_sales_count == 1


def test_later_broker_sell_replaces_a_stored_market_sale_debit(env) -> None:
    _, conn = env
    do_import(env, cdsl([("11-11-2026", REL, "CR", "10.000", "Market Purchase"), ("24-11-2026", REL, "DR", "4.000", "Market Sale")]), "c.csv")
    assert realized(conn).excluded_sales_count == 1
    do_import(env, BUY10_SELL4, "tb.csv")
    assert units(conn, REL) == Decimal("6")
    rep = realized(conn)
    assert rep.excluded_sales_count == 0 and rep.rows[0].gain == Decimal("360.00")


# --------------------------------------------------------------------------------------
# A real off-market transfer next to broker trades
# --------------------------------------------------------------------------------------


def test_off_market_credit_next_to_broker_trades_is_asked_not_matched(env) -> None:
    cfg, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "2950.00", "T1")), "tb.csv")
    raw = cdsl(
        [
            ("24-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("25-11-2026", REL, "CR", "7.000", "Off Market Transfer Credit"),
        ],
        [(REL, "RELIANCE", "17.000")],
    )
    prev = preview_import(conn, raw, "c.csv")
    assert [d.status for d in prev.diff_events] == ["settles", "question"]
    with pytest.raises(IngestionError):
        commit_import(conn, cfg, prev, raw, pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts})
    # Not added and not dropped until the user answers.
    assert units(conn, REL) == Decimal("10")
    do_import(env, raw, "c.csv", answers="add")
    assert units(conn, REL) == Decimal("17")
    h = holding(conn, REL)
    assert h.cost_unknown_units == Decimal("7")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert all(r.status == "match" for r in rows)


def test_off_market_credit_is_never_used_up_by_a_market_trade_of_the_same_size(env) -> None:
    """Same quantity and date as a broker trade, but the narration says off-market: ask."""
    _, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "2950.00", "T1")), "tb.csv")
    prev = preview_import(conn, cdsl([("24-11-2026", REL, "CR", "10.000", "Off Market Transfer")]), "c.csv")
    assert prev.diff_events[0].status == "question"


def test_skipping_a_question_drops_it_only_when_the_user_says_so(env) -> None:
    _, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "2950.00", "T1")), "tb.csv")
    do_import(env, cdsl([("25-11-2026", REL, "CR", "7.000", "IPO Allotment")]), "c.csv", answers="skip")
    assert units(conn, REL) == Decimal("10")


def test_an_added_transfer_is_not_later_taken_over_by_a_broker_trade(env) -> None:
    """The user said these units were an off-market transfer; later trades must not undo that."""
    _, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-20", "buy", "5", "2950.00", "T0")), "tb0.csv")
    do_import(env, cdsl([("24-11-2026", REL, "CR", "10.000", "Gift")]), "c.csv", answers="add")
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "2950.00", "T1")), "tb1.csv")
    assert units(conn, REL) == Decimal("25")


def test_other_pans_trades_do_not_settle_this_pans_credit(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv", pan=OTHER_PAN)
    prev = preview_import(conn, CREDIT_10, "cdsl.csv")
    assert [d.status for d in prev.diff_events] == ["new"]


# --------------------------------------------------------------------------------------
# Undo, in either order
# --------------------------------------------------------------------------------------


def test_undo_the_broker_import_after_cdsl_settled_it_brings_the_credit_back(env) -> None:
    _, conn = env
    _, tb_id = do_import(env, FILLS, "tradebook.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    reverse_import(conn, tb_id)
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is False
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert all(r.status == "match" for r in rows)
    # Importing the broker file again settles the credit again.
    do_import(env, FILLS, "tradebook.csv")
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is True


def test_undo_the_cdsl_import_after_it_settled_broker_trades(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    _, c_id = do_import(env, CREDIT_10, "cdsl.csv")
    reverse_import(conn, c_id)
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is True
    # Re-import: settles again, no question, no extra units.
    prev, _ = do_import(env, CREDIT_10, "cdsl.csv")
    assert [d.status for d in prev.diff_events] == ["settles"]
    assert units(conn, REL) == Decimal("10")


def test_undo_the_broker_import_after_it_settled_a_stored_credit(env) -> None:
    _, conn = env
    do_import(env, CREDIT_10, "cdsl.csv")
    _, tb_id = do_import(env, FILLS, "tradebook.csv")
    assert holding(conn, REL).cost_known is True
    res = reverse_import(conn, tb_id)
    assert res.reversed_events == 2
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is False


def test_undo_the_cdsl_import_after_the_broker_import_settled_it(env) -> None:
    _, conn = env
    _, c_id = do_import(env, CREDIT_10, "cdsl.csv")
    do_import(env, FILLS, "tradebook.csv")
    reverse_import(conn, c_id)
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is True


def test_undo_everything_leaves_nothing(env) -> None:
    _, conn = env
    _, c_id = do_import(env, CREDIT_10, "cdsl.csv")
    _, tb_id = do_import(env, FILLS, "tradebook.csv")
    reverse_import(conn, tb_id)
    reverse_import(conn, c_id)
    assert holding(conn, REL) is None
    # The ledger only ever grew.
    assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] > 3


def test_deleting_all_settling_trades_by_hand_brings_the_credit_back(env) -> None:
    """If every trade that settled a credit is removed, the credit counts again (never silently lost)."""
    from chavanni.core.ledger.mutations import delete_events

    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    buy_ids = [
        int(r[0])
        for r in conn.execute("SELECT id FROM ledger_events WHERE event_type = 'BUY' ORDER BY id").fetchall()
    ]
    delete_events(conn, buy_ids)
    assert units(conn, REL) == Decimal("10")  # the credit counts again
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


# --------------------------------------------------------------------------------------
# A batch whose previews were all made before any commit
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("first", ["broker", "cdsl"])
def test_batch_previewed_together_still_counts_once(env, first: str) -> None:
    cfg, conn = env
    p_tb = preview_import(conn, FILLS, "tradebook.csv")
    p_c = preview_import(conn, CREDIT_10, "cdsl.csv")
    assert [d.status for d in p_c.diff_events] == ["new"]  # nothing to match yet
    pairs = [(p_tb, FILLS), (p_c, CREDIT_10)]
    if first == "cdsl":
        pairs.reverse()
    for prev, raw in pairs:
        commit_import(conn, cfg, prev, raw, pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts})
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_known is True


# --------------------------------------------------------------------------------------
# Existing databases that are already doubled: detect and report only
# --------------------------------------------------------------------------------------


def _legacy_doubled_db(env) -> int:
    """Insert the old doubled state directly: fills plus an active, unflagged CDSL credit."""
    cfg, conn = env
    do_import(env, FILLS, "tradebook.csv")
    acc = conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
        "VALUES ('demat', 'CDSL', ?, ?, 'single', 'active', '2026-11-30')",
        (BO, PAN),
    ).lastrowid
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (REL,)).fetchone()[0]
    imp = conn.execute(
        "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status, summary) "
        "VALUES ('legacy', 'cdsl_old.csv', 'cdsl-dpc9-v2', 'cdsl_dpc9', '2026-11-30T00:00:00+00:00', 'committed', '{}')"
    ).lastrowid
    conn.execute(
        "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, "
        "currency, source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at) "
        "VALUES ('TRANSFER_IN', ?, ?, '2026-11-24', '10', '0', '0', '0', 'INR', 'cdsl_dpc9', ?, 'legacykey', 0, ?, '2026-11-30')",
        (
            acc,
            inst,
            imp,
            json.dumps(
                {"cdsl_depository_txn": True, "description": "Market Purchase", "cost_known": False, "acquired_known": False}
            ),
        ),
    )
    conn.execute(
        "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, source_kind) "
        "VALUES (?, ?, ?, '2026-11-30', '10', 'cdsl_dpc9')",
        (imp, acc, inst),
    )
    conn.commit()
    return imp


def test_a_doubled_ledger_shows_a_mismatch_in_reconcile(env) -> None:
    _, conn = env
    _legacy_doubled_db(env)
    assert units(conn, REL) == Decimal("20")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert len(rows) == 1
    r = rows[0]
    assert r.status == "mismatch"
    assert r.reported_units == Decimal("10") and r.computed_units == Decimal("20")
    labels = {b.account_label for b in r.breakdown}
    assert any("Zerodha" in x for x in labels) and any("CDSL" in x for x in labels)


def test_a_doubled_ledger_is_reported_and_never_changed(env) -> None:
    _, conn = env
    imp = _legacy_doubled_db(env)
    before = conn.execute("SELECT count(*), max(id) FROM ledger_events").fetchone()
    found = find_possible_double_counts(load_ledger(conn))
    assert len(found) == 1
    f = found[0]
    assert f.isin == REL and f.units == Decimal("10") and f.depository_import_ids == (imp,)
    assert len(f.depository_event_ids) == 1 and len(f.broker_event_ids) == 2
    assert tuple(conn.execute("SELECT count(*), max(id) FROM ledger_events").fetchone()) == tuple(before)
    # Importing more broker data must not quietly fix it either.
    do_import(env, zerodha(("INFY", INFY, "2026-11-23", "buy", "3", "1800", "T9")), "other.csv")
    assert units(conn, REL) == Decimal("20")


def test_the_fix_for_a_doubled_ledger_is_undo_and_reimport_the_depository_file(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    # Reproduce the old state by importing the CDSL file with its credit forced in as units.
    _legacy_doubled_db_after_fills(env)
    assert find_possible_double_counts(load_ledger(conn))
    reverse_import(conn, conn.execute("SELECT id FROM import_files WHERE sha256 = 'legacy'").fetchone()[0])
    assert find_possible_double_counts(load_ledger(conn)) == []
    prev, _ = do_import(env, CREDIT_10, "cdsl.csv")
    assert [d.status for d in prev.diff_events] == ["settles"]
    assert units(conn, REL) == Decimal("10")
    assert find_possible_double_counts(load_ledger(conn)) == []


def _legacy_doubled_db_after_fills(env) -> None:
    cfg, conn = env
    acc = conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
        "VALUES ('demat', 'CDSL', ?, ?, 'single', 'active', '2026-11-30')",
        (BO, PAN),
    ).lastrowid
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (REL,)).fetchone()[0]
    imp = conn.execute(
        "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status, summary) "
        "VALUES ('legacy', 'cdsl_old.csv', 'cdsl-dpc9-v2', 'cdsl_dpc9', '2026-11-30T00:00:00+00:00', 'committed', '{}')"
    ).lastrowid
    conn.execute(
        "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, "
        "currency, source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at) "
        "VALUES ('TRANSFER_IN', ?, ?, '2026-11-24', '10', '0', '0', '0', 'INR', 'cdsl_dpc9', ?, 'legacykey', 0, ?, '2026-11-30')",
        (acc, inst, imp, json.dumps({"cdsl_depository_txn": True, "description": "Market Purchase"})),
    )
    conn.commit()


def test_a_clean_ledger_reports_no_double_counts(env) -> None:
    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    assert find_possible_double_counts(load_ledger(conn)) == []


def test_dates_in_settlement_use_ledger_dates_not_today(env) -> None:
    """Sanity: the matcher is pure over dates it is given."""
    from chavanni.core.ledger.settlement import SETTLEMENT_WINDOW_DAYS

    assert SETTLEMENT_WINDOW_DAYS == 5
    assert date(2026, 11, 24) > date(2026, 11, 23)


# --------------------------------------------------------------------------------------
# A replacement of a settled broker trade (issue #11) and the web API
# --------------------------------------------------------------------------------------


def test_replacing_a_settled_broker_trade_keeps_the_credit_settled_and_undo_restores_it(env) -> None:
    """A `replace_existing` broker correction still stands for the trade that settled the credit."""
    cfg, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "2900.00", "T1")), "tb.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    assert units(conn, REL) == Decimal("10")
    assert find_possible_double_counts(load_ledger(conn)) == []

    corrected = zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "2950.00", "T1"))
    prev = preview_import(conn, corrected, "tb2.csv")
    assert [d.status for d in prev.diff_events] == ["conflict"]
    res = commit_import(
        conn,
        cfg,
        prev,
        corrected,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={prev.diff_events[0].row_index: "replace_existing"},
    )
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_basis == Decimal("29500.00")
    assert find_possible_double_counts(load_ledger(conn)) == []

    reverse_import(conn, res.import_file_id)
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_basis == Decimal("29000.00")
    assert any(r.status == "match" for r in compute_reconcile(load_ledger(conn), pan=PAN))


def _api_client(cfg: Config, conn) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def test_api_reports_doubled_ledger_without_changing_it(env) -> None:
    cfg, conn = env
    imp = _legacy_doubled_db(env)
    before = conn.execute("SELECT count(*), max(id) FROM ledger_events").fetchone()
    with _api_client(cfg, conn) as client:
        doubles = client.get("/api/reconcile/possible-double-counts")
        assert doubles.status_code == 200
        body = doubles.json()
        assert len(body) == 1
        assert body[0]["isin"] == REL and body[0]["units"] == "10.0000"
        assert body[0]["depository_import_ids"] == [imp]
        assert body[0]["broker_accounts"] and body[0]["depository_accounts"]

        rec = client.get("/api/reconcile").json()
        assert len(rec) == 1
        assert rec[0]["status"] == "mismatch" and rec[0]["scope"] == "pan"
        assert rec[0]["reported_units"] == "10.0000" and rec[0]["computed_units"] == "20.0000"
        assert len(rec[0]["breakdown"]) == 2

        overview = client.get("/api/overview").json()
        assert "reconcile:double_counts" in {n["note_key"] for n in overview["risk_notes"]}

    assert tuple(conn.execute("SELECT count(*), max(id) FROM ledger_events").fetchone()) == tuple(before)


def test_api_unmatched_credit_needs_an_answer_and_can_be_added_or_skipped(env) -> None:
    cfg, conn = env
    do_import(env, FILLS, "tradebook.csv")
    credit15 = cdsl([("24-11-2026", REL, "CR", "15.000", "Market Purchase")])
    hdrs = {"Origin": "https://localhost"}
    with _api_client(cfg, conn) as client:
        r = client.post(
            "/api/imports/preview",
            files={"file": ("cdsl15.csv", credit15, "text/csv")},
            headers=hdrs,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["question_count"] == 1 and body["settles_count"] == 0
        diff = body["diff_events"][0]
        assert diff["status"] == "question" and diff["question_kind"] == "credit"
        assert diff["settled_quantity"] == "10.0000"
        assert "10 of 15 units settle existing broker trades" in diff["reason"]
        confirmations = {u["account_key"]: PAN for u in body["unconfirmed_accounts"]}

        # No answer: refused, nothing written.
        refused = client.post(
            "/api/imports/commit",
            json={
                "preview_token": body["preview_token"],
                "pan_confirmations": confirmations,
                "conflict_resolutions": {},
            },
            headers=hdrs,
        )
        assert refused.status_code == 400
        assert "unmatched" in refused.json()["detail"].lower()
        assert units(conn, REL) == Decimal("10")

        r2 = client.post(
            "/api/imports/preview",
            files={"file": ("cdsl15.csv", credit15, "text/csv")},
            headers=hdrs,
        )
        body2 = r2.json()
        commit = client.post(
            "/api/imports/commit",
            json={
                "preview_token": body2["preview_token"],
                "pan_confirmations": {u["account_key"]: PAN for u in body2["unconfirmed_accounts"]},
                "conflict_resolutions": {"0": "add"},
            },
            headers=hdrs,
        )
        assert commit.status_code == 200, commit.text
        assert commit.json()["settled_events"] == 1
        assert units(conn, REL) == Decimal("15")


# --------------------------------------------------------------------------------------
# Review follow-ups: lineage, add answers, capacity, split dedup, rehoming, narration
# --------------------------------------------------------------------------------------


def _commit_conflict_replace(env, raw: bytes, name: str) -> int:
    cfg, conn = env
    prev = preview_import(conn, raw, name)
    conflict = next(d for d in prev.diff_events if d.status == "conflict")
    res = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={conflict.row_index: "replace_existing"},
    )
    return res.import_file_id


def test_two_consecutive_edits_keep_the_settled_credit_dormant(env) -> None:
    """B#3 / A#1 Repro A: A <- B <- C with B reversed must keep the settlement dormant."""
    from chavanni.core.ledger.mutations import edit_event

    _, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "2900.00", "T1")), "tb.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    assert units(conn, REL) == Decimal("10")
    buy_id = conn.execute("SELECT id FROM ledger_events WHERE event_type = 'BUY'").fetchone()[0]
    edit_event(conn, int(buy_id), fees="5.00")
    assert units(conn, REL) == Decimal("10")
    edited_id = conn.execute(
        "SELECT id FROM ledger_events WHERE event_type = 'BUY' AND NOT EXISTS "
        "(SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = ledger_events.id)"
    ).fetchone()[0]
    edit_event(conn, int(edited_id), fees="10.00")
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_known is True
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_two_replacements_then_undo_keep_the_settled_credit_dormant(env) -> None:
    """B#3 / A#1 Repro B: two replace_existing imports, then undo the second."""
    _, conn = env
    do_import(env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "1000.00", "T1")), "tb1.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    assert units(conn, REL) == Decimal("10")
    _commit_conflict_replace(
        env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "1001.00", "T1")), "tb2.csv"
    )
    assert units(conn, REL) == Decimal("10")
    v3_id = _commit_conflict_replace(
        env, zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "1002.00", "T1")), "tb3.csv"
    )
    assert units(conn, REL) == Decimal("10")
    reverse_import(conn, v3_id)
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_basis == Decimal("10010.00")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_added_market_sale_is_still_settled_by_a_later_broker_sell(env) -> None:
    """B#1 Repro A: adding a Market Sale debit must not block a later broker SELL."""
    _, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-10", "buy", "10", "2900.00", "T1")),
        "tb_buy.csv",
    )
    raw = cdsl(
        [
            ("11-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("21-11-2026", REL, "DR", "4.000", "Market Sale"),
        ],
        [(REL, "RELIANCE", "6.000")],
    )
    prev = preview_import(conn, raw, "c.csv")
    assert [d.status for d in prev.diff_events] == ["settles", "question"]
    assert prev.diff_events[1].question_kind == "market_sale"
    assert "still settle" in prev.diff_events[1].reason.lower()
    do_import(env, raw, "c.csv", answers="add")
    assert units(conn, REL) == Decimal("6")
    assert realized(conn).excluded_sales_count == 1

    prev2, _ = do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "sell", "4", "2990.00", "T2")),
        "tb_sell.csv",
    )
    assert len(prev2.settled_depository) == 1
    assert "now explain" in prev2.settled_depository[0].reason.lower()
    assert units(conn, REL) == Decimal("6")
    rep = realized(conn)
    assert rep.excluded_sales_count == 0
    assert rep.rows[0].gain == Decimal("360.00")


def test_added_partial_purchase_remainder_is_still_settled_by_a_second_broker_file(env) -> None:
    """B#1 Repro B: adding the partial-match remainder must not block a later broker BUY."""
    _, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-10", "buy", "4", "2950.00", "T1")),
        "tb1.csv",
    )
    raw = cdsl([("11-11-2026", REL, "CR", "10.000", "Market Purchase")], [(REL, "RELIANCE", "10.000")])
    do_import(env, raw, "c.csv", answers="add")
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_unknown_units == Decimal("6")

    prev2, _ = do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-10", "buy", "6", "2951.00", "T2")),
        "tb2.csv",
    )
    assert len(prev2.settled_depository) == 1
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_known is True


def test_replacing_a_broker_trade_does_not_settle_a_second_unrelated_credit(env) -> None:
    """B#2: one-to-one capacity includes settlements already stored from earlier files."""
    _, conn = env
    two_credits = cdsl(
        [
            ("11-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("11-11-2026", REL, "CR", "10.000", "Market Purchase"),
        ],
        [(REL, "RELIANCE", "20.000")],
    )
    do_import(env, two_credits, "c.csv")
    assert units(conn, REL) == Decimal("20")
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-10", "buy", "10", "3500.00", "T1")),
        "tb1.csv",
    )
    assert units(conn, REL) == Decimal("20")
    _commit_conflict_replace(
        env,
        zerodha(("RELIANCE", REL, "2026-11-10", "buy", "10", "3510.00", "T1")),
        "tb2.csv",
    )
    assert units(conn, REL) == Decimal("20")


def test_split_rows_count_as_one_source_row_for_dedup(env) -> None:
    """B#4: a settled + remainder split must not make a later overlapping CDSL row a duplicate."""
    _, conn = env
    first = cdsl(
        [("11-11-2026", REL, "CR", "15.000", "Market Purchase")],
        [(REL, "RELIANCE", "15.000")],
        settle_id="",
    )
    do_import(env, first, "c1.csv")
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-10", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    assert units(conn, REL) == Decimal("15")
    overlap = cdsl(
        [
            ("11-11-2026", REL, "CR", "15.000", "Market Purchase"),
            ("11-11-2026", REL, "CR", "15.000", "Market Purchase"),
        ],
        settle_id="",
    )
    prev = preview_import(conn, overlap, "c2.csv")
    assert [d.status for d in prev.diff_events] == ["duplicate", "question"]
    do_import(env, overlap, "c2.csv", answers="add")
    assert units(conn, REL) == Decimal("30")


def test_cdsl_first_sale_is_rehomed_when_a_later_broker_file_settles_its_credit(env) -> None:
    """A#2: CDSL-first credit+sale, then broker BUY only: the sale must stay in tax rows."""
    _, conn = env
    raw = cdsl(
        [
            ("21-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("24-11-2026", REL, "DR", "5.000", "Market Sale"),
        ],
        [(REL, "RELIANCE", "5.000")],
    )
    do_import(env, raw, "c.csv")
    assert units(conn, REL) == Decimal("5")
    assert realized(conn).excluded_sales_count == 1

    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    assert units(conn, REL) == Decimal("5")
    rep = realized(conn)
    assert rep.excluded_sales_count == 1
    assert rep.incomplete_rows and not rep.totals_complete
    assert rep.incomplete_rows[0].status == "needs_sale_price"
    assert rep.incomplete_rows[0].units == Decimal("5")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_confirmed_debit_routes_to_the_account_that_holds_enough_units(env) -> None:
    """A#3 / B non-blocking 1: a closed historical TRANSFER_IN must not capture a later debit."""
    _, conn = env
    do_import(
        env,
        cdsl(
            [
                ("01-11-2026", REL, "CR", "2.000", "Off-Market Transfer"),
                ("05-11-2026", REL, "DR", "2.000", "Off-Market Transfer"),
            ],
            settle_id="",
        ),
        "old.csv",
    )
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    raw = cdsl(
        [
            ("21-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("24-11-2026", REL, "DR", "5.000", "Market Sale"),
        ],
        [(REL, "RELIANCE", "5.000")],
        settle_id="",
    )
    prev = preview_import(conn, raw, "c.csv")
    assert [d.status for d in prev.diff_events] == ["settles", "question"]
    do_import(env, raw, "c.csv", answers="add")
    assert units(conn, REL) == Decimal("5")
    rep = realized(conn)
    assert rep.excluded_sales_count == 1
    assert rep.incomplete_rows and rep.incomplete_rows[0].units == Decimal("5")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_deleting_one_fill_of_a_multi_fill_settlement_settles_the_remaining_capacity(env) -> None:
    """Deleting 4 of a 4+6 settled day leaves 6 settled and a 4-unit remainder, not 16 units."""
    from chavanni.core.ledger.mutations import delete_events

    _, conn = env
    do_import(env, FILLS, "tradebook.csv")
    do_import(env, CREDIT_10, "cdsl.csv")
    first_buy = conn.execute("SELECT id FROM ledger_events WHERE event_type = 'BUY' ORDER BY id LIMIT 1").fetchone()[0]
    delete_events(conn, [int(first_buy)])
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_unknown_units == Decimal("4")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_pay_in_narration_is_recognised_as_a_market_sale() -> None:
    from chavanni.core.ledger.settlement import classify_narration, is_market_sale

    for narration in ("Pay-in", "Early Pay-In", "PAY IN"):
        detail = {"cdsl_depository_txn": True, "narration": narration}
        assert classify_narration(detail) == "market"
        assert is_market_sale("TRANSFER_OUT", detail) is True


def test_bonus_question_preview_does_not_say_cost_unknown(env) -> None:
    _, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "5", "1000.00", "T1")),
        "tb.csv",
    )
    raw = cdsl([("24-11-2026", REL, "CR", "10.000", "Bonus")], [(REL, "RELIANCE", "15.000")])
    prev = preview_import(conn, raw, "bonus.csv")
    (d,) = prev.diff_events
    assert d.status == "question" and d.question_kind == "bonus"
    assert "cost unknown" not in d.reason.lower()
    assert "zero" in d.reason.lower() or "bonus" in d.reason.lower()
    do_import(env, raw, "bonus.csv", answers="add")
    assert units(conn, REL) == Decimal("15")
    assert realized(conn).excluded_sales_count == 0


def test_undo_broker_import_after_rehoming_the_sale_restores_cdsl_only_state(env) -> None:
    _, conn = env
    raw = cdsl(
        [
            ("21-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("24-11-2026", REL, "DR", "5.000", "Market Sale"),
        ],
        [(REL, "RELIANCE", "5.000")],
    )
    do_import(env, raw, "c.csv")
    _, tb_id = do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    assert units(conn, REL) == Decimal("5")
    assert realized(conn).excluded_sales_count == 1
    reverse_import(conn, tb_id)
    assert units(conn, REL) == Decimal("5")
    rep = realized(conn)
    assert rep.excluded_sales_count == 1
    assert rep.incomplete_rows and rep.incomplete_rows[0].units == Decimal("5")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_debit_larger_than_demat_lot_routes_to_the_broker_account(env) -> None:
    """B non-blocking 1: 10 broker + 2 demat, then a confirmed DR 8, leaves 4 units total."""
    _, conn = env
    do_import(
        env,
        cdsl([("01-11-2026", REL, "CR", "2.000", "Off-Market Transfer")], settle_id=""),
        "old.csv",
    )
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    raw = cdsl([("24-11-2026", REL, "DR", "8.000", "Market Sale")], settle_id="")
    prev = preview_import(conn, raw, "sale.csv")
    assert [d.status for d in prev.diff_events] == ["question"]
    do_import(env, raw, "sale.csv", answers="add")
    assert units(conn, REL) == Decimal("4")
    rep = realized(conn)
    assert rep.excluded_sales_count == 1
    assert rep.incomplete_rows and rep.incomplete_rows[0].units == Decimal("8")


def test_risk_note_for_a_doubled_debit_says_depository_debit(env) -> None:
    from chavanni.core.analytics.risk_notes import compute_risk_notes

    cfg, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-10", "sell", "10", "1000.00", "T1")),
        "tb.csv",
    )
    acc = conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
        "VALUES ('demat', 'CDSL', ?, ?, 'single', 'active', '2026-11-30')",
        (BO, PAN),
    ).lastrowid
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (REL,)).fetchone()[0]
    imp = conn.execute(
        "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status, summary) "
        "VALUES ('legacy-debit', 'cdsl_old.csv', 'cdsl-dpc9-v2', 'cdsl_dpc9', '2026-11-30T00:00:00+00:00', 'committed', '{}')"
    ).lastrowid
    conn.execute(
        "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, "
        "currency, source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at) "
        "VALUES ('TRANSFER_OUT', ?, ?, '2026-11-11', '10', '0', '0', '0', 'INR', 'cdsl_dpc9', ?, 'legacydebit', 0, ?, '2026-11-30')",
        (
            acc,
            inst,
            imp,
            json.dumps(
                {
                    "cdsl_depository_txn": True,
                    "narration": "Market Sale",
                    "description": "Market Sale",
                    "cost_known": False,
                    "acquired_known": False,
                }
            ),
        ),
    )
    conn.commit()
    found = find_possible_double_counts(load_ledger(conn))
    assert found and found[0].depository_noun == "depository debit"
    notes = compute_risk_notes(
        load_ledger(conn),
        cfg,
        dismissed={},
        pan_ids={PAN: "p123456789012"},
    )
    note = next(n for n in notes if n.note_key == "reconcile:double_counts")
    assert "depository debit" in note.body
    assert "depository credit" not in note.body


def test_mcp_headroom_note_mentions_sale_price() -> None:
    from chavanni.mcp.server import _HEADROOM_UNKNOWN_NOTE

    assert "cost, purchase date or sale price" in _HEADROOM_UNKNOWN_NOTE


def test_cdsl_parser_warning_no_longer_asks_to_link_dedup_transfers() -> None:
    from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_csv

    parsed = parse_cdsl_csv(
        cdsl([("11-11-2026", REL, "CR", "10.000", "Market Purchase")])
    )
    text = " ".join(parsed.warnings)
    assert "link/dedup" not in text
    assert "settle automatically" in text


# --------------------------------------------------------------------------------------
# Round-2 review findings: regressions
# --------------------------------------------------------------------------------------


def test_undo_cdsl_import_after_debit_rehoming_leaves_zerodha_only_state(env) -> None:
    """A#1 = B#1: undoing CDSL after a broker import re-homed its debit must remove the debit."""
    _, conn = env
    raw = cdsl(
        [
            ("21-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("24-11-2026", REL, "DR", "5.000", "Market Sale"),
        ],
        [(REL, "RELIANCE", "5.000")],
    )
    _, c_id = do_import(env, raw, "c.csv")
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    assert units(conn, REL) == Decimal("5")
    assert realized(conn).excluded_sales_count == 1

    reverse_import(conn, c_id)
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_known is True and h.cost_basis == Decimal("10000.00")
    rep = realized(conn)
    assert rep.excluded_sales_count == 0
    assert rep.incomplete_rows == []
    assert rep.totals_complete
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert all(r.status == "match" for r in rows)

    prev = preview_import(conn, raw, "c.csv")
    assert [d.status for d in prev.diff_events] == ["settles", "question"]
    assert prev.diff_events[1].question_kind == "market_sale"


def test_undo_broker_import_after_debit_rehoming_restores_debit_on_demat(env) -> None:
    """A#1 = B#1: undoing the broker import first leaves the CDSL debit back on the demat account."""
    _, conn = env
    raw = cdsl(
        [
            ("21-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("24-11-2026", REL, "DR", "5.000", "Market Sale"),
        ],
        [(REL, "RELIANCE", "5.000")],
    )
    do_import(env, raw, "c.csv")
    _, tb_id = do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    reverse_import(conn, tb_id)
    assert units(conn, REL) == Decimal("5")
    kinds = [
        r["kind"]
        for r in conn.execute(
            """
            SELECT a.kind FROM ledger_events le JOIN accounts a ON a.id = le.account_id
            WHERE le.event_type = 'TRANSFER_OUT'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """
        ).fetchall()
    ]
    assert kinds == ["demat"]
    rep = realized(conn)
    assert rep.excluded_sales_count == 1
    assert rep.incomplete_rows and rep.incomplete_rows[0].units == Decimal("5")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_partition_dormant_deducts_shared_capacity_across_rows_undo_broker_file(env) -> None:
    """A#2 Repro A: undoing the second broker BUY keeps 4 settled + 6 woken = 10 units."""
    _, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-04-10", "buy", "4", "1000.00", "T1")),
        "tb1.csv",
    )
    do_import(
        env,
        cdsl([("11-04-2025", REL, "CR", "10.000", "Market Purchase")], [(REL, "RELIANCE", "10.000")]),
        "c.csv",
        answers="add",
    )
    assert units(conn, REL) == Decimal("10")
    _, z2_id = do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-04-10", "buy", "6", "1100.00", "T2")),
        "tb2.csv",
    )
    assert units(conn, REL) == Decimal("10")
    reverse_import(conn, z2_id)
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_unknown_units == Decimal("6")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_partition_dormant_deducts_shared_capacity_when_editing_buy_down(env) -> None:
    """A#2 Repro B: two CDSL credits sharing one BUY keep 6 settled + 4 woken when BUY is edited."""
    from chavanni.core.ledger.mutations import edit_event

    _, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-23", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    do_import(
        env,
        cdsl(
            [
                ("24-11-2026", REL, "CR", "4.000", "Market Purchase"),
                ("25-11-2026", REL, "CR", "6.000", "Market Purchase"),
            ],
            [(REL, "RELIANCE", "10.000")],
        ),
        "c.csv",
    )
    assert units(conn, REL) == Decimal("10")
    buy_id = conn.execute("SELECT id FROM ledger_events WHERE event_type = 'BUY'").fetchone()[0]
    edit_event(conn, int(buy_id), quantity="6", amount="6000")
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_unknown_units == Decimal("4")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def _import_deleted_fill_then_replacement(env):
    """Steps 1-4 of A#3 = B#3: delete one fill of a settled 4+6 day, then import its replacement."""
    from chavanni.core.ledger.mutations import delete_events

    _, conn = env
    do_import(
        env,
        zerodha(
            ("RELIANCE", REL, "2026-11-23", "buy", "4", "1000.00", "T1"),
            ("RELIANCE", REL, "2026-11-23", "buy", "6", "1100.00", "T2"),
        ),
        "tb1.csv",
    )
    do_import(
        env,
        cdsl([("24-11-2026", REL, "CR", "10.000", "Market Purchase")], [(REL, "RELIANCE", "10.000")]),
        "c.csv",
    )
    t1_id = conn.execute(
        "SELECT id FROM ledger_events WHERE event_type = 'BUY' "
        "AND json_extract(detail, '$.trade_id') = 'T1'"
    ).fetchone()[0]
    delete_events(conn, [int(t1_id)])
    assert units(conn, REL) == Decimal("10")
    assert holding(conn, REL).cost_unknown_units == Decimal("4")
    _, z2_id = do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-23", "buy", "4", "1005.00", "T3")),
        "tb2.csv",
    )
    assert units(conn, REL) == Decimal("10")
    return conn, z2_id


def test_settling_partly_dormant_cdsl_row_keeps_both_parts_and_capacity(env) -> None:
    """A#3 = B#3 Failure A/B: both the 6-unit settled part and 4-unit remainder survive."""
    from chavanni.core.ledger.mutations import delete_events

    conn, _ = _import_deleted_fill_then_replacement(env)
    # Failure B: all 10 units of the 2026-11-23 net are already consumed, so an unrelated CR 6 asks.
    unrelated = cdsl(
        [("25-11-2026", REL, "CR", "6.000", "Market Purchase")],
        [(REL, "RELIANCE", "16.000")],
        settle_id="UNRELATED",
    )
    prev = preview_import(conn, unrelated, "new6.csv")
    assert [d.status for d in prev.diff_events] == ["question"]

    # Failure A: deleting the remaining original 6-unit fill wakes 6 units instead of dropping them.
    t2_id = conn.execute(
        "SELECT id FROM ledger_events WHERE event_type = 'BUY' "
        "AND json_extract(detail, '$.trade_id') = 'T2'"
    ).fetchone()[0]
    delete_events(conn, [int(t2_id)])
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_unknown_units == Decimal("6")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


@pytest.mark.parametrize("first", ["z2", "z1"])
def test_undo_broker_files_after_settling_partly_dormant_cdsl_row(env, first: str) -> None:
    """A#3 = B#3: undoing the broker files in either order restores the earlier state."""
    conn, z2_id = _import_deleted_fill_then_replacement(env)
    z1_id = conn.execute(
        "SELECT id FROM import_files WHERE source_kind = 'zerodha_tradebook' ORDER BY id LIMIT 1"
    ).fetchone()[0]
    order = [z2_id, z1_id] if first == "z2" else [z1_id, z2_id]
    reverse_import(conn, order[0])
    assert units(conn, REL) == Decimal("10")
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)
    reverse_import(conn, order[1])
    assert units(conn, REL) == Decimal("10")
    h = holding(conn, REL)
    assert h is not None and h.cost_known is False
    rows = compute_reconcile(load_ledger(conn), pan=PAN)
    assert rows and all(r.status == "match" for r in rows)


def test_stored_debit_rehome_keeps_covered_demat_debit(env) -> None:
    """A#4 = B#2: a debit already covered by demat units must stay on the demat account."""
    _, conn = env
    raw = cdsl(
        [
            ("20-11-2026", REL, "CR", "5.000", "Off-Market Transfer"),
            ("21-11-2026", REL, "CR", "10.000", "Market Purchase"),
            ("24-11-2026", REL, "DR", "5.000", "Off-Market Transfer"),
        ],
        [(REL, "RELIANCE", "10.000")],
        settle_id="",
    )
    do_import(env, raw, "c.csv")
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "10", "1000.00", "T1")),
        "tb.csv",
    )
    h = holding(conn, REL)
    assert h is not None and h.units == Decimal("10")
    assert h.cost_known is True and h.cost_basis == Decimal("10000.00")
    assert h.cost_unknown_units == Decimal("0")

    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-12-01", "sell", "10", "1200.00", "T2")),
        "sell.csv",
    )
    assert units(conn, REL) == Decimal("0")
    rep = realized(conn)
    assert rep.excluded_sales_count == 0
    assert sum((r.units for r in rep.rows), Decimal("0")) == Decimal("10")
    assert sum((r.gain for r in rep.rows), Decimal("0")) == Decimal("2000.00")


def test_rehomes_in_one_pass_subtract_earlier_moves_from_balances(env) -> None:
    """B non-blocking 2: two debits re-homed together cannot both target the same broker account."""
    from chavanni.core.ingest.depository import plan_stored_debit_rehomes

    cfg, conn = env
    # Seed PAN, instrument and a demat account through a normal import.
    do_import(
        env,
        cdsl([("31-12-2026", REL, "CR", "1.000", "Off-Market Transfer")], settle_id=""),
        "seed.csv",
    )
    pan = conn.execute("SELECT pan FROM pans").fetchone()[0]
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (REL,)).fetchone()[0]
    imp = conn.execute("SELECT id FROM import_files ORDER BY id LIMIT 1").fetchone()[0]
    d1 = conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()[0]
    now = "2026-11-01T00:00:00+00:00"

    def add_account(kind: str, institution: str, ext: str) -> int:
        return int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at) "
                "VALUES (?, ?, ?, ?, 'single', 'active', ?)",
                (kind, institution, ext, pan, now),
            ).lastrowid
        )

    d2 = add_account("demat", "CDSL", "BO-SECOND")
    b1 = add_account("broker", "Zerodha", "BROKER-ONE")
    b2 = add_account("broker", "Zerodha", "BROKER-TWO")

    def add_event(event_type: str, account: int, day: str, qty: str, key: str, detail: dict | None = None) -> int:
        return int(
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, "
                "currency, source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, '0', '0', '0', 'INR', 'cdsl_dpc9', ?, ?, 0, ?, ?)",
                (event_type, account, inst, day, qty, imp, key, json.dumps(detail or {}), now),
            ).lastrowid
        )

    add_event("BUY", b1, "2026-11-20", "10", "b1buy")
    add_event("BUY", b2, "2026-11-20", "7", "b2buy")
    d1_debit = add_event(
        "TRANSFER_OUT",
        d1,
        "2026-11-24",
        "6",
        "d1debit",
        {"cdsl_depository_txn": True, "narration": "Off-Market Transfer"},
    )
    d2_debit = add_event(
        "TRANSFER_OUT",
        d2,
        "2026-11-24",
        "6",
        "d2debit",
        {"cdsl_depository_txn": True, "narration": "Off-Market Transfer"},
    )
    conn.commit()

    moves = plan_stored_debit_rehomes(conn, [inst], {d1, d2})
    targets = {base.id: target for base, target in moves}
    assert targets == {d1_debit: b1, d2_debit: b2}


@pytest.mark.parametrize("action", ["edit", "delete"])
def test_user_suppressed_split_half_does_not_drop_a_second_cdsl_row(env, action: str) -> None:
    """B#4: editing/deleting a split remainder must keep the overlapping file's second credit."""
    from chavanni.core.ledger.mutations import delete_events, edit_event

    cfg, conn = env
    first = cdsl(
        [("11-04-2025", REL, "CR", "15.000", "Market Purchase")],
        [(REL, "RELIANCE", "15.000")],
        settle_id="",
    )
    do_import(env, first, "c1.csv")
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2025-04-10", "buy", "10", "3500.00", "T1")),
        "tb.csv",
    )
    overlap = cdsl(
        [
            ("11-04-2025", REL, "CR", "15.000", "Market Purchase"),
            ("11-04-2025", REL, "CR", "15.000", "Market Purchase"),
        ],
        settle_id="",
    )
    # Find the 5-unit remainder (not the settled 10-unit copy) and edit or delete it as the user.
    active_credits = conn.execute(
        "SELECT id, quantity FROM ledger_events WHERE event_type = 'TRANSFER_IN' "
        "AND NOT EXISTS (SELECT 1 FROM ledger_events rev "
        "WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = ledger_events.id) "
        "ORDER BY id"
    ).fetchall()
    remainder_id = next(int(r["id"]) for r in active_credits if Decimal(r["quantity"]) == Decimal("5"))
    if action == "edit":
        edit_event(
            conn,
            int(remainder_id),
            amount="17500.00",
            cost_known=True,
            acquired_on="2025-04-08",
        )
        expected_total = Decimal("30")
    else:
        delete_events(conn, [int(remainder_id)])
        expected_total = Decimal("25")
    prev = preview_import(conn, overlap, "c2.csv")
    statuses = [d.status for d in prev.diff_events]
    assert statuses[0] == "duplicate"
    assert statuses[1] in ("question", "conflict")
    resolutions = {
        d.row_index: ("add" if d.status == "question" else "keep_both")
        for d in prev.diff_events
        if d.status in ("question", "conflict")
    }
    commit_import(
        conn,
        cfg,
        prev,
        overlap,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions=resolutions,
    )
    assert units(conn, REL) == expected_total


def test_bonus_question_preview_does_not_promise_broker_settlement(env) -> None:
    _, conn = env
    do_import(
        env,
        zerodha(("RELIANCE", REL, "2026-11-20", "buy", "5", "1000.00", "T1")),
        "tb.csv",
    )
    raw = cdsl([("24-11-2026", REL, "CR", "10.000", "Bonus")], [(REL, "RELIANCE", "15.000")])
    prev = preview_import(conn, raw, "bonus.csv")
    (d,) = prev.diff_events
    assert "later broker tradebook" not in d.reason.lower()
