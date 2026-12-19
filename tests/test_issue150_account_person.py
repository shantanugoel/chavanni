"""Issue #150: a second person's account with the same name must not go to the first person.

All names, PANs and statements here are made up.
"""

from __future__ import annotations

import random
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import CASFileType, FileType
from casparser.types import (
    CASData,
    DematAccount,
    DematOwner,
    Equity,
    Folio,
    InvestorInfo,
    NSDLCASData,
    Scheme,
    SchemeValuation,
    StatementPeriod,
)
from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import (
    commit_import,
    preview_import,
    reverse_import,
)
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
OTHER_PAN = "QQQQQ1111Q"
SAME_LAST_PAN = "QQQQQ1234F"  # privacy-scan: allow
SAME_LAST_PAN_2 = "ZZZZZ1234F"  # privacy-scan: allow
HDFC = "INE040A01034"
REL = "INE002A01018"
ORIGIN = {"Origin": "https://localhost"}
CHAVANNI_HEADER = (
    "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
)
ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
)


def setup(path: Path) -> tuple[Config, object]:
    cfg = Config.load(data_dir=path / "data", config_dir=path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def client_for(cfg: Config, conn) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def chavanni(*rows: tuple[str, ...]) -> bytes:
    return CHAVANNI_HEADER.encode() + b"".join(
        (",".join(str(x) for x in row) + "\n").encode() for row in rows
    )


def equity_row(
    account: str,
    pan: str,
    quantity: str,
    day: str,
    *,
    isin: str = HDFC,
    ticker: str = "HDFCBANK",
    name: str = "HDFC Bank Ltd",
    kind: str = "equity",
) -> tuple[str, ...]:
    amount = str(Decimal(quantity) * Decimal("100"))
    return (
        account,
        pan,
        kind,
        isin,
        ticker,
        name,
        "BUY",
        day,
        quantity,
        "100",
        amount,
        "0",
    )


def zerodha(pan: str | None, *rows: tuple[str, str, str, str, str, str, str]) -> bytes:
    header = ZERODHA_HEADER
    if pan is not None:
        header = f"Tradebook for {pan[:2]}1234\n" + header
    body = b"".join(
        f"{sym},{isin},{day},NSE,EQ,{side},{qty},{price},{tid}\n".encode()
        for sym, isin, day, side, qty, price, tid in rows
    )
    return header.encode() + body


def import_file(
    conn,
    cfg,
    raw: bytes,
    name: str,
    *,
    pan: str | None = None,
    pan_for_account: dict[str, str] | None = None,
    force_reparse: bool = False,
):
    prev = preview_import(conn, raw, name, force_reparse=force_reparse)
    confirmations: dict[str, str] = {}
    for u in prev.unconfirmed_accounts:
        value = (pan_for_account or {}).get(u.account_key) or pan
        if value:
            confirmations[u.account_key] = value
    answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
    result = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations=confirmations,
        depository_answers=answers or None,
        force_reparse=force_reparse,
    )
    return prev, result


def units(conn, isin: str = HDFC, pan: str | None = None) -> Decimal:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    return sum(
        (h.units for h in compute_holdings(ledger, rep, pan=pan) if h.isin == isin),
        Decimal("0"),
    )


def active_accounts(conn) -> list[tuple[int, str, str, str, str | None]]:
    return [
        (int(r["id"]), r["kind"], r["institution"], r["external_id"], r["owner_pan"])
        for r in conn.execute(
            "SELECT id, kind, institution, external_id, owner_pan FROM accounts "
            "WHERE status = 'active' ORDER BY id"
        )
    ]


def counts(conn) -> tuple[int, int, int, int]:
    return (
        conn.execute("SELECT count(*) FROM accounts").fetchone()[0],
        conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0],
        conn.execute("SELECT count(*) FROM import_files").fetchone()[0],
        conn.execute("SELECT count(*) FROM statement_snapshots").fetchone()[0],
    )


def _summary_cas(
    day: str,
    folio: str,
    units_qty: int,
    *,
    pan: str,
    cost: int | None = None,
) -> CASData:
    close = Decimal(units_qty)
    nav = Decimal("88")
    scheme = Scheme(
        scheme="Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
        rta_code="PP001",
        rta="CAMS",
        isin="INF879O01027",
        amfi="122639",
        open=Decimal("0"),
        close=close,
        close_calculated=close,
        valuation=SchemeValuation(
            date=day,
            nav=nav,
            cost=Decimal(str(cost if cost is not None else units_qty * 80)),
            value=close * nav,
        ),
        transactions=[],
    )
    return CASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": day}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        cas_type=CASFileType.SUMMARY,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio=folio,
                amc="PPFAS Mutual Fund",
                name="Aarav Sharma",
                PAN=pan,
                schemes=[scheme],
            )
        ],
    )


def _demat_cas(
    day: str,
    *,
    bo_id: str = "1208160012345678",
    owners: list[DematOwner],
    shares: int = 10,
    file_type: FileType = FileType.CDSL,
) -> NSDLCASData:
    dp_id = bo_id[:8]
    client_id = bo_id[8:]
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": day}),
        investor_info=InvestorInfo(
            name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
        ),
        file_type=file_type,
        accounts=[
            DematAccount(
                name="Zerodha Broking",
                type="CDSL Demat Account",
                dp_id=dp_id,
                client_id=client_id,
                folios=1,
                balance=Decimal(shares) * Decimal("1780"),
                owners=owners,
                equities=[
                    Equity(
                        name="HDFC Bank Ltd",
                        isin=HDFC,
                        num_shares=Decimal(shares),
                        price=Decimal("1780"),
                        value=Decimal(shares) * Decimal("1780"),
                        symbol="HDFCBANK",
                        exchange="NSE",
                    )
                ],
                mutual_funds=[],
                bonds=[],
            )
        ],
    )


def _dpc9(bo: str, pan: str, qty: int, day: str = "23-11-2026") -> bytes:
    return (
        f"01~{bo}~{pan}~30-11-2026\n"
        f"05~{HDFC}~HDFCBANK~CR~{day}~{qty}~0\n"
        f"04~{HDFC}~HDFCBANK~{qty}~{qty * 100}~30-11-2026\n"
    ).encode()


# --------------------------------------------------------------------------------------
# The issue story: same account name, two people
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_same_account_name_gives_each_person_their_own_in_either_order(
    tmp_path: Path, order: tuple[int, int]
) -> None:
    cfg, conn = setup(tmp_path)
    files = [
        (chavanni(equity_row("HOME-1", PAN, "10", "2026-04-10")), "asha.csv", PAN),
        (chavanni(equity_row("HOME-1", OTHER_PAN, "4", "2026-04-11")), "ravi.csv", OTHER_PAN),
    ]
    for idx in order:
        raw, name, pan = files[idx]
        import_file(conn, cfg, raw, name, pan=pan)

    assert units(conn, HDFC, PAN) == Decimal("10")
    assert units(conn, HDFC, OTHER_PAN) == Decimal("4")
    accs = active_accounts(conn)
    first_pan, second_pan = (PAN, OTHER_PAN) if order == (0, 1) else (OTHER_PAN, PAN)
    assert any(a[3] == "HOME-1" and a[4] == first_pan for a in accs)
    assert any(
        a[3] == f"HOME-1-{second_pan[-4:]}" and a[4] == second_pan for a in accs
    )
    assert len(accs) == 2
    conn.close()


def test_same_account_name_confirmed_pan_without_pan_column(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    first = chavanni(equity_row("HOME-1", PAN, "10", "2026-04-10"))
    import_file(conn, cfg, first, "asha.csv", pan=PAN)

    second = chavanni(equity_row("HOME-1", "", "4", "2026-04-11"))
    prev = preview_import(conn, second, "ravi.csv")
    key = prev.unconfirmed_accounts[0].account_key
    # The user chooses Ravi's PAN; the account name is already Asha's.
    preview_with_pan = preview_import(conn, second, "ravi.csv", pan_confirmations={key: OTHER_PAN})
    assert preview_with_pan.unconfirmed_accounts[0].existing_pan is None
    assert preview_with_pan.unconfirmed_accounts[0].detected_pan is None
    commit_import(conn, cfg, preview_with_pan, second, pan_confirmations={key: OTHER_PAN})
    assert units(conn, HDFC, PAN) == Decimal("10")
    assert units(conn, HDFC, OTHER_PAN) == Decimal("4")
    conn.close()


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_same_account_name_in_one_batch_preview_then_commit(
    tmp_path: Path, order: tuple[int, int]
) -> None:
    cfg, conn = setup(tmp_path)
    files = [
        (chavanni(equity_row("HOME-1", PAN, "10", "2026-04-10")), "asha.csv", PAN),
        (chavanni(equity_row("HOME-1", OTHER_PAN, "4", "2026-04-11")), "ravi.csv", OTHER_PAN),
    ]
    previews = []
    for raw, name, pan in files:
        prev = preview_import(conn, raw, name)
        key = prev.unconfirmed_accounts[0].account_key
        previews.append((prev, raw, key, pan))
    for idx in order:
        prev, raw, key, pan = previews[idx]
        commit_import(conn, cfg, prev, raw, pan_confirmations={key: pan})
    assert units(conn, HDFC, PAN) == Decimal("10")
    assert units(conn, HDFC, OTHER_PAN) == Decimal("4")
    conn.close()


# --------------------------------------------------------------------------------------
# Undo, re-read and a later file finding the same account
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("import_order", "undo_idx"),
    [((0, 1), 0), ((0, 1), 1), ((1, 0), 0), ((1, 0), 1)],
)
def test_undo_leaves_the_other_person_and_reimport_uses_the_same_account(
    tmp_path: Path, import_order: tuple[int, int], undo_idx: int
) -> None:
    cfg, conn = setup(tmp_path)
    files = [
        (chavanni(equity_row("HOME-1", PAN, "10", "2026-04-10")), "asha.csv", PAN),
        (chavanni(equity_row("HOME-1", OTHER_PAN, "4", "2026-04-11")), "ravi.csv", OTHER_PAN),
    ]
    ids: dict[int, int] = {}
    for idx in import_order:
        raw, name, pan = files[idx]
        _, res = import_file(conn, cfg, raw, name, pan=pan)
        ids[idx] = res.import_file_id
    before_accounts = active_accounts(conn)
    other_idx = 1 - undo_idx
    other_account = next(a for a in before_accounts if a[4] == files[other_idx][2])
    other_rows = conn.execute(
        "SELECT id, account_id, quantity FROM ledger_events WHERE account_id = ? AND event_type != 'REVERSAL' ORDER BY id",
        (other_account[0],),
    ).fetchall()

    reverse_import(conn, ids[undo_idx])

    assert units(conn, HDFC, files[undo_idx][2]) == Decimal("0")
    assert units(conn, HDFC, files[other_idx][2]) == Decimal(
        "10" if other_idx == 0 else "4"
    )
    after_accounts = active_accounts(conn)
    assert after_accounts == before_accounts
    assert other_account in after_accounts
    after_other_rows = conn.execute(
        "SELECT id, account_id, quantity FROM ledger_events WHERE account_id = ? AND event_type != 'REVERSAL' ORDER BY id",
        (other_account[0],),
    ).fetchall()
    assert [tuple(r) for r in after_other_rows] == [tuple(r) for r in other_rows]

    # Importing the undone file again finds the same account it used before.
    raw, name, pan = files[undo_idx]
    _, again = import_file(conn, cfg, raw, name, pan=pan)
    assert active_accounts(conn) == before_accounts
    again_account = next(a for a in active_accounts(conn) if a[4] == pan)
    assert again_account[0] == next(
        a[0] for a in before_accounts if a[4] == pan
    )
    assert units(conn, HDFC, PAN) == Decimal("10")
    assert units(conn, HDFC, OTHER_PAN) == Decimal("4")
    conn.close()


@pytest.mark.parametrize("which", [0, 1])
def test_reread_of_either_file_keeps_both_people(tmp_path: Path, which: int) -> None:
    cfg, conn = setup(tmp_path)
    files = [
        (chavanni(equity_row("HOME-1", PAN, "10", "2026-04-10")), "asha.csv", PAN),
        (chavanni(equity_row("HOME-1", OTHER_PAN, "4", "2026-04-11")), "ravi.csv", OTHER_PAN),
    ]
    ids = []
    for raw, name, pan in files:
        _, res = import_file(conn, cfg, raw, name, pan=pan)
        ids.append(res.import_file_id)
    before_accounts = active_accounts(conn)
    with client_for(cfg, conn) as client:
        r = client.post(f"/api/imports/{ids[which]}/reread", headers=ORIGIN)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["reread"]["nothing_changes"] is True, body
        done = client.post(
            "/api/imports/commit",
            json={"preview_token": body["preview_token"]},
            headers=ORIGIN,
        )
        assert done.status_code == 200, done.text
    assert active_accounts(conn) == before_accounts
    assert units(conn, HDFC, PAN) == Decimal("10")
    assert units(conn, HDFC, OTHER_PAN) == Decimal("4")
    conn.close()


def test_later_file_for_the_same_person_finds_the_same_account(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    import_file(conn, cfg, chavanni(equity_row("HOME-1", PAN, "10", "2026-04-10")), "a1.csv", pan=PAN)
    import_file(
        conn, cfg, chavanni(equity_row("HOME-1", OTHER_PAN, "4", "2026-04-11")), "r1.csv", pan=OTHER_PAN
    )
    import_file(
        conn, cfg, chavanni(equity_row("HOME-1", OTHER_PAN, "6", "2026-04-12")), "r2.csv", pan=OTHER_PAN
    )
    accs = active_accounts(conn)
    assert len(accs) == 2
    assert units(conn, HDFC, PAN) == Decimal("10")
    assert units(conn, HDFC, OTHER_PAN) == Decimal("10")
    conn.close()


# --------------------------------------------------------------------------------------
# Same last four characters and Zerodha's existing rule
# --------------------------------------------------------------------------------------


def test_three_people_with_the_same_last_four_characters(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    pans = [PAN, SAME_LAST_PAN, SAME_LAST_PAN_2]
    for i, pan in enumerate(pans):
        import_file(
            conn,
            cfg,
            chavanni(equity_row("HOME-1", pan, str(i + 1), f"2026-04-1{i}")),
            f"f{i}.csv",
            pan=pan,
        )
    # A later file for the second person finds their own disambiguated account again.
    import_file(
        conn,
        cfg,
        chavanni(equity_row("HOME-1", pans[1], "5", "2026-04-20")),
        "second-later.csv",
        pan=pans[1],
    )
    accounts = [(a[3], a[4]) for a in active_accounts(conn)]
    assert ("HOME-1", PAN) in accounts
    assert ("HOME-1-234F", pans[1]) in accounts
    assert ("HOME-1-234F-2", pans[2]) in accounts
    assert len(accounts) == 3
    assert units(conn, HDFC, PAN) == Decimal("1")
    assert units(conn, HDFC, pans[1]) == Decimal("2") + Decimal("5")
    assert units(conn, HDFC, pans[2]) == Decimal("3")
    conn.close()


def test_zerodha_primary_rule_is_generalised_and_handles_same_last_four(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    pans = [PAN, SAME_LAST_PAN, SAME_LAST_PAN_2]
    for i, pan in enumerate(pans):
        raw = zerodha(None, ("INFY", "INE009A01021", f"2026-04-1{i}", "buy", "1", "100.00", f"T{i}"))
        prev = preview_import(conn, raw, f"tb{i}.csv")
        key = prev.unconfirmed_accounts[0].account_key
        commit_import(conn, cfg, prev, raw, pan_confirmations={key: pan})
    # Same person's next tradebook finds the same ZERODHA-1234 account.
    raw = zerodha(None, ("INFY", "INE009A01021", "2026-04-20", "buy", "2", "100.00", "T20"))
    prev = preview_import(conn, raw, "tb-later.csv")
    key = prev.unconfirmed_accounts[0].account_key
    commit_import(conn, cfg, prev, raw, pan_confirmations={key: pans[1]})
    accounts = [(a[3], a[4]) for a in active_accounts(conn)]
    assert ("ZERODHA-PRIMARY", pans[0]) in accounts
    assert ("ZERODHA-234F", pans[1]) in accounts
    assert ("ZERODHA-234F-2", pans[2]) in accounts
    assert len(accounts) == 3
    conn.close()


# --------------------------------------------------------------------------------------
# EPF and PPF accounts from a Chavanni CSV
# --------------------------------------------------------------------------------------


def test_epf_and_ppf_same_name_get_their_own_account_for_each_person(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    for pan, amount in ((PAN, "1000"), (OTHER_PAN, "2000")):
        raw = chavanni(
            ("PPF-SBI", pan, "ppf", "", "", "Public Provident Fund", "CONTRIBUTION", "2026-04-05", "1", "1", amount, "0"),
            ("EPF-EPFO", pan, "epf", "", "", "Employees Provident Fund", "CONTRIBUTION", "2026-04-06", "1", "1", amount, "0"),
        )
        import_file(conn, cfg, raw, f"{pan}.csv", pan=pan)

    accs = active_accounts(conn)
    ppf = [a for a in accs if a[3].startswith("PPF-SBI")]
    epf = [a for a in accs if a[3].startswith("EPF-EPFO")]
    assert len(ppf) == 2 and len(epf) == 2
    assert {a[4] for a in ppf} == {PAN, OTHER_PAN}
    assert {a[4] for a in epf} == {PAN, OTHER_PAN}
    for pan, amount in ((PAN, "1000"), (OTHER_PAN, "2000")):
        for prefix in ("PPF-SBI", "EPF-EPFO"):
            client = conn.execute(
                "SELECT a.external_id, a.owner_pan, le.amount FROM ledger_events le "
                "JOIN accounts a ON a.id = le.account_id "
                "WHERE a.status = 'active' AND a.external_id LIKE ? AND a.owner_pan = ? "
                "AND le.event_type != 'REVERSAL'",
                (f"{prefix}%", pan),
            ).fetchall()
            assert len(client) == 1
            assert client[0]["amount"] == amount
    conn.close()


# --------------------------------------------------------------------------------------
# Joint accounts keep working as before
# --------------------------------------------------------------------------------------


def test_joint_cas_with_second_holder_pan_is_still_a_secondary_copy(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    first = _demat_cas(
        "2026-04-30",
        owners=[DematOwner(name="Aarav Sharma", PAN=PAN)],
        shares=10,
    )
    raw1 = b"%PDF-1.4 joint-first"
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=first):
        import_file(conn, cfg, raw1, "first.pdf", pan=PAN)
    acc_id = active_accounts(conn)[0][0]
    units_before = units(conn, HDFC, PAN)

    joint = _demat_cas(
        "2026-04-30",
        owners=[
            DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
            DematOwner(name="Aarav Sharma", PAN=PAN),
        ],
        shares=10,
    )
    raw2 = b"%PDF-1.4 joint-second"
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=joint):
        prev = preview_import(conn, raw2, "joint.pdf")
        assert prev.unconfirmed_accounts[0].is_secondary_joint_copy is True
        assert prev.new_count == 0
        assert prev.duplicate_count == 1
        commit_import(conn, cfg, prev, raw2)
    assert active_accounts(conn)[0][0] == acc_id
    assert len(active_accounts(conn)) == 1
    assert units(conn, HDFC, PAN) == units_before
    assert units(conn, HDFC, OTHER_PAN) == Decimal("0")
    conn.close()


def test_joint_cdsl_file_with_second_holder_pan_uses_the_joint_account(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    joint = _demat_cas(
        "2026-04-30",
        owners=[
            DematOwner(name="Aarav Sharma", PAN=PAN),
            DematOwner(name="Meera Sharma", PAN=OTHER_PAN),
        ],
        shares=10,
    )
    raw_cas = b"%PDF-1.4 joint-cdsl"
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=joint):
        import_file(conn, cfg, raw_cas, "joint.pdf", pan=PAN)
    accounts_before = active_accounts(conn)
    assert len(accounts_before) == 1
    acc_id = accounts_before[0][0]

    dpc9 = _dpc9("1208160012345678", OTHER_PAN, 5)
    prev = preview_import(conn, dpc9, "joint.dpc9")
    assert prev.unconfirmed_accounts[0].is_secondary_joint_copy is False
    answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
    commit_import(conn, cfg, prev, dpc9, depository_answers=answers or None)
    assert [a[0] for a in active_accounts(conn)] == [acc_id]
    assert active_accounts(conn)[0][4] == PAN
    assert units(conn, HDFC, PAN) == Decimal("15")
    assert units(conn, HDFC, OTHER_PAN) == Decimal("0")
    conn.close()


# --------------------------------------------------------------------------------------
# Real account numbers: single holder another PAN is refused in preview and commit
# --------------------------------------------------------------------------------------


def _folio_file(day: str, qty: int, pan: str) -> tuple[bytes, CASData]:
    raw = f"%PDF-1.4 folio-{pan}-{day}-{qty}".encode()
    return raw, _summary_cas(day, "12345678/90", qty, pan=pan)


def _demat_file(day: str, qty: int, pan: str) -> tuple[bytes, NSDLCASData]:
    raw = f"%PDF-1.4 demat-{pan}-{day}-{qty}".encode()
    model = _demat_cas(
        day,
        bo_id="1208160012345678",
        owners=[DematOwner(name="Aarav Sharma" if pan == PAN else "Meera Sharma", PAN=pan)],
        shares=qty,
    )
    return raw, model


@pytest.mark.parametrize("kind", ["folio", "demat"])
def test_single_holder_real_account_number_under_another_pan_is_refused(
    tmp_path: Path, kind: str
) -> None:
    cfg, conn = setup(tmp_path)
    maker = _folio_file if kind == "folio" else _demat_file
    raw_a, model_a = maker("2026-04-30", 10, PAN)
    raw_b, model_b = maker("2026-05-31", 4, OTHER_PAN)
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model_a):
        import_file(conn, cfg, raw_a, "a.pdf", pan=PAN)
    before = counts(conn)
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model_b):
        with pytest.raises(IngestionError) as exc:
            preview_import(conn, raw_b, "b.pdf")
        msg = str(exc.value)
        number = "12345678/90" if kind == "folio" else "1208160012345678"
        assert (
            f"Account {'PPFAS Mutual Fund' if kind == 'folio' else 'CDSL'} · {number} "
            f"belongs to PAN ******234F, but the file names PAN ******111Q."
        ) in msg
        assert (
            "You can change the account's owner in Settings, or choose the right file."
        ) in msg
        assert PAN not in msg and OTHER_PAN not in msg
        # At the API edge the refusal is a clear 400 and nothing was written.
        with client_for(cfg, conn) as client:
            r = client.post(
                "/api/imports/preview",
                files={"file": ("b.pdf", raw_b, "application/pdf")},
                headers=ORIGIN,
            )
            assert r.status_code == 400, r.text
            assert "belongs to PAN ******234F" in r.text
            assert PAN not in r.text and OTHER_PAN not in r.text
    assert counts(conn) == before
    isin = HDFC if kind == "demat" else "INF879O01027"
    assert units(conn, isin, PAN) == Decimal("10")
    assert units(conn, isin, OTHER_PAN) == Decimal("0")
    conn.close()


@pytest.mark.parametrize("kind", ["folio", "demat"])
def test_single_holder_real_account_number_refused_at_commit_when_it_appeared_after_preview(
    tmp_path: Path, kind: str
) -> None:
    cfg, conn = setup(tmp_path)
    maker = _folio_file if kind == "folio" else _demat_file
    raw_a, model_a = maker("2026-04-30", 10, PAN)
    raw_b, model_b = maker("2026-05-31", 4, OTHER_PAN)
    # Preview B while no one owns the real number yet.
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model_b):
        prev_b = preview_import(conn, raw_b, "b.pdf")
    # Then A's file arrives and claims the number for Asha.
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model_a):
        import_file(conn, cfg, raw_a, "a.pdf", pan=PAN)
    before = counts(conn)
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model_b):
        with pytest.raises(IngestionError) as exc:
            commit_import(conn, cfg, prev_b, raw_b, pan_confirmations={prev_b.unconfirmed_accounts[0].account_key: OTHER_PAN})
    assert "belongs to PAN ******234F, but the file names PAN ******111Q." in str(exc.value)
    assert counts(conn) == before
    isin = HDFC if kind == "demat" else "INF879O01027"
    assert units(conn, isin, PAN) == Decimal("10")
    assert units(conn, isin, OTHER_PAN) == Decimal("0")
    conn.close()


# --------------------------------------------------------------------------------------
# Archive export and import
# --------------------------------------------------------------------------------------


def test_archive_export_and_import_keeps_both_same_named_accounts(tmp_path: Path) -> None:
    src, src_conn = setup(tmp_path / "src")
    import_file(
        src_conn, src, chavanni(equity_row("HOME-1", PAN, "10", "2026-04-10")), "a.csv", pan=PAN
    )
    import_file(
        src_conn,
        src,
        chavanni(equity_row("HOME-1", OTHER_PAN, "4", "2026-04-11")),
        "b.csv",
        pan=OTHER_PAN,
    )
    src_accounts = active_accounts(src_conn)
    src_units = (
        units(src_conn, HDFC, PAN),
        units(src_conn, HDFC, OTHER_PAN),
    )
    archive = export_ledger_archive(src_conn)
    src_conn.close()

    dst, dst_conn = setup(tmp_path / "dst")
    try:
        prev = preview_import(dst_conn, archive, "chavanni_ledger.zip")
        res = commit_import(dst_conn, dst, prev, archive)
        assert res.inserted_events == 2
        assert active_accounts(dst_conn) == src_accounts
        assert (units(dst_conn, HDFC, PAN), units(dst_conn, HDFC, OTHER_PAN)) == src_units
    finally:
        dst_conn.close()


# --------------------------------------------------------------------------------------
# Random: import, undo and reimport with a few people and account names
# --------------------------------------------------------------------------------------


def test_random_imports_and_undos_add_up_per_person(tmp_path: Path) -> None:
    rng = random.Random(150)
    pans = [PAN, SAME_LAST_PAN, SAME_LAST_PAN_2]
    account_names = ["HOME-1", "PPF-SBI", "ZERODHA"]
    for seq in range(3):
        cfg, conn = setup(tmp_path / f"seq{seq}")
        files = []
        for i in range(8):
            pan = rng.choice(pans)
            account = rng.choice(account_names)
            qty = Decimal(str(rng.randint(1, 9)))
            day = f"2026-{i + 1:02d}-10"
            raw = chavanni(equity_row(account, pan, str(qty), day))
            files.append((raw, f"f{i}.csv", pan, account, qty))
        active: dict[int, int] = {}  # file index -> import_file_id
        undone: dict[int, int] = {}  # file index -> import_file_id (still in DB)
        order = list(range(len(files)))
        rng.shuffle(order)
        next_file = 0
        for _ in range(18):
            choices = []
            if next_file < len(order):
                choices.append("import")
            if active:
                choices.append("undo")
            if undone:
                choices.append("reimport")
            if not choices:
                break
            action = rng.choice(choices)
            if action == "import":
                idx = order[next_file]
                next_file += 1
                raw, name, pan, _, _ = files[idx]
                _, res = import_file(conn, cfg, raw, name, pan=pan)
                active[idx] = res.import_file_id
            elif action == "undo":
                idx = rng.choice(sorted(active))
                reverse_import(conn, active.pop(idx))
                undone[idx] = max(
                    int(r["id"]) for r in conn.execute("SELECT id FROM import_files")
                )
            else:
                idx = rng.choice(sorted(undone))
                undone.pop(idx)
                raw, name, pan, _, _ = files[idx]
                _, res = import_file(conn, cfg, raw, name, pan=pan)
                active[idx] = res.import_file_id
            for pan in pans:
                expected = sum((files[i][4] for i in active if files[i][2] == pan), Decimal("0"))
                assert units(conn, HDFC, pan) == expected
        conn.close()


# --------------------------------------------------------------------------------------
# NPS PRAN is a real number: another PAN is refused and the PRAN stays masked
# --------------------------------------------------------------------------------------


def test_nps_pran_held_by_another_pan_is_refused_and_stays_masked(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    pran = "110000000041"
    header = (
        "account,pran,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,"
        "fees,scheme_code,pension_fund_manager,asset_class,nps_tier,employee_amount,"
        "employer_amount,voluntary_amount\n"
    )

    def nps_csv(pan: str, qty: str, day: str) -> bytes:
        row = (
            f"{pran},,{pan},nps,,,SBI NPS Scheme E Tier I,BUY,{day},{qty},20,{Decimal(qty) * 20},0,"
            "SM001003,SBI Pension Funds,E,I,1000,800,200\n"
        )
        return (header + row).encode()

    second = nps_csv(OTHER_PAN, "100", "2025-05-10")
    # Previewed before anyone owns the PRAN, then Asha's file claims it first: the commit is
    # refused with the PRAN masked and nothing of Ravi's file is written.
    early_preview = preview_import(conn, second, "ravi-nps.csv")
    first = nps_csv(PAN, "100", "2025-04-10")
    import_file(conn, cfg, first, "asha-nps.csv", pan=PAN)
    assert active_accounts(conn)[0][1] == "nps"
    assert active_accounts(conn)[0][4] == PAN
    before = counts(conn)
    with pytest.raises(IngestionError) as commit_exc:
        commit_import(
            conn,
            cfg,
            early_preview,
            second,
            pan_confirmations={
                early_preview.unconfirmed_accounts[0].account_key: OTHER_PAN
            },
        )
    assert "Account NPS Tier I · ******0041 belongs to PAN ******234F" in str(
        commit_exc.value
    )
    assert pran not in str(commit_exc.value)
    assert counts(conn) == before

    with pytest.raises(IngestionError) as exc:
        preview_import(conn, second, "ravi-nps.csv")
    msg = str(exc.value)
    assert (
        "Account NPS Tier I · ******0041 belongs to PAN ******234F, "
        "but the file names PAN ******111Q."
    ) in msg
    assert pran not in msg
    assert PAN not in msg and OTHER_PAN not in msg
    with client_for(cfg, conn) as client:
        r = client.post(
            "/api/imports/preview",
            files={"file": ("ravi-nps.csv", second, "text/csv")},
            headers=ORIGIN,
        )
        assert r.status_code == 400, r.text
        assert pran not in r.text
        assert "NPS Tier I · ******0041" in r.text
    assert counts(conn) == before
    assert len(active_accounts(conn)) == 1
    assert active_accounts(conn)[0][4] == PAN
    conn.close()
