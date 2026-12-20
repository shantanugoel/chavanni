"""Undoing an import restores the events that import replaced or superseded (issue #11).

All PANs, names, account numbers and statements here are made up.
"""

from __future__ import annotations

import itertools
import random
import sqlite3
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import FileType
from casparser.types import (
    DematAccount,
    DematOwner,
    Equity,
    InvestorInfo,
    NSDLCASData,
    StatementPeriod,
)
from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import ImportPreview, ImportResult, IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_reconcile, load_ledger, replay_lots
from chavanni.core.ledger.mutations import delete_events, edit_event
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
HEADER = b"symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"

# File A: legacy Zerodha export without trade ids.
CSV_A = (
    HEADER
    + b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,10,1600.00,\n"
    + b"INFY,INE009A01021,2026-04-12,NSE,EQ,buy,5,1800.00,\n"
)
# File B: corrected export whose HDFCBANK row conflicts with A's HDFCBANK row.
CSV_B = HEADER + b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,10,1650.00,T-FIX-1\n"

HDFC = "INE040A01034"
INFY = "INE009A01021"
RELIANCE = "INE002A01018"


def _setup(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _import(
    conn: sqlite3.Connection,
    cfg: Config,
    raw: bytes,
    name: str,
    *,
    resolution: str | None = None,
    account_overrides: dict[str, int] | None = None,
    force_reparse: bool = False,
    source_kind: str | None = None,
) -> tuple[ImportPreview, ImportResult]:
    prev = preview_import(
        conn, raw, name, force_reparse=force_reparse, source_kind=source_kind,
        account_overrides=account_overrides,
    )
    resolutions = (
        {d.row_index: resolution for d in prev.diff_events if d.status == "conflict"}
        if resolution
        else None
    )
    res = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions=resolutions,
        account_overrides=account_overrides,
        force_reparse=force_reparse,
    )
    return prev, res


def _state(conn: sqlite3.Connection) -> dict[str, object]:
    """Lots, cost, snapshots and reconcile rows, without row ids that legitimately change."""
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    lots = sorted(
        (
            ledger.instruments[lot.instrument_id].isin,
            lot.account_id,
            lot.acq_date,
            lot.event_type,
            lot.original_units,
            lot.remaining_units,
            lot.unit_cost,
            lot.remaining_cost,
            lot.remaining_fees,
        )
        for lot in rep.open_lots
    )
    snaps = sorted(
        (s.import_file_id, s.account_id, s.instrument_id, s.as_of, s.reported_units, s.reported_value)
        for s in ledger.snapshots
    )
    recon = sorted(
        (r.account_id, r.isin, r.as_of, r.reported_units, r.computed_units, r.status)
        for r in compute_reconcile(ledger)
    )
    return {"lots": lots, "snapshots": snaps, "reconcile": recon}


def _units(conn: sqlite3.Connection, isin: str) -> Decimal:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return sum(
        (lot.remaining_units for lot in rep.open_lots if ledger.instruments[lot.instrument_id].isin == isin),
        Decimal("0"),
    )


def _cost(conn: sqlite3.Connection, isin: str) -> Decimal:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return sum(
        (lot.remaining_cost for lot in rep.open_lots if ledger.instruments[lot.instrument_id].isin == isin),
        Decimal("0"),
    )


def _active_event_id(conn: sqlite3.Connection, isin: str, import_file_id: int | None = None) -> int:
    sql = """
        SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
        WHERE i.isin = ? AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (SELECT 1 FROM ledger_events r
                          WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
    """
    params: tuple[object, ...] = (isin,)
    if import_file_id is not None:
        sql += " AND le.import_file_id = ?"
        params = (isin, import_file_id)
    rows = conn.execute(sql, params).fetchall()
    assert len(rows) == 1, rows
    return int(rows[0]["id"])


def _row_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0])


# --------------------------------------------------------------------------------------
# replace_existing
# --------------------------------------------------------------------------------------


def test_undo_replace_existing_restores_state_after_a(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, res_a = _import(conn, cfg, CSV_A, "a.csv")
    assert res_a.inserted_events == 2
    after_a = _state(conn)
    assert _cost(conn, HDFC) == Decimal("16000.00")

    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    assert res_b.inserted_events == 1
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("16500.00")
    assert _state(conn) != after_a

    undo = reverse_import(conn, res_b.import_file_id)
    assert undo.reversed_events == 1
    assert undo.restored_events == 1
    assert _state(conn) == after_a
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("16000.00")

    # The brought-back row belongs to A's import again, so A's import list count is whole.
    active = conn.execute(
        """
        SELECT le.import_file_id FROM ledger_events le
        WHERE le.event_type = 'BUY' AND NOT EXISTS (
            SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
        """
    ).fetchall()
    assert [r[0] for r in active] == [res_a.import_file_id] * 2
    conn.close()


def test_undo_a_then_undo_b_does_not_bring_back_a_event(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, res_a = _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")

    undo_a = reverse_import(conn, res_a.import_file_id)
    assert undo_a.reversed_events == 1  # only INFY was still active from A
    assert undo_a.restored_events == 0
    undo_b = reverse_import(conn, res_b.import_file_id)
    assert undo_b.reversed_events == 1
    assert undo_b.restored_events == 0
    assert _units(conn, HDFC) == Decimal("0")
    assert _units(conn, INFY) == Decimal("0")
    assert _state(conn)["lots"] == []
    conn.close()


def test_undo_b_then_undo_a_removes_restored_copy(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, res_a = _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")

    assert reverse_import(conn, res_b.import_file_id).restored_events == 1
    undo_a = reverse_import(conn, res_a.import_file_id)
    assert undo_a.reversed_events == 2
    assert _state(conn)["lots"] == []
    conn.close()


def test_user_deletions_and_edits_survive_undo(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, res_a = _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")

    # In between: the user deletes A's INFY row and edits B's replacement HDFCBANK row.
    infy_id = _active_event_id(conn, INFY)
    assert delete_events(conn, [infy_id]) == 1
    hdfc_b_id = _active_event_id(conn, HDFC)
    edit_event(
        conn,
        hdfc_b_id,
        event_type="BUY",
        trade_date="2026-04-10",
        quantity="10",
        price="1655.00",
        amount="16550.00",
    )

    undo = reverse_import(conn, res_b.import_file_id)
    assert undo.restored_events == 1
    # A's replaced HDFCBANK row is back; INFY stays deleted.
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("16000.00")
    assert _units(conn, INFY) == Decimal("0")

    # The user then deletes the restored row; undoing again must not bring it back.
    restored_id = _active_event_id(conn, HDFC)
    assert delete_events(conn, [restored_id]) == 1
    again = reverse_import(conn, res_b.import_file_id)
    assert (again.reversed_events, again.restored_events) == (0, 0)
    assert _units(conn, HDFC) == Decimal("0")

    # Re-importing A treats both user deletions as deliberate.
    prev = preview_import(conn, CSV_A, "a.csv", force_reparse=True)
    assert prev.new_count == 0
    assert prev.duplicate_count == 2
    conn.close()


def test_undo_twice_is_noop_and_b_can_be_reimported(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    after_b = _state(conn)

    reverse_import(conn, res_b.import_file_id)
    after_undo = _state(conn)
    rows = _row_count(conn)
    again = reverse_import(conn, res_b.import_file_id)
    assert (again.reversed_events, again.restored_events) == (0, 0)
    assert _row_count(conn) == rows
    assert _state(conn) == after_undo

    # B can be imported again: it conflicts with the restored row and replaces it.
    prev_b2, res_b2 = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    assert not prev_b2.already_imported
    assert prev_b2.conflict_count == 1
    assert res_b2.import_file_id == res_b.import_file_id
    assert res_b2.inserted_events == 1
    assert _state(conn) == after_b

    # And undoing that second import restores A's row once more, exactly once.
    undo2 = reverse_import(conn, res_b.import_file_id)
    assert (undo2.reversed_events, undo2.restored_events) == (1, 1)
    assert _state(conn) == after_undo
    conn.close()


def test_reimporting_a_after_undo_finds_duplicates(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, res_a = _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    reverse_import(conn, res_b.import_file_id)
    after_undo = _state(conn)
    rows = _row_count(conn)

    # Plain re-upload: A is still committed.
    prev, res = _import(conn, cfg, CSV_A, "a.csv")
    assert prev.already_imported
    assert res.inserted_events == 0

    # Forced re-parse: every row matches an active event.
    prev_f, res_f = _import(conn, cfg, CSV_A, "a.csv", force_reparse=True)
    assert prev_f.new_count == 0
    assert prev_f.conflict_count == 0
    assert prev_f.duplicate_count == 2
    assert res_f.import_file_id == res_a.import_file_id
    assert res_f.inserted_events == 0
    assert _row_count(conn) == rows
    assert _state(conn) == after_undo
    conn.close()


def test_undo_does_not_duplicate_when_a_was_reimported_meanwhile(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, res_a = _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    reverse_import(conn, res_a.import_file_id)
    # A comes back while B is still active; its HDFCBANK row is kept alongside B's.
    _, res_a2 = _import(conn, cfg, CSV_A, "a.csv", resolution="keep_both")
    assert res_a2.inserted_events == 2
    assert _units(conn, HDFC) == Decimal("20")

    undo_b = reverse_import(conn, res_b.import_file_id)
    assert undo_b.restored_events == 0
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("16000.00")
    conn.close()


def test_reverse_endpoint_reports_removed_and_restored(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    sess = create_session(conn, scope="full")
    _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    conn.close()

    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    with client:
        r = client.post(
            f"/api/imports/{res_b.import_file_id}/reverse", headers={"Origin": "https://localhost"}
        )
        assert r.status_code == 200
        assert r.json() == {
            "import_file_id": res_b.import_file_id,
            "reversed_events": 1,
            "restored_events": 1,
            "decisions": [],
        }


# --------------------------------------------------------------------------------------
# Demat opening balances superseded by real transactions
# --------------------------------------------------------------------------------------


def _demat_cas(equities: list[tuple[str, str, str, str]]) -> NSDLCASData:
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "01-Mar-2026", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(
            name="Test Investor", email="test@example.com", address="Nowhere", mobile="9000000000"
        ),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Example Broking",
                type="CDSL Demat Account",
                dp_id="12081600",
                client_id="99998888",
                folios=1,
                balance=Decimal("0"),
                owners=[DematOwner(name="Test Investor", PAN=PAN)],
                equities=[
                    Equity(
                        name=name,
                        isin=isin,
                        num_shares=Decimal(qty),
                        price=Decimal(px),
                        value=Decimal(qty) * Decimal(px),
                        symbol=name.split()[0].upper(),
                        exchange="NSE",
                    )
                    for isin, name, qty, px in equities
                ],
                mutual_funds=[],
                bonds=[],
            )
        ],
    )


DEMAT_A = _demat_cas(
    [
        (HDFC, "HDFCBANK Ltd", "10", "1780"),
        (INFY, "INFY Ltd", "5", "1900"),
        (RELIANCE, "RELIANCE Ltd", "4", "2900"),
    ]
)
DEMAT_A_RAW = b"%PDF-1.4 made-up demat cas A"

ZERODHA_B = (
    HEADER
    + b"HDFCBANK,INE040A01034,2026-01-10,NSE,EQ,buy,10,1650.00,Z-1\n"
    + b"INFY,INE009A01021,2026-01-11,NSE,EQ,buy,5,1500.00,Z-2\n"
    + b"RELIANCE,INE002A01018,2026-01-12,NSE,EQ,buy,4,2500.00,Z-3\n"
)
ZERODHA_C = HEADER + b"HDFCBANK,INE040A01034,2026-02-10,NSE,EQ,buy,2,1700.00,Z-9\n"


def _import_demat_a(conn: sqlite3.Connection, cfg: Config) -> tuple[ImportResult, int]:
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=DEMAT_A):
        _, res = _import(conn, cfg, DEMAT_A_RAW, "demat_a.pdf")
    acc_id = int(
        conn.execute("SELECT id FROM accounts WHERE external_id = '1208160099998888'").fetchone()["id"]
    )
    return res, acc_id


def _import_linked_zerodha(
    conn: sqlite3.Connection, cfg: Config, raw: bytes, name: str, demat_acc_id: int
) -> ImportResult:
    probe = preview_import(conn, raw, name)
    overrides = {probe.unconfirmed_accounts[0].account_key: demat_acc_id}
    prev = preview_import(conn, raw, name, account_overrides=overrides)
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        account_overrides=overrides,
    )


def test_undo_restores_superseded_demat_opening_balance(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    res_a, demat_acc = _import_demat_a(conn, cfg)
    assert res_a.inserted_snapshots == 3
    after_a = _state(conn)
    assert len(after_a["snapshots"]) == 3

    res_b = _import_linked_zerodha(conn, cfg, ZERODHA_B, "z_b.csv", demat_acc)
    assert res_b.inserted_events == 3
    assert _cost(conn, HDFC) == Decimal("16500.00")
    assert _state(conn) != after_a

    undo = reverse_import(conn, res_b.import_file_id)
    assert undo.reversed_events == 3
    # Opening balances are facts for their date and are never rewritten: removing B is enough
    # for the replay to count A's balances again.
    assert undo.restored_events == 0
    assert _state(conn) == after_a
    assert all(r[-1] == "match" for r in _state(conn)["reconcile"])

    # Twice is a no-op, and the demat file still counts as fully imported.
    rows = _row_count(conn)
    assert reverse_import(conn, res_b.import_file_id).restored_events == 0
    assert _row_count(conn) == rows
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=DEMAT_A):
        prev = preview_import(conn, DEMAT_A_RAW, "demat_a.pdf", force_reparse=True)
    assert prev.new_count == 0 and prev.conflict_count == 0

    # B can be linked and imported again: its trades explain the balances again.
    res_b2 = _import_linked_zerodha(conn, cfg, ZERODHA_B, "z_b.csv", demat_acc)
    assert res_b2.inserted_events == 3
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("16500.00")
    conn.close()


def test_undo_demat_import_keeps_user_edits_and_deletions(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, demat_acc = _import_demat_a(conn, cfg)

    # Before B: the user corrects INFY's opening cost and deletes RELIANCE's opening lot.
    infy_open = _active_event_id(conn, INFY)
    edit_event(
        conn,
        infy_open,
        event_type="OPENING_LOT",
        trade_date="2026-03-31",
        quantity="5",
        price="1200.00",
        amount="6000.00",
    )
    assert delete_events(conn, [_active_event_id(conn, RELIANCE)]) == 1
    before_b = _state(conn)

    res_b = _import_linked_zerodha(conn, cfg, ZERODHA_B, "z_b.csv", demat_acc)
    undo = reverse_import(conn, res_b.import_file_id)
    assert undo.reversed_events == 3
    assert undo.restored_events == 0  # stored rows are never rewritten; B's rows leave
    assert _state(conn) == before_b
    assert _cost(conn, INFY) == Decimal("6000.00")
    assert _units(conn, RELIANCE) == Decimal("0")
    restored_infy = conn.execute(
        "SELECT source_kind FROM ledger_events WHERE id = ?", (_active_event_id(conn, INFY),)
    ).fetchone()
    assert restored_infy["source_kind"] == "manual_edit"
    conn.close()


def test_undo_keeps_opening_balance_when_another_import_stays(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, demat_acc = _import_demat_a(conn, cfg)
    res_b = _import_linked_zerodha(conn, cfg, ZERODHA_B, "z_b.csv", demat_acc)
    res_c = _import_linked_zerodha(conn, cfg, ZERODHA_C, "z_c.csv", demat_acc)
    assert res_c.inserted_events == 1
    assert _units(conn, HDFC) == Decimal("12")

    # C's HDFCBANK trade explains 2 units of the opening balance; the balance adds the other 8.
    reverse_import(conn, res_b.import_file_id)
    assert _units(conn, HDFC) == Decimal("10")
    assert _units(conn, INFY) == Decimal("5")
    assert _units(conn, RELIANCE) == Decimal("4")

    # Once C is undone too, the opening balance explains all 10 units itself.
    undo_c = reverse_import(conn, res_c.import_file_id)
    assert undo_c.restored_events == 0
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("17800")
    conn.close()


# --------------------------------------------------------------------------------------
# Replace chains: undoing any import must equal never having imported it
# --------------------------------------------------------------------------------------

TCS = "INE467B01029"
# A, C and D carry no trade id, B does: every later file conflicts with the live TCS row
# and replaces it, whichever subset of the files is imported.
CHAIN = {
    "A": HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,\n",
    "B": HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3525.50,TX-77\n",
    "C": HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3525.50,\n",
    "D": HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3530.00,\n",
}


def _holdings(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return sorted(
        (
            ledger.instruments[lot.instrument_id].isin,
            lot.acq_date,
            lot.event_type,
            lot.remaining_units,
            lot.unit_cost,
            lot.remaining_cost,
            lot.remaining_fees,
        )
        for lot in rep.open_lots
    )


def _import_chain(conn: sqlite3.Connection, cfg: Config, names: list[str]) -> dict[str, int]:
    ids: dict[str, int] = {}
    for name in names:
        _, res = _import(conn, cfg, CHAIN[name], f"{name}.csv", resolution="replace_existing")
        ids[name] = res.import_file_id
    return ids


def _oracle(tmp_path: Path, names: tuple[str, ...], cache: dict) -> list[tuple[object, ...]]:
    """Holdings of a fresh database with only `names` imported, in their original order."""
    if names not in cache:
        cfg, conn = _setup(tmp_path / ("oracle-" + ("".join(names) or "none")))
        _import_chain(conn, cfg, list(names))
        cache[names] = _holdings(conn)
        conn.close()
    return cache[names]


def _check_all_undo_orders(tmp_path: Path, names: list[str]) -> None:
    cache: dict = {}
    for order in itertools.permutations(names):
        cfg, conn = _setup(tmp_path / ("run-" + "".join(order)))
        ids = _import_chain(conn, cfg, names)
        remaining = list(names)
        for undone in order:
            reverse_import(conn, ids[undone])
            remaining.remove(undone)
            expected = _oracle(tmp_path, tuple(remaining), cache)
            assert _holdings(conn) == expected, (order, undone, remaining)
            # Undoing the same import again changes nothing.
            rows = _row_count(conn)
            again = reverse_import(conn, ids[undone])
            assert (again.reversed_events, again.restored_events) == (0, 0)
            assert _row_count(conn) == rows
        conn.close()


def test_undoing_middle_of_replace_chain_does_not_double_count(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    ids = _import_chain(conn, cfg, ["A", "B", "C"])
    assert _units(conn, TCS) == Decimal("8")

    undo_b = reverse_import(conn, ids["B"])
    # A's row is still replaced by C's, so nothing becomes active again.
    assert (undo_b.reversed_events, undo_b.restored_events) == (0, 0)
    assert _units(conn, TCS) == Decimal("8")
    assert _cost(conn, TCS) == Decimal("28204.00")

    # Undoing C now brings A's row back.
    undo_c = reverse_import(conn, ids["C"])
    assert (undo_c.reversed_events, undo_c.restored_events) == (1, 1)
    assert _units(conn, TCS) == Decimal("8")
    assert _cost(conn, TCS) == Decimal("28000.00")
    conn.close()


def test_replace_chain_of_three_all_undo_orders_match_fresh_import(tmp_path: Path) -> None:
    _check_all_undo_orders(tmp_path, ["A", "B", "C"])


def test_replace_chain_of_four_all_undo_orders_match_fresh_import(tmp_path: Path) -> None:
    _check_all_undo_orders(tmp_path, ["A", "B", "C", "D"])


def test_undo_after_reimport_ignores_reversals_from_earlier_commit(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    ids = _import_chain(conn, cfg, ["A", "B"])
    reverse_import(conn, ids["A"])
    reverse_import(conn, ids["B"])
    assert _units(conn, TCS) == Decimal("0")

    _, res_a2 = _import(conn, cfg, CHAIN["A"], "A.csv")
    assert res_a2.import_file_id == ids["A"] and res_a2.inserted_events == 1
    assert delete_events(conn, [_active_event_id(conn, TCS)]) == 1

    _, res_b2 = _import(conn, cfg, CHAIN["B"], "B.csv", resolution="replace_existing")
    assert res_b2.import_file_id == ids["B"] and res_b2.inserted_events == 1
    undo = reverse_import(conn, ids["B"])
    # B's second commit replaced nothing, and the user deleted A's row: it stays deleted.
    assert (undo.reversed_events, undo.restored_events) == (1, 0)
    assert _units(conn, TCS) == Decimal("0")
    conn.close()


def test_user_deleted_later_copy_blocks_restore(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    ids = _import_chain(conn, cfg, ["A", "B"])
    # A is undone and re-imported while B is live (its row kept next to B's), then the
    # user deletes A's new row. Undoing B must not bring A's old row back.
    reverse_import(conn, ids["A"])
    _import(conn, cfg, CHAIN["A"], "A.csv", resolution="keep_both")
    assert _units(conn, TCS) == Decimal("16")
    assert delete_events(conn, [_active_event_id(conn, TCS, ids["A"])]) == 1

    undo = reverse_import(conn, ids["B"])
    assert (undo.reversed_events, undo.restored_events) == (1, 0)
    assert _units(conn, TCS) == Decimal("0")
    conn.close()


def test_deleting_b_row_then_undoing_b_restores_a_version(tmp_path: Path) -> None:
    """Chosen behaviour: undo means "as if B was never imported", even if B's row was deleted."""
    cfg, conn = _setup(tmp_path)
    ids = _import_chain(conn, cfg, ["A", "B"])
    assert delete_events(conn, [_active_event_id(conn, TCS)]) == 1
    undo = reverse_import(conn, ids["B"])
    assert (undo.reversed_events, undo.restored_events) == (0, 1)
    assert _units(conn, TCS) == Decimal("8")
    assert _cost(conn, TCS) == Decimal("28000.00")
    conn.close()


def test_restored_trade_explains_statement_balance_on_same_account(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, res_a = _import(conn, cfg, CSV_A, "a.csv")
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    zerodha_acc = int(
        conn.execute(
            "SELECT account_id FROM ledger_events WHERE import_file_id = ? LIMIT 1",
            (res_a.import_file_id,),
        ).fetchone()["account_id"]
    )
    # The user deletes B's HDFCBANK row, so the account has no live HDFCBANK history, and
    # then links a demat CAS with an HDFCBANK opening balance into the same account.
    assert delete_events(conn, [_active_event_id(conn, HDFC)]) == 1
    cas = _demat_cas([(HDFC, "HDFCBANK Ltd", "10", "1780")])
    raw = b"%PDF-1.4 made-up demat cas for zerodha account"
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas):
        probe = preview_import(conn, raw, "cas.pdf")
        cas_overrides = {probe.unconfirmed_accounts[0].account_key: zerodha_acc}
        prev = preview_import(conn, raw, "cas.pdf", account_overrides=cas_overrides)
        res_cas = commit_import(
            conn,
            cfg,
            prev,
            raw,
            account_overrides=cas_overrides,
        )
    assert res_cas.inserted_events == 1
    assert _units(conn, HDFC) == Decimal("10")

    undo = reverse_import(conn, res_b.import_file_id)
    assert undo.restored_events == 1
    # A's real trade is back, but it is after the statement date (31 Mar 2026): the opening
    # balance stays at 10 and the April trade is added on top.
    assert _units(conn, HDFC) == Decimal("20")
    assert _cost(conn, HDFC) == Decimal("33800.00")

    # Undoing A leaves only the opening balance, which still adds all 10 units itself.
    undo_a = reverse_import(conn, res_a.import_file_id)
    assert undo_a.restored_events == 0
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("17800")
    conn.close()


# --------------------------------------------------------------------------------------
# Review round 2 regressions
# --------------------------------------------------------------------------------------


def _replay_state(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    """Open lots, realised matches and unmatched sales, without row ids."""
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    isin = {i: inst.isin for i, inst in ledger.instruments.items()}
    return {
        "lots": sorted(
            (isin[lot.instrument_id], lot.acq_date, lot.event_type, lot.remaining_units, lot.remaining_cost)
            for lot in rep.open_lots
            if lot.remaining_units != 0
        ),
        "closed": sorted(
            (isin[m.instrument_id], m.acq_date, m.sell_date, m.units, m.cost_amount, m.sale_amount)
            for m in rep.closed_matches
        ),
        "unmatched": sorted((ud.date, ud.units) for ud in rep.unmatched_disposals),
    }


def test_force_reparse_of_committed_import_keeps_its_replacements_undoable(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, CSV_A, "a.csv")
    after_a = _state(conn)
    _, res_b = _import(conn, cfg, CSV_B, "b.csv", resolution="replace_existing")
    prev, res = _import(conn, cfg, CSV_B, "b.csv", force_reparse=True)
    assert res.import_file_id == res_b.import_file_id
    assert prev.duplicate_count == 1 and res.inserted_events == 0

    undo = reverse_import(conn, res_b.import_file_id)
    assert (undo.reversed_events, undo.restored_events) == (1, 1)
    assert _state(conn) == after_a
    conn.close()


def test_two_identical_rows_replaced_by_different_imports_both_return(tmp_path: Path) -> None:
    twin = b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,\n"
    a = HEADER + twin + twin
    b = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,TX-1\n"
    c = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,TX-2\n"
    for order in (("b", "c"), ("c", "b")):
        cfg, conn = _setup(tmp_path / "".join(order))
        _import(conn, cfg, a, "a.csv")
        after_a = _replay_state(conn)
        ids = {
            "b": _import(conn, cfg, b, "b.csv", resolution="replace_existing")[1].import_file_id,
            "c": _import(conn, cfg, c, "c.csv", resolution="replace_existing")[1].import_file_id,
        }
        assert _units(conn, TCS) == Decimal("16")
        for name in order:
            undo = reverse_import(conn, ids[name])
            assert (undo.reversed_events, undo.restored_events) == (1, 1), (order, name)
        assert _replay_state(conn) == after_a
        assert _units(conn, TCS) == Decimal("16")
        conn.close()


def test_every_row_replacing_the_same_event_is_linked(tmp_path: Path) -> None:
    a = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,\n"
    b = (
        HEADER
        + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,T2\n"
        + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,T1\n"
    )
    c = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3525.50,T1\n"
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, a, "a.csv")
    prev_b, res_b = _import(conn, cfg, b, "b.csv", resolution="replace_existing")
    # One stored row explains at most one row of this file (issue #187): one conflict, one new.
    assert prev_b.conflict_count == 1 and prev_b.new_count == 1
    _import(conn, cfg, c, "c.csv", resolution="replace_existing")

    undo = reverse_import(conn, res_b.import_file_id)
    # A fresh database with A then C: C's row replaces A's.
    assert undo.restored_events == 0
    assert _units(conn, TCS) == Decimal("8")
    assert _cost(conn, TCS) == Decimal("28204.00")
    conn.close()


def test_chain_restores_trade_the_later_import_would_not_have_replaced(tmp_path: Path) -> None:
    itc = "INE154A01025"
    a = HEADER + b"ITC,INE154A01025,2026-05-05,NSE,EQ,buy,10,400.00,T1\n"
    b = HEADER + b"ITC,INE154A01025,2026-05-05,NSE,EQ,buy,10,401.00,\n"
    c = HEADER + b"ITC,INE154A01025,2026-05-05,NSE,EQ,buy,10,402.00,T2\n"
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, a, "a.csv")
    _, res_b = _import(conn, cfg, b, "b.csv", resolution="replace_existing")
    _, res_c = _import(conn, cfg, c, "c.csv", resolution="replace_existing")
    assert _units(conn, itc) == Decimal("10")

    # T1 and T2 are different trades: with A then C, C's row is new, not a replacement.
    undo_b = reverse_import(conn, res_b.import_file_id)
    assert (undo_b.reversed_events, undo_b.restored_events) == (0, 1)
    assert _units(conn, itc) == Decimal("20")
    assert _cost(conn, itc) == Decimal("8020.00")
    undo_c = reverse_import(conn, res_c.import_file_id)
    assert (undo_c.reversed_events, undo_c.restored_events) == (1, 0)
    assert _units(conn, itc) == Decimal("10")
    assert _cost(conn, itc) == Decimal("4000.00")
    conn.close()


CHAVANNI_HEADER = b"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"


def _chavanni_row(event_type: str, day: str, qty: str, price: str) -> bytes:
    amount = Decimal(qty) * Decimal(price)
    return (
        f"BROKER-XY9876,{PAN},equity,{TCS},TCS,TCS Ltd,{event_type},{day},{qty},{price},{amount},0\n"
    ).encode()


def test_restored_event_keeps_its_same_day_position(tmp_path: Path) -> None:
    a = (
        CHAVANNI_HEADER
        + _chavanni_row("BUY", "2026-05-04", "8", "3500.00")
        + _chavanni_row("BUY", "2026-05-04", "8", "3525.50")
        + _chavanni_row("SELL", "2026-05-08", "8", "3600.00")
    )
    b = CHAVANNI_HEADER + _chavanni_row("BUY", "2026-05-04", "8", "3510.00")
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, a, "a.csv", source_kind="chavanni_csv")
    after_a = _replay_state(conn)
    _, res_b = _import(conn, cfg, b, "b.csv", resolution="replace_existing", source_kind="chavanni_csv")
    after_b = _replay_state(conn)

    undo = reverse_import(conn, res_b.import_file_id)
    assert (undo.reversed_events, undo.restored_events) == (1, 1)
    # The sale still matches the first 05-04 buy: realised cost 28000, open lot 3525.50.
    assert _replay_state(conn) == after_a
    # Event lists show the restored buy in its original place too.
    day_prices = [ev.price for ev in load_ledger(conn).events if ev.trade_date == date(2026, 5, 4)]
    assert day_prices == [Decimal("3500.00"), Decimal("3525.50")]

    # Importing B again replaces the same row as the first time.
    _import(conn, cfg, b, "b.csv", resolution="replace_existing", source_kind="chavanni_csv")
    assert _replay_state(conn) == after_b
    conn.close()


# Randomised oracle: after any sequence of imports, undos and forced re-imports, holdings,
# realised matches and unmatched sales equal a fresh database into which only the committed
# files were imported, in the order of their latest commit, with `replace_existing`.
# Every file has at most one row per trade slot and no trade ids, so rows of the same slot
# always conflict, and no two files share an identical row.
FUZZ_SLOTS = [
    ("TCS", TCS, "2026-05-04", "buy", 8, Decimal("3500.00")),
    ("ITC", "INE154A01025", "2026-05-05", "buy", 10, Decimal("400.00")),
    ("TCS", TCS, "2026-05-06", "sell", 3, Decimal("3600.00")),
    ("INFY", INFY, "2026-05-07", "buy", 4, Decimal("1500.00")),
]


def _fuzz_files(rng: random.Random) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for idx in range(rng.randint(3, 5)):
        slots = rng.sample(FUZZ_SLOTS, rng.randint(1, len(FUZZ_SLOTS)))
        body = b"".join(
            f"{sym},{isin},{day},NSE,EQ,{side},{qty},{px + idx},\n".encode()
            for sym, isin, day, side, qty, px in slots
        )
        files[f"f{idx}"] = HEADER + body
    return files


@pytest.mark.parametrize("seed", range(12))
def test_random_import_undo_sequences_match_fresh_import(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    files = _fuzz_files(rng)
    cache: dict[tuple[str, ...], dict] = {}

    def oracle(names: list[str]) -> dict:
        key = tuple(names)
        if key not in cache:
            ocfg, oconn = _setup(tmp_path / f"oracle-{len(cache)}")
            for n in names:
                _import(oconn, ocfg, files[n], f"{n}.csv", resolution="replace_existing")
            cache[key] = _replay_state(oconn)
            oconn.close()
        return cache[key]

    cfg, conn = _setup(tmp_path / "run")
    ids: dict[str, int] = {}
    committed: list[str] = []  # latest commit last
    log: list[str] = []
    for _ in range(10):
        op = rng.choice(["import", "import", "undo", "undo", "force"])
        if op == "import":
            name = rng.choice(sorted(files))
            if name in committed:
                continue
            _, res = _import(conn, cfg, files[name], f"{name}.csv", resolution="replace_existing")
            ids[name] = res.import_file_id
            committed.append(name)
        elif op == "force" and committed:
            name = rng.choice(committed)
            _import(conn, cfg, files[name], f"{name}.csv", resolution="replace_existing", force_reparse=True)
            committed.remove(name)
            committed.append(name)
        elif op == "undo" and committed:
            name = rng.choice(committed)
            reverse_import(conn, ids[name])
            committed.remove(name)
        else:
            continue
        log.append(f"{op} {name}")
        assert _replay_state(conn) == oracle(committed), log
    conn.close()


# --------------------------------------------------------------------------------------
# Review round 3 regressions
# --------------------------------------------------------------------------------------


def test_restore_stays_replaced_by_later_row_with_same_trade_id(tmp_path: Path) -> None:
    a = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3525.50,T2\n"
    b = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3525.50,\n" * 2
    c = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,T2\n"
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, a, "a.csv")
    prev_b = preview_import(conn, b, "b.csv")
    res_b = commit_import(
        conn,
        cfg,
        prev_b,
        b,
        pan_confirmations={u.account_key: PAN for u in prev_b.unconfirmed_accounts},
        conflict_resolutions={0: "keep_both", 1: "replace_existing"},
    )
    _import(conn, cfg, c, "c.csv", resolution="replace_existing")
    # B's kept row and its extra new row are both present; C replaces the same-trade-id row.
    assert _units(conn, TCS) == Decimal("24")

    reverse_import(conn, res_b.import_file_id)
    # A fresh database with A then C: C's T2 row replaces A's T2 row.
    assert _units(conn, TCS) == Decimal("8")
    assert _cost(conn, TCS) == Decimal("28000.00")
    conn.close()


def test_restore_keeps_same_trade_id_row_the_user_kept_alongside(tmp_path: Path) -> None:
    a = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3525.50,T2\n"
    b = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,\n"
    c = HEADER + b"TCS,INE467B01029,2026-05-04,NSE,EQ,buy,8,3500.00,T2\n"
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, a, "a.csv")
    _, res_b = _import(conn, cfg, b, "b.csv", resolution="replace_existing")
    _import(conn, cfg, c, "c.csv", resolution="keep_both")

    undone = reverse_import(conn, res_b.import_file_id)
    # C's row was kept beside B's row. B's row is gone and A's row, which B had replaced, comes back
    # in its place: the user chose to keep both, so both stay, and the user is told.
    assert _units(conn, TCS) == Decimal("16")
    assert [d.kind for d in undone.decisions] == ["kept_both"]
    conn.close()


@pytest.mark.speed
def test_undo_of_thousands_of_replacements_is_fast(tmp_path: Path) -> None:
    n = 2000
    syms = [("TCS", TCS), ("ITC", "INE154A01025"), ("INFY", INFY), ("HDFCBANK", HDFC)]

    def book(tag: str, extra: str) -> bytes:
        rows = []
        for i in range(n):
            sym, isin = syms[i % 4]
            day = (date(2020, 1, 1) + timedelta(days=i // 4)).isoformat()
            trade_id = f"{tag}{i}" if tag else ""
            rows.append(f"{sym},{isin},{day},NSE,EQ,buy,1,{100 + i % 50}.{extra},{trade_id}\n")
        return HEADER + "".join(rows).encode()

    cfg, conn = _setup(tmp_path)
    _, res_f = _import(conn, cfg, book("F", "25"), "f.csv")
    _, res_a = _import(conn, cfg, book("", "00"), "a.csv", resolution="replace_existing")
    _, res_b = _import(conn, cfg, book("B", "50"), "b.csv", resolution="replace_existing")
    assert res_b.inserted_events == n

    started = time.process_time()
    undo_b = reverse_import(conn, res_b.import_file_id)
    undo_a = reverse_import(conn, res_a.import_file_id)
    elapsed = time.process_time() - started
    assert (undo_b.reversed_events, undo_b.restored_events) == (n, n)
    assert (undo_a.reversed_events, undo_a.restored_events) == (n, n)
    # Undo holds the write lock; it must stay well inside the 5 s busy timeout.
    assert elapsed < 3.0, elapsed
    assert res_f.import_file_id
    conn.close()


# --------------------------------------------------------------------------------------
# Review round 4 regressions
# --------------------------------------------------------------------------------------


def _import_linked(
    conn: sqlite3.Connection, cfg: Config, raw: bytes, name: str, account_id: int
) -> ImportResult:
    """Import with every conflict replaced, linking the file's account to `account_id`."""
    probe = preview_import(conn, raw, name)
    overrides = {u.account_key: account_id for u in probe.unconfirmed_accounts}
    prev = preview_import(conn, raw, name, account_overrides=overrides)
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={d.row_index: "replace_existing" for d in prev.diff_events if d.status == "conflict"},
        account_overrides=overrides,
    )


@pytest.mark.parametrize("user_action", ["edit", "delete"])
def test_user_change_to_same_identity_replacement_then_undo_restores_original(
    tmp_path: Path, user_action: str
) -> None:
    """B re-exports A's row (same dedup identity) and replaces it; the user then edits or
    deletes B's row. Undoing B must bring A's row back, as for any other replacement."""
    seed = HEADER + b"INFY,INE009A01021,2026-04-01,NSE,EQ,buy,1,1500.00,SEED-1\n"
    tcs_row = _chavanni_row("BUY", "2026-05-05", "8", "3500.00")
    tcs_row_b = _chavanni_row("BUY", "2026-05-05", "8", "3505.00")
    itc_row = f"BROKER-XY9876,{PAN},equity,INE154A01025,ITC,ITC Ltd,BUY,2026-05-05,10,400.00,4000.00,0\n".encode()
    a = CHAVANNI_HEADER + tcs_row
    b = CHAVANNI_HEADER + tcs_row_b + itc_row
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, seed, "zerodha.csv")
    broker = int(conn.execute("SELECT id FROM accounts ORDER BY id LIMIT 1").fetchone()["id"])
    _import_linked(conn, cfg, a, "a.csv", broker)
    after_a = _replay_state(conn)
    res_b = _import_linked(conn, cfg, b, "b.csv", broker)
    b_tcs = _active_event_id(conn, TCS, res_b.import_file_id)
    if user_action == "edit":
        edit_event(
            conn, b_tcs, event_type="BUY", trade_date="2026-05-05", quantity="8", price="3501", amount="28008"
        )
    else:
        assert delete_events(conn, [b_tcs]) == 1

    undo = reverse_import(conn, res_b.import_file_id)
    assert undo.restored_events == 1
    assert _units(conn, TCS) == Decimal("8")
    assert _cost(conn, TCS) == Decimal("28000.00")
    assert _replay_state(conn) == after_a
    conn.close()


def test_undo_after_two_forced_reparses_restores_replaced_trade(tmp_path: Path) -> None:
    itc = "INE154A01025"
    e = HEADER + b"ITC,INE154A01025,2026-05-05,NSE,EQ,buy,20,401.00,\n"
    u = (
        HEADER
        + b"ITC,INE154A01025,2026-05-05,NSE,EQ,buy,20,401.00,\n"
        + b"ITC,INE154A01025,2026-05-05,NSE,EQ,buy,20,400.00,I1\n"
        + b"ITC,INE154A01025,2026-05-05,NSE,EQ,buy,20,400.00,I1\n"
    )
    cfg, conn = _setup(tmp_path)
    _import(conn, cfg, e, "e.csv")
    after_e = _replay_state(conn)
    _, res_u = _import(conn, cfg, u, "u.csv", resolution="replace_existing")
    for _ in range(2):
        _import(conn, cfg, u, "u.csv", resolution="replace_existing", force_reparse=True)

    reverse_import(conn, res_u.import_file_id)
    # Without U, only E's buy remains.
    assert _units(conn, itc) == Decimal("20")
    assert _replay_state(conn) == after_e
    conn.close()


def test_second_undo_of_reversed_import_writes_nothing(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    res_x, demat_acc = _import_demat_a(conn, cfg)
    res_y = _import_linked_zerodha(conn, cfg, ZERODHA_B, "z_b.csv", demat_acc)
    reverse_import(conn, res_x.import_file_id)
    reverse_import(conn, res_y.import_file_id)
    _import_linked_zerodha(conn, cfg, ZERODHA_C, "z_c.csv", demat_acc)
    _import_demat_a(conn, cfg)  # X again: its opening balances are reconcile-only now

    rows = _row_count(conn)
    state = _state(conn)
    again = reverse_import(conn, res_y.import_file_id)
    assert (again.reversed_events, again.restored_events) == (0, 0)
    assert _row_count(conn) == rows
    assert _state(conn) == state
    conn.close()


def test_undo_overlapping_tradebooks_keeps_same_day_pair(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path / "overlap")
    oracle_cfg, oracle = _setup(tmp_path / "oracle")
    shared = b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,10,1600.00,Z-SHARED\n"
    sell = b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,sell,4,1650.00,Z-SELL\n"
    other = b"INFY,INE009A01021,2026-04-12,NSE,EQ,buy,5,1800.00,Z-OTHER\n"
    _, older = _import(conn, cfg, HEADER + shared + other, "older.csv")
    earlier_fill = b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,4,1500.00,Z-FIRST\n"
    newer_raw = HEADER + earlier_fill + shared + sell
    preview, newer = _import(conn, cfg, newer_raw, "newer.csv")
    assert preview.duplicate_count == 1
    _import(oracle, oracle_cfg, newer_raw, "newer.csv")

    reverse_import(conn, older.import_file_id)
    assert _replay_state(conn) == _replay_state(oracle)
    for as_of in (date(2026, 4, 9), date(2026, 4, 10)):
        actual = replay_lots(load_ledger(conn, as_of=as_of))
        expected = replay_lots(load_ledger(oracle, as_of=as_of))
        money = ("units", "buy_amount", "sale_amount", "buy_fees", "sale_fees", "buy_stt", "sale_stt")
        assert [tuple(getattr(match, key) for key in money) for match in actual.speculative_matches] == [
            tuple(getattr(match, key) for key in money) for match in expected.speculative_matches
        ]
    reverse_import(conn, newer.import_file_id)
    assert not load_ledger(conn).events
    conn.close()
    oracle.close()


@pytest.mark.parametrize(
    ("price", "split_holding"),
    [("1780", False), ("1800", False), ("1780", True)],
    ids=["exact-duplicate", "existing-history", "split-holding"],
)
def test_undo_overlapping_cas_keeps_holdings_and_reconcile(
    tmp_path: Path, price: str, split_holding: bool,
) -> None:
    cfg, conn = _setup(tmp_path / "overlap")
    oracle_cfg, oracle = _setup(tmp_path / "oracle")
    older, _ = _import_demat_a(conn, cfg)
    holdings = [
        (HDFC, "HDFCBANK Ltd", "10", price),
        (INFY, "INFY Ltd", "5", "1900"),
        (RELIANCE, "RELIANCE Ltd", "4", "2900"),
    ]
    if split_holding:
        holdings.append((HDFC, "HDFCBANK Ltd", "3", price))
    newer_cas = _demat_cas(holdings)
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=newer_cas):
        raw = DEMAT_A_RAW + b" different export"
        preview, newer = _import(conn, cfg, raw, "newer.pdf")
        _import(oracle, oracle_cfg, raw, "newer.pdf")
    assert preview.duplicate_count > 0
    reverse_import(conn, older.import_file_id)
    assert _replay_state(conn) == _replay_state(oracle)
    assert _state(conn)["reconcile"] == _state(oracle)["reconcile"]
    reverse_import(conn, newer.import_file_id)
    assert not load_ledger(conn).events
    conn.close()
    oracle.close()


@pytest.mark.parametrize("kind", ["tradebook", "cdsl"])
@pytest.mark.parametrize("change", ["edit", "delete"])
def test_undo_reimport_discards_user_suppression(tmp_path: Path, kind: str, change: str) -> None:
    cfg, conn = _setup(tmp_path / "original")
    oracle_cfg, oracle = _setup(tmp_path / "oracle")
    if kind == "cdsl":
        filename = "cdsl_udiff_sot_soh.csv"
        raw = (Path(__file__).parent / "fixtures" / filename).read_bytes()
    else:
        filename = "tradebook.csv"
        raw = HEADER + b"INFY,INE009A01021,2026-04-12,NSE,EQ,buy,5,1800.00,Z-OTHER\n"
    _, original = _import(conn, cfg, raw, filename)
    _import(oracle, oracle_cfg, raw, filename)
    event_id = conn.execute(
        "SELECT id FROM ledger_events WHERE event_type IN ('BUY', 'TRANSFER_IN')"
    ).fetchone()[0]
    if change == "edit":
        edit_event(conn, event_id, amount="10000", cost_known=True)
    else:
        assert delete_events(conn, [event_id], confirm_shortfall=True) == 1
    live = preview_import(conn, raw, filename, force_reparse=True)
    assert any(d.reason == "Previously deleted or edited by user" for d in live.diff_events)
    history = conn.execute("SELECT * FROM ledger_events ORDER BY id").fetchall()
    reverse_import(conn, original.import_file_id)
    preview, reimport = _import(conn, cfg, raw, filename)
    assert preview.new_count == reimport.inserted_events == original.inserted_events
    assert _replay_state(conn) == _replay_state(oracle)
    after = conn.execute("SELECT * FROM ledger_events ORDER BY id").fetchall()
    assert len(after) > len(history)
    assert after[:len(history)] == history
    conn.close()
    oracle.close()


def test_stale_duplicate_preview_refuses_without_writing_anything(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, older = _import(conn, cfg, CSV_A, "older.csv")
    overlapping = CSV_A + b"\n"
    preview = preview_import(conn, overlapping, "newer.csv")
    assert preview.duplicate_count == 2
    reverse_import(conn, older.import_file_id)
    before = list(conn.iterdump())
    files = set(cfg.imports_dir.iterdir())
    with pytest.raises(IngestionError, match="duplicate row changed"):
        commit_import(
            conn, cfg, preview, overlapping,
            pan_confirmations={u.account_key: PAN for u in preview.unconfirmed_accounts},
        )
    assert list(conn.iterdump()) == before
    assert set(cfg.imports_dir.iterdir()) == files
    conn.close()


def test_multiple_files_keep_each_shared_occurrence_once(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    shared = b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,10,1600.00,\n"
    files = [HEADER + shared * count + b"\n" * n for n, count in enumerate((2, 1, 2))]
    imports = [_import(conn, cfg, raw, f"{n}.csv")[1] for n, raw in enumerate(files)]

    for index, wanted in enumerate((Decimal("20"), Decimal("20"), Decimal("0"))):
        reverse_import(conn, imports[index].import_file_id)
        assert _units(conn, HDFC) == wanted
    conn.close()
