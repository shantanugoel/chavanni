"""Helpers for building made-up statement imports, folios and demat files in tests."""

from __future__ import annotations

import itertools
import sqlite3
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from casparser.enums import CASFileType, FileType
from casparser.types import (
    Bond,
    CASData,
    DematAccount,
    DematOwner,
    Equity,
    Folio,
    InvestorInfo,
    MutualFund,
    NSDLCASData,
    Scheme,
    SchemeValuation,
    StatementPeriod,
)

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)

PAN = "ABCDE1234F"
OTHER_PAN = "QQQQQ1111Q"
HDFC = "INE040A01034"
INFY = "INE009A01021"
REL = "INE002A01018"
SUMMARY_ISIN = "INF879O01027"
ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
)
CHAV_HEADER = (
    "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
)


def setup(path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=path / "data", config_dir=path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _owner(pan: str = PAN) -> list[DematOwner]:
    return [DematOwner(name="Aarav Sharma", PAN=pan)]


def _investor() -> InvestorInfo:
    return InvestorInfo(
        name="Aarav Sharma", email="a@example.com", address="Bengaluru", mobile="9999999999"
    )


def demat_cas_model(
    statement_date: str,
    accounts: list[dict],
    *,
    file_type: FileType = FileType.CDSL,
    pan: str = PAN,
) -> NSDLCASData:
    """accounts: dicts with dp_id, client_id, equities, mutual_funds, bonds."""
    out = []
    for spec in accounts:
        equities = [
            Equity(
                name=name,
                isin=isin,
                num_shares=Decimal(str(qty)),
                price=Decimal(str(price)),
                value=Decimal(str(qty)) * Decimal(str(price)),
                symbol=name.split()[0].upper(),
                exchange="NSE",
            )
            for isin, name, qty, price in spec.get("equities", [])
        ]
        bonds = [
            Bond(
                name=name,
                isin=isin,
                num_bonds=Decimal(str(qty)),
                market_price=Decimal(str(price)),
                value=Decimal(str(qty)) * Decimal(str(price)),
            )
            for isin, name, qty, price in spec.get("bonds", [])
        ]
        mfs = []
        for mf in spec.get("mutual_funds", []):
            mfs.append(
                MutualFund(
                    name=mf.get("name", "Parag Parikh Flexi Cap Fund - Direct Plan - Growth"),
                    isin=mf.get("isin", SUMMARY_ISIN),
                    amfi=mf.get("amfi", "122639"),
                    type=mf.get("type", "Equity Scheme"),
                    balance=Decimal(str(mf["units"])),
                    nav=Decimal(str(mf.get("nav", 88))),
                    value=Decimal(str(mf["units"])) * Decimal(str(mf.get("nav", 88))),
                    total_cost=(
                        Decimal(str(mf["cost"])) if mf.get("cost") is not None else None
                    ),
                    folio=mf.get("folio") or None,
                )
            )
        out.append(
            DematAccount(
                name=spec.get("name", "Zerodha Broking"),
                type=spec.get("type", "CDSL Demat Account"),
                dp_id=spec.get("dp_id", "12081600"),
                client_id=spec.get("client_id", "12345678"),
                folios=1,
                balance=sum((e.value for e in equities), Decimal("0")),
                owners=_owner(pan),
                equities=equities,
                mutual_funds=mfs,
                bonds=bonds,
            )
        )
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": statement_date}),
        investor_info=_investor(),
        file_type=file_type,
        accounts=out,
    )


def mf_pseudo_cas(
    statement_date: str, folio: str | None, units: int, *, pan: str = PAN, cost: int | None = None
) -> NSDLCASData:
    mf = MutualFund(
        name="Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
        isin=SUMMARY_ISIN,
        amfi="122639",
        type="Equity Scheme",
        balance=Decimal(units),
        nav=Decimal("88"),
        value=Decimal(units) * Decimal("88"),
        **({"total_cost": Decimal(cost)} if cost is not None else {}),
        **({"folio": folio} if folio is not None else {}),
    )
    return NSDLCASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": statement_date}),
        investor_info=_investor(),
        file_type=FileType.CDSL,
        accounts=[
            DematAccount(
                name="Mutual Fund Folios",
                type="Mutual Fund Folios",
                dp_id="",
                client_id="",
                folios=1,
                balance=Decimal(units) * Decimal("88"),
                owners=_owner(pan),
                equities=[],
                mutual_funds=[mf],
                bonds=[],
            )
        ],
    )


def summary_cas_model(
    statement_date: str,
    folios: list[dict],
    *,
    pan: str = PAN,
    file_type: FileType = FileType.CAMS,
) -> CASData:
    out = []
    for spec in folios:
        schemes = []
        for sch in spec["schemes"]:
            close = Decimal(str(sch["close"]))
            cost = sch.get("cost")
            nav = Decimal(str(sch.get("nav", 88)))
            schemes.append(
                Scheme(
                    scheme=sch.get("name", "Parag Parikh Flexi Cap Fund - Direct Plan - Growth"),
                    rta_code="PP001",
                    rta="CAMS",
                    isin=sch.get("isin", SUMMARY_ISIN),
                    amfi=sch.get("amfi", "122639"),
                    open=Decimal("0"),
                    close=close,
                    close_calculated=close,
                    valuation=SchemeValuation(
                        date=statement_date,
                        nav=nav,
                        cost=Decimal(str(cost)) if cost is not None else None,
                        value=close * nav,
                    ),
                    transactions=[],
                )
            )
        out.append(
            Folio(
                folio=spec["folio"],
                amc="PPFAS Mutual Fund",
                name="Aarav Sharma",
                PAN=pan,
                schemes=schemes,
            )
        )
    return CASData(
        statement_period=StatementPeriod(**{"from": "2025-01-01", "to": statement_date}),
        investor_info=_investor(),
        cas_type=CASFileType.SUMMARY,
        file_type=file_type,
        folios=out,
    )


def zerodha_file(rows: list[tuple[str, str, str, str, str, str, str]]) -> bytes:
    return ZERODHA_HEADER.encode() + b"".join(
        f"{sym},{isin},{day},NSE,EQ,{side},{qty},{price},{tid}\n".encode()
        for sym, isin, day, side, qty, price, tid in rows
    )


def udiff_credit_file(
    bo: str,
    day: str,
    qty: int,
    narration: str,
    *,
    isin: str = HDFC,
    name: str = "HDFC BANK LTD",
    closing: int | None = None,
    pan: str = PAN,
) -> bytes:
    lines = [
        f'"BO ID","{bo}"\n"PAN","{pan}"\n',
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit",'
        '"Quantity","Current Balance","Counter Party BO ID","Description"\n',
        f'"{day}","S1","{isin}","{name} EQ","CR","{qty}.000","{qty}.000",'
        '"1208160000000000","' + narration + '"\n',
    ]
    if closing is not None:
        lines.append(
            '"ISIN","Security Description","Free Quantity","Locked Quantity","Pledged Quantity",'
            '"Earmarked Quantity","Total Holding Quantity","Market Value (INR)"\n'
            f'"{isin}","{name} EQ","{closing}.000","0.000","0.000","0.000","{closing}.000","1000.00"\n'
        )
    return "".join(lines).encode()


def chavanni_file(rows: list[tuple]) -> bytes:
    # account, pan, kind, isin, ticker, name, event_type, trade_date, qty, price, amount, fees
    return CHAV_HEADER.encode() + b"".join(
        f"{','.join(str(x) for x in row)}\n".encode() for row in rows
    )


def import_file(
    conn,
    cfg,
    spec: dict,
    *,
    account_overrides: dict[str, int] | None = None,
    force_reparse: bool = False,
):
    raw = spec["raw"]
    name = spec["name"]
    cas = spec.get("cas")
    if cas is not None:
        cm = patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=cas)
    else:
        import contextlib

        cm = contextlib.nullcontext()
    with cm:
        prev = preview_import(conn, raw, name, force_reparse=force_reparse, account_overrides=account_overrides)
        confirmations = {u.account_key: spec.get("pan", PAN) for u in prev.unconfirmed_accounts}
        answers = {
            g.group_key: spec.get("answer", "add")
            for g in prev.depository_groups
            if g.needs_answer
        }
        res = commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations=confirmations,
            depository_answers=answers,
            account_overrides=account_overrides,
            instrument_answers=spec.get("instrument_answers"),
            confirm_foreign_isin_rupees=bool(spec.get("confirm_foreign_isin_rupees", False)),
            force_reparse=force_reparse,
        )
    return prev, res


def holdings_units(conn, isin: str = HDFC, *, pan: str | None = PAN) -> Decimal:
    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    rows = [h for h in compute_holdings(ledger, rep, pan=pan) if h.isin == isin]
    return sum((h.units for h in rows), Decimal("0"))


def snapshot(conn) -> dict:
    from chavanni.core.tax.gains import realized_gains

    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    accounts = sorted(
        (a.kind, a.institution, a.external_id, a.owner_pan)
        for a in ledger.accounts.values()
        if a.status == "active"
    )
    lots = []
    for lot in rep.open_lots:
        if lot.remaining_units <= 0:
            continue
        acc = ledger.accounts[lot.account_id]
        inst = ledger.instruments[lot.instrument_id]
        lots.append(
            (
                acc.kind,
                acc.institution,
                acc.external_id,
                inst.isin,
                lot.event_type,
                str(lot.remaining_units),
                str(lot.remaining_cost),
                lot.cost_known,
                lot.acquired_known,
                lot.acq_date.isoformat(),
                str(lot.bonus_stripping_adjustment),
                str(lot.split_date) if lot.split_date else "",
            )
        )
    lots.sort()
    holdings = sorted(
        (
            h.isin or "",
            str(h.units),
            str(h.cost_basis) if h.cost_basis is not None else "",
            h.cost_known,
            h.acquired_known,
        )
        for h in compute_holdings(ledger, rep)
    )
    rec = sorted(
        (
            r.account_label,
            r.isin or "",
            r.as_of.isoformat(),
            str(r.reported_units),
            str(r.computed_units),
            str(r.diff_units),
            r.status,
            r.note,
        )
        for r in compute_reconcile(ledger)
    )
    gains = []
    for fy in ("2025-26", "2026-27"):
        g = realized_gains(ledger, fy, PAN)
        for row in g.rows:
            gains.append(
                (
                    fy,
                    row.sell_date.isoformat(),
                    str(row.units),
                    str(row.actual_cost),
                    str(row.gain),
                    str(row.bonus_stripping_loss_ignored),
                    str(row.bonus_stripping_cost_adjustment),
                    row.rule_note or "",
                )
            )
        for row in g.incomplete_rows:
            gains.append((fy, "incomplete", row.status, str(row.units)))
    gains.sort()
    return {
        "accounts": accounts,
        "lots": lots,
        "holdings": holdings,
        "reconcile": rec,
        "gains": gains,
    }


def run_every_order(tmp_path: Path, specs: list[dict], *, undo_reimport: bool = True):
    """Import specs in every order, and with each file undone and re-imported; return snapshots."""
    results = []
    for ord_idx, order in enumerate(itertools.permutations(range(len(specs)))):
        cfg, conn = setup(tmp_path / f"ord_{ord_idx}")
        file_ids: dict[int, int] = {}
        for idx in order:
            _, res = import_file(conn, cfg, specs[idx])
            file_ids[idx] = res.import_file_id
        base = snapshot(conn)
        results.append(base)
        if undo_reimport:
            for idx in order:
                reverse_import(conn, file_ids[idx])
                _, res2 = import_file(conn, cfg, specs[idx])
                file_ids[idx] = res2.import_file_id
                again = snapshot(conn)
                assert again == base, (
                    "undo+reimport changed state",
                    [specs[i]["name"] for i in order],
                    specs[idx]["name"],
                    base,
                    again,
                )
        conn.close()
    return results


def assert_all_same(results: list[dict]) -> dict:
    first = results[0]
    for i, res in enumerate(results[1:], 1):
        assert res == first, (i, first, res)
    return first
