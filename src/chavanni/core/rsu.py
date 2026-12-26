"""RSU vest and sell-to-cover linking, validation, and shortage helpers."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from chavanni.core.ledger.models import (
    EMPLOYEE_COST_EMPLOYER_VALUE,
    EMPLOYEE_COST_MONTH_END,
    EMPLOYEE_COST_UNKNOWN,
    normalize_currency,
)
from chavanni.core.ledger.quality import UNMATCHED_FOREIGN_SALE_NOTE, UNMATCHED_SALE_NOTE

ZERO = Decimal("0")

RSU_VEST_KEY = "rsu_vest_key"
RSU_LINKED_VEST_KEY = "linked_vest_key"
RSU_VESTED_SHARES_KEY = "vested_shares"
RSU_WITHHELD_SHARES_KEY = "withheld_shares"
RSU_SALARY_TAX_WITHHELD_KEY = "salary_tax_withheld"
RSU_EMPLOYER_TAX_INR_KEY = "employer_tax_inr_per_share"
RSU_GRANT_NUMBER_KEY = "grant_number"
RSU_VEST_DATE_KEY = "vest_date"
RSU_VEST_PERIOD_KEY = "vest_period"

RSU_VEST_ONLY_DETAIL_KEYS: frozenset[str] = frozenset(
    {
        RSU_VEST_KEY,
        RSU_VESTED_SHARES_KEY,
        RSU_WITHHELD_SHARES_KEY,
        RSU_SALARY_TAX_WITHHELD_KEY,
        RSU_EMPLOYER_TAX_INR_KEY,
        RSU_VEST_PERIOD_KEY,
    }
)
RSU_SHARED_DETAIL_KEYS: frozenset[str] = frozenset({RSU_GRANT_NUMBER_KEY, RSU_VEST_DATE_KEY})
RSU_ALL_DETAIL_KEYS: frozenset[str] = (
    RSU_VEST_ONLY_DETAIL_KEYS | RSU_SHARED_DETAIL_KEYS | frozenset({RSU_LINKED_VEST_KEY})
)

# Written by the E*TRADE import on an ESPP purchase, and kept when the purchase is edited.
STOCK_PLAN_KEY = "plan_type"
ESPP_MARKET_VALUE_KEY = "purchase_date_fmv"
ESPP_PRICE_PAID_KEY = "purchase_price"
ESPP_VALUE_NEEDED_NOTE = (
    "This ESPP purchase has no market value. Enter the full market value per share, in rupees, "
    "that your employer used for salary tax."
)

# Written by the Schwab Equity Awards import on a sale: the vests it names as the shares sold. It is
# kept as evidence and to ask for missing vests; which purchases a sale uses is still first-in,
# first-out.
SOLD_AWARD_LOTS_KEY = "schwab_lots"
SCHWAB_AWARDS_KIND = "schwab_awards_transactions"
SCHWAB_BROKERAGE_KIND = "schwab_brokerage"
WHERE_SCHWAB_VESTS_ARE = (
    "Schwab's Equity Details report lists your vests, with share counts and prices after any later "
    "split. To enter many at once, use the Chavanni CSV template in Inbox → Import: RSU_VEST rows "
    "in USD, with account EQUITY-AWARDS and institution Charles Schwab."
)

UNMATCHED_REASON_VEST_MISSING = "linked_vest_missing"
UNMATCHED_REASON_VEST_SHORTAGE = "linked_vest_shortage"
UNMATCHED_REASON_VEST_AFTER_COVER = "linked_vest_after_cover"
UNMATCHED_REASON_VEST_AMBIGUOUS = "linked_vest_ambiguous"

LINKED_VEST_MISSING_NOTE = (
    "Linked RSU vest is not recorded yet. Add the vest or import Benefit History "
    "so this cover sale can match its lot."
)
LINKED_VEST_SHORTAGE_NOTE = (
    "Linked RSU vest does not have enough remaining shares for this cover sale; "
    "older lots were not used."
)
LINKED_VEST_AFTER_COVER_NOTE = (
    "Linked RSU vest is dated after this cover sale; check the vest and sale dates."
)
LINKED_VEST_AMBIGUOUS_NOTE = (
    "Multiple RSU vests on different dates share this vest key; give each vest date its own key."
)


def _clean_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_dec(value: object, label: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a valid number.")
    text = str(value).strip() if value is not None else ""
    if not text:
        raise ValueError(f"{label} must be a valid number.")
    if "_" in text or "e" in text.lower():
        raise ValueError(f"{label} must be a plain decimal number.")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a valid number.") from exc
    if not dec.is_finite():
        raise ValueError(f"{label} must be finite.")
    return dec


def _format_plain_decimal(value: Decimal) -> str:
    norm = value.normalize()
    text = format(norm, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def employee_cost_basis(event_type: str, detail: Mapping[str, Any] | None) -> str | None:
    """How an RSU vest or ESPP purchase is valued for tax, or None for any other event.

    A purchase is an employee purchase when it carries the employer's rupee value or came from a
    stock-plan file. See docs/tax-rules.md#foreign-shares-and-dividends
    """
    if not isinstance(detail, Mapping) or event_type not in ("RSU_VEST", "BUY"):
        return None
    if detail.get(RSU_EMPLOYER_TAX_INR_KEY) not in (None, ""):
        return EMPLOYEE_COST_EMPLOYER_VALUE
    if event_type == "RSU_VEST":
        return EMPLOYEE_COST_MONTH_END
    if not is_espp_detail(detail):
        return None
    try:
        market_value = Decimal(str(detail.get(ESPP_MARKET_VALUE_KEY) or "0"))
    except InvalidOperation:
        market_value = ZERO
    return EMPLOYEE_COST_MONTH_END if market_value > ZERO else EMPLOYEE_COST_UNKNOWN


def takes_employer_value(event_type: str, currency: str | None) -> bool:
    return event_type == "RSU_VEST" or (
        event_type == "BUY" and normalize_currency(currency) != "INR"
    )


def is_espp_detail(detail: Mapping[str, Any] | None) -> bool:
    return isinstance(detail, Mapping) and detail.get(STOCK_PLAN_KEY) == "ESPP"


def rsu_vest_key(detail: Mapping[str, Any] | None) -> str | None:
    """Stable source key identifying an RSU vest lot."""
    if not isinstance(detail, Mapping):
        return None
    return _clean_text(detail.get(RSU_VEST_KEY))


def rsu_linked_vest_key(detail: Mapping[str, Any] | None) -> str | None:
    """Stable source key of the RSU vest targeted by a sell-to-cover SELL."""
    if not isinstance(detail, Mapping):
        return None
    return _clean_text(detail.get(RSU_LINKED_VEST_KEY))


def new_manual_rsu_vest_key() -> str:
    """Fresh stable source key for a hand-entered RSU vest."""
    from chavanni.core.log_redaction import redact_text

    while True:
        candidate = f"rsu:{uuid.uuid4().hex}"
        if redact_text(candidate) == candidate:
            return candidate


def unmatched_cause_note(reason: str | None, *, foreign: bool = False) -> str:
    """User-facing explanation for an unmatched disposal or linked cover-sale shortage."""
    if reason == UNMATCHED_REASON_VEST_MISSING:
        return LINKED_VEST_MISSING_NOTE
    if reason == UNMATCHED_REASON_VEST_SHORTAGE:
        return LINKED_VEST_SHORTAGE_NOTE
    if reason == UNMATCHED_REASON_VEST_AFTER_COVER:
        return LINKED_VEST_AFTER_COVER_NOTE
    if reason == UNMATCHED_REASON_VEST_AMBIGUOUS:
        return LINKED_VEST_AMBIGUOUS_NOTE
    return UNMATCHED_FOREIGN_SALE_NOTE if foreign else UNMATCHED_SALE_NOTE


@dataclass(frozen=True, slots=True)
class AwardLot:
    """Shares of one vest that the broker's file says a sale sold."""

    grant: str
    vested: date
    price: Decimal
    units: Decimal

    def __str__(self) -> str:
        price = _format_plain_decimal(self.price)
        if len(price.partition(".")[2]) < 2:
            price = f"{self.price:.2f}"
        return (
            f"{_format_plain_decimal(self.units)} shares of award {self.grant}, vested "
            f"{self.vested.isoformat()} at ${price}"
        )


def sold_award_lots(detail: Mapping[str, Any] | None) -> tuple[AwardLot, ...]:
    """The vests a sale's file names, one entry for each vest and price."""
    rows = detail.get(SOLD_AWARD_LOTS_KEY) if isinstance(detail, Mapping) else None
    found: dict[tuple[str, date, Decimal], AwardLot] = {}
    for row in rows if isinstance(rows, list) else ():
        lot = AwardLot(
            str(row["grant"]),
            date.fromisoformat(row["vest_date"]),
            Decimal(row["vest_price"]),
            Decimal(row["shares"]),
        )
        key = (lot.grant, lot.vested, lot.price)
        old = found.get(key)
        found[key] = lot if old is None else replace(lot, units=old.units + lot.units)
    return tuple(found.values())


def add_vests_request(symbol: str, lots: Iterable[AwardLot], *, known_missing: bool = True) -> str:
    """Asks for the vests behind an award sale, in the preview and wherever the sale shows."""
    lots = tuple(lots)
    one = len({(lot.grant, lot.vested) for lot in lots}) == 1
    add = (
        ("Add that vest as an RSU vest." if one else "Add each of those vests as an RSU vest.")
        if known_missing
        else "If that vest isn't in Chavanni yet, add it as an RSU vest."
        if one
        else "Add each of those vests that isn't in Chavanni yet as an RSU vest."
    )
    return (
        f"Schwab says it sold {'; '.join(str(lot) for lot in lots)}. {add} Enter all the shares you "
        f"received, after tax withholding, not only those sold. If {symbol} split after "
        f"{'the vest' if one else 'a vest'}, enter the share count and price from before the split, "
        "and record the split too."
    )


def check_vests_note(symbols: Iterable[str]) -> str:
    """Shown wherever Schwab's awards rows are used: nothing in them shows a vest nobody sold."""
    names = ", ".join(sorted(set(symbols)))
    return (
        "Schwab's transactions files aren't a full list of your vests, so check that every "
        f"{names} vest is entered. {WHERE_SCHWAB_VESTS_ARE}"
    )


def validate_rsu_detail(
    *,
    event_type: str,
    quantity: Decimal,
    detail: Mapping[str, Any] | None,
    price: Decimal | None = None,
    amount: Decimal | None = None,
    currency: str = "INR",
) -> dict[str, Any]:
    """Validate and normalize RSU vest / cover-sale detail keys.

    A foreign BUY also takes the employer's rupee value: it may be an employee purchase.

    Returns a normalized dict of the RSU keys present (omitting None/blank ones).
    Raises ValueError on invalid combinations or malformed numbers/dates.
    """
    if not isinstance(detail, Mapping):
        return {}
    etype = str(event_type or "").strip().upper()
    out: dict[str, Any] = {}

    vkey = _clean_text(detail.get(RSU_VEST_KEY))
    lkey = _clean_text(detail.get(RSU_LINKED_VEST_KEY))
    raw_vested = detail.get(RSU_VESTED_SHARES_KEY)
    raw_withheld = detail.get(RSU_WITHHELD_SHARES_KEY)
    raw_salary_tax = detail.get(RSU_SALARY_TAX_WITHHELD_KEY)
    raw_emp_inr = detail.get(RSU_EMPLOYER_TAX_INR_KEY)
    grant_no = _clean_text(detail.get(RSU_GRANT_NUMBER_KEY))
    raw_vest_date = _clean_text(detail.get(RSU_VEST_DATE_KEY))
    vest_period = _clean_text(detail.get(RSU_VEST_PERIOD_KEY))

    if lkey is not None:
        if etype != "SELL":
            raise ValueError("linked_vest_key is only supported on SELL events.")
        if len(lkey) > 120:
            raise ValueError("linked_vest_key is too long.")
        if (price is not None and price <= ZERO) or (amount is not None and amount <= ZERO):
            raise ValueError("Cover sale price and proceeds must be greater than zero.")
        out[RSU_LINKED_VEST_KEY] = lkey

    if vkey is not None:
        if etype != "RSU_VEST":
            raise ValueError("rsu_vest_key is only supported on RSU_VEST events.")
        if len(vkey) > 120:
            raise ValueError("rsu_vest_key is too long.")
        out[RSU_VEST_KEY] = vkey

    if grant_no is not None:
        if etype not in ("RSU_VEST", "SELL"):
            raise ValueError("grant_number is only supported on RSU_VEST and SELL events.")
        if len(grant_no) > 80:
            raise ValueError("grant_number is too long.")
        out[RSU_GRANT_NUMBER_KEY] = grant_no

    if raw_vest_date is not None:
        if etype not in ("RSU_VEST", "SELL"):
            raise ValueError("vest_date is only supported on RSU_VEST and SELL events.")
        try:
            parsed_vd = date.fromisoformat(raw_vest_date[:10])
        except ValueError as exc:
            raise ValueError("vest_date must be an ISO date (YYYY-MM-DD).") from exc
        if len(raw_vest_date) != 10:
            raise ValueError("vest_date must be an ISO date (YYYY-MM-DD).")
        out[RSU_VEST_DATE_KEY] = parsed_vd.isoformat()

    if vest_period is not None:
        if etype != "RSU_VEST":
            raise ValueError("vest_period is only supported on RSU_VEST events.")
        if len(vest_period) > 40:
            raise ValueError("vest_period is too long.")
        out[RSU_VEST_PERIOD_KEY] = vest_period

    has_vested = raw_vested not in (None, "")
    has_withheld = raw_withheld not in (None, "")
    has_salary_tax = raw_salary_tax not in (None, "")
    has_emp_inr = raw_emp_inr not in (None, "")

    if etype != "RSU_VEST" and (has_vested or has_withheld or has_salary_tax):
        raise ValueError(
            "vested_shares, withheld_shares and salary_tax_withheld are only supported on "
            "RSU_VEST events."
        )
    if has_emp_inr and not takes_employer_value(etype, currency):
        raise ValueError(
            "employer_tax_inr_per_share is only supported on RSU_VEST events and on BUY events "
            "in a foreign currency."
        )

    vested_dec: Decimal | None = None
    withheld_dec: Decimal | None = None
    if has_vested:
        vested_dec = _parse_dec(raw_vested, "vested_shares")
        if vested_dec <= ZERO:
            raise ValueError("vested_shares must be greater than zero.")
    if has_withheld:
        withheld_dec = _parse_dec(raw_withheld, "withheld_shares")
        if withheld_dec < ZERO:
            raise ValueError("withheld_shares cannot be negative.")

    qty_abs = abs(quantity)
    if vested_dec is not None and withheld_dec is not None:
        expected_net = vested_dec - withheld_dec
        if expected_net <= ZERO:
            raise ValueError(
                "withheld_shares must be less than vested_shares so at least some shares are received."
            )
        if abs(expected_net - qty_abs) > Decimal("0.000001"):
            raise ValueError(
                f"RSU vest quantity ({_format_plain_decimal(qty_abs)}) must equal "
                f"vested_shares ({_format_plain_decimal(vested_dec)}) minus "
                f"withheld_shares ({_format_plain_decimal(withheld_dec)})."
            )
        out[RSU_VESTED_SHARES_KEY] = _format_plain_decimal(vested_dec)
        if withheld_dec > ZERO:
            out[RSU_WITHHELD_SHARES_KEY] = _format_plain_decimal(withheld_dec)
    elif withheld_dec is not None:
        if withheld_dec > ZERO:
            derived_vested = qty_abs + withheld_dec
            out[RSU_VESTED_SHARES_KEY] = _format_plain_decimal(derived_vested)
            out[RSU_WITHHELD_SHARES_KEY] = _format_plain_decimal(withheld_dec)
    elif vested_dec is not None:
        if vested_dec < qty_abs - Decimal("0.000001"):
            raise ValueError("vested_shares cannot be less than shares received (quantity).")
        derived_withheld = vested_dec - qty_abs
        out[RSU_VESTED_SHARES_KEY] = _format_plain_decimal(vested_dec)
        if derived_withheld > Decimal("0.000001"):
            out[RSU_WITHHELD_SHARES_KEY] = _format_plain_decimal(derived_withheld)

    if has_salary_tax:
        tax_dec = _parse_dec(raw_salary_tax, "salary_tax_withheld")
        if tax_dec < ZERO:
            raise ValueError("salary_tax_withheld cannot be negative.")
        if tax_dec > ZERO:
            out[RSU_SALARY_TAX_WITHHELD_KEY] = _format_plain_decimal(tax_dec)

    if has_emp_inr:
        emp_dec = _parse_dec(raw_emp_inr, "employer_tax_inr_per_share")
        if emp_dec <= ZERO:
            raise ValueError("employer_tax_inr_per_share must be greater than zero.")
        out[RSU_EMPLOYER_TAX_INR_KEY] = _format_plain_decimal(emp_dec)

    return out


def _parse_detail_json(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _owner_pan_for_account(conn: sqlite3.Connection, account_id: int) -> str | None:
    row = conn.execute("SELECT owner_pan FROM accounts WHERE id = ?", (int(account_id),)).fetchone()
    if row is None or not row["owner_pan"]:
        return None
    return str(row["owner_pan"]).strip().upper() or None


def _related_instrument_ids(conn: sqlite3.Connection, instrument_id: int) -> list[int]:
    """Instrument IDs linked via ISIN changes, mergers, or demergers (active corporate actions)."""
    from chavanni.core.ledger.isin_history import instrument_group_ids

    seen: set[int] = set(instrument_group_ids(conn, int(instrument_id))) | {int(instrument_id)}
    frontier = list(seen)
    while frontier:
        marks = ",".join("?" for _ in frontier)
        rows = conn.execute(
            f"""
            SELECT instrument_id, new_instrument_id
            FROM corporate_actions
            WHERE retired_at IS NULL
              AND new_instrument_id IS NOT NULL
              AND action_kind IN ('MERGER', 'DEMERGER', 'ISIN_CHANGE')
              AND (instrument_id IN ({marks}) OR new_instrument_id IN ({marks}))
            """,
            (*frontier, *frontier),
        ).fetchall()
        next_frontier: list[int] = []
        for r in rows:
            for cid in (int(r["instrument_id"]), int(r["new_instrument_id"])):
                if cid not in seen:
                    for gid in set(instrument_group_ids(conn, cid)) | {cid}:
                        if gid not in seen:
                            seen.add(gid)
                            next_frontier.append(gid)
        frontier = next_frontier
    return sorted(seen)


def active_linked_cover_sales(
    conn: sqlite3.Connection,
    *,
    instrument_id: int,
    vest_key: str,
    owner_pan: str | None = None,
    account_id: int | None = None,
) -> list[sqlite3.Row]:
    """All active SELL rows in the instrument's group for the same owner linked to `vest_key`."""
    clean_key = _clean_text(vest_key)
    if not clean_key:
        return []
    resolved_pan = (
        str(owner_pan).strip().upper()
        if owner_pan is not None and str(owner_pan).strip()
        else (_owner_pan_for_account(conn, account_id) if account_id is not None else None)
    )
    group = _related_instrument_ids(conn, int(instrument_id))
    marks = ",".join("?" for _ in group)
    rows = conn.execute(
        f"""
        SELECT le.*
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.instrument_id IN ({marks})
          AND le.event_type = 'SELL'
          AND COALESCE(UPPER(TRIM(a.owner_pan)), '') = COALESCE(?, '')
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.trade_date, le.id
        """,
        (*group, resolved_pan or ""),
    ).fetchall()
    return [
        r
        for r in rows
        if rsu_linked_vest_key(_parse_detail_json(r["detail"])) == clean_key
    ]


def active_vests_for_key(
    conn: sqlite3.Connection,
    *,
    instrument_id: int,
    vest_key: str,
    owner_pan: str | None = None,
    account_id: int | None = None,
    exclude_event_ids: set[int] | None = None,
) -> list[sqlite3.Row]:
    """All active RSU_VEST rows in the instrument's group for the same owner matching `vest_key`."""
    clean_key = _clean_text(vest_key)
    if not clean_key:
        return []
    resolved_pan = (
        str(owner_pan).strip().upper()
        if owner_pan is not None and str(owner_pan).strip()
        else (_owner_pan_for_account(conn, account_id) if account_id is not None else None)
    )
    group = _related_instrument_ids(conn, int(instrument_id))
    marks = ",".join("?" for _ in group)
    rows = conn.execute(
        f"""
        SELECT le.*
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.instrument_id IN ({marks})
          AND le.event_type = 'RSU_VEST'
          AND COALESCE(UPPER(TRIM(a.owner_pan)), '') = COALESCE(?, '')
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.trade_date, le.id
        """,
        (*group, resolved_pan or ""),
    ).fetchall()
    excluded = exclude_event_ids or set()
    return [
        r
        for r in rows
        if int(r["id"]) not in excluded
        and rsu_vest_key(_parse_detail_json(r["detail"])) == clean_key
    ]


def active_vest_for_key(
    conn: sqlite3.Connection,
    *,
    instrument_id: int,
    vest_key: str,
    owner_pan: str | None = None,
    account_id: int | None = None,
) -> sqlite3.Row | None:
    """Earliest active RSU_VEST row in the instrument's group for the same owner matching `vest_key`."""
    matches = active_vests_for_key(
        conn,
        instrument_id=instrument_id,
        vest_key=vest_key,
        owner_pan=owner_pan,
        account_id=account_id,
    )
    return matches[0] if matches else None


def validate_rsu_cross_file_event(
    conn: sqlite3.Connection,
    *,
    instrument_id: int,
    owner_pan: str | None,
    event_type: str,
    trade_date: date,
    detail: Mapping[str, Any] | None,
    exclude_event_ids: set[int] | None = None,
) -> None:
    """Validate an incoming RSU_VEST or linked SELL against active ledger rows for the same
    owner and instrument group. Raises ValueError on cross-file conflicts."""
    if event_type == "SELL":
        lkey = rsu_linked_vest_key(detail)
        if not lkey:
            return
        target_vests = active_vests_for_key(
            conn,
            instrument_id=instrument_id,
            vest_key=lkey,
            owner_pan=owner_pan,
            exclude_event_ids=exclude_event_ids,
        )
        for tv in target_vests:
            vest_d = date.fromisoformat(str(tv["trade_date"])[:10])
            if trade_date < vest_d:
                raise ValueError(
                    f"Cover sale on {trade_date.isoformat()} cannot be before its "
                    f"linked RSU vest on {vest_d.isoformat()}."
                )
            tv_det = _parse_detail_json(tv["detail"])
            if (
                tv_det.get(RSU_WITHHELD_SHARES_KEY) not in (None, "")
                and Decimal(str(tv_det[RSU_WITHHELD_SHARES_KEY])) > ZERO
            ):
                raise ValueError(
                    "Cannot import a linked cover sale for an RSU vest that already "
                    "uses shares withheld for tax."
                )
    elif event_type == "RSU_VEST":
        vkey = rsu_vest_key(detail)
        if not vkey:
            return
        existing_vests = active_vests_for_key(
            conn,
            instrument_id=instrument_id,
            vest_key=vkey,
            owner_pan=owner_pan,
            exclude_event_ids=exclude_event_ids,
        )
        for ev_row in existing_vests:
            if str(ev_row["trade_date"])[:10] != trade_date.isoformat():
                raise ValueError(
                    f"Another RSU vest on {str(ev_row['trade_date'])[:10]} already uses "
                    "this vest key. Give each vest date its own key."
                )
        excluded = exclude_event_ids or set()
        existing_covers = [
            c
            for c in active_linked_cover_sales(
                conn,
                instrument_id=instrument_id,
                vest_key=vkey,
                owner_pan=owner_pan,
            )
            if int(c["id"]) not in excluded
        ]
        if existing_covers:
            raw_wh = detail.get(RSU_WITHHELD_SHARES_KEY) if isinstance(detail, Mapping) else None
            if raw_wh not in (None, "") and Decimal(str(raw_wh)) > ZERO:
                raise ValueError(
                    "Cannot import an RSU vest with withheld shares when linked cover "
                    "sales already exist for that vest."
                )
            earliest_cover = min(
                date.fromisoformat(str(c["trade_date"])[:10]) for c in existing_covers
            )
            if trade_date > earliest_cover:
                raise ValueError(
                    f"RSU vest on {trade_date.isoformat()} cannot be after its linked "
                    f"cover sale on {earliest_cover.isoformat()}."
                )
