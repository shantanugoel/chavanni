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
from chavanni.core.ledger.engine import (
    BONUS_WHOLE_UNIT_KINDS,
    corporate_action_order,
    load_ledger,
    pending_bonus_units,
    replay_lots,
)
from chavanni.core.ledger.models import (
    HUNDRED,
    ZERO,
    BonusEffect,
    CorporateAction,
    Ledger,
    OpenLot,
    ReplayResult,
)
from chavanni.core.ledger.quality import is_bonus_credit

# The kinds the replay applies. A merger or an ISIN change would be stored and then ignored, so they
# are refused until the engine supports them (#26).
SUPPORTED_KINDS = ("SPLIT", "BONUS", "DEMERGER")
KIND_WORDS = {"SPLIT": "split", "BONUS": "bonus", "DEMERGER": "demerger"}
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


def parse_draft(
    *,
    instrument_id: int,
    action_kind: str,
    ex_date: object,
    record_date: object = None,
    allotment_date: object = None,
    ratio_num: object,
    ratio_den: object,
    retained_cost_pct: object = None,
) -> ActionDraft:
    """Check what a user typed; raises `CorporateActionError` with a clear message."""
    kind = str(action_kind or "").strip().upper()
    if kind not in SUPPORTED_KINDS:
        raise CorporateActionError(
            f"Unsupported corporate action kind. Use one of: {', '.join(SUPPORTED_KINDS)}."
        )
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
    num_name, den_name = (
        ("new shares", "old shares")
        if kind == "SPLIT"
        else ("new shares", "shares held")
    )
    num = _parse_ratio(ratio_num, num_name)
    den = _parse_ratio(ratio_den, den_name)
    if kind == "SPLIT" and num == den:
        raise CorporateActionError("A split with the same number of old and new shares changes nothing.")
    retained: Decimal | None = None
    if retained_cost_pct not in (None, ""):
        if kind != "DEMERGER":
            raise CorporateActionError("The retained cost percentage applies to a demerger only.")
        retained = _parse_retained_cost(retained_cost_pct)
    elif kind == "DEMERGER":
        retained = HUNDRED
    if isinstance(instrument_id, bool) or not isinstance(instrument_id, int):
        raise CorporateActionError("The instrument id must be a whole number.")
    return ActionDraft(kind, instrument_id, ex, allot, num, den, retained, record)


def _shares(count: Decimal) -> str:
    return "share" if count == 1 else "shares"


def describe(kind: str, num: Decimal, den: Decimal, retained_cost_pct: Decimal | None = None) -> str:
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
        return f"Demerger: {kept}% of the cost stays with the old shares"
    return kind.title()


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
    return json.dumps(detail)


def _insert(
    conn: sqlite3.Connection, draft: ActionDraft, *, replaces_id: int | None, source: str
) -> int:
    return int(
        conn.execute(
            """
            INSERT INTO corporate_actions (
                instrument_id, action_kind, ex_date, record_date, allotment_date, ratio_num,
                ratio_den, detail, source, created_at, replaces_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        detail=(
            {"retained_cost_pct": plain(draft.retained_cost_pct)}
            if draft.retained_cost_pct is not None
            else {}
        ),
        source=MANUAL_SOURCE,
        allotment_date=draft.allotment_date,
    )


def _replay_actions(
    ledger: Ledger,
    instrument_id: int,
    actions: list[CorporateAction],
    *,
    as_of: date | None = None,
) -> ReplayResult:
    """The engine's own replay of one instrument with `actions`. Writes nothing."""
    scoped = replace(
        ledger,
        events=[ev for ev in ledger.events if ev.instrument_id == instrument_id],
        corporate_actions={instrument_id: sorted(actions, key=corporate_action_order)},
        memo={k: v for k, v in ledger.memo.items() if k in ("_source_events", "_settlement_matches")},
    )
    return replay_lots(scoped, as_of=as_of)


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
    ledger = load_ledger(conn, instrument_ids=[draft.instrument_id])
    if draft.instrument_id not in ledger.instruments:
        raise CorporateActionNotFound("Instrument not found.")
    saved = list(ledger.corporate_actions.get(draft.instrument_id, []))
    kept = [ca for ca in saved if ca.id != replacing_id]
    new_id = max((ca.id for ca in saved), default=0) + 1
    rep = _replay_actions(
        ledger, draft.instrument_id, kept + [_action_from_draft(draft, new_id)]
    )
    _check_units_limit(_replay_actions(ledger, draft.instrument_id, saved), rep)


def create_action(conn: sqlite3.Connection, draft: ActionDraft) -> int:
    """Save a new action entered by hand. Never replaces a saved one."""
    require_events(conn, draft.instrument_id)
    with write_tx(conn):
        if _live_clash(conn, draft, ignoring_id=None):
            raise _clash_error(draft)
        _validate_draft_units(conn, draft, None)
        return _insert(conn, draft, replaces_id=None, source=MANUAL_SOURCE)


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
        if _live_clash(conn, draft, ignoring_id=action_id):
            raise _clash_error(draft)
        _validate_draft_units(conn, draft, action_id)
        conn.execute(
            "UPDATE corporate_actions SET retired_at = ?, retired_reason = 'edited' WHERE id = ?",
            (clock.now_utc().isoformat(), action_id),
        )
        return _insert(conn, draft, replaces_id=action_id, source=MANUAL_SOURCE)


def delete_action(conn: sqlite3.Connection, action_id: int) -> None:
    """Retire the action. Its row stays as history and is not replayed."""
    with write_tx(conn):
        _live_row(conn, action_id)
        conn.execute(
            "UPDATE corporate_actions SET retired_at = ?, retired_reason = 'deleted' WHERE id = ?",
            (clock.now_utc().isoformat(), action_id),
        )


def draft_of_row(row: sqlite3.Row | dict[str, Any]) -> ActionDraft:
    """The values of a stored action, as a draft (used to pre-fill an edit)."""
    detail = json.loads(row["detail"] or "{}")
    retained = detail.get("retained_cost_pct")
    return ActionDraft(
        action_kind=row["action_kind"],
        instrument_id=int(row["instrument_id"]),
        ex_date=date.fromisoformat(row["ex_date"]),
        allotment_date=date.fromisoformat(row["allotment_date"]) if row["allotment_date"] else None,
        ratio_num=Decimal(row["ratio_num"]),
        ratio_den=Decimal(row["ratio_den"]),
        retained_cost_pct=Decimal(str(retained)) if retained not in (None, "") else None,
        record_date=date.fromisoformat(row["record_date"]) if row["record_date"] else None,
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
    before_lots = _lots_by_account(before_rep, instrument_id)
    after_lots = _lots_by_account(after_rep, instrument_id)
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
        description = describe(draft.action_kind, draft.ratio_num, draft.ratio_den, draft.retained_cost_pct)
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
            if any(
                ev.instrument_id == instrument_id
                and ev.event_type in {"BUY", "TRANSFER_IN", "OPENING_LOT", "BONUS", "DIVIDEND_REINVEST"}
                and is_bonus_credit(ev.detail)
                and ev.id not in after_rep.matched_statement_bonus_credits
                for ev in ledger.events
            ):
                warnings.append(
                    "A bonus credit is already imported for this instrument, so saving another "
                    "bonus here may count it twice. Check the imported transactions first."
                )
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
