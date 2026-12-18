"""Undo replays the surviving imports on a scratch ledger (#55, #89, #94).

The expected result of every sequence is "the actions that survive, done in order on a fresh
database": every import still committed (with the same conflict choices), manual entries, and each
edit or delete at the point it was made, on the row a surviving import held then (if none did, it
went with the import it was made on). All PANs and statements are made up.
"""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

import chavanni.core.ingest.pipeline as pipeline
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.mutations import delete_events, edit_event
from test_import_undo_shared_rows import (
    HDFC,
    INFY,
    PAN,
    R_BUY1,
    R_BUY2,
    R_INFY,
    RELIANCE,
    _conflicting_files,
    _import,
    _setup,
    _state,
    tradebook,
)


def _dump(conn: sqlite3.Connection) -> list[str]:
    return list(conn.iterdump())


# --------------------------------------------------------------------------------------
# A failed or refused undo changes nothing
# --------------------------------------------------------------------------------------


def _two_overlapping(tmp_path: Path):
    cfg, conn = _setup(tmp_path)
    _, a = _import(conn, cfg, tradebook(R_BUY1, R_BUY2), "a.csv")
    _, b = _import(conn, cfg, tradebook(R_BUY2, R_INFY), "b.csv")
    return cfg, conn, a, b


def test_failure_while_appending_leaves_the_database_unchanged(tmp_path: Path) -> None:
    _cfg, conn, a, _b = _two_overlapping(tmp_path)
    before = _dump(conn)
    real = pipeline._insert_row_copy

    def fail_on_a_live_copy(*args, **kwargs):
        if args[0] is conn:  # the reversals are in by now; the first appended row fails
            raise RuntimeError("disk full")
        return real(*args, **kwargs)

    with patch.object(pipeline, "_insert_row_copy", fail_on_a_live_copy):
        with pytest.raises(RuntimeError):
            reverse_import(conn, a.import_file_id)
    assert _dump(conn) == before
    # Nothing is half done: the undo works once the fault is gone.
    reverse_import(conn, a.import_file_id)
    assert conn.execute("SELECT status FROM import_files WHERE id = ?", (a.import_file_id,)).fetchone()[0] == "reversed"
    conn.close()


def test_failure_while_replaying_leaves_the_database_unchanged(tmp_path: Path) -> None:
    _cfg, conn, a, _b = _two_overlapping(tmp_path)
    before = _dump(conn)
    with patch.object(pipeline, "_import_transaction", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            reverse_import(conn, a.import_file_id)
    assert _dump(conn) == before
    conn.close()


def test_import_saved_before_stored_content_is_refused_and_nothing_changes(tmp_path: Path) -> None:
    cfg, conn, a, b = _two_overlapping(tmp_path)
    # Make `a` look like an import of the previous release: no stored copy of what it held.
    conn.execute("DELETE FROM import_commits WHERE import_file_id = ?", (a.import_file_id,))
    before = _dump(conn)
    with pytest.raises(IngestionError, match="Nothing was changed"):
        reverse_import(conn, a.import_file_id)
    # `b` shares HDFC with `a`, so it is refused too: the replay would need `a`'s content.
    with pytest.raises(IngestionError, match="Nothing was changed"):
        reverse_import(conn, b.import_file_id)
    assert _dump(conn) == before
    # An import on an instrument nobody else touches can still be undone.
    _, c = _import(conn, cfg, tradebook(b"RELIANCE,INE002A01018,2026-04-15,NSE,EQ,buy,4,2500.00,Z-5\n"), "c.csv")
    reverse_import(conn, c.import_file_id)
    assert conn.execute("SELECT status FROM import_files WHERE id = ?", (c.import_file_id,)).fetchone()[0] == "reversed"
    conn.close()


DAMAGE = {
    "content is not JSON": ("content", "'{not json'"),
    "content is a list": ("content", "'[]'"),
    "instruments is not JSON": ("instruments", "'oops'"),
    "instruments is a number": ("instruments", "'123'"),
    "statement is missing": ("content", "json_remove(content, '$.statement')"),
    "statement is a number": ("content", "json_set(content, '$.statement', 5)"),
    "answers is a list": ("content", "json_set(content, '$.answers', json('[1]'))"),
    "account_ids is a number": ("content", "json_set(content, '$.account_ids', 7)"),
    "account_ids names no account": ("content", "json_set(content, '$.account_ids.' || (SELECT key FROM json_each(json_extract(content, '$.account_ids')) LIMIT 1), 9999)"),
    "a quantity is not a decimal": (
        "content",
        "json_set(content, '$.statement.events[0].quantity', 'NOT_A_DECIMAL')",
    ),
    "a date is not a date": (
        "content",
        "json_set(content, '$.statement.events[0].trade_date', 'yesterday')",
    ),
    "a resolution is unknown": ("content", "json_set(content, '$.resolutions.0', 'shrug')"),
    "beside is a number": ("content", "json_set(content, '$.beside', 3)"),
}


# The content of the import being undone is never read (only its instruments), so it can't block the undo.
DAMAGED = [(d, "other") for d in sorted(DAMAGE)] + [
    (d, "own") for d in sorted(DAMAGE) if DAMAGE[d][0] == "instruments"
]


@pytest.mark.parametrize(("damage", "which"), DAMAGED)
def test_damaged_stored_content_is_refused_with_a_clear_error_and_nothing_changes(
    tmp_path: Path, damage: str, which: str
) -> None:
    cfg, conn, a, b = _two_overlapping(tmp_path)
    column, expression = DAMAGE[damage]
    victim, undone = (a, a) if which == "own" else (b, a)
    conn.execute(
        f"UPDATE import_commits SET {column} = {expression} WHERE import_file_id = ?",
        (victim.import_file_id,),
    )
    before = _dump(conn)
    with pytest.raises(IngestionError, match="damaged.*Nothing was changed"):
        reverse_import(conn, undone.import_file_id)
    assert _dump(conn) == before
    conn.close()


def test_an_import_that_cannot_be_imported_again_refuses_the_undo_and_says_which(tmp_path: Path) -> None:
    """A file filed to an account chosen after its preview: its preview can disagree with its commit
    once the other imports are gone. The undo says so, in its own words, and changes nothing."""
    _cfg, conn, a, b = _two_overlapping(tmp_path)
    before = _dump(conn)
    real = pipeline._import_transaction

    def refuse_the_replayed_commit(*args, **kwargs):
        if kwargs.get("record") is False:  # only the replay's
            raise IngestionError("Commit refused: a duplicate row changed. Preview the file again.")
        return real(*args, **kwargs)

    with patch.object(pipeline, "_import_transaction", refuse_the_replayed_commit):
        with pytest.raises(IngestionError) as refused:
            reverse_import(conn, a.import_file_id)
    assert f"Import #{b.import_file_id} would have to be imported again for this undo" in str(refused.value)
    assert "Nothing was changed" in str(refused.value)
    assert _dump(conn) == before
    conn.close()


def test_damaged_stored_content_gives_a_400_through_the_api(tmp_path: Path) -> None:
    from test_depository_settlement import _api_client

    cfg, conn, a, _b = _two_overlapping(tmp_path)
    conn.execute(
        "UPDATE import_commits SET content = 'garbage' WHERE import_file_id != ?", (a.import_file_id,)
    )
    def ledger_tables() -> list[list[tuple]]:
        return [
            [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1")]
            for t in ("ledger_events", "import_files", "import_commits", "statement_snapshots")
        ]

    before = ledger_tables()
    with _api_client(cfg, conn) as client:
        resp = client.post(
            f"/api/imports/{a.import_file_id}/reverse", headers={"Origin": "https://localhost"}
        )
    assert resp.status_code == 400, resp.text
    assert "damaged" in resp.json()["detail"] and "Nothing was changed" in resp.json()["detail"]
    assert ledger_tables() == before
    conn.close()


def test_stored_content_is_exact_text_and_dropped_with_the_undo(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    raw = tradebook(b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,10.125,1600.0050,Z-1\n")
    _, res = _import(conn, cfg, raw, "a.csv")
    content = json.loads(conn.execute("SELECT content FROM import_commits").fetchone()[0])
    text = json.dumps(content["statement"])
    assert "10.125" in text and "1600.0050" in text  # Decimal text, not a float
    reverse_import(conn, res.import_file_id)
    assert conn.execute("SELECT count(*) FROM import_commits").fetchone()[0] == 0
    conn.close()


# --------------------------------------------------------------------------------------
# Random sequences: per-file conflict choices, manual entries, edits and deletes
# --------------------------------------------------------------------------------------

CHOICES = ["replace_existing", "keep_both", "skip", "mixed"]
ACTIVE = """
    SELECT le.* FROM ledger_events le WHERE le.event_type != 'REVERSAL' AND NOT EXISTS (
        SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)
"""


def _do_import(conn, cfg, raw: bytes, name: str, choice: str) -> int:
    prev = preview_import(conn, raw, name)

    def pick(row_index: int) -> str:
        if choice == "mixed":
            return ["replace_existing", "keep_both", "skip"][row_index % 3]
        return choice

    resolutions = {d.row_index: pick(d.row_index) for d in prev.diff_events if d.status == "conflict"}
    res = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions=resolutions or None,
    )
    return res.import_file_id


def _prepare(path: Path):
    cfg, conn = _setup(path)
    for isin, name in ((HDFC, "HDFC Bank"), (INFY, "Infosys"), (RELIANCE, "Reliance")):
        conn.execute(
            "INSERT OR IGNORE INTO instruments (kind, isin, exchange, name) VALUES ('equity', ?, 'NSE', ?)",
            (isin, name),
        )
    return cfg, conn


def _manual_add(conn, isin: str, day: str, qty: str) -> int:
    now = datetime.now(UTC).isoformat()
    conn.execute("INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)", (PAN, now))
    row = conn.execute("SELECT id FROM accounts WHERE institution = 'Manual' AND external_id = 'MAN1'").fetchone()
    acc = (
        int(row[0])
        if row
        else int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
                "owner_confirmed_at, status, created_at) VALUES ('demat', 'Manual', 'MAN1', ?, 'single', ?, 'active', ?)",
                (PAN, now, now),
            ).lastrowid
        )
    )
    inst = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()[0])
    return int(
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, "
            "amount, fees, currency, source_kind, dedup_key, occurrence_index, detail, created_at) "
            "VALUES ('BUY', ?, ?, ?, ?, '1000.00', ?, '0', 'INR', 'manual', ?, 0, '{}', ?)",
            (acc, inst, day, qty, str(Decimal(qty) * 1000), f"MANUAL|{isin}|{day}|{qty}|{now}", now),
        ).lastrowid
    )


def _root(conn, row: sqlite3.Row) -> sqlite3.Row:
    for _ in range(20):
        base = json.loads(row["detail"] or "{}").get("edited_from_event_id")
        if base is None:
            break
        row = conn.execute("SELECT * FROM ledger_events WHERE id = ?", (base,)).fetchone()
    return row


def _identity(conn, row: sqlite3.Row) -> tuple:
    root = _root(conn, row)
    if root["source_kind"] == "manual":
        isin = conn.execute("SELECT isin FROM instruments WHERE id = ?", (root["instrument_id"],)).fetchone()[0]
        return ("manual", isin, root["quantity"])
    return ("import", root["dedup_key"])


class _Sequence:
    def __init__(self, tmp: Path, files: dict[str, bytes], rng: random.Random, *, manual: bool) -> None:
        self.tmp, self.files, self.rng, self.manual = tmp, files, rng, manual
        self.cfg, self.conn = _prepare(tmp / "live")
        self.ops: list[tuple] = []
        self.committed: dict[str, dict] = {}
        self.by_file_id: dict[int, dict] = {}
        self.log: list[str] = []
        self.unasked: list[tuple[int, str]] = []
        self.counter = 0

    def imp(self, name: str) -> None:
        choice = self.rng.choice(CHOICES)
        inst = {"name": name, "choice": choice, "alive": True}
        inst["file_id"] = _do_import(self.conn, self.cfg, self.files[name], f"{name}.csv", choice)
        self.committed[name] = inst
        self.by_file_id[inst["file_id"]] = inst
        self.ops.append(("imp", inst))
        self.log.append(f"import {name} [{choice}]")

    def undo(self, name: str) -> None:
        inst = self.committed.pop(name)
        real_apply = pipeline._apply_replay

        def spy(conn, replay, scope, now):
            self.unasked.extend(replay.unasked)
            return real_apply(conn, replay, scope, now)

        with patch.object(pipeline, "_apply_replay", spy):
            reverse_import(self.conn, inst["file_id"])
        inst["alive"] = False
        self.ops.append(("undo", inst))
        self.log.append(f"undo {name}")

    def add(self) -> None:
        isin, day = self.rng.choice([(HDFC, "2026-04-10"), (INFY, "2026-04-12"), (RELIANCE, "2026-04-15")])
        self.counter += 1
        qty = str(3 + self.counter)
        _manual_add(self.conn, isin, day, qty)
        self.ops.append(("add", (isin, day, qty)))
        self.log.append(f"manual add {isin} {qty}")

    def change(self, what: str) -> None:
        rows = [r for r in self.conn.execute(ACTIVE) if r["event_type"] in ("BUY", "SELL")]
        if not rows:
            return
        row = self.rng.choice(rows)
        args = {}
        if what == "edit":
            args = {
                "quantity": str(self.rng.randint(1, 9)),
                "price": f"{self.rng.randint(900, 1900)}.50",
                "confirm_shortfall": True,
            }
            edit_event(self.conn, int(row["id"]), **args)
        else:
            delete_events(self.conn, [int(row["id"])], confirm_shortfall=True)
        self.ops.append((what, _identity(self.conn, row), args))
        self.log.append(f"{what} {args}")

    def expected(self):
        cfg, conn = _prepare(self.tmp / "fresh")
        for op in self.ops:
            if op[0] == "imp":
                if op[1]["alive"]:
                    _do_import(conn, cfg, self.files[op[1]["name"]], op[1]["name"] + ".csv", op[1]["choice"])
            elif op[0] == "add":
                _manual_add(conn, *op[1])
            elif op[0] in ("edit", "delete"):
                # Done wherever the row is held at that point, skipped when no surviving import has it.
                for row in conn.execute(ACTIVE).fetchall():
                    if _identity(conn, row) == op[1]:
                        if op[0] == "edit":
                            edit_event(conn, int(row["id"]), **op[2])
                        else:
                            delete_events(conn, [int(row["id"])], confirm_shortfall=True)
                        break
        state = _state(conn)
        conn.close()
        shutil.rmtree(self.tmp / "fresh")
        return state


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("seed", range(12))
def test_random_sequences_with_choices_and_user_changes_match_fresh_database(
    tmp_path: Path, seed: int, manual: bool
) -> None:
    rng = random.Random(9000 + seed + (500 if manual else 0))
    files = _conflicting_files(rng)
    run = _Sequence(tmp_path, files, rng, manual=manual)
    for _ in range(rng.randint(8, 16)):
        if manual and rng.random() < 0.35:
            pick = rng.random()
            if pick < 0.34:
                run.add()
            else:
                run.change("edit" if pick < 0.67 else "delete")
        else:
            name = rng.choice(sorted(files))
            if name in run.committed:
                if rng.random() < 0.6:
                    run.undo(name)
                    if run.unasked:
                        # A conflict nobody ever answered (it was a duplicate when the file was
                        # imported): the expected result is not defined by the sequence alone.
                        break
                else:
                    continue
            else:
                run.imp(name)
        assert _state(run.conn) == run.expected(), run.log
    run.conn.close()


# --------------------------------------------------------------------------------------
# What the replay must see: the accounts, PANs and choices the original commit ended with
# --------------------------------------------------------------------------------------

PAN2 = "FGHIJ5678K"
ACME = "INE0AC001010"
ZERODHA_KEY = "demat:Zerodha:ZERODHA-PRIMARY"


def _zerodha(*rows: tuple[str, str, str, str, str]) -> bytes:
    """Rows are (date, side, qty, price, trade_id) of ACME."""
    from test_import_undo_shared_rows import zerodha

    return zerodha(*[("ACME", ACME, d, side, q, p, t) for d, side, q, p, t in rows])


def _import_as(conn, cfg, raw: bytes, name: str, pan: str | None = PAN, *, link_to: int | None = None):
    prev = preview_import(conn, raw, name)
    overrides = {u.account_key: link_to for u in prev.unconfirmed_accounts} if link_to else None
    res = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations=(
            None if pan is None else {u.account_key: pan for u in prev.unconfirmed_accounts}
        ),
        account_overrides=overrides,
    )
    return res.import_file_id


def _held(conn) -> dict[str, tuple[Decimal, Decimal | None]]:
    """(units, cost) of ACME per PAN, from the ledger as the app reads it."""
    from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots

    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    out = {}
    for pan in (PAN, PAN2):
        for h in compute_holdings(ledger, rep, pan=pan):
            if h.isin == ACME:
                out[pan] = (h.units, h.cost_basis)
    return out


def test_undo_keeps_other_pans_trades_when_two_pans_share_the_zerodha_account_name(
    tmp_path: Path,
) -> None:
    cfg, conn = _setup(tmp_path)
    p1 = _import_as(conn, cfg, _zerodha(("2024-03-01", "buy", "5", "100.00", "1001")), "p1.csv", PAN)
    _import_as(conn, cfg, _zerodha(("2024-04-10", "buy", "10", "150.00", "2001")), "p2a.csv", PAN2)
    _import_as(conn, cfg, _zerodha(("2024-04-11", "buy", "10", "150.00", "2002")), "p2b.csv", PAN2)
    assert _held(conn)[PAN2][0] == Decimal("20")
    reverse_import(conn, p1)
    assert _held(conn) == {PAN2: (Decimal("20"), Decimal("3000.00"))}
    conn.close()


def test_undo_keeps_trades_of_files_linked_to_a_demat_account(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    now = datetime.now(UTC).isoformat()
    conn.execute("INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, ?)", (PAN, now))
    demat = int(
        conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, status, created_at)"
            " VALUES ('demat', 'CDSL', '1208160011112222', ?, 'single', 'active', ?)",
            (PAN, now),
        ).lastrowid
    )
    za = _import_as(conn, cfg, _zerodha(("2024-04-10", "buy", "10", "150.00", "3001")), "za.csv", link_to=demat)
    _import_as(conn, cfg, _zerodha(("2024-04-11", "buy", "10", "150.00", "3002")), "zb.csv", link_to=demat)
    zc = _import_as(conn, cfg, _zerodha(("2024-07-01", "buy", "2", "210.00", "3003")), "zc.csv", link_to=demat)
    assert _held(conn)[PAN][0] == Decimal("22")
    reverse_import(conn, zc)
    assert _held(conn) == {PAN: (Decimal("20"), Decimal("3000.00"))}
    reverse_import(conn, za)
    assert _held(conn) == {PAN: (Decimal("10"), Decimal("1500.00"))}
    conn.close()


def test_undo_keeps_a_trade_in_another_account_that_a_pan_less_file_never_matched(
    tmp_path: Path,
) -> None:
    """The first Zerodha file has no PAN: its rows were never compared with other accounts."""
    cfg, conn = _setup(tmp_path)
    universal = (
        b"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        + f"TESTBROKER,{PAN},equity,{ACME},ACME,Acme Ltd,BUY,2024-04-10,10,150.00,1500.00,0\n".encode()
    )
    _import_as(conn, cfg, universal, "tb1.csv", PAN)
    _import_as(conn, cfg, _zerodha(("2024-04-11", "buy", "10", "150.00", "4001")), "z1.csv", PAN)
    z2 = _import_as(conn, cfg, _zerodha(("2024-07-01", "buy", "1", "200.00", "4002")), "z2.csv", PAN)
    assert _held(conn)[PAN][0] == Decimal("21")
    reverse_import(conn, z2)
    assert _held(conn) == {PAN: (Decimal("20"), Decimal("3000.00"))}
    conn.close()
