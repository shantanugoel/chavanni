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
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

import chavanni.core.ingest.pipeline.undo as pipeline
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.mutations import delete_events, edit_event, insert_manual_event
from tests.ingest.test_import_undo_shared_rows import (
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
    conn.execute("DELETE FROM saved_records WHERE scope = ?", (f"commits:{a.import_file_id}",))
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
    # What a checksum catches that a check of each field would have to name (all refused alike).
    "a quantity is NaN": ("content", "json_set(content, '$.statement.events[0].quantity', 'NaN')"),
    "a quantity is sNaN": ("content", "json_set(content, '$.statement.events[0].quantity', 'sNaN')"),
    "a price is Infinity": ("content", "json_set(content, '$.statement.events[0].price', 'Infinity')"),
    "an amount is -Infinity": (
        "content",
        "json_set(content, '$.statement.events[0].amount', '-Infinity')",
    ),
    "a fee is huge": ("content", "json_set(content, '$.statement.events[0].fees', '1e100000000')"),
    "an amount has 200 digits": (
        "content",
        "json_set(content, '$.statement.events[0].amount', printf('%.200d', 9))",
    ),
    "a quantity is negative": ("content", "json_set(content, '$.statement.events[0].quantity', '-10')"),
    "an event detail is a list": (
        "content",
        "json_set(content, '$.statement.events[0].detail', json('[\"not\", \"a\", \"dict\"]'))",
    ),
    "an occurrence index is text": (
        "content",
        "json_set(content, '$.statement.events[0].occurrence_index', 'zero')",
    ),
    # Whatever `instruments` holds, a record whose checksum does not match is refused, never read.
    "instruments is a broken object": ("instruments", "'{not_list'"),
    "instruments is an object": ("instruments", "'{\"a\": 1}'"),
    "instruments is text": ("instruments", "'\"RELIANCE\"'"),
    "instruments is a list of text": ("instruments", "'[\"a\", 1]'"),
    "instruments is empty text": ("instruments", "''"),
    "instruments names no instrument": ("instruments", "'[99999]'"),
    "instruments is empty": ("instruments", "'[]'"),
    "an answer is not an answer": ("content", "json_set(content, '$.answers.X', 'bogus_answer')"),
    "account_ids is empty": ("content", "json_set(content, '$.account_ids', json('{}'))"),
    "beside holds a flag": ("content", "json_set(content, '$.beside', json('{\"0\": [[true, \"k\"]]}'))"),
    "holder_names is text": (
        "content",
        "json_set(content, '$.statement.accounts[0].holder_names', 'Alice')",
    ),
    "a PAN is not a PAN": (
        "content",
        "json_set(content, '$.confirmations.' || (SELECT key FROM json_each(json_extract(content, '$.account_ids')) LIMIT 1), 'NOTAPAN')",
    ),
    "the checksum is wrong": ("checksum", "'0000'"),
    "the content hash is wrong": ("content_sha", "'0000'"),
    "the file is another file": (
        "import_file_id",
        "(SELECT min(id) FROM import_files WHERE id != import_commits.import_file_id)",
    ),
    "the order is changed": ("seq", "seq + 100"),
}


# The content of the import being undone is never read (only its instruments), so it can't block the undo.
DAMAGED = [(d, "other") for d in sorted(DAMAGE)] + [
    (d, "own") for d in sorted(DAMAGE) if DAMAGE[d][0] != "content"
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


ACTION_DAMAGE = {
    "the content is changed": ("content", "'{\"row\": {}, \"args\": {}}'"),
    "the content is not JSON": ("content", "'{oops'"),
    "the kind is changed": ("kind", "'delete'"),
    "the instrument is changed": (
        "instrument_id",
        "(SELECT max(id) FROM instruments WHERE id != user_actions.instrument_id)",
    ),
    "the place among the imports is changed": ("after_commit", "after_commit + 1"),
    "the content hash is wrong": ("content_sha", "'0000'"),
    "the checksum is wrong": ("checksum", "'0000'"),
}


def _import_with_a_user_action(tmp_path: Path, isin: str):
    """Two overlapping imports, a user edit of a row of `isin` and an import on another instrument."""
    cfg, conn, a, b = _two_overlapping(tmp_path)
    edit_event(
        conn,
        int(
            conn.execute(
                "SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id "
                "WHERE i.isin = ? AND le.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM ledger_events r "
                "WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id) LIMIT 1",
                (isin,),
            ).fetchone()[0]
        ),
        quantity="1",
    )
    return cfg, conn, a, b


@pytest.mark.parametrize("damage", sorted(ACTION_DAMAGE))
@pytest.mark.parametrize("on", ["the instruments of the undo", "another instrument"])
def test_a_damaged_user_action_refuses_the_undo_whatever_instrument_it_is_on(
    tmp_path: Path, damage: str, on: str
) -> None:
    """What decides which records an undo reads or leaves out is checked for every record.

    The content of a record the undo does not read does not matter to it."""
    isin = HDFC if on == "the instruments of the undo" else INFY
    cfg, conn, a, _b = _import_with_a_user_action(tmp_path, isin)
    column, expression = ACTION_DAMAGE[damage]
    conn.execute(f"UPDATE user_actions SET {column} = {expression}")
    before = _dump(conn)
    if column == "content" and on == "another instrument":
        reverse_import(conn, a.import_file_id)  # the record is not read
    else:
        with pytest.raises(IngestionError, match="damaged.*Nothing was changed"):
            reverse_import(conn, a.import_file_id)
        assert _dump(conn) == before
    conn.close()


def test_the_replay_does_not_hold_the_write_lock_and_a_change_made_meanwhile_is_not_lost(
    tmp_path: Path,
) -> None:
    """The replay only reads: another writer can write while it runs. If it does, the undo is done
    again on the changed ledger, so the new row is neither lost nor undone by mistake."""
    from chavanni.core.db.connect import connect_rw

    cfg, conn, a, b = _two_overlapping(tmp_path)
    other = connect_rw(cfg.db_path)
    other.execute("PRAGMA busy_timeout = 0")
    runs = {"n": 0, "writer_got_lock": None}
    real_run = pipeline._Replay.run

    def run_and_let_another_writer_in(self, commits, actions):  # type: ignore[no-untyped-def]
        runs["n"] += 1
        real_run(self, commits, actions)
        if runs["n"] == 1:
            try:
                with write_tx(other):  # would fail at once if the undo held the write lock
                    acc = other.execute("SELECT id FROM accounts ORDER BY id LIMIT 1").fetchone()[0]
                    inst = other.execute("SELECT id FROM instruments WHERE isin = ?", (HDFC,)).fetchone()[0]
                    insert_manual_event(
                        other,
                        account_id=acc,
                        instrument_id=inst,
                        event_type="BUY",
                        trade_date=date(2026, 4, 11),
                        quantity=Decimal("2"),
                        price=Decimal("1000"),
                        amount=Decimal("2000"),
                        fees=Decimal("0"),
                        now=datetime.now(UTC).isoformat(),
                    )
                runs["writer_got_lock"] = True
            except sqlite3.OperationalError:
                runs["writer_got_lock"] = False

    with patch.object(pipeline._Replay, "run", run_and_let_another_writer_in):
        reverse_import(conn, a.import_file_id)
    other.close()
    assert runs["writer_got_lock"] is True
    assert runs["n"] == 2  # the ledger had moved: the replay was done again under the write lock
    # `b` is left (its 4 units) and so is the row entered meanwhile (2 units); `a`'s 10 are gone.
    assert sorted(lot[3] for lot in _state(conn)["lots"] if lot[0] == HDFC) == [Decimal("2"), Decimal("4")]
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
    from tests.ledger.test_depository_settlement import _api_client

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


def test_the_api_tells_what_an_undo_decided_where_nobody_was_asked(tmp_path: Path) -> None:
    from tests.ingest.test_import_undo_shared_rows import CREDIT_1, T1, T2, cdsl, zerodha
    from tests.ledger.test_depository_settlement import _api_client

    cfg, conn = _setup(tmp_path)
    ids = {}
    for name, raw in (
        ("buys", zerodha(T1, T2)),
        ("sale", zerodha(T2)),
        ("cdsl", cdsl([CREDIT_1], [(RELIANCE, "RELIANCE", "7.000")])),
    ):
        ids[name] = _import(conn, cfg, raw, f"{name}.csv")[1].import_file_id
    with _api_client(cfg, conn) as client:
        resp = client.post(
            f"/api/imports/{ids['buys']}/reverse", headers={"Origin": "https://localhost"}
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["import_file_id"] == ids["buys"]
    assert [d["kind"] for d in body["decisions"]] == ["units_added"]
    said = body["decisions"][0]
    assert said["import_file_id"] == ids["cdsl"] and said["filename"] == "cdsl.csv"
    assert said["instrument"] and "cost unknown" in said["what_was_done"] and said["if_wrong"]
    conn.close()


def test_demo_data_can_not_be_undone_and_says_so(tmp_path: Path) -> None:
    from chavanni.core.seed_demo import seed_demo_data

    cfg, conn = _setup(tmp_path)
    seed_demo_data(conn)
    demo = [int(r[0]) for r in conn.execute("SELECT id FROM import_files ORDER BY id")]
    assert demo
    before = _dump(conn)
    for file_id in demo:
        with pytest.raises(IngestionError, match=r"^Demo data can't be undone\. Nothing was changed\.$"):
            reverse_import(conn, file_id)
    # A file of the user's own that shares an instrument with demo data is refused for that reason.
    hdfc_demo = conn.execute(
        "SELECT 1 FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id "
        "WHERE i.isin = ? AND le.import_file_id IS NOT NULL",
        (HDFC,),
    ).fetchone()
    assert hdfc_demo, "the demo data holds HDFCBANK in an import"
    _, mine = _import(conn, cfg, tradebook(R_BUY1), "mine.csv")
    with pytest.raises(IngestionError, match=r"shares an instrument with demo data.*Nothing was changed"):
        reverse_import(conn, mine.import_file_id)
    assert _dump(conn) != before  # the import itself was made; the refusals changed nothing
    conn.close()


def test_a_hand_entered_row_saved_before_actions_were_kept_blocks_the_undo_and_changes_nothing(
    tmp_path: Path,
) -> None:
    """A row with no file and no record of its entry can not be put back: the undo says so rather
    than reverse it as something the replay does not have."""
    cfg, conn, a, _b = _two_overlapping(tmp_path)
    acc = conn.execute("SELECT id FROM accounts ORDER BY id LIMIT 1").fetchone()[0]
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (HDFC,)).fetchone()[0]
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, "
        "amount, fees, currency, source_kind, dedup_key, occurrence_index, detail, created_at) "
        "VALUES ('BUY', ?, ?, '2026-04-11', '2', '1000', '2000', '0', 'INR', 'manual', 'OLD', 0, '{}', ?)",
        (acc, inst, now),
    )
    before = _dump(conn)
    with pytest.raises(IngestionError, match="entered before Chavanni kept a copy.*Nothing was changed"):
        reverse_import(conn, a.import_file_id)
    assert _dump(conn) == before
    conn.close()


def test_an_edited_hand_entered_row_does_not_block_an_undo_and_keeps_its_edit(tmp_path: Path) -> None:
    """The edit of a hand entry is a row with no file and no dedup key of its own; it is the same
    entry as before, and its record of entry is the one the undo goes by."""
    _cfg, conn, a, _b = _two_overlapping(tmp_path)
    entered = _manual_add(conn, HDFC, "2026-04-11", "2")
    edit_event(conn, entered, quantity="3")
    reverse_import(conn, a.import_file_id)
    units = sorted(lot[3] for lot in _state(conn)["lots"] if lot[0] == HDFC)
    assert units == [Decimal("3"), Decimal("4")]  # b's 4 units and the entry, as edited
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
    with write_tx(conn):
        return insert_manual_event(
            conn,
            account_id=acc,
            instrument_id=inst,
            event_type="BUY",
            trade_date=date.fromisoformat(day),
            quantity=Decimal(qty),
            price=Decimal("1000.00"),
            amount=Decimal(qty) * 1000,
            fees=Decimal("0"),
            now=now,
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
@pytest.mark.parametrize("seed", range(5))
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
    from tests.ingest.test_import_undo_shared_rows import zerodha

    return zerodha(*[("ACME", ACME, d, side, q, p, t) for d, side, q, p, t in rows])


def _import_as(conn, cfg, raw: bytes, name: str, pan: str | None = PAN, *, link_to: int | None = None):
    probe = preview_import(conn, raw, name)
    overrides = {u.account_key: link_to for u in probe.unconfirmed_accounts} if link_to else None
    prev = preview_import(conn, raw, name, account_overrides=overrides)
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
