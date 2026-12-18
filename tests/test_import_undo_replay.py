"""Undo replays the surviving imports on a scratch ledger (#55, #89, #94).

The expected result of every sequence is "the actions that survive, done in order on a fresh
database": every import still committed (with the same conflict choices), manual entries, and
edits or deletes whose owning import is still committed. All PANs and statements are made up.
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
        root = _root(self.conn, row)
        owner = self.by_file_id.get(root["import_file_id"]) if root["import_file_id"] is not None else None
        if root["import_file_id"] is not None and (owner is None or not owner["alive"]):
            return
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
        self.ops.append((what, _identity(self.conn, row), owner, args))
        self.log.append(f"{what} {args}")

    def expected(self):
        cfg, conn = _prepare(self.tmp / "fresh")
        for op in self.ops:
            if op[0] == "imp":
                if op[1]["alive"]:
                    _do_import(conn, cfg, self.files[op[1]["name"]], op[1]["name"] + ".csv", op[1]["choice"])
            elif op[0] == "add":
                _manual_add(conn, *op[1])
            elif op[0] in ("edit", "delete") and (op[2] is None or op[2]["alive"]):
                for row in conn.execute(ACTIVE).fetchall():
                    if _identity(conn, row) == op[1]:
                        if op[0] == "edit":
                            edit_event(conn, int(row["id"]), **op[3])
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
