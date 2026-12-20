"""Issue #138 batch 8 review round 2: choices only, link isolation, archive and ISIN."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from casparser.enums import TransactionType

from ca_world import PAN_A, World
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.account_links import account_links, set_account_link
from chavanni.core.ledger.corporate_actions import create_action, delete_action, parse_draft
from chavanni.core.ledger.engine import compute_reconcile, load_ledger, replay_lots
from chavanni.core.ledger.isin_history import resolve_isin_id
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.tax.gains import realized_gains
from fix122c_helpers import PAN, SUMMARY_ISIN, setup, summary_cas_model
from test_fix122d import cas_spec
from test_issue138_leftovers_8 import (
    FY,
    D,
    _app_import,
    _detailed,
    _fund_summary,
    _tradebook_file,
)

TODAY = date(2026, 12, 18)


def _broker_folio_ids(ledger) -> tuple[int, dict[str, int], int]:
    broker = next(
        a.id
        for a in ledger.accounts.values()
        if a.kind == "broker" or (a.kind == "demat" and a.institution == "Zerodha")
    )
    folios = {
        a.external_id: a.id
        for a in ledger.accounts.values()
        if a.kind == "mf_folio"
    }
    inst = next(i.id for i in ledger.instruments.values() if i.isin == SUMMARY_ISIN)
    return broker, folios, inst


def _choose(conn, broker: int, folio: int, inst: int) -> None:
    set_account_link(conn, broker, folio, instrument_id=inst)


def test_review2_new1_two_folios_same_purchase_never_auto_linked_and_asks(tmp_path: Path):
    first = _detailed(
        [("2025-06-02", TransactionType.PURCHASE, 100, 1000)],
        close=100,
        statement="2025-06-30",
        folio="111/1",
    )
    second = _detailed(
        [
            ("2025-05-10", TransactionType.PURCHASE, 50, 250),
            ("2025-06-02", TransactionType.PURCHASE, 100, 1000),
        ],
        close=150,
        statement="2025-06-30",
        folio="333/3",
    )
    trade = {
        "raw": _tradebook_file(
            [
                ("PPFAS", SUMMARY_ISIN, "2025-06-02", "buy", "100", "10.00", "T1"),
                ("PPFAS", SUMMARY_ISIN, "2025-10-10", "sell", "30", "12.00", "T2"),
            ]
        ),
        "name": "tradebook.csv",
    }
    cases = [
        ([(0, False), (1, True), (2, False)], D("250")),
        ([(0, False), (2, False), (1, True)], D("250")),
        ([(1, True), (0, False), (2, False)], D("150")),
        ([(1, True), (2, False), (0, False)], D("150")),
    ]
    specs = [first, second, trade]
    for idx, (order, expected_units) in enumerate(cases):
        cfg, conn = setup(tmp_path / f"n1_{idx}")
        for spec_idx, include_conflicts in order:
            _app_import(conn, cfg, specs[spec_idx], include_conflicts=include_conflicts)
        ledger = load_ledger(conn)
        assert ledger.folio_links == {}
        units, _cost, unmatched, _rep = _fund_summary(conn)
        assert units == expected_units, (idx, units)
        assert [u.units for u in unmatched] == [D("30")], (idx, unmatched)
        health = build_data_health(ledger, conn, cfg, pan=PAN, today=TODAY)
        items = [i for i in health["items"] if i["code"] == "folio_link_unverified"]
        assert items, (idx, health["items"])
        text = " ".join(str(i.get("explanation") or "") + " " + str(i.get("detail") or "") for i in items)
        assert "111/1" in text and "333/3" in text, (idx, text)
        assert "Nothing is linked" in text
        conn.close()


def test_review2_new2_hand_purchase_contradicts_chosen_folio(tmp_path: Path):
    det = _detailed(
        [("2025-06-02", TransactionType.PURCHASE, 100, 1000)],
        close=100,
        statement="2025-09-30",
        folio="111/1",
    )
    tb = {
        "raw": _tradebook_file(
            [("PPFAS", SUMMARY_ISIN, "2025-06-02", "buy", "100", "10.00", "T1")]
        ),
        "name": "tb.csv",
    }
    summ = cas_spec(
        "sum-n2",
        summary_cas_model(
            "2025-11-30",
            [{"folio": "111/1", "schemes": [{"close": 200, "cost": 2000, "isin": SUMMARY_ISIN}]}],
        ),
    )
    w = World(tmp_path)
    try:
        _app_import(w.conn, w.cfg, det)
        _app_import(w.conn, w.cfg, tb)
        ledger = load_ledger(w.conn)
        broker, folios, inst = _broker_folio_ids(ledger)
        w.event(broker, inst, "BUY", "2025-08-05", "100", "1100")
        _app_import(w.conn, w.cfg, summ)
        # Without a choice this is exactly main's 300 units with a non-match reconcile row.
        units, _cost, _unmatched, _rep = _fund_summary(w.conn)
        assert units == D("300")
        no_choice_rows = [
            r
            for r in compute_reconcile(load_ledger(w.conn))
            if r.isin == SUMMARY_ISIN
        ]
        assert next(r for r in no_choice_rows if "111/1" in r.account_label).status != "match"
        _choose(w.conn, broker, folios["111/1"], inst)
        ledger = load_ledger(w.conn)
        assert account_links(ledger).folio_choice_blocked(broker, inst)
        units, _cost, _unmatched, _rep = _fund_summary(w.conn)
        assert units == D("300")
        rows = [r for r in __import__("chavanni.core.ledger.engine", fromlist=["compute_reconcile"]).compute_reconcile(ledger) if r.isin == SUMMARY_ISIN]
        folio_row = next(r for r in rows if "111/1" in r.account_label)
        assert folio_row.status != "match"
        health = build_data_health(ledger, w.conn, w.cfg, pan=PAN, today=TODAY)
        blocked = [
            i
            for i in health["items"]
            if i["code"] == "folio_link_unverified" and "blocked" in (i.get("detail") or "")
        ]
        assert blocked and "detailed statement period" in (blocked[0]["explanation"] or "")
    finally:
        w.conn.close()


def _world_three_accounts(tmp_path: Path, reverse_events: bool = False):
    w = World(tmp_path)
    broker1 = w.account(PAN_A, "Z001")
    broker2 = w.account(PAN_A, "Z002")
    folio = w.account(PAN_A, "111/1")
    with write_tx(w.conn):
        for aid, kind, inst_name in (
            (broker1, "broker", "Zerodha"),
            (broker2, "broker", "Groww"),
            (folio, "mf_folio", "Test AMC"),
        ):
            w.conn.execute(
                "UPDATE accounts SET kind = ?, institution = ?, external_id = ? WHERE id = ?",
                (kind, inst_name, w.conn.execute("SELECT external_id FROM accounts WHERE id = ?", (aid,)).fetchone()[0], aid),
            )
    inst = w.instrument("mutual_fund", "Fund X", SUMMARY_ISIN)
    return w, broker1, broker2, folio, inst


def test_review2_new3_chosen_folio_does_not_mix_with_unlinked_broker(tmp_path: Path):
    # (a) unlinked broker's sale cannot take the chosen folio's units.
    for rev in (False, True):
        w, b1, b2, folio, inst = _world_three_accounts(tmp_path / f"a{rev}", rev)
        try:
            events = [
                (folio, "BUY", "2025-01-01", "100", "1000"),
                (b1, "BUY", "2025-01-02", "5", "50"),
                (b2, "SELL", "2025-06-01", "30", "360"),
            ]
            for aid, kind, day, qty, amt in reversed(events) if rev else events:
                w.event(aid, inst, kind, day, qty, amt)
            _choose(w.conn, b1, folio, inst)
            ledger = load_ledger(w.conn)
            rep = replay_lots(ledger)
            folio_units = sum(
                lot.remaining_units for lot in rep.open_lots if lot.account_id == folio and lot.instrument_id == inst
            )
            assert folio_units == D("100")
            assert {(u.account_id, u.units) for u in rep.unmatched_disposals} == {(b2, D("30"))}
        finally:
            w.conn.close()

    # (b) folio redemption cannot take the unlinked broker's units.
    for rev in (False, True):
        w, b1, b2, folio, inst = _world_three_accounts(tmp_path / f"b{rev}", rev)
        try:
            events = [
                (folio, "BUY", "2025-01-01", "10", "100"),
                (b1, "BUY", "2025-01-02", "5", "50"),
                (b2, "BUY", "2025-01-03", "40", "400"),
                (folio, "REDEMPTION", "2025-03-01", "30", "360"),
            ]
            for aid, kind, day, qty, amt in reversed(events) if rev else events:
                w.event(aid, inst, kind, day, qty, amt)
            _choose(w.conn, b1, folio, inst)
            ledger = load_ledger(w.conn)
            rep = replay_lots(ledger)
            b2_units = sum(
                lot.remaining_units for lot in rep.open_lots if lot.account_id == b2 and lot.instrument_id == inst
            )
            assert b2_units == D("40")
            assert {(u.account_id, u.units) for u in rep.unmatched_disposals} == {(folio, D("15"))}
        finally:
            w.conn.close()


def test_review2_new4_archive_roundtrip_both_kinds_and_damaged_link_reasons(tmp_path: Path):
    w, b1, _b2, folio, inst = _world_three_accounts(tmp_path / "arch")
    demat = w.account(PAN_A, "D001")
    with write_tx(w.conn):
        w.conn.execute(
            "UPDATE accounts SET kind = 'demat', institution = 'CDSL', external_id = 'D001' WHERE id = ?",
            (demat,),
        )
    w.event(folio, inst, "BUY", "2025-01-01", "100", "1000")
    long_order = "9" * 50
    w.event(b1, inst, "BUY", "2025-02-01", "10", "110", detail={"order_id": long_order})
    set_account_link(w.conn, b1, demat)
    set_account_link(w.conn, b1, folio, instrument_id=inst)
    archive = export_ledger_archive(w.conn)
    w.conn.close()

    cfg2, conn2 = setup(tmp_path / "dst")
    prev = preview_import(conn2, archive, "ledger.zip")
    commit_import(conn2, cfg2, prev, archive)
    rows = [tuple(r) for r in conn2.execute("SELECT account_id, target_kind, instrument_id, holds_in_account_id FROM account_links ORDER BY target_kind")]
    assert rows == [
        (b1, "demat", None, demat),
        (b1, "folio", inst, folio),
    ]
    ledger2 = load_ledger(conn2)
    assert account_links(ledger2).demat_of(b1) == demat
    assert account_links(ledger2).folio_of(b1, inst) == folio
    restored = next(
        ev for ev in ledger2.events if ev.account_id == b1 and ev.event_type == "BUY"
    )
    assert restored.detail["order_id"] == long_order
    conn2.close()

    # Damaged folio and demat link rows are each refused for their own reason.
    def mutate(edit, filename="account_links.csv"):
        zin = zipfile.ZipFile(io.BytesIO(archive))
        out = io.BytesIO()
        zout = zipfile.ZipFile(out, "w")
        for name in zin.namelist():
            data = zin.read(name)
            if name == filename:
                rows2 = list(csv.reader(io.StringIO(data.decode())))
                edit(rows2)
                buf = io.StringIO()
                csv.writer(buf).writerows(rows2)
                data = buf.getvalue().encode()
            zout.writestr(name, data)
        zout.close()
        return out.getvalue()

    def field(row_kind: str, col: str, value: str):
        def edit(rows):
            idx = rows[0].index("target_kind")
            col_idx = rows[0].index(col)
            target_row = next(r for r in rows[1:] if r[idx] == row_kind)
            target_row[col_idx] = value
        return edit

    def add_duplicate_folio(rows):
        header = rows[0]
        target = next(r for r in rows[1:] if r[header.index("target_kind")] == "folio")
        copy_row = list(target)
        copy_row[header.index("id")] = "999"
        rows.append(copy_row)

    cases = [
        (field("folio", "instrument_id", ""), "mutual fund instrument"),
        (field("folio", "instrument_id", "999999"), "mutual fund instrument"),
        (field("folio", "holds_in_account_id", str(demat)), "point to a fund folio"),
        (field("folio", "holds_in_account_id", "999999"), "unknown demat or fund folio"),
        (field("demat", "instrument_id", str(inst)), "must not name an instrument"),
        (field("folio", "account_id", str(folio)), "broker account"),
        (add_duplicate_folio, "same fund twice"),
    ]
    for idx, (edit, message) in enumerate(cases):
        data = mutate(edit)
        cfg3, conn3 = setup(tmp_path / f"bad{idx}")
        with pytest.raises(IngestionError, match=message):
            preview_import(conn3, data, "bad.zip")
        assert conn3.execute("SELECT count(*) FROM account_links").fetchone()[0] == 0
        conn3.close()


def test_review2_new5_isin_change_choice_canonical_and_undo(tmp_path: Path):
    w, broker, _b2, f1, inst = _world_three_accounts(tmp_path / "isin")
    with write_tx(w.conn):
        f2 = int(
            w.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('mf_folio', 'Test AMC', '222/2', ?, '2026-01-01')",
                (PAN_A,),
            ).lastrowid
        )
    w.event(f1, inst, "BUY", "2025-01-01", "100", "1000")
    w.event(f2, inst, "BUY", "2025-05-05", "80", "400")
    w.event(broker, inst, "SELL", "2025-06-01", "30", "360")
    _choose(w.conn, broker, f1, inst)
    ledger = load_ledger(w.conn)
    (row,) = realized_gains(ledger, FY, PAN_A).rows
    assert row.gain == D("60.00")

    action_id = create_action(
        w.conn,
        parse_draft(
            instrument_id=inst,
            action_kind="ISIN_CHANGE",
            ex_date="2025-06-15",
            new_isin="INF000Z01999",
        ),
    )
    new_inst = resolve_isin_id(w.conn, "INF000Z01999")
    ledger = load_ledger(w.conn)
    assert account_links(ledger).folio_of(broker, new_inst) == f1
    assert realized_gains(ledger, FY, PAN_A).rows[0].gain == D("60.00")

    _choose(w.conn, broker, f2, new_inst)
    ledger = load_ledger(w.conn)
    assert account_links(ledger).folio_of(broker, new_inst) == f2
    assert realized_gains(ledger, FY, PAN_A).rows[0].gain == D("210.00")
    assert len(ledger.folio_links) == 1

    set_account_link(w.conn, broker, None, target_kind="folio", instrument_id=new_inst)
    ledger = load_ledger(w.conn)
    assert ledger.folio_links == {}
    assert all(
        r is None or r[0] != broker
        for r in w.conn.execute("SELECT account_id FROM account_links WHERE target_kind='folio'")
    )

    # Undo the ISIN change; changing and clearing still work on the old fund.
    delete_action(w.conn, action_id)
    _choose(w.conn, broker, f2, inst)
    ledger = load_ledger(w.conn)
    assert account_links(ledger).folio_of(broker, inst) == f2
    set_account_link(w.conn, broker, None, target_kind="folio", instrument_id=inst)
    ledger = load_ledger(w.conn)
    assert ledger.folio_links == {}

    # A choice made before the ISIN change still works after the change and its undo.
    _choose(w.conn, broker, f1, inst)
    action2 = create_action(
        w.conn,
        parse_draft(
            instrument_id=inst,
            action_kind="ISIN_CHANGE",
            ex_date="2025-06-15",
            new_isin="INF000Z01999",
        ),
    )
    ledger = load_ledger(w.conn)
    assert account_links(ledger).folio_of(broker, new_inst) == f1
    delete_action(w.conn, action2)
    ledger = load_ledger(w.conn)
    assert account_links(ledger).folio_of(broker, inst) == f1
    w.conn.close()


def test_review2_note_outside_folio_refused_and_blocked_item_own(tmp_path: Path):
    w, broker, _b2, folio, inst = _world_three_accounts(tmp_path / "outside")
    try:
        with w.client() as client:
            r = client.put(
                f"/api/settings/accounts/{broker}/link",
                json={
                    "holds_in_account_id": "outside",
                    "target_kind": "folio",
                    "instrument_id": inst,
                },
                headers={"Origin": "https://localhost"},
            )
            assert r.status_code == 400, r.text
            assert "outside" in r.json()["detail"] and "folio" in r.json()["detail"]
        assert w.conn.execute("SELECT count(*) FROM account_links").fetchone()[0] == 0

        # A blocked choice has its own item even when a sale item is also present.
        w.event(folio, inst, "BUY", "2025-01-01", "100", "1000")
        w.event(broker, inst, "SELL", "2025-03-01", "30", "360")
        _choose(w.conn, broker, folio, inst)
        demat = w.account(PAN_A, "D001")
        with write_tx(w.conn):
            w.conn.execute(
                "UPDATE accounts SET kind = 'demat', institution = 'CDSL', external_id = 'D001' WHERE id = ?",
                (demat,),
            )
        w.event(demat, inst, "BUY", "2025-01-05", "5", "50", detail={"cdsl_depository_txn": True})
        ledger = load_ledger(w.conn)
        health = build_data_health(ledger, w.conn, w.cfg, pan=PAN_A, today=TODAY)
        blocked = [
            i for i in health["items"]
            if i["code"] == "folio_link_unverified"
            and (i.get("detail") or "").endswith("(blocked by demat data)")
        ]
        assert blocked
        assert account_links(ledger).folio_of(broker, inst) is None
    finally:
        w.conn.close()


def def_timed_raw(rows):
    header = (
        "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,"
        "trade_id,order_id,order_execution_time\n"
    )
    lines = []
    for sym, isin, day, exch, side, qty, price, tid, oid, otime in rows:
        lines.append(
            f"{sym},{isin},{day},{exch},EQ,EQ,{side},false,{qty},{price},{tid},{oid},{otime}\n"
        )
    return header.encode() + "".join(lines).encode()


def test_reviewB2a_untimed_rows_before_timed_without_hiding_times(tmp_path: Path):
    isin = "INE002A01018"
    timed = [
        ("RELIANCE", isin, "2024-01-10", "BSE", "buy", "10", "200.00", "", "1700000000100", "2024-01-10T09:30:00"),
        ("RELIANCE", isin, "2024-01-10", "NSE", "buy", "10", "100.00", "", "1100000000900", "2024-01-10T14:00:00"),
        ("RELIANCE", isin, "2024-01-10", "NSE", "buy", "5", "150.00", "", "", ""),
    ]
    sells = [
        ("RELIANCE", isin, "2024-03-01", "NSE", "sell", "10", "300.00", "S1", "1", "2024-03-01T10:00:00"),
        ("RELIANCE", isin, "2024-04-10", "NSE", "sell", "10", "300.00", "S2", "2", "2024-04-10T10:00:00"),
    ]
    for pos in range(3):
        for reverse in (False, True):
            rows = list(timed)
            untimed = rows.pop(2)
            rows.insert(pos, untimed)
            raw = def_timed_raw(rows + (list(reversed(sells)) if reverse else sells))
            cfg, conn = setup(tmp_path / f"t{pos}{reverse}")
            _app_import(conn, cfg, {"raw": raw, "name": "tb.csv"})
            rep = replay_lots(load_ledger(conn))
            closed = sorted(
                (m.sell_date, m.cost_amount)
                for m in rep.closed_matches
                if m.sell_event_type == "SELL" and m.units > 0
            )
            # One match per sale (the untimed 5 @ 150, then 5 @ 200 = 1,750; next 1,500).
            by_date = {}
            for d, cost in closed:
                by_date[d] = by_date.get(d, D(0)) + cost
            assert by_date == {date(2024, 3, 1): D("1750.00"), date(2024, 4, 10): D("1500.00")}, (pos, reverse, closed)
            conn.close()

    # Without the untimed row, the 09:30 purchase is used before the 14:00 purchase.
    raw = def_timed_raw(timed[:2] + sells)
    cfg, conn = setup(tmp_path / "notime")
    _app_import(conn, cfg, {"raw": raw, "name": "tb.csv"})
    rep = replay_lots(load_ledger(conn))
    by_date = {}
    for m in rep.closed_matches:
        if m.sell_event_type == "SELL" and m.units > 0:
            by_date[m.sell_date] = by_date.get(m.sell_date, D(0)) + m.cost_amount
    assert by_date == {date(2024, 3, 1): D("2000.00"), date(2024, 4, 10): D("1000.00")}
    conn.close()

    # Intraday: the 09:30 purchase is matched before the 14:00 one even with an untimed sell.
    intraday = [
        ("RELIANCE", isin, "2024-01-10", "BSE", "buy", "10", "200.00", "", "1700000000100", "2024-01-10T09:30:00"),
        ("RELIANCE", isin, "2024-01-10", "NSE", "buy", "10", "100.00", "", "1100000000900", "2024-01-10T14:00:00"),
        ("RELIANCE", isin, "2024-01-10", "NSE", "sell", "10", "300.00", "", "", ""),
    ]
    cfg, conn = setup(tmp_path / "intraday")
    _app_import(conn, cfg, {"raw": def_timed_raw(intraday), "name": "tb.csv"})
    report = realized_gains(load_ledger(conn), "2023-24", PAN)
    assert report.speculative_gain == D("1000.00")
    conn.close()


def test_reviewB2a_random_same_day_order_invariant_and_timed_respected():
    import random

    from test_unknown_date_order import Book

    rng = random.Random(138)
    for seed in range(12):
        times = ["09:30:00", "10:15:00", "11:00:00", "14:00:00", "15:30:00", "09:45:00"]
        rng.shuffle(times)
        timed_prices: list[tuple[int, Decimal]] = []
        buy_specs = []
        timed_count = 6 if seed % 2 == 0 else 4
        for i in range(10):
            price = D(100 + i * 7)
            detail = {}
            if i < timed_count:
                t = times[i]
                detail["order_execution_time"] = t
                seconds = int(t[:2]) * 3600 + int(t[3:5]) * 60
                timed_prices.append((seconds, price))
            buy_specs.append((price, detail))
        b = Book()
        acc = b.account("A1")
        inst = b.instrument()
        for price, detail in buy_specs:
            b.event("BUY", "2024-01-10", "1", str(price), acc=acc, inst=inst, price=str(price), detail=detail)
        b.event("SELL", "2024-02-01", "10", "10000", acc=acc, inst=inst, price="1000")
        base = b.ledger()
        expected = None
        for _ in range(50):
            shuffled = list(base.events)
            rng.shuffle(shuffled)
            led = base
            led.events = shuffled
            led.memo.clear()
            rep = replay_lots(led)
            seq = [(m.units, m.cost_amount) for m in rep.closed_matches if m.sell_event_type == "SELL"]
            if expected is None:
                expected = seq
            assert seq == expected, (seed, seq, expected)
            # The cost slices appear in the order of their timed purchases.
            ordered_times = [seconds for seconds, _ in sorted(timed_prices)]
            pos_by_price = {}
            for idx, (m_units, m_cost) in enumerate(seq):
                unit_cost = m_cost / m_units if m_units else D(0)
                pos_by_price.setdefault(unit_cost, idx)
            timed_sequence = []
            for seconds in ordered_times:
                for seconds0, price in timed_prices:
                    if seconds0 == seconds:
                        timed_sequence.append(price)
                        break
            positions = [pos_by_price[p] for p in timed_sequence if p in pos_by_price]
            assert positions == sorted(positions), (seed, timed_prices, positions, seq)


def test_reviewB2b_reconcile_recorded_trades_between_statement_dates_match(tmp_path: Path):
    from casparser.enums import FileType

    from fix122c_helpers import demat_cas_model, zerodha_file
    from test_fix122d import cas_spec
    from test_isin_review3_fixes import _cdsl, _import

    def dem_cas(day, client, qty, file_type, dp):
        return cas_spec(
            f"r2-{day}-{client}",
            demat_cas_model(
                day,
                [
                    {
                        "client_id": client,
                        "dp_id": dp,
                        "type": "NSDL Demat Account" if file_type == FileType.NSDL else "CDSL Demat Account",
                        "equities": [("INE040A01034", "HDFC Bank Ltd", qty, 100)],
                    }
                ],
                file_type=file_type,
                pan=PAN_A,
            ),
        )

    for kind in ("purchase", "sale"):
        for reverse in (False, True):
            w = World(tmp_path / f"r2_{kind}_{reverse}")
            try:
                # PAN_A is not one of World's created accounts; create the CDSL account first.
                from test_isin_review3_fixes import _demat

                ext = "1208160011111111"
                _demat(w, ext)
                txns = [("20-05-2025", "INE040A01034", "CR", "30.000", "Market Purchase")]
                txns.append(
                    (
                        "12-06-2025",
                        "INE040A01034",
                        "CR" if kind == "purchase" else "DR",
                        "5.000",
                        "Market Purchase" if kind == "purchase" else "Market Sale",
                    )
                )
                cdsl_raw = _cdsl(ext, txns, [])
                tb = {
                    "raw": zerodha_file(
                        [("HDFCBANK", "INE040A01034", "2025-05-21", "buy", "10", "100.00", "T1")]
                    ),
                    "name": "tb.csv",
                    "pan": PAN_A,
                }
                cdsl_cas = dem_cas("2025-06-10", "11111111", 30, FileType.CDSL, "12081600")
                cdsl_cas["pan"] = PAN_A
                nsdl_cas = dem_cas("2025-06-20", "22222222", 10, FileType.NSDL, "IN300001")
                nsdl_cas["pan"] = PAN_A
                specs = [None, tb, cdsl_cas, nsdl_cas]
                order = [0, 1, 2, 3] if not reverse else [3, 2, 1, 0]
                for j in order:
                    if j == 0:
                        _import(w, cdsl_raw, "cdsl.csv")
                    else:
                        _app_import(w.conn, w.cfg, specs[j])
                ledger = load_ledger(w.conn)
                rows = [r for r in compute_reconcile(ledger) if r.isin == "INE040A01034"]
                assert rows and all(r.status == "match" for r in rows), (kind, reverse, rows)
            finally:
                w.conn.close()


def test_review2_open_question_for_skipped_purchase_and_none_when_irrelevant(tmp_path: Path):
    det = _detailed(
        [("2025-06-02", TransactionType.PURCHASE, 100, 1000)],
        close=100,
        statement="2025-06-30",
        folio="111/1",
    )
    trade = {
        "raw": _tradebook_file(
            [("PPFAS", SUMMARY_ISIN, "2025-06-02", "buy", "100", "10.00", "T1")]
        ),
        "name": "tradebook.csv",
    }
    cfg, conn = setup(tmp_path / "skip")
    _app_import(conn, cfg, det)
    _app_import(conn, cfg, trade)
    ledger = load_ledger(conn)
    # The tradebook purchase conflicts with the CAS row; with a skipped or kept purchase the
    # open question is asked and names the folio.
    health = build_data_health(ledger, conn, cfg, pan=PAN, today=TODAY)
    items = [i for i in health["items"] if i["code"] == "folio_link_unverified"]
    assert items
    assert "111/1" in (items[0]["explanation"] or "")
    conn.close()

    # No question where the broker has nothing to do with the folio's fund.
    w, broker, _b2, folio, inst = _world_three_accounts(tmp_path / "irrelevant")
    try:
        other = w.instrument("mutual_fund", "Fund Y", "INF000Z01022")
        w.event(folio, inst, "BUY", "2025-01-01", "100", "1000")
        w.event(broker, other, "BUY", "2025-01-01", "10", "100")
        ledger = load_ledger(w.conn)
        health = build_data_health(ledger, w.conn, w.cfg, pan=PAN_A, today=TODAY)
        assert not [i for i in health["items"] if i["code"] == "folio_link_unverified"]
    finally:
        w.conn.close()


def test_review2_chosen_summary_mismatch_keeps_units_and_cannot_compare(tmp_path: Path):
    w = World(tmp_path / "summary")
    try:
        broker = w.account(PAN_A, "Z001")
        with write_tx(w.conn):
            w.conn.execute(
                "UPDATE accounts SET kind = 'broker', institution = 'Zerodha' WHERE id = ?",
                (broker,),
            )
        inst = w.instrument("mutual_fund", "Fund X", SUMMARY_ISIN)
        w.event(broker, inst, "BUY", "2021-01-10", "100", "1000")
        cas = cas_spec(
            "sum-r2",
            summary_cas_model(
                "2025-06-16",
                [{"folio": "111/1", "schemes": [{"close": 50, "cost": 500, "isin": SUMMARY_ISIN}]}],
                pan=PAN_A,
            ),
        )
        cas["pan"] = PAN_A
        _app_import(w.conn, w.cfg, cas)
        ledger = load_ledger(w.conn)
        folio = next(a.id for a in ledger.accounts.values() if a.kind == "mf_folio")
        _choose(w.conn, broker, folio, inst)
        ledger = load_ledger(w.conn)
        rep = replay_lots(ledger)
        units = sum(lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst)
        assert units == D("100")
        rows = [r for r in compute_reconcile(ledger) if r.isin == SUMMARY_ISIN]
        assert rows and all(r.status == "can't compare" for r in rows), rows
    finally:
        w.conn.close()


def test_review2_no_choice_matches_main_figures_for_broker_folio_overlap(tmp_path: Path):
    for rev in (False, True):
        w, b1, b2, folio, inst = _world_three_accounts(tmp_path / f"main3_{rev}", rev)
        try:
            events = [
                (folio, "BUY", "2025-01-01", "100", "1000"),
                (b1, "BUY", "2025-01-02", "10", "110"),
                (b2, "SELL", "2025-06-01", "30", "360"),
            ]
            for aid, kind, day, qty, amt in reversed(events) if rev else events:
                w.event(aid, inst, kind, day, qty, amt)
            # No choice stored: main's pan pooling takes b1's 10 and leaves 20 unmatched.
            ledger = load_ledger(w.conn)
            rep = replay_lots(ledger)
            assert ledger.folio_links == {}
            total = sum(lot.remaining_units for lot in rep.open_lots if lot.instrument_id == inst)
            assert total == D("100")
            assert {(u.account_id, u.units) for u in rep.unmatched_disposals} == {(b2, D("20"))}
        finally:
            w.conn.close()


def test_reviewB2a_timed_trade_and_same_day_depository_credit_stay_settled(tmp_path: Path):
    from casparser.enums import FileType  # noqa: F401

    from test_isin_review3_fixes import _cdsl, _demat, _import

    for reverse in (False, True):
        w = World(tmp_path / f"mix{reverse}")
        try:
            ext = "1208160011111111"
            _demat(w, ext)
            cdsl_raw = _cdsl(
                ext,
                [
                    ("02-06-2025", "INE040A01034", "CR", "50.000", "Off Market Transfer"),
                    ("03-06-2025", "INE040A01034", "CR", "100.000", "Market Purchase"),
                ],
                [],
            )
            header = (
                "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,"
                "price,trade_id,order_id,order_execution_time\n"
            )
            tb_raw = header.encode() + (
                b"RELIANCE,INE040A01034,2025-06-02,BSE,EQ,EQ,buy,false,100,100.00,T1,"
                b"1700000000100,2025-06-02T09:30:00\n"
            )
            tb = {"raw": tb_raw, "name": "tb.csv", "pan": PAN_A}
            specs = [None, tb]
            for j in ([0, 1] if not reverse else [1, 0]):
                if j == 0:
                    _import(w, cdsl_raw, "cdsl.csv")
                else:
                    _app_import(w.conn, w.cfg, specs[j])
            ledger = load_ledger(w.conn)
            rep = replay_lots(ledger)
            assert sum(
                lot.remaining_units for lot in rep.open_lots if lot.instrument_id == 1
            ) == D("150")
        finally:
            w.conn.close()


def test_reviewB2c_export_accepts_long_and_letter_order_ids(tmp_path: Path):
    w = World(tmp_path / "export")
    try:
        inst = w.instrument()
        w.event(
            w.acc_a,
            inst,
            "BUY",
            "2025-01-01",
            "10",
            "1000",
            detail={"order_id": "1" * 40, "trade_id": "ABCDEF123XYZ"},
        )
        with w.client() as client:
            r = client.get("/api/export/ledger.zip")
            assert r.status_code == 200, r.text
            assert r.content[:2] == b"PK"
        cfg2, conn2 = setup(tmp_path / "export_dst")
        archive = export_ledger_archive(w.conn)
        prev = preview_import(conn2, archive, "ledger.zip")
        commit_import(conn2, cfg2, prev, archive)
        ledger2 = load_ledger(conn2)
        assert ledger2.events[0].detail["order_id"] == "1" * 40
        assert ledger2.events[0].detail["trade_id"] == "ABCDEF123XYZ"
        conn2.close()
    finally:
        w.conn.close()
