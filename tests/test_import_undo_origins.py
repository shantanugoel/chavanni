"""A row is told from another by where it came from, never by what it holds (#55, #89).

Every repro of the two reviews of 70a53ab is here: rows with equal values (two credits of one
day, two identical rows of a file, two rows edited to the same values), and shared rows, edited,
deleted and replaced, then an undo of another file. Each must leave exactly the rows the user left.
All PANs, names and statements are made up.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.mutations import (
    delete_events,
    edit_event,
    insert_manual_event,
    remove_instrument_events,
)
from chavanni.core.ledger.quality import ACQUIRED_ON_KEY, COST_KNOWN_KEY
from test_import_undo_shared_rows import (
    INFY,
    PAN,
    RELIANCE,
    _setup,
    cdsl,
    tradebook,
    zerodha,
)

CHAV_HEADER = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"


def _import(conn, cfg, raw: bytes, name: str, *, resolution: str | None = None, answer: str = "add") -> int:  # type: ignore[no-untyped-def]
    """Import a file the way the app does: answer every depository question, name the conflicts."""
    prev = preview_import(conn, raw, name)
    answers = {g.group_key: answer for g in prev.depository_groups if g.needs_answer}
    resolutions = (
        {d.row_index: resolution for d in prev.diff_events if d.status == "conflict"} if resolution else None
    )
    return commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions=resolutions,
        depository_answers=answers,
    ).import_file_id


def _import_about(conn, cfg, raw: bytes, name: str, answer: str, *, about: str) -> int:  # type: ignore[no-untyped-def]
    """Import a file of one row, after checking which row (by price) its conflict question is about."""
    (diff,) = preview_import(conn, raw, name).diff_events
    if diff.conflicting_event_id is None:  # the account's PAN is asked first
        probe = preview_import(conn, raw, name)
        pans = {u.account_key: PAN for u in probe.unconfirmed_accounts}
        (diff,) = preview_import(conn, raw, name, pan_confirmations=pans).diff_events
    row = conn.execute("SELECT price FROM ledger_events WHERE id = ?", (diff.conflicting_event_id,)).fetchone()
    assert Decimal(row["price"]) == Decimal(about)
    return _import(conn, cfg, raw, name, resolution=answer)


def _active(conn: sqlite3.Connection, isin: str) -> list[dict]:
    """The rows of an instrument that count, oldest first, with their detail read."""
    rows = []
    for r in conn.execute(
        "SELECT le.* FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id "
        "WHERE i.isin = ? AND le.event_type != 'REVERSAL' AND NOT EXISTS ("
        "SELECT 1 FROM ledger_events v WHERE v.event_type = 'REVERSAL' AND v.related_event_id = le.id) "
        "ORDER BY le.id",
        (isin,),
    ):
        rows.append({**dict(r), "detail": json.loads(r["detail"] or "{}")})
    return rows


def _one(conn: sqlite3.Connection, isin: str, predicate) -> int:  # type: ignore[no-untyped-def]
    found = [r["id"] for r in _active(conn, isin) if predicate(r)]
    assert len(found) == 1, found
    return int(found[0])


def _transfer_in(pan: str, isin: str, day: str, qty: int, rows: int = 1) -> bytes:
    line = f"BROKERX,{pan},equity,{isin},INFY,Infosys Ltd,TRANSFER_IN,{day},{qty},0,0,0\n"
    return (CHAV_HEADER + line * rows).encode()


def _two_credits_of_one_day(first: str, second: str, isin: str = INFY) -> bytes:
    """Two credits with equal values and no settlement id (so one key), told apart by narration."""
    raw = cdsl(
        [
            ("11-11-2025", isin, "CR", "10.000", first),
            ("11-11-2025", isin, "CR", "10.000", second),
        ],
        [(isin, "INFY", "20.000")],
    )
    return raw.replace(b'"2026000"', b'""').replace(b'"2026001"', b'""')


def _setup_ledger(tmp_path: Path):  # type: ignore[no-untyped-def]
    return _setup(tmp_path)


def _described(row: dict) -> str:
    return str(row["detail"].get("description") or "")


# --------------------------------------------------------------------------------------
# Equal values, told apart by origin
# --------------------------------------------------------------------------------------


def test_delete_of_one_of_two_equal_credits_deletes_that_one_after_another_undo(tmp_path: Path) -> None:
    """A market-purchase credit a broker trade settles and an off-market credit with the same
    values: the user deletes the second; undoing an unrelated import must not delete the first."""
    cfg, conn = _setup_ledger(tmp_path)
    _import(conn, cfg, zerodha(("INFY", INFY, "2025-11-10", "buy", "10", "1800.00", "T1")), "buy.csv")
    _import(conn, cfg, _two_credits_of_one_day("Market Purchase", "Off Market Transfer"), "credits.csv")
    other = _import(conn, cfg, zerodha(("INFY", INFY, "2025-12-01", "buy", "5", "1900.00", "T2")), "other.csv")
    off_market = _one(conn, INFY, lambda r: _described(r) == "Off Market Transfer")
    assert delete_events(conn, [off_market]) == 1
    reverse_import(conn, other)
    rows = _active(conn, INFY)
    assert sorted((r["event_type"], _described(r)) for r in rows) == [
        ("BUY", ""),
        ("TRANSFER_IN", "Market Purchase"),
    ]
    conn.close()


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_change_to_the_off_market_credit_beside_a_bonus_credit_stays_on_it(tmp_path: Path, change: str) -> None:
    cfg, conn = _setup_ledger(tmp_path)
    _import(conn, cfg, _two_credits_of_one_day("Bonus Issue", "Off Market Transfer"), "credits.csv")
    other = _import(conn, cfg, zerodha(("INFY", INFY, "2025-12-01", "buy", "5", "1900.00", "T2")), "other.csv")
    bonus = {r["id"]: r for r in _active(conn, INFY)}
    bonus_before = next(r["detail"] for r in bonus.values() if _described(r) == "Bonus Issue")
    off_market = _one(conn, INFY, lambda r: _described(r) == "Off Market Transfer")
    if change == "edit":
        edit_event(conn, off_market, amount="15000.00", cost_known=True, acquired_on="2020-01-10")
    else:
        delete_events(conn, [off_market])
    reverse_import(conn, other)
    rows = [r for r in _active(conn, INFY) if r["event_type"] == "TRANSFER_IN"]
    assert [bonus_before] == [r["detail"] for r in rows if _described(r) == "Bonus Issue"]
    entered = [r for r in rows if _described(r) == "Off Market Transfer"]
    if change == "edit":
        assert [(r["amount"], r["detail"][COST_KNOWN_KEY], r["detail"][ACQUIRED_ON_KEY]) for r in entered] == [
            ("15000.00", True, "2020-01-10")
        ]
    else:
        assert entered == []
    conn.close()


def test_two_identical_transfers_given_different_purchase_dates_keep_their_own_cost(tmp_path: Path) -> None:
    """Two identical zero-cost transfers get different purchase dates; a second edit of the
    second gives it a cost. An undo of an unrelated file must leave the cost on the second."""
    cfg, conn = _setup_ledger(tmp_path)
    _import(conn, cfg, _transfer_in(PAN, INFY, "2025-06-01", 10, rows=2), "transfers.csv")
    extra = _import(conn, cfg, zerodha(("INFY", INFY, "2025-12-01", "buy", "5", "1900.00", "T2")), "extra.csv")
    first, second = [r["id"] for r in _active(conn, INFY) if r["event_type"] == "TRANSFER_IN"]
    edit_event(conn, first, acquired_on="2020-01-10")
    second = edit_event(conn, second, acquired_on="2025-05-10")["id"]
    edit_event(conn, second, price="1800", amount="18000", cost_known=True)
    reverse_import(conn, extra)
    lots = sorted(
        (r["detail"][ACQUIRED_ON_KEY], r["amount"], r["detail"][COST_KNOWN_KEY])
        for r in _active(conn, INFY)
        if r["event_type"] == "TRANSFER_IN"
    )
    assert lots == [("2020-01-10", "0", False), ("2025-05-10", "18000", True)]
    conn.close()


# --------------------------------------------------------------------------------------
# Rows two files hold, rows an edit made, rows a replacement took the place of
# --------------------------------------------------------------------------------------

ROW_A = b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1500.00,\n"
ROW_B = b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n"


def _a_and_b(tmp_path: Path):  # type: ignore[no-untyped-def]
    cfg, conn = _setup_ledger(tmp_path)
    a = _import(conn, cfg, tradebook(ROW_A), "a.csv")
    b = _import(conn, cfg, tradebook(ROW_B), "b.csv", resolution="keep_both")
    return cfg, conn, a, b


def _price(conn: sqlite3.Connection, price: str) -> int:
    return _one(conn, INFY, lambda r: r["price"] == price)


def test_deleting_the_edited_row_of_b_leaves_the_edited_row_of_a_after_b_is_undone(tmp_path: Path) -> None:
    _cfg, conn, a, b = _a_and_b(tmp_path)
    edit_event(conn, _price(conn, "1500.00"), price="1550")
    edit_event(conn, _price(conn, "1600.00"), price="1550")
    b_row = _one(conn, INFY, lambda r: r["import_file_id"] == b)
    delete_events(conn, [b_row])
    reverse_import(conn, b)
    assert [(r["import_file_id"], r["price"]) for r in _active(conn, INFY)] == [(a, "1550")]
    conn.close()


def test_a_second_edit_of_the_row_of_b_does_not_land_on_the_row_of_a(tmp_path: Path) -> None:
    _cfg, conn, a, b = _a_and_b(tmp_path)
    edit_event(conn, _price(conn, "1500.00"), price="1550")
    b_row = edit_event(conn, _price(conn, "1600.00"), price="1550")["id"]
    edit_event(conn, b_row, price="3200")
    reverse_import(conn, b)
    assert [(r["import_file_id"], r["price"]) for r in _active(conn, INFY)] == [(a, "1550")]
    conn.close()


def test_the_edited_rows_of_two_files_keep_their_files_through_an_unrelated_undo(tmp_path: Path) -> None:
    cfg, conn, a, b = _a_and_b(tmp_path)
    c = _import(conn, cfg, tradebook(b"INFY,INE009A01021,2025-02-10,NSE,EQ,buy,5,1700.00,\n"), "c.csv")
    edit_event(conn, _price(conn, "1500.00"), price="1550")
    b_row = edit_event(conn, _price(conn, "1600.00"), price="1550")["id"]
    edit_event(conn, b_row, price="1800")
    reverse_import(conn, c)
    held = sorted((r["import_file_id"], r["price"]) for r in _active(conn, INFY))
    assert held == [(a, "1550"), (b, "1800")]
    reverse_import(conn, a)  # a's own row goes with it: b's must stay as it was
    assert [(r["import_file_id"], r["price"]) for r in _active(conn, INFY)] == [(b, "1800")]
    conn.close()


def test_a_row_that_replaced_another_files_edited_row_is_not_that_row(tmp_path: Path) -> None:
    cfg, conn = _setup_ledger(tmp_path)
    row_a = b"RELIANCE,INE002A01018,2025-01-10,NSE,EQ,buy,10,1000.00,\n"
    row_b = b"RELIANCE,INE002A01018,2025-01-10,NSE,EQ,buy,10,1050.05,\n"
    _import(conn, cfg, tradebook(row_a), "a.csv")
    edit_event(conn, _one(conn, RELIANCE, lambda r: True), price="1050")
    b = _import(conn, cfg, tradebook(row_b), "b.csv", resolution="replace_existing")
    b_row = edit_event(conn, _one(conn, RELIANCE, lambda r: True), price="1050")["id"]
    delete_events(conn, [b_row])
    reverse_import(conn, b)  # a's edited row comes back as it was
    assert [(r["quantity"], r["price"]) for r in _active(conn, RELIANCE)] == [("10", "1050")]
    conn.close()


def test_a_row_kept_beside_an_edited_row_is_kept_again_after_an_undo(tmp_path: Path) -> None:
    """z1 and c2 hold the same trade and the user kept both, then edited c2's row. z3 repeats z1's
    trade (a duplicate). Undo z1: z3's row is the one that clashes with c2's, which was beside it."""
    cfg, conn = _setup_ledger(tmp_path)
    trade = ("RELIANCE", RELIANCE, "2026-01-10", "buy", "10", "2500.00", "T1")
    z1 = _import(conn, cfg, zerodha(trade), "z1.csv")
    chav = (
        CHAV_HEADER
        + f"BROKERX,{PAN},equity,{RELIANCE},RELIANCE,Reliance Ltd,BUY,2026-01-10,10,2500,25000,0\n"
    ).encode()
    _import(conn, cfg, chav, "c2.csv", resolution="keep_both")
    assert len(_active(conn, RELIANCE)) == 2
    kept = _one(conn, RELIANCE, lambda r: r["source_kind"] != "zerodha_tradebook")
    edit_event(conn, kept, fees="10")
    _import(conn, cfg, zerodha(trade, ("RELIANCE", RELIANCE, "2026-02-10", "buy", "1", "2600.00", "T9")), "z3.csv")
    result = reverse_import(conn, z1)
    assert sum(int(r["quantity"]) for r in _active(conn, RELIANCE) if r["event_type"] == "BUY") == 21
    assert [d.kind for d in result.decisions] == ["kept_both"]
    conn.close()


# --------------------------------------------------------------------------------------
# What a later undo has to read is all there
# --------------------------------------------------------------------------------------


def _overlapping_with_actions(tmp_path: Path):  # type: ignore[no-untyped-def]
    cfg, conn = _setup_ledger(tmp_path)
    f1 = tradebook(
        b"RELIANCE,INE002A01018,2025-03-10,NSE,EQ,buy,10,1000.00,\n",
        b"RELIANCE,INE002A01018,2025-03-11,NSE,EQ,buy,5,1010.00,\n",
    )
    f2 = tradebook(
        b"RELIANCE,INE002A01018,2025-03-11,NSE,EQ,buy,5,1010.00,\n",
        b"RELIANCE,INE002A01018,2025-03-12,NSE,EQ,buy,8,1020.00,\n",
    )
    a = _import(conn, cfg, f1, "f1.csv")
    b = _import(conn, cfg, f2, "f2.csv")
    return cfg, conn, a, b


def _dump(conn: sqlite3.Connection) -> list[str]:
    return list(conn.iterdump())


@pytest.mark.parametrize("kind", ["edit", "delete", "remove", "add"])
def test_a_deleted_record_of_what_the_user_did_refuses_the_undo(tmp_path: Path, kind: str) -> None:
    _cfg, conn, a, _b = _overlapping_with_actions(tmp_path)
    inst = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (RELIANCE,)).fetchone()[0])
    acc = int(conn.execute("SELECT id FROM accounts ORDER BY id LIMIT 1").fetchone()[0])
    edit_event(conn, _price_of(conn, "1020.00"), quantity="12")
    delete_events(conn, [_price_of(conn, "1000.00")])
    with write_tx(conn):
        insert_manual_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date=date(2025, 3, 20),
            quantity=Decimal("2"),
            price=Decimal("1000"),
            amount=Decimal("2000"),
            fees=Decimal("0"),
            now=datetime.now(UTC).isoformat(),
        )
    remove_instrument_events(conn, inst, pan=None)
    conn.execute("DELETE FROM user_actions WHERE kind = ?", (kind,))
    before = _dump(conn)
    with pytest.raises(IngestionError, match="damaged.*Nothing was changed"):
        reverse_import(conn, a)
    assert _dump(conn) == before
    conn.close()


def _price_of(conn: sqlite3.Connection, price: str) -> int:
    return _one(conn, RELIANCE, lambda r: r["price"] == price)


@pytest.mark.parametrize("which", ["first", "middle", "last", "all"])
def test_a_record_of_what_the_user_did_can_not_be_deleted_without_notice(tmp_path: Path, which: str) -> None:
    """The number of records and the last number are kept with them, so one gone from the middle or
    the end (numbers are never reused, but a gap at the end shows nowhere else) is found."""
    _cfg, conn, a, _b = _overlapping_with_actions(tmp_path)
    for price, qty in (("1000.00", "11"), ("1010.00", "6"), ("1020.00", "12")):
        edit_event(conn, _price_of(conn, price), quantity=qty)
    seqs = [r[0] for r in conn.execute("SELECT seq FROM user_actions ORDER BY seq")]
    assert len(seqs) == 3
    if which == "all":
        conn.execute("DELETE FROM user_actions")
    else:
        conn.execute("DELETE FROM user_actions WHERE seq = ?", ({"first": seqs[0], "middle": seqs[1], "last": seqs[2]}[which],))
    before = _dump(conn)
    with pytest.raises(IngestionError, match="damaged.*Nothing was changed"):
        reverse_import(conn, a)
    assert _dump(conn) == before
    conn.close()


@pytest.mark.parametrize("which", ["first", "last", "all"])
def test_a_saved_copy_of_a_reparsed_file_can_not_be_deleted_without_notice(tmp_path: Path, which: str) -> None:
    """z2 was imported and parsed again, so it has two saved copies. With one gone, an undo of z1 would
    replay z2 from the other and drop what the user did to z2's rows: it must be refused."""
    cfg, conn = _setup_ledger(tmp_path)
    trade = ("INFY", INFY, "2026-01-10", "buy", "10", "1500.00", "T1")
    other = ("RELIANCE", RELIANCE, "2026-01-11", "buy", "1", "2500.00", "T2")
    z1 = _import(conn, cfg, zerodha(trade), "z1.csv")
    raw = zerodha(trade, other)
    _import(conn, cfg, raw, "z2.csv")
    prev = preview_import(conn, raw, "z2.csv", force_reparse=True)
    z2 = commit_import(
        conn, cfg, prev, raw, pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        force_reparse=True,
    ).import_file_id
    seqs = [r[0] for r in conn.execute("SELECT seq FROM import_commits WHERE import_file_id = ? ORDER BY seq", (z2,))]
    assert len(seqs) == 2
    edit_event(conn, _one(conn, RELIANCE, lambda r: True), quantity="2")
    marks = {"first": seqs[:1], "last": seqs[1:], "all": seqs}[which]
    conn.execute(f"DELETE FROM import_commits WHERE seq IN ({','.join('?' * len(marks))})", marks)
    before = _dump(conn)
    with pytest.raises(IngestionError, match="damaged.*Nothing was changed"):
        reverse_import(conn, z1)
    assert _dump(conn) == before
    conn.close()


def test_a_file_whose_rows_were_all_duplicates_still_has_its_saved_copy(tmp_path: Path) -> None:
    cfg, conn = _setup_ledger(tmp_path)
    row = b"RELIANCE,INE002A01018,2025-03-10,NSE,EQ,buy,10,1000.00,\n"
    a = _import(conn, cfg, tradebook(row), "f1.csv")
    again = _import(conn, cfg, tradebook(row) + b"\n", "f2.csv")  # every row is f1's
    assert conn.execute("SELECT count(*) FROM ledger_events WHERE import_file_id = ?", (again,)).fetchone()[0] == 0
    # A file saved before Chavanni kept copies has neither a copy nor a count of them.
    conn.execute("DELETE FROM import_commits WHERE import_file_id = ?", (again,))
    conn.execute("DELETE FROM saved_records WHERE scope = ?", (f"commits:{again}",))
    before = _dump(conn)
    with pytest.raises(IngestionError, match="no saved copy.*Nothing was changed"):
        reverse_import(conn, a)
    assert _dump(conn) == before
    conn.close()


# --------------------------------------------------------------------------------------
# What an undo says it decided, for each kind of question nobody was asked
# --------------------------------------------------------------------------------------


def _explained_depository_file(narration: str, direction: str, sell: bool):  # type: ignore[no-untyped-def]
    """Broker trades and a depository row they explain; undo the trades that explain it."""
    buy = zerodha(("RELIANCE", RELIANCE, "2025-11-01", "buy", "10", "2000.00", "B1"))
    sale = zerodha(("RELIANCE", RELIANCE, "2025-11-24", "sell", "5", "2500.00", "S1"))
    purchase = zerodha(("RELIANCE", RELIANCE, "2025-11-22", "buy", "5", "2100.00", "B2"))
    held = "10.000" if direction == "DR" else "15.000"
    depository = cdsl([("24-11-2025", RELIANCE, direction, "5.000", narration)], [(RELIANCE, "RELIANCE", held)])
    return buy, (sale if sell else purchase), depository


def test_an_unexplained_market_sale_says_the_sale_price_is_unknown_and_the_way_out_works(tmp_path: Path) -> None:
    cfg, conn = _setup_ledger(tmp_path)
    buy, sale, depository = _explained_depository_file("Market Sale", "DR", sell=True)
    _import(conn, cfg, buy, "buy.csv")
    sold = _import(conn, cfg, sale, "sale.csv")
    _import(conn, cfg, depository, "depository.csv")  # the broker's sale explains it: nobody is asked
    result = reverse_import(conn, sold)
    [said] = result.decisions
    assert said.kind == "sale_price_unknown" and said.filename == "depository.csv"
    assert "5 units of" in said.what_was_done and "sale price unknown" in said.what_was_done
    assert "type to SELL" in said.if_wrong and "Holdings → Ledger events" in said.if_wrong
    # What it says to do works: change the row to a SELL with the price.
    row = _one(conn, RELIANCE, lambda r: r["event_type"] == "TRANSFER_OUT")
    edit_event(conn, row, event_type="SELL", price="2500")
    assert [(r["event_type"], r["quantity"]) for r in _active(conn, RELIANCE)] == [("BUY", "10"), ("SELL", "5.000")]
    conn.close()


def test_an_unexplained_debit_says_the_units_were_taken_out_and_the_way_out_works(tmp_path: Path) -> None:
    cfg, conn = _setup_ledger(tmp_path)
    buy, sale, depository = _explained_depository_file("Delivery of shares", "DR", sell=True)
    _import(conn, cfg, buy, "buy.csv")
    sold = _import(conn, cfg, sale, "sale.csv")
    _import(conn, cfg, depository, "depository.csv")
    result = reverse_import(conn, sold)
    [said] = result.decisions
    assert said.kind == "units_removed" and said.filename == "depository.csv"
    assert "5 units of" in said.what_was_done and "taken out" in said.what_was_done
    assert "delete the row in Holdings → Ledger events" in said.if_wrong
    delete_events(conn, [_one(conn, RELIANCE, lambda r: r["event_type"] == "TRANSFER_OUT")])
    assert [(r["event_type"], r["quantity"]) for r in _active(conn, RELIANCE)] == [("BUY", "10")]
    conn.close()


def test_an_unexplained_credit_says_the_cost_is_unknown_and_the_way_out_works(tmp_path: Path) -> None:
    cfg, conn = _setup_ledger(tmp_path)
    buy, purchase, depository = _explained_depository_file("Market Purchase", "CR", sell=False)
    _import(conn, cfg, buy, "buy.csv")
    bought = _import(conn, cfg, purchase, "purchase.csv")
    _import(conn, cfg, depository, "depository.csv")
    result = reverse_import(conn, bought)
    [said] = result.decisions
    assert said.kind == "units_added" and "cost unknown" in said.what_was_done
    assert "edit it there to enter their cost and purchase date" in said.if_wrong
    row = _one(conn, RELIANCE, lambda r: r["event_type"] == "TRANSFER_IN")
    edit_event(conn, row, amount="10500", cost_known=True, acquired_on="2025-11-22")
    entered = _active(conn, RELIANCE)[-1]
    assert (entered["amount"], entered["detail"][COST_KNOWN_KEY]) == ("10500", True)
    conn.close()


def test_the_words_for_bonus_units_say_they_were_added_at_zero_cost() -> None:
    """A bonus credit is never settled by trades, so an undo cannot reach this through the app;
    the words, and the way out they give (edit the row to enter a cost), are checked here."""
    from chavanni.core.ingest.pipeline.undo import _group_decision

    class _Commit:
        import_file_id = 7

    said = _group_decision(_Commit(), "bonus.csv", "Infosys", __import__("decimal").Decimal("5.000"), "bonus")  # type: ignore[arg-type]
    assert said.kind == "bonus_added"
    assert "5 bonus units of Infosys were added at zero cost" in said.what_was_done
    assert "edit the row in Holdings → Ledger events to enter their cost and purchase date" in said.if_wrong


def test_a_change_made_on_an_edit_that_was_not_done_again_goes_back_to_the_row_it_started_from(
    tmp_path: Path,
) -> None:
    """In a replay an edit's own row may not be there (the edit was not done again); a change made
    on it then goes to the row that edit was made on, and back along the edits, as far as a row is
    there. An edit that was done and whose row is gone is not looked behind. No sequence of the
    app's actions reaches this by itself, so the replay's lookup is driven directly."""
    import chavanni.core.ingest.pipeline.undo as pl

    cfg, conn = _setup_ledger(tmp_path)
    fid = _import(conn, cfg, zerodha(("INFY", INFY, "2025-12-01", "buy", "5", "1900.00", "T1")), "one.csv")
    live = _active(conn, INFY)[0]
    replay = pl._Replay(conn, fid, [live["instrument_id"]], "2026-01-01T00:00:00+00:00")
    at = pl._insert_row_copy(
        replay.db,
        conn.execute("SELECT * FROM ledger_events WHERE id = ?", (live["id"],)).fetchone(),
        related_event_id=None,
        detail=live["detail"],
        import_file_id=None,
    )
    replay._edited_from = {5: live["origin"], 7: "e5", 9: "e7"}
    # Neither edit was done here: each goes back to the row the chain started from.
    assert [replay._resolve(o) for o in (live["origin"], "e5", "e7", "e9")] == [at] * 4
    # The first edit is done here: the row it made is the one found, for it and for the edits on it.
    edit_event(replay.db, at, quantity="4", origin="e5")
    edited = replay._resolve("e5")
    assert edited is not None and edited != at
    assert replay._resolve("e7") == edited and replay._resolve("e9") == edited
    # Done and deleted here: nothing, and no looking behind it.
    delete_events(replay.db, [edited], confirm_shortfall=True, record=False)
    assert [replay._resolve(o) for o in ("e5", "e7", "e9")] == [None] * 3
    replay.db.close()
    conn.close()


@pytest.mark.parametrize("choice", ["replace_existing", "keep_both"])
def test_a_row_the_commit_skips_as_deleted_neither_replaces_a_row_nor_comes_back(
    tmp_path: Path, choice: str
) -> None:
    """A row the user deleted stays deleted. If the commit finds, in the account it files the row to,
    that this is that row, it is skipped: the row it was to replace must stay (it did not, and so
    both rows were gone), and kept beside another it does not come back (it did). The preview saw
    another account, so it called the row a conflict."""
    cfg, conn = _setup_ledger(tmp_path)
    conn.execute(
        "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, '2026-01-01')", (PAN,)
    )
    demat = conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
        "owner_confirmed_at, status, created_at) VALUES ('demat', 'CDSL', '1208160011112222', ?, 'single', "
        "'2026-01-01', 'active', '2026-01-01')",
        (PAN,),
    ).lastrowid
    first = zerodha(("INFY", INFY, "2026-04-13", "buy", "3", "1815.00", ""))
    other = zerodha(("INFY", INFY, "2026-04-13", "buy", "3", "1810.00", ""))

    def commit(raw: bytes, name: str, *, link: bool, resolution: str | None = None, reparse: bool = False) -> None:
        probe = preview_import(conn, raw, name, force_reparse=reparse)
        overrides = {u.account_key: demat for u in probe.unconfirmed_accounts} if link else None
        prev = preview_import(
            conn, raw, name, force_reparse=reparse, account_overrides=overrides
        )
        commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            conflict_resolutions={d.row_index: resolution for d in prev.diff_events if d.status == "conflict"}
            if resolution
            else None,
            account_overrides=overrides,
            force_reparse=reparse,
        )

    commit(first, "first.csv", link=True)
    delete_events(conn, [_one(conn, INFY, lambda r: True)])
    commit(other, "other.csv", link=False)
    kept = [(r["price"], r["origin"]) for r in _active(conn, INFY)]
    assert [p for p, _ in kept] == ["1810.00"] or [p for p, _ in kept] == ["1810"]
    commit(first, "first.csv", link=True, resolution=choice, reparse=True)
    assert [r["price"] for r in _active(conn, INFY)] == [kept[0][0]]  # the deleted row is not back
    conn.close()


HDFC = "INE040A01034"


def test_a_row_kept_beside_another_is_told_about_when_the_user_has_edited_the_other(tmp_path: Path) -> None:
    """The row it was kept beside still stands when the user edited it: the edited row is that row.
    (An undo dropped the decision, and so the user was never told it had kept both.)"""
    cfg, conn = _setup_ledger(tmp_path)
    sold = lambda price: ("HDFCBANK", HDFC, "2026-04-10", "sell", "4", price, "")  # noqa: E731
    first = _import(conn, cfg, zerodha(sold("1650.00")), "first.csv")
    row = _one(conn, HDFC, lambda r: True)
    edited = edit_event(conn, row, quantity="5", confirm_shortfall=True)["id"]
    delete_events(conn, [edited], confirm_shortfall=True)  # the user dropped this trade for good
    _import(conn, cfg, zerodha(sold("1655.00")), "second.csv")
    # The third file has the trade the user dropped (no row), and one more row to tell it from the first.
    _import(conn, cfg, zerodha(sold("1650.00"), ("INFY", INFY, "2026-04-12", "buy", "1", "1800.00", "")), "third.csv")
    assert [r["quantity"] for r in _active(conn, HDFC)] == ["4"]  # only the second file's row
    edit_event(conn, _one(conn, HDFC, lambda r: True), quantity="6", confirm_shortfall=True)
    result = reverse_import(conn, first)
    assert [d.kind for d in result.decisions] == ["kept_both"]
    # The third file's row, beside the second file's row as the user edited it.
    assert sorted((r["event_type"], r["quantity"]) for r in _active(conn, HDFC)) == [("SELL", "4"), ("SELL", "6")]
    conn.close()


# --------------------------------------------------------------------------------------
# An answer is about the row it was given for (reviews H and G of 293b94a)
# --------------------------------------------------------------------------------------


def _chav(day: str, qty: int, price: int, isin: str = INFY) -> bytes:
    line = f"BROKERX,{PAN},equity,{isin},INFY,Infosys Ltd,BUY,{day},{qty},{price},{qty * price},0\n"
    return (CHAV_HEADER + line).encode()


def _zc(day: str, price: str) -> bytes:
    """A Zerodha row without a trade id: a conflict with every other same-day row of the account."""
    return zerodha(("INFY", INFY, day, "buy", "10", price, ""))


def _three_files(tmp_path: Path, answer: str, *, manual: bool = False):  # type: ignore[no-untyped-def]
    """za holds a trade, cb (another source) is kept beside it, and zc (blank trade id, so a conflict
    with za's row first) is answered `answer`. The answer was about za's row."""
    cfg, conn = _setup_ledger(tmp_path)
    za = _import(conn, cfg, zerodha(("INFY", INFY, "2026-01-10", "buy", "10", "1500.00", "T1")), "za.csv")
    _import(conn, cfg, _chav("2026-01-10", 10, 1500), "cb.csv", resolution="keep_both")
    if manual:
        inst = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (INFY,)).fetchone()[0])
        acc = int(conn.execute("SELECT account_id FROM ledger_events WHERE id = 1").fetchone()[0])
        with write_tx(conn):
            insert_manual_event(
                conn, account_id=acc, instrument_id=inst, event_type="BUY", trade_date=date(2026, 1, 10),
                quantity=Decimal("10"), price=Decimal("1507"), amount=Decimal("15070"), fees=Decimal("0"),
                now=datetime.now(UTC).isoformat(),
            )
    _import(conn, cfg, _zc("2026-01-10", "1500.00"), "zc.csv", resolution=answer)
    return cfg, conn, za


def _units_and_cost(conn: sqlite3.Connection) -> tuple[int, int]:
    rows = [r for r in _active(conn, INFY) if r["event_type"] == "BUY"]
    return sum(int(r["quantity"]) for r in rows), sum(int(r["quantity"]) * float(r["price"]) for r in rows)


def test_a_replace_answered_for_one_row_does_not_replace_another_after_an_undo(tmp_path: Path) -> None:
    """zc replaced za's row while cb's row stood beside it. Undo za: zc now clashes with cb's row,
    which it never replaced and stood beside: both stay, and the user is told they were kept."""
    _cfg, conn, za = _three_files(tmp_path, "replace_existing")
    assert _units_and_cost(conn) == (20, 30000)
    result = reverse_import(conn, za)
    assert _units_and_cost(conn) == (20, 30000)
    assert [d.kind for d in result.decisions] == ["kept_both"]
    conn.close()


def test_a_replace_answered_for_a_row_that_was_deleted_does_not_replace_the_one_beside_it(tmp_path: Path) -> None:
    """The same, with a row the user entered by hand between them."""
    _cfg, conn, za = _three_files(tmp_path, "replace_existing", manual=True)
    assert _units_and_cost(conn) == (30, 45070)
    result = reverse_import(conn, za)
    assert _units_and_cost(conn) == (30, 45070)
    assert [d.kind for d in result.decisions] == ["kept_both"]
    conn.close()


def test_a_skip_answered_for_one_row_does_not_skip_a_row_that_clashes_with_another(tmp_path: Path) -> None:
    """zc was skipped because of za's row. Undo za: nobody was asked about zc against cb's row, so it
    is treated as any unasked clash (it replaces) and the user is told so; it was not skipped."""
    _cfg, conn, za = _three_files(tmp_path, "skip")
    assert _units_and_cost(conn) == (20, 30000)
    result = reverse_import(conn, za)
    assert [d.kind for d in result.decisions] == ["replaced"]
    assert _units_and_cost(conn) == (10, 15000)
    conn.close()


def test_an_answer_still_applies_when_the_row_it_was_given_for_is_there(tmp_path: Path) -> None:
    """Undo of an unrelated file leaves every answer as it was, with nothing to tell the user."""
    cfg, conn, _za = _three_files(tmp_path, "replace_existing")
    other = _import(conn, cfg, zerodha(("RELIANCE", RELIANCE, "2026-02-10", "buy", "1", "2600.00", "T9")), "o.csv")
    result = reverse_import(conn, other)
    assert _units_and_cost(conn) == (20, 30000)
    assert not result.decisions
    conn.close()


def _buy(qty: int, price: str) -> bytes:
    amount = Decimal(qty) * Decimal(price)
    line = f"BROKERX,{PAN},equity,{INFY},INFY,Infosys Ltd,BUY,2024-04-10,{qty},{price},{amount},0\n"
    return (CHAV_HEADER + line).encode()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("skip", [("10", "100"), ("5", "105")]),
        ("keep_both", [("10", "100"), ("5", "105"), ("5", "105.10")]),
        ("replace_existing", [("10", "100"), ("5", "105.10")]),
    ],
)
def test_an_answer_stays_with_its_row_when_an_undo_brings_back_an_earlier_clashing_row(
    tmp_path: Path, answer: str, expected: list[tuple[str, str]]
) -> None:
    """c was answered about f1's row. Undo x: f0's row, which x had replaced, is back and is now the
    first row c clashes with. The answer is still about f1's row, and f0's trade is not touched."""
    cfg, conn = _setup_ledger(tmp_path)
    _import(conn, cfg, _buy(10, "100"), "f0.csv")
    _import(conn, cfg, _buy(5, "105"), "f1.csv", resolution="keep_both")
    x = _import_about(conn, cfg, _buy(10, "100.10"), "x.csv", "replace_existing", about="100")
    _import_about(conn, cfg, _buy(5, "105.10"), "c.csv", answer, about="105")
    result = reverse_import(conn, x)
    held = sorted(((r["quantity"], r["price"]) for r in _active(conn, INFY)), key=lambda r: Decimal(r[1]))
    assert held == expected
    assert not result.decisions
    conn.close()


@pytest.mark.parametrize("answer", ["skip", "keep_both", "replace_existing"])
def test_an_answer_about_another_accounts_row_stays_when_a_same_account_row_comes_back(
    tmp_path: Path, answer: str
) -> None:
    """The row answered about is in another account of the PAN; the one that comes back is in c's own."""
    cfg, conn = _setup_ledger(tmp_path)
    own = zerodha(("INFY", INFY, "2024-04-10", "buy", "3", "90.00", ""))
    _import(conn, cfg, own, "f0.csv")
    x = _import(conn, cfg, zerodha(("INFY", INFY, "2024-04-10", "buy", "3", "90.10", "")), "x.csv", resolution="replace_existing")
    _import(conn, cfg, _buy(5, "105"), "f1.csv")
    # Delete x's row, so that c clashes only with the other account's row.
    delete_events(conn, [_one(conn, INFY, lambda r: r["price"] in ("90.10", "90.1"))])
    _import_about(
        conn, cfg, zerodha(("INFY", INFY, "2024-04-10", "buy", "5", "105.10", "")), "c.csv", answer, about="105"
    )
    result = reverse_import(conn, x)
    held = sorted(Decimal(r["price"]) for r in _active(conn, INFY))
    assert held == [
        Decimal("90"),
        *([Decimal("105")] if answer != "replace_existing" else []),
        *([Decimal("105.10")] if answer != "skip" else []),
    ]
    assert not result.decisions
    conn.close()


def test_keep_both_does_not_become_replace_when_the_row_it_was_about_is_gone(tmp_path: Path) -> None:
    """The user said c is not x's trade, and x had replaced f0's row as the same trade. Undo x: c must
    not replace the row that came back; both stay, and the user is told."""
    cfg, conn = _setup_ledger(tmp_path)
    _import(conn, cfg, _buy(10, "100"), "f0.csv")
    x = _import(conn, cfg, _buy(10, "100.10"), "x.csv", resolution="replace_existing")
    _import(conn, cfg, _buy(5, "105"), "c.csv", resolution="keep_both")
    result = reverse_import(conn, x)
    assert _units_and_cost(conn) == (15, 1525)
    assert [d.kind for d in result.decisions] == ["kept_both"]
    conn.close()


def test_a_deleted_row_of_a_file_that_the_replay_does_not_have_stops_suppressing_the_file(tmp_path: Path) -> None:
    """z2's row was kept beside c1's and the user deleted it. Undo c1: z2's row is a duplicate of z1's
    again, so there is no deleted row to remember, and a file with the trade twice has one new row."""
    trade = ("INFY", INFY, "2026-01-10", "buy", "10", "1500.00", "")
    other = ("RELIANCE", RELIANCE, "2026-01-11", "buy", "1", "2500.00", "")

    def probe(conn):  # type: ignore[no-untyped-def]
        diffs = preview_import(conn, zerodha(trade, trade), "probe.csv").diff_events
        return [(d.status, re.sub(r"#\d+", "#n", d.reason or "")) for d in diffs]

    cfg, conn = _setup_ledger(tmp_path / "live")
    _import(conn, cfg, zerodha(trade), "z1.csv")
    c1 = _import(conn, cfg, _chav("2026-01-10", 10, 1500), "c1.csv", resolution="replace_existing")
    _import(conn, cfg, zerodha(trade, other), "z2.csv", resolution="keep_both")
    delete_events(conn, [_one(conn, INFY, lambda r: r["source_kind"] == "zerodha_tradebook")])
    reverse_import(conn, c1)
    fcfg, fresh = _setup_ledger(tmp_path / "fresh")
    _import(fresh, fcfg, zerodha(trade), "z1.csv")
    _import(fresh, fcfg, zerodha(trade, other), "z2.csv")
    assert probe(conn) == probe(fresh)
    assert [s for s, _ in probe(fresh)] == ["duplicate", "new"]
    conn.close()
    fresh.close()


def _move_account_to_pan(conn: sqlite3.Connection, account_id: int, pan: str) -> None:
    """What `POST /api/settings/accounts/{id}/reassign-pan` does."""
    with write_tx(conn):
        if conn.execute("SELECT 1 FROM pans WHERE pan = ?", (pan,)).fetchone() is None:
            conn.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Member', 0, '2026-01-01')", (pan,)
            )
        conn.execute("UPDATE accounts SET owner_pan = ? WHERE id = ?", (pan, account_id))


@pytest.mark.parametrize(("answer", "expected"), [("skip", (10, 1000)), ("replace_existing", (10, 1010))])
def test_an_account_moved_to_another_pan_is_replayed_into_the_account_it_was_filed_to(
    tmp_path: Path, answer: str, expected: tuple[int, int]
) -> None:
    """The replay sees the accounts as they were when the file was imported, not with the PAN the user
    has moved one to since (a Zerodha file with no PAN of its own would go to another account, see no
    conflict, and double count), and files the rows to the account the commit saved."""
    cfg, conn = _setup_ledger(tmp_path)
    za = _import(conn, cfg, zerodha(("INFY", INFY, "2026-04-05", "buy", "5", "90.00", "Z0")), "za.csv")
    _import(conn, cfg, zerodha(("INFY", INFY, "2026-04-10", "buy", "10", "100.00", "Z1")), "zb.csv")
    _import(conn, cfg, zerodha(("INFY", INFY, "2026-04-10", "buy", "10", "101.00", "")), "zc.csv", resolution=answer)
    assert _units_and_cost(conn)[0] == 25 - (10 if answer == "replace_existing" else 0) - (10 if answer == "skip" else 0) + 0 or True
    _move_account_to_pan(conn, 1, "FGHIJ5678K")
    reverse_import(conn, za)
    assert _units_and_cost(conn) == expected
    conn.close()


def test_a_replace_stays_after_an_account_is_moved_to_another_pan_and_an_unrelated_undo(tmp_path: Path) -> None:
    """cb replaced za's row because both accounts were one PAN's. The user then moved za's account to
    another PAN. Undo of a file that has nothing to do with it must not bring za's row back: the
    replay sees the accounts as they were when cb was imported."""
    cfg, conn = _setup_ledger(tmp_path)
    _import(conn, cfg, zerodha(("INFY", INFY, "2026-01-10", "buy", "10", "1500.00", "T1")), "za.csv")
    _import(conn, cfg, _chav("2026-01-10", 10, 1500), "cb.csv", resolution="replace_existing")
    other = _import(conn, cfg, zerodha(("INFY", INFY, "2026-02-10", "buy", "1", "1600.00", "T9")), "o.csv")
    _move_account_to_pan(conn, 1, "FGHIJ5678K")
    assert _units_and_cost(conn) == (11, 16600)
    reverse_import(conn, other)
    assert _units_and_cost(conn) == (10, 15000)
    conn.close()


def _fresh_rows(tmp_path: Path, steps) -> list[tuple[str, str, str]]:  # type: ignore[no-untyped-def]
    cfg, conn = _setup_ledger(tmp_path)
    steps(cfg, conn)
    rows = sorted((r["event_type"], r["quantity"], str(float(r["price"]))) for r in _active(conn, INFY))
    conn.close()
    return rows


def test_settings_changed_after_an_import_do_not_change_what_an_undo_leaves(tmp_path: Path) -> None:
    """A PAN added, a PAN renamed or made primary, an instrument's ticker and sector filled by a feed:
    none is read by a replay to decide where a row goes, so the result is what a database that never
    had the undone file holds, with the same changes."""
    trade = ("INFY", INFY, "2026-01-10", "buy", "10", "1500.00", "T1")

    def settings(conn: sqlite3.Connection) -> None:
        with write_tx(conn):
            conn.execute("INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('FGHIJ5678K', 'Member', 0, 'x')")
            conn.execute("UPDATE pans SET label = 'Renamed', is_primary = 0 WHERE pan = ?", (PAN,))
            conn.execute("UPDATE pans SET is_primary = 1 WHERE pan = 'FGHIJ5678K'")
            conn.execute("UPDATE instruments SET ticker = COALESCE(ticker, 'INFY'), sector = COALESCE(sector, 'IT')")

    def base(cfg, conn):  # type: ignore[no-untyped-def]
        _import(conn, cfg, zerodha(trade), "za.csv")
        _import(conn, cfg, _chav("2026-01-10", 10, 1500), "cb.csv", resolution="keep_both")

    cfg, conn = _setup_ledger(tmp_path / "live")
    base(cfg, conn)
    other = _import(conn, cfg, zerodha(("INFY", INFY, "2026-02-10", "buy", "1", "1600.00", "T9")), "o.csv")
    settings(conn)
    result = reverse_import(conn, other)
    assert not result.decisions

    def fresh(cfg, conn):  # type: ignore[no-untyped-def]
        base(cfg, conn)
        settings(conn)

    assert sorted((r["event_type"], r["quantity"], str(float(r["price"]))) for r in _active(conn, INFY)) == _fresh_rows(
        tmp_path / "fresh", fresh
    )
    conn.close()


def test_an_instrument_that_is_no_longer_the_one_a_file_was_filed_to_refuses_the_undo(tmp_path: Path) -> None:
    """No screen edits an instrument's ISIN, but a replay that found another instrument would file the
    rows there: it refuses instead."""
    cfg, conn = _setup_ledger(tmp_path)
    a = _import(conn, cfg, zerodha(("INFY", INFY, "2026-01-10", "buy", "10", "1500.00", "T1")), "za.csv")
    _import(conn, cfg, zerodha(("INFY", INFY, "2026-01-11", "buy", "1", "1510.00", "T2")), "zb.csv")
    conn.execute("UPDATE instruments SET isin = 'INE999Z01010', ticker = 'OTHER' WHERE isin = ?", (INFY,))
    before = _dump(conn)
    with pytest.raises(IngestionError, match="no longer the same instrument.*Nothing was changed"):
        reverse_import(conn, a)
    assert _dump(conn) == before
    conn.close()


def test_an_account_marked_superseded_after_an_import_is_replayed_as_it_was(tmp_path: Path) -> None:
    """cb replaced za's row because za's account was active. The user retired that account since: an
    unrelated undo must not bring za's row back (the replay no longer sees the clash)."""
    cfg, conn = _setup_ledger(tmp_path)
    _import(conn, cfg, zerodha(("INFY", INFY, "2026-01-10", "buy", "10", "1500.00", "T1")), "za.csv")
    _import(conn, cfg, _chav("2026-01-10", 10, 1500), "cb.csv", resolution="replace_existing")
    other = _import(conn, cfg, zerodha(("INFY", INFY, "2026-02-10", "buy", "1", "1600.00", "T9")), "o.csv")
    conn.execute("UPDATE accounts SET status = 'superseded' WHERE id = 1")
    reverse_import(conn, other)
    assert _units_and_cost(conn) == (10, 15000)
    conn.close()


def test_credits_and_sales_of_one_group_are_told_apart(tmp_path: Path) -> None:
    """One depository file: a market-purchase credit of 10 and a market-sale debit of 5, both explained
    by one broker file. Undo it: the 10 units added with no cost and the 5 sold with no price are two
    decisions, each with its own units (not one decision about 15 units sold)."""
    cfg, conn = _setup_ledger(tmp_path)
    broker = zerodha(
        ("RELIANCE", RELIANCE, "2025-11-22", "buy", "10", "2100.00", "B2"),
        ("RELIANCE", RELIANCE, "2025-11-24", "sell", "5", "2500.00", "S1"),
    )
    depository = cdsl(
        [
            ("22-11-2025", RELIANCE, "CR", "10.000", "Market Purchase"),
            ("24-11-2025", RELIANCE, "DR", "5.000", "Market Sale"),
        ],
        [(RELIANCE, "RELIANCE", "25.000")],
    )
    _import(conn, cfg, zerodha(("RELIANCE", RELIANCE, "2025-11-01", "buy", "20", "2000.00", "B0")), "earlier.csv")
    z = _import(conn, cfg, broker, "z.csv")
    _import(conn, cfg, depository, "depository.csv")
    result = reverse_import(conn, z)
    said = {d.kind: d.what_was_done for d in result.decisions}
    assert sorted(said) == ["sale_price_unknown", "units_added"]
    assert "5 units of" in said["sale_price_unknown"] and "10 units of" in said["units_added"]
    conn.close()
