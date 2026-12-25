"""Random sequences of imports, undos and the user's own changes, against a fresh database.

A sequence mixes Zerodha tradebooks of two PANs (some filed to a demat account by
`account_overrides`, some with identical rows within the file), a Chavanni CSV of a third account
whose trades are within two days of the Zerodha ones (with identical transfers within the file),
CDSL files (broker trades settle; credits, debits and bonuses that nothing explains ask a question,
answered add or skip; two same-day credits with equal values differ only by narration), CAS
statements, previews made before or after the PAN is confirmed, forced re-parses of a file, manual
adds, edits and deletes of rows (also rows two files share, rows edited to equal values and changed
again), instrument removals (snapshots cleared or not), ignoring and un-ignoring instruments,
corporate actions between imports, undos and re-imports. After every step the live database must
equal a fresh database into which only the surviving actions were done in order, with the same PAN
confirmations and answers.

The sequence keeps its own account of which row each change was made on: every row of a database
has an origin (which row of which file, or which entry or edit of the user), and the sequence names
a row by that, with a record of which rows of one file are the same row as another file's (a
duplicate found at import). A change goes in the fresh database to the row of the same name, or one
the same as it, or, for an edit that was not done there, the row it was made on; without such a
row it is not done. It never looks at a row's values and never uses the app's code to find a row.

Where an undo had to decide something nobody was asked about, the sequence goes on: the expected
result is a fresh database in which each decision that undo listed was answered the way the list
says (units added, both kept, replaced), and what the undo said is checked word by word. The
sequence stops only at a file whose commit or whose replay is refused because it was filed to an
account chosen after its preview. A blind preview that would show other rows than the one made
after confirming the PAN is made again with the PAN, as the app does. All PANs, names and
statements are made up.
"""

from __future__ import annotations

import dataclasses
import random
import re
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

import chavanni.core.ingest.pipeline.undo as pl
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.mutations import (
    delete_events,
    edit_event,
    insert_manual_event,
    list_ignored_instruments,
    remove_ignored_instrument,
    remove_instrument_events,
)
from tests.ingest.test_import_undo_shared_rows import (
    HDFC,
    HEADER,
    INFY,
    PAN,
    RELIANCE,
    Scenario,
    _setup,
    _state,
    cdsl,
    zerodha,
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

# What the replays of the sequence being run decided where nobody was asked: (file id, row or group,
# kind) of each, in the order the undo told them (see `_Replay.unasked` and `.decisions`).
UNASKED: list[tuple[int, str, str]] = []
# And every answer such a replay gave, told or not (a row kept beside a row the user then deleted has
# nothing to be told about): (commit, row or group, answer). The expected result answers them the same.
DEFAULTED: list[tuple[int, str, str]] = []
# For a conflict among those, the origin of the row the answer was about: (commit, row) -> origin.
ABOUT: dict[tuple[int, str], str] = {}


def note_replay(replay) -> None:  # type: ignore[no-untyped-def]
    UNASKED.extend((f, k, d.kind) for (f, k), d in zip(replay.unasked, replay.decisions, strict=True))
    DEFAULTED.extend(replay.defaults)
    ABOUT.update({(seq, original): origin for seq, original, _, origin in replay.revised})


@pytest.fixture(autouse=True)
def _record_unasked(monkeypatch: pytest.MonkeyPatch) -> None:
    UNASKED.clear()
    DEFAULTED.clear()
    real = pl._apply_replay

    def apply(conn, replay, scope, now):  # type: ignore[no-untyped-def]
        note_replay(replay)
        return real(conn, replay, scope, now)

    monkeypatch.setattr(pl, "_apply_replay", apply)


def zerodha_bytes(rng: random.Random, idx: int, pool: list = SLOTS) -> bytes:  # type: ignore[type-arg]
    slots = rng.sample(pool, rng.randint(1, min(5, len(pool))))
    if rng.random() < 0.2:  # the same row twice within the file
        slots.append(rng.choice(slots))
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
    if rng.random() < 0.2:
        rows.append(rng.choice(rows))
    if rng.random() < 0.25:  # two identical transfers in
        line = f"TESTBROKER{pan[:3]},{pan},equity,{INFY},INFY,INFY Ltd,TRANSFER_IN,2026-04-12,4,0,0,0\n"
        rows += [line, line]
    return (CHAV_HEADER + "".join(rows)).encode() + b"\n" * idx


CREDITS = [
    ("24-11-2026", "Market Purchase", 7),
    ("26-11-2026", "Market Purchase", 3),
    ("27-11-2026", "Off-Market Transfer", 4),
]
# What the depository shows of a broker's sale of 3 on 23-11-2026, and one that nothing explains.
DEBITS = [("24-11-2026", "Market Sale", 3), ("25-11-2026", "Delivery of shares", 2)]
NARRATIONS = ["Market Purchase", "Off-Market Transfer", "Bonus Issue"]


def cdsl_bytes(rng: random.Random, idx: int) -> bytes:
    txns = [(day, REL, "CR", f"{qty}.000", kind) for day, kind, qty in rng.sample(CREDITS, rng.randint(0, 3))]
    if rng.random() < 0.4:  # two credits of one day with equal values, told apart by narration only
        for narration in rng.sample(NARRATIONS, 2):
            txns.append(("27-11-2026", REL, "CR", "4.000", narration))
    for day, kind, qty in rng.sample(DEBITS, rng.randint(0, 2)):
        txns.append((day, REL, "DR", f"{qty}.000", kind))
    if not txns:
        txns = [("24-11-2026", REL, "CR", "7.000", "Market Purchase")]
    held = sum(Decimal(t[3]) * (1 if t[2] == "CR" else -1) for t in txns)
    raw = cdsl(txns, [(REL, "RELIANCE", f"{max(held, Decimal(0))}")])
    if rng.random() < 0.5:  # no settlement id: equal rows of one day have one key
        raw = re.sub(rb'"2026\d{3}"', b'""', raw)
    return raw + b"\n" * idx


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
# Every row a file of the sequence has, twice in one file (a row that an undo left wrongly "deleted by
# the user" shows as the second one being a duplicate of nothing), and two identical credits.
TWO_IDENTICAL_CREDITS = cdsl(
    [("27-11-2026", REL, "CR", "4.000", "Off-Market Transfer")] * 2, [(REL, "RELIANCE", "8.000")]
)


def probes_of(files: dict[str, dict]) -> dict[str, dict]:
    probes = {"p_two_identical_credits": dict(raw=TWO_IDENTICAL_CREDITS, pan=PAN)}
    for credit_day, narration, qty in CREDITS:
        for stripped in (False, True):
            raw = cdsl([(credit_day, REL, "CR", f"{qty}.000", narration)] * 2, [(REL, "RELIANCE", f"{2 * qty}.000")])
            probes[f"p_credit_{credit_day}_{stripped}"] = dict(
                raw=re.sub(rb'"2026\d{3}"', b'""', raw) if stripped else raw, pan=PAN
            )
    for spec in files.values():
        if spec["kind"] not in ("zerodha", "chavanni"):
            continue
        head = HEADER if spec["kind"] == "zerodha" else CHAV_HEADER.encode()
        for line in sorted({x for x in spec["raw"].split(b"\n")[1:] if x}):
            probes[f"p_{spec['kind']}_{spec['pan'][:3]}_{line.decode()}"] = dict(
                raw=head + (line + b"\n") * 2, pan=spec["pan"]
            )
    return probes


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
    # Tradebooks of the one company the depository files are about: what explains their rows.
    broker_of_cdsl = rng.random() < 0.5
    if broker_of_cdsl:
        for i in range(rng.randint(1, 2)):
            files[f"r{i}"] = dict(
                kind="zerodha", raw=zerodha_bytes(rng, 10 + i, [x for x in SLOTS if x[0] == "RELIANCE"]), pan=PAN, link=False
            )
    for i in range(rng.randint(1 if broker_of_cdsl else 0, 2)):
        files[f"d{i}"] = dict(kind="cdsl", raw=cdsl_bytes(rng, i), pan=PAN, link=False)
    return files


def clash_files(rng: random.Random) -> dict[str, dict]:
    """Files that all hold one trade (the same row, a row a few rupees off, a row in another source or
    account, the row twice, the row with another): any two of them clash, so that answers are given
    about rows with several others that could be their partner, and then one of the others is undone."""
    sym, isin, day, side, qty, px = rng.choice(SLOTS[:6])
    other = rng.choice([x for x in SLOTS[:6] if x[1] == isin and x[2:] != (day, side, qty, px)] or [SLOTS[6]])

    def zerodha_row(price: int, slot: tuple = (sym, isin, day, side, qty, px)) -> bytes:
        return f"{slot[0]},{slot[1]},{slot[2]},NSE,EQ,{slot[3]},{slot[4]},{price},\n".encode()

    def chav_row(shift: int) -> bytes:
        d = date.fromisoformat(day) + timedelta(days=shift)
        return f"TESTBROKER{PAN[:3]},{PAN},equity,{isin},{sym},{sym} Ltd,{side.upper()},{d},{qty},{px},{qty * px},0\n".encode()

    return {
        "k0": dict(kind="zerodha", raw=HEADER + zerodha_row(px), pan=PAN, link=False),
        "k1": dict(kind="zerodha", raw=HEADER + zerodha_row(px + 5) + b"\n", pan=PAN, link=False),
        "k2": dict(kind="chavanni", raw=CHAV_HEADER.encode() + chav_row(rng.choice([0, 0, 1, -1])) + b"\n" * 2, pan=PAN, link=False),
        "k3": dict(kind="zerodha", raw=HEADER + zerodha_row(px) + zerodha_row(other[5], other) + b"\n" * 3, pan=PAN, link=True),
        "k4": dict(kind="zerodha", raw=HEADER + zerodha_row(px) * 2 + b"\n" * 4, pan=PAN, link=False),
        "k5": dict(kind="chavanni", raw=CHAV_HEADER.encode() + chav_row(rng.choice([0, 1])) + chav_row(2) + b"\n" * 5, pan=PAN, link=False),
    }


def setup(path: Path, primary: str = PAN):
    """A new database. The Zerodha account ZERODHA-PRIMARY is made here, for one PAN, in every database of
    a sequence: which PAN's rows are in it would else depend on whose file came first, even one later
    undone, and same-day rows of equal quantity are ordered by what the account is called."""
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
    for pan, label, is_primary in ((PAN, "Primary", 1), (PAN2, "Member", 0)):
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
            (pan, label, is_primary, now),
        )
    conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
        "owner_confirmed_at, status, created_at) VALUES ('demat', 'CDSL', ?, ?, 'single', ?, 'active', ?)",
        (DEMAT, PAN, now, now),
    )
    manual_account(conn)
    conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
        "owner_confirmed_at, status, created_at) VALUES ('demat', 'Zerodha', 'ZERODHA-PRIMARY', ?, 'single', ?, 'active', ?)",
        (primary, now, now),
    )
    return cfg, conn


def move_account(conn, institution: str, external_id: str, pan: str) -> None:  # type: ignore[no-untyped-def]
    with write_tx(conn):
        conn.execute(
            "UPDATE accounts SET owner_pan = ?, owner_confirmed_at = ? WHERE institution = ? AND external_id = ?",
            (pan, datetime.now(UTC).isoformat(), institution, external_id),
        )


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


def do_import(conn, cfg, spec, name, how, *, reparse=False, decided=None, check=None):  # type: ignore[no-untyped-def]
    """Import (or, with `reparse`, import again) the file; returns its id and the preview committed.

    `check` is called with the preview that is about to be committed."""
    with parsed(spec):
        return _do_import(conn, cfg, spec, name, how, reparse, decided or {}, check)


def _do_import(conn, cfg, spec, name, how, reparse, decided, check=None):  # type: ignore[no-untyped-def]
    """`how`: choice (conflicts), preview ('blind' | 'confirmed'), answer ('add' | 'skip').

    `decided` holds what an undo decided where nobody was asked, by row (a conflict) or group: it is
    answered that way here, as the undo did.
    """
    raw = spec["raw"]

    def attempt(preview_mode: str):  # type: ignore[no-untyped-def]
        confirmations = None
        if preview_mode == "confirmed":
            probe = preview_import(conn, raw, name, force_reparse=reparse)
            confirmations = {a.account_key: spec["pan"] for a in probe.unconfirmed_accounts}
        link = None
        if spec["link"]:
            demat = conn.execute("SELECT id FROM accounts WHERE external_id = ?", (DEMAT,)).fetchone()
            probe_link = preview_import(conn, raw, name, pan_confirmations=confirmations, force_reparse=reparse)
            link = {a.account_key: int(demat["id"]) for a in probe_link.unconfirmed_accounts}
        prev = preview_import(
            conn, raw, name, pan_confirmations=confirmations, force_reparse=reparse,
            account_overrides=link,
        )
        if check is not None:
            check(prev)
        resolutions = {}
        for d in prev.diff_events:
            if d.status == "conflict":
                c = how["choice"]
                resolutions[d.row_index] = decided.get(str(d.row_index)) or (
                    ["replace_existing", "keep_both", "skip"][d.row_index % 3] if c == "mixed" else c
                )
            elif d.status == "question":
                resolutions[d.row_index] = decided.get(d.group_key) or how["answer"]
        result = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations={a.account_key: spec["pan"] for a in prev.unconfirmed_accounts},
            conflict_resolutions=resolutions or None,
            account_overrides=link,
            force_reparse=reparse,
        )
        return result.import_file_id, prev

    mode = how.setdefault("effective", how["preview"])  # what the live run did; the oracle repeats it
    if mode == "blind":
        # Previewed before the PAN is confirmed. Where that shows other rows than the preview made
        # after confirming (another PAN owns ZERODHA-PRIMARY; no PAN yet to match across accounts),
        # the app previews again with the PAN, and so does this. What a blind preview shows there
        # depends on which accounts old, undone files left behind, not on the surviving actions.

        def shape(p):  # type: ignore[no-untyped-def]
            return [(d.status, d.row_index, d.reason) for d in p.diff_events]

        blind = preview_import(conn, raw, name, force_reparse=reparse)
        confirmations = {a.account_key: spec["pan"] for a in blind.unconfirmed_accounts}
        if shape(blind) != shape(
            preview_import(conn, raw, name, pan_confirmations=confirmations, force_reparse=reparse)
        ):
            mode = how["effective"] = "confirmed"
            STATS["blind_redone"] += 1
    return attempt(mode)


ACTIVE = """SELECT le.* FROM ledger_events le WHERE le.event_type != 'REVERSAL' AND NOT EXISTS (
  SELECT 1 FROM ledger_events r WHERE r.event_type='REVERSAL' AND r.related_event_id = le.id)
  ORDER BY le.id"""


class Book:
    """Which row is which in one database: the name of a row, from its origin.

    A row of a file is ("c", commit, row of its statement), the commit being the import of the file
    (each time it is imported again after an undo, and each forced re-parse, is another one); a row
    the user entered ("a", n) and a row an edit made ("e", n), n counting the user's entries and
    edits in the sequence. What an origin means is read here, from the commit it names and from what
    the sequence did itself.
    """

    def __init__(self, conn) -> None:  # type: ignore[no-untyped-def]
        self.conn = conn
        self.commits: dict[int, tuple] = {}  # commit number -> which import (or re-parse) it was
        self.hand: dict[str, tuple] = {}  # origin of an entry or edit -> its name

    def committed(self, file_id: int, which: tuple) -> None:
        for (seq,) in self.conn.execute("SELECT seq FROM import_commits WHERE import_file_id = ?", (file_id,)):
            self.commits.setdefault(int(seq), which)

    def handle(self, row) -> tuple:  # type: ignore[no-untyped-def]
        origin = row["origin"]
        assert origin, f"a row without an origin: {dict(row)}"
        if origin[0] == "c":
            seq, index = origin[1:].split(":")
            return ("c", self.commits[int(seq)], int(index))
        return self.hand[origin]

    def entered(self, event_id: int, name: tuple) -> None:
        row = self.conn.execute("SELECT origin FROM ledger_events WHERE id = ?", (event_id,)).fetchone()
        self.hand[row[0]] = name


def manual_add(conn, isin, day, qty, px) -> int:  # type: ignore[no-untyped-def]
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()
    with write_tx(conn):
        return insert_manual_event(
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


SPLITS = [(HDFC, "2026-04-11"), (INFY, "2026-04-13"), (REL, "2026-11-24")]


def rows(conn) -> list[tuple]:  # type: ignore[no-untyped-def]
    """The active rows, for reading a difference: id, origin, instrument, type, source, date, units, price, file."""
    return [
        (r["id"], r["origin"], r["instrument_id"], r["event_type"], r["source_kind"], r["trade_date"],
         r["quantity"], r["price"], r["import_file_id"])
        for r in conn.execute(ACTIVE)
    ]


def split(conn, isin: str, ex_date: str) -> None:  # type: ignore[no-untyped-def]
    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()
    with write_tx(conn):
        conn.execute(
            "INSERT OR IGNORE INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, "
            "ratio_den, source, created_at) VALUES (?, 'SPLIT', ?, '2', '1', 'manual', ?)",
            (int(inst[0]), ex_date, datetime.now(UTC).isoformat()),
        )


def state(conn) -> dict:  # type: ignore[no-untyped-def]
    st = _state(conn)
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    st["holdings_pan2"] = sorted(
        (h.isin, h.units, h.cost_basis) for h in compute_holdings(ledger, rep, pan=PAN2)
    )
    return st


# What an undo's decision says the file's row or group was answered, for the fresh database.
ANSWERED = {
    "units_added": "add",
    "bonus_added": "add",
    "units_removed": "add",
    "sale_price_unknown": "add",
    "kept_both": "keep_both",
    "replaced": "replace_existing",
}
EDIT_DATES = ["2024-02-15", "2024-02-15", "2025-01-20"]


class Run:
    def __init__(self, tmp: Path, files: dict, rng: random.Random) -> None:
        self.tmp, self.files, self.rng = tmp, files, rng
        self.primary = random.Random(rng.random()).choice([PAN, PAN2])
        self.cfg, self.conn = setup(tmp / "live", self.primary)
        self.book = Book(self.conn)
        self.ops: list[tuple] = []
        self.log: list[str] = []
        self.live: dict[str, dict] = {}
        self.insts: list[dict] = []  # every import of a file, undone or not
        self.manual_n = 0
        self.entries = 0  # the user's entries and edits so far
        self.focus = 0.4  # how often a change is to an opening balance
        self.name_of: dict[int, str] = {}  # import file id of the live database -> file name
        self.parent: dict[tuple, tuple] = {}  # rows of files that are one row: union-find on names
        self.edited_from: dict[tuple, tuple] = {}  # an edit's name -> the name of the row it was made on
        self.decided: dict[tuple[str, int, str], str] = {}  # (file, commit, row or group) -> what an undo answered
        self.probes = probes_of(files)
        # Which row each conflict row of a commit was answered about: (commit, statement row) -> name
        self.partner_of: dict[tuple[tuple, str], tuple] = {}
        self.problem: str | None = None  # an answer the expected result had to give about another row
        self.gone_partners: set[tuple[tuple, str]] = set()  # answered rows absent at their commit

    # Which rows are the same row: one file's row that another file's row already held.
    def _root(self, h: tuple) -> tuple:
        while self.parent.setdefault(h, h) != h:
            h = self.parent[h]
        return h

    def same_as(self, h: tuple) -> set[tuple]:
        root = self._root(h)
        return {x for x in list(self.parent) if self._root(x) == root} | {h}

    def same_row(self, a: tuple, b: tuple) -> None:
        self.parent[self._root(a)] = self._root(b)

    def imp(self, name: str) -> None:
        how = dict(
            choice=self.rng.choice(CHOICES),
            preview=self.rng.choice(["blind", "confirmed"]),
            answer=self.rng.choice(["add", "skip"]),
        )
        self.log.append(f"import {name} {how['choice']}/{how['preview']}/{how['answer']}")
        self.decided = {k: v for k, v in self.decided.items() if k[0] != name}
        fid, prev = do_import(self.conn, self.cfg, self.files[name], f"{name}.csv", how)
        inst = dict(name=name, how=how, fid=fid, alive=True, id=len(self.insts), reparsed=0)
        self.insts.append(inst)
        self.noted(fid, (inst["id"], 0), prev)
        self.name_of[fid] = name
        STATS[f"imports of {self.files[name]['kind']}"] += 1
        self.live[name] = inst
        self.ops.append(("imp", inst))

    def noted(self, fid: int, which: tuple, prev) -> None:  # type: ignore[no-untyped-def]
        """Remember the commit and which of its rows another row already held."""
        self.book.committed(fid, which)
        for d in prev.diff_events:
            if d.status == "conflict" and d.conflicting_event_id is not None:
                partner = self.conn.execute("SELECT * FROM ledger_events WHERE id = ?", (d.conflicting_event_id,)).fetchone()
                self.partner_of[(which, str(d.row_index))] = self.book.handle(partner)
            if d.held_event_id is not None:
                held = self.conn.execute("SELECT * FROM ledger_events WHERE id = ?", (d.held_event_id,)).fetchone()
                self.same_row(("c", which, d.row_index), self.book.handle(held))

    def reparse(self) -> None:
        if not self.live:
            return
        name = self.rng.choice(sorted(self.live))
        inst = self.live[name]
        self.log.append(f"reparse {name}")
        fid, prev = do_import(
            self.conn,
            self.cfg,
            self.files[name],
            f"{name}.csv",
            inst["how"],
            reparse=True,
            decided=self.decisions_about(name, inst["reparsed"] + 1),
        )
        assert fid == inst["fid"]
        inst["reparsed"] += 1
        self.noted(fid, (inst["id"], inst["reparsed"]), prev)
        STATS["reparses"] += 1
        self.ops.append(("reparse", inst, inst["reparsed"]))

    def decisions_about(self, name: str, n: int) -> dict[str, str]:
        """What undos answered where nobody was asked, for the file's n-th commit (0: its import)."""
        return {key: answer for (file, which, key), answer in self.decided.items() if (file, which) == (name, n)}

    def undo(self, name: str):  # type: ignore[no-untyped-def]
        inst = self.live.pop(name)
        self.log.append(f"undo {name}")
        UNASKED.clear()
        DEFAULTED.clear()
        ABOUT.clear()
        result = reverse_import(self.conn, inst["fid"])
        inst["alive"] = False
        self.ops.append(("undo", inst))
        self.decided = {k: v for k, v in self.decided.items() if k[0] != name}
        # Before copying what the undo defaulted into the expected result, check on our own that the
        # row the user had answered about is really gone at that commit in the fresh database. If it
        # is still there, the undo dropped an answer it should have kept: leave the expected answer
        # as it was so the comparison catches the difference.
        defaulted = list(DEFAULTED)
        conflict_defaults: list[tuple[tuple, str]] = []
        for seq, key, _answer in defaulted:
            inst_id, n = self.book.commits[seq]
            which = (inst_id, n)
            if (which, key) in self.partner_of:
                conflict_defaults.append((which, key))
        gone: set[tuple[tuple, str]] = set()
        if conflict_defaults:
            self.fresh()
            gone = set(self.gone_partners)
            self.problem = None
        for seq, key, answer in defaulted:
            inst_id, n = self.book.commits[seq]
            which = (inst_id, n)
            if (which, key) in self.partner_of and (which, key) not in gone:
                continue
            self.decided[(self.insts[inst_id]["name"], n, key)] = answer
            if (seq, key) in ABOUT:
                self.partner_of[(which, key)] = self.book.handle({"origin": ABOUT[(seq, key)]})
        for _, _, kind in UNASKED:
            assert ANSWERED[kind] in {a for _, _, a in DEFAULTED}, (kind, DEFAULTED)
            STATS[f"decided: {kind}"] += 1
        return result

    def add(self) -> None:
        isin, day = self.rng.choice([(HDFC, "2026-04-10"), (INFY, "2026-04-12"), (ACME, "2026-04-11")])
        self.manual_n += 1
        qty = str(3 + self.manual_n)
        event_id = manual_add(self.conn, isin, day, qty, "1000.00")
        self.entries += 1
        self.book.entered(event_id, ("a", self.entries))
        self.ops.append(("add", self.entries, (isin, day, qty, "1000.00")))
        self.log.append(f"manual add {isin[-4:]} {qty}")

    def edit_args(self, row) -> dict:  # type: ignore[no-untyped-def]
        """Often the same values for many rows, so that rows come to be equal and are changed again."""
        fixed = self.rng.random() < 0.65
        if row["event_type"] in ("OPENING_LOT", "TRANSFER_IN"):
            # What a user enters on a balance that came without cost or date.
            args: dict[str, object] = {
                "amount": "7000" if fixed else str(self.rng.randint(5, 9) * 1000),
                "cost_known": True,
            }
            if self.rng.random() < 0.6:
                args["acquired_on"] = self.rng.choice(EDIT_DATES)
            return args
        if fixed:
            return {"quantity": "5", "price": "1500.50", "confirm_shortfall": True}
        return {
            "quantity": str(self.rng.randint(1, 9)),
            "price": f"{self.rng.randint(900, 1900)}.50",
            "confirm_shortfall": True,
        }

    def change(self, what: str) -> None:
        kinds = ("BUY", "SELL", "OPENING_LOT", "TRANSFER_IN", "TRANSFER_OUT")
        rows = [r for r in self.conn.execute(ACTIVE) if r["event_type"] in kinds]
        if not rows:
            return
        balances = [r for r in rows if r["event_type"] == "OPENING_LOT"]
        # Often a statement's opening balance: what a user enters cost and date on.
        row = self.rng.choice(balances if balances and self.rng.random() < self.focus else rows)
        target = self.book.handle(row)
        args: dict[str, object] = {}
        edited_id = None
        try:
            if what == "edit":
                args = self.edit_args(row)
                edited_id = int(edit_event(self.conn, int(row["id"]), **args)["id"])
            elif delete_events(self.conn, [int(row["id"])], confirm_shortfall=True) != 1:
                return
        except ValueError:  # refused: the change is not made
            return
        STATS[f"{what} of {row['event_type'].lower()}" + (" with a date" if "acquired_on" in args else "")] += 1
        self.entries += 1
        if edited_id is not None:
            self.book.entered(edited_id, ("e", self.entries))
            self.edited_from[("e", self.entries)] = target
            if target[0] == "e":
                STATS["edit of an edit"] += 1
        self.ops.append((what, self.entries, target, args))
        self.log.append(f"{what} {target}")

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

    def unignore(self) -> None:
        ignored = [int(i["instrument_id"]) for i in list_ignored_instruments(self.conn)]
        if not ignored:
            return
        iid = self.rng.choice(ignored)
        isin = self.conn.execute("SELECT isin FROM instruments WHERE id = ?", (iid,)).fetchone()[0]
        assert remove_ignored_instrument(self.conn, iid)
        STATS["unignored"] += 1
        self.ops.append(("unignore", isin))
        self.log.append(f"unignore {isin[-4:]}")

    def corporate_action(self) -> None:
        isin, day = self.rng.choice(SPLITS)
        split(self.conn, isin, day)
        STATS["splits"] += 1
        self.ops.append(("split", isin, day))
        self.log.append(f"split {isin[-4:]} {day}")

    def move_pan(self) -> None:
        """What the app's "reassign PAN" does to an account (one that every database has from the start)."""
        institution, external_id = self.rng.choice(
            [("Zerodha", "ZERODHA-PRIMARY"), ("CDSL", DEMAT), ("Manual", "MAN1")]
        )
        pan = self.rng.choice([PAN, PAN2])
        move_account(self.conn, institution, external_id, pan)
        STATS["pan moves"] += 1
        self.ops.append(("move_pan", institution, external_id, pan))
        self.log.append(f"move {institution} to {pan[:3]}")

    def previews(self, conn) -> dict:  # type: ignore[no-untyped-def]
        """What every file not imported would show as new or duplicate, rows in order."""
        shown = {}
        for name, spec in {**{n: f for n, f in self.files.items() if n not in self.live}, **self.probes}.items():
            with parsed(spec):
                probe = preview_import(conn, spec["raw"], name + ".csv")
                confirmed = {a.account_key: spec["pan"] for a in probe.unconfirmed_accounts}
                p = preview_import(conn, spec["raw"], name + ".csv", pan_confirmations=confirmed)
            shown[name] = [(d.row_index, d.status) for d in p.diff_events]
        return shown

    def right_partner(self, conn, book: Book, which: tuple, name: str, prev) -> None:  # type: ignore[no-untyped-def]
        """The expected result gives an answer about the row it was given for: that row (or one that is
        the same row), whichever clashing row the preview shows first. An answer about a row that is
        not here must have been decided by an undo."""
        for n, d in enumerate(prev.diff_events):
            if d.status != "conflict" or d.conflicting_event_id is None:
                continue
            saved = self.partner_of.get((which, str(d.row_index)))
            here = [] if saved is None else [
                (book.handle(row) != saved, int(row["id"]))
                for row in conn.execute(ACTIVE)
                if book.handle(row) in self.same_as(saved)
            ]
            if not here:
                self.gone_partners.add((which, str(d.row_index)))
                self.problem = (
                    f"row {d.row_index} of {name} (commit {which}) clashes with row {d.conflicting_event_id} but was "
                    f"answered about {saved}, which is not here, and no undo decided it"
                )
                continue
            prev.diff_events[n] = dataclasses.replace(d, conflicting_event_id=min(here)[1])

    def row_of(self, conn, book: Book, name: tuple):  # type: ignore[no-untyped-def]
        """The active row a change made on `name` goes to here: the row of that name or one that is
        the same row; for an edit that was not done here, the row it was made on; else none."""
        wanted = self.same_as(name)
        for row in conn.execute(ACTIVE):
            if book.handle(row) in wanted:
                return row
        if name[0] == "e" and name not in book.hand.values():
            return self.row_of(conn, book, self.edited_from[name])
        return None

    def fresh(self, previews: bool = False) -> dict:
        """The surviving actions, done in order on a new database."""
        cfg, conn = setup(self.tmp / "fresh", self.primary)
        book = Book(conn)
        self.problem = None
        self.gone_partners = set()
        for op in self.ops:
            if op[0] in ("imp", "reparse"):
                if op[1]["alive"]:
                    name = op[1]["name"]
                    which = (op[1]["id"], op[2] if op[0] == "reparse" else 0)
                    fid, _ = do_import(
                        conn,
                        cfg,
                        self.files[name],
                        name + ".csv",
                        op[1]["how"],
                        reparse=op[0] == "reparse",
                        decided=self.decisions_about(name, which[1]),
                        check=lambda prev, which=which, name=name: self.right_partner(conn, book, which, name, prev),
                    )
                    book.committed(fid, (op[1]["id"], op[2] if op[0] == "reparse" else 0))
            elif op[0] == "add":
                book.entered(manual_add(conn, *op[2]), ("a", op[1]))
            elif op[0] in ("edit", "delete"):
                row = self.row_of(conn, book, op[2])
                if row is None:  # no surviving import held the row then
                    continue
                try:
                    if op[0] == "edit":
                        book.entered(int(edit_event(conn, int(row["id"]), **op[3])["id"]), ("e", op[1]))
                    else:
                        delete_events(conn, [int(row["id"])], confirm_shortfall=True)
                except ValueError:  # refused here: the change is not made
                    continue
            elif op[0] == "remove":
                inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (op[1],)).fetchone()
                remove_instrument_events(
                    conn, int(inst[0]), pan=op[2], clear_snapshots=op[3], ignore_future_imports=op[4]
                )
            elif op[0] == "unignore":
                inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (op[1],)).fetchone()
                remove_ignored_instrument(conn, int(inst[0]))
            elif op[0] == "split":
                split(conn, op[1], op[2])
            elif op[0] == "move_pan":
                move_account(conn, op[1], op[2], op[3])
        result = state(conn)
        self.fresh_rows = rows(conn)
        if previews:
            result["previews"] = self.previews(conn)
        conn.close()
        shutil.rmtree(self.tmp / "fresh", ignore_errors=True)
        return result


# What each kind of decision says, in words, and what the file it is about must have had.
SAYS = {
    "units_added": (
        "cost unknown",
        "edit it there to enter their cost and purchase date",
        (b"Market Purchase", b"Off-Market Transfer"),
    ),
    "bonus_added": ("bonus units", "cost and purchase date", (b"Bonus Issue",)),
    "units_removed": ("taken out", "delete the row in Holdings → Ledger events", (b"Delivery of shares",)),
    "sale_price_unknown": (
        "sale price unknown",
        "change its type to SELL and enter the sale price",
        (b"Market Sale",),
    ),
    "kept_both": ("Kept both", "delete one of the two rows in Holdings → Ledger events", ()),
    "replaced": ("replaced", "choosing to keep both rows", ()),
}


def decisions_missing(result, files: dict, names: dict[int, str]) -> str | None:  # type: ignore[no-untyped-def]
    """What the undo said it decided must be exactly what the replay left unasked, in words."""
    asked = sorted((file, kind) for file, _, kind in UNASKED)
    told = sorted((d.import_file_id, d.kind) for d in result.decisions)
    if asked != told:
        return f"the undo left {asked} unasked but told the user about {told}"
    for d in result.decisions:
        if not (d.filename and d.instrument and d.what_was_done and d.if_wrong):
            return f"a decision without words: {d}"
        said, way_out, narrations = SAYS[d.kind]
        if said not in d.what_was_done or way_out not in d.if_wrong or d.filename not in d.what_was_done:
            return f"a {d.kind} decision in the wrong words: {d}"
        raw = files[names[d.import_file_id]]["raw"]
        if narrations and not any(n in raw for n in narrations):
            return f"a {d.kind} decision about a file with none of {narrations}: {d}"
    return None


LAST: Run | None = None  # the sequence run last, to look at when it failed
STATS: Counter[str] = Counter()  # for the wide search: what the sequences did and where they stopped
USER_CHANGES = ["add", "edit", "delete", "remove", "reparse", "unignore", "corporate_action", "move_pan"]
USER_WEIGHTS = [3, 7, 3, 2, 2, 2, 1, 2]
# Among files that clash, rows are deleted more often: a deleted row of a file that stays, and an undo
# after which the file no longer has it.
CLASH_WEIGHTS = [2, 4, 8, 1, 2, 1, 0, 2]


def _difference(live: dict, fresh: dict) -> str:
    """The first thing that differs: what only the live database has, and what only the fresh one has."""
    key = next(k for k in live if live[k] != fresh[k])
    only_live = [x for x in live[key] if x not in fresh[key]]
    only_fresh = [x for x in fresh[key] if x not in live[key]]
    return f"[{key}: only live {only_live[:4]} only fresh {only_fresh[:4]}]"[:900]


def run_sequence(seed: int, tmp: Path) -> str | None:
    """None when every step matched (or the sequence reached a refusal that has no expected result)."""
    rng = random.Random(seed)
    files = make_files(rng)
    run = Run(tmp, files, rng)
    global LAST
    LAST = run
    cas_files = sorted(n for n, f in files.items() if f["kind"] == "cas")
    # Often only the statements of the one fund: balances, what replaces them, and what a user
    # enters on them.
    only_cas = bool(cas_files) and rng.random() < 0.5
    if only_cas:
        run.focus = 0.8
    # Or only the depository files and the tradebooks of their company: what explains what.
    depository = sorted(n for n in files if n[0] in "rd")
    only_depository = not only_cas and bool(depository) and random.Random(seed).random() < 0.4
    # Or only files that clash with each other (drawn apart from the rest, so other sequences stay).
    clashing = random.Random(seed * 7 + 1)
    only_clash = clashing.random() < 0.35
    if only_clash:
        files = clash_files(clashing)
        run.files = files
        run.probes = probes_of(files)
        only_cas = only_depository = False
        run.focus = 0.4
    forced_undos = 0  # after an instrument is removed, two undos in a row
    # In that case the tradebooks come first and the depository files after them, so that the
    # trades explain the depository rows and undoing the trades leaves them to be decided.
    first = [n for n in depository if n[0] == "r"] + [n for n in depository if n[0] == "d"] if only_depository else []
    if first and rng.random() < 0.7:
        first.append(rng.choice([n for n in first if n[0] == "r"] or first))  # undone as the next step
    STATS["sequences"] += 1
    try:
        for _ in range(rng.randint(8, 18)):
            names = (
                cas_files if only_cas
                else depository if only_depository
                else sorted(n for n in files if n[0] == "k") if only_clash
                else sorted(files)
            )
            undone = False
            if first:
                k = first.pop(0)
                if k in run.live:
                    pass  # undone below
                else:
                    run.imp(k)
                    k = None
            elif forced_undos and run.live:
                forced_undos -= 1
                k = rng.choice(sorted(run.live))
            elif rng.random() < 0.35:
                what = rng.choices(USER_CHANGES, CLASH_WEIGHTS if only_clash else USER_WEIGHTS)[0]
                if what == "remove":
                    run.remove()
                    forced_undos = 2 if rng.random() < 0.5 else 0
                elif what in ("edit", "delete"):
                    run.change(what)
                else:
                    getattr(run, what)()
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
                problem = decisions_missing(result, files, run.name_of)
                if problem:
                    return f"{problem}: {run.log}"
                if UNASKED:  # the expected result answers each the way the undo said
                    STATS["undos with decisions"] += 1
            STATS["steps"] += 1
            live, fresh = state(run.conn), run.fresh(previews=undone)
            if undone:
                live["previews"] = run.previews(run.conn)
                STATS["previews compared"] += len(live["previews"])
            if run.problem:
                return f"{run.problem}: {run.log}"
            if live != fresh:
                return f"differs in {[k for k in live if live[k] != fresh[k]]}: {run.log} {_difference(live, fresh)}"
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


# Seeds the wide search found failures at, then a spread. The last five fail when an old answer is
# applied to whichever row it now clashes with (888000024, 888000400, 888000760) and when a deleted
# row of a file that stays keeps suppressing it after an undo (888000368, 887000425). 3300113 and
# 3300116 fail at 05d3dd9 when an answer is dropped although the row it was about is still there.
SEEDS = [1653, 2218, 2255, 2281, 2326, 2521, 2717, 2877, 7561, 41309, *range(8), 888000024, 888000400, 888000760, 888000368, 887000425, 1038, 3300113, 3300116]


@pytest.mark.parametrize("seed", SEEDS)
def test_random_imports_undos_and_user_changes_match_fresh_database(tmp_path: Path, seed: int) -> None:
    assert run_sequence(seed, tmp_path) is None


# Sequences in which an undo had to decide something nobody was asked about, one of each kind the
# search can reach.
DECIDED = [
    (111, "replaced"),
    (791, "kept_both"),
    (6343, "units_removed"),
    (10007, "sale_price_unknown"),
    (9394, "bonus_added"),
]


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
    assert [d for d in told if d.kind == kind], f"no {kind} decision in {[d.kind for d in told]}"


def test_an_undo_says_what_it_decided_units_added(tmp_path: Path) -> None:
    raw_buy = zerodha(("RELIANCE", RELIANCE, "2026-11-23", "buy", "10", "1000.00", "T1"))
    raw_late = zerodha(("RELIANCE", RELIANCE, "2026-11-26", "buy", "3", "1000.00", "T2"))
    raw_dep = cdsl(
        [("24-11-2026", RELIANCE, "CR", "7.000", "Market Purchase")],
        [(RELIANCE, "RELIANCE", "7.000")],
    )
    sc = Scenario(
        tmp_path,
        {
            "buy": (raw_buy, "buy.csv", {}),
            "late": (raw_late, "late.csv", {}),
            "dep": (raw_dep, "dep.csv", {}),
        },
    )
    try:
        sc.imp("buy")
        sc.imp("late")
        sc.imp("dep")  # settled by the broker buy: no question yet
        result = reverse_import(sc.conn, sc.ids["buy"])
        assert [d.kind for d in result.decisions] == ["units_added"]
        assert "cost unknown" in result.decisions[0].what_was_done
        assert result.decisions[0].filename == "dep.csv"
    finally:
        sc.close()
