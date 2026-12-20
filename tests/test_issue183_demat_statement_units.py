"""Issue #183: a broker linked to one demat never explains another demat's statement balance.

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

import contextlib
import itertools
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import FileType

from ca_world import PAN_A, World
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.account_links import account_links, set_account_link
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.tax.gains import realized_gains
from fix122c_helpers import chavanni_file, demat_cas_model
from test_fix122d import cas_spec
from test_unknown_date_order import PAN, Book

D = Decimal
AS_OF = date(2026, 12, 20)
KINDS = [
    ("equity", "INE040A01034", "HDFC BANK LTD"),
    ("etf", "INF204KB14I2", "NIFTY BEES ETF"),
    ("sgb", "IN0020230155", "SOVEREIGN GOLD BOND 2029"),
    ("custom", "INE134E07AB1", "PFC 8.2% TAX FREE BOND 2031"),
]


def _cdsl_credit(bo: str, txn_day: str, qty: int, isin: str, name: str, period_end: str) -> bytes:
    """A CDSL UDiFF transaction-cum-holding file with one market-purchase credit and holding."""
    return (
        f'"BO ID","{bo}"\n"PAN","{PAN_A}"\n"Period","01-01-2025 to {period_end}"\n\n'
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n'
        f'"{txn_day}","S1","{isin}","{name}","CR","{qty}.000","0.000",'
        '"1208160000000000","Market Purchase"\n'
        '\n"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
        '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
        f'"{isin}","{name}","{qty}.000","0","0","0","{qty}.000","1000.00"\n'
    ).encode()


def _statement_spec(raw_id: str, statement_date: str, client_id: str, isin: str, name: str, qty: int):
    model = demat_cas_model(
        statement_date,
        [
            {
                "client_id": client_id,
                "type": "CDSL Demat Account",
                "equities": [(isin, name, qty, 1100)],
            }
        ],
        file_type=FileType.CDSL,
        pan=PAN_A,
    )
    spec = cas_spec(raw_id, model)
    spec["pan"] = PAN_A
    return spec, model


def _import(w: World, raw: bytes, name: str, model=None, *, include_conflicts: bool = False):
    cm = (
        patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model)
        if model is not None
        else contextlib.nullcontext()
    )
    with cm:
        probe = preview_import(w.conn, raw, name)
        confirms = {u.account_key: PAN_A for u in probe.unconfirmed_accounts}
        prev = preview_import(w.conn, raw, name, pan_confirmations=confirms)
        answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
        res = commit_import(
            w.conn,
            w.cfg,
            prev,
            raw,
            pan_confirmations=confirms,
            depository_answers=answers,
            include_conflicts=include_conflicts,
        )
    return prev, res


def _ledger(w: World):
    ledger = load_ledger(w.conn, as_of=AS_OF)
    rep = replay_lots(ledger)
    return ledger, rep


def _lot_units(ledger, rep, external_id: str) -> Decimal:
    return sum(
        (
            lot.remaining_units
            for lot in rep.open_lots
            if lot.account_id in ledger.accounts
            and ledger.accounts[lot.account_id].external_id == external_id
        ),
        D("0"),
    )


def _total_units(ledger, rep) -> Decimal:
    return sum((h.units for h in compute_holdings(ledger, rep)), D("0"))


def _add_demat(w: World, ext: str) -> int:
    with write_tx(w.conn):
        return int(
            w.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('demat', 'CDSL', ?, ?, '2026-01-01')",
                (ext, PAN_A),
            ).lastrowid
        )


@pytest.mark.parametrize(("kind", "isin", "name"), KINDS)
def test_issue183_original_case_all_kinds_all_import_orders(
    tmp_path: Path, kind: str, isin: str, name: str
):
    """Broker buys 10 (linked to demat 2), demat 2 gets the CDSL credit, demat 1 says 4.

    Expected: 14 shares, 10 at the broker (linked to demat 2) and 4 added in demat 1;
    Reconcile matches (10 + 4 = 14 on the same statement date).
    """
    broker_file = chavanni_file(
        [("Broker", PAN_A, kind, isin, "", name, "BUY", "2025-01-10", 10, 100, 1000, 0)]
    )
    cdsl_file = _cdsl_credit("1208160022222222", "13-01-2025", 10, isin, name, "30-06-2025")
    spec, model = _statement_spec("stmt-d1", "30-06-2025", "11111111", isin, name, 4)
    files = {
        "broker": (broker_file, "broker.csv", None),
        "cdsl": (cdsl_file, "cdsl.csv", None),
        "statement": (spec["raw"], spec["name"], model),
    }
    for idx, order in enumerate(itertools.permutations(files)):
        w = World(tmp_path / f"case-{idx}")
        try:
            for key in order:
                raw, filename, cas = files[key]
                _import(w, raw, filename, cas)
            ledger, rep = _ledger(w)
            assert _total_units(ledger, rep) == D("14"), (kind, order)
            assert _lot_units(ledger, rep, "Broker") == D("10"), (kind, order)
            assert _lot_units(ledger, rep, "1208160011111111") == D("4"), (kind, order)
            assert _lot_units(ledger, rep, "1208160022222222") == D("0"), (kind, order)
            links = account_links(ledger)
            broker_id = next(
                a.id for a in ledger.accounts.values() if a.external_id == "Broker"
            )
            demat2_id = next(
                a.id for a in ledger.accounts.values() if a.external_id == "1208160022222222"
            )
            assert links.demat_of(broker_id) == demat2_id
            assert links.source(broker_id) == "files"
            recon = compute_reconcile(ledger)
            assert recon and all(r.status == "match" for r in recon), (kind, order, recon)
        finally:
            w.conn.close()


def test_issue183_undo_and_reimport_keep_the_14_units(tmp_path: Path):
    kind, isin, name = KINDS[0]
    broker_file = chavanni_file(
        [("Broker", PAN_A, kind, isin, "", name, "BUY", "2025-01-10", 10, 100, 1000, 0)]
    )
    cdsl_file = _cdsl_credit("1208160022222222", "13-01-2025", 10, isin, name, "30-06-2025")
    spec, model = _statement_spec("stmt-d1", "30-06-2025", "11111111", isin, name, 4)
    w = World(tmp_path)
    try:
        _, broker_res = _import(w, broker_file, "broker.csv")
        _, cdsl_res = _import(w, cdsl_file, "cdsl.csv")
        _, stmt_res = _import(w, spec["raw"], spec["name"], model)

        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        # Undo the demat 1 statement: only the broker's 10 remain.
        reverse_import(w.conn, stmt_res.import_file_id)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("10")
        _import(w, spec["raw"], spec["name"], model)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        assert _lot_units(ledger, rep, "1208160011111111") == D("4")

        # Undo the CDSL credit: the link is no longer proven, so the old unknown-link figures
        # return (the broker's units explain the 4-unit statement); re-import proves it again.
        reverse_import(w.conn, cdsl_res.import_file_id)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("10")
        _import(w, cdsl_file, "cdsl.csv")
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        assert _lot_units(ledger, rep, "1208160011111111") == D("4")

        # Undo the broker tradebook: the CDSL credit is now an unmatched 10-unit credit in
        # demat 2 and the demat 1 statement adds its own 4, so 14 units remain.
        reverse_import(w.conn, broker_res.import_file_id)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        assert _lot_units(ledger, rep, "1208160022222222") == D("10")
        assert _lot_units(ledger, rep, "1208160011111111") == D("4")
        _import(w, broker_file, "broker.csv")
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        assert _lot_units(ledger, rep, "1208160011111111") == D("4")
        assert all(r.status == "match" for r in compute_reconcile(ledger))
    finally:
        w.conn.close()


@pytest.mark.parametrize("link_before_imports", [False, True])
def test_issue183_settings_choice_and_changing_the_link_after_imports(
    tmp_path: Path, link_before_imports: bool
):
    """No file proves the link: a Settings choice to demat 2 moves the 4 units to demat 1."""
    kind, isin, name = KINDS[0]
    broker_file = chavanni_file(
        [("Broker", PAN_A, kind, isin, "", name, "BUY", "2025-01-10", 10, 100, 1000, 0)]
    )
    d2_spec, d2_model = _statement_spec("cas-d2", "30-06-2025", "22222222", isin, name, 10)
    d1_spec, d1_model = _statement_spec("cas-d1", "30-06-2025", "11111111", isin, name, 4)
    w = World(tmp_path)
    try:
        d1_id = _add_demat(w, "1208160011111111")
        d2_id = _add_demat(w, "1208160022222222")
        _import(w, broker_file, "broker.csv")
        broker_id = int(
            w.conn.execute("SELECT id FROM accounts WHERE external_id = 'Broker'").fetchone()[0]
        )
        if link_before_imports:
            set_account_link(w.conn, broker_id, d2_id)
        _import(w, d2_spec["raw"], d2_spec["name"], d2_model)
        _import(w, d1_spec["raw"], d1_spec["name"], d1_model)
        if not link_before_imports:
            set_account_link(w.conn, broker_id, d2_id)

        ledger, rep = _ledger(w)
        links = account_links(ledger)
        assert links.demat_of(broker_id) == d2_id
        assert links.source(broker_id) == "user"
        assert _total_units(ledger, rep) == D("14")
        # With the chosen link to demat 2, the 4-unit statement adds its units in demat 1.
        assert _lot_units(ledger, rep, "1208160011111111") == D("4")
        assert _lot_units(ledger, rep, "1208160022222222") == D("0")
        assert all(r.status == "match" for r in compute_reconcile(ledger))

        # Removing the choice returns the unknown-link base figures: the 4 units are added in
        # demat 2 (the old same-day solve order), not in demat 1.
        set_account_link(w.conn, broker_id, None)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        assert _lot_units(ledger, rep, "1208160011111111") == D("0")
        assert _lot_units(ledger, rep, "1208160022222222") == D("4")

        # Choosing demat 1 instead: the broker's 10 units explain demat 1's 4. Demat 1's own
        # statement says the other 6 are not there, so they explain 6 of demat 2's 10 and
        # demat 2 adds 4: 14 units, as both statements say.
        set_account_link(w.conn, broker_id, d1_id)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        assert _lot_units(ledger, rep, "1208160011111111") == D("0")
        assert _lot_units(ledger, rep, "1208160022222222") == D("4")
        assert _lot_units(ledger, rep, "Broker") == D("10")
        assert all(r.status == "match" for r in compute_reconcile(ledger))

        # And back to demat 2.
        set_account_link(w.conn, broker_id, d2_id)
        ledger, rep = _ledger(w)
        assert _total_units(ledger, rep) == D("14")
        assert _lot_units(ledger, rep, "1208160011111111") == D("4")
        assert _lot_units(ledger, rep, "1208160022222222") == D("0")
    finally:
        w.conn.close()


def _statement_event(b: Book, account: int, inst: int, day: str, qty: str) -> int:
    b.snapshot(account, inst, day, qty)
    return b.event(
        "OPENING_LOT",
        day,
        qty,
        "0",
        acc=account,
        inst=inst,
        detail={
            "opening_balance_only": True,
            "demat_opening_balance": True,
            "cost_known": False,
            "acquired_known": False,
        },
        statement_units=qty,
    )


def _book_units(b: Book, ledger):
    rep = replay_lots(ledger)
    return rep, compute_holdings(ledger, rep)


def test_issue183_statements_of_both_demats_on_the_same_day():
    b = Book()
    d1 = b.account("11111111", kind="demat", institution="CDSL")
    d2 = b.account("22222222", kind="demat", institution="CDSL")
    broker = b.account("Broker", kind="broker", institution="Broker")
    inst = b.instrument(name="Example Ltd")
    b.event("BUY", "2025-01-10", "10", "1000", acc=broker, inst=inst, price="100")
    _statement_event(b, d1, inst, "2025-03-31", "4")
    _statement_event(b, d2, inst, "2025-03-31", "10")
    ledger = b.ledger()
    ledger.account_links = {broker: d2}
    rep = replay_lots(ledger)
    # demat 2's 10 is explained by its linked broker; demat 1 adds its own 4 unknown units.
    assert sum((h.units for h in compute_holdings(ledger, rep)), D("0")) == D("14")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == broker), D("0")
    ) == D("10")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == d1), D("0")
    ) == D("4")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == d2), D("0")
    ) == D("0")
    rows = compute_reconcile(ledger)
    assert rows and all(r.status == "match" for r in rows), rows


@pytest.mark.parametrize("earlier", ["d1", "d2"])
def test_issue183_statements_of_both_demats_on_different_days(earlier: str):
    b = Book()
    d1 = b.account("11111111", kind="demat", institution="CDSL")
    d2 = b.account("22222222", kind="demat", institution="CDSL")
    broker = b.account("Broker", kind="broker", institution="Broker")
    inst = b.instrument(name="Example Ltd")
    b.event("BUY", "2025-01-10", "10", "1000", acc=broker, inst=inst, price="100")
    d1_day, d2_day = ("2025-03-31", "2025-04-30") if earlier == "d1" else ("2025-04-30", "2025-03-31")
    _statement_event(b, d1, inst, d1_day, "4")
    _statement_event(b, d2, inst, d2_day, "10")
    ledger = b.ledger()
    ledger.account_links = {broker: d2}
    rep = replay_lots(ledger)
    # No matter which date is earlier: demat 2's 10 is the linked broker's units; demat 1
    # cannot use them and adds its own 4 unknown units.
    assert sum((h.units for h in compute_holdings(ledger, rep)), D("0")) == D("14")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == d1), D("0")
    ) == D("4")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == d2), D("0")
    ) == D("0")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == broker), D("0")
    ) == D("10")


def test_issue183_later_broker_sale_takes_demat_2_lots():
    b = Book()
    d1 = b.account("11111111", kind="demat", institution="CDSL")
    d2 = b.account("22222222", kind="demat", institution="CDSL")
    broker = b.account("Broker", kind="broker", institution="Broker")
    inst = b.instrument(name="Example Ltd")
    b.event("BUY", "2025-01-10", "10", "1000", acc=broker, inst=inst, price="100")
    _statement_event(b, d1, inst, "2025-03-31", "4")
    b.event("SELL", "2025-06-02", "10", "1500", acc=broker, inst=inst, price="150")
    ledger = b.ledger()
    ledger.account_links = {broker: d2}
    rep = replay_lots(ledger)
    holdings = compute_holdings(ledger, rep)
    assert sum((h.units for h in holdings), D("0")) == D("4")
    open_d1 = [lot for lot in rep.open_lots if lot.account_id == d1]
    assert sum((lot.remaining_units for lot in open_d1), D("0")) == D("4")
    assert all(not lot.cost_known for lot in open_d1)
    assert not [lot for lot in rep.open_lots if lot.account_id == broker]
    report = realized_gains(ledger, "2025-26", PAN, replay=rep)
    assert [(r.units, str(r.gain)) for r in report.rows] == [(D("10"), "500.00")]
    assert [(r.units, r.cost_of_acquisition) for r in report.rows] == [(D("10"), D("1000"))]


def test_issue183_second_broker_linked_to_demat_1_keeps_each_broker_to_its_demat():
    b = Book()
    d1 = b.account("11111111", kind="demat", institution="CDSL")
    d2 = b.account("22222222", kind="demat", institution="CDSL")
    b1 = b.account("B1", kind="broker", institution="BrokerOne")
    b2 = b.account("B2", kind="broker", institution="BrokerTwo")
    inst = b.instrument(name="Example Ltd")
    b.event("BUY", "2025-01-10", "10", "1000", acc=b1, inst=inst, price="100")
    b.event("BUY", "2025-01-10", "2", "200", acc=b2, inst=inst, price="100")
    _statement_event(b, d1, inst, "2025-03-31", "4")
    _statement_event(b, d2, inst, "2025-04-30", "10")
    ledger = b.ledger()
    ledger.account_links = {b1: d2, b2: d1}
    rep = replay_lots(ledger)
    # Demat 1 has its linked broker's 2 units, so it adds 2; demat 2's 10 is its broker's.
    assert sum((h.units for h in compute_holdings(ledger, rep)), D("0")) == D("14")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == b1), D("0")
    ) == D("10")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == b2), D("0")
    ) == D("2")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == d1), D("0")
    ) == D("2")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == d2), D("0")
    ) == D("0")
    assert all(
        not lot.cost_known
        for lot in rep.open_lots
        if lot.account_id == d1
    )


def test_issue183_unknown_link_and_one_demat_keep_the_old_figures():
    # Unknown link: the broker's 10 still explain demat 1's 4 in the base same-day/unknown solve.
    b = Book()
    d1 = b.account("11111111", kind="demat", institution="CDSL")
    b.account("22222222", kind="demat", institution="CDSL")
    broker = b.account("Broker", kind="broker", institution="Broker")
    inst = b.instrument(name="Example Ltd")
    b.event("BUY", "2025-01-10", "10", "1000", acc=broker, inst=inst, price="100")
    _statement_event(b, d1, inst, "2025-03-31", "4")
    ledger = b.ledger()
    rep = replay_lots(ledger)
    assert sum((h.units for h in compute_holdings(ledger, rep)), D("0")) == D("10")
    assert sum(
        (lot.remaining_units for lot in rep.open_lots if lot.account_id == d1), D("0")
    ) == D("0")

    # One demat only: unchanged too, even with the broker linked to it.
    b2 = Book()
    only = b2.account("11111111", kind="demat", institution="CDSL")
    bro = b2.account("Broker", kind="broker", institution="Broker")
    i2 = b2.instrument(name="Example Ltd")
    b2.event("BUY", "2025-01-10", "10", "1000", acc=bro, inst=i2, price="100")
    _statement_event(b2, only, i2, "2025-03-31", "4")
    ledger2 = b2.ledger()
    ledger2.account_links = {bro: only}
    rep2 = replay_lots(ledger2)
    assert sum((h.units for h in compute_holdings(ledger2, rep2)), D("0")) == D("10")
    assert sum(
        (lot.remaining_units for lot in rep2.open_lots if lot.account_id == only), D("0")
    ) == D("0")

def test_issue183_random_one_demat_ledgers_match_the_old_formula(tmp_path: Path):
    """A random ledger without a second demat keeps the base statement-balance rule.

    With one demat, a statement balance Q adds only max(0, Q - all existing demat and broker
    units), whatever accounts the broker trades used and whether their links are chosen.
    """
    for seed in range(10):
        rng = random.Random(1830 + seed)
        b = Book()
        d = b.account("11111111", kind="demat", institution="CDSL")
        brokers = [
            b.account(f"B{i}", kind="broker", institution=f"Broker{i}")
            for i in range(1 + seed % 2)
        ]
        inst = b.instrument(name="Random One Ltd")
        own = {d: 0, **{bid: 0 for bid in brokers}}
        total = 0
        start = date(2024, 1, 1)
        for month in range(8):
            trade_day = start + timedelta(days=30 * month + 10)
            accounts = [d, *brokers]
            for _ in range(rng.randint(0, 3)):
                acc = rng.choice(accounts)
                if own[acc] and rng.random() < 0.45:
                    qty = rng.randint(1, own[acc])
                    b.event(
                        "SELL",
                        trade_day.isoformat(),
                        str(qty),
                        str(qty * rng.randint(100, 200)),
                        acc=acc,
                        inst=inst,
                        price="150",
                    )
                    own[acc] -= qty
                    total -= qty
                else:
                    qty = rng.randint(1, 15)
                    b.event(
                        "BUY",
                        trade_day.isoformat(),
                        str(qty),
                        str(qty * rng.randint(80, 120)),
                        acc=acc,
                        inst=inst,
                        price="100",
                    )
                    own[acc] += qty
                    total += qty
            statement_day = trade_day + timedelta(days=18)
            q = rng.randint(0, 70)
            _statement_event(b, d, inst, statement_day.isoformat(), str(q))
            added = max(0, q - total)
            total += added
            own[d] += added
        ledger = b.ledger()
        # Choose the broker links explicitly in some seeds: with one demat, figures stay the old
        # ones either way.
        if seed % 2:
            ledger.account_links = {bid: d for bid in brokers}
        rep = replay_lots(ledger)
        assert sum((lot.remaining_units for lot in rep.open_lots), D("0")) == D(total), seed
        assert sum((h.units for h in compute_holdings(ledger, rep)), D("0")) == D(total), seed
        assert not rep.unmatched_disposals, seed


def _two_demat_cas(raw_id: str, day: str, isin: str, name: str, d1: int, d2: int):
    """A CDSL CAS that lists both demats, with or without this holding in each."""
    model = demat_cas_model(
        day,
        [
            {
                "client_id": client,
                "type": "CDSL Demat Account",
                "equities": [(isin, name, qty, 1100)] if qty else [],
            }
            for client, qty in (("11111111", d1), ("22222222", d2))
        ],
        file_type=FileType.CDSL,
        pan=PAN_A,
    )
    spec = cas_spec(raw_id, model)
    spec["pan"] = PAN_A
    return spec, model


@pytest.mark.parametrize(("kind", "isin", "name"), KINDS)
@pytest.mark.parametrize("proof", ["files", "settings"])
def test_issue183_move_to_the_second_demat_shown_only_by_statements(
    tmp_path: Path, kind: str, isin: str, name: str, proof: str
):
    """The broker's 10 units leave its own demat 1 for demat 2: still 10 units, not 20."""
    files = {
        "buy": (
            chavanni_file(
                [("Broker", PAN_A, kind, isin, "", name, "BUY", "2025-01-10", 10, 100, 1000, 0)]
            ),
            "broker.csv",
            None,
        ),
        "sell": (
            chavanni_file(
                [("Broker", PAN_A, kind, isin, "", name, "SELL", "2025-08-01", 10, 150, 1500, 0)]
            ),
            "broker-later.csv",
            None,
        ),
    }
    if proof == "files":
        files["cdsl"] = (
            _cdsl_credit("1208160011111111", "13-01-2025", 10, isin, name, "31-01-2025"),
            "cdsl.csv",
            None,
        )
    for key, day, d1, d2 in (
        ("march", "31-03-2025", 10, 0),
        ("june", "30-06-2025", 0, 10),
        ("july", "31-07-2025", 0, 10),
    ):
        spec, model = _two_demat_cas(key, day, isin, name, d1, d2)
        files[key] = (spec["raw"], spec["name"], model)
    names = [key for key in files if key != "sell"]
    for idx, order in enumerate((names, names[::-1], [*names[2:], *names[:2]])):
        w = World(tmp_path / str(idx))
        try:
            if proof == "settings":
                _add_demat(w, "1208160011111111")
                _add_demat(w, "1208160022222222")
            for key in order:
                raw, filename, cas = files[key]
                _import(w, raw, filename, cas)
            if proof == "settings":
                ids = {
                    r[0]: int(r[1])
                    for r in w.conn.execute("SELECT external_id, id FROM accounts")
                }
                set_account_link(w.conn, ids["Broker"], ids["1208160011111111"])
            ledger, rep = _ledger(w)
            assert _total_units(ledger, rep) == D("10"), order
            assert all(r.status == "match" for r in compute_reconcile(ledger)), order
            raw, filename, cas = files["sell"]
            _import(w, raw, filename, cas)
            ledger, rep = _ledger(w)
            assert _total_units(ledger, rep) == D("0"), order
        finally:
            w.conn.close()


def _move_book(*statements: tuple[str, str, str]):
    b = Book()
    d1 = b.account("11111111", kind="demat", institution="CDSL")
    d2 = b.account("22222222", kind="demat", institution="CDSL")
    broker = b.account("Broker", kind="broker", institution="Broker")
    inst = b.instrument(name="Example Ltd")
    b.event("BUY", "2025-01-10", "10", "1000", acc=broker, inst=inst, price="100")
    for demat, day, qty in statements:
        _statement_event(b, d1 if demat == "d1" else d2, inst, day, qty)
    return b, d1, d2, broker, inst


def _units_of(b: Book, broker: int, demat: int, as_of_links: bool = True) -> Decimal:
    ledger = b.ledger()
    if as_of_links:
        ledger.account_links = {broker: demat}
    return sum((h.units for h in compute_holdings(ledger, replay_lots(ledger))), D("0"))


def test_issue183_part_move_on_different_statement_days():
    # 10 bought, 6 moved out of demat 1 by March; demat 2 shows the 6 in April and May.
    b, d1, _d2, broker, _inst = _move_book(
        ("d1", "2025-03-31", "4"), ("d2", "2025-04-30", "6"), ("d2", "2025-05-31", "6")
    )
    assert _units_of(b, broker, d1) == D("10")


def test_issue183_units_bought_after_the_move_stay_in_the_linked_demat():
    # 6 of 10 left demat 1; 5 bought in May are in demat 1. Demat 2 has 6 + 3 of its own.
    b, d1, _d2, broker, inst = _move_book(("d1", "2025-03-31", "4"), ("d2", "2025-06-30", "9"))
    b.event("BUY", "2025-05-12", "5", "500", acc=broker, inst=inst, price="100")
    assert _units_of(b, broker, d1) == D("18")


def test_issue183_sold_units_no_longer_explain_the_second_demat():
    # All 10 left demat 1 and were sold; 5 bought later are in demat 1. Demat 2 has 4 of its own.
    b, d1, _d2, broker, inst = _move_book(("d1", "2025-03-31", "1"), ("d2", "2025-07-31", "4"))
    b.event("SELL", "2025-05-12", "10", "1500", acc=broker, inst=inst, price="150")
    b.event("BUY", "2025-06-12", "5", "500", acc=broker, inst=inst, price="100")
    assert _units_of(b, broker, d1) == D("9")


def test_issue183_unsettled_purchase_does_not_explain_another_demat():
    # Bought on Monday 31 March, not yet in demat 1's statement of that day; demat 2's 4 are others.
    b = Book()
    d1 = b.account("11111111", kind="demat", institution="CDSL")
    d2 = b.account("22222222", kind="demat", institution="CDSL")
    broker = b.account("Broker", kind="broker", institution="Broker")
    inst = b.instrument(name="Example Ltd")
    b.event("BUY", "2025-01-10", "1", "100", acc=broker, inst=inst, price="100")
    b.event("BUY", "2025-03-31", "10", "1000", acc=broker, inst=inst, price="100")
    _statement_event(b, d1, inst, "2025-03-31", "1")
    _statement_event(b, d2, inst, "2025-03-31", "4")
    assert _units_of(b, broker, d1) == D("15")


def test_issue183_a_split_scales_the_units_that_moved():
    # 10 moved by March; a 2-for-1 split in May makes them 20 in demat 2.
    b, d1, _d2, broker, inst = _move_book(("d1", "2025-03-31", "0.5"), ("d2", "2025-06-30", "19"))
    b.action(inst, "SPLIT", "2025-05-02", "2", "1")
    assert _units_of(b, broker, d1) == D("20")


@pytest.mark.parametrize(("kind", "isin", "name"), KINDS)
@pytest.mark.parametrize("proof", ["another share", "settings"])
def test_issue183_move_when_demat_1_never_had_a_row_of_the_share(
    tmp_path: Path, kind: str, isin: str, name: str, proof: str
):
    """Only a complete CAS list says demat 1 has none of the share: its 0 counts too."""
    other = ("equity", "INE009A01021", "INFOSYS LTD")
    files = {
        "buy": (
            chavanni_file(
                [
                    ("Broker", PAN_A, kind, isin, "", name, "BUY", "2025-01-10", 10, 100, 1000, 0),
                    ("Broker", PAN_A, other[0], other[1], "", other[2], "BUY", "2025-01-10", 7, 100, 700, 0),
                ]
            ),
            "broker.csv",
            None,
        ),
    }
    if proof == "another share":
        files["cdsl"] = (
            _cdsl_credit("1208160011111111", "13-01-2025", 7, other[1], other[2], "31-01-2025"),
            "cdsl.csv",
            None,
        )
    spec, model = _two_demat_cas("june", "30-06-2025", isin, name, 0, 10)
    files["june"] = (spec["raw"], spec["name"], model)
    for idx, order in enumerate(itertools.permutations(files)):
        w = World(tmp_path / str(idx))
        try:
            if proof == "settings":
                _add_demat(w, "1208160011111111")
                _add_demat(w, "1208160022222222")
            for key in order:
                raw, filename, cas = files[key]
                _import(w, raw, filename, cas)
            if proof == "settings":
                ids = {
                    r[0]: int(r[1])
                    for r in w.conn.execute("SELECT external_id, id FROM accounts")
                }
                set_account_link(w.conn, ids["Broker"], ids["1208160011111111"])
            ledger, rep = _ledger(w)
            units = {
                ledger.instruments[h.instrument_id].isin: h.units
                for h in compute_holdings(ledger, rep)
            }
            assert units[isin] == D("10"), order
            assert all(
                r.status == "match" for r in compute_reconcile(ledger) if r.isin == isin
            ), order
        finally:
            w.conn.close()
