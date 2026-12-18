"""Random sequences of imports, undos and the user's own changes, against a fresh database.

A sequence mixes Zerodha tradebooks of two PANs (some filed to a demat account by
`account_overrides`), a Chavanni CSV of a third account whose trades are within two days of the
Zerodha ones, CDSL files (broker trades settle; off-market credits ask a question, answered add or
skip), previews made before or after the PAN is confirmed, manual adds, edits and deletes of rows
(also rows two files share), instrument removals (snapshots cleared or not), undos and re-imports.
After every step the live database must equal a fresh database into which only the surviving actions
were done in order, with the same PAN confirmations and answers.

Where that expected result is not defined by the actions alone, the sequence stops or the step is
skipped: a conflict or depository question nobody was asked in a replay; a change to one of two
differing rows of one identity (which a fresh run would pick is arbitrary); a file whose commit or
whose replay is refused because it was filed to an account chosen after its preview. A blind
preview that would show other rows than the one made after confirming the PAN is made again with
the PAN, as the app does. All PANs, names and statements are made up.
"""

from __future__ import annotations

import json
import random
import shutil
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

import chavanni.core.ingest.pipeline as pl
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.mutations import delete_events, edit_event, remove_instrument_events
from test_import_undo_shared_rows import (
    HDFC,
    HEADER,
    INFY,
    PAN,
    RELIANCE,
    _setup,
    _state,
    cdsl,
)

PAN2 = "FGHIJ5678K"
REL = RELIANCE
ACME = "INE0AC001010"
DEMAT = "1208160011112222"
CHOICES = ["replace_existing", "keep_both", "skip", "mixed"]

SLOTS = [
    ("HDFCBANK", HDFC, "2026-04-10", "buy", 10, 1600),
    ("HDFCBANK", HDFC, "2026-04-10", "sell", 4, 1650),
    ("INFY", INFY, "2026-04-12", "buy", 5, 1800),
    ("INFY", INFY, "2026-04-13", "buy", 3, 1810),
    ("ACME", ACME, "2026-04-11", "buy", 7, 150),
    ("ACME", ACME, "2026-04-12", "sell", 2, 160),
    ("RELIANCE", REL, "2026-11-23", "buy", 10, 1000),
    ("RELIANCE", REL, "2026-11-23", "sell", 3, 1100),
    ("RELIANCE", REL, "2026-11-25", "buy", 3, 1050),
]

CHAV_HEADER = "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"

# What the replays of the sequence being run left unasked (see `_Replay.unasked`).
UNASKED: list[tuple[int, str]] = []


@pytest.fixture(autouse=True)
def _record_unasked(monkeypatch: pytest.MonkeyPatch) -> None:
    UNASKED.clear()
    real = pl._apply_replay

    def apply(conn, replay, scope, now):  # type: ignore[no-untyped-def]
        UNASKED.extend(replay.unasked)
        return real(conn, replay, scope, now)

    monkeypatch.setattr(pl, "_apply_replay", apply)


def zerodha_bytes(rng: random.Random, idx: int) -> bytes:
    slots = rng.sample(SLOTS, rng.randint(1, 5))
    body = "".join(
        f"{sym},{isin},{day},NSE,EQ,{side},{qty},{px + rng.choice([0, 0, 5])},\n"
        for sym, isin, day, side, qty, px in slots
    ).encode()
    return HEADER + body + b"\n" * idx  # trailing newlines: a different file each time


def chavanni_bytes(rng: random.Random, pan: str, idx: int) -> bytes:
    rows = []
    for sym, isin, day, side, qty, px in rng.sample(SLOTS[:6], rng.randint(1, 3)):
        d = date.fromisoformat(day) + timedelta(days=rng.choice([-1, 0, 1, 2]))
        rows.append(
            f"TESTBROKER{pan[:3]},{pan},equity,{isin},{sym},{sym} Ltd,{side.upper()},{d},"
            f"{qty},{px},{qty * px},0\n"
        )
    return (CHAV_HEADER + "".join(rows)).encode() + b"\n" * idx


def cdsl_bytes(rng: random.Random, idx: int) -> bytes:
    credits = [
        ("24-11-2026", "Market Purchase", 7),
        ("26-11-2026", "Market Purchase", 3),
        ("27-11-2026", "Off-Market Transfer", 4),
    ]
    picked = rng.sample(credits, rng.randint(1, 3))
    txns = [(day, REL, "CR", f"{qty}.000", kind) for day, kind, qty in picked]
    held = sum(qty for _, _, qty in picked)
    return cdsl(txns, [(REL, "RELIANCE", f"{held}.000")]) + b"\n" * idx


def make_files(rng: random.Random) -> dict[str, dict]:
    files: dict[str, dict] = {}
    for i in range(rng.randint(3, 5)):
        pan = rng.choice([PAN, PAN, PAN2])
        link = rng.random() < 0.2 and pan == PAN  # filed to the demat account when committed
        files[f"z{i}"] = dict(kind="zerodha", raw=zerodha_bytes(rng, i), pan=pan, link=link)
    for i in range(rng.randint(0, 2)):
        pan = rng.choice([PAN, PAN2])
        files[f"c{i}"] = dict(kind="chavanni", raw=chavanni_bytes(rng, pan, i), pan=pan, link=False)
    for i in range(rng.randint(0, 2)):
        files[f"d{i}"] = dict(kind="cdsl", raw=cdsl_bytes(rng, i), pan=PAN, link=False)
    return files


def setup(path: Path):
    cfg, conn = _setup(path)
    now = datetime.now(UTC).isoformat()
    for isin, name in ((HDFC, "HDFC Bank"), (INFY, "Infosys"), (REL, "Reliance"), (ACME, "Acme")):
        conn.execute(
            "INSERT OR IGNORE INTO instruments (kind, isin, exchange, name) "
            "VALUES ('equity', ?, 'NSE', ?)",
            (isin, name),
        )
    for pan, label, primary in ((PAN, "Primary", 1), (PAN2, "Member", 0)):
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
            (pan, label, primary, now),
        )
    conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
        "owner_confirmed_at, status, created_at) VALUES ('demat', 'CDSL', ?, ?, 'single', ?, 'active', ?)",
        (DEMAT, PAN, now, now),
    )
    manual_account(conn)
    return cfg, conn


def manual_account(conn) -> int:  # type: ignore[no-untyped-def]
    row = conn.execute("SELECT id FROM accounts WHERE institution='Manual' AND external_id='MAN1'").fetchone()
    if row:
        return int(row[0])
    now = datetime.now(UTC).isoformat()
    return int(
        conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
            "owner_confirmed_at, status, created_at) VALUES ('demat', 'Manual', 'MAN1', ?, 'single', ?, 'active', ?)",
            (PAN, now, now),
        ).lastrowid
    )


def do_import(conn, cfg, spec, name, how) -> int:  # type: ignore[no-untyped-def]
    """`how`: choice (conflicts), preview ('blind' | 'confirmed'), answer ('add' | 'skip')."""
    raw = spec["raw"]

    def attempt(preview_mode: str):  # type: ignore[no-untyped-def]
        confirmations = None
        if preview_mode == "confirmed":
            probe = preview_import(conn, raw, name)
            confirmations = {a.account_key: spec["pan"] for a in probe.unconfirmed_accounts}
        prev = preview_import(conn, raw, name, pan_confirmations=confirmations)
        link = None
        if spec["link"]:
            demat = conn.execute("SELECT id FROM accounts WHERE external_id = ?", (DEMAT,)).fetchone()
            link = {a.account_key: int(demat["id"]) for a in prev.unconfirmed_accounts}
        resolutions = {}
        for d in prev.diff_events:
            if d.status == "conflict":
                c = how["choice"]
                resolutions[d.row_index] = (
                    ["replace_existing", "keep_both", "skip"][d.row_index % 3] if c == "mixed" else c
                )
            elif d.status == "question":
                resolutions[d.row_index] = how["answer"]
        return commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={a.account_key: spec["pan"] for a in prev.unconfirmed_accounts},
            conflict_resolutions=resolutions or None,
            account_overrides=link,
        )

    mode = how.setdefault("effective", how["preview"])  # what the live run did; the oracle repeats it
    if mode == "blind":
        # Previewed before the PAN is confirmed. Where that shows other rows than the preview made
        # after confirming (another PAN owns ZERODHA-PRIMARY; no PAN yet to match across accounts),
        # the app previews again with the PAN, and so does this. What a blind preview shows there
        # depends on which accounts old, undone files left behind, not on the surviving actions.

        def shape(p):  # type: ignore[no-untyped-def]
            return [(d.status, d.row_index, d.reason) for d in p.diff_events]

        blind = preview_import(conn, raw, name)
        confirmations = {a.account_key: spec["pan"] for a in blind.unconfirmed_accounts}
        if shape(blind) != shape(preview_import(conn, raw, name, pan_confirmations=confirmations)):
            mode = how["effective"] = "confirmed"
    return attempt(mode).import_file_id


ACTIVE = """SELECT le.* FROM ledger_events le WHERE le.event_type != 'REVERSAL' AND NOT EXISTS (
  SELECT 1 FROM ledger_events r WHERE r.event_type='REVERSAL' AND r.related_event_id = le.id)
  ORDER BY le.id"""


REPLACED = """SELECT le.* FROM ledger_events le WHERE le.event_type != 'REVERSAL' AND EXISTS (
  SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
  AND json_extract(r.detail, '$.replaced_by_import_file_id') IS NOT NULL)"""


def root_of(conn, row):  # type: ignore[no-untyped-def]
    for _ in range(20):
        base = json.loads(row["detail"] or "{}").get("edited_from_event_id")
        if base is None:
            return row
        row = conn.execute("SELECT * FROM ledger_events WHERE id = ?", (base,)).fetchone()
    return row


def identity(conn, row):  # type: ignore[no-untyped-def]
    """What a row is called in the sequence, whatever its id and its edits are."""
    r = root_of(conn, row)
    pan, external = conn.execute(
        "SELECT owner_pan, external_id FROM accounts WHERE id = ?", (r["account_id"],)
    ).fetchone()
    if r["source_kind"] == "manual":
        isin = conn.execute("SELECT isin FROM instruments WHERE id = ?", (r["instrument_id"],)).fetchone()[0]
        return ("M", isin, r["quantity"], r["trade_date"], pan)
    # Which account a PAN's Zerodha rows are in (PRIMARY or ZERODHA-xxxx) depends on who came first
    # and is never undone; whether they are in the linked demat account is a choice made per file.
    return ("I", pan, r["source_kind"], r["dedup_key"], external == DEMAT)


def find_active(conn, ident):  # type: ignore[no-untyped-def]
    for row in conn.execute(ACTIVE):
        if identity(conn, row) == ident:
            return row
    return None


def manual_add(conn, isin, day, qty, px) -> None:  # type: ignore[no-untyped-def]
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, "
        "amount, fees, currency, source_kind, dedup_key, occurrence_index, detail, created_at) "
        "VALUES ('BUY', ?, ?, ?, ?, ?, ?, '0', 'INR', 'manual', ?, 0, '{}', ?)",
        (
            manual_account(conn), int(inst[0]), day, qty, px, str(Decimal(qty) * Decimal(px)),
            f"MANUAL|{isin}|{day}|{qty}|{now}", now,
        ),
    )


def state(conn) -> dict:  # type: ignore[no-untyped-def]
    st = _state(conn)
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    st["holdings_pan2"] = sorted(
        (h.isin, h.units, h.cost_basis) for h in compute_holdings(ledger, rep, pan=PAN2)
    )
    return st


class Run:
    def __init__(self, tmp: Path, files: dict, rng: random.Random) -> None:
        self.tmp, self.files, self.rng = tmp, files, rng
        self.cfg, self.conn = setup(tmp / "live")
        self.ops: list[tuple] = []
        self.log: list[str] = []
        self.live: dict[str, dict] = {}
        self.manual_n = 0

    def imp(self, name: str) -> None:
        how = dict(
            choice=self.rng.choice(CHOICES),
            preview=self.rng.choice(["blind", "confirmed"]),
            answer=self.rng.choice(["add", "skip"]),
        )
        self.log.append(f"import {name} {how['choice']}/{how['preview']}/{how['answer']}")
        fid = do_import(self.conn, self.cfg, self.files[name], f"{name}.csv", how)
        inst = dict(name=name, how=how, fid=fid, alive=True)
        self.live[name] = inst
        self.ops.append(("imp", inst))

    def undo(self, name: str) -> None:
        inst = self.live.pop(name)
        self.log.append(f"undo {name}")
        reverse_import(self.conn, inst["fid"])
        inst["alive"] = False
        self.ops.append(("undo", inst))

    def add(self) -> None:
        isin, day = self.rng.choice([(HDFC, "2026-04-10"), (INFY, "2026-04-12"), (ACME, "2026-04-11")])
        self.manual_n += 1
        qty = str(3 + self.manual_n)
        manual_add(self.conn, isin, day, qty, "1000.00")
        self.ops.append(("add", (isin, day, qty, "1000.00")))
        self.log.append(f"manual add {isin[-4:]} {qty}")

    def change(self, what: str) -> None:
        kinds = ("BUY", "SELL", "OPENING_LOT", "TRANSFER_IN")
        rows = [r for r in self.conn.execute(ACTIVE) if r["event_type"] in kinds]
        if not rows:
            return
        row = self.rng.choice(rows)
        ident = identity(self.conn, row)
        # Two active rows of one identity that differ (an edited copy and an unedited one): which of
        # them a fresh run would pick is not defined, so a change to either is skipped.
        twins = {
            (r["quantity"], r["price"], r["amount"], r["trade_date"])
            for r in rows
            if identity(self.conn, r) == ident
        }
        if len(twins) > 1:
            return
        # A change to a row that replaced another file's: undoing the replacing file brings the other
        # row back and the change goes with it (unit-tested); a fresh run cannot say which row it meant.
        if ident in {identity(self.conn, r) for r in self.conn.execute(REPLACED)}:
            return
        args: dict[str, object] = {}
        try:
            if what == "edit":
                args = {
                    "quantity": str(self.rng.randint(1, 9)),
                    "price": f"{self.rng.randint(900, 1900)}.50",
                    "confirm_shortfall": True,
                }
                if row["event_type"] in ("OPENING_LOT", "TRANSFER_IN"):
                    args = {"amount": "7000", "cost_known": True}
                edit_event(self.conn, int(row["id"]), **args)
            elif delete_events(self.conn, [int(row["id"])], confirm_shortfall=True) != 1:
                return
        except ValueError:  # refused: the change is not made
            return
        self.ops.append((what, ident, args))
        self.log.append(f"{what} {ident[1:3]}")

    def remove(self) -> None:
        iid, isin = self.rng.choice(
            [(int(r[0]), r[1]) for r in self.conn.execute("SELECT id, isin FROM instruments")]
        )
        pan = self.rng.choice([PAN, PAN2, None])
        clear = self.rng.random() < 0.6
        remove_instrument_events(self.conn, iid, pan=pan, clear_snapshots=clear)
        self.ops.append(("remove", isin, pan, clear))
        self.log.append(f"remove {isin[-4:]} {pan and pan[:3]} clear={clear}")

    def fresh(self) -> dict:
        """The surviving actions, done in order on a new database."""
        cfg, conn = setup(self.tmp / "fresh")
        for op in self.ops:
            if op[0] == "imp":
                if op[1]["alive"]:
                    do_import(conn, cfg, self.files[op[1]["name"]], op[1]["name"] + ".csv", op[1]["how"])
            elif op[0] == "add":
                manual_add(conn, *op[1])
            elif op[0] in ("edit", "delete"):
                row = find_active(conn, op[1])
                if row is None:  # no surviving import held the row then
                    continue
                if op[0] == "edit":
                    edit_event(conn, int(row["id"]), **op[2])
                else:
                    delete_events(conn, [int(row["id"])], confirm_shortfall=True)
            elif op[0] == "remove":
                inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (op[1],)).fetchone()
                remove_instrument_events(conn, int(inst[0]), pan=op[2], clear_snapshots=op[3])
        result = state(conn)
        conn.close()
        shutil.rmtree(self.tmp / "fresh", ignore_errors=True)
        return result


def run_sequence(seed: int, tmp: Path) -> str | None:
    """None when every step matched (or the sequence reached something with no defined result)."""
    rng = random.Random(seed)
    files = make_files(rng)
    run = Run(tmp, files, rng)
    try:
        for _ in range(rng.randint(8, 18)):
            names = sorted(files)
            if rng.random() < 0.30:
                y = rng.random()
                if y < 0.25:
                    run.add()
                elif y < 0.5:
                    run.change("edit")
                elif y < 0.8:
                    run.change("delete")
                else:
                    run.remove()
            else:
                k = rng.choice(names)
                if k not in run.live:
                    run.imp(k)
                elif rng.random() < 0.6:
                    run.undo(k)
                    if UNASKED:  # a question nobody was asked: the expected result is not defined
                        return None
                else:
                    continue
            live, fresh = state(run.conn), run.fresh()
            if live != fresh:
                return f"differs in {[k for k in live if live[k] != fresh[k]]}: {run.log}"
        return None
    except IngestionError as exc:
        # A file filed to a demat account after its preview is refused rather than guessed (the
        # commit, or the replay of it), and says to preview again: nothing to compare.
        if "Preview the file again" in str(exc):
            return None
        return f"refused: {exc} :: {run.log}"
    finally:
        run.conn.close()


# Seeds the wide search found failures at, then a spread.
SEEDS = [1653, 2218, 2255, 2281, 2326, 2521, 2717, 2877, 7561, 41309, *range(40)]


@pytest.mark.parametrize("seed", SEEDS)
def test_random_imports_undos_and_user_changes_match_fresh_database(tmp_path: Path, seed: int) -> None:
    assert run_sequence(seed, tmp_path) is None
