"""Issue #154: which purchases a sale uses with two demats or two brokers.

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from chavanni.core.ledger.account_links import AccountLinks, account_links
from chavanni.core.ledger.engine import replay_lots
from chavanni.core.tax.gains import realized_gains
from test_unknown_date_order import PAN, Book

D = Decimal
FY = "2025-26"


def _book_with_links(b: Book, links: dict[int, int] | None = None):
    ledger = b.ledger()
    if links:
        ledger.account_links = dict(links)
    return ledger


def test_link_resolution_user_files_single_and_unknown():
    b = Book()
    broker = b.account("Z001", kind="broker", institution="Zerodha")
    a = b.account("D001", kind="demat", institution="CDSL")
    b2 = b.account("D002", kind="demat", institution="CDSL")
    ledger = _book_with_links(b)
    links = account_links(ledger)
    assert links.demat_of(broker) is None
    assert links.possible_demats(broker) == (a, b2)
    assert not links.same_demat(broker, a)
    # The person's stored choice wins.
    ledger.account_links = {broker: a}
    chosen = account_links(ledger, use_cache=False)
    assert chosen.demat_of(broker) == a
    assert chosen.source(broker) == "user"
    assert chosen.same_demat(broker, a) and not chosen.same_demat(broker, b2)
    # Removing it makes the link unknown again.
    ledger.account_links = {}
    assert account_links(ledger, use_cache=False).demat_of(broker) is None
    # One demat in all records resolves to it (as before #154).
    b3 = Book()
    only_broker = b3.account("Z001", kind="broker", institution="Zerodha")
    only_demat = b3.account("D001", kind="demat", institution="CDSL")
    only = account_links(_book_with_links(b3))
    assert only.demat_of(only_broker) == only_demat
    assert only.source(only_broker) == "only"


def test_cdsl_rows_prove_the_demat_in_both_import_orders_and_contradiction_proves_nothing():
    dep = {"cdsl_depository_txn": True, "narration": "Market Purchase"}

    def build(order: tuple[str, ...], *, contradiction: bool = False) -> AccountLinks:
        b = Book()
        broker = b.account("Z001", kind="broker", institution="Zerodha")
        a = b.account("D001", kind="demat", institution="CDSL")
        other = b.account("D002", kind="demat", institution="CDSL")
        inst = b.instrument()
        rows = {
            "broker_buy": lambda: b.event(
                "BUY", "2025-05-05", "10", "100", acc=broker, inst=inst, price="10"
            ),
            "credit_a": lambda: b.event(
                "TRANSFER_IN", "2025-05-07", "10", "0", acc=a, inst=inst, detail=dict(dep)
            ),
            "broker_sell": lambda: b.event(
                "SELL", "2025-05-20", "10", "150", acc=broker, inst=inst, price="15"
            ),
            "debit_b": lambda: b.event(
                "TRANSFER_OUT",
                "2025-05-22",
                "10",
                "0",
                acc=(other if contradiction else a),
                inst=inst,
                detail={**dep, "narration": "Market Sale"},
            ),
        }
        for name in order:
            rows[name]()
        return account_links(_book_with_links(b))

    names = ("broker_buy", "credit_a", "broker_sell", "debit_b")
    for order in (names, tuple(reversed(names))):
        links = build(order)
        broker = next(i for i, a in links.ledger.accounts.items() if a.kind == "broker")
        a = next(i for i, acc in links.ledger.accounts.items() if acc.external_id == "D001")
        assert links.demat_of(broker) == a
        assert links.source(broker) == "files"
    # The same broker's trades appearing in two demats is a contradiction: nothing is proven.
    links = build(names, contradiction=True)
    broker = next(i for i, acc in links.ledger.accounts.items() if acc.kind == "broker")
    assert links.demat_of(broker) is None
    assert links.source(broker) is None


# --------------------------------------------------------------------------------------
# Storage, archive and the user action
# --------------------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from ca_world import PAN_A, PAN_B, World  # noqa: E402
from chavanni.core.config import Config  # noqa: E402
from chavanni.core.db.connect import connect_rw, write_tx  # noqa: E402
from chavanni.core.db.migrate import migrate  # noqa: E402
from chavanni.core.ingest.models import IngestionError  # noqa: E402
from chavanni.core.ingest.pipeline import commit_import, preview_import  # noqa: E402
from chavanni.core.ledger.account_links import set_account_link  # noqa: E402
from chavanni.core.ledger.user_actions import ACTION_KINDS  # noqa: E402
from chavanni.core.ledger_export import export_ledger_archive  # noqa: E402
from test_isin_review2_fixes import _damage_archive  # noqa: E402


def _broker(w: World, pan: str = PAN_A, ext: str = "Z001", institution: str = "Zerodha") -> int:
    with write_tx(w.conn):
        return int(
            w.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('broker', ?, ?, ?, '2026-01-01')",
                (institution, ext, pan),
            ).lastrowid
        )


def _empty_db(tmp_path: Path, name: str) -> tuple[Config, object]:
    cfg = Config.load(data_dir=tmp_path / name / "data", config_dir=tmp_path / name / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _demat_db(w: World, pan: str, ext: str, institution: str = "CDSL") -> int:
    with write_tx(w.conn):
        return int(
            w.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('demat', ?, ?, ?, '2026-01-01')",
                (institution, ext, pan),
            ).lastrowid
        )


def test_account_link_is_recorded_validated_and_round_trips_through_archive(tmp_path: Path):
    w = World(tmp_path)
    broker = _broker(w)
    broker_b = _broker(w, PAN_B, "Z002")
    demat_a = _demat_db(w, PAN_A, "D001")
    demat_b = _demat_db(w, PAN_B, "D002")
    # Only active accounts of the same holder can be linked, broker to demat.
    with pytest.raises(ValueError, match="same holder"):
        set_account_link(w.conn, broker, demat_b)
    with pytest.raises(ValueError, match="demat"):
        set_account_link(w.conn, demat_a, demat_a)
    with pytest.raises(ValueError, match="broker"):
        set_account_link(w.conn, demat_a, broker)
    with pytest.raises(ValueError, match="broker"):
        set_account_link(w.conn, demat_a, demat_b)
    assert w.conn.execute("SELECT count(*) FROM account_links").fetchone()[0] == 0
    assert w.conn.execute("SELECT count(*) FROM user_actions").fetchone()[0] == 0
    # Failure left nothing behind; a valid link is stored and recorded as a user action.
    set_account_link(w.conn, broker, demat_a)
    assert [
        tuple(r)
        for r in w.conn.execute("SELECT account_id, holds_in_account_id FROM account_links")
    ] == [(broker, demat_a)]
    action = w.conn.execute("SELECT kind, instrument_id, content FROM user_actions").fetchone()
    assert action["kind"] == "link" and action["instrument_id"] is None
    assert "link" in ACTION_KINDS
    # Replacing and removing are user actions too; owner change drops the link.
    three = _demat_db(w, PAN_A, "D003")
    set_account_link(w.conn, broker, three)
    assert w.conn.execute("SELECT holds_in_account_id FROM account_links WHERE account_id = ?", (broker,)).fetchone()[0] == three
    set_account_link(w.conn, broker, demat_a)
    set_account_link(w.conn, broker, three)
    with write_tx(w.conn):
        w.conn.execute("UPDATE accounts SET owner_pan = ? WHERE id = ?", (PAN_B, three))
    assert w.conn.execute("SELECT count(*) FROM account_links").fetchone()[0] == 0

    set_account_link(w.conn, broker, demat_a)
    archive = export_ledger_archive(w.conn)
    cfg2, conn2 = _empty_db(tmp_path, "roundtrip")
    try:
        prev = preview_import(conn2, archive, "ledger.zip")
        commit_import(conn2, cfg2, prev, archive)
        assert [
            tuple(r)
            for r in conn2.execute(
                "SELECT account_id, holds_in_account_id FROM account_links"
            )
        ] == [(broker, demat_a)]
        links = conn2.execute("SELECT kind, instrument_id FROM user_actions WHERE kind = 'link'").fetchall()
        assert links and all(r["instrument_id"] is None for r in links)
    finally:
        conn2.close()
    w.conn.close()

    # A damaged link row is refused as strictly as the form.
    def set_cell(col: str, value: str):
        def edit(rows):
            idx = rows[0].index(col)
            rows[1][idx] = value
        return lambda archive_bytes: _damage_archive(archive_bytes, "account_links.csv", edit)

    bad = [
        (set_cell("holds_in_account_id", str(demat_b)), "same holder"),
        (set_cell("holds_in_account_id", str(broker_b)), "demat"),
        (set_cell("account_id", str(demat_a)), "broker"),
        (set_cell("account_id", "999999"), "unknown"),
        (set_cell("holds_in_account_id", ""), "whole number"),
    ]
    for mutated, message in bad:
        data = mutated(archive)
        cfg3, conn3 = _empty_db(tmp_path, f"bad{abs(hash(data))}")
        try:
            with pytest.raises(IngestionError, match=message):
                preview_import(conn3, data, "bad.zip")
            assert conn3.execute("SELECT count(*) FROM account_links").fetchone()[0] == 0
        finally:
            conn3.close()
