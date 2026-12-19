"""Entering, listing, editing and deleting corporate actions, and previewing their effect (issue #25).

A corporate action (a bonus, a split, a demerger) is market-wide: it applies to every account that
held the instrument before its ex-date. This module owns the checks on what a user may enter, the
history of changes, and the preview. The effect itself is worked out by the replay in
`core/ledger/engine.py`; the preview runs that same replay on a copy of the ledger with the
action added, changed or removed, and writes nothing.

An edit never changes a row: it retires the row (`retired_reason = 'edited'`) and adds a new one
that names it in `replaces_id`. A delete retires the row (`'deleted'`). The ledger loads only
`retired_at IS NULL`, and the table's trigger stops an importer from bringing a retired action back.
See migration 003.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, DecimalException, InvalidOperation, localcontext
from typing import Any

from chavanni.core import clock
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.action_notes import share_action_statement_notes
from chavanni.core.ledger.engine import (
    BONUS_WHOLE_UNIT_KINDS,
    SHARE_CORPORATE_ACTION_KINDS,
    load_ledger,
    pending_bonus_units,
    replay_checkpoints,
    replay_with_actions,
)
from chavanni.core.ledger.isin_history import (
    canonical_instrument_id,
    clean_isin,
    former_isins_of,
    record_former_isin,
    resolve_isin_row,
    valid_isin_format,
)
from chavanni.core.ledger.models import (
    HUNDRED,
    ONE,
    ZERO,
    BonusEffect,
    CorporateAction,
    Instrument,
    Ledger,
    OpenLot,
    ReplayResult,
)
from chavanni.core.tax.bonus_stripping import statement_bonus_difference_notes

# The kinds the replay applies (issue #26).
SUPPORTED_KINDS = ("SPLIT", "BONUS", "DEMERGER", "MERGER", "ISIN_CHANGE")
KIND_WORDS = {
    "SPLIT": "split",
    "BONUS": "bonus",
    "DEMERGER": "demerger",
    "MERGER": "merger",
    "ISIN_CHANGE": "ISIN change",
}
EARLIEST_DATE = date(1990, 1, 1)
# A ratio part above this is a typo in practice (the biggest real splits are 1:10 or 1:100).
MAX_RATIO_PART = Decimal(1000)
# Smallest allowed ratio part: permits real splits/consolidations (1:100 either way, 1000:1) while
# refusing inputs like 1000 / 0.0001 that would multiply units by ten million in one action.
MIN_RATIO_PART = Decimal("0.01")
MAX_RATIO_DECIMALS = 4
# A holding (credited units plus any bonus shares due) may not grow past this through a corporate
# action. 10^15 matches the 15 integer digits accepted on a manual event and stays far inside the
# digits the UI and Decimal formatting can show.
MAX_UNITS = Decimal("1000000000000000")
FRACTION_DECIMALS = 8
# A bonus of at least this many new shares per share held (2 for 1) triples the holding or more.
# Most bonuses are 1 for 1 (the holding doubles), so a bigger ratio is worth a second look.
UNUSUAL_BONUS_RATIO = Decimal(2)
# A bonus is announced before it is allotted: the allotment date may be a little ahead of today.
MAX_ALLOTMENT_LEAD_DAYS = 30
MANUAL_SOURCE = "manual"

_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z", re.ASCII)
_NUMBER_RE = re.compile(r"\A[+-]?[0-9]+(?:\.[0-9]+)?\Z", re.ASCII)

SOURCE_LABELS = {
    MANUAL_SOURCE: "Entered by hand",
    "nse_corporate": "From the NSE corporate actions feed",
}


class CorporateActionError(ValueError):
    """The entry is not acceptable. The message is safe to show to the user."""


class CorporateActionNotFound(LookupError):
    """No such corporate action (or instrument)."""


class CorporateActionConflict(ValueError):
    """The entry clashes with a live action that already exists."""


@dataclass(frozen=True, slots=True)
class ActionDraft:
    """A checked entry: nothing here can break the replay."""

    action_kind: str
    instrument_id: int
    ex_date: date
    allotment_date: date | None
    ratio_num: Decimal
    ratio_den: Decimal
    retained_cost_pct: Decimal | None
    # Optional record date (issue #62): the bonus-stripping limits count from it; when absent
    # the ex-date is used and the app says so.
    record_date: date | None = None
    # Resulting company of a merger or demerger, or the successor ISIN of an ISIN change (#26).
    new_instrument_id: int | None = None
    new_isin: str | None = None
    new_name: str | None = None


def plain(value: Decimal) -> str:
    """A Decimal as exact plain digits without trailing zeros or an exponent."""
    if value == ZERO:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def _format_decimal(value: Decimal, places: int) -> str:
    """Round safely in a wide context and print plain decimal text (never raises on huge inputs)."""
    if value == ZERO:
        return "0"
    if not value.is_finite():
        return str(value)
    try:
        with localcontext() as ctx:
            ctx.prec = max(28, value.adjusted() + places + 12)
            rounded = value.quantize(Decimal(1).scaleb(-places))
        return plain(rounded)
    except (DecimalException, ValueError):
        return plain(value)


def units_text(value: Decimal) -> str:
    """Units shown with up to 4 decimal places and no trailing zeros."""
    return _format_decimal(value, 4)


def fraction_text(value: Decimal) -> str:
    """A dropped fraction, with enough places that a tiny non-zero part never reads as zero."""
    return _format_decimal(value, FRACTION_DECIMALS)


def _parse_date(text: object, field: str) -> date:
    if not isinstance(text, str) or not _DATE_RE.match(text.strip()):
        raise CorporateActionError(f"The {field} must be a date written YYYY-MM-DD.")
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise CorporateActionError(f"The {field} is not a real date.") from exc


def _one_year_after(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d.replace(year=d.year + 1, day=28)


def _parse_number(
    value: object,
    field: str,
    *,
    max_value: Decimal,
    decimals: int,
    invalid_message: str,
    negative_message: str,
    zero_message: str | None,
    too_large_message: str,
    min_value: Decimal = ZERO,
    min_message: str | None = None,
) -> Decimal:
    """One strict parser for every number a corporate action takes.

    Refuses JSON booleans, non-ASCII digits, signs other than a leading one, exponents,
    underscores, non-finite values, and too many integer or fractional digits before creating a
    Decimal (so no rounding can happen first).
    """
    if isinstance(value, bool):
        raise CorporateActionError(invalid_message)
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise CorporateActionError(invalid_message)
        text = repr(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise CorporateActionError(invalid_message)
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise CorporateActionError(invalid_message)
    if not text or not text.isascii() or not _NUMBER_RE.match(text):
        raise CorporateActionError(invalid_message)
    unsigned = text.lstrip("+-")
    int_part, _dot, frac_part = unsigned.partition(".")
    if len(frac_part) > decimals:
        raise CorporateActionError(f"The {field} can have at most {decimals} decimal places.")
    int_digits = int_part.lstrip("0") or "0"
    if len(int_digits) > len(str(int(max_value))):
        raise CorporateActionError(too_large_message)
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise CorporateActionError(invalid_message) from exc
    if not number.is_finite():
        raise CorporateActionError(invalid_message)
    if number < ZERO:
        raise CorporateActionError(negative_message)
    if number == ZERO:
        if zero_message is not None:
            raise CorporateActionError(zero_message)
        return ZERO
    if number < min_value:
        raise CorporateActionError(
            min_message or f"The {field} cannot be less than {plain(min_value)}."
        )
    if number > max_value:
        raise CorporateActionError(too_large_message)
    return number


def _parse_ratio(value: object, field: str) -> Decimal:
    return _parse_number(
        value,
        field,
        max_value=MAX_RATIO_PART,
        decimals=MAX_RATIO_DECIMALS,
        invalid_message=f"The {field} must be a positive number such as 1 or 2.5.",
        negative_message=f"The {field} must be a positive number.",
        zero_message=f"The {field} must be more than zero.",
        too_large_message=f"The {field} cannot be more than {plain(MAX_RATIO_PART)}.",
        min_value=MIN_RATIO_PART,
        min_message=f"The {field} cannot be less than {plain(MIN_RATIO_PART)}.",
    )


def _parse_retained_cost(value: object) -> Decimal:
    message = "The retained cost percentage must be between 0 and 100."
    return _parse_number(
        value,
        "retained cost percentage",
        max_value=HUNDRED,
        decimals=MAX_RATIO_DECIMALS,
        invalid_message=message,
        negative_message=message,
        zero_message=None,
        too_large_message=message,
    )


_SHARE_ONLY_VALUES = frozenset(
    {"", "0", "0.0", "0.00", "none", "no", "nil", "share", "shares", "share only", "shares only", "share-only", "shares-only"}
)


def _refuse_non_share_consideration(value: object, field: str) -> None:
    """A merger paid only in shares: any cash or other consideration is refused."""
    if value is None:
        return
    if isinstance(value, bool):
        if value:
            raise CorporateActionError(
                "A merger paid with cash or other consideration is not supported. Only a merger "
                "paid in shares of an Indian company can be recorded."
            )
        return
    if isinstance(value, (int, float, Decimal)):
        try:
            if Decimal(str(value)) != ZERO:
                raise CorporateActionError(
                    "A merger paid with cash or other consideration is not supported. Only a "
                    "merger paid in shares of an Indian company can be recorded."
                )
        except InvalidOperation as exc:
            raise CorporateActionError(
                "A merger paid with cash or other consideration is not supported. Only a merger "
                "paid in shares of an Indian company can be recorded."
            ) from exc
        return
    text = str(value).strip().lower()
    if text not in _SHARE_ONLY_VALUES:
        raise CorporateActionError(
            "A merger paid with cash or other consideration is not supported. Only a merger paid "
            "in shares of an Indian company can be recorded."
        )


def parse_draft(
    *,
    instrument_id: int,
    action_kind: str,
    ex_date: object,
    record_date: object = None,
    allotment_date: object = None,
    ratio_num: object = "1",
    ratio_den: object = "1",
    retained_cost_pct: object = None,
    new_cost_pct: object = None,
    new_instrument_id: object = None,
    new_isin: object = None,
    new_name: object = None,
    cash_consideration: object = None,
    other_consideration: object = None,
    consideration: object = None,
) -> ActionDraft:
    """Check what a user typed; raises `CorporateActionError` with a clear message."""
    kind = str(action_kind or "").strip().upper()
    if kind not in SUPPORTED_KINDS:
        raise CorporateActionError(
            f"Unsupported corporate action kind. Use one of: {', '.join(SUPPORTED_KINDS)}."
        )
    _refuse_non_share_consideration(cash_consideration, "cash_consideration")
    _refuse_non_share_consideration(other_consideration, "other_consideration")
    _refuse_non_share_consideration(consideration, "consideration")
    today = clock.today_ist()
    ex = _parse_date(ex_date, "ex-date")
    if ex < EARLIEST_DATE:
        raise CorporateActionError(
            f"The ex-date cannot be before {EARLIEST_DATE.isoformat()}."
        )
    if ex > today:
        raise CorporateActionError("The ex-date cannot be in the future.")
    record: date | None = None
    if record_date not in (None, ""):
        record = _parse_date(record_date, "record date")
        if record < EARLIEST_DATE:
            raise CorporateActionError(
                f"The record date cannot be before {EARLIEST_DATE.isoformat()}."
            )
        if record > today + timedelta(days=MAX_ALLOTMENT_LEAD_DAYS):
            raise CorporateActionError(
                f"The record date cannot be more than {MAX_ALLOTMENT_LEAD_DAYS} days after today."
            )
        if ex > record:
            raise CorporateActionError(
                "The ex-date cannot be after the record date: in India the ex-date is the "
                "record date or the trading day before it."
            )
        if record > _one_year_after(ex) or ex > _one_year_after(record):
            raise CorporateActionError(
                "The record date cannot be more than a year from the ex-date."
            )
    allot: date | None = None
    if allotment_date not in (None, ""):
        if kind != "BONUS":
            raise CorporateActionError("An allotment date applies to a bonus only.")
        allot = _parse_date(allotment_date, "allotment date")
        if allot < ex:
            raise CorporateActionError("The allotment date cannot be before the ex-date.")
        if allot > today + timedelta(days=MAX_ALLOTMENT_LEAD_DAYS):
            raise CorporateActionError(
                f"The allotment date cannot be more than {MAX_ALLOTMENT_LEAD_DAYS} days after today."
            )
    target_id: int | None = None
    if new_instrument_id not in (None, ""):
        if kind not in ("MERGER", "DEMERGER", "ISIN_CHANGE"):
            raise CorporateActionError(
                "A new company applies to a merger, demerger or ISIN change only."
            )
        if isinstance(new_instrument_id, bool) or not isinstance(new_instrument_id, int):
            raise CorporateActionError("The new company id must be a whole number.")
        target_id = int(new_instrument_id)
    target_isin: str | None = None
    if new_isin not in (None, ""):
        if kind not in ("MERGER", "DEMERGER", "ISIN_CHANGE"):
            raise CorporateActionError(
                "A new ISIN applies to a merger, demerger or ISIN change only."
            )
        target_isin = clean_isin(new_isin)
        if target_isin is None or not valid_isin_format(target_isin):
            raise CorporateActionError(
                "The new ISIN must be 12 letters or digits (for example INE040A01034)."
            )
    target_name = None
    if new_name not in (None, ""):
        if kind not in ("MERGER", "DEMERGER"):
            raise CorporateActionError("A new company name applies to a merger or demerger only.")
        target_name = str(new_name).strip() or None
    if kind == "MERGER" and target_id is None and target_isin is None:
        raise CorporateActionError(
            "A merger must name the new company: give its instrument id or ISIN."
        )
    if kind == "ISIN_CHANGE" and target_id is None and target_isin is None:
        raise CorporateActionError("An ISIN change must give the new ISIN.")
    num_name, den_name = (
        ("new shares", "old shares")
        if kind == "SPLIT"
        else ("new shares", "shares held")
    )
    if kind == "ISIN_CHANGE":
        num = ONE
        den = ONE
    else:
        num = _parse_ratio(ratio_num, num_name)
        den = _parse_ratio(ratio_den, den_name)
    if kind == "SPLIT" and num == den:
        raise CorporateActionError("A split with the same number of old and new shares changes nothing.")
    retained: Decimal | None = None
    pct_provided = retained_cost_pct not in (None, "")
    new_pct_provided = new_cost_pct not in (None, "")
    if pct_provided or new_pct_provided:
        if kind != "DEMERGER":
            raise CorporateActionError(
                "The retained cost percentage applies to a demerger only."
            )
        old_pct = _parse_retained_cost(retained_cost_pct) if pct_provided else None
        new_pct = _parse_retained_cost(new_cost_pct) if new_pct_provided else None
        if old_pct is not None and new_pct is not None and old_pct + new_pct != HUNDRED:
            raise CorporateActionError(
                "The retained and new-company cost percentages must add up to 100."
            )
        retained = old_pct if old_pct is not None else HUNDRED - (new_pct or ZERO)
        if retained < ZERO or retained > HUNDRED:
            raise CorporateActionError(
                "The retained cost percentage must be between 0 and 100."
            )
    elif kind == "DEMERGER":
        if target_id is not None or target_isin is not None:
            raise CorporateActionError(
                "A demerger that names the new company must say what share of the cost stays "
                "with the old shares (retained_cost_pct, or new_cost_pct for the new company)."
            )
        retained = HUNDRED
    if isinstance(instrument_id, bool) or not isinstance(instrument_id, int):
        raise CorporateActionError("The instrument id must be a whole number.")
    return ActionDraft(
        kind,
        instrument_id,
        ex,
        allot,
        num,
        den,
        retained,
        record,
        target_id,
        target_isin,
        target_name,
    )


def _shares(count: Decimal) -> str:
    return "share" if count == 1 else "shares"


def describe(
    kind: str,
    num: Decimal,
    den: Decimal,
    retained_cost_pct: Decimal | None = None,
    *,
    new_label: str | None = None,
    old_isin: str | None = None,
    new_isin: str | None = None,
) -> str:
    """The action in words, the way the form words it."""
    if kind == "BONUS":
        return (
            f"Bonus: {plain(num)} new share{'' if num == 1 else 's'} for every {plain(den)} held"
        )
    if kind == "SPLIT":
        return (
            f"Split: each {plain(den)} old share{'' if den == 1 else 's'} became "
            f"{plain(num)} new share{'' if num == 1 else 's'}"
        )
    if kind == "DEMERGER":
        kept = plain(retained_cost_pct if retained_cost_pct is not None else HUNDRED)
        text = f"Demerger: {kept}% of the cost stays with the old shares"
        if new_label:
            text += (
                f"; each {plain(den)} old share{'' if den == 1 else 's'} gave "
                f"{plain(num)} share{'' if num == 1 else 's'} of {new_label}"
            )
        return text
    if kind == "MERGER":
        target = f" of {new_label}" if new_label else ""
        return (
            f"Merger: each {plain(den)} old share{'' if den == 1 else 's'} became "
            f"{plain(num)} share{'' if num == 1 else 's'}{target}"
        )
    if kind == "ISIN_CHANGE":
        if old_isin and new_isin:
            return f"ISIN change: {old_isin} became {new_isin}"
        return f"ISIN change to {new_isin or 'the new ISIN'}"
    return kind.title()


def _effective_kind_of_row(row: sqlite3.Row) -> str:
    inst = Instrument(
        id=int(row["id"]),
        kind=str(row["kind"]),
        isin=row["isin"],
        amfi_code=row["amfi_code"],
        ticker=row["ticker"],
        exchange=row["exchange"],
        name=str(row["name"]),
        amc=row["amc"],
        category=row["category"],
        sub_category=row["sub_category"],
        plan_type=row["plan_type"],
        option_type=row["option_type"],
        sector=row["sector"],
        market_cap=row["market_cap"],
        ter=None,
        currency=str(row["currency"] or "INR"),
        metadata={},
    )
    return inst.effective_kind


def _resolve_target_company(
    conn: sqlite3.Connection, draft: ActionDraft
) -> ActionDraft:
    """Resolve or create the resulting company of a merger/demerger."""
    if draft.action_kind not in ("MERGER", "DEMERGER"):
        return draft
    if (
        draft.action_kind == "DEMERGER"
        and draft.new_instrument_id is None
        and draft.new_isin is None
    ):
        # Parent only: as before #26, the new holding is missing and the preview says so.
        return draft
    source = conn.execute(
        "SELECT * FROM instruments WHERE id = ?", (draft.instrument_id,)
    ).fetchone()
    if source is None:
        raise CorporateActionNotFound("Instrument not found.")
    if source["merged_into_instrument_id"] is not None:
        raise CorporateActionError("This instrument was already linked to another instrument.")
    source_kind = _effective_kind_of_row(source)
    if source_kind not in ("equity", "etf"):
        raise CorporateActionError(
            "A merger or demerger corporate action is supported for shares and ETFs only."
        )
    target_row: sqlite3.Row | None = None
    target_isin = clean_isin(draft.new_isin)
    if draft.new_instrument_id is not None:
        if draft.new_instrument_id == draft.instrument_id:
            raise CorporateActionError("The new company must be a different instrument.")
        target_row = conn.execute(
            "SELECT * FROM instruments WHERE id = ?", (draft.new_instrument_id,)
        ).fetchone()
        if target_row is None:
            raise CorporateActionNotFound("New company instrument not found.")
        canon = canonical_instrument_id(conn, int(target_row["id"]))
        if canon != int(target_row["id"]):
            target_row = conn.execute(
                "SELECT * FROM instruments WHERE id = ?", (canon,)
            ).fetchone()
        if target_row is not None and target_row["merged_into_instrument_id"] is not None:
            raise CorporateActionError("The new company instrument was itself linked elsewhere.")
        if target_row is not None:
            current = clean_isin(target_row["isin"])
            if target_isin is not None and current != target_isin:
                raise CorporateActionError(
                    "The new company instrument does not have that ISIN. Check the instrument or ISIN."
                )
            target_isin = current
    elif target_isin is not None:
        target_row = resolve_isin_row(conn, target_isin)
        if target_row is None and target_isin in {
            clean_isin(source["isin"]),
            *(clean_isin(r["isin"]) for r in former_isins_of(conn, draft.instrument_id)),
        }:
            raise CorporateActionError(
                "The new company cannot be the same instrument as the old one."
            )
    if target_row is not None:
        if int(target_row["id"]) == int(source["id"]):
            raise CorporateActionError("The new company must be a different instrument.")
        target_kind = _effective_kind_of_row(target_row)
        if target_kind != source_kind:
            raise CorporateActionError(
                f"Cannot merge a {source_kind} into a {target_kind}: the two instruments are "
                "different kinds."
            )
        if _live_clash_for_action(
            conn, int(target_row["id"]), draft.action_kind, draft.ex_date
        ):
            raise CorporateActionConflict(
                f"A {KIND_WORDS[draft.action_kind]} with the ex-date {draft.ex_date.isoformat()} "
                "is already saved for the new company. Edit that one, or delete it first."
            )
        return replace(
            draft,
            new_instrument_id=int(target_row["id"]),
            new_isin=target_isin,
            new_name=(str(target_row["name"]).strip() or target_isin),
        )
    # New company given by ISIN only: create it in the catalogue.
    if target_isin is None:
        raise CorporateActionError(
            "Name the new company: give its instrument id or ISIN."
        )
    name = draft.new_name or target_isin
    cur = conn.execute(
        """
        INSERT INTO instruments (kind, isin, exchange, name, currency)
        VALUES (?, ?, ?, ?, 'INR')
        """,
        (str(source["kind"]), target_isin, str(source["exchange"] or "NSE"), name),
    )
    new_id = int(cur.lastrowid)
    return replace(
        draft,
        new_instrument_id=new_id,
        new_isin=target_isin,
        new_name=name,
    )


def _live_clash_for_action(
    conn: sqlite3.Connection, instrument_id: int, action_kind: str, ex_date: date
) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM corporate_actions WHERE instrument_id = ? AND action_kind = ? "
            "AND ex_date = ? AND retired_at IS NULL",
            (instrument_id, action_kind, ex_date.isoformat()),
        ).fetchone()
        is not None
    )


def _statement_snapshots_overlap(
    conn: sqlite3.Connection, old_id: int, new_id: int, before_date: date
) -> str | None:
    rows = conn.execute(
        """
        SELECT s.instrument_id, s.account_id, s.as_of, s.reported_units, a.owner_pan
        FROM statement_snapshots s
        JOIN accounts a ON a.id = s.account_id
        WHERE s.instrument_id IN (?, ?) AND s.as_of < ? AND CAST(s.reported_units AS REAL) > 0
        ORDER BY s.as_of, s.account_id
        """,
        (old_id, new_id, before_date.isoformat()),
    ).fetchall()
    old_rows = [r for r in rows if int(r["instrument_id"]) == old_id]
    new_rows = [r for r in rows if int(r["instrument_id"]) == new_id]
    for o in old_rows:
        for n in new_rows:
            if o["as_of"] != n["as_of"]:
                continue
            same_account = int(o["account_id"]) == int(n["account_id"])
            same_pan = (
                o["owner_pan"] is not None
                and n["owner_pan"] is not None
                and o["owner_pan"] == n["owner_pan"]
            )
            if same_account or same_pan:
                return f"both appear in statements on {o['as_of']}"
    return None


def _overlap_before_link(
    conn: sqlite3.Connection, old_id: int, new_id: int, change_date: date
) -> str | None:
    snap = _statement_snapshots_overlap(conn, old_id, new_id, change_date)
    if snap is not None:
        return snap
    # Actual holdings of both instruments before the change date: if both were held at the same
    # time they are two different shares, not one share with a new ISIN.
    ledger = load_ledger(conn, as_of=change_date, instrument_ids=[old_id, new_id])
    dates = sorted(
        {
            d
            for inst_id in (old_id, new_id)
            for ev in ledger.events
            if ev.instrument_id == inst_id and ev.trade_date < change_date
            for d in (ev.trade_date,)
        }
        | {
            snap.as_of
            for snap in ledger.snapshots
            if snap.instrument_id in (old_id, new_id) and snap.as_of < change_date
        }
    )
    if not dates:
        return None
    cps = replay_checkpoints(ledger, dates)
    for day_idx, day in enumerate(dates):
        old_by_pan: dict[str, Decimal] = defaultdict(lambda: ZERO)
        new_by_pan: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for (aid, iid), series in cps.items():
            if day_idx >= len(series):
                continue
            units = series[day_idx][0]
            if units <= ZERO:
                continue
            acc = ledger.accounts.get(aid)
            pan = acc.owner_pan if acc is not None and acc.owner_pan else f"account:{aid}"
            if iid == old_id:
                old_by_pan[pan] += units
            elif iid == new_id:
                new_by_pan[pan] += units
        for pan in set(old_by_pan) & set(new_by_pan):
            if old_by_pan[pan] > ZERO and new_by_pan[pan] > ZERO:
                return f"both were held on {day.isoformat()}"
    return None


def _check_isin_link(conn: sqlite3.Connection, draft: ActionDraft) -> tuple[sqlite3.Row, sqlite3.Row | None, str, str]:
    """Validate an ISIN change/link and return (source row, target row or None, old isin, new isin)."""
    source = conn.execute(
        "SELECT * FROM instruments WHERE id = ?", (draft.instrument_id,)
    ).fetchone()
    if source is None:
        raise CorporateActionNotFound("Instrument not found.")
    if source["merged_into_instrument_id"] is not None:
        raise CorporateActionError("This instrument was already linked to another instrument.")
    old_isin = clean_isin(source["isin"])
    if not old_isin:
        raise CorporateActionError("This instrument has no ISIN to change.")
    new_isin = clean_isin(draft.new_isin)
    target_by_id: sqlite3.Row | None = None
    if draft.new_instrument_id is not None:
        if draft.new_instrument_id == draft.instrument_id:
            target_by_id = source
        else:
            target_by_id = conn.execute(
                "SELECT * FROM instruments WHERE id = ?", (draft.new_instrument_id,)
            ).fetchone()
            if target_by_id is None:
                raise CorporateActionNotFound("New company instrument not found.")
            canon = canonical_instrument_id(conn, int(target_by_id["id"]))
            if canon != int(target_by_id["id"]):
                target_by_id = conn.execute(
                    "SELECT * FROM instruments WHERE id = ?", (canon,)
                ).fetchone()
        if new_isin is None and target_by_id is not None and target_by_id["merged_into_instrument_id"] is None:
            new_isin = clean_isin(target_by_id["isin"])
    if new_isin is None:
        raise CorporateActionError("An ISIN change must give the new ISIN.")
    if not valid_isin_format(new_isin):
        raise CorporateActionError(
            "The new ISIN must be 12 letters or digits (for example INE040A01034)."
        )
    if new_isin == old_isin:
        raise CorporateActionError("The new ISIN is the same as the current one.")
    if (
        target_by_id is not None
        and int(target_by_id["id"]) != int(source["id"])
        and target_by_id["merged_into_instrument_id"] is None
    ):
        current = clean_isin(target_by_id["isin"])
        if current != new_isin:
            raise CorporateActionError(
                "That instrument does not have the ISIN given. Check the instrument or ISIN."
            )
    if new_isin in {
        clean_isin(r["isin"]) for r in former_isins_of(conn, int(source["id"]))
    }:
        raise CorporateActionError(
            f"Cannot link {old_isin} to {new_isin}: {new_isin} was already used by this "
            "instrument, so the link would close a circle."
        )
    resolved = resolve_isin_row(conn, new_isin)
    if resolved is not None:
        target = resolved
        if int(target["id"]) == int(source["id"]):
            raise CorporateActionError(
                f"Cannot link {old_isin} to {new_isin}: it belongs to the same instrument and "
                "would close a circle."
            )
        if clean_isin(target["isin"]) != new_isin:
            raise CorporateActionError(
                f"Cannot link {old_isin} to {new_isin}: that ISIN is a former ISIN of another "
                "instrument, so the link would close a circle."
            )
        for row in former_isins_of(conn, int(target["id"])):
            if clean_isin(row["isin"]) == old_isin:
                raise CorporateActionError(
                    f"Cannot link {old_isin} to {new_isin}: {old_isin} is already linked to "
                    "that instrument, so the link would close a circle."
                )
        src_kind = _effective_kind_of_row(source)
        tgt_kind = _effective_kind_of_row(target)
        if src_kind != tgt_kind:
            raise CorporateActionError(
                f"Cannot link {old_isin} to {new_isin}: they are different kinds of instrument "
                f"({src_kind} and {tgt_kind})."
            )
        overlap = _overlap_before_link(conn, int(source["id"]), int(target["id"]), draft.ex_date)
        if overlap is not None:
            raise CorporateActionError(
                f"Cannot link {old_isin} to {new_isin}: these look like two different shares, "
                f"because {overlap}. Enter the date the old ISIN stopped being used if they are "
                "one share."
            )
        return source, target, old_isin, new_isin
    # No instrument has this ISIN yet: rename the source instrument's ISIN in place.
    if target_by_id is not None and int(target_by_id["id"]) != int(source["id"]):
        raise CorporateActionError("The new company instrument does not have that ISIN.")
    return source, None, old_isin, new_isin


def _append_reversal_row(
    conn: sqlite3.Connection, row: sqlite3.Row, *, now: str, reason: str, link_id: int
) -> int:
    ev_id = int(row["id"])
    dkey = hashlib.sha256(f"REVERSAL|{ev_id}|ISIN_LINK|{link_id}".encode()).hexdigest()[:32]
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
            json.dumps(
                {
                    "reversed_event_id": ev_id,
                    "reason": reason,
                    "isin_link_id": link_id,
                }
            ),
            now,
        ),
    )
    return int(cur.lastrowid)


def _copy_event_row(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    instrument_id: int,
    now: str,
    link_id: int,
    unlink: bool = False,
    target_source: str = "manual_link",
) -> int:
    detail = json.loads(row["detail"] or "{}")
    if not isinstance(detail, dict):
        detail = {}
    detail = {
        **detail,
        "linked_from_event_id": int(row["id"]),
        "linked_from_instrument_id": int(row["instrument_id"]),
        "isin_link_id": link_id,
    }
    if unlink:
        detail["link_undone"] = True
    dkey = hashlib.sha256(
        f"{'UNLINK' if unlink else 'LINK'}|{link_id}|{row['id']}|{now}".encode()
    ).hexdigest()[:32]
    origin = f"{'u' if unlink else 'l'}{link_id}:{int(row['id'])}"
    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, related_event_id,
            source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at, origin
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
        """,
        (
            row["event_type"],
            row["account_id"],
            instrument_id,
            row["trade_date"],
            row["settle_date"],
            row["quantity"],
            row["price"],
            row["amount"],
            row["fees"],
            row["currency"],
            row["related_event_id"],
            target_source,
            row["import_file_id"],
            dkey,
            json.dumps(detail),
            now,
            origin,
        ),
    )
    return int(cur.lastrowid)


def _move_instrument_rows_for_link(
    conn: sqlite3.Connection,
    *,
    old_id: int,
    new_id: int,
    link_id: int,
    now: str,
) -> dict[str, object]:
    """Move the old instrument's active ledger rows and reference rows to the successor."""
    moved: dict[str, object] = {}
    active = conn.execute(
        """
        SELECT * FROM ledger_events le
        WHERE le.instrument_id = ? AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        ORDER BY le.id
        """,
        (old_id,),
    ).fetchall()
    moved_events = []
    for row in active:
        _append_reversal_row(conn, row, now=now, reason="ISIN linked to successor", link_id=link_id)
        new_ev = _copy_event_row(
            conn, row, instrument_id=new_id, now=now, link_id=link_id
        )
        moved_events.append([int(row["id"]), new_ev])
    moved["events"] = moved_events

    snaps = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM statement_snapshots WHERE instrument_id = ? ORDER BY id", (old_id,)
        )
    ]
    moved["snapshots"] = snaps
    inserted_snaps = []
    for r in snaps:
        cur = conn.execute(
            """
            INSERT INTO statement_snapshots (
                import_file_id, account_id, instrument_id, as_of, reported_units, reported_value,
                source_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["import_file_id"],
                r["account_id"],
                new_id,
                r["as_of"],
                r["reported_units"],
                r["reported_value"],
                r["source_kind"],
            ),
        )
        inserted_snaps.append(int(cur.lastrowid))
    conn.execute("DELETE FROM statement_snapshots WHERE instrument_id = ?", (old_id,))
    moved["snapshots_inserted"] = inserted_snaps

    prices = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM prices WHERE instrument_id = ? ORDER BY as_of, source", (old_id,)
        )
    ]
    moved["prices"] = prices
    inserted_prices = []
    for r in prices:
        exists = conn.execute(
            "SELECT 1 FROM prices WHERE instrument_id = ? AND as_of = ? AND source = ?",
            (new_id, r["as_of"], r["source"]),
        ).fetchone()
        if exists is not None:
            continue
        conn.execute(
            """
            INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                new_id,
                r["as_of"],
                r["source"],
                r["price"],
                r["prev_close"],
                r["currency"],
            ),
        )
        inserted_prices.append([r["as_of"], r["source"]])
    conn.execute("DELETE FROM prices WHERE instrument_id = ?", (old_id,))
    moved["prices_inserted"] = inserted_prices

    schemes = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM scheme_classification WHERE instrument_id = ? ORDER BY effective_from",
            (old_id,),
        )
    ]
    moved["scheme"] = schemes
    inserted_schemes = []
    for r in schemes:
        exists = conn.execute(
            "SELECT 1 FROM scheme_classification WHERE instrument_id = ? AND effective_from = ?",
            (new_id, r["effective_from"]),
        ).fetchone()
        if exists is not None:
            continue
        conn.execute(
            """
            INSERT INTO scheme_classification (
                instrument_id, effective_from, effective_to, basis, source
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (new_id, r["effective_from"], r["effective_to"], r["basis"], r["source"]),
        )
        inserted_schemes.append(r["effective_from"])
    conn.execute("DELETE FROM scheme_classification WHERE instrument_id = ?", (old_id,))
    moved["scheme_inserted"] = inserted_schemes

    navs = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM nav_2018_01_31 WHERE instrument_id = ? ORDER BY source", (old_id,)
        )
    ]
    moved["nav"] = navs
    inserted_nav = []
    for r in navs:
        exists = conn.execute(
            "SELECT 1 FROM nav_2018_01_31 WHERE instrument_id = ? AND source = ?",
            (new_id, r["source"]),
        ).fetchone()
        if exists is not None:
            continue
        conn.execute(
            "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, ?, ?)",
            (new_id, r["fmv"], r["source"]),
        )
        inserted_nav.append(r["source"])
    conn.execute("DELETE FROM nav_2018_01_31 WHERE instrument_id = ?", (old_id,))
    moved["nav_inserted"] = inserted_nav

    mf_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM mf_portfolio_holdings WHERE scheme_id = ? ORDER BY id", (old_id,)
        )
    ]
    moved["mf_holdings"] = mf_rows
    inserted_mf = []
    for r in mf_rows:
        cur = conn.execute(
            """
            INSERT INTO mf_portfolio_holdings (
                scheme_id, month, holding_isin, holding_name, weight, asset_type, sector,
                market_cap, is_hedged, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id,
                r["month"],
                r["holding_isin"],
                r["holding_name"],
                r["weight"],
                r["asset_type"],
                r["sector"],
                r["market_cap"],
                r["is_hedged"],
                r["source"],
            ),
        )
        inserted_mf.append(int(cur.lastrowid))
    conn.execute("DELETE FROM mf_portfolio_holdings WHERE scheme_id = ?", (old_id,))
    moved["mf_inserted"] = inserted_mf

    actions = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM corporate_actions WHERE instrument_id = ? ORDER BY id", (old_id,)
        )
    ]
    moved["actions"] = [int(r["id"]) for r in actions]
    conn.execute("UPDATE corporate_actions SET instrument_id = ? WHERE instrument_id = ?", (new_id, old_id))

    alias_ids = [
        int(r["id"])
        for r in conn.execute(
            "SELECT id FROM instrument_former_isins WHERE instrument_id = ?", (old_id,)
        )
    ]
    moved["former_aliases"] = alias_ids
    conn.execute(
        "UPDATE instrument_former_isins SET instrument_id = ? WHERE instrument_id = ?",
        (new_id, old_id),
    )
    return moved


def _undo_link(conn: sqlite3.Connection, link: sqlite3.Row, now: str) -> None:
    link_id = int(link["id"])
    old_id = int(link["old_instrument_id"])
    new_id = int(link["new_instrument_id"])
    old_isin = str(link["old_isin"])
    new_isin = str(link["new_isin"])
    moved = json.loads(link["moved_rows"] or "{}")
    if old_id == new_id:
        row = conn.execute("SELECT isin FROM instruments WHERE id = ?", (old_id,)).fetchone()
        if row is not None and clean_isin(row["isin"]) not in (new_isin, None):
            raise CorporateActionError(
                "This ISIN was changed again afterwards; undo the later change first."
            )
        conn.execute("UPDATE instruments SET isin = ? WHERE id = ?", (old_isin, old_id))
        conn.execute("DELETE FROM instrument_former_isins WHERE link_id = ?", (link_id,))
        conn.execute(
            "UPDATE instrument_links SET undone_at = ?, moved_rows = ? WHERE id = ?",
            (now, json.dumps(moved), link_id),
        )
        return
    # Move linked ledger rows back to the old instrument by reversal and new rows.
    copied = conn.execute(
        """
        SELECT * FROM ledger_events le
        WHERE le.instrument_id = ? AND le.event_type != 'REVERSAL'
          AND json_extract(le.detail, '$.isin_link_id') = ?
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        ORDER BY le.id
        """,
        (new_id, link_id),
    ).fetchall()
    for row in copied:
        _append_reversal_row(conn, row, now=now, reason="ISIN link undone", link_id=link_id)
        _copy_event_row(
            conn, row, instrument_id=old_id, now=now, link_id=link_id, unlink=True
        )
    conn.execute(
        "UPDATE instruments SET isin = ?, merged_into_instrument_id = NULL WHERE id = ?",
        (old_isin, old_id),
    )
    conn.execute("DELETE FROM instrument_former_isins WHERE link_id = ?", (link_id,))
    # Restore the old instrument's former aliases.
    for aid in moved.get("former_aliases", []):
        conn.execute(
            "UPDATE instrument_former_isins SET instrument_id = ? WHERE id = ?",
            (old_id, int(aid)),
        )
    # Restore the reference rows that were moved.
    for sid in moved.get("snapshots_inserted", []):
        conn.execute(
            "DELETE FROM statement_snapshots WHERE id = ? AND instrument_id = ?",
            (int(sid), new_id),
        )
    for r in moved.get("snapshots", []):
        conn.execute(
            """
            INSERT INTO statement_snapshots (
                import_file_id, account_id, instrument_id, as_of, reported_units, reported_value,
                source_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["import_file_id"],
                r["account_id"],
                old_id,
                r["as_of"],
                r["reported_units"],
                r["reported_value"],
                r["source_kind"],
            ),
        )
    for key in moved.get("prices_inserted", []):
        conn.execute(
            "DELETE FROM prices WHERE instrument_id = ? AND as_of = ? AND source = ?",
            (new_id, key[0], key[1]),
        )
    for r in moved.get("prices", []):
        conn.execute(
            "INSERT OR IGNORE INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                old_id,
                r["as_of"],
                r["source"],
                r["price"],
                r["prev_close"],
                r["currency"],
            ),
        )
    for key in moved.get("scheme_inserted", []):
        conn.execute(
            "DELETE FROM scheme_classification WHERE instrument_id = ? AND effective_from = ?",
            (new_id, key),
        )
    for r in moved.get("scheme", []):
        conn.execute(
            "INSERT OR IGNORE INTO scheme_classification "
            "(instrument_id, effective_from, effective_to, basis, source) VALUES (?, ?, ?, ?, ?)",
            (
                old_id,
                r["effective_from"],
                r["effective_to"],
                r["basis"],
                r["source"],
            ),
        )
    for key in moved.get("nav_inserted", []):
        conn.execute(
            "DELETE FROM nav_2018_01_31 WHERE instrument_id = ? AND source = ?",
            (new_id, key),
        )
    for r in moved.get("nav", []):
        conn.execute(
            "INSERT OR IGNORE INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, ?, ?)",
            (old_id, r["fmv"], r["source"]),
        )
    for mid in moved.get("mf_inserted", []):
        conn.execute(
            "DELETE FROM mf_portfolio_holdings WHERE id = ? AND scheme_id = ?",
            (int(mid), new_id),
        )
    for r in moved.get("mf_holdings", []):
        conn.execute(
            """
            INSERT INTO mf_portfolio_holdings (
                scheme_id, month, holding_isin, holding_name, weight, asset_type, sector,
                market_cap, is_hedged, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                old_id,
                r["month"],
                r["holding_isin"],
                r["holding_name"],
                r["weight"],
                r["asset_type"],
                r["sector"],
                r["market_cap"],
                r["is_hedged"],
                r["source"],
            ),
        )
    for aid in moved.get("actions", []):
        conn.execute(
            "UPDATE corporate_actions SET instrument_id = ? WHERE id = ?",
            (old_id, int(aid)),
        )
    conn.execute(
        "UPDATE instrument_links SET undone_at = ?, moved_rows = ? WHERE id = ?",
        (now, json.dumps(moved), link_id),
    )


def require_events(conn: sqlite3.Connection, instrument_id: int) -> None:
    if conn.execute("SELECT 1 FROM instruments WHERE id = ?", (instrument_id,)).fetchone() is None:
        raise CorporateActionNotFound("Instrument not found.")
    live = conn.execute(
        """
        SELECT 1 FROM ledger_events e
        WHERE e.instrument_id = ? AND e.event_type <> 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id
          )
        LIMIT 1
        """,
        (instrument_id,),
    ).fetchone()
    if live is None:
        raise CorporateActionError(
            "This instrument has no transactions, so there is nothing for the action to apply to. "
            "Add or import the purchase first."
        )


def _detail_json(draft: ActionDraft) -> str:
    detail: dict[str, str] = {}
    if draft.retained_cost_pct is not None:
        detail["retained_cost_pct"] = plain(draft.retained_cost_pct)
    if draft.new_isin:
        detail["new_isin"] = draft.new_isin
    if draft.new_name:
        detail["new_name"] = draft.new_name
    return json.dumps(detail)


def _insert(
    conn: sqlite3.Connection, draft: ActionDraft, *, replaces_id: int | None, source: str
) -> int:
    return int(
        conn.execute(
            """
            INSERT INTO corporate_actions (
                instrument_id, action_kind, ex_date, record_date, allotment_date, ratio_num,
                ratio_den, detail, source, created_at, replaces_id, new_instrument_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                draft.instrument_id,
                draft.action_kind,
                draft.ex_date.isoformat(),
                draft.record_date.isoformat() if draft.record_date else None,
                draft.allotment_date.isoformat() if draft.allotment_date else None,
                plain(draft.ratio_num),
                plain(draft.ratio_den),
                _detail_json(draft),
                source,
                clock.now_utc().isoformat(),
                replaces_id,
                draft.new_instrument_id,
            ),
        ).lastrowid
    )


def _live_clash(conn: sqlite3.Connection, draft: ActionDraft, *, ignoring_id: int | None) -> bool:
    row = conn.execute(
        """
        SELECT id FROM corporate_actions
        WHERE instrument_id = ? AND action_kind = ? AND ex_date = ? AND retired_at IS NULL
        """,
        (draft.instrument_id, draft.action_kind, draft.ex_date.isoformat()),
    ).fetchone()
    return row is not None and row["id"] != ignoring_id


def _clash_error(draft: ActionDraft) -> CorporateActionConflict:
    word = KIND_WORDS[draft.action_kind]
    return CorporateActionConflict(
        f"A {word} with the ex-date {draft.ex_date.isoformat()} is already saved for this "
        "instrument. Edit that one, or delete it first."
    )


def check_no_clash(conn: sqlite3.Connection, draft: ActionDraft, *, ignoring_id: int | None) -> None:
    """Raise `CorporateActionConflict` when saving `draft` would duplicate a live action."""
    if _live_clash(conn, draft, ignoring_id=ignoring_id):
        raise _clash_error(draft)


def bonus_date_note(ex_date: date, allotment_date: date | None) -> str:
    """Says which date a bonus's new shares are counted from."""
    if allotment_date is not None:
        return (
            f"The new shares are counted from the allotment date, {allotment_date.isoformat()}. "
            "Their holding period starts then."
        )
    return (
        f"No allotment date was entered, so the new shares are counted from the ex-date, "
        f"{ex_date.isoformat()}. Their holding period starts then; if the company credited them "
        "later, add the allotment date."
    )


def record_date_note(ex_date: date, record_date: date | None) -> str:
    """Says which date the bonus-stripping rule's three- and nine-month limits count from."""
    if record_date is not None:
        return (
            "Bonus-stripping limits count from the record date, "
            f"{record_date.isoformat()}."
        )
    return (
        "No record date was entered, so the bonus-stripping limits use the ex-date, "
        f"{ex_date.isoformat()}."
    )


def _action_from_draft(
    draft: ActionDraft, action_id: int, instrument_id: int | None = None
) -> CorporateAction:
    return CorporateAction(
        id=action_id,
        instrument_id=instrument_id if instrument_id is not None else draft.instrument_id,
        action_kind=draft.action_kind,
        ex_date=draft.ex_date,
        record_date=draft.record_date,
        ratio_num=draft.ratio_num,
        ratio_den=draft.ratio_den,
        detail=json.loads(_detail_json(draft)),
        source=MANUAL_SOURCE,
        allotment_date=draft.allotment_date,
        new_instrument_id=draft.new_instrument_id,
    )


def _replay_actions(
    ledger: Ledger,
    instrument_id: int,
    actions: list[CorporateAction],
    *,
    as_of: date | None = None,
) -> ReplayResult:
    """The engine's own replay of one instrument with `actions`, including statement balances again."""
    return replay_with_actions(ledger, instrument_id, actions, as_of=as_of)


def _lots_by_account(rep: ReplayResult, instrument_id: int) -> dict[int, list[OpenLot]]:
    lots: dict[int, list[OpenLot]] = {}
    for lot in rep.open_lots:
        if lot.instrument_id == instrument_id and lot.remaining_units > ZERO:
            lots.setdefault(lot.account_id, []).append(lot)
    return lots


def _units_by_account(rep: ReplayResult) -> dict[int, Decimal]:
    """Units held and bonus units due, per account."""
    units_by_account: dict[int, Decimal] = defaultdict(lambda: ZERO)
    for lot in rep.open_lots:
        if lot.remaining_units > ZERO:
            units_by_account[lot.account_id] += lot.remaining_units
    pending_by_account: dict[int, list[BonusEffect]] = defaultdict(list)
    for effect in rep.pending_bonus_credits:
        pending_by_account[effect.account_id].append(effect)
    for account_id, effects in pending_by_account.items():
        units_by_account[account_id] += pending_bonus_units(effects)
    return units_by_account


def _check_units_limit(before: ReplayResult, after: ReplayResult) -> None:
    """Refuse a new or changed action that would take an account above the units the app can show.

    One that does not raise an account already above the limit is fine, and a delete is never checked: a
    limit must not stop anyone from taking back a wrong action.
    """
    units_before = _units_by_account(before)
    for account_id, units in _units_by_account(after).items():
        if units > MAX_UNITS and units > units_before.get(account_id, ZERO):
            raise CorporateActionError(
                f"This action would leave {plain(units)} units in one account, more than "
                f"Chavanni can handle (at most {plain(MAX_UNITS)} units). Check the ratio."
            )


def _validate_draft_units(
    conn: sqlite3.Connection, draft: ActionDraft, replacing_id: int | None
) -> None:
    ids = [draft.instrument_id]
    if draft.new_instrument_id is not None and draft.new_instrument_id not in ids:
        ids.append(draft.new_instrument_id)
    ledger = load_ledger(conn, instrument_ids=ids)
    if draft.instrument_id not in ledger.instruments:
        raise CorporateActionNotFound("Instrument not found.")
    if (
        draft.action_kind in SHARE_CORPORATE_ACTION_KINDS
        and draft.new_instrument_id is not None
        and draft.new_instrument_id not in ledger.instruments
    ):
        raise CorporateActionNotFound("New company instrument not found.")
    saved = list(ledger.corporate_actions.get(draft.instrument_id, []))
    kept = [ca for ca in saved if ca.id != replacing_id]
    new_id = max((ca.id for ca in saved), default=0) + 1
    rep = _replay_actions(
        ledger, draft.instrument_id, kept + [_action_from_draft(draft, new_id)]
    )
    _check_units_limit(_replay_actions(ledger, draft.instrument_id, saved), rep)


def _create_isin_action(conn: sqlite3.Connection, draft: ActionDraft) -> int:
    source, target, old_isin, new_isin = _check_isin_link(conn, draft)
    source_id = int(source["id"])
    target_row = target
    now = clock.now_utc().isoformat()
    if target_row is not None:
        final = replace(
            draft,
            instrument_id=int(target_row["id"]),
            new_instrument_id=int(target_row["id"]),
            new_isin=new_isin,
            new_name=str(target_row["name"]).strip() or new_isin,
        )
    else:
        final = replace(
            draft,
            instrument_id=source_id,
            new_instrument_id=source_id,
            new_isin=new_isin,
            new_name=None,
        )
    if _live_clash(conn, final, ignoring_id=None):
        raise _clash_error(final)
    # Moving the old instrument's existing actions must not create two live actions of one kind
    # on one date.
    if target_row is not None:
        old_rows = conn.execute(
            "SELECT action_kind, ex_date FROM corporate_actions "
            "WHERE instrument_id = ? AND retired_at IS NULL",
            (source_id,),
        ).fetchall()
        for r in old_rows:
            if _live_clash_for_action(
                conn, int(target_row["id"]), str(r["action_kind"]), date.fromisoformat(str(r["ex_date"]))
            ):
                raise CorporateActionConflict(
                    f"Both instruments have a {KIND_WORDS.get(str(r['action_kind']), str(r['action_kind']))} "
                    f"on {r['ex_date']}; remove one before linking them."
                )
    link_cur = conn.execute(
        """
        INSERT INTO instrument_links (
            old_instrument_id, new_instrument_id, action_id, old_isin, new_isin,
            changed_on, source, created_at, moved_rows
        ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, '{}')
        """,
        (
            source_id,
            int(target_row["id"]) if target_row is not None else source_id,
            old_isin,
            new_isin,
            draft.ex_date.isoformat(),
            MANUAL_SOURCE,
            now,
        ),
    )
    link_id = int(link_cur.lastrowid)
    moved: dict[str, object] = {}
    if target_row is not None:
        moved = _move_instrument_rows_for_link(
            conn,
            old_id=source_id,
            new_id=int(target_row["id"]),
            link_id=link_id,
            now=now,
        )
        conn.execute(
            "UPDATE instruments SET isin = NULL, merged_into_instrument_id = ? WHERE id = ?",
            (int(target_row["id"]), source_id),
        )
        record_former_isin(
            conn,
            instrument_id=int(target_row["id"]),
            isin=old_isin,
            changed_on=draft.ex_date,
            source=MANUAL_SOURCE,
            link_id=link_id,
        )
    else:
        conn.execute(
            "UPDATE instruments SET isin = ? WHERE id = ?", (new_isin, source_id)
        )
        record_former_isin(
            conn,
            instrument_id=source_id,
            isin=old_isin,
            changed_on=draft.ex_date,
            source=MANUAL_SOURCE,
            link_id=link_id,
        )
    action_id = _insert(conn, final, replaces_id=None, source=MANUAL_SOURCE)
    conn.execute(
        "UPDATE instrument_links SET action_id = ?, moved_rows = ? WHERE id = ?",
        (action_id, json.dumps(moved), link_id),
    )
    return action_id


def create_action(conn: sqlite3.Connection, draft: ActionDraft) -> int:
    """Save a new action entered by hand. Never replaces a saved one."""
    if draft.action_kind != "ISIN_CHANGE":
        require_events(conn, draft.instrument_id)
    else:
        if conn.execute(
            "SELECT 1 FROM instruments WHERE id = ?", (draft.instrument_id,)
        ).fetchone() is None:
            raise CorporateActionNotFound("Instrument not found.")
    with write_tx(conn):
        if draft.action_kind == "ISIN_CHANGE":
            return _create_isin_action(conn, draft)
        resolved = _resolve_target_company(conn, draft)
        if _live_clash(conn, resolved, ignoring_id=None):
            raise _clash_error(resolved)
        _validate_draft_units(conn, resolved, None)
        return _insert(conn, resolved, replaces_id=None, source=MANUAL_SOURCE)


def _live_row(conn: sqlite3.Connection, action_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM corporate_actions WHERE id = ?", (action_id,)).fetchone()
    if row is None:
        raise CorporateActionNotFound(f"Corporate action #{action_id} not found.")
    if row["retired_at"] is not None:
        raise CorporateActionNotFound(
            f"Corporate action #{action_id} was already {row['retired_reason']}."
        )
    return row


def edit_action(conn: sqlite3.Connection, action_id: int, draft: ActionDraft) -> int:
    """Retire the saved action and add the corrected one; returns the new action's id."""
    with write_tx(conn):
        old = _live_row(conn, action_id)
        if old["action_kind"] != draft.action_kind or old["instrument_id"] != draft.instrument_id:
            raise CorporateActionError("An action's kind and instrument cannot be changed.")
        if draft.action_kind == "ISIN_CHANGE":
            raise CorporateActionError(
                "Delete this ISIN change and add it again to change its date or ISIN."
            )
        resolved = _resolve_target_company(conn, draft)
        if _live_clash(conn, resolved, ignoring_id=action_id):
            raise _clash_error(resolved)
        _validate_draft_units(conn, resolved, action_id)
        conn.execute(
            "UPDATE corporate_actions SET retired_at = ?, retired_reason = 'edited' WHERE id = ?",
            (clock.now_utc().isoformat(), action_id),
        )
        return _insert(conn, resolved, replaces_id=action_id, source=MANUAL_SOURCE)


def delete_action(conn: sqlite3.Connection, action_id: int) -> None:
    """Retire the action. Its row stays as history and is not replayed."""
    with write_tx(conn):
        row = _live_row(conn, action_id)
        now = clock.now_utc().isoformat()
        if row["action_kind"] == "ISIN_CHANGE":
            link = conn.execute(
                "SELECT * FROM instrument_links WHERE action_id = ? AND undone_at IS NULL "
                "ORDER BY id DESC LIMIT 1",
                (action_id,),
            ).fetchone()
            if link is not None:
                _undo_link(conn, link, now)
        conn.execute(
            "UPDATE corporate_actions SET retired_at = ?, retired_reason = 'deleted' WHERE id = ?",
            (now, action_id),
        )


def draft_of_row(row: sqlite3.Row | dict[str, Any]) -> ActionDraft:
    """The values of a stored action, as a draft (used to pre-fill an edit)."""
    detail = json.loads(row["detail"] or "{}")
    retained = detail.get("retained_cost_pct")
    new_id = row["new_instrument_id"] if "new_instrument_id" in row.keys() else None
    if new_id is None and detail.get("new_instrument_id") not in (None, ""):
        try:
            new_id = int(detail.get("new_instrument_id"))
        except (TypeError, ValueError):
            new_id = None
    return ActionDraft(
        action_kind=row["action_kind"],
        instrument_id=int(row["instrument_id"]),
        ex_date=date.fromisoformat(row["ex_date"]),
        allotment_date=date.fromisoformat(row["allotment_date"]) if row["allotment_date"] else None,
        ratio_num=Decimal(row["ratio_num"]),
        ratio_den=Decimal(row["ratio_den"]),
        retained_cost_pct=Decimal(str(retained)) if retained not in (None, "") else None,
        record_date=date.fromisoformat(row["record_date"]) if row["record_date"] else None,
        new_instrument_id=int(new_id) if new_id is not None else None,
        new_isin=clean_isin(detail.get("new_isin")),
        new_name=(str(detail["new_name"]).strip() if detail.get("new_name") else None),
    )


def stored_actions(
    conn: sqlite3.Connection, instrument_id: int, *, include_history: bool
) -> list[sqlite3.Row]:
    """The instrument's saved actions: live ones, newest ex-date last; with history, retired ones too."""
    where = "" if include_history else " AND retired_at IS NULL"
    rows = conn.execute(
        f"SELECT * FROM corporate_actions WHERE instrument_id = ?{where} ORDER BY id",  # noqa: S608
        (instrument_id,),
    ).fetchall()
    return sorted(rows, key=lambda r: (r["retired_at"] is not None, r["ex_date"], r["id"]))


def pending_bonus_note(effect: BonusEffect, *, whole_units: bool) -> str:
    """"100 bonus shares are due on 10 Jan 2026": entitled, not credited on the date shown.

    Until the allotment date the price has fallen for the new shares but they are not in the
    holding, so the holding looks worse than it is. Valuation is not changed; this says why.
    """
    count = effect.credited_units
    noun = ("share" if whole_units else "unit") if count == 1 else ("shares" if whole_units else "units")
    verb = "is" if count == 1 else "are"
    due = effect.credited_on
    return f"{plain(count)} bonus {noun} {verb} due on {due.day} {due:%b} {due.year}."


def bonus_effect_note(effect: BonusEffect, *, whole_units: bool) -> str | None:
    """One sentence on the fraction left out of a bonus, without inventing an amount."""
    if effect.dropped_units <= ZERO:
        return None
    if not whole_units:
        return None
    return (
        f"{fraction_text(effect.dropped_units)} of a share was left out of the "
        "new shares. The company normally pays cash for it. Chavanni does not know the amount and "
        "has not counted it."
    )


def is_whole_unit_kind(kind: str) -> bool:
    return kind in BONUS_WHOLE_UNIT_KINDS


# --------------------------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccountState:
    units: Decimal
    cost: Decimal | None  # None when any lot's cost is unknown
    avg_cost: Decimal | None


@dataclass(frozen=True, slots=True)
class AccountPreview:
    account_id: int
    account_label: str
    before: AccountState
    after: AccountState
    bonus: BonusEffect | None


@dataclass(frozen=True, slots=True)
class ActionPreview:
    description: str
    accounts: list[AccountPreview]
    units_before: Decimal
    units_after: Decimal
    # "allotment_date" | "ex_date" | None (None: not a bonus)
    date_used: str | None
    date_used_note: str | None
    # Bonus-stripping record date (issue #62) and which date the rule's limits use.
    record_date: date | None
    record_date_note: str | None
    warnings: list[str]


def _state(lots: list[OpenLot]) -> AccountState:
    units = sum((lot.remaining_units for lot in lots), ZERO)
    if units <= ZERO:
        return AccountState(ZERO, ZERO, None)
    if not all(lot.cost_known for lot in lots):
        return AccountState(units, None, None)
    cost = sum((lot.cost_with_fees for lot in lots), ZERO)
    return AccountState(units, cost, cost / units)


def _replay_one_instrument(
    ledger: Ledger, instrument_id: int, actions: list[CorporateAction]
) -> tuple[dict[int, list[OpenLot]], list[BonusEffect]]:
    rep = _replay_actions(ledger, instrument_id, actions)
    return (
        _lots_by_account(rep, instrument_id),
        [e for e in rep.corporate_action_effects if e.instrument_id == instrument_id],
    )


def effects_for_instrument(ledger: Ledger, instrument_id: int) -> list[BonusEffect]:
    """What each saved bonus did to each account, from one replay of the instrument."""
    saved = list(ledger.corporate_actions.get(instrument_id, []))
    _, effects = _replay_one_instrument(ledger, instrument_id, saved)
    return effects


def preview_action(
    ledger: Ledger,
    *,
    instrument_id: int,
    draft: ActionDraft | None,
    replacing_id: int | None = None,
    pan: str | None = None,
) -> ActionPreview:
    """Units and average cost per account before and after saving, editing or deleting an action.

    `draft` with no `replacing_id` is a new action; with one, an edit of that action; `draft=None`
    with `replacing_id` is a delete. With `pan`, only that PAN's accounts are listed.
    """
    saved = list(ledger.corporate_actions.get(instrument_id, []))
    if replacing_id is not None and all(ca.id != replacing_id for ca in saved):
        raise CorporateActionNotFound(f"Corporate action #{replacing_id} not found.")
    kept = [ca for ca in saved if ca.id != replacing_id]
    changed = list(kept)
    draft_id: int | None = None
    if draft is not None:
        # A saved edit gets the next id, so it sorts after the rows that exist now.
        draft_id = max((ca.id for ca in saved), default=0) + 1
        changed.append(_action_from_draft(draft, draft_id, instrument_id))
    before_rep = _replay_actions(ledger, instrument_id, saved)
    after_rep = _replay_actions(ledger, instrument_id, changed)
    if draft is not None:
        _check_units_limit(before_rep, after_rep)
    after_instrument_id = instrument_id
    if (
        draft is not None
        and draft.action_kind == "MERGER"
        and draft.new_instrument_id is not None
    ):
        after_instrument_id = draft.new_instrument_id
    before_lots = _lots_by_account(before_rep, instrument_id)
    after_lots = _lots_by_account(after_rep, after_instrument_id)
    before_effect_list = [
        e for e in before_rep.corporate_action_effects if e.instrument_id == instrument_id
    ]
    after_effect_list = [
        e for e in after_rep.corporate_action_effects if e.instrument_id == instrument_id
    ]
    after_effects = {e.account_id: e for e in after_effect_list if e.action_id == draft_id}

    # Accounts sold out since the ex-date still appear: include accounts with a bonus effect and
    # accounts that held units just before the ex-date, not only today's open lots.
    account_ids: set[int] = set(before_lots) | set(after_lots)
    account_ids |= {e.account_id for e in after_rep.share_action_effects}
    account_ids |= {e.account_id for e in before_effect_list}
    account_ids |= {e.account_id for e in after_effect_list}
    pre_ex_lots: dict[int, list[OpenLot]] = {}
    if draft is not None and draft.ex_date > date.min:
        pre_ex_rep = _replay_actions(
            ledger, instrument_id, kept, as_of=draft.ex_date - timedelta(days=1)
        )
        pre_ex_lots = _lots_by_account(pre_ex_rep, instrument_id)
        account_ids |= set(pre_ex_lots)

    accounts: list[AccountPreview] = []
    for account_id in sorted(account_ids):
        account = ledger.accounts.get(account_id)
        if account is None or (pan is not None and account.owner_pan != pan):
            continue
        accounts.append(
            AccountPreview(
                account_id=account_id,
                account_label=f"{account.institution} · {account.external_id}",
                before=_state(before_lots.get(account_id, [])),
                after=_state(after_lots.get(account_id, [])),
                bonus=after_effects.get(account_id),
            )
        )
    total_before = sum((a.before.units for a in accounts), ZERO)
    total_after = sum((a.after.units for a in accounts), ZERO)
    whole = is_whole_unit_kind(ledger.instruments[instrument_id].effective_kind)

    def _visible_account_ids() -> set[int]:
        out: set[int] = set()
        for aid in account_ids:
            acc = ledger.accounts.get(aid)
            if acc is not None and (pan is None or acc.owner_pan == pan):
                out.add(aid)
        return out

    warnings: list[str] = []
    date_used: str | None = None
    date_used_note: str | None = None
    preview_record_date: date | None = None
    preview_record_date_note: str | None = None
    if draft is None:
        description = "Delete the action"
        # A delete can leave a later sale with no matching purchase: say so before confirming.
        def _unmatched_by_key(rep: ReplayResult) -> dict[tuple[int, date, int], Decimal]:
            out: dict[tuple[int, date, int], Decimal] = defaultdict(lambda: ZERO)
            for ud in rep.unmatched_disposals:
                if ud.instrument_id != instrument_id:
                    continue
                acc = ledger.accounts.get(ud.account_id)
                if acc is None or (pan is not None and acc.owner_pan != pan):
                    continue
                out[(ud.account_id, ud.date, ud.event_id)] += ud.units
            return out

        before_unmatched = _unmatched_by_key(before_rep)
        after_unmatched = _unmatched_by_key(after_rep)
        new_unmatched = [
            (key[1], units - before_unmatched.get(key, ZERO))
            for key, units in after_unmatched.items()
            if units > before_unmatched.get(key, ZERO)
        ]
        if new_unmatched:
            extra = sum((units for _, units in new_unmatched), ZERO)
            first_date = min(d for d, _ in new_unmatched)
            noun = "share" if whole else "unit"
            if extra != 1:
                noun += "s"
            warnings.append(
                f"Deleting this action leaves {plain(extra)} {noun} sold on "
                f"{first_date.isoformat()} with no matching purchase (an unmatched sale)."
            )
    else:
        source_inst = ledger.instruments.get(instrument_id)
        target_inst = (
            ledger.instruments.get(draft.new_instrument_id)
            if draft.new_instrument_id is not None
            else None
        )
        old_isin_text = clean_isin(source_inst.isin) if source_inst is not None else None
        new_label = (
            target_inst.name
            if target_inst is not None
            else (draft.new_name or draft.new_isin)
        )
        description = describe(
            draft.action_kind,
            draft.ratio_num,
            draft.ratio_den,
            draft.retained_cost_pct,
            new_label=new_label,
            old_isin=old_isin_text,
            new_isin=draft.new_isin,
        )
        if draft.action_kind == "DEMERGER" and draft.new_instrument_id is None:
            warnings.append(
                "The new company is not named, so only the old shares' cost changes; the new "
                "holding is missing. Add the new company to create its lots."
            )
        if draft.action_kind == "ISIN_CHANGE":
            warnings.append(
                "This links the old ISIN to the new one. Lots and prices stay in one instrument; "
                "old statements find these rows as duplicates."
            )
        if draft.action_kind == "BONUS":
            date_used = "allotment_date" if draft.allotment_date else "ex_date"
            date_used_note = bonus_date_note(draft.ex_date, draft.allotment_date)
            preview_record_date = draft.record_date
            preview_record_date_note = record_date_note(draft.ex_date, draft.record_date)
            becomes = draft.ratio_den + draft.ratio_num
            if draft.ratio_num / draft.ratio_den >= UNUSUAL_BONUS_RATIO:
                with localcontext() as ctx:
                    ctx.prec = 40
                    multiple = becomes / draft.ratio_den
                warnings.append(
                    f"{plain(draft.ratio_num)} new {_shares(draft.ratio_num)} for every "
                    f"{plain(draft.ratio_den)} held: each {plain(draft.ratio_den)} "
                    f"{_shares(draft.ratio_den)} you held becomes {plain(becomes)}, "
                    f"{_format_decimal(multiple, 2)} times as many. A 1-for-1 bonus doubles "
                    "a holding, so check this is the ratio the company announced."
                )
            warnings.extend(
                statement_bonus_difference_notes(
                    ledger, after_rep, action_id=draft_id, pan=pan
                )
            )
            warnings.extend(share_action_statement_notes(ledger, after_rep))
        elif draft.action_kind == "SPLIT" and draft.ratio_num < draft.ratio_den:
            warnings.append(
                "Fewer new shares than old ones: this is a consolidation (a reverse split), "
                "so the number of shares goes down."
            )
        if (
            draft.record_date is not None
            and abs((draft.record_date - draft.ex_date).days) > 30
        ):
            warnings.append(
                "The record date and ex-date are more than 30 days apart. Check both dates: "
                "the bonus-stripping limits count from the record date."
            )
        waiting = [
            a
            for a in accounts
            if a.bonus is not None
            and a.bonus.credited_on > ledger.as_of
            and a.bonus.credited_units > ZERO
        ]
        for a in waiting:
            if a.bonus is not None:
                warnings.append(
                    f"{a.account_label}: {pending_bonus_note(a.bonus, whole_units=whole)} "
                    "Their value is counted from the ex-date at today's price; the units are added "
                    "on the allotment date."
                )
        # The warning is about the action itself doing nothing, not about an edit leaving a
        # holding's total unchanged (for example changing only its allotment date).
        visible = _visible_account_ids() if draft is not None else set()
        held_before = any(
            aid in visible
            and any(lot.remaining_units > ZERO and lot.acq_date < draft.ex_date for lot in lots)
            for aid, lots in pre_ex_lots.items()
        ) if draft is not None else False
        if draft is not None and draft.action_kind == "BONUS" and not held_before:
            held_before = any(
                e.action_id == draft_id
                and e.account_id in visible
                and e.units_held > ZERO
                for e in after_effect_list
            )
        if (
            draft.action_kind in ("SPLIT", "BONUS")
            and accounts
            and not waiting
            and not held_before
        ):
            warnings.append(
                "No account held units before the ex-date, so this changes nothing today."
            )
        if not accounts:
            warnings.append(
                "No account in this view holds this instrument, so there is nothing to show yet."
            )
    return ActionPreview(
        description=description,
        accounts=accounts,
        units_before=total_before,
        units_after=total_after,
        date_used=date_used,
        date_used_note=date_used_note,
        record_date=preview_record_date,
        record_date_note=preview_record_date_note,
        warnings=warnings,
    )


def resolve_draft(conn: sqlite3.Connection, draft: ActionDraft) -> ActionDraft:
    """Resolve the new company or ISIN of a draft before previewing it (no writes)."""
    if draft.action_kind in ("MERGER", "DEMERGER"):
        resolved = _resolve_preview_target(conn, draft)
        return resolved
    if draft.action_kind == "ISIN_CHANGE":
        source, target, old_isin, new_isin = _check_isin_link(conn, draft)
        return replace(
            draft,
            instrument_id=int(target["id"]) if target is not None else int(source["id"]),
            new_instrument_id=int(target["id"]) if target is not None else int(source["id"]),
            new_isin=new_isin,
            new_name=(str(target["name"]).strip() if target is not None else None),
        )
    return draft


def _resolve_preview_target(conn: sqlite3.Connection, draft: ActionDraft) -> ActionDraft:
    """Like `_resolve_target_company` but never creates an instrument (preview is read-only)."""
    if draft.new_instrument_id is not None:
        row = conn.execute(
            "SELECT * FROM instruments WHERE id = ?", (draft.new_instrument_id,)
        ).fetchone()
        if row is not None and int(row["id"]) != int(draft.instrument_id):
            canon = canonical_instrument_id(conn, int(row["id"]))
            target = conn.execute("SELECT * FROM instruments WHERE id = ?", (canon,)).fetchone()
            if target is not None:
                return replace(
                    draft,
                    new_instrument_id=canon,
                    new_isin=clean_isin(target["isin"]),
                    new_name=str(target["name"]).strip() or None,
                )
    if draft.new_isin:
        row = resolve_isin_row(conn, draft.new_isin)
        if row is not None and int(row["id"]) != int(draft.instrument_id):
            return replace(
                draft,
                new_instrument_id=int(row["id"]),
                new_isin=clean_isin(row["isin"]),
                new_name=str(row["name"]).strip() or draft.new_name,
            )
    return draft
