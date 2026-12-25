"""Shared loader for made-up JSON ledger fixtures (`tests/fixtures/tax_cases/` and reference ledgers).

Loads a fixture JSON into an empty SQLite database using the app's own entry paths (manual events,
corporate actions, classification overrides, 31-Jan-2018 FMV, and optional dated prices), then
returns the loaded ``Ledger`` and ``ReplayResult``.
"""

from __future__ import annotations

import inspect
import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.accounts import resolve_manual_account
from chavanni.core.ledger import corporate_actions as corp_actions
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.fmv_2018 import set_user_fmv_2018
from chavanni.core.ledger.mutations import (
    insert_manual_event,
    parse_event_date,
    parse_event_decimal,
    validate_epf_amounts,
    validate_event_values,
)
from chavanni.core.tax.class_override import set_user_override

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "tax_cases"
AS_OF = date(2026, 12, 18)
FIXED_UTC = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
NOW = FIXED_UTC.isoformat()
ZERO = Decimal("0")
HUNDRED = Decimal("100")

APP_KIND = {
    "equity": "equity",
    "etf": "etf",
    "mutual_fund": "mutual_fund",
    "gold_bond": "sgb",
    "sgb": "sgb",
    "epf": "epf",
    "ppf": "ppf",
    "custom": "custom",
}

APP_EVENT = {
    "BUY": "BUY",
    "SELL": "SELL",
    "SIP": "BUY",
    "REDEMPTION": "REDEMPTION",
    "SWITCH_IN": "SWITCH_IN",
    "SWITCH_OUT": "SWITCH_OUT",
    "TRANSFER_IN": "TRANSFER_IN",
    "TRANSFER_OUT": "TRANSFER_OUT",
    "OPENING_BALANCE": "OPENING_LOT",
    "SGB_ISSUE": "SGB_ISSUE",
    "SGB_MATURITY": "REDEMPTION",
    "SGB_PREMATURE": "REDEMPTION",
    "CONTRIBUTION": "CONTRIBUTION",
    "INTEREST": "INTEREST",
    "DIVIDEND": "DIVIDEND",
    "WITHDRAWAL": "WITHDRAWAL",
}


@dataclass
class LoadedCase:
    cfg: Config
    conn: sqlite3.Connection
    event_to_tx: dict[int, str]
    action_to_ca: dict[int, str]
    tx_to_event: dict[str, int]
    ca_to_action: dict[str, int]
    ledger: object
    replay: object
    support_notes: list[str]
    instruments: dict[str | None, int]


def fixture_files() -> list[Path]:
    return sorted(FIXTURES.glob("*.json"))


def load_case_file(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def case_fys(case: dict) -> list[str]:
    raw = str(case["financial_year"])
    if " to " in raw:
        return [part.strip() for part in raw.split(" to ")]
    return [raw]


def _split_amfi_category(text: str | None) -> tuple[str | None, str | None]:
    if not text:
        return None, None
    if " - " in text:
        category, sub = text.split(" - ", 1)
        return category.strip(), sub.strip()
    return text.strip(), None


def _fixture_units_before(case: dict, tx: dict[str, object]) -> Decimal:
    """Units the account's own earlier rows explain, for a statement OPENING_BALANCE row."""
    own = ZERO
    when = str(tx["date"])
    for other in case["inputs"].get("transactions", []):
        if other is tx:
            continue
        if (
            other.get("account") != tx.get("account")
            or other.get("instrument") != tx.get("instrument")
        ):
            continue
        if str(other.get("date")) >= when:
            continue
        qty = Decimal(str(other.get("units") or "0"))
        kind = str(other.get("type"))
        if kind in ("BUY", "SIP", "OPENING_BALANCE", "SGB_ISSUE", "TRANSFER_IN", "SWITCH_IN"):
            own += qty
        elif kind in (
            "SELL",
            "REDEMPTION",
            "SWITCH_OUT",
            "TRANSFER_OUT",
            "SGB_MATURITY",
            "SGB_PREMATURE",
        ):
            own -= qty
    return max(ZERO, own)


def _price_for(qty: Decimal, amount: Decimal) -> Decimal:
    if qty <= ZERO or amount <= ZERO:
        return ZERO
    value = amount / qty
    if value == value.to_integral_value():
        return value
    return value.quantize(Decimal("0.00000001"))


def _create_instrument(conn: sqlite3.Connection, inst: dict) -> int:
    facts = inst.get("facts") or {}
    app_kind = APP_KIND.get(str(inst["kind"]).lower(), str(inst["kind"]).lower())
    category, sub_category = _split_amfi_category(facts.get("amfi_category"))
    metadata: dict[str, object] = {}
    if app_kind == "sgb":
        if facts.get("sgb_issue_date"):
            metadata["issue_date"] = str(facts["sgb_issue_date"])
        if facts.get("sgb_maturity_date"):
            metadata["maturity_date"] = str(facts["sgb_maturity_date"])
        if facts.get("sgb_series"):
            metadata["series_name"] = str(facts["sgb_series"])
    with write_tx(conn):
        inst_id = int(
            conn.execute(
                """
                INSERT INTO instruments (
                    kind, isin, ticker, exchange, name, category, sub_category, metadata, currency
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'INR')
                """,
                (
                    app_kind,
                    inst.get("isin"),
                    None,
                    "NSE" if app_kind in ("equity", "etf", "sgb") else None,
                    inst["name"],
                    category,
                    sub_category,
                    json.dumps(metadata, sort_keys=True),
                ),
            ).lastrowid
        )
    if facts.get("fund_class"):
        basis = str(facts["fund_class"])
        set_user_override(conn, inst_id, basis, basis)
    if facts.get("fmv_31_jan_2018") is not None:
        set_user_fmv_2018(conn, inst_id, Decimal(str(facts["fmv_31_jan_2018"])))
    return inst_id


def _create_account(
    conn: sqlite3.Connection, acct: dict, people_by_pan: dict[str, str]
) -> int:
    del people_by_pan
    pan = str(acct["pan"]).upper()
    kind = str(acct.get("kind", "demat"))
    number = str(acct.get("number", ""))
    institution = str(acct.get("institution", ""))
    if kind in ("demat", "broker"):
        inst_kind = "equity"
    elif kind == "mf_folio":
        inst_kind = "mutual_fund"
    elif kind == "epf":
        inst_kind = "epf"
    elif kind == "ppf":
        inst_kind = "ppf"
    elif kind == "other":
        # The app has no "other" account kind. A gold bond held outside demat is entered through
        # the manual SGB account path; the tax rule decides listed/not listed from the event type
        # (SGB_ISSUE/REDEMPTION), not from the account kind.
        inst_kind = "sgb"
    else:
        inst_kind = "custom"
    with write_tx(conn):
        _resolved, row = resolve_manual_account(
            conn,
            pan=pan,
            inst_kind=inst_kind,
            institution=institution,
            external_id=number,
            now=NOW,
        )
    assert row is not None
    return int(row["id"])


def _add_transaction(
    conn: sqlite3.Connection,
    case: dict,
    tx: dict,
    *,
    accounts: dict[str, int],
    instruments: dict[str | None, int],
    fixture_instruments: dict[str | None, dict],
) -> int:
    app_type = APP_EVENT[str(tx["type"])]
    trade_d = parse_event_date(str(tx["date"]))
    units = parse_event_decimal("units", str(tx.get("units", "0")))
    amount = parse_event_decimal("amount", str(tx.get("amount", "0")))
    charges = parse_event_decimal("charges", str(tx.get("charges", "0")))
    stt = parse_event_decimal("stt", str(tx.get("stt", "0")))
    facts = tx.get("facts") or {}
    account_id = accounts[str(tx["account"])]
    inst_key = tx.get("instrument")
    instrument_id = instruments[inst_key]

    detail: dict[str, object] = {}
    if stt > ZERO:
        detail["stt"] = format(stt, "f")

    if app_type == "OPENING_LOT":
        own = _fixture_units_before(case, tx)
        qty = own + units
        if facts.get("statement_amount") is not None:
            amount = parse_event_decimal("amount", str(facts["statement_amount"]))
        else:
            amount = ZERO
        price = ZERO
        detail["opening_balance_only"] = True
        if "cost_known" in facts:
            detail["cost_known"] = bool(facts["cost_known"])
        if "acquired_known" in facts:
            detail["acquired_known"] = bool(facts["acquired_known"])
        if facts.get("acquired_on"):
            detail["original_acq_date"] = str(facts["acquired_on"])
        # Pass the statement balance Q; load_ledger works out what the account's own rows explain.
        units = qty
    else:
        qty = units
        price = _price_for(qty, amount)
        inst_kind = APP_KIND.get(
            str((fixture_instruments.get(inst_key) or {}).get("kind", "equity")).lower(),
            "equity",
        )
        if app_type == "CONTRIBUTION":
            detail.update(
                validate_epf_amounts(
                    event_type=app_type,
                    instrument_kind=inst_kind,
                    total=amount,
                    employee_amount=(
                        str(facts["employee"]) if facts.get("employee") is not None else None
                    ),
                    employer_amount=(
                        str(facts["employer"]) if facts.get("employer") is not None else None
                    ),
                )
            )
    validate_event_values(app_type, qty, price, amount)
    with write_tx(conn):
        return int(
            insert_manual_event(
                conn,
                account_id=account_id,
                instrument_id=instrument_id,
                event_type=app_type,
                trade_date=trade_d,
                quantity=qty,
                price=price,
                amount=amount,
                fees=charges,
                now=NOW,
                detail=detail,
                dedup_extra=str(tx["id"]),
            )
        )


def _add_action(
    conn: sqlite3.Connection,
    ca: dict,
    instruments: dict[str | None, int],
    support_notes: list[str],
) -> int | None:
    kind = str(ca["kind"]).upper()
    if kind not in corp_actions.SUPPORTED_KINDS:
        support_notes.append(f"corporate action kind {kind} is not supported by this revision")
        return None
    ratio = str(ca["ratio"])
    num_s, den_s = ratio.split(":", 1)
    instrument_id = instruments[str(ca["instrument"])]
    kwargs: dict[str, object] = {
        "instrument_id": instrument_id,
        "action_kind": kind,
        "ex_date": ca["ex_date"],
        "record_date": ca.get("record_date"),
        "allotment_date": ca.get("allotment_date"),
        "ratio_num": num_s.strip(),
        "ratio_den": den_s.strip(),
    }
    sig = inspect.signature(corp_actions.parse_draft).parameters
    if kind in ("MERGER", "DEMERGER"):
        target = ca.get("resulting_instrument")
        target_id = instruments[str(target)] if target is not None else None
        share = ca.get("cost_share_percent")
        if "new_instrument_id" in sig:
            if target_id is not None:
                kwargs["new_instrument_id"] = target_id
            if kind == "DEMERGER" and share is not None:
                kwargs["new_cost_pct"] = str(share)
        elif kind == "MERGER":
            support_notes.append("MERGER actions are not supported by this revision")
            return None
        elif kind == "DEMERGER" and share is not None:
            kwargs["retained_cost_pct"] = str(HUNDRED - Decimal(str(share)))
    draft = corp_actions.parse_draft(**kwargs)
    return int(corp_actions.create_action(conn, draft))


def load_case(
    case: dict,
    tmp_path: Path,
    *,
    as_of: date = AS_OF,
    fixed_pan_ids: bool = False,
    prices: Mapping[str, Sequence[tuple[str, str, str | None]]] | None = None,
) -> LoadedCase:
    """Load one fixture dict into a fresh database and return the replayed ledger."""
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    support_notes: list[str] = []

    people = case["inputs"].get("people", [])
    with write_tx(conn):
        for idx, person in enumerate(people):
            pan = str(person["pan"]).upper()
            conn.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
                (pan, str(person.get("name", "Person")), 1 if idx == 0 else 0, NOW),
            )
        if fixed_pan_ids:
            rows = conn.execute("SELECT pan FROM pans ORDER BY pan").fetchall()
            for idx, row in enumerate(rows, 1):
                conn.execute(
                    "UPDATE pans SET pan_id = ? WHERE pan = ?",
                    (f"p{idx:012d}", row["pan"]),
                )
    people_by_pan = {str(p["pan"]).upper(): str(p["name"]) for p in people}

    accounts: dict[str, int] = {}
    for acct in case["inputs"].get("accounts", []):
        accounts[str(acct["id"])] = _create_account(conn, acct, people_by_pan)

    fixture_instruments: dict[str | None, dict] = {}
    instruments: dict[str | None, int] = {}
    for inst in case["inputs"].get("instruments", []):
        fixture_instruments[str(inst["id"])] = inst
        instruments[str(inst["id"])] = _create_instrument(conn, inst)
    if any(tx.get("instrument") is None for tx in case["inputs"].get("transactions", [])):
        synthetic = _create_instrument(
            conn,
            {
                "id": "__epf__",
                "kind": "epf",
                "name": "Provident fund",
                "isin": None,
                "facts": {},
            },
        )
        epf_spec = {"id": "__epf__", "kind": "epf", "name": "Provident fund"}
        fixture_instruments["__epf__"] = epf_spec
        fixture_instruments[None] = epf_spec
        instruments[None] = synthetic

    tx_to_event: dict[str, int] = {}
    event_to_tx: dict[int, str] = {}
    for tx in case["inputs"].get("transactions", []):
        ev_id = _add_transaction(
            conn,
            case,
            tx,
            accounts=accounts,
            instruments=instruments,
            fixture_instruments=fixture_instruments,
        )
        tx_to_event[str(tx["id"])] = ev_id
        event_to_tx[ev_id] = str(tx["id"])

    ca_to_action: dict[str, int] = {}
    action_to_ca: dict[int, str] = {}
    for ca in case["inputs"].get("corporate_actions", []):
        action_id = _add_action(conn, ca, instruments, support_notes)
        if action_id is not None:
            ca_to_action[str(ca["id"])] = action_id
            action_to_ca[action_id] = str(ca["id"])

    # Insert deterministic prices declared either in the fixture or passed explicitly.
    price_rows: list[tuple[int, str, str, str, str | None]] = []
    for entry in case["inputs"].get("prices", []):
        inst_id = instruments[str(entry["instrument"])]
        price_rows.append(
            (
                inst_id,
                str(entry["as_of"]),
                str(entry.get("source", "manual")),
                str(entry["price"]),
                str(entry["prev_close"]) if entry.get("prev_close") is not None else None,
            )
        )
    if prices:
        for inst_key, series in prices.items():
            if inst_key not in instruments:
                raise KeyError(
                    f"Unknown instrument key {inst_key!r} in prices "
                    f"(known: {sorted(k for k in instruments if k is not None)})"
                )
            inst_id = instruments[inst_key]
            for price_date, price_val, prev_close in series:
                price_rows.append((inst_id, price_date, "manual", price_val, prev_close))
    if price_rows:
        with write_tx(conn):
            conn.executemany(
                """
                INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, prev_close)
                VALUES (?, ?, ?, ?, ?)
                """,
                price_rows,
            )

    ledger = load_ledger(conn, as_of=as_of)
    rep = replay_lots(ledger)
    return LoadedCase(
        cfg=cfg,
        conn=conn,
        event_to_tx=event_to_tx,
        action_to_ca=action_to_ca,
        tx_to_event=tx_to_event,
        ca_to_action=ca_to_action,
        ledger=ledger,
        replay=rep,
        support_notes=support_notes,
        instruments=instruments,
    )
