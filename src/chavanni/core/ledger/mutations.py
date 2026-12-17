"""Append-only ledger event edit/delete mutations and ignored-instrument management."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import ACQUISITION_EVENTS as ACQUISITION_EVENT_TYPES
from chavanni.core.ledger.models import ZERO
from chavanni.core.ledger.quality import (
    ACQUIRED_KNOWN_KEY,
    ACQUIRED_ON_KEY,
    COST_KNOWN_KEY,
    KNOWN,
    AcquisitionFacts,
    acquisition_facts,
)

IGNORED_INSTRUMENTS_KEY = "ignored_instruments"
ALLOWED_EDIT_EVENT_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SELL",
        "SWITCH_IN",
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
    }
)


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


def delete_events(
    conn: sqlite3.Connection,
    event_ids: list[int],
    *,
    reason: str = "Deleted by user",
) -> int:
    """Append REVERSAL events for the specified active event IDs (idempotent)."""
    clean_ids = sorted({int(eid) for eid in event_ids if int(eid) > 0})
    if not clean_ids:
        return 0

    placeholders = ",".join("?" for _ in clean_ids)
    now = datetime.now(UTC).isoformat()
    reversed_count = 0
    with write_tx(conn):
        rows = conn.execute(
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
        for r in rows:
            _append_user_reversal(conn, r, now=now, reason=reason, user_deleted=True)
            reversed_count += 1
    return reversed_count


# Acquisitions whose purchase date can differ from the trade date the statement recorded.
ACQUIRED_ON_EVENT_TYPES = frozenset({"OPENING_LOT", "TRANSFER_IN"})

# Plain decimal digits only for user-entered numbers; money is stored as text without an exponent.
_EXPONENT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)[eE][+-]?\d+$")


def _plain_decimal(value: Decimal) -> str:
    """Plain decimal text, never exponent notation such as 1E+5."""
    if value == ZERO:
        value = ZERO
    return format(value, "f")


def _stored_facts(conn: sqlite3.Connection, row: sqlite3.Row, detail: dict[str, object]) -> AcquisitionFacts:
    """Cost/date knowledge of a stored event, inferred the same way as the ledger engine."""
    if row["event_type"] not in ACQUISITION_EVENT_TYPES:
        return KNOWN
    stmt_vals: tuple[Decimal, ...] = ()
    if row["event_type"] == "OPENING_LOT" and COST_KNOWN_KEY not in detail and row["import_file_id"] is not None:
        snaps = conn.execute(
            """
            SELECT s.reported_value FROM statement_snapshots s
            JOIN import_files f ON f.id = s.import_file_id
            WHERE s.import_file_id = ? AND s.account_id = ? AND s.instrument_id = ? AND s.as_of = ?
              AND f.status = 'committed' AND s.reported_value IS NOT NULL
            """,
            (row["import_file_id"], row["account_id"], row["instrument_id"], row["trade_date"]),
        ).fetchall()
        stmt_vals = tuple(Decimal(r["reported_value"]) for r in snaps)
    kind = conn.execute("SELECT kind FROM instruments WHERE id = ?", (row["instrument_id"],)).fetchone()
    return acquisition_facts(
        str(row["event_type"]),
        detail,
        Decimal(row["amount"]),
        Decimal(row["fees"]),
        statement_values=stmt_vals,
        instrument_kind=str(kind["kind"]) if kind is not None else None,
    )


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
) -> dict[str, object]:
    """Reverse an active event and append a corrected replacement row atomically.

    A field left as None keeps the event's current value. If `amount` or `quantity` changes and
    `price` is not given, the price becomes amount / quantity so quantity x price = amount.

    Amounts and quantities must be finite plain decimal numbers (no exponents), and the trade date
    cannot be after today in IST. The stored text is always plain decimal notation.

    Cost and purchase-date knowledge (core/ledger/quality.py) carries over unless set here:
    `cost_known=True` says the amount and fees are what was paid; `acquired_on` (YYYY-MM-DD) is the
    real purchase date of an opening balance or transfer, kept apart from the trade date the
    statement recorded; an empty `acquired_on` clears it again.
    """
    row = conn.execute(
        """
        SELECT le.*, a.institution, a.external_id, a.owner_pan, i.name AS instrument_name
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

    ev_type = (event_type if event_type is not None else str(row["event_type"])).strip().upper()
    if ev_type not in ALLOWED_EDIT_EVENT_TYPES:
        raise ValueError(f"Unsupported event_type '{event_type}'.")
    try:
        trade_d = date.fromisoformat((trade_date if trade_date is not None else str(row["trade_date"])).strip())
    except ValueError as exc:
        raise ValueError("trade_date must be YYYY-MM-DD.") from exc
    if trade_d > today_ist():
        raise ValueError("The trade date can't be after today.")

    def _num(fld_name: str, given: str | None, stored: object, *, blank: str | None = None) -> Decimal:
        text = str(given if given is not None else stored).strip()
        if given is not None:
            if "," in text:
                raise ValueError(f"Write the {fld_name} without commas, e.g. 120000.50.")
            if _EXPONENT_RE.match(text):
                raise ValueError(
                    f"Write the {fld_name} in plain decimal notation, e.g. 120000.50, not an exponent."
                )
        try:
            val_d = Decimal(text or blank or "")
        except InvalidOperation as exc:
            raise ValueError(f"The {fld_name} must be a number, e.g. 120000.50.") from exc
        if not val_d.is_finite():
            raise ValueError(f"The {fld_name} must be a finite number.")
        if val_d < ZERO:
            raise ValueError(f"The {fld_name} can't be negative.")
        return val_d

    # Check each given number before the price is derived from them, so errors name the field sent.
    qty_d = _num("quantity", quantity, row["quantity"])
    amt_d = _num("amount", amount, row["amount"])
    fees_d = _num("fees", fees, row["fees"], blank="0")
    if price is not None:
        px_d = _num("price", price, row["price"])
    elif (amount is not None or quantity is not None) and qty_d > ZERO:
        px_d = (amt_d / qty_d).quantize(Decimal("0.0001"))
    else:
        px_d = _num("price", None, row["price"])

    try:
        old_detail = json.loads(row["detail"] or "{}")
        if not isinstance(old_detail, dict):
            old_detail = {}
    except json.JSONDecodeError:
        old_detail = {}
    new_detail: dict[str, object] = {**old_detail, "edited_from_event_id": int(row["id"])}

    acq_on = acquired_on.strip() if acquired_on is not None else None
    if acq_on:
        if ev_type not in ACQUIRED_ON_EVENT_TYPES:
            raise ValueError(
                "A separate purchase date applies only to opening balances and transfers in; "
                "change the trade date instead."
            )
        try:
            acq_d = date.fromisoformat(acq_on)
        except ValueError as exc:
            raise ValueError("acquired_on must be YYYY-MM-DD.") from exc
        if acq_d > trade_d:
            raise ValueError("The purchase date can't be after the date the units were recorded.")
    if ev_type in ACQUISITION_EVENT_TYPES:
        old_facts = _stored_facts(conn, row, old_detail)
        if cost_known and not old_facts.cost_known and amount is None:
            raise ValueError(
                "Send the amount you paid with cost_known: the recorded amount came from the statement "
                "and is not a cost."
            )
        if acq_on:
            new_detail[ACQUIRED_ON_KEY] = acq_on
            new_detail[ACQUIRED_KNOWN_KEY] = True
        elif acq_on == "":
            new_detail.pop(ACQUIRED_ON_KEY, None)
            new_detail[ACQUIRED_KNOWN_KEY] = False
        else:
            new_detail[ACQUIRED_KNOWN_KEY] = old_facts.acquired_known
        new_detail[COST_KNOWN_KEY] = cost_known if cost_known is not None else old_facts.cost_known
    elif cost_known is not None or acq_on is not None:
        raise ValueError("Cost and purchase date apply only to purchases, opening balances and transfers in.")
    kept_acq = new_detail.get(ACQUIRED_ON_KEY) if ev_type in ACQUIRED_ON_EVENT_TYPES else None
    if kept_acq and not acq_on:
        # A purchase date entered earlier must still be on or before the (possibly new) trade date.
        try:
            kept_d = date.fromisoformat(str(kept_acq))
        except ValueError:
            kept_d = None
        if kept_d is not None and kept_d > trade_d:
            raise ValueError(
                f"The purchase date ({kept_d.isoformat()}) can't be after the date the units were "
                "recorded; change or clear the purchase date too."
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

        _append_user_reversal(conn, still_active, now=now, reason="Edited by user", user_edited=True)
        cur = conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, related_event_id,
                source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual_edit', ?, ?, 0, ?, ?)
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
            ),
        )
        new_id = int(cur.lastrowid)

    facts = acquisition_facts(ev_type, new_detail, amt_d, fees_d) if ev_type in ACQUISITION_EVENT_TYPES else KNOWN
    return {
        "id": new_id,
        "trade_date": trade_d.isoformat(),
        "event_type": ev_type,
        "instrument_id": int(row["instrument_id"]),
        "instrument_name": str(row["instrument_name"]),
        "account_label": f"{row['institution']} · {row['external_id']}",
        "owner_pan": str(row["owner_pan"]) if row["owner_pan"] else None,
        "quantity": f"{qty_d:.4f}",
        "price": f"{px_d:.2f}",
        "amount": f"{amt_d:.2f}",
        "fees": f"{fees_d:.2f}",
        "source_kind": "manual_edit",
        "cost_known": facts.cost_known,
        "acquired_known": facts.acquired_known,
        "acquired_on": str(new_detail[ACQUIRED_ON_KEY]) if new_detail.get(ACQUIRED_ON_KEY) else None,
        "quality_reasons": list(facts.reasons),
        "quality_note": facts.note,
    }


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
) -> dict[str, object]:
    """Reverse all active events for an instrument and optionally clear snapshots & ignore future imports."""
    inst_row = conn.execute("SELECT * FROM instruments WHERE id = ?", (instrument_id,)).fetchone()
    if inst_row is None:
        raise KeyError(f"Instrument #{instrument_id} not found.")

    clean_pan = pan.strip().upper() if pan and pan.strip() else None
    now = datetime.now(UTC).isoformat()
    reversed_count = 0
    cleared_snapshots = 0

    with write_tx(conn):
        if clean_pan:
            rows = conn.execute(
                """
                SELECT le.* FROM ledger_events le
                JOIN accounts a ON a.id = le.account_id
                WHERE le.instrument_id = ? AND a.owner_pan = ?
                  AND le.event_type != 'REVERSAL'
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                ORDER BY le.id ASC
                """,
                (instrument_id, clean_pan),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT le.* FROM ledger_events le
                WHERE le.instrument_id = ?
                  AND le.event_type != 'REVERSAL'
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                ORDER BY le.id ASC
                """,
                (instrument_id,),
            ).fetchall()

        for r in rows:
            _append_user_reversal(conn, r, now=now, reason="Removed instrument", user_deleted=True)
            reversed_count += 1

        if clear_snapshots:
            if clean_pan:
                cur_snap = conn.execute(
                    """
                    DELETE FROM statement_snapshots
                    WHERE instrument_id = ?
                      AND account_id IN (SELECT id FROM accounts WHERE owner_pan = ?)
                    """,
                    (instrument_id, clean_pan),
                )
            else:
                cur_snap = conn.execute(
                    "DELETE FROM statement_snapshots WHERE instrument_id = ?",
                    (instrument_id,),
                )
            cleared_snapshots = cur_snap.rowcount

        if ignore_future_imports:
            add_ignored_instrument_in_tx(conn, inst_row, now=now)

    return {
        "instrument_id": int(inst_row["id"]),
        "instrument_name": str(inst_row["name"]),
        "reversed_events": reversed_count,
        "cleared_snapshots": cleared_snapshots,
        "ignored": ignore_future_imports,
    }
