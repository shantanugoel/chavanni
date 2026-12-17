"""Undoing an import restores the events that import replaced or superseded (issue #11).

All PANs, names, account numbers and statements here are made up.
"""

from __future__ import annotations

import itertools
import sqlite3
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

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
from chavanni.core.ingest.models import ImportPreview, ImportResult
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
) -> tuple[ImportPreview, ImportResult]:
    prev = preview_import(conn, raw, name, force_reparse=force_reparse)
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

    # The restored copy keeps A's import id, so A's import list count is whole again.
    restored = conn.execute(
        "SELECT * FROM ledger_events WHERE json_extract(detail, '$.restored_from') IS NOT NULL"
    ).fetchall()
    assert len(restored) == 1
    assert restored[0]["import_file_id"] == res_a.import_file_id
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
        conn.execute("SELECT id FROM accounts WHERE external_id = '12081600-99998888'").fetchone()["id"]
    )
    return res, acc_id


def _import_linked_zerodha(
    conn: sqlite3.Connection, cfg: Config, raw: bytes, name: str, demat_acc_id: int
) -> ImportResult:
    prev = preview_import(conn, raw, name)
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        account_overrides={prev.unconfirmed_accounts[0].account_key: demat_acc_id},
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
    assert undo.restored_events == 3
    assert _state(conn) == after_a
    assert all(r[-1] == "match" for r in _state(conn)["reconcile"])

    # Twice is a no-op, and the demat file still counts as fully imported.
    rows = _row_count(conn)
    assert reverse_import(conn, res_b.import_file_id).restored_events == 0
    assert _row_count(conn) == rows
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=DEMAT_A):
        prev = preview_import(conn, DEMAT_A_RAW, "demat_a.pdf", force_reparse=True)
    assert prev.new_count == 0 and prev.conflict_count == 0

    # B can be linked and imported again and supersedes the restored balances.
    res_b2 = _import_linked_zerodha(conn, cfg, ZERODHA_B, "z_b.csv", demat_acc)
    assert res_b2.inserted_events == 3
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("16500.00")
    conn.close()


def test_undo_demat_supersession_keeps_user_edits_and_deletions(tmp_path: Path) -> None:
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
    assert undo.restored_events == 2  # HDFCBANK and the edited INFY; RELIANCE stays deleted
    assert _state(conn) == before_b
    assert _cost(conn, INFY) == Decimal("6000.00")
    assert _units(conn, RELIANCE) == Decimal("0")
    restored_infy = conn.execute(
        "SELECT source_kind FROM ledger_events WHERE id = ?", (_active_event_id(conn, INFY),)
    ).fetchone()
    assert restored_infy["source_kind"] == "manual_edit"
    conn.close()


def test_undo_keeps_opening_balance_superseded_by_another_import(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    _, demat_acc = _import_demat_a(conn, cfg)
    res_b = _import_linked_zerodha(conn, cfg, ZERODHA_B, "z_b.csv", demat_acc)
    res_c = _import_linked_zerodha(conn, cfg, ZERODHA_C, "z_c.csv", demat_acc)
    assert res_c.inserted_events == 1
    assert _units(conn, HDFC) == Decimal("12")

    # C's HDFCBANK trade still supersedes the opening balance, so it must not come back.
    reverse_import(conn, res_b.import_file_id)
    assert _units(conn, HDFC) == Decimal("2")
    assert _units(conn, INFY) == Decimal("5")

    # Once C is undone too, the opening balance returns.
    undo_c = reverse_import(conn, res_c.import_file_id)
    assert undo_c.restored_events == 1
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


def test_restored_trade_supersedes_opening_balance_on_same_account(tmp_path: Path) -> None:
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
        prev = preview_import(conn, raw, "cas.pdf")
        res_cas = commit_import(
            conn,
            cfg,
            prev,
            raw,
            account_overrides={prev.unconfirmed_accounts[0].account_key: zerodha_acc},
        )
    assert res_cas.inserted_events == 1
    assert _units(conn, HDFC) == Decimal("10")

    undo = reverse_import(conn, res_b.import_file_id)
    assert undo.restored_events == 1
    # A's real trade is back and supersedes the opening balance, as a fresh import would.
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("16000.00")

    # Undoing A brings the opening balance back.
    undo_a = reverse_import(conn, res_a.import_file_id)
    assert undo_a.restored_events == 1
    assert _units(conn, HDFC) == Decimal("10")
    assert _cost(conn, HDFC) == Decimal("17800")
    conn.close()
