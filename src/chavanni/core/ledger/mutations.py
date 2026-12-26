"""Append-only ledger event edit/delete mutations and ignored-instrument management."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException, InvalidOperation, localcontext
from typing import Any

from chavanni.core.account_labels import account_label as format_account_label
from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.cash import FIXED_DEPOSIT_KIND, validate_fixed_deposit_event
from chavanni.core.ledger.engine import ACQUISITION_EVENTS as ACQUISITION_EVENT_TYPES
from chavanni.core.ledger.engine import DISPOSAL_EVENTS as DISPOSAL_EVENT_TYPES
from chavanni.core.ledger.engine import (
    EPF_EMPLOYEE_KEY,
    EPF_EMPLOYER_KEY,
    EPF_TAXABLE_CORPUS_KEY,
    EPF_TAXABLE_START,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.isin_history import instrument_group_ids
from chavanni.core.ledger.models import (
    ZERO,
    Ledger,
    effective_instrument_kind,
    normalize_currency,
)
from chavanni.core.ledger.quality import (
    ACQUIRED_KNOWN_KEY,
    ACQUIRED_ON_KEY,
    COST_KNOWN_KEY,
    CUSTOM_VALUE_ORDER_KEY,
    ENTERED_FOR_UNITS_KEY,
    KNOWN,
    USER_ENTERED_COST_KEY,
    AcquisitionFacts,
    acquisition_facts,
    is_bonus_credit,
    is_opening_balance,
)
from chavanni.core.ledger.settlement import is_market_sale
from chavanni.core.ledger.user_actions import (
    added_origin,
    record_added_row,
    record_row_action,
    record_user_action,
)

IGNORED_INSTRUMENTS_KEY = "ignored_instruments"
ALLOWED_EDIT_EVENT_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SELL",
        "SWITCH_IN",
        "SWITCH_IN_MERGER",
        "SWITCH_OUT",
        "REDEMPTION",
        "DIVIDEND",
        "DIVIDEND_REINVEST",
        "INTEREST",
        "CONTRIBUTION",
        "WITHDRAWAL",
        "TRANSFER_IN",
        "TRANSFER_OUT",
        "SGB_ISSUE",
        "RSU_VEST",
        "SEGREGATION",
        "VALUATION",
    }
)
ALLOWED_EDIT_EVENT_TYPES_BY_KIND: dict[str, frozenset[str]] = {
    "equity": frozenset(
        {"BUY", "SELL", "OPENING_LOT", "DIVIDEND", "TRANSFER_IN", "TRANSFER_OUT", "RSU_VEST"}
    ),
    "etf": frozenset(
        {"BUY", "SELL", "OPENING_LOT", "DIVIDEND", "TRANSFER_IN", "TRANSFER_OUT"}
    ),
    "mutual_fund": frozenset(
        {
            "BUY",
            "SELL",
            "OPENING_LOT",
            "DIVIDEND",
            "TRANSFER_IN",
            "TRANSFER_OUT",
            "SWITCH_IN",
            "SWITCH_IN_MERGER",
            "SWITCH_OUT",
            "REDEMPTION",
            "DIVIDEND_REINVEST",
            "SEGREGATION",
        }
    ),
    "sgb": frozenset(
        {
            "SGB_ISSUE",
            "BUY",
            "SELL",
            "OPENING_LOT",
            "INTEREST",
            "TRANSFER_IN",
            "TRANSFER_OUT",
            "REDEMPTION",
        }
    ),
    "epf": frozenset(
        {"CONTRIBUTION", "INTEREST", "VALUATION", "OPENING_LOT", "WITHDRAWAL"}
    ),
    "ppf": frozenset(
        {"CONTRIBUTION", "INTEREST", "VALUATION", "OPENING_LOT", "WITHDRAWAL"}
    ),
    "fixed_deposit": frozenset(
        {"CONTRIBUTION", "INTEREST", "WITHDRAWAL"}
    ),
    "custom": frozenset(
        {"BUY", "SELL", "OPENING_LOT", "DIVIDEND", "VALUATION", "TRANSFER_IN", "TRANSFER_OUT"}
    ),
    "nps": frozenset({"BUY"}),
}


def _append_user_reversal(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    now: str,
    reason: str,
    user_deleted: bool = False,
    user_edited: bool = False,
) -> int:
    """Append a REVERSAL event inside an active write transaction."""
    ev_id = int(row["id"])
    dkey = hashlib.sha256(f"REVERSAL|{ev_id}".encode()).hexdigest()[:32]
    detail: dict[str, object] = {
        "reversed_event_id": ev_id,
        "reason": reason,
    }
    if user_deleted:
        detail["user_deleted"] = True
    if user_edited:
        detail["user_edited"] = True

    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, related_event_id,
            source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at
        ) VALUES ('REVERSAL', ?, ?, ?, ?, ?, ?, ?, '0', ?, ?, 'reversal', ?, ?, 0, ?, ?)
        """,
        (
            row["account_id"],
            row["instrument_id"],
            row["trade_date"],
            row["settle_date"],
            row["quantity"],
            row["price"],
            row["amount"],
            row["currency"],
            ev_id,
            row["import_file_id"],
            dkey,
            json.dumps(detail),
            now,
        ),
    )
    return int(cur.lastrowid)


def insert_manual_event(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    instrument_id: int,
    event_type: str,
    trade_date: date,
    quantity: Decimal,
    price: Decimal,
    amount: Decimal,
    fees: Decimal,
    now: str,
    currency: str = "INR",
    detail: dict[str, object] | None = None,
    dedup_extra: str | None = None,
) -> int:
    """Append a row the user entered by hand, and save the action (inside a write transaction)."""
    from chavanni.core.ledger.models import validate_event_currency_and_detail

    inst_row = conn.execute(
        "SELECT kind, currency FROM instruments WHERE id = ?",
        (instrument_id,),
    ).fetchone()
    if inst_row is None:
        raise ValueError(f"Instrument {instrument_id} does not exist.")
    clean_currency = validate_event_currency_and_detail(
        event_currency=currency,
        instrument_currency=str(inst_row["currency"] or "INR"),
        instrument_kind=str(inst_row["kind"] or ""),
        detail=detail,
    )
    extra = f"|{dedup_extra}" if dedup_extra else ""
    dkey = hashlib.sha256(
        f"MANUAL|{account_id}|{instrument_id}|{event_type}|{trade_date.isoformat()}|{quantity}|{amount}|{now}{extra}".encode()
    ).hexdigest()[:32]
    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
            currency, source_kind, dedup_key, occurrence_index, detail, created_at, origin
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, 0, ?, ?, ?)
        """,
        (
            event_type,
            account_id,
            instrument_id,
            trade_date.isoformat(),
            _plain_decimal(quantity),
            _plain_decimal(price),
            _plain_decimal(amount),
            _plain_decimal(fees),
            clean_currency,
            dkey,
            json.dumps(detail or {}),
            now,
            added_origin(conn),
        ),
    )
    record_added_row(conn, conn.execute("SELECT * FROM ledger_events WHERE id = ?", (cur.lastrowid,)).fetchone())
    return int(cur.lastrowid)


def _event_detail_dict(row: sqlite3.Row) -> dict[str, Any]:
    try:
        parsed = json.loads(row["detail"] or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _active_nps_event_rows(
    conn: sqlite3.Connection,
) -> list[tuple[sqlite3.Row, dict[str, Any]]]:
    rows = conn.execute(
        """
        SELECT le.*, a.owner_pan, a.institution, a.external_id, a.kind AS account_kind,
               i.name AS instrument_name, i.kind AS instrument_kind
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        JOIN instruments i ON i.id = le.instrument_id
        WHERE le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
          AND (i.kind = 'nps' OR a.kind = 'nps' OR le.detail LIKE '%nps%')
        ORDER BY le.id ASC
        """
    ).fetchall()
    return [(r, _event_detail_dict(r)) for r in rows]


def _change_groups(
    events: list[tuple[sqlite3.Row, dict[str, Any]]],
) -> tuple[dict[str, list[sqlite3.Row]], dict[int, str]]:
    groups: dict[str, list[sqlite3.Row]] = {}
    row_change: dict[int, str] = {}
    for row, detail in events:
        if not detail.get("nps_scheme_change"):
            continue
        cid = str(detail.get("change_id") or "").strip()
        if not cid:
            continue
        groups.setdefault(cid, []).append(row)
        row_change[int(row["id"])] = cid
    return groups, row_change


def _expanded_change_deletion(
    conn: sqlite3.Connection,
    requested_ids: list[int],
) -> tuple[list[sqlite3.Row], list[str]]:
    events = _active_nps_event_rows(conn)
    by_id = {int(row["id"]): (row, detail) for row, detail in events}
    requested = sorted({int(i) for i in requested_ids if int(i) > 0})
    selected: dict[int, sqlite3.Row] = {
        eid: by_id[eid][0] for eid in requested if eid in by_id
    }
    if not selected:
        return [], []
    groups, row_change = _change_groups(events)
    selected_changes: set[str] = set()
    for eid in list(selected):
        cid = row_change.get(eid)
        if cid:
            selected_changes.add(cid)
    for cid in selected_changes:
        for row in groups.get(cid, ()):
            selected[int(row["id"])] = row
    return [selected[i] for i in sorted(selected)], sorted(selected_changes)


def expanded_rsu_cover_sales_for_event(
    conn: sqlite3.Connection,
    event_id: int,
    *,
    exclude_event_ids: set[int] | None = None,
) -> tuple[str | None, list[sqlite3.Row]]:
    """If `event_id` is an active RSU_VEST with a vest key and no surviving sibling vest for the
    same owner (outside `exclude_event_ids`), return `(vest_key, linked cover SELLs)`."""
    from chavanni.core.rsu import active_linked_cover_sales, active_vests_for_key, rsu_vest_key

    row = conn.execute(
        """
        SELECT le.*, a.owner_pan
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.id = ?
          AND le.event_type = 'RSU_VEST'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """,
        (int(event_id),),
    ).fetchone()
    if row is None:
        return None, []
    vkey = rsu_vest_key(_event_detail_dict(row))
    if not vkey:
        return None, []
    # If another active vest tranche for the same owner & group still carries this key, keep covers.
    excluded = {int(event_id)} | set(exclude_event_ids or ())
    other_vests = active_vests_for_key(
        conn,
        instrument_id=int(row["instrument_id"]),
        vest_key=vkey,
        account_id=int(row["account_id"]),
        exclude_event_ids=excluded,
    )
    if other_vests:
        return vkey, []
    covers = active_linked_cover_sales(
        conn,
        instrument_id=int(row["instrument_id"]),
        vest_key=vkey,
        account_id=int(row["account_id"]),
    )
    return vkey, covers


def _expanded_rsu_vest_deletions(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
) -> tuple[list[sqlite3.Row], list[str]]:
    """Expand any RSU_VEST in `rows` to also include active cover SELL rows linked to its key
    for the same owner, unless another active vest tranche with that key survives."""
    from chavanni.core.rsu import active_linked_cover_sales, active_vests_for_key, rsu_vest_key

    selected: dict[int, sqlite3.Row] = {int(r["id"]): r for r in rows}
    deleting_ids = set(selected.keys())
    vest_keys: set[str] = set()
    for r in rows:
        if str(r["event_type"]) != "RSU_VEST":
            continue
        vkey = rsu_vest_key(_event_detail_dict(r))
        if not vkey:
            continue
        surviving = active_vests_for_key(
            conn,
            instrument_id=int(r["instrument_id"]),
            vest_key=vkey,
            account_id=int(r["account_id"]),
            exclude_event_ids=deleting_ids,
        )
        if surviving:
            continue
        covers = active_linked_cover_sales(
            conn,
            instrument_id=int(r["instrument_id"]),
            vest_key=vkey,
            account_id=int(r["account_id"]),
        )
        if covers:
            vest_keys.add(vkey)
            for c in covers:
                selected[int(c["id"])] = c
    return [selected[i] for i in sorted(selected)], sorted(vest_keys)


def delete_events_detailed(
    conn: sqlite3.Connection,
    event_ids: list[int],
    *,
    reason: str = "Deleted by user",
    confirm_shortfall: bool = False,
    record: bool = True,
    action_metadata: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Delete events, expanding any NPS scheme-change leg or RSU vest with linked cover sales.

    Returns (per-deleted-row records, scheme-change ids deleted). Each record carries
    `orig_id`, `rev_id`, `action_seq`, `instrument_id`, `origin`, `import_file_id`, `nps_change_id`,
    and `rsu_vest_key`.
    """
    clean_ids = sorted({int(eid) for eid in event_ids if int(eid) > 0})
    if not clean_ids:
        return [], []
    now = datetime.now(UTC).isoformat()
    deleted_records: list[dict[str, Any]] = []
    with write_tx(conn):
        placeholders = ",".join("?" for _ in clean_ids)
        expanded_rows, change_ids = _expanded_change_deletion(conn, clean_ids)
        requested_rows = conn.execute(
            f"""
            SELECT le.* FROM ledger_events le
            WHERE le.id IN ({placeholders})
              AND le.event_type != 'REVERSAL'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            ORDER BY le.id ASC
            """,
            tuple(clean_ids),
        ).fetchall()
        if expanded_rows:
            selected_ids = {int(r["id"]) for r in expanded_rows}
            rows = list(expanded_rows)
            for r in requested_rows:
                if int(r["id"]) not in selected_ids:
                    rows.append(r)
                    selected_ids.add(int(r["id"]))
            rows.sort(key=lambda r: int(r["id"]))
        else:
            rows = requested_rows
            if not rows:
                return [], []
        rows, _expanded_rsu_keys = _expanded_rsu_vest_deletions(conn, rows)
        instrument_ids = sorted({int(r["instrument_id"]) for r in rows})
        before = None if confirm_shortfall else unmatched_units_by_key(conn, instrument_ids)
        from chavanni.core.rsu import rsu_linked_vest_key, rsu_vest_key

        for r in rows:
            rev_id = _append_user_reversal(conn, r, now=now, reason=reason, user_deleted=True)
            action_seq: int | None = None
            if record:
                action_seq = record_row_action(
                    conn, "delete", r, meta=action_metadata, reason=reason
                )
            det = _event_detail_dict(r)
            cid = (
                str(det.get("change_id")).strip()
                if det.get("nps_scheme_change") and det.get("change_id")
                else None
            )
            deleted_records.append(
                {
                    "orig_id": int(r["id"]),
                    "rev_id": rev_id,
                    "action_seq": action_seq,
                    "instrument_id": int(r["instrument_id"]),
                    "origin": r["origin"],
                    "import_file_id": (
                        int(r["import_file_id"]) if r["import_file_id"] is not None else None
                    ),
                    "nps_change_id": cid,
                    "rsu_vest_key": rsu_vest_key(det) or rsu_linked_vest_key(det),
                }
            )
        if before is not None:
            check_new_shortfalls(
                conn, instrument_ids, before, verb="Deleting this", confirm_word="delete"
            )
    return deleted_records, change_ids


def delete_events_info(
    conn: sqlite3.Connection,
    event_ids: list[int],
    *,
    reason: str = "Deleted by user",
    confirm_shortfall: bool = False,
    record: bool = True,
    action_metadata: Mapping[str, Any] | None = None,
) -> tuple[int, list[str]]:
    """Delete events, expanding any NPS scheme-change leg to the whole change.

    Returns (reversed count, scheme-change ids deleted). Other rows (including contributions or
    charges earlier than a scheme change) delete like any mutual fund row with the normal
    shortfall check and confirmation.
    """
    deleted_records, change_ids = delete_events_detailed(
        conn,
        event_ids,
        reason=reason,
        confirm_shortfall=confirm_shortfall,
        record=record,
        action_metadata=action_metadata,
    )
    return len(deleted_records), change_ids


def delete_events(
    conn: sqlite3.Connection,
    event_ids: list[int],
    *,
    reason: str = "Deleted by user",
    confirm_shortfall: bool = False,
    record: bool = True,
) -> int:
    """Append REVERSAL events for the specified active event IDs (idempotent)."""
    return delete_events_info(
        conn,
        event_ids,
        reason=reason,
        confirm_shortfall=confirm_shortfall,
        record=record,
    )[0]




# Acquisitions whose purchase date can differ from the trade date the statement recorded.
ACQUIRED_ON_EVENT_TYPES = frozenset({"OPENING_LOT", "TRANSFER_IN", "SWITCH_IN_MERGER", "SEGREGATION"})
# Acquisitions dated by their own trade date (a BUY, switch-in, reinvestment, etc.): no separate
# purchase date is carried, so switching to one clears any unknown purchase date.
TRADE_DATE_ACQUISITION_EVENT_TYPES = ACQUISITION_EVENT_TYPES - ACQUIRED_ON_EVENT_TYPES
_BUY_SELL_EVENT_TYPES = frozenset({"BUY", "SELL"})
# Unit-based events need a positive quantity; amount-only events (dividends, contributions,
# interest, valuations, withdrawals) do not.
QUANTITY_REQUIRED_EVENT_TYPES = ACQUISITION_EVENT_TYPES | DISPOSAL_EVENT_TYPES
# Unit-based events whose amount is the cash value: a positive price with a zero amount is a
# missing/refused number, not an unknown cost or a zero cash flow (issue #15).
PRICED_CASH_VALUE_EVENT_TYPES = frozenset(
    {"REDEMPTION", "SWITCH_IN", "SWITCH_OUT", "DIVIDEND_REINVEST", "SGB_ISSUE", "RSU_VEST"}
)
MAX_INTEGER_DIGITS = 15
MAX_DECIMAL_PLACES = 8
_PRICE_QUANTUM = Decimal("0.00000001")
_MIN_TOLERANCE = Decimal("0.01")
# Rounding allowance for prices typed to 4 decimals and quantities to 3 decimals, whatever
# precision the client sent: |q x p - a| <= q x 0.00005 + p x 0.0005 + 0.01.
_PRICE_ROUNDING_ALLOWANCE = Decimal("0.00005")
_UNIT_ROUNDING_ALLOWANCE = Decimal("0.0005")
# Unit-based events other than BUY/SELL may carry stamp duty, exit load or statement rounding in
# the amount, so their quantity x price check allows a looser 2% of the larger side (issue #15).
_OTHER_EVENT_PERCENT_TOLERANCE = Decimal("0.02")

_PLAIN_DECIMAL_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$", re.ASCII)
# Exponent forms, including PEP 515 underscores anywhere in the mantissa or exponent.
_EXPONENT_INPUT_RE = re.compile(r"^[+-]?[0-9_.]+[eE][+-]?[0-9_]+$", re.ASCII)
_NON_FINITE_RE = re.compile(r"^[+-]?(?:s?nan[0-9]*|inf(?:inity)?)$", re.IGNORECASE | re.ASCII)
_STRICT_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
MIN_EVENT_DATE = date(1900, 1, 1)


def _plain_decimal(value: Decimal) -> str:
    """Plain decimal text, never exponent notation such as 1E+5."""
    if value == ZERO:
        value = ZERO
    return format(value, "f")


def _optional_amount_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def validate_epf_amounts(
    *,
    event_type: str,
    instrument_kind: str,
    total: Decimal,
    employee_amount: str | None,
    employer_amount: str | None,
) -> dict[str, str]:
    """Validate optional employee/employer amounts for one EPF contribution.

    Both amounts are optional. When both are present they must add up to the contribution total.
    When one is present it cannot exceed the total, and the other is its remainder for the split
    (not recorded, so the fund year does not get the ₹5,00,000 no-employer threshold). When the
    employee amount is missing the engine treats the whole contribution as the person's own
    (conservative) and the data-quality model marks the interest split estimated.
    """
    emp_text = _optional_amount_text(employee_amount)
    emplr_text = _optional_amount_text(employer_amount)
    is_epf_contribution = (
        str(instrument_kind or "").strip().lower() == "epf"
        and str(event_type or "").strip().upper() == "CONTRIBUTION"
    )
    if not is_epf_contribution:
        if emp_text is not None or emplr_text is not None:
            raise ValueError("Employee and employer amounts apply only to EPF CONTRIBUTION events.")
        return {}
    emp = parse_event_decimal("employee amount", emp_text) if emp_text is not None else None
    emplr = parse_event_decimal("employer amount", emplr_text) if emplr_text is not None else None
    if emp is not None and emplr is not None:
        if emp + emplr != total:
            raise ValueError(
                f"The employee amount ({_plain_decimal(emp)}) and employer amount "
                f"({_plain_decimal(emplr)}) must add up to the total amount "
                f"({_plain_decimal(total)})."
            )
    elif emp is not None and emp > total:
        raise ValueError(
            f"The employee amount ({_plain_decimal(emp)}) can't be more than the total amount "
            f"({_plain_decimal(total)})."
        )
    elif emplr is not None and emplr > total:
        raise ValueError(
            f"The employer amount ({_plain_decimal(emplr)}) can't be more than the total amount "
            f"({_plain_decimal(total)})."
        )
    out: dict[str, str] = {}
    if emp is not None:
        out[EPF_EMPLOYEE_KEY] = _plain_decimal(emp)
    if emplr is not None:
        out[EPF_EMPLOYER_KEY] = _plain_decimal(emplr)
    return out


def validate_epf_opening_balance(
    *,
    event_type: str,
    instrument_kind: str,
    total: Decimal,
    trade_date: date | None,
    taxable_corpus: str | None,
) -> dict[str, str]:
    """Validate the optional taxable part of an EPF opening balance (issue #22 fix round).

    Leaving it blank keeps the composition unknown for a balance dated on/after 1 April 2021.
    A balance dated before 1 April 2021 is all in the non-taxable account and needs no field.
    """
    text = _optional_amount_text(taxable_corpus)
    is_epf_opening = (
        str(instrument_kind or "").strip().lower() == "epf"
        and str(event_type or "").strip().upper() == "OPENING_LOT"
    )
    if not is_epf_opening:
        if text is not None:
            raise ValueError("The taxable part applies only to an EPF opening balance.")
        return {}
    if text is None:
        return {}
    value = parse_event_decimal("taxable part", text)
    if value < ZERO:
        raise ValueError("The taxable part can't be negative.")
    if trade_date is not None and trade_date < EPF_TAXABLE_START and value != ZERO:
        raise ValueError(
            "An EPF opening balance before 1 April 2021 is all in the non-taxable account."
        )
    if value > total:
        raise ValueError(
            f"The taxable part ({_plain_decimal(value)}) can't be more than the opening balance "
            f"({_plain_decimal(total)})."
        )
    return {EPF_TAXABLE_CORPUS_KEY: _plain_decimal(value)}


def format_event_decimal(value: Decimal, min_places: int) -> str:
    """Event DTO text: at least ``min_places`` decimals, exact stored precision beyond that.

    Sending back the value the API returned is therefore numerically equal to the stored value
    (a no-op edit), including derived 8-decimal prices.
    """
    from chavanni.core.number_format import format_decimal_min_places

    return format_decimal_min_places(value, min_places)


def _buy_sell_tolerance(qty_d: Decimal, px_d: Decimal) -> Decimal:
    """Fixed rounding tolerance for BUY/SELL quantity x price = amount.

    Allows prices rounded to 4 decimals and units rounded to 3 decimals, whatever precision was
    typed: |q x p - a| <= q x 0.00005 + p x 0.0005 + 0.01.
    """
    with localcontext() as ctx:
        ctx.prec = 100
        return (
            qty_d * _PRICE_ROUNDING_ALLOWANCE
            + px_d * _UNIT_ROUNDING_ALLOWANCE
            + _MIN_TOLERANCE
        )


def parse_event_decimal(
    fld_name: str, value: object, *, stored: Decimal | None = None
) -> Decimal:
    """Parse a user-entered quantity, price, amount or fee as a bounded plain ASCII decimal.

    A value numerically equal to the stored one is a no-op even if it has more than 8 decimals
    (for example a CAS opening balance's long division price sent back unchanged).
    """
    text = str(value).strip()
    if not text:
        raise ValueError(f"The {fld_name} must be a number, e.g. 120000.50.")
    if "," in text:
        raise ValueError(f"Write the {fld_name} without commas, e.g. 120000.50.")
    if _NON_FINITE_RE.match(text):
        raise ValueError(f"The {fld_name} must be a finite number.")
    if any(ch.isspace() for ch in text):
        raise ValueError(f"Write the {fld_name} without spaces, e.g. 120000.50.")
    if _EXPONENT_INPUT_RE.match(text):
        raise ValueError(
            f"Write the {fld_name} in plain decimal notation, e.g. 120000.50, not an exponent."
        )
    if "_" in text:
        raise ValueError(f"Write the {fld_name} without underscores, e.g. 120000.50.")
    if not text.isascii():
        raise ValueError(f"Write the {fld_name} using ASCII digits 0-9, e.g. 120000.50.")
    if not _PLAIN_DECIMAL_RE.match(text):
        raise ValueError(f"The {fld_name} must be a number, e.g. 120000.50.")
    unsigned = text.lstrip("+-")
    int_part, _dot, frac_part = unsigned.partition(".")
    if len(int_part) > MAX_INTEGER_DIGITS:
        raise ValueError(
            f"The {fld_name} can have at most {MAX_INTEGER_DIGITS} digits before the decimal point."
        )
    try:
        val_d = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"The {fld_name} must be a number, e.g. 120000.50.") from exc
    if not val_d.is_finite():
        raise ValueError(f"The {fld_name} must be a finite number.")
    if val_d < ZERO:
        raise ValueError(f"The {fld_name} can't be negative.")
    if stored is not None and val_d == stored:
        # Numerically equal to the stored value: compare before the decimal-place bound so a
        # stored value with > 8 decimals (such as a long CAS division price) round-trips as a no-op.
        return stored
    if len(frac_part) > MAX_DECIMAL_PLACES:
        raise ValueError(
            f"The {fld_name} can have at most {MAX_DECIMAL_PLACES} decimal places."
        )
    if val_d == ZERO:
        val_d = ZERO
    return val_d


def parse_event_date(value: object, *, field_name: str = "trade_date") -> date:
    """Parse a strict YYYY-MM-DD trade date and refuse dates after today in IST."""
    trade_d = _parse_strict_date(value, field_name)
    if trade_d > today_ist():
        raise ValueError("The trade date can't be after today.")
    return trade_d


MANUAL_PRICE_KINDS = frozenset({"equity", "etf", "mutual_fund", "sgb"})
_MIN_PRICE_DATE = date(1900, 1, 1)


def set_manual_price(
    conn: sqlite3.Connection,
    instrument_id: int,
    as_of: object,
    price: object,
) -> dict[str, str | int]:
    """Save a hand-entered closing price for a market-priced instrument in its own currency."""
    row = conn.execute(
        "SELECT id, kind, name, currency FROM instruments WHERE id = ?",
        (int(instrument_id),),
    ).fetchone()
    if row is None:
        raise KeyError(f"Instrument #{instrument_id} not found.")
    kind = str(row["kind"] or "").strip().lower()
    if kind not in MANUAL_PRICE_KINDS:
        raise ValueError(
            "Manual closing prices apply to shares, ETFs, mutual funds, and SGBs "
            "(use valuations for custom assets and NPS NAVs for NPS schemes)."
        )
    price_date = _parse_strict_date(as_of, "as_of")
    if price_date < _MIN_PRICE_DATE:
        raise ValueError("The price date must be 1900-01-01 or later.")
    if price_date > today_ist():
        raise ValueError("The price date can't be after today.")
    px_d = parse_event_decimal("price", price)
    if px_d <= ZERO:
        raise ValueError("The price must be greater than zero.")
    currency = normalize_currency(row["currency"])
    px_str = _plain_decimal(px_d)
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency)
            VALUES (?, ?, 'manual', ?, NULL, ?)
            ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET
                price = excluded.price,
                prev_close = NULL,
                currency = excluded.currency
            """,
            (int(row["id"]), price_date.isoformat(), px_str, currency),
        )
    return {
        "instrument_id": int(row["id"]),
        "as_of": price_date.isoformat(),
        "price": px_str,
        "currency": currency,
        "source": "manual",
    }


def delete_manual_price(
    conn: sqlite3.Connection,
    instrument_id: int,
    as_of: object,
) -> bool:
    """Remove a hand-entered price row for an instrument on `as_of`."""
    row = conn.execute(
        "SELECT id FROM instruments WHERE id = ?",
        (int(instrument_id),),
    ).fetchone()
    if row is None:
        raise KeyError(f"Instrument #{instrument_id} not found.")
    price_date = _parse_strict_date(as_of, "as_of")
    with write_tx(conn):
        cur = conn.execute(
            "DELETE FROM prices WHERE instrument_id = ? AND as_of = ? AND source = 'manual'",
            (int(row["id"]), price_date.isoformat()),
        )
    return cur.rowcount > 0


def validate_foreign_dividend_fields(
    *,
    event_type: str,
    gross_amount: Decimal,
    foreign_tax_withheld: object = None,
    dividend_tax_date: object = None,
    dividend_tax_country: object = None,
    allow_future_date: bool = False,
) -> dict[str, str]:
    """Validate optional foreign-dividend withholding metadata.

    Allowed only on `DIVIDEND` rows (not `DIVIDEND_REINVEST`, whose amount is lot cost and not a
    cash flow in returns). Returns a dict of normalized string values for non-empty fields.
    """
    raw_withheld = "" if foreign_tax_withheld is None else str(foreign_tax_withheld).strip()
    raw_tax_date = "" if dividend_tax_date is None else str(dividend_tax_date).strip()
    raw_country = "" if dividend_tax_country is None else str(dividend_tax_country).strip()
    if not (raw_withheld or raw_tax_date or raw_country):
        return {}
    ev_type = str(event_type or "").strip().upper()
    if ev_type != "DIVIDEND":
        raise ValueError(
            "Foreign dividend tax fields (foreign_tax_withheld, dividend_tax_date, "
            "dividend_tax_country) apply only to DIVIDEND events."
        )
    out: dict[str, str] = {}
    if raw_withheld:
        withheld = parse_event_decimal("foreign_tax_withheld", raw_withheld)
        if withheld < ZERO:
            raise ValueError("Foreign tax withheld cannot be negative.")
        if withheld > gross_amount:
            raise ValueError("Foreign tax withheld cannot exceed the gross dividend amount.")
        out["foreign_tax_withheld"] = format(withheld, "f")
    if raw_tax_date:
        parsed_date = _parse_strict_date(raw_tax_date, "dividend_tax_date")
        if not allow_future_date and parsed_date > today_ist():
            raise ValueError("The dividend tax date can't be after today.")
        out["dividend_tax_date"] = parsed_date.isoformat()
    if raw_country:
        if len(raw_country) > 64:
            raise ValueError("dividend_tax_country must be 64 characters or fewer.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_country):
            raise ValueError("dividend_tax_country cannot contain control characters.")
        out["dividend_tax_country"] = (
            raw_country.upper()
            if len(raw_country) == 2 and raw_country.isascii() and raw_country.isalpha()
            else raw_country
        )
    return out


def _require_positive_quantity(event_type: str, quantity: Decimal) -> None:
    if event_type in QUANTITY_REQUIRED_EVENT_TYPES and quantity <= ZERO:
        if event_type in _BUY_SELL_EVENT_TYPES:
            raise ValueError("The quantity must be greater than zero for a buy or sell.")
        raise ValueError(f"The quantity must be greater than zero for {event_type}.")


# Custom asset rows that must carry an explicit amount/value. A transfer may leave it blank
# (a gift with no amount is a known move without money); every priced row names its value, and
# an explicit 0 is a real value while blank is refused.
CUSTOM_AMOUNT_REQUIRED_EVENT_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SELL",
        "VALUATION",
        "DIVIDEND",
        "DIVIDEND_REINVEST",
        "INTEREST",
        "SWITCH_IN",
        "SWITCH_OUT",
        "SWITCH_IN_MERGER",
        "REDEMPTION",
        "SGB_ISSUE",
        "RSU_VEST",
        "SEGREGATION",
    }
)


def validate_custom_amount_present(
    *, event_type: str, instrument_kind: str, amount_text: object
) -> None:
    """Refuse a blank amount on a custom asset with a plain message; 0 is allowed."""
    if str(instrument_kind or "").strip().lower() != "custom":
        return
    ev_type = str(event_type or "").strip().upper()
    if ev_type not in CUSTOM_AMOUNT_REQUIRED_EVENT_TYPES:
        return
    if amount_text is None or not str(amount_text).strip():
        if ev_type == "VALUATION":
            raise ValueError(
                "Enter the stated value for this custom asset in the amount field. "
                "Enter 0 if it is worth nothing."
            )
        raise ValueError(
            "Enter the amount for this custom asset. Enter 0 if nothing was paid."
        )


def validate_custom_event(
    *,
    event_type: str,
    instrument_kind: str,
    quantity: Decimal,
    amount: Decimal = ZERO,
) -> None:
    """Custom assets are counted in units; refuse amount-only or cash-ledger rows plainly."""
    if str(instrument_kind or "").strip().lower() != "custom":
        return
    ev_type = str(event_type or "").strip().upper()
    if ev_type in ("CONTRIBUTION", "WITHDRAWAL"):
        raise ValueError(
            "Custom assets are counted in units, so CONTRIBUTION and WITHDRAWAL aren't supported. "
            "Record a BUY or OPENING_LOT to add units, a SELL to take them out, or a VALUATION "
            "to state their value."
        )
    if (ev_type in QUANTITY_REQUIRED_EVENT_TYPES or ev_type == "VALUATION") and quantity <= ZERO:
        if ev_type == "VALUATION":
            raise ValueError(
                "Enter the number of units this stated value is for. A custom asset is counted in "
                "units; for a one-off asset such as a plot, enter 1."
            )
        raise ValueError(
            "Enter the number of units for this custom asset. For a one-off asset such as a plot, "
            "enter 1."
        )


def custom_valuation_price(amount: Decimal, quantity: Decimal) -> Decimal:
    """A custom asset's stated value on its day is its price: value divided by units."""
    if quantity <= ZERO:
        raise ValueError(
            "Enter the number of units this stated value is for. A custom asset is counted in "
            "units; for a one-off asset such as a plot, enter 1."
        )
    if amount <= ZERO:
        return ZERO
    return _derive_price(amount, quantity)


def validate_event_values(
    event_type: str,
    quantity: Decimal,
    price: Decimal,
    amount: Decimal,
    *,
    price_derived: bool = False,
    amount_derived: bool = False,
    type_changed: bool = False,
    check_other_pricing: bool = True,
    check_priced_cash_value: bool = True,
) -> None:
    """Shared semantic checks for manual entry, Chavanni CSV rows and event edits (issue #15).

    Unit-based events need a positive quantity. BUY and SELL keep quantity x price = amount within
    the fixed #74 rounding tolerance, and a non-zero amount needs a positive price. Other
    unit-based events whose price and amount are both positive keep quantity x price = amount
    within 2% of the larger side plus the #74 tolerance (statement stamp duty, exit load and
    rounding are looser than broker trades). ``check_other_pricing=False`` skips only that check,
    for a PATCH that changes neither quantity, price, amount nor event type of an imported row.
    REDEMPTION, SWITCH_IN, SWITCH_OUT, DIVIDEND_REINVEST, SGB_ISSUE and RSU_VEST carry the cash
    value in the amount, so a positive price with a zero amount is refused (never a zero-cost
    event); ``check_priced_cash_value`` applies that when the relevant PATCH fields are sent.
    """
    ev_type = event_type.strip().upper()
    _require_positive_quantity(ev_type, quantity)
    if amount_derived and amount == ZERO and quantity > ZERO and price > ZERO:
        raise ValueError("The amount would round to zero. Increase the quantity or price.")
    if (
        check_priced_cash_value
        and ev_type in PRICED_CASH_VALUE_EVENT_TYPES
        and price > ZERO
        and amount == ZERO
    ):
        raise ValueError("Enter the amount, or leave the price empty.")
    if price_derived and price == ZERO and amount > ZERO:
        raise ValueError(
            "The price would round to zero. Increase the amount or decrease the quantity."
        )
    if ev_type not in _BUY_SELL_EVENT_TYPES:
        if (
            check_other_pricing
            and ev_type in QUANTITY_REQUIRED_EVENT_TYPES
            and price > ZERO
            and amount > ZERO
        ):
            try:
                with localcontext() as ctx:
                    ctx.prec = 100
                    expected_amount = quantity * price
                    tolerance = (
                        _OTHER_EVENT_PERCENT_TOLERANCE * max(expected_amount, amount)
                        + _buy_sell_tolerance(quantity, price)
                    )
                    agrees = abs(expected_amount - amount) <= tolerance
            except DecimalException as exc:
                raise ValueError(
                    "The numbers are too large to calculate. Check the quantity, price and amount."
                ) from exc
            if not agrees:
                raise ValueError(
                    "The amount doesn't match quantity × price for "
                    f"{ev_type} (more than 2% apart). Check the quantity, price and amount so "
                    "they match the statement; a small difference for stamp duty, exit load or "
                    "rounding is fine."
                )
        return
    if amount > ZERO and price == ZERO:
        raise ValueError("The price must be greater than zero when the amount is not zero.")
    try:
        with localcontext() as ctx:
            ctx.prec = 100
            expected_amount = quantity * price
            tolerance = _buy_sell_tolerance(quantity, price)
            agrees = abs(expected_amount - amount) <= tolerance
    except DecimalException as exc:
        raise ValueError(
            "The numbers are too large to calculate. Check the quantity, price and amount."
        ) from exc
    if not agrees:
        if type_changed:
            raise ValueError(f"Give the amount (or price) too when changing to {ev_type}.")
        raise ValueError(
            "The amount doesn't match quantity × price. Change the quantity, price or "
            "amount so they agree."
        )


@dataclass(frozen=True, slots=True)
class Shortfall:
    """Units that would be sold with no matching purchase on or before the sale date."""

    instrument_id: int
    instrument_name: str
    account_id: int
    account_label: str
    trade_date: date
    units: Decimal


class ShortfallRequiredError(ValueError):
    """Raised when a manual add/edit/delete would create new unmatched disposal units (HTTP 409)."""

    def __init__(
        self,
        shortfalls: list[Shortfall],
        *,
        verb: str = "Recording this",
        confirm_word: str = "record",
    ) -> None:
        self.shortfalls = tuple(shortfalls)
        if len(self.shortfalls) == 1:
            s = self.shortfalls[0]
            message = (
                f"{verb} would leave {format_event_decimal(s.units, 4)} units of "
                f"{s.instrument_name} in {s.account_label} with no matching purchase on or before "
                f"{s.trade_date.isoformat()}. Add the earlier purchase or import the missing "
                f"statement. To {confirm_word} it anyway, confirm the shortfall."
            )
        else:
            message = (
                f"{verb} would leave {len(self.shortfalls)} disposals with no matching "
                "purchase on or before their dates. Add the earlier purchases or import the "
                f"missing statements. To {confirm_word} them anyway, confirm the shortfall."
            )
        super().__init__(message)

    def detail(self) -> dict[str, object]:
        return {
            "message": str(self),
            "shortfalls": [
                {
                    "instrument_id": s.instrument_id,
                    "instrument_name": s.instrument_name,
                    "account_id": s.account_id,
                    "account_label": s.account_label,
                    "trade_date": s.trade_date.isoformat(),
                    "units_short": format_event_decimal(s.units, 4),
                }
                for s in self.shortfalls
            ],
        }


def unmatched_units_by_key(
    conn: sqlite3.Connection, instrument_ids: list[int]
) -> dict[tuple[int, int, date], Decimal]:
    """Unmatched disposal units for these instruments keyed by (account, instrument, date)."""
    ledger = load_ledger(conn, instrument_ids=instrument_ids)
    rep = replay_lots(ledger)
    out: dict[tuple[int, int, date], Decimal] = {}
    for ud in rep.unmatched_disposals:
        key = (ud.account_id, ud.instrument_id, ud.date)
        out[key] = out.get(key, ZERO) + ud.units
    return out


def check_new_shortfalls(
    conn: sqlite3.Connection,
    instrument_ids: list[int],
    before: dict[tuple[int, int, date], Decimal],
    *,
    verb: str = "Recording this",
    confirm_word: str = "record",
) -> None:
    """Raise ShortfallRequiredError if replay now has more unmatched units than `before`."""
    ledger = load_ledger(conn, instrument_ids=instrument_ids)
    rep = replay_lots(ledger)
    after: dict[tuple[int, int, date], Decimal] = {}
    for ud in rep.unmatched_disposals:
        key = (ud.account_id, ud.instrument_id, ud.date)
        after[key] = after.get(key, ZERO) + ud.units
    raise_new_shortfalls(ledger, before, after, verb=verb, confirm_word=confirm_word)


def raise_new_shortfalls(
    ledger: Ledger,
    before: Mapping[tuple[int, int, date], Decimal],
    after: Mapping[tuple[int, int, date], Decimal],
    *,
    verb: str,
    confirm_word: str,
) -> None:
    """Raise ShortfallRequiredError for the sales with more unmatched units in `after`."""
    shortfalls: list[Shortfall] = []
    for (account_id, inst_id, trade_date), units in after.items():
        if units <= before.get((account_id, inst_id, trade_date), ZERO):
            continue
        inst = ledger.instruments.get(inst_id)
        acc = ledger.accounts.get(account_id)
        shortfalls.append(
            Shortfall(
                instrument_id=inst_id,
                instrument_name=inst.name if inst is not None else f"Instrument #{inst_id}",
                account_id=account_id,
                account_label=(
                    format_account_label(acc.institution, acc.external_id, acc.kind)
                    if acc is not None
                    else f"Account #{account_id}"
                ),
                trade_date=trade_date,
                units=units,
            )
        )
    if shortfalls:
        shortfalls.sort(key=lambda s: (s.trade_date, s.account_label, s.instrument_name))
        raise ShortfallRequiredError(shortfalls, verb=verb, confirm_word=confirm_word)


def check_event_decimal_bounds(fld_name: str, value: Decimal) -> Decimal:
    """Apply the shared integer/decimal digit limits to a derived number."""
    if value == ZERO:
        return ZERO
    text = format(value, "f").lstrip("-")
    int_part, _dot, frac_part = text.partition(".")
    if len(int_part) > MAX_INTEGER_DIGITS:
        raise ValueError(
            f"The {fld_name} can have at most {MAX_INTEGER_DIGITS} digits before the decimal point."
        )
    if len(frac_part) > MAX_DECIMAL_PLACES:
        raise ValueError(
            f"The {fld_name} can have at most {MAX_DECIMAL_PLACES} decimal places."
        )
    return value


# A price worked out by division has up to 28 significant digits, so long fractions are normal in a
# statement. Far longer ones, such as 1e-999999, would be written out in full wherever they show.
_MAX_STATEMENT_DECIMAL_PLACES = 60


def number_range_problem(value: Decimal) -> str | None:
    """Say why a number from a statement can't be kept, or None when it can."""
    if not value.is_finite():
        return "is not a number"
    if value == ZERO:
        return None
    if value.adjusted() >= MAX_INTEGER_DIGITS:
        return f"is too large (at most {MAX_INTEGER_DIGITS} digits before the decimal point)"
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -_MAX_STATEMENT_DECIMAL_PLACES:
        return "has too many decimal places"
    return None


def _limit_decimal_places(fld_name: str, value: Decimal, places: int) -> Decimal:
    try:
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -places:
            with localcontext() as ctx:
                ctx.prec = 60
                value = value.quantize(Decimal(1).scaleb(-places))
    except DecimalException as exc:
        raise ValueError(f"Could not calculate the {fld_name} from the numbers given.") from exc
    if value == ZERO:
        value = ZERO
    return check_event_decimal_bounds(fld_name, value)


def _derive_price(amt_d: Decimal, qty_d: Decimal) -> Decimal:
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            px_d = (amt_d / qty_d).quantize(_PRICE_QUANTUM)
    except DecimalException as exc:
        raise ValueError(
            "Could not calculate the price from the amount and quantity. Check the numbers."
        ) from exc
    if px_d == ZERO:
        px_d = ZERO
    return check_event_decimal_bounds("price", px_d)


def _parse_strict_date(value: object, field: str) -> date:
    text = str(value).strip()
    if not _STRICT_DATE_RE.match(text):
        raise ValueError(f"{field} must be YYYY-MM-DD.")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} must be YYYY-MM-DD.") from exc
    if parsed < MIN_EVENT_DATE:
        raise ValueError(f"{field} must be on or after {MIN_EVENT_DATE.isoformat()}.")
    return parsed


def _effective_row_kind(row: sqlite3.Row) -> str:
    keys = row.keys()
    stored = str(row["instrument_kind"] or "").lower() if "instrument_kind" in keys else ""
    if not stored:
        return ""
    raw_meta = row["instrument_metadata"] if "instrument_metadata" in keys else None
    try:
        meta = json.loads(raw_meta) if raw_meta else {}
    except (json.JSONDecodeError, TypeError):
        meta = {}
    return effective_instrument_kind(
        kind=stored,
        isin=str(row["instrument_isin"]) if "instrument_isin" in keys and row["instrument_isin"] else None,
        ticker=str(row["instrument_ticker"]) if "instrument_ticker" in keys and row["instrument_ticker"] else None,
        name=str(row["instrument_name"]) if "instrument_name" in keys and row["instrument_name"] else None,
        category=str(row["instrument_category"]) if "instrument_category" in keys and row["instrument_category"] else None,
        sub_category=str(row["instrument_sub_category"]) if "instrument_sub_category" in keys and row["instrument_sub_category"] else None,
        metadata=meta if isinstance(meta, dict) else {},
    ).lower()


def _event_result(
    row: sqlite3.Row,
    *,
    event_id: int,
    ev_type: str,
    trade_d: date,
    qty_d: Decimal,
    px_d: Decimal,
    amt_d: Decimal,
    fees_d: Decimal,
    source_kind: str,
    detail: dict[str, object],
    facts: AcquisitionFacts,
) -> dict[str, object]:
    acq_on = detail.get(ACQUIRED_ON_KEY) if ev_type in ACQUIRED_ON_EVENT_TYPES else None

    def _amount_field(key: str) -> str | None:
        raw = detail.get(key)
        if raw is None:
            return None
        try:
            return format_event_decimal(Decimal(str(raw)), 2)
        except (InvalidOperation, ValueError):
            return str(raw)

    return {
        "id": event_id,
        "trade_date": trade_d.isoformat(),
        "event_type": ev_type,
        "instrument_id": int(row["instrument_id"]),
        "instrument_name": str(row["instrument_name"]),
        "instrument_kind": _effective_row_kind(row) or None,
        "account_label": format_account_label(row["institution"], row["external_id"], row["kind"]),
        "owner_pan": str(row["owner_pan"]) if row["owner_pan"] else None,
        "quantity": format_event_decimal(qty_d, 4),
        "price": format_event_decimal(px_d, 2),
        "amount": format_event_decimal(amt_d, 2),
        "fees": format_event_decimal(fees_d, 2),
        "currency": normalize_currency(row["currency"] if "currency" in row.keys() else "INR"),
        "foreign_tax_withheld": _amount_field("foreign_tax_withheld"),
        "dividend_tax_date": (
            str(detail["dividend_tax_date"]) if detail.get("dividend_tax_date") else None
        ),
        "dividend_tax_country": (
            str(detail["dividend_tax_country"]) if detail.get("dividend_tax_country") else None
        ),
        "rsu_vest_key": str(detail["rsu_vest_key"]) if detail.get("rsu_vest_key") else None,
        "linked_vest_key": (
            str(detail["linked_vest_key"]) if detail.get("linked_vest_key") else None
        ),
        "vested_shares": (
            str(detail["vested_shares"]) if detail.get("vested_shares") not in (None, "") else None
        ),
        "withheld_shares": (
            str(detail["withheld_shares"])
            if detail.get("withheld_shares") not in (None, "")
            else None
        ),
        "salary_tax_withheld": _amount_field("salary_tax_withheld"),
        "employer_tax_inr_per_share": _amount_field("employer_tax_inr_per_share"),
        "grant_number": str(detail["grant_number"]) if detail.get("grant_number") else None,
        "vest_date": str(detail["vest_date"]) if detail.get("vest_date") else None,
        "vest_period": str(detail["vest_period"]) if detail.get("vest_period") else None,
        "source_kind": source_kind,
        "employee_amount": _amount_field(EPF_EMPLOYEE_KEY),
        "employer_amount": _amount_field(EPF_EMPLOYER_KEY),
        "taxable_corpus": _amount_field(EPF_TAXABLE_CORPUS_KEY),
        "voluntary_amount": _amount_field("voluntary_amount"),
        "nps_charge": bool(detail.get("nps_charge")),
        "nps_scheme_change": bool(detail.get("nps_scheme_change")),
        "nps_change_id": (
            str(detail.get("change_id"))
            if detail.get("nps_scheme_change") and detail.get("change_id")
            else None
        ),
        "cost_known": facts.cost_known,
        "acquired_known": facts.acquired_known,
        "acquired_on": str(acq_on) if acq_on else None,
        "quality_reasons": list(facts.reasons),
        "quality_note": facts.note,
    }


def _stored_facts(row: sqlite3.Row, detail: dict[str, object]) -> AcquisitionFacts:
    """Read cost and purchase-date flags on a stored acquisition."""
    if row["event_type"] not in ACQUISITION_EVENT_TYPES:
        return KNOWN
    return acquisition_facts(str(row["event_type"]), detail, Decimal(row["amount"]), Decimal(row["fees"]))


def edit_event(
    conn: sqlite3.Connection,
    event_id: int,
    *,
    event_type: str | None = None,
    trade_date: str | None = None,
    quantity: str | None = None,
    price: str | None = None,
    amount: str | None = None,
    fees: str | None = None,
    cost_known: bool | None = None,
    acquired_on: str | None = None,
    display_units: Decimal | None = None,
    employee_amount: str | None = None,
    employer_amount: str | None = None,
    voluntary_amount: str | None = None,
    taxable_corpus: str | None = None,
    foreign_tax_withheld: str | None = None,
    dividend_tax_date: str | None = None,
    dividend_tax_country: str | None = None,
    vested_shares: str | None = None,
    withheld_shares: str | None = None,
    salary_tax_withheld: str | None = None,
    employer_tax_inr_per_share: str | None = None,
    rsu_vest_key: str | None = None,
    linked_vest_key: str | None = None,
    grant_number: str | None = None,
    vest_date: str | None = None,
    confirm_shortfall: bool = False,
    origin: str | None = None,
    save_key: str | None = None,
    save_fingerprint: str | None = None,
    action_metadata: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    """Reverse an active event and append a corrected replacement row atomically.

    The edit is saved as a user action and the new row's origin is `e<its number>`. An undo that
    does the edit again passes the `origin` it had, and nothing is saved.

    A field left as None keeps the event's current value. Only fields sent in the request are
    validated; stored database values are read as Decimal as-is so imported opening balances with
    long division prices stay editable. A sent number numerically equal to the stored value counts
    as not sent: it triggers no derivation and, if nothing else changes, appends no rows.

    For BUY and SELL events, quantity x price = amount is checked on the final event values:
    - quantity only: the amount is kept and price = amount / quantity (stored to up to 8 decimals);
    - amount only (or quantity + amount): price = amount / quantity (stored to up to 8 decimals);
    - price only (or quantity + price without amount): amount = quantity x price;
    - all three given: |quantity x price - amount| <= quantity x 0.00005 + price x 0.0005
      + 0.01 (prices rounded to 4 decimals, units rounded to 3 decimals), otherwise HTTP 400;
    - changing another event type to BUY/SELL without enough fields to resolve a mismatch is refused;
    - quantity must be greater than zero on BUY and SELL;
    - a non-zero amount requires a price greater than zero; a derived price must not round to zero
      when the amount is non-zero, and a derived amount must not round to zero while quantity and
      price are non-zero.

    Numbers sent by the client are plain ASCII decimals with an optional sign, at most 15 integer
    digits and 8 decimal places; exponents, underscores, Unicode digits, non-finite values and
    inner whitespace are refused. Negative zero is stored and returned as zero. Trade and
    acquisition dates must be strict YYYY-MM-DD; trade dates cannot be after today in IST.

    Cost and purchase-date knowledge (core/ledger/quality.py) carries over unless set here:
    `cost_known=True` says the amount and fees are what was paid; `acquired_on` (YYYY-MM-DD) is the
    real purchase date of an opening balance, transfer or merger allotment, kept apart from the
    trade date the statement recorded; only an explicit empty string clears it (whitespace-only is
    an invalid date).
    A BUY's acquisition date is its trade date: switching to BUY or changing a BUY's trade date sets
    acquired_known true and drops any stale original_acq_date.

    If the edit would create new unmatched disposal units (a back-dated BUY/SELL edit or a larger
    sale than the holding on that date), it is refused unless `confirm_shortfall` is true. The check
    replays the ledger before and after the append inside the write transaction and rolls back.
    """
    row = conn.execute(
        """
        SELECT le.*, a.institution, a.external_id, a.kind, a.owner_pan,
               i.name AS instrument_name, i.kind AS instrument_kind,
               i.isin AS instrument_isin, i.ticker AS instrument_ticker,
               i.category AS instrument_category, i.sub_category AS instrument_sub_category,
               i.metadata AS instrument_metadata
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        JOIN instruments i ON i.id = le.instrument_id
        WHERE le.id = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """,
        (event_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Active event #{event_id} not found.")

    try:
        pre_detail = json.loads(row["detail"] or "{}")
    except (json.JSONDecodeError, TypeError):
        pre_detail = {}
    if isinstance(pre_detail, dict) and "fd_summary_terms" in pre_detail:
        raise ValueError("Upload a corrected FD snapshot to change this as-of balance.")
    if isinstance(pre_detail, dict) and (
        pre_detail.get("nps_scheme_change") or pre_detail.get("change_id")
    ):
        # Re-sending exactly the stored values is a no-op, as on every other event; any real
        # change to one leg would break the group, so it is refused with clear instructions.
        def _same_number(given: str | None, stored_text: str, label: str) -> bool:
            if given is None:
                return True
            try:
                stored_val = Decimal(stored_text)
                return parse_event_decimal(label, given, stored=stored_val) == stored_val
            except (ValueError, InvalidOperation):
                return False

        no_op = (
            (event_type is None or event_type.strip().upper() == str(row["event_type"]).upper())
            and (trade_date is None or str(trade_date).strip() == str(row["trade_date"]))
            and _same_number(quantity, str(row["quantity"]), "quantity")
            and _same_number(price, str(row["price"]), "price")
            and _same_number(amount, str(row["amount"]), "amount")
            and _same_number(fees, str(row["fees"]), "fees")
            and employee_amount is None
            and employer_amount is None
            and voluntary_amount is None
            and taxable_corpus is None
            and cost_known is None
            and acquired_on is None
            and display_units is None
        )
        if not no_op:
            raise ValueError(
                "This row is part of an NPS scheme change. Delete the whole scheme change and enter it again."
            )
        return _event_result(
            row,
            event_id=int(row["id"]),
            ev_type=str(row["event_type"]),
            trade_d=date.fromisoformat(str(row["trade_date"])),
            qty_d=Decimal(str(row["quantity"])),
            px_d=Decimal(str(row["price"])),
            amt_d=Decimal(str(row["amount"])),
            fees_d=Decimal(str(row["fees"])),
            source_kind=str(row["source_kind"]),
            detail=pre_detail,
            facts=_stored_facts(row, pre_detail),
        )

    stored_event_type = str(row["event_type"])
    ev_type = (event_type if event_type is not None else stored_event_type).strip().upper()
    edit_instrument_kind = _effective_row_kind(row)
    type_changed = ev_type != stored_event_type
    if type_changed and ev_type not in ALLOWED_EDIT_EVENT_TYPES:
        raise ValueError(f"Unsupported event_type '{event_type}'.")

    try:
        old_detail = json.loads(row["detail"] or "{}")
        if not isinstance(old_detail, dict):
            old_detail = {}
    except json.JSONDecodeError:
        old_detail = {}

    is_statement_opening = stored_event_type == "OPENING_LOT" and is_opening_balance(old_detail)
    if is_statement_opening and type_changed:
        # The row holds the statement's whole balance and adds only the units no other record
        # explains. Any other type would count the whole balance on top of them (issue #201).
        raise ValueError(
            "This is a balance from a statement, so its type can't be changed. Enter the cost and "
            "purchase date here, or delete it and add the purchase yourself."
        )

    if type_changed:
        if edit_instrument_kind == "nps" and old_detail.get("nps_charge") and ev_type != "TRANSFER_OUT":
            raise ValueError("An NPS charge must remain a TRANSFER_OUT.")
        if edit_instrument_kind == "nps" and ev_type in (
            "DIVIDEND",
            "DIVIDEND_REINVEST",
            "INTEREST",
        ):
            raise ValueError(
                f"{ev_type} is not supported for NPS; NPS tax isn't supported yet."
            )
        if ev_type == "VALUATION" and edit_instrument_kind not in ("epf", "ppf", "custom"):
            raise ValueError("VALUATION is only for EPF, PPF and custom assets.")
        if edit_instrument_kind in ("epf", "ppf") and ev_type in ("TRANSFER_IN", "TRANSFER_OUT"):
            raise ValueError(
                "EPF and PPF accounts don't support transfers. Enter a WITHDRAWAL or an "
                "OPENING_LOT balance instead."
            )
        if edit_instrument_kind in ("epf", "ppf") and ev_type in ("DIVIDEND", "DIVIDEND_REINVEST"):
            raise ValueError(
                "EPF and PPF accounts don't support dividends. Enter INTEREST or a "
                "CONTRIBUTION instead."
            )
        if edit_instrument_kind == "custom" and ev_type in ("CONTRIBUTION", "WITHDRAWAL"):
            validate_custom_event(
                event_type=ev_type, instrument_kind=edit_instrument_kind, quantity=ZERO, amount=ZERO
            )
        allowed_for_kind = ALLOWED_EDIT_EVENT_TYPES_BY_KIND.get(edit_instrument_kind)
        if allowed_for_kind is not None and ev_type not in allowed_for_kind:
            if edit_instrument_kind == FIXED_DEPOSIT_KIND:
                raise ValueError(
                    "Fixed deposits support CONTRIBUTION, INTEREST credited to the deposit, "
                    "and WITHDRAWAL."
                )
            raise ValueError(
                f"{ev_type} is not supported for {edit_instrument_kind} holdings. "
                f"Choose one of: {', '.join(sorted(allowed_for_kind))}."
            )

    if trade_date is not None:
        trade_d = parse_event_date(trade_date)
    else:
        try:
            trade_d = date.fromisoformat(str(row["trade_date"]))
        except ValueError:
            trade_d = _parse_strict_date(str(row["trade_date"]), "trade_date")

    if display_units is not None and not isinstance(display_units, Decimal):
        display_units = Decimal(str(display_units))

    # Stored values are read as-is; no stored number is re-parsed through the user-input bounds.
    stored_qty_d = Decimal(str(row["quantity"]))
    stored_amt_d = Decimal(str(row["amount"]))
    stored_fees_d = Decimal(str(row["fees"]))
    stored_px_d = Decimal(str(row["price"]))

    def _effective(fld_name: str, given: str | None, stored: Decimal) -> tuple[Decimal, bool]:
        if given is None:
            return stored, False
        parsed = parse_event_decimal(fld_name, given, stored=stored)
        if parsed == stored:
            # Numerically equal counts as not sent: no derivation, and no-op if nothing else changes.
            return stored, False
        return parsed, True

    instrument_kind = edit_instrument_kind
    if instrument_kind == "custom":
        validate_custom_amount_present(
            event_type=ev_type,
            instrument_kind=instrument_kind,
            amount_text=amount if amount is not None else str(row["amount"]),
        )
    qty_d, qty_changed = _effective("quantity", quantity, stored_qty_d)
    amt_d, amt_changed = _effective("amount", amount, stored_amt_d)
    fees_d, fees_changed = _effective("fees", fees, stored_fees_d)
    px_d, px_changed = _effective("price", price, stored_px_d)
    is_amount_only_event = (
        instrument_kind in ("epf", "ppf", FIXED_DEPOSIT_KIND)
        or ev_type == "DIVIDEND"
        or (instrument_kind == "sgb" and ev_type == "INTEREST")
    )
    is_custom_valuation = instrument_kind == "custom" and ev_type == "VALUATION"
    if (
        is_custom_valuation
        and px_changed
        and not amt_changed
        and not qty_changed
        and not type_changed
    ):
        raise ValueError(
            "A stated value's price comes from its amount and units. Change the amount or the units."
        )

    # Changing into an amount-only or custom-valuation type normalizes hidden fields from the old
    # type to match create conventions instead of carrying stale units, prices or fees over (even
    # if a client resends the stored values from the previous type).
    if type_changed and is_amount_only_event:
        if quantity is None or not qty_changed:
            qty_d = Decimal("1")
        if fees is None or not fees_changed:
            fees_d = ZERO
        if price is None or not px_changed:
            px_d = (
                amt_d
                if instrument_kind in ("epf", "ppf") and ev_type == "OPENING_LOT"
                else Decimal("1")
            )
    elif type_changed and is_custom_valuation and (fees is None or not fees_changed):
        fees_d = ZERO

    _require_positive_quantity(ev_type, qty_d)

    display_added: Decimal | None = None
    if is_statement_opening:
        shown_ledger = load_ledger(conn, instrument_ids=[int(row["instrument_id"])])
        shown_ev = next((e for e in shown_ledger.listed_events if e.id == int(row["id"])), None)
        if display_units is not None:
            display_added = display_units
        elif shown_ev is not None and shown_ev.statement_units is not None:
            if quantity is not None:
                explained_now = shown_ev.statement_explained or ZERO
                display_added = max(ZERO, qty_d - explained_now)
            else:
                display_added = abs(shown_ev.quantity)
        else:
            display_added = qty_d
    calc_qty = display_added if display_added is not None and display_added > ZERO else qty_d

    # A depository "Market Sale" debit says the units were sold, only not for how much. Once an
    # edit gives it a price or an amount it is a sale like any other (issue #84): store it as SELL,
    # so returns, holdings and capital gains all see a priced sale. Which depository rows are market
    # sales stays `is_market_sale()`, and the amount is not part of that test.
    if (
        ev_type == "TRANSFER_OUT"
        and is_market_sale(stored_event_type, old_detail)
        and (amt_d > ZERO or (px_d > ZERO and px_d != stored_px_d))
    ):
        ev_type = "SELL"
        type_changed = True

    date_changed = trade_d.isoformat() != str(row["trade_date"])
    qty_changed = qty_d != stored_qty_d
    amt_changed = amt_d != stored_amt_d
    fees_changed = fees_d != stored_fees_d
    px_changed = px_d != stored_px_d
    is_legacy_custom_cash = (
        instrument_kind == "custom"
        and not type_changed
        and ev_type in ("CONTRIBUTION", "WITHDRAWAL")
    )
    if (
        instrument_kind == "custom"
        and not is_legacy_custom_cash
        and (
            type_changed or date_changed or qty_changed or amt_changed or fees_changed or px_changed
        )
    ):
        validate_custom_event(
            event_type=ev_type, instrument_kind=instrument_kind, quantity=qty_d, amount=amt_d
        )

    price_derived = False
    amount_derived = False
    is_legacy_fd_type = (
        instrument_kind == FIXED_DEPOSIT_KIND
        and not type_changed
        and ev_type not in ("CONTRIBUTION", "INTEREST", "WITHDRAWAL")
    )
    try:
        if is_legacy_fd_type:
            if amt_d <= ZERO:
                raise ValueError("Enter a fixed-deposit amount greater than zero.")
        elif instrument_kind == FIXED_DEPOSIT_KIND:
            validate_fixed_deposit_event(
                ev_type, amount=amt_d, fees=fees_d, quantity=qty_d, price=px_d
            )
        elif instrument_kind in ("epf", "ppf") and ev_type == "OPENING_LOT":
            # EPF/PPF opening balances store price = amount (matching manual creation).
            if not px_changed and amt_changed:
                px_d = amt_d
                px_changed = px_d != stored_px_d
        elif is_amount_only_event:
            # Balance assets and cash-only income events store placeholder quantity/price;
            # editing the amount must not overwrite price with a synthetic amount / quantity.
            pass
        elif is_custom_valuation:
            # Stated value's price is computed directly from amount and units below.
            pass
        elif ev_type in _BUY_SELL_EVENT_TYPES:
            if px_changed and amt_changed:
                # Both final values are supplied: the invariant check below decides consistency.
                pass
            elif px_changed:
                with localcontext() as ctx:
                    ctx.prec = 60
                    new_amount = calc_qty * px_d
                amt_d = _limit_decimal_places("amount", new_amount, MAX_DECIMAL_PLACES)
                amount_derived = True
                amt_changed = amt_d != stored_amt_d
            elif qty_changed or amt_changed:
                px_d = _derive_price(amt_d, calc_qty)
                price_derived = True
                px_changed = px_d != stored_px_d
        elif ev_type in PRICED_CASH_VALUE_EVENT_TYPES:
            if px_changed and not amt_changed:
                with localcontext() as ctx:
                    ctx.prec = 60
                    new_amount = calc_qty * px_d
                amt_d = _limit_decimal_places("amount", new_amount, MAX_DECIMAL_PLACES)
                amount_derived = True
                amt_changed = amt_d != stored_amt_d
            elif (
                ev_type == "RSU_VEST"
                and qty_changed
                and not px_changed
                and not amt_changed
                and px_d > ZERO
                and calc_qty > ZERO
            ):
                # Keep vest FMV intact when received units change; recompute vest cost.
                with localcontext() as ctx:
                    ctx.prec = 60
                    new_amount = calc_qty * px_d
                amt_d = _limit_decimal_places("amount", new_amount, MAX_DECIMAL_PLACES)
                amount_derived = True
                amt_changed = amt_d != stored_amt_d
            elif not px_changed and (qty_changed or amt_changed) and qty_d > ZERO:
                # Don't derive a zero price when a stored positive price meets a zero amount:
                # the priced-cash-value check below refuses that patch instead.
                if not (amt_d == ZERO and stored_px_d > ZERO):
                    px_d = _derive_price(amt_d, calc_qty)
                    price_derived = True
                    px_changed = px_d != stored_px_d
        else:
            if (
                ev_type == "TRANSFER_IN"
                and (
                    old_detail.get("cdsl_depository_txn")
                    or old_detail.get("bonus_credit") is True
                )
                and px_changed
                and not amt_changed
            ):
                with localcontext() as ctx:
                    ctx.prec = 60
                    new_amount = calc_qty * px_d
                amt_d = _limit_decimal_places("amount", new_amount, MAX_DECIMAL_PLACES)
                amount_derived = True
                amt_changed = amt_d != stored_amt_d
            elif (
                not px_changed
                and (qty_changed or amt_changed)
                and qty_d > ZERO
                and not (instrument_kind == "custom" and is_statement_opening)
            ):
                px_d = _derive_price(amt_d, calc_qty)
                price_derived = True
                px_changed = px_d != stored_px_d
    except DecimalException as exc:
        raise ValueError(
            "The numbers are too large to calculate. Check the quantity, price and amount."
        ) from exc

    if (
        instrument_kind == "custom"
        and ev_type == "VALUATION"
        and (type_changed or qty_changed or amt_changed or px_changed or date_changed)
    ):
        px_d = custom_valuation_price(amt_d, qty_d)
        px_changed = px_d != stored_px_d

    values_changed = qty_changed or px_changed or amt_changed
    # Sending back the stored values is a no-op, even for a stored row that breaks these rules.
    # Amount-only edits that keep a legacy/balance event_type skip unit-based pricing checks.
    if (
        (values_changed or fees_changed or date_changed or type_changed)
        and not (is_amount_only_event and not type_changed)
    ):
        validate_event_values(
            ev_type,
            calc_qty if calc_qty > ZERO else qty_d,
            px_d,
            amt_d,
            price_derived=price_derived,
            amount_derived=amount_derived,
            type_changed=type_changed and not values_changed,
            check_other_pricing=(
                (values_changed or type_changed)
                and not is_amount_only_event
                and not (instrument_kind == "custom" and is_statement_opening)
            ),
            check_priced_cash_value=(values_changed or type_changed),
        )

    if (
        type_changed
        and ev_type == "SELL"
        and is_market_sale(stored_event_type, old_detail)
        and amt_d == ZERO
        and px_d == ZERO
    ):
        raise ValueError(
            "Enter the sale amount or price: a market sale with unknown proceeds cannot be "
            "recorded as a zero-rupee SELL."
        )

    if (
        instrument_kind == "nps"
        and ev_type == "BUY"
        and (values_changed or type_changed)
    ):
        from chavanni.core.nps import parse_nps_nav

        try:
            parse_nps_nav(px_d)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
    is_epf_contribution = (
        instrument_kind == "epf" and ev_type == "CONTRIBUTION"
    )
    is_epf_opening = (
        instrument_kind == "epf" and ev_type == "OPENING_LOT"
    )
    foreign_div_detail_changed = False
    new_foreign_div_values: dict[str, str] = {}
    old_foreign_div_values = {
        k: str(old_detail[k])
        for k in ("foreign_tax_withheld", "dividend_tax_date", "dividend_tax_country")
        if old_detail.get(k) not in (None, "")
    }
    foreign_div_inputs = {
        "foreign_tax_withheld": foreign_tax_withheld,
        "dividend_tax_date": dividend_tax_date,
        "dividend_tax_country": dividend_tax_country,
    }
    any_foreign_div_sent = any(v is not None for v in foreign_div_inputs.values())
    if ev_type == "DIVIDEND":
        merged_foreign_div: dict[str, str | None] = {}
        for key, incoming in foreign_div_inputs.items():
            if incoming is None:
                merged_foreign_div[key] = old_foreign_div_values.get(key)
            else:
                cleaned = incoming.strip()
                merged_foreign_div[key] = cleaned or None
        if any_foreign_div_sent or (old_foreign_div_values and (amt_changed or type_changed)):
            new_foreign_div_values = validate_foreign_dividend_fields(
                event_type=ev_type,
                gross_amount=amt_d,
                foreign_tax_withheld=merged_foreign_div["foreign_tax_withheld"],
                dividend_tax_date=merged_foreign_div["dividend_tax_date"],
                dividend_tax_country=merged_foreign_div["dividend_tax_country"],
            )
            foreign_div_detail_changed = new_foreign_div_values != old_foreign_div_values
        else:
            new_foreign_div_values = dict(old_foreign_div_values)
    else:
        if any(v is not None and v.strip() != "" for v in foreign_div_inputs.values()):
            raise ValueError(
                "Foreign dividend tax fields (foreign_tax_withheld, dividend_tax_date, "
                "dividend_tax_country) apply only to DIVIDEND events."
            )
        if old_foreign_div_values:
            foreign_div_detail_changed = True
            new_foreign_div_values = {}
    epf_detail_changed = False
    new_epf_values: dict[str, str] = {}
    new_epf_opening_values: dict[str, str] = {}

    def _merged_detail_text(sent: str | None, key: str) -> str | None:
        if sent is not None:
            return _optional_amount_text(sent)
        old_v = old_detail.get(key)
        return None if old_v is None else str(old_v)

    def _detail_value_changed(key: str, new_values: dict[str, str]) -> bool:
        old_v = old_detail.get(key)
        new_v = new_values.get(key)
        if old_v is None and new_v is None:
            return False
        if old_v is not None and new_v is not None:
            try:
                if Decimal(str(old_v)) == Decimal(str(new_v)):
                    return False
            except InvalidOperation:
                pass
        return True

    if is_epf_contribution:
        new_epf_values = validate_epf_amounts(
            event_type=ev_type,
            instrument_kind=instrument_kind,
            total=amt_d,
            employee_amount=_merged_detail_text(employee_amount, EPF_EMPLOYEE_KEY),
            employer_amount=_merged_detail_text(employer_amount, EPF_EMPLOYER_KEY),
        )
        for key in (EPF_EMPLOYEE_KEY, EPF_EMPLOYER_KEY):
            if _detail_value_changed(key, new_epf_values):
                epf_detail_changed = True
    elif instrument_kind != "nps":
        if _optional_amount_text(employee_amount) is not None or _optional_amount_text(employer_amount) is not None:
            validate_epf_amounts(
                event_type=ev_type,
                instrument_kind=instrument_kind,
                total=amt_d,
                employee_amount=employee_amount,
                employer_amount=employer_amount,
            )
        if EPF_EMPLOYEE_KEY in old_detail or EPF_EMPLOYER_KEY in old_detail:
            epf_detail_changed = True

    if is_epf_opening:
        new_epf_opening_values = validate_epf_opening_balance(
            event_type=ev_type,
            instrument_kind=instrument_kind,
            total=amt_d,
            trade_date=trade_d,
            taxable_corpus=_merged_detail_text(taxable_corpus, EPF_TAXABLE_CORPUS_KEY),
        )
        if _detail_value_changed(EPF_TAXABLE_CORPUS_KEY, new_epf_opening_values):
            epf_detail_changed = True
    elif instrument_kind != "nps":
        if _optional_amount_text(taxable_corpus) is not None:
            validate_epf_opening_balance(
                event_type=ev_type,
                instrument_kind=instrument_kind,
                total=amt_d,
                trade_date=trade_d,
                taxable_corpus=taxable_corpus,
            )
        if EPF_TAXABLE_CORPUS_KEY in old_detail:
            epf_detail_changed = True
    elif _optional_amount_text(taxable_corpus) is not None:
        raise ValueError("The taxable corpus applies only to an EPF opening balance.")

    is_nps_contribution = (
        instrument_kind == "nps" and ev_type == "BUY"
    )
    nps_detail_changed = False
    new_nps_values: dict[str, str] = {}
    if is_nps_contribution:
        from chavanni.core.nps import validate_nps_contribution_amounts

        new_nps_values = validate_nps_contribution_amounts(
            event_type=ev_type,
            total=amt_d,
            employee_amount=_merged_detail_text(employee_amount, "employee_amount"),
            employer_amount=_merged_detail_text(employer_amount, "employer_amount"),
            voluntary_amount=_merged_detail_text(voluntary_amount, "voluntary_amount"),
        )
        for key in ("employee_amount", "employer_amount", "voluntary_amount"):
            if _detail_value_changed(key, new_nps_values):
                nps_detail_changed = True
    elif instrument_kind == "nps" and (
        _optional_amount_text(employee_amount) is not None
        or _optional_amount_text(employer_amount) is not None
        or _optional_amount_text(voluntary_amount) is not None
    ):
        raise ValueError("Employee, employer and voluntary amounts apply only to NPS BUY contributions.")
    elif (
        _optional_amount_text(voluntary_amount) is not None
    ):
        raise ValueError("The voluntary amount applies only to NPS contributions.")

    acq_on_provided = acquired_on is not None
    acq_on: str | None = None
    acq_d: date | None = None
    if acq_on_provided:
        if ev_type not in ACQUIRED_ON_EVENT_TYPES:
            raise ValueError(
                "A separate purchase date applies only to opening balances, transfers in and "
                "merger allotments; change the trade date instead."
            )
        raw_acq = str(acquired_on)
        if raw_acq == "":
            # Only an explicit empty string clears the stored purchase date.
            pass
        elif raw_acq.strip() == "":
            raise ValueError("acquired_on must be YYYY-MM-DD.")
        else:
            acq_on = raw_acq.strip()
            acq_d = _parse_strict_date(acq_on, "acquired_on")
            if acq_d > trade_d:
                raise ValueError("The purchase date can't be after the date the units were recorded.")

    detail_changed = False
    old_facts = KNOWN
    if ev_type in ACQUISITION_EVENT_TYPES:
        old_facts = _stored_facts(row, old_detail)
        if cost_known and not old_facts.cost_known and amount is None:
            raise ValueError(
                "Send the amount you paid with cost_known: the recorded amount came from the statement "
                "and is not a cost."
            )
        if cost_known is not None and cost_known != old_facts.cost_known:
            detail_changed = True
        if acq_on_provided:
            if acq_on:
                assert acq_d is not None
                old_acq = old_detail.get(ACQUIRED_ON_KEY)
                if old_acq != acq_d.isoformat() or not old_facts.acquired_known:
                    detail_changed = True
            elif ACQUIRED_ON_KEY in old_detail or old_facts.acquired_known:
                detail_changed = True
        if ev_type in TRADE_DATE_ACQUISITION_EVENT_TYPES:
            # These acquisitions are dated by their own trade date. Switching to one or changing
            # its trade date must not leave an unknown purchase date or a stale original_acq_date.
            any_edit = (
                type_changed
                or date_changed
                or qty_changed
                or amt_changed
                or fees_changed
                or px_changed
                or acq_on_provided
                or cost_known is not None
            )
            stale_trade_date = (
                old_detail.get(ACQUIRED_KNOWN_KEY) is False or ACQUIRED_ON_KEY in old_detail
            )
            if any_edit and stale_trade_date:
                detail_changed = True
    elif cost_known is not None:
        raise ValueError(
            "Cost and purchase date apply only to purchases, opening balances and transfers in."
        )

    should_bind_units = (
        is_statement_opening
        and display_added is not None
        and display_added > ZERO
        and (amount is not None or cost_known is not None or acq_on_provided or price is not None)
        and (values_changed or detail_changed)
    )
    from chavanni.core.rsu import (
        RSU_ALL_DETAIL_KEYS,
        RSU_EMPLOYER_TAX_INR_KEY,
        RSU_GRANT_NUMBER_KEY,
        RSU_LINKED_VEST_KEY,
        RSU_SALARY_TAX_WITHHELD_KEY,
        RSU_VEST_DATE_KEY,
        RSU_VEST_KEY,
        RSU_VEST_PERIOD_KEY,
        RSU_VESTED_SHARES_KEY,
        RSU_WITHHELD_SHARES_KEY,
        active_linked_cover_sales,
        active_vests_for_key,
        new_manual_rsu_vest_key,
        validate_rsu_detail,
    )
    from chavanni.core.rsu import rsu_vest_key as _rsu_vest_key_of

    old_vkey = _rsu_vest_key_of(old_detail)
    linked_covers: list[sqlite3.Row] = []
    if stored_event_type == "RSU_VEST" and old_vkey:
        linked_covers = active_linked_cover_sales(
            conn,
            instrument_id=int(row["instrument_id"]),
            vest_key=old_vkey,
            account_id=int(row["account_id"]),
        )
        if type_changed and linked_covers:
            raise ValueError(
                "This RSU vest has linked cover sales. Delete or unlink the cover sales before "
                "changing its event type."
            )
        if date_changed and linked_covers:
            earliest_cover = min(
                date.fromisoformat(str(c["trade_date"])[:10]) for c in linked_covers
            )
            if trade_d > earliest_cover:
                raise ValueError(
                    f"RSU vest date ({trade_d.isoformat()}) cannot be after its linked cover "
                    f"sale on {earliest_cover.isoformat()}."
                )

    rsu_inputs = {
        RSU_VESTED_SHARES_KEY: vested_shares,
        RSU_WITHHELD_SHARES_KEY: withheld_shares,
        RSU_SALARY_TAX_WITHHELD_KEY: salary_tax_withheld,
        RSU_EMPLOYER_TAX_INR_KEY: employer_tax_inr_per_share,
        RSU_VEST_KEY: rsu_vest_key,
        RSU_LINKED_VEST_KEY: linked_vest_key,
        RSU_GRANT_NUMBER_KEY: grant_number,
        RSU_VEST_DATE_KEY: vest_date,
    }
    any_rsu_sent = any(v is not None for v in rsu_inputs.values())
    rsu_detail_changed = False
    new_rsu_values: dict[str, Any] = {}
    old_rsu_values = {
        k: old_detail[k] for k in RSU_ALL_DETAIL_KEYS if old_detail.get(k) not in (None, "")
    }
    if ev_type == "RSU_VEST":
        merged_rsu: dict[str, Any] = {}
        if old_detail.get(RSU_VEST_KEY):
            merged_rsu[RSU_VEST_KEY] = old_detail[RSU_VEST_KEY]
        elif type_changed:
            # Changing a BUY/other entry into RSU_VEST assigns a stable vest key so cover sales can
            # link to it right away.
            merged_rsu[RSU_VEST_KEY] = new_manual_rsu_vest_key()
        if old_detail.get(RSU_VEST_PERIOD_KEY):
            merged_rsu[RSU_VEST_PERIOD_KEY] = old_detail[RSU_VEST_PERIOD_KEY]
        for key, incoming in rsu_inputs.items():
            if incoming is None:
                if key in old_rsu_values and key != RSU_LINKED_VEST_KEY:
                    merged_rsu[key] = old_rsu_values[key]
            elif str(incoming).strip() != "":
                if (
                    key == RSU_VEST_KEY
                    and old_vkey
                    and linked_covers
                    and str(incoming).strip() != old_vkey
                ):
                    raise ValueError(
                        "Cannot change rsu_vest_key while cover sales are linked to this vest."
                    )
                merged_rsu[key] = str(incoming).strip()
            elif key == RSU_VEST_KEY:
                if old_vkey and linked_covers:
                    raise ValueError(
                        "Cannot clear rsu_vest_key while cover sales are linked to this vest."
                    )
                merged_rsu.pop(RSU_VEST_KEY, None)
        # A quantity-only edit on a vest with no withheld shares moves `vested_shares` with
        # `quantity` instead of silently inventing withheld shares out of the old vested count.
        old_withheld_val = old_rsu_values.get(RSU_WITHHELD_SHARES_KEY)
        had_withheld = False
        if old_withheld_val not in (None, ""):
            try:
                had_withheld = Decimal(str(old_withheld_val)) > ZERO
            except InvalidOperation:
                had_withheld = False
        if (
            qty_changed
            and not had_withheld
            and vested_shares is None
            and withheld_shares is None
            and RSU_VESTED_SHARES_KEY in merged_rsu
        ):
            merged_rsu[RSU_VESTED_SHARES_KEY] = _plain_decimal(
                calc_qty if calc_qty > ZERO else qty_d
            )
        if merged_rsu:
            new_rsu_values = validate_rsu_detail(
                event_type=ev_type,
                quantity=calc_qty if calc_qty > ZERO else qty_d,
                detail=merged_rsu,
            )
        # Cannot combine withheld shares with linked cover sales on the same vest.
        final_vkey = new_rsu_values.get(RSU_VEST_KEY)
        final_covers = (
            active_linked_cover_sales(
                conn,
                instrument_id=int(row["instrument_id"]),
                vest_key=str(final_vkey),
                account_id=int(row["account_id"]),
            )
            if final_vkey
            else []
        )
        if final_covers and new_rsu_values.get(RSU_WITHHELD_SHARES_KEY) not in (None, ""):
            if Decimal(str(new_rsu_values[RSU_WITHHELD_SHARES_KEY])) > ZERO:
                raise ValueError(
                    "Cannot combine withheld shares with linked cover sales on the same vest."
                )
        if final_covers:
            earliest_cover = min(
                date.fromisoformat(str(c["trade_date"])[:10]) for c in final_covers
            )
            if trade_d > earliest_cover:
                raise ValueError(
                    f"RSU vest date ({trade_d.isoformat()}) cannot be after its linked cover "
                    f"sale on {earliest_cover.isoformat()}."
                )
        # Structured RSU vests enforce tight quantity * FMV == amount agreement on edits.
        if (
            (new_rsu_values or any_rsu_sent)
            and (values_changed or type_changed)
            and px_d > ZERO
            and amt_d > ZERO
        ):
            validate_event_values(
                "BUY",
                calc_qty if calc_qty > ZERO else qty_d,
                px_d,
                amt_d,
                price_derived=price_derived,
                amount_derived=amount_derived,
            )
        # Refuse reusing the same vest key on a different trade_date for the same owner & group.
        if final_vkey:
            sibling_vests = active_vests_for_key(
                conn,
                instrument_id=int(row["instrument_id"]),
                vest_key=str(final_vkey),
                account_id=int(row["account_id"]),
                exclude_event_ids={int(row["id"])},
            )
            for sib in sibling_vests:
                if str(sib["trade_date"])[:10] != trade_d.isoformat():
                    raise ValueError(
                        f"Another RSU vest on {str(sib['trade_date'])[:10]} already uses this "
                        "vest key. Give each vest date its own key."
                    )
    elif ev_type == "SELL":
        merged_rsu = {}
        unlinking = linked_vest_key is not None and str(linked_vest_key).strip() == ""
        old_lkey = str(old_rsu_values.get(RSU_LINKED_VEST_KEY) or "").strip()
        relinking = (
            linked_vest_key is not None
            and str(linked_vest_key).strip() != ""
            and str(linked_vest_key).strip() != old_lkey
        )
        for key in (RSU_LINKED_VEST_KEY, RSU_GRANT_NUMBER_KEY, RSU_VEST_DATE_KEY):
            incoming = rsu_inputs[key]
            if incoming is None:
                if (unlinking or relinking) and key == RSU_VEST_DATE_KEY:
                    continue
                if key in old_rsu_values:
                    merged_rsu[key] = old_rsu_values[key]
            elif str(incoming).strip() != "":
                merged_rsu[key] = str(incoming).strip()
        for key in (
            RSU_VESTED_SHARES_KEY,
            RSU_WITHHELD_SHARES_KEY,
            RSU_SALARY_TAX_WITHHELD_KEY,
            RSU_EMPLOYER_TAX_INR_KEY,
            RSU_VEST_KEY,
        ):
            if rsu_inputs[key] not in (None, ""):
                merged_rsu[key] = str(rsu_inputs[key]).strip()
        if merged_rsu:
            new_rsu_values = validate_rsu_detail(
                event_type=ev_type,
                quantity=calc_qty if calc_qty > ZERO else qty_d,
                detail=merged_rsu,
                price=px_d,
                amount=amt_d,
            )
        target_lkey = new_rsu_values.get(RSU_LINKED_VEST_KEY)
        if target_lkey:
            target_vests = active_vests_for_key(
                conn,
                instrument_id=int(row["instrument_id"]),
                vest_key=str(target_lkey),
                account_id=int(row["account_id"]),
            )
            for tv in target_vests:
                vest_d = date.fromisoformat(str(tv["trade_date"])[:10])
                if trade_d < vest_d:
                    raise ValueError(
                        f"Cover sale date ({trade_d.isoformat()}) cannot be before its linked "
                        f"RSU vest on {vest_d.isoformat()}."
                    )
                tv_det = _event_detail_dict(tv)
                if tv_det.get(RSU_WITHHELD_SHARES_KEY) not in (None, "") and Decimal(
                    str(tv_det[RSU_WITHHELD_SHARES_KEY])
                ) > ZERO:
                    raise ValueError(
                        "That RSU vest already uses shares withheld for tax and cannot also link "
                        "a cover sale."
                    )
    else:
        merged_rsu = {k: str(v).strip() for k, v in rsu_inputs.items() if v not in (None, "")}
        if (
            employer_tax_inr_per_share is None
            and not type_changed
            and RSU_EMPLOYER_TAX_INR_KEY in old_rsu_values
        ):
            merged_rsu[RSU_EMPLOYER_TAX_INR_KEY] = old_rsu_values[RSU_EMPLOYER_TAX_INR_KEY]
        if merged_rsu:
            new_rsu_values = validate_rsu_detail(
                event_type=ev_type,
                quantity=calc_qty if calc_qty > ZERO else qty_d,
                detail=merged_rsu,
                currency=row["currency"],
            )

    if new_rsu_values != old_rsu_values:
        rsu_detail_changed = True

    if not (
        type_changed
        or date_changed
        or qty_changed
        or amt_changed
        or fees_changed
        or px_changed
        or detail_changed
        or epf_detail_changed
        or nps_detail_changed
        or foreign_div_detail_changed
        or rsu_detail_changed
    ):
        facts = (
            _stored_facts(row, old_detail)
            if stored_event_type in ACQUISITION_EVENT_TYPES
            else KNOWN
        )
        return _event_result(
            row,
            event_id=int(row["id"]),
            ev_type=stored_event_type,
            trade_d=trade_d,
            qty_d=stored_qty_d,
            px_d=stored_px_d,
            amt_d=stored_amt_d,
            fees_d=stored_fees_d,
            source_kind=str(row["source_kind"]),
            detail=old_detail,
            facts=facts,
        )

    new_detail: dict[str, object] = {**old_detail, "edited_from_event_id": int(row["id"])}
    new_detail.pop("_order_key", None)
    new_detail.pop("save_key", None)
    new_detail.pop("save_fingerprint", None)
    new_detail.pop("review_item_id", None)
    new_detail.pop("proposed_by", None)
    if save_key and save_fingerprint:
        new_detail["save_key"] = save_key
        new_detail["save_fingerprint"] = save_fingerprint
    if instrument_kind == "custom":
        # An edit keeps the row's original entry place among same-day stated values.
        new_detail.setdefault(CUSTOM_VALUE_ORDER_KEY, int(row["id"]))
    if instrument_kind == "nps":
        new_detail.pop("employee_amount", None)
        new_detail.pop("employer_amount", None)
        new_detail.pop("voluntary_amount", None)
        if is_nps_contribution:
            new_detail.update(new_nps_values)
            new_detail["nps_contribution"] = True
        elif old_detail.get("nps_contribution") and ev_type != "BUY":
            new_detail.pop("nps_contribution", None)
    else:
        new_detail.pop(EPF_EMPLOYEE_KEY, None)
        new_detail.pop(EPF_EMPLOYER_KEY, None)
        new_detail.pop(EPF_TAXABLE_CORPUS_KEY, None)
        new_detail.update(new_epf_values)
        new_detail.update(new_epf_opening_values)
    new_detail.pop("foreign_tax_withheld", None)
    new_detail.pop("dividend_tax_date", None)
    new_detail.pop("dividend_tax_country", None)
    new_detail.update(new_foreign_div_values)
    for k in RSU_ALL_DETAIL_KEYS:
        new_detail.pop(k, None)
    new_detail.update(new_rsu_values)
    if ev_type in ACQUISITION_EVENT_TYPES:
        if ev_type in TRADE_DATE_ACQUISITION_EVENT_TYPES:
            # Dated by its own trade date; never carry an unknown purchase date or stale date.
            new_detail.pop(ACQUIRED_ON_KEY, None)
            new_detail[ACQUIRED_KNOWN_KEY] = True
        elif acq_on_provided:
            if acq_on:
                assert acq_d is not None
                new_detail[ACQUIRED_ON_KEY] = acq_d.isoformat()
                new_detail[ACQUIRED_KNOWN_KEY] = True
            else:
                new_detail.pop(ACQUIRED_ON_KEY, None)
                new_detail[ACQUIRED_KNOWN_KEY] = False
        else:
            new_detail[ACQUIRED_KNOWN_KEY] = old_facts.acquired_known
        if cost_known is not None:
            new_cost_known = cost_known
        elif (
            (amt_changed or fees_changed or type_changed)
            and amt_d <= ZERO
            and not is_bonus_credit(new_detail)
        ):
            # An edit that turns the amount/fees to zero means cost unknown unless the user
            # explicitly says it is known (#165). For a custom asset, entering 0 says nothing
            # was paid and is a known cost of 0. Edits that leave an
            # already-known zero cost untouched keep it.
            new_cost_known = bool(
                instrument_kind == "custom"
                and ev_type
                in (
                    "BUY",
                    "OPENING_LOT",
                    "SWITCH_IN",
                    "DIVIDEND_REINVEST",
                    "SGB_ISSUE",
                    "RSU_VEST",
                    "SEGREGATION",
                )
            )
        else:
            new_cost_known = old_facts.cost_known
        new_detail[COST_KNOWN_KEY] = new_cost_known
        if new_cost_known is False:
            new_detail.pop(USER_ENTERED_COST_KEY, None)
        elif not old_facts.cost_known or amt_changed:
            new_detail[USER_ENTERED_COST_KEY] = True
        if should_bind_units and display_added is not None:
            new_entered = _plain_decimal(display_added)
            if str(old_detail.get(ENTERED_FOR_UNITS_KEY)) != new_entered:
                new_detail[ENTERED_FOR_UNITS_KEY] = new_entered

    kept_acq = new_detail.get(ACQUIRED_ON_KEY) if ev_type in ACQUIRED_ON_EVENT_TYPES else None
    if kept_acq and not acq_on:
        # A purchase date entered earlier must still be on or before the (possibly new) trade date.
        try:
            kept_d = _parse_strict_date(str(kept_acq), "acquired_on")
        except ValueError:
            kept_d = None
        if kept_d is not None and kept_d > trade_d:
            raise ValueError(
                f"The purchase date ({kept_d.isoformat()}) can't be after the date the units were "
                "recorded; change or clear the purchase date too."
            )

    if instrument_kind == "nps":
        from chavanni.core.nps import validate_nps_scheme_change_events

        if old_detail.get("nps_charge") and ev_type != "TRANSFER_OUT":
            raise ValueError("An NPS charge must remain a TRANSFER_OUT.")
        validate_nps_scheme_change_events(
            [
                {
                    "event_type": ev_type,
                    "kind": "nps",
                    "price": _plain_decimal(px_d),
                    "amount": _plain_decimal(amt_d),
                    "fees": _plain_decimal(fees_d),
                    "detail": new_detail,
                }
            ]
        )

    now = datetime.now(UTC).isoformat()
    dkey = hashlib.sha256(f"EDIT|{row['id']}|{now}|{secrets.token_hex(6)}".encode()).hexdigest()[:32]

    with write_tx(conn):
        # Double-check inside write lock that it wasn't concurrently reversed
        still_active = conn.execute(
            """
            SELECT * FROM ledger_events le
            WHERE le.id = ? AND le.event_type != 'REVERSAL'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """,
            (event_id,),
        ).fetchone()
        if still_active is None:
            raise KeyError(f"Active event #{event_id} not found.")

        inst_id = int(still_active["instrument_id"])
        before_unmatched: dict[tuple[int, int, date], Decimal] | None = None
        if not confirm_shortfall:
            before_unmatched = unmatched_units_by_key(conn, [inst_id])

        _append_user_reversal(conn, still_active, now=now, reason="Edited by user", user_edited=True)
        if origin is None:
            sent = {
                "event_type": event_type,
                "trade_date": trade_date,
                "quantity": quantity,
                "price": price,
                "amount": amount,
                "fees": fees,
                "cost_known": cost_known,
                "acquired_on": acquired_on,
                "display_units": (
                    _plain_decimal(display_added)
                    if display_added is not None and display_added > ZERO
                    else None
                ),
                "employee_amount": employee_amount,
                "employer_amount": employer_amount,
                "voluntary_amount": voluntary_amount,
                "taxable_corpus": taxable_corpus,
                "foreign_tax_withheld": foreign_tax_withheld,
                "dividend_tax_date": dividend_tax_date,
                "dividend_tax_country": dividend_tax_country,
                "vested_shares": vested_shares,
                "withheld_shares": withheld_shares,
                "salary_tax_withheld": salary_tax_withheld,
                "employer_tax_inr_per_share": employer_tax_inr_per_share,
                "rsu_vest_key": rsu_vest_key,
                "linked_vest_key": linked_vest_key,
                "grant_number": grant_number,
                "vest_date": vest_date,
            }
            origin = f"e{record_row_action(conn, 'edit', still_active, meta=action_metadata, **{k: v for k, v in sent.items() if v is not None})}"
        from chavanni.core.ledger.models import validate_event_currency_and_detail

        inst_ccy_row = conn.execute(
            "SELECT kind, currency FROM instruments WHERE id = ?",
            (int(row["instrument_id"]),),
        ).fetchone()
        if inst_ccy_row is not None:
            validate_event_currency_and_detail(
                event_currency=str(row["currency"] or "INR"),
                instrument_currency=str(inst_ccy_row["currency"] or "INR"),
                instrument_kind=str(inst_ccy_row["kind"] or ""),
                detail=new_detail,
            )
        cur = conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, related_event_id,
                source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at, origin
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual_edit', ?, ?, 0, ?, ?, ?)
            """,
            (
                ev_type,
                row["account_id"],
                row["instrument_id"],
                trade_d.isoformat(),
                trade_d.isoformat(),
                _plain_decimal(qty_d),
                _plain_decimal(px_d),
                _plain_decimal(amt_d),
                _plain_decimal(fees_d),
                row["currency"],
                int(row["id"]),
                row["import_file_id"],
                dkey,
                json.dumps(new_detail),
                now,
                origin,
            ),
        )
        new_id = int(cur.lastrowid)
        if before_unmatched is not None:
            check_new_shortfalls(conn, [inst_id], before_unmatched)

    facts = (
        acquisition_facts(ev_type, new_detail, amt_d, fees_d)
        if ev_type in ACQUISITION_EVENT_TYPES
        else KNOWN
    )
    return _event_result(
        row,
        event_id=new_id,
        ev_type=ev_type,
        trade_d=trade_d,
        qty_d=qty_d,
        px_d=px_d,
        amt_d=amt_d,
        fees_d=fees_d,
        source_kind="manual_edit",
        detail=new_detail,
        facts=facts,
    )

def list_ignored_instruments(conn: sqlite3.Connection) -> list[dict[str, object]]:
    """Return user-ignored instruments skipped during future statement imports."""
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?",
        (IGNORED_INSTRUMENTS_KEY,),
    ).fetchone()
    if row is None or not row["value"]:
        return []
    try:
        parsed = json.loads(str(row["value"]))
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    out: list[dict[str, object]] = []
    for item in parsed:
        if not isinstance(item, dict) or "instrument_id" not in item:
            continue
        out.append(
            {
                "instrument_id": int(item["instrument_id"]),
                "isin": str(item["isin"]) if item.get("isin") else None,
                "amfi_code": str(item["amfi_code"]) if item.get("amfi_code") else None,
                "ticker": str(item["ticker"]) if item.get("ticker") else None,
                "kind": str(item.get("kind") or "unknown"),
                "name": str(item.get("name") or f"Instrument #{item['instrument_id']}"),
                "ignored_at": str(item.get("ignored_at") or ""),
            }
        )
    return out


def _save_ignored_instruments(
    conn: sqlite3.Connection,
    items: list[dict[str, object]],
    *,
    now: str,
) -> None:
    conn.execute(
        """
        INSERT INTO app_settings (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (IGNORED_INSTRUMENTS_KEY, json.dumps(items), now),
    )


def add_ignored_instrument_in_tx(
    conn: sqlite3.Connection,
    inst_row: sqlite3.Row,
    *,
    now: str,
) -> dict[str, object]:
    """Ensure `inst_row` is recorded in ignored_instruments inside an active write tx."""
    items = list_ignored_instruments(conn)
    inst_id = int(inst_row["id"])
    isin = str(inst_row["isin"]).upper() if inst_row["isin"] else None
    for existing in items:
        if int(existing["instrument_id"]) == inst_id or (
            isin and existing.get("isin") and str(existing["isin"]).upper() == isin
        ):
            return existing
    entry: dict[str, object] = {
        "instrument_id": inst_id,
        "isin": isin,
        "amfi_code": str(inst_row["amfi_code"]) if inst_row["amfi_code"] else None,
        "ticker": str(inst_row["ticker"]).upper() if inst_row["ticker"] else None,
        "kind": str(inst_row["kind"]),
        "name": str(inst_row["name"]),
        "ignored_at": now,
    }
    items.append(entry)
    _save_ignored_instruments(conn, items, now=now)
    return entry


def remove_ignored_instrument(conn: sqlite3.Connection, instrument_id: int) -> bool:
    """Remove an instrument from the ignore list so future imports accept it again."""
    items = list_ignored_instruments(conn)
    kept = [it for it in items if int(it["instrument_id"]) != instrument_id]
    if len(kept) == len(items):
        return False
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        _save_ignored_instruments(conn, kept, now=now)
    return True


def match_ignored_instrument(
    ignored: list[dict[str, object]],
    *,
    existing_instrument_id: int | None,
    isin: str | None,
    amfi_code: str | None,
    ticker: str | None,
    kind: str | None,
) -> dict[str, object] | None:
    """Match a parsed or DB instrument against the ignored_instruments list."""
    if not ignored:
        return None
    clean_isin = isin.strip().upper() if isin and isin.strip() else None
    clean_amfi = amfi_code.strip() if amfi_code and amfi_code.strip() else None
    clean_ticker = ticker.strip().upper() if ticker and ticker.strip() else None
    clean_kind = kind.strip().lower() if kind and kind.strip() else None

    for item in ignored:
        if existing_instrument_id is not None and int(item["instrument_id"]) == existing_instrument_id:
            return item
        if clean_isin and item.get("isin") and str(item["isin"]).strip().upper() == clean_isin:
            return item
        if clean_amfi and item.get("amfi_code") and str(item["amfi_code"]).strip() == clean_amfi:
            return item
        if (
            clean_ticker
            and clean_kind
            and item.get("ticker")
            and str(item["ticker"]).strip().upper() == clean_ticker
            and str(item.get("kind") or "").strip().lower() == clean_kind
        ):
            return item
    return None


def remove_instrument_events(
    conn: sqlite3.Connection,
    instrument_id: int,
    *,
    pan: str | None = None,
    ignore_future_imports: bool = True,
    clear_snapshots: bool = True,
    record: bool = True,
) -> dict[str, object]:
    """Reverse all active events for an instrument and optionally clear snapshots & ignore future imports.

    The removal is saved as a user action (`record`), except where an undo does it again.
    """
    inst_row = conn.execute("SELECT * FROM instruments WHERE id = ?", (instrument_id,)).fetchone()
    if inst_row is None:
        raise KeyError(f"Instrument #{instrument_id} not found.")

    clean_pan = pan.strip().upper() if pan and pan.strip() else None
    now = datetime.now(UTC).isoformat()
    reversed_count = 0
    cleared_snapshots = 0

    group = instrument_group_ids(conn, int(inst_row["id"]))
    group_marks = ",".join("?" for _ in group)
    active_events = conn.execute(
        f"""
        SELECT 1 FROM ledger_events le
        WHERE le.instrument_id IN ({group_marks})
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        LIMIT 1
        """,
        group,
    ).fetchone()
    if active_events is None:
        merged = conn.execute(
            f"""
            SELECT action_kind FROM corporate_actions
            WHERE retired_at IS NULL AND action_kind IN ('MERGER', 'DEMERGER')
              AND new_instrument_id IN ({group_marks})
            ORDER BY id DESC LIMIT 1
            """,
            group,
        ).fetchone()
        if merged is not None:
            word = str(merged["action_kind"]).lower()
            raise ValueError(
                f"This holding exists only through a {word}. Delete the {word} first to remove it."
            )

    with write_tx(conn):
        if clean_pan:
            base_rows = conn.execute(
                f"""
                SELECT le.* FROM ledger_events le
                JOIN accounts a ON a.id = le.account_id
                WHERE le.instrument_id IN ({group_marks}) AND a.owner_pan = ?
                  AND le.event_type != 'REVERSAL'
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                ORDER BY le.id ASC
                """,
                (*group, clean_pan),
            ).fetchall()
        else:
            base_rows = conn.execute(
                f"""
                SELECT le.* FROM ledger_events le
                WHERE le.instrument_id IN ({group_marks})
                  AND le.event_type != 'REVERSAL'
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                ORDER BY le.id ASC
                """,
                group,
            ).fetchall()
        base_ids = [int(r["id"]) for r in base_rows]
        expanded_rows, _change_ids = _expanded_change_deletion(conn, base_ids)
        if expanded_rows:
            rows = list(expanded_rows)
            seen = {int(r["id"]) for r in rows}
            for r in base_rows:
                if int(r["id"]) not in seen:
                    rows.append(r)
                    seen.add(int(r["id"]))
            rows.sort(key=lambda r: int(r["id"]))
        else:
            rows = list(base_rows)

        # An undo does the removal again at this point of the history, whichever rows exist then.
        if record:
            record_user_action(
                conn,
                "remove",
                int(inst_row["id"]),
                {"pan": clean_pan, "clear_snapshots": clear_snapshots},
            )
        for r in rows:
            _append_user_reversal(conn, r, now=now, reason="Removed instrument", user_deleted=True)
            reversed_count += 1

        if clear_snapshots:
            if clean_pan:
                cur_snap = conn.execute(
                    f"""
                    DELETE FROM statement_snapshots
                    WHERE instrument_id IN ({group_marks})
                      AND account_id IN (SELECT id FROM accounts WHERE owner_pan = ?)
                    """,
                    (*group, clean_pan),
                )
            else:
                cur_snap = conn.execute(
                    f"DELETE FROM statement_snapshots WHERE instrument_id IN ({group_marks})",
                    group,
                )
            cleared_snapshots = cur_snap.rowcount

        if ignore_future_imports:
            for gid in group:
                row = conn.execute(
                    "SELECT * FROM instruments WHERE id = ?", (gid,)
                ).fetchone()
                if row is not None:
                    add_ignored_instrument_in_tx(conn, row, now=now)

    return {
        "instrument_id": int(inst_row["id"]),
        "instrument_name": str(inst_row["name"]),
        "reversed_events": reversed_count,
        "cleared_snapshots": cleared_snapshots,
        "ignored": ignore_future_imports,
    }
