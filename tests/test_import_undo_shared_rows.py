"""Undo keeps rows another committed import also contains (#55) and drops stale user edits (#89).

Every check compares the live database with a fresh database that holds only the imports which are
still committed, imported in the order of their latest commit. All PANs, names and statements are
made up.
"""

from __future__ import annotations

import itertools
import random
import sqlite3
from dataclasses import dataclass, field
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

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    _event_sort_key,
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.mutations import delete_events, edit_event

PAN = "ABCDE1234F"
HDFC = "INE040A01034"
INFY = "INE009A01021"
RELIANCE = "INE002A01018"
HEADER = b"symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"

# Tradebook rows. R_BUY2 and R_SELL are on the same day as R_BUY1 (the #16 same-day pair).
R_BUY1 = b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,10,1600.00,Z-1\n"
R_BUY2 = b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,4,1500.00,Z-2\n"
R_SELL = b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,sell,6,1650.00,Z-3\n"
R_INFY = b"INFY,INE009A01021,2026-04-12,NSE,EQ,buy,5,1800.00,Z-4\n"
R_REL = b"RELIANCE,INE002A01018,2026-04-15,NSE,EQ,buy,4,2500.00,Z-5\n"
R_SELL2 = b"HDFCBANK,INE040A01034,2026-04-20,NSE,EQ,sell,3,1700.00,Z-6\n"
ROWS = [R_BUY1, R_BUY2, R_SELL, R_INFY, R_REL, R_SELL2]


def tradebook(*rows: bytes) -> bytes:
    return HEADER + b"".join(rows)


def _setup(path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=path / "data", config_dir=path / "cfg")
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
    force_reparse: bool = False,
    link_to: str | None = None,
):
    prev = preview_import(conn, raw, name, force_reparse=force_reparse)
    overrides = None
    if link_to is not None:  # file the broker's account to the demat account, once one exists
        demat = conn.execute("SELECT id FROM accounts WHERE external_id = ?", (link_to,)).fetchone()
        if demat is not None:
            overrides = {prev.unconfirmed_accounts[0].account_key: int(demat["id"])}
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
        pan_confirmations=(
            None if overrides else {u.account_key: PAN for u in prev.unconfirmed_accounts}
        ),
        conflict_resolutions=resolutions,
        account_overrides=overrides,
        force_reparse=force_reparse,
    )
    return prev, res


def _state(conn: sqlite3.Connection) -> dict[str, object]:
    """Everything the user can see, without row ids: ordered events, lots, matches, Reconcile."""
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    isin = {i: inst.isin for i, inst in ledger.instruments.items()}
    ext = {a.id: a.external_id for a in ledger.accounts.values()}
    speculative = sorted(
        (
            isin[m.instrument_id],
            m.units,
            m.buy_amount,
            m.sale_amount,
            m.buy_fees,
            m.sale_fees,
            m.buy_stt,
            m.sale_stt,
        )
        for m in rep.speculative_matches
    )
    return {
        # In replay order within each instrument: same-day buys keep their order, which decides
        # FIFO and intraday matching. Rows of different instruments never affect one another.
        "events": [
            (isin[ev.instrument_id], ev.trade_date, ev.event_type, ev.quantity, ev.price, ev.amount)
            for ev in sorted(
                sorted(ledger.events, key=_event_sort_key), key=lambda ev: isin[ev.instrument_id]
            )
        ],
        "lots": sorted(
            (isin[lot.instrument_id], lot.acq_date, lot.event_type, lot.remaining_units, lot.remaining_cost)
            for lot in rep.open_lots
            if lot.remaining_units != 0
        ),
        "closed": sorted(
            (isin[m.instrument_id], m.acq_date, m.sell_date, m.units, m.cost_amount, m.sale_amount)
            for m in rep.closed_matches
        ),
        "speculative": speculative,
        "unmatched": sorted((ud.date, ud.units) for ud in rep.unmatched_disposals),
        "snapshots": sorted(
            (ext.get(s.account_id), isin[s.instrument_id], s.as_of, s.reported_units, s.reported_value)
            for s in ledger.snapshots
        ),
        "reconcile": sorted(
            (ext.get(r.account_id), r.isin, r.as_of, r.reported_units, r.computed_units, r.status)
            for r in compute_reconcile(ledger)
        ),
        # Household-wide (pan=None) and one PAN.
        "holdings": [
            sorted((h.isin, h.units, h.cost_basis) for h in compute_holdings(ledger, rep, pan=pan))
            for pan in (None, PAN)
        ],
    }


def _row_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0])


@dataclass
class Scenario:
    """Live database plus a record of which files are committed, in commit order."""

    tmp: Path
    files: dict[str, tuple[bytes, str, dict[str, object]]]
    resolution: str | None = None
    committed: list[str] = field(default_factory=list)
    ids: dict[str, int] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    _cache: dict[tuple[str, ...], dict[str, object]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.cfg, self.conn = _setup(self.tmp / "live")

    def _run(self, conn: sqlite3.Connection, cfg: Config, name: str):
        raw, filename, options = self.files[name]
        parsed = options.get("cas")
        link_to = options.get("link_to")
        if parsed is None:
            return _import(conn, cfg, raw, filename, resolution=self.resolution, link_to=link_to)
        with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=parsed):
            return _import(conn, cfg, raw, filename, resolution=self.resolution, link_to=link_to)

    def imp(self, name: str) -> None:
        _, res = self._run(self.conn, self.cfg, name)
        self.ids[name] = res.import_file_id
        self.committed.append(name)
        self.log.append(f"import {name}")

    def undo(self, name: str) -> None:
        reverse_import(self.conn, self.ids[name])
        self.committed.remove(name)
        self.log.append(f"undo {name}")

    def oracle(self) -> dict[str, object]:
        key = tuple(self.committed)
        if key not in self._cache:
            cfg, conn = _setup(self.tmp / f"oracle-{len(self._cache)}")
            for name in key:
                self._run(conn, cfg, name)
            self._cache[key] = _state(conn)
            conn.close()
        return self._cache[key]

    def check(self) -> None:
        assert _state(self.conn) == self.oracle(), self.log

    def close(self) -> None:
        self.conn.close()


def _scenario(tmp_path: Path, **files: bytes) -> Scenario:
    return Scenario(tmp_path, {name: (raw, f"{name}.csv", {}) for name, raw in files.items()})


# --------------------------------------------------------------------------------------
# Overlapping tradebooks
# --------------------------------------------------------------------------------------


def test_undoing_older_tradebook_keeps_trades_the_newer_one_also_has(tmp_path: Path) -> None:
    sc = _scenario(
        tmp_path,
        older=tradebook(R_BUY1, R_INFY),
        newer=tradebook(R_BUY1, R_INFY, R_REL),
    )
    sc.imp("older")
    sc.imp("newer")
    reverse = reverse_import(sc.conn, sc.ids["older"])
    sc.committed.remove("older")
    assert reverse.reversed_events == 2
    assert reverse.restored_events == 2
    sc.check()
    # The shared trades are still held, and are now attributed to the newer import.
    held = {r["isin"]: r["q"] for r in sc.conn.execute(
        """
        SELECT i.isin AS isin, le.import_file_id AS f, le.quantity AS q FROM ledger_events le
        JOIN instruments i ON i.id = le.instrument_id
        WHERE le.event_type = 'BUY' AND NOT EXISTS (
            SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
        """
    )}
    assert held == {HDFC: "10", INFY: "5", RELIANCE: "4"}
    attributed = {
        r[0] for r in sc.conn.execute(
            """
            SELECT le.import_file_id FROM ledger_events le WHERE le.event_type = 'BUY'
              AND NOT EXISTS (SELECT 1 FROM ledger_events r
                              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
            """
        )
    }
    assert attributed == {sc.ids["newer"]}
    sc.close()


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_two_overlapping_tradebooks_all_undo_and_reimport_orders(tmp_path: Path, order) -> None:
    sc = _scenario(
        tmp_path,
        a=tradebook(R_BUY1, R_BUY2, R_INFY),
        b=tradebook(R_BUY2, R_SELL, R_INFY, R_REL),
    )
    sc.imp("a")
    sc.imp("b")
    sc.check()
    first, second = order
    sc.undo(first)
    sc.check()
    sc.undo(second)
    sc.check()
    assert not load_ledger(sc.conn).events
    for name in order:  # re-import each
        sc.imp(name)
        sc.check()
    for name in reversed(order):
        sc.undo(name)
        sc.check()
    sc.close()


def test_three_overlapping_tradebooks_all_orders(tmp_path: Path) -> None:
    files = {
        "x": tradebook(R_BUY1, R_BUY2, R_INFY),
        "y": tradebook(R_BUY2, R_SELL, R_INFY, R_REL),
        "z": tradebook(R_BUY1, R_BUY2, R_SELL, R_INFY, R_REL, R_SELL2),
    }
    for n, order in enumerate(itertools.permutations(files)):
        sc = _scenario(tmp_path / str(n), **files)
        for name in files:
            sc.imp(name)
        for name in order:
            sc.undo(name)
            sc.check()
        for name in reversed(order):
            sc.imp(name)
            sc.check()
        sc.close()


def test_same_day_pair_keeps_intraday_matching_after_undo(tmp_path: Path) -> None:
    sc = _scenario(
        tmp_path,
        older=tradebook(R_BUY1, R_INFY),
        newer=tradebook(R_BUY2, R_BUY1, R_SELL),
    )
    sc.imp("older")
    sc.imp("newer")
    sc.undo("older")
    sc.check()
    state = _state(sc.conn)
    assert state["speculative"], "the same-day buy and sell must still be matched intraday"
    sc.close()


# --------------------------------------------------------------------------------------
# Overlapping CAS statements and Reconcile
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


def _cas_scenario(tmp_path: Path, statements: dict[str, list[tuple[str, str, str, str]]]) -> Scenario:
    files = {
        name: (f"%PDF-1.4 made-up cas {name}".encode(), f"{name}.pdf", {"cas": _demat_cas(rows)})
        for name, rows in statements.items()
    }
    return Scenario(tmp_path, files)


CAS_ROWS = [
    (HDFC, "HDFCBANK Ltd", "10", "1780"),
    (INFY, "INFY Ltd", "5", "1900"),
    (RELIANCE, "RELIANCE Ltd", "4", "2900"),
]


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_overlapping_cas_statements_keep_holdings_and_reconcile(tmp_path: Path, order) -> None:
    sc = _cas_scenario(
        tmp_path,
        {"a": CAS_ROWS[:2], "b": [CAS_ROWS[0], (INFY, "INFY Ltd", "5", "2000"), CAS_ROWS[2]]},
    )
    sc.imp("a")
    sc.imp("b")
    sc.check()
    sc.undo(order[0])
    sc.check()
    assert {r[3] for r in _state(sc.conn)["reconcile"]} >= {Decimal("10")}
    assert all(r[-1] == "match" for r in _state(sc.conn)["reconcile"])
    sc.undo(order[1])
    sc.check()
    for name in order:
        sc.imp(name)
        sc.check()
    sc.close()


# --------------------------------------------------------------------------------------
# A shared row the user changed before the undo
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("change", ["edit", "delete"])
@pytest.mark.parametrize("when", ["before_newer", "after_newer"])
def test_shared_row_changed_by_user_before_undo(tmp_path: Path, change: str, when: str) -> None:
    sc = _scenario(
        tmp_path,
        older=tradebook(R_BUY1, R_INFY),
        newer=tradebook(R_BUY1, R_INFY, R_REL),
    )

    def change_row() -> None:
        event_id = sc.conn.execute(
            """
            SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
            WHERE i.isin = ? AND le.event_type = 'BUY' AND NOT EXISTS (
                SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
            """,
            (INFY,),
        ).fetchone()[0]
        if change == "edit":
            edit_event(sc.conn, event_id, quantity="5", price="1000", amount="5000")
        else:
            assert delete_events(sc.conn, [event_id]) == 1

    sc.imp("older")
    if when == "before_newer":
        change_row()
    sc.imp("newer")
    if when == "after_newer":
        change_row()

    # The newer import still contains the row as the file has it, so undoing the older one keeps it.
    sc.undo("older")
    sc.check()

    # Undoing the newer one leaves nothing, and importing it again brings every row back.
    sc.undo("newer")
    sc.check()
    sc.imp("newer")
    sc.check()
    sc.close()


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_user_change_stays_while_the_other_import_is_undone(tmp_path: Path, change: str) -> None:
    """The user's change belongs to the older import, which is still committed."""
    sc = _scenario(
        tmp_path,
        older=tradebook(R_BUY1, R_INFY),
        newer=tradebook(R_BUY1, R_INFY, R_REL),
    )
    sc.imp("older")
    sc.imp("newer")
    event_id = sc.conn.execute(
        """
        SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
        WHERE i.isin = ? AND le.event_type = 'BUY' AND NOT EXISTS (
            SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
        """,
        (INFY,),
    ).fetchone()[0]
    if change == "edit":
        edit_event(sc.conn, event_id, quantity="5", price="1000", amount="5000")
    else:
        delete_events(sc.conn, [event_id])
    before = _state(sc.conn)
    sc.undo("newer")
    after = _state(sc.conn)
    infy_before = [lot for lot in before["lots"] if lot[0] == INFY]
    assert [lot for lot in after["lots"] if lot[0] == INFY] == infy_before
    assert not any(lot[0] == RELIANCE for lot in after["lots"])
    sc.close()


# --------------------------------------------------------------------------------------
# Re-importing after undo, with a user change (#89)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_reimport_after_undo_brings_back_a_row_the_user_changed(tmp_path: Path, change: str) -> None:
    sc = _scenario(tmp_path, only=tradebook(R_BUY1, R_INFY))
    sc.imp("only")
    event_id = sc.conn.execute(
        """
        SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
        WHERE i.isin = ? AND le.event_type = 'BUY'
        """,
        (INFY,),
    ).fetchone()[0]
    if change == "edit":
        edit_event(sc.conn, event_id, quantity="5", price="1000", amount="5000")
    else:
        delete_events(sc.conn, [event_id])
    # While the import is live, the change suppresses the row.
    live = preview_import(sc.conn, sc.files["only"][0], "only.csv", force_reparse=True)
    assert any(d.reason == "Previously deleted or edited by user" for d in live.diff_events)
    sc.undo("only")
    sc.imp("only")
    sc.check()
    # And a second cycle behaves the same.
    sc.undo("only")
    sc.imp("only")
    sc.check()
    sc.close()


# --------------------------------------------------------------------------------------
# Randomised: overlapping imports, undo and re-import against the fresh database
# --------------------------------------------------------------------------------------


def _random_files(rng: random.Random) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for idx in range(rng.randint(3, 4)):
        picked = rng.sample(ROWS, rng.randint(2, len(ROWS)))
        if rng.random() < 0.3:  # a repeated identical row (occurrence index 1)
            picked = [*picked, rng.choice(picked)]
        files[f"f{idx}"] = tradebook(*picked) + b"\n" * idx  # different bytes, so a different file
    return files


@pytest.mark.parametrize("seed", range(20))
def test_random_overlapping_import_undo_reimport_matches_fresh_database(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    sc = _scenario(tmp_path, **_random_files(rng))
    for _ in range(12):
        name = rng.choice(sorted(sc.files))
        if name in sc.committed:
            if rng.random() < 0.6:
                sc.undo(name)
            else:
                continue
        else:
            sc.imp(name)
        sc.check()
    sc.close()


# A pool with conflicting rows too: same trade slot, different price. Conflicts are resolved with
# `replace_existing`, so an import can take over a row that two earlier files share.
SLOTS = [
    ("HDFCBANK", HDFC, "2026-04-10", "buy", 10, Decimal("1600.00")),
    ("HDFCBANK", HDFC, "2026-04-10", "sell", 4, Decimal("1650.00")),
    ("INFY", INFY, "2026-04-12", "buy", 5, Decimal("1800.00")),
    ("RELIANCE", RELIANCE, "2026-04-15", "buy", 4, Decimal("2500.00")),
]


def _conflicting_files(rng: random.Random) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for idx in range(rng.randint(3, 5)):
        slots = rng.sample(SLOTS, rng.randint(1, len(SLOTS)))
        body = b"".join(
            f"{sym},{isin},{day},NSE,EQ,{side},{qty},{px + rng.choice([0, 0, 5])},\n".encode()
            for sym, isin, day, side, qty, px in slots
        )
        files[f"f{idx}"] = HEADER + body + b"\n" * idx  # different bytes, so a different file
    return files


@pytest.mark.parametrize("seed", range(30))
def test_random_overlapping_and_conflicting_imports_match_fresh_database(
    tmp_path: Path, seed: int
) -> None:
    rng = random.Random(1000 + seed)
    sc = _scenario(tmp_path, **_conflicting_files(rng))
    sc.resolution = "replace_existing"
    for _ in range(14):
        name = rng.choice(sorted(sc.files))
        if name in sc.committed:
            if rng.random() < 0.6:
                sc.undo(name)
            else:
                continue
        else:
            sc.imp(name)
        sc.check()
    sc.close()


# --------------------------------------------------------------------------------------
# Broker trades settled against a depository file (#14)
# --------------------------------------------------------------------------------------

ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,"
    "order_id,order_execution_time\n"
)
BO = "1208160012345678"


def zerodha(*rows: tuple[str, str, str, str, str, str, str]) -> bytes:
    """Rows are (symbol, isin, date, side, qty, price, trade_id)."""
    lines = [ZERODHA_HEADER]
    for sym, isin, day, side, qty, price, tid in rows:
        lines.append(
            f"{sym},{isin},{day},NSE,EQ,EQ,{side},false,{qty},{price},{tid},9{tid},{day}T10:00:00\n"
        )
    return "".join(lines).encode()


def cdsl(txns: list[tuple[str, str, str, str, str]], holdings: list[tuple[str, str, str]]) -> bytes:
    """UDiFF CSV. txns are (dd-mm-yyyy, isin, CR|DR, qty, narration); holdings (isin, name, qty)."""
    out = [
        f'"BO ID","{BO}"\n"PAN","{PAN}"\n"Period","01-11-2026 to 30-11-2026"\n\n',
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n',
    ]
    for i, (day, isin, drcr, qty, narration) in enumerate(txns):
        out.append(
            f'"{day}","2026{i:03d}","{isin}","SECURITY {isin}","{drcr}","{qty}","0",'
            f'"1208160000000000","{narration}"\n'
        )
    out.append("\n")
    out.append(
        '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
        '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
    )
    for isin, name, qty in holdings:
        out.append(f'"{isin}","{name}","{qty}","0","0","0","{qty}","1000.00"\n')
    return "".join(out).encode()


T1 = ("RELIANCE", RELIANCE, "2026-11-23", "buy", "10", "1000.00", "T1")
T2 = ("RELIANCE", RELIANCE, "2026-11-23", "sell", "3", "1100.00", "T2")
T3 = ("RELIANCE", RELIANCE, "2026-11-25", "buy", "3", "1050.00", "T3")
CREDIT_1 = ("24-11-2026", RELIANCE, "CR", "7.000", "Market Purchase")
CREDIT_2 = ("26-11-2026", RELIANCE, "CR", "3.000", "Market Purchase")


def _depository_files() -> dict[str, bytes]:
    return {
        "older": zerodha(T1),
        "newer": zerodha(T1, T2, T3),
        "cdsl_a": cdsl([CREDIT_1], [(RELIANCE, "RELIANCE", "7.000")]),
        "cdsl_b": cdsl([CREDIT_1, CREDIT_2], [(RELIANCE, "RELIANCE", "10.000")]),
    }


def test_broker_and_depository_files_settle_after_every_undo_order(tmp_path: Path) -> None:
    files = _depository_files()
    for n, order in enumerate(itertools.permutations(files)):
        sc = _scenario(tmp_path / str(n), **files)
        for name in files:
            sc.imp(name)
        sc.check()
        for name in order:
            sc.undo(name)
            sc.check()
        sc.close()


def test_broker_and_depository_files_settle_after_undo_and_reimport(tmp_path: Path) -> None:
    files = _depository_files()
    sc = _scenario(tmp_path, **files)
    for name in files:
        sc.imp(name)
    for name in ("older", "cdsl_a", "newer", "cdsl_b"):
        sc.undo(name)
        sc.check()
    for name in ("cdsl_b", "older", "newer", "cdsl_a"):
        sc.imp(name)
        sc.check()
    for name in ("newer", "cdsl_b"):
        sc.undo(name)
        sc.check()
    assert _state(sc.conn)["reconcile"], "Reconcile still has the surviving statement's rows"
    sc.close()


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_depository_row_changed_by_user_then_undo_and_reimport(tmp_path: Path, change: str) -> None:
    """#89 on a CDSL file: the change stops applying once its import is undone."""
    files = {"cdsl": cdsl([CREDIT_1, CREDIT_2], [(RELIANCE, "RELIANCE", "10.000")])}
    sc = _scenario(tmp_path, **files)
    sc.imp("cdsl")
    event_id = sc.conn.execute(
        "SELECT id FROM ledger_events WHERE event_type = 'TRANSFER_IN' ORDER BY id LIMIT 1"
    ).fetchone()[0]
    if change == "edit":
        edit_event(sc.conn, event_id, amount="7000", cost_known=True)
    else:
        assert delete_events(sc.conn, [event_id]) == 1
    sc.undo("cdsl")
    sc.imp("cdsl")
    sc.check()
    sc.close()


# --------------------------------------------------------------------------------------
# Demat opening balances that real trades supersede
# --------------------------------------------------------------------------------------

DEMAT = "12081600-99998888"


def _opening_balance_files() -> dict[str, tuple[bytes, str, dict[str, object]]]:
    a = [CAS_ROWS[0], CAS_ROWS[1]]
    b = [CAS_ROWS[0], (INFY, "INFY Ltd", "5", "2000"), CAS_ROWS[2]]
    trades = tradebook(
        b"HDFCBANK,INE040A01034,2026-01-10,NSE,EQ,buy,10,1650.00,Z-1\n",
        b"INFY,INE009A01021,2026-01-11,NSE,EQ,buy,5,1500.00,Z-2\n",
    )
    base = [("INE467B01029", "TCS Ltd", "3", "3500")]
    return {
        # Always committed, so the demat account exists before any broker file is linked to it.
        "base": (b"%PDF-1.4 made-up cas base", "base.pdf", {"cas": _demat_cas(base)}),
        "cas_a": (b"%PDF-1.4 made-up cas a", "cas_a.pdf", {"cas": _demat_cas(a)}),
        "cas_b": (b"%PDF-1.4 made-up cas b", "cas_b.pdf", {"cas": _demat_cas(b)}),
        "trades": (trades, "trades.csv", {"link_to": DEMAT}),
        "more": (
            tradebook(b"RELIANCE,INE002A01018,2026-01-12,NSE,EQ,buy,4,2500.00,Z-3\n") + b"\n",
            "more.csv",
            {"link_to": DEMAT},
        ),
    }


def test_overlapping_cas_statements_and_superseding_trades_all_orders(tmp_path: Path) -> None:
    files = _opening_balance_files()
    others = [name for name in files if name != "base"]
    for n, order in enumerate(itertools.permutations(others)):
        sc = Scenario(tmp_path / str(n), dict(files))
        for name in ("base", "cas_a", "cas_b", "trades", "more"):
            sc.imp(name)
        sc.check()
        for name in order:
            sc.undo(name)
            sc.check()
        for name in reversed(order):
            sc.imp(name)
            sc.check()
        sc.close()


@pytest.mark.parametrize("seed", range(25))
def test_random_cas_and_trade_sequences_match_fresh_database(tmp_path: Path, seed: int) -> None:
    rng = random.Random(5000 + seed)
    sc = Scenario(tmp_path, _opening_balance_files())
    sc.imp("base")
    for _ in range(12):
        name = rng.choice(sorted(set(sc.files) - {"base"}))
        if name in sc.committed:
            if rng.random() < 0.6:
                sc.undo(name)
            else:
                continue
        else:
            sc.imp(name)
        sc.check()
    sc.close()


# --------------------------------------------------------------------------------------
# Regression sequences found by random search (one trade, four files, `replace_existing`)
# --------------------------------------------------------------------------------------


def _one_slot_files(row: str, odd_price: str, usual_price: str) -> dict[str, bytes]:
    """Five tradebooks (f0..f4) of one trade; f0 has `odd_price`, the others `usual_price`."""
    out: dict[str, bytes] = {}
    for idx in range(5):
        price = odd_price if idx == 0 else usual_price
        out[f"f{idx}"] = HEADER + row.format(price=price).encode() + b"\n" * idx
    return out


def _run_sequence(tmp_path: Path, files: dict[str, bytes], steps: str) -> None:
    sc = _scenario(tmp_path, **files)
    sc.resolution = "replace_existing"
    for step in steps.split(", "):
        verb, name = step.split(" ")
        (sc.imp if verb == "import" else sc.undo)(name)
        sc.check()
    sc.close()


def test_one_trade_in_four_files_is_never_counted_twice_infy(tmp_path: Path) -> None:
    files = _one_slot_files(
        "INFY,INE009A01021,2026-04-12,NSE,EQ,buy,5,{price},\n", "1805.00", "1800.00"
    )
    steps = "import f4, import f0, import f1, import f2, undo f0, import f0, undo f1, undo f0"
    _run_sequence(tmp_path, files, steps)


def test_one_trade_in_four_files_is_never_counted_twice_reliance(tmp_path: Path) -> None:
    files = _one_slot_files(
        "RELIANCE,INE002A01018,2026-04-15,NSE,EQ,buy,4,{price},\n", "2505.00", "2500.00"
    )
    steps = (
        "import f4, import f2, import f0, undo f2, import f1, import f2, undo f0, import f0, "
        "undo f1, undo f0"
    )
    _run_sequence(tmp_path, files, steps)


def test_search_sequence_that_followed_chains_of_replacements_wrongly(tmp_path: Path) -> None:
    """f0..f2 hold INFY at 1800.00, f3 and f4 at 1805.00; found by random search (seed 701785)."""
    row = "INFY,INE009A01021,2026-04-12,NSE,EQ,buy,5,{price},\n"
    files = {
        f"f{idx}": HEADER + row.format(price="1800.00" if idx < 3 else "1805.00").encode() + b"\n" * idx
        for idx in range(5)
    }
    steps = (
        "import f0, import f2, import f4, import f3, undo f2, import f1, import f2, undo f1, "
        "undo f4, import f4, undo f4"
    )
    _run_sequence(tmp_path, files, steps)
