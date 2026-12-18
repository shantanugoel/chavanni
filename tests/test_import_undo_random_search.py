"""Random sequences of imports, undos and the user's own changes, against a fresh database.

A sequence mixes Zerodha tradebooks of two PANs (some filed to a demat account by
`account_overrides`), a Chavanni CSV of a third account whose trades are within two days of the
Zerodha ones, CDSL files (broker trades settle; off-market credits ask a question, answered add or
skip), previews made before or after the PAN is confirmed, manual adds, edits and deletes of rows
(also rows two files share), instrument removals (snapshots cleared or not), undos and re-imports.
After every step the live database must equal a fresh database into which only the surviving actions
were done in order, with the same PAN confirmations and answers.

Where that expected result is not defined by the actions alone, the sequence stops or the step is
skipped: a conflict or depository question nobody was asked in a replay (the undo must then tell the
user what it did, which each such undo is checked for); a file whose commit or whose replay is
refused because it was filed to an account chosen after its preview. A blind preview that would
show other rows than the one made after confirming the PAN is made again with the PAN, as the app
does. A change is found by the row's identity and values; where its file had replaced another
file's row, only that file's row is meant. All PANs, names and statements are made up.
"""

from __future__ import annotations

import json
import random
import shutil
from collections import Counter
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import CASFileType, FileType, TransactionType
from casparser.types import (
    CASData,
    Folio,
    InvestorInfo,
    Scheme,
    SchemeValuation,
    StatementPeriod,
    TransactionData,
)

import chavanni.core.ingest.pipeline as pl
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.mutations import (
    delete_events,
    edit_event,
    insert_manual_event,
    remove_instrument_events,
)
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


MF = "INF204K01UN9"
MF_PURCHASES = [(date(2024, 2, 15), 60, 90), (date(2024, 6, 10), 40, 100), (date(2025, 1, 20), 25, 110)]


def mf_cas(summary: bool, purchases: list[tuple[date, int, int]]) -> CASData:
    """A made-up CAMS statement of one fund: a Summary one gives an opening balance of unknown cost;
    a Detailed one gives the purchases (which replace such an opening balance of the same folio)."""
    units = sum(u for _, u, _ in purchases)
    return CASData(
        statement_period=StatementPeriod(**{"from": "01-Apr-2024", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(name="Test Investor", email="t@example.com", address="X", mobile="9000000000"),
        cas_type=CASFileType.SUMMARY if summary else CASFileType.DETAILED,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio="777000/1",
                amc="Made Up Mutual Fund",
                PAN=PAN,
                schemes=[
                    Scheme(
                        scheme="Made Up Flexi Cap Fund - Direct Plan - Growth",
                        rta_code="MU001",
                        rta="CAMS",
                        isin=MF,
                        amfi="100001",
                        open=Decimal("0"),
                        close=Decimal(units),
                        close_calculated=Decimal(units),
                        valuation=SchemeValuation(
                            date="31-Mar-2026", nav=Decimal("120"), cost=Decimal("0"), value=Decimal(units * 120)
                        ),
                        transactions=[]
                        if summary
                        else [
                            TransactionData(
                                date=day,
                                description="Purchase",
                                amount=Decimal(u * nav),
                                units=Decimal(u),
                                nav=Decimal(nav),
                                type=TransactionType.PURCHASE,
                            )
                            for day, u, nav in purchases
                        ],
                    )
                ],
            )
        ],
    )


def parsed(spec: dict):  # type: ignore[no-untyped-def]
    """The statement a made-up PDF stands for (CAS files are made up as models, not as PDFs)."""
    if spec.get("cas") is None:
        return nullcontext()
    return patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=spec["cas"])


# Previewed, never imported: what they show must not depend on what was imported and undone before.
TWO_IDENTICAL = HEADER + b"HDFCBANK,INE040A01034,2026-04-10,NSE,EQ,buy,10,1600,\n" * 2
TWO_IDENTICAL_CREDITS = cdsl(
    [("27-11-2026", REL, "CR", "4.000", "Off-Market Transfer")] * 2, [(REL, "RELIANCE", "8.000")]
)
PROBES = {
    "p_two_identical_trades": dict(raw=TWO_IDENTICAL, pan=PAN),
    "p_two_identical_credits": dict(raw=TWO_IDENTICAL_CREDITS, pan=PAN),
}


def make_files(rng: random.Random) -> dict[str, dict]:
    files: dict[str, dict] = {}
    if rng.random() < 0.5:  # Summary and Detailed statements of one folio
        for name, summary in (("s0", True), ("s1", True), ("t0", False), ("t1", False)):
            if rng.random() < 0.7:
                bought = (
                    rng.sample(MF_PURCHASES, rng.randint(1, 3))
                    if not summary
                    else MF_PURCHASES[: rng.randint(1, 3)]
                )
                files[name] = dict(
                    kind="cas",
                    raw=f"%PDF-1.4 made-up cas {name} {rng.random()}".encode(),
                    pan=PAN,
                    link=False,
                    cas=mf_cas(summary, bought),
                )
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
    conn.execute(
        "INSERT OR IGNORE INTO instruments (kind, isin, exchange, name) "
        "VALUES ('mutual_fund', ?, 'AMFI', 'Made Up Flexi Cap Fund - Direct Plan - Growth')",
        (MF,),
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
    with parsed(spec):
        return _do_import(conn, cfg, spec, name, how)


def _do_import(conn, cfg, spec, name, how) -> int:  # type: ignore[no-untyped-def]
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
            STATS["blind_redone"] += 1
    return attempt(mode).import_file_id


ACTIVE = """SELECT le.* FROM ledger_events le WHERE le.event_type != 'REVERSAL' AND NOT EXISTS (
  SELECT 1 FROM ledger_events r WHERE r.event_type='REVERSAL' AND r.related_event_id = le.id)
  ORDER BY le.id"""


# Did the row's file replace a row of the same identity when it was last committed?
REPLACED_BY_ITS_FILE = """SELECT 1 FROM ledger_events r JOIN ledger_events old ON old.id = r.related_event_id
  WHERE r.event_type = 'REVERSAL'
  AND json_extract(r.detail, '$.replaced_by_import_file_id') = ?
  AND r.id > COALESCE((SELECT json_extract(summary, '$.ledger_id_floor') FROM import_files WHERE id = ?), 0)
  AND old.account_id = ? AND old.dedup_key = ?"""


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


def values_of(row):  # type: ignore[no-untyped-def]
    return (row["event_type"], row["trade_date"], row["quantity"], row["price"], row["amount"])


def find_active(conn, ident, values, only_files):  # type: ignore[no-untyped-def]
    """The first active row called `ident` with these values (one of `only_files`, if there are any).

    A change goes to the row the user made it on: where that row's file had replaced another file's
    row, to that file's row only (undone, the replaced row is back as it was, without the change).
    """
    for row in conn.execute(ACTIVE):
        if (
            identity(conn, row) == ident
            and values_of(row) == values
            and (not only_files or row["import_file_id"] in only_files)
        ):
            return row
    return None


def manual_add(conn, isin, day, qty, px) -> None:  # type: ignore[no-untyped-def]
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()
    with write_tx(conn):
        insert_manual_event(
            conn,
            account_id=manual_account(conn),
            instrument_id=int(inst[0]),
            event_type="BUY",
            trade_date=date.fromisoformat(day),
            quantity=Decimal(qty),
            price=Decimal(px),
            amount=Decimal(qty) * Decimal(px),
            fees=Decimal("0"),
            now=datetime.now(UTC).isoformat(),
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
        self.focus = 0.4  # how often a change is to an opening balance
        self.name_of: dict[int, str] = {}  # import file id of the live database -> file name

    def imp(self, name: str) -> None:
        how = dict(
            choice=self.rng.choice(CHOICES),
            preview=self.rng.choice(["blind", "confirmed"]),
            answer=self.rng.choice(["add", "skip"]),
        )
        self.log.append(f"import {name} {how['choice']}/{how['preview']}/{how['answer']}")
        fid = do_import(self.conn, self.cfg, self.files[name], f"{name}.csv", how)
        inst = dict(name=name, how=how, fid=fid, alive=True)
        self.name_of[fid] = name
        STATS[f"imports of {self.files[name]['kind']}"] += 1
        self.live[name] = inst
        self.ops.append(("imp", inst))

    def undo(self, name: str):  # type: ignore[no-untyped-def]
        inst = self.live.pop(name)
        self.log.append(f"undo {name}")
        result = reverse_import(self.conn, inst["fid"])
        inst["alive"] = False
        self.ops.append(("undo", inst))
        return result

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
        balances = [r for r in rows if r["event_type"] == "OPENING_LOT"]
        # Often a statement's opening balance: what a user enters cost and date on.
        row = self.rng.choice(balances if balances and self.rng.random() < self.focus else rows)
        ident = identity(self.conn, row)
        values = values_of(row)
        # Where the row's file replaced another file's row, the change is made on this file's row.
        only = (
            {self.name_of[row["import_file_id"]]}
            if row["import_file_id"] is not None
            and self.conn.execute(
                REPLACED_BY_ITS_FILE,
                (row["import_file_id"], row["import_file_id"], row["account_id"], row["dedup_key"]),
            ).fetchone()
            else set()
        )
        args: dict[str, object] = {}
        try:
            if what == "edit":
                args = {
                    "quantity": str(self.rng.randint(1, 9)),
                    "price": f"{self.rng.randint(900, 1900)}.50",
                    "confirm_shortfall": True,
                }
                if row["event_type"] in ("OPENING_LOT", "TRANSFER_IN"):
                    # What a user enters on a balance that came without cost or date.
                    args = {"amount": "7000", "cost_known": True}
                    if self.rng.random() < 0.6:
                        args["acquired_on"] = "2024-02-15"
                edit_event(self.conn, int(row["id"]), **args)
            elif delete_events(self.conn, [int(row["id"])], confirm_shortfall=True) != 1:
                return
        except ValueError:  # refused: the change is not made
            return
        STATS[f"{what} of {row['event_type'].lower()}" + (" with a date" if "acquired_on" in args else "")] += 1
        if only:
            STATS[f"{what} of a row that replaced another's"] += 1
        self.ops.append((what, ident, args, values, only))
        self.log.append(f"{what} {ident[1:3]}")

    def remove(self) -> None:
        iid, isin = self.rng.choice(
            [(int(r[0]), r[1]) for r in self.conn.execute("SELECT id, isin FROM instruments")]
        )
        pan = self.rng.choice([PAN, PAN2, None])
        clear = self.rng.random() < 0.6
        ignore = self.rng.random() < 0.5  # or later files with the instrument come in again
        remove_instrument_events(
            self.conn, iid, pan=pan, clear_snapshots=clear, ignore_future_imports=ignore
        )
        self.ops.append(("remove", isin, pan, clear, ignore))
        self.log.append(f"remove {isin[-4:]} {pan and pan[:3]} clear={clear} ignore={ignore}")

    def previews(self, conn) -> dict:  # type: ignore[no-untyped-def]
        """What every file not imported would show as new or duplicate, rows in order."""
        shown = {}
        for name, spec in {**{n: f for n, f in self.files.items() if n not in self.live}, **PROBES}.items():
            with parsed(spec):
                probe = preview_import(conn, spec["raw"], name + ".csv")
                confirmed = {a.account_key: spec["pan"] for a in probe.unconfirmed_accounts}
                p = preview_import(conn, spec["raw"], name + ".csv", pan_confirmations=confirmed)
            shown[name] = [(d.row_index, d.status) for d in p.diff_events]
        return shown

    def fresh(self, previews: bool = False) -> dict:
        """The surviving actions, done in order on a new database."""
        cfg, conn = setup(self.tmp / "fresh")
        fresh_ids: dict[str, int] = {}
        for op in self.ops:
            if op[0] == "imp":
                if op[1]["alive"]:
                    fresh_ids[op[1]["name"]] = do_import(
                        conn, cfg, self.files[op[1]["name"]], op[1]["name"] + ".csv", op[1]["how"]
                    )
            elif op[0] == "add":
                manual_add(conn, *op[1])
            elif op[0] in ("edit", "delete"):
                present = {fresh_ids[n] for n in op[4] if n in fresh_ids}
                if op[4] and not present:  # the file the change was made on is gone, and it with it
                    continue
                row = find_active(conn, op[1], op[3], present)
                if row is None:  # no surviving import held the row then
                    continue
                if op[0] == "edit":
                    edit_event(conn, int(row["id"]), **op[2])
                else:
                    delete_events(conn, [int(row["id"])], confirm_shortfall=True)
            elif op[0] == "remove":
                inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (op[1],)).fetchone()
                remove_instrument_events(
                    conn, int(inst[0]), pan=op[2], clear_snapshots=op[3], ignore_future_imports=op[4]
                )
        result = state(conn)
        if previews:
            result["previews"] = self.previews(conn)
        conn.close()
        shutil.rmtree(self.tmp / "fresh", ignore_errors=True)
        return result


def decisions_missing(result) -> str | None:  # type: ignore[no-untyped-def]
    """What the undo said it decided must be exactly what the replay left unasked, in words."""
    asked = sorted(file for file, _ in UNASKED)
    told = sorted(d.import_file_id for d in result.decisions)
    if asked != told:
        return f"the undo left {asked} unasked but told the user about {told}"
    for d in result.decisions:
        if not (d.filename and d.instrument and d.what_was_done and d.if_wrong):
            return f"a decision without words: {d}"
    return None


STATS: Counter[str] = Counter()  # for the wide search: what the sequences did and where they stopped


def run_sequence(seed: int, tmp: Path) -> str | None:
    """None when every step matched (or the sequence reached something with no defined result)."""
    rng = random.Random(seed)
    files = make_files(rng)
    run = Run(tmp, files, rng)
    cas_files = sorted(n for n, f in files.items() if f["kind"] == "cas")
    # Often only the statements of the one fund: balances, what replaces them, and what a user
    # enters on them.
    only_cas = bool(cas_files) and rng.random() < 0.5
    if only_cas:
        run.focus = 0.8
    forced_undos = 0  # after an instrument is removed, two undos in a row
    STATS["sequences"] += 1
    try:
        for _ in range(rng.randint(8, 18)):
            names = cas_files if only_cas else sorted(files)
            undone = False
            if forced_undos and run.live:
                forced_undos -= 1
                k = rng.choice(sorted(run.live))
            elif rng.random() < 0.30:
                y = rng.random()
                if y < 0.25:
                    run.add()
                elif y < 0.5:
                    run.change("edit")
                elif y < 0.75:
                    run.change("delete")
                else:
                    run.remove()
                    forced_undos = 2 if rng.random() < 0.5 else 0
                k = None
            else:
                k = rng.choice(names)
                if k not in run.live:
                    run.imp(k)
                    k = None
                elif rng.random() >= 0.6:
                    continue
            if k is not None:
                result = run.undo(k)
                undone = True
                STATS["undos"] += 1
                problem = decisions_missing(result)
                if problem:
                    return f"{problem}: {run.log}"
                if UNASKED:  # a question nobody was asked: the expected result is not defined
                    STATS["unasked"] += 1
                    return None
            STATS["steps"] += 1
            live, fresh = state(run.conn), run.fresh(previews=undone)
            if undone:
                live["previews"] = run.previews(run.conn)
                STATS["previews compared"] += len(live["previews"])
            if live != fresh:
                return f"differs in {[k for k in live if live[k] != fresh[k]]}: {run.log}"
        return None
    except IngestionError as exc:
        # A file filed to a demat account after its preview is refused rather than guessed (the
        # commit, or the replay of it), and says to preview again: nothing to compare.
        if "Preview the file again" in str(exc):
            STATS["refused"] += 1
            return None
        return f"refused: {exc} :: {run.log}"
    finally:
        run.conn.close()


# Seeds the wide search found failures at, then a spread.
SEEDS = [1653, 2218, 2255, 2281, 2326, 2521, 2717, 2877, 7561, 41309, *range(40)]


@pytest.mark.parametrize("seed", SEEDS)
def test_random_imports_undos_and_user_changes_match_fresh_database(tmp_path: Path, seed: int) -> None:
    assert run_sequence(seed, tmp_path) is None


# Sequences in which an undo had to decide something nobody was asked about, one of each kind.
DECIDED = [(20006, "replaced"), (20034, "kept_both"), (20234, "units_added")]


@pytest.mark.parametrize(("seed", "kind"), DECIDED)
def test_an_undo_says_what_it_decided_where_nobody_was_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, kind: str
) -> None:
    told: list = []
    real = Run.undo

    def undo(self, name):  # type: ignore[no-untyped-def]
        result = real(self, name)
        told.extend(result.decisions)
        return result

    monkeypatch.setattr(Run, "undo", undo)
    assert run_sequence(seed, tmp_path) is None
    said = [d for d in told if d.kind == kind]
    assert said, f"no {kind} decision in {[d.kind for d in told]}"
    for d in said:  # in plain words: what was done, and what to do if it is wrong
        assert d.filename in d.what_was_done or d.instrument in d.what_was_done
        assert d.if_wrong.endswith(".")
