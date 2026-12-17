"""Settling depository (CDSL) rows against broker trades while importing (issue #14).

The matching rule itself is in `core/ledger/settlement.py`. This module reads the ledger for the
trades and stored depository rows that matter, plans what an import does with them, and appends the
resulting rows. Both import orders use it:

- A depository file arrives and the broker's trades are already in the ledger: rows the trades
  settle are stored as *settled* rows (they carry `settles` and count for no units while those trades
  are live). Rows nothing settles are asked about.
- A broker file arrives and depository credits are already stored: each credit the new trades settle
  is reversed and re-appended as a settled row (plus a remainder row for any part nothing settles).

Nothing is ever updated or deleted; the ledger only grows.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from chavanni.core.ingest.models import ParsedEvent
from chavanni.core.ledger.models import LedgerEvent
from chavanni.core.ledger.quality import is_bonus_credit
from chavanni.core.ledger.settlement import (
    CONFIRMED_TRANSFER_KEY,
    DEPOSITORY_ACCOUNT_KINDS,
    DEPOSITORY_TXN_KEY,
    SETTLED_QUANTITY_KEY,
    SETTLEMENT_WINDOW_DAYS,
    SETTLES_KEY,
    USER_ADDED_KEY,
    Allocation,
    BrokerTrade,
    DepositoryRow,
    broker_trades_of,
    classify_narration,
    consumed_capacity,
    is_depository_row,
    is_hand_made,
    is_market_sale,
    match_settlements,
    narration_of,
    partition_dormant,
    settles_entry,
)

ZERO = Decimal("0")
DEPOSITORY_SOURCE_KIND = "cdsl_dpc9"
BROKER_EVENT_TYPES = frozenset({"BUY", "SELL"})
DEPOSITORY_EVENT_TYPES = frozenset({"TRANSFER_IN", "TRANSFER_OUT"})

# Preview question kinds.
QUESTION_CREDIT = "credit"
QUESTION_BONUS = "bonus"
QUESTION_DEBIT = "debit"
QUESTION_MARKET_SALE = "market_sale"


@dataclass(frozen=True, slots=True)
class IncomingRow:
    """A row of the file being imported, with the PAN and instrument it resolves to."""

    row_index: int
    event: ParsedEvent
    pan: str | None
    instrument_id: int | None
    account_label: str
    ledger_event_id: int | None = None


@dataclass(frozen=True, slots=True)
class DepositoryDecision:
    """What to do with one incoming depository row."""

    row_index: int
    allocations: tuple[Allocation, ...]
    remainder: Decimal
    question: str | None  # a QUESTION_* kind when the user must decide about `remainder`
    reason: str
    # A debit the broker's trades do not explain is recorded on the account that holds the units
    # (the broker's), because lots are matched per account; None keeps it on the depository account.
    home_account_id: int | None = None

    @property
    def settled(self) -> Decimal:
        return sum((a.quantity for a in self.allocations), ZERO)


@dataclass(frozen=True, slots=True)
class StoredSettlement:
    """A depository row already in the ledger that incoming broker trades settle."""

    event: LedgerEvent
    account_label: str
    allocations: tuple[Allocation, ...]  # refs are incoming row indexes
    remainder: Decimal
    reason: str
    # The already-dormant part of this stored row when it was split by partition_dormant().
    existing_dormant: LedgerEvent | None = None

    @property
    def settled(self) -> Decimal:
        return sum((a.quantity for a in self.allocations), ZERO)


@dataclass(slots=True)
class SettlementPlan:
    incoming: dict[int, DepositoryDecision] = field(default_factory=dict)
    stored: list[StoredSettlement] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _AccountInfo:
    pan: str | None
    kind: str
    label: str


@dataclass(slots=True)
class _InstrumentEvents:
    effective: list[LedgerEvent] = field(default_factory=list)
    dormant: list[LedgerEvent] = field(default_factory=list)


def _load_live(
    conn: sqlite3.Connection, instrument_ids: Sequence[int]
) -> tuple[dict[tuple[str, int], _InstrumentEvents], dict[int, _AccountInfo]]:
    """Live demat/broker events of the given instruments, grouped by (PAN, instrument).

    Reversed rows are read too (issue #14 review): multi-hop edit/replace/undo lineage needs the
    whole chain, and a partly backed settlement keeps only its live capacity dormant.
    """
    out: dict[tuple[str, int], _InstrumentEvents] = defaultdict(_InstrumentEvents)
    accounts: dict[int, _AccountInfo] = {}
    ids = sorted(set(instrument_ids))
    if not ids:
        return out, accounts
    placeholders = ",".join("?" for _ in ids)
    kinds = ",".join("?" for _ in DEPOSITORY_ACCOUNT_KINDS)
    rows = conn.execute(
        f"""
        SELECT le.*, a.owner_pan AS a_pan, a.kind AS a_kind,
               a.institution AS a_inst, a.external_id AS a_ext,
               EXISTS (
                   SELECT 1 FROM ledger_events rev
                   WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
               ) AS is_reversed
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.instrument_id IN ({placeholders})
          AND le.event_type != 'REVERSAL'
          AND a.status = 'active' AND a.superseded_by IS NULL
          AND a.owner_pan IS NOT NULL AND a.kind IN ({kinds})
        ORDER BY le.trade_date ASC, le.id ASC
        """,
        (*ids, *DEPOSITORY_ACCOUNT_KINDS),
    ).fetchall()
    all_events: list[LedgerEvent] = []
    live_ids: set[int] = set()
    for r in rows:
        try:
            detail = json.loads(r["detail"] or "{}")
        except json.JSONDecodeError:
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        accounts[int(r["account_id"])] = _AccountInfo(r["a_pan"], r["a_kind"], f"{r['a_inst']} · {r['a_ext']}")
        ev = LedgerEvent(
            id=int(r["id"]),
            event_type=r["event_type"],
            account_id=int(r["account_id"]),
            instrument_id=int(r["instrument_id"]),
            trade_date=date.fromisoformat(r["trade_date"]),
            settle_date=None,
            quantity=Decimal(r["quantity"]),
            price=Decimal(r["price"]),
            amount=Decimal(r["amount"]),
            fees=Decimal(r["fees"]),
            currency=r["currency"],
            related_event_id=r["related_event_id"],
            source_kind=r["source_kind"],
            import_file_id=r["import_file_id"],
            dedup_key=r["dedup_key"],
            occurrence_index=int(r["occurrence_index"]),
            detail=detail,
        )
        all_events.append(ev)
        if not r["is_reversed"]:
            live_ids.add(ev.id)
    effective, dormant = partition_dormant(all_events, live_ids)
    for ev in effective:
        pan = accounts[ev.account_id].pan
        if pan is not None:
            out[(pan, ev.instrument_id)].effective.append(ev)
    for ev in dormant:
        pan = accounts[ev.account_id].pan
        if pan is not None:
            out[(pan, ev.instrument_id)].dormant.append(ev)
    return out, accounts


def _trade_text(allocs: Sequence[Allocation], trades_by_ref: Mapping[object, LedgerEvent], accounts: Mapping[int, _AccountInfo]) -> str:
    parts: list[str] = []
    for a in allocs:
        labels = sorted(
            {accounts[trades_by_ref[r].account_id].label for r in a.refs if r in trades_by_ref}
        )
        where = f" ({', '.join(labels)})" if labels else ""
        parts.append(f"net {a.side} of {a.quantity:f} on {a.trade_date.isoformat()}{where}")
    return "; ".join(parts)


def _qty(q: Decimal) -> str:
    s = format(q.normalize(), "f")
    return s


def _depository_reason(
    ev: ParsedEvent, settled: Decimal, remainder: Decimal, allocs_text: str, kind: str
) -> tuple[str | None, str]:
    """(question kind or None, preview text) for one incoming depository row."""
    side = "credit" if ev.event_type == "TRANSFER_IN" else "debit"
    narration = narration_of(ev.detail)
    if remainder <= ZERO:
        return None, f"Settles existing broker trades: {allocs_text}. No units are added."
    if ev.event_type == "TRANSFER_IN":
        qkind = QUESTION_BONUS if is_bonus_credit(ev.detail) else QUESTION_CREDIT
    elif is_market_sale(ev.event_type, ev.detail):
        qkind = QUESTION_MARKET_SALE
    else:
        qkind = QUESTION_DEBIT
    why = (
        f"The statement calls it '{narration}', which is not a broker trade. "
        if kind == "off_market" and narration
        else ""
    )
    if settled > ZERO:
        head = (
            f"{_qty(settled)} of {_qty(ev.quantity)} units settle existing broker trades ({allocs_text}); "
            f"{_qty(remainder)} units match no broker trade within {SETTLEMENT_WINDOW_DAYS} days before this {side}."
        )
    else:
        head = (
            f"{_qty(remainder)} units of this {side} match no broker trade within "
            f"{SETTLEMENT_WINDOW_DAYS} days before it. {why}"
        )
    if qkind == QUESTION_BONUS:
        tail = (
            "The statement calls this a bonus issue, whose cost is zero. Choose whether to add the units "
            "(cost \u20b90) or skip them."
        )
    elif qkind == QUESTION_CREDIT:
        tail = (
            "An off-market transfer or IPO allotment? Choose whether to add the units (cost unknown) or skip them. "
            "Adding counts them for now; a later broker tradebook that explains them will still settle them."
        )
    elif qkind == QUESTION_MARKET_SALE:
        tail = (
            "The statement calls this a market sale but gives no price, and no broker sell matches. "
            "Adding it counts the sale for now with unknown proceeds, left out of capital gains until you import the "
            "broker's tradebook; a later broker sell will still settle it. Skipping leaves the units in your holdings."
        )
    else:
        tail = (
            "A transfer out to another demat account? Choose whether to record it or skip it. "
            "Adding counts it for now; a later broker tradebook that explains it will still settle it."
        )
    return qkind, f"{head} {tail}".strip()


def plan_settlements(
    conn: sqlite3.Connection,
    rows: Sequence[IncomingRow],
    *,
    depository_file: bool,
) -> SettlementPlan:
    """Plan how the rows of an incoming file settle against the ledger (read only).

    `rows` are only the rows that would otherwise be added (not duplicates, not ignored).
    """
    plan = SettlementPlan()
    def _wanted(ev: ParsedEvent) -> bool:
        if depository_file:
            return ev.event_type in DEPOSITORY_EVENT_TYPES and bool(ev.detail.get(DEPOSITORY_TXN_KEY))
        return ev.event_type in BROKER_EVENT_TYPES

    relevant = [r for r in rows if r.pan and r.instrument_id is not None and _wanted(r.event)]
    if not relevant:
        return plan
    live, accounts = _load_live(conn, [int(r.instrument_id) for r in relevant])  # type: ignore[arg-type]

    groups: dict[tuple[str, int], list[IncomingRow]] = defaultdict(list)
    for r in relevant:
        groups[(str(r.pan), int(r.instrument_id))].append(r)  # type: ignore[arg-type]

    for key, group in groups.items():
        events = live.get(key)
        if events is None:
            continue
        if depository_file:
            _plan_depository_file(plan, group, events, accounts)
        else:
            _plan_broker_file(plan, group, events, accounts)
    return plan


def _plan_depository_file(
    plan: SettlementPlan,
    group: Sequence[IncomingRow],
    events: _InstrumentEvents,
    accounts: Mapping[int, _AccountInfo],
) -> None:
    trades = broker_trades_of(events.effective)
    if not trades:
        return  # nothing the broker lists for this instrument: a depository-only holding
    trades_by_ref = {ev.id: ev for ev in events.effective if ev.event_type in BROKER_EVENT_TYPES}
    dep_rows = [
        DepositoryRow(
            key=r.row_index,
            trade_date=r.event.trade_date,
            quantity=abs(r.event.quantity),
            side="in" if r.event.event_type == "TRANSFER_IN" else "out",
            kind=classify_narration(r.event.detail),
            order=r.row_index,
        )
        for r in group
    ]
    by_index = {r.row_index: r for r in group}
    source_account_ids = {
        aid
        for aid, info in accounts.items()
        if any(info.label == r.account_label for r in group)
    }
    for m in match_settlements(dep_rows, trades, consumed_capacity(events.dormant)):
        row = by_index[int(m.row.key)]  # type: ignore[call-overload]
        ev = row.event
        text = _trade_text(m.allocations, trades_by_ref, accounts)
        qkind, reason = _depository_reason(ev, m.settled, m.remainder, text, m.row.kind)
        home_account: int | None = None
        if ev.event_type == "TRANSFER_OUT" and m.remainder > ZERO:
            home_account, shortfall = _home_account(
                events, accounts, source_account_ids, ev.trade_date, m.remainder
            )
            if shortfall:
                reason = (
                    f"{reason} No single account holds enough units for this debit on {ev.trade_date.isoformat()}; "
                    "adding it uses the account holding the most units and leaves any shortfall unmatched."
                )
        plan.incoming[row.row_index] = DepositoryDecision(
            row_index=row.row_index,
            allocations=m.allocations,
            remainder=m.remainder,
            question=qkind,
            reason=reason,
            home_account_id=home_account,
        )


_ACQUISITION_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "DIVIDEND_REINVEST",
        "SWITCH_IN",
        "SWITCH_IN_MERGER",
        "SEGREGATION",
        "SGB_ISSUE",
        "TRANSFER_IN",
        "RSU_VEST",
    }
)
_DISPOSAL_TYPES = frozenset(
    {"SELL", "SWITCH_OUT", "SWITCH_OUT_MERGER", "REDEMPTION", "TRANSFER_OUT"}
)


def _account_balances_at(events: _InstrumentEvents, at_date: date) -> dict[int, Decimal]:
    """Units each account holds at the end of `at_date` from the live effective events."""
    balances: dict[int, Decimal] = defaultdict(Decimal)
    ordered = sorted(
        events.effective,
        key=lambda ev: (
            ev.trade_date,
            0 if ev.event_type in _ACQUISITION_TYPES else 1 if ev.event_type in _DISPOSAL_TYPES else 2,
            ev.id,
        ),
    )
    for ev in ordered:
        if ev.trade_date > at_date:
            continue
        qty = abs(ev.quantity)
        if ev.event_type in _ACQUISITION_TYPES:
            balances[ev.account_id] += qty
        elif ev.event_type in _DISPOSAL_TYPES:
            balances[ev.account_id] -= qty
    return balances


def _home_account(
    events: _InstrumentEvents,
    accounts: Mapping[int, _AccountInfo],
    source_account_ids: set[int],
    debit_date: date,
    quantity: Decimal,
) -> tuple[int | None, bool]:
    """Route a depository debit to an account holding enough units on `debit_date`.

    Returns `(account_id or None, shortfall)`. None keeps it on the source depository account when
    that account holds enough units. Otherwise the account with enough units is chosen (broker
    first, then most units, lowest id on a tie). If no single account has enough, the account
    holding the most units is chosen and `shortfall` is True so the preview can flag it.
    """
    balances = _account_balances_at(events, debit_date)
    if any(balances.get(aid, ZERO) >= quantity for aid in source_account_ids):
        return None, False
    candidates = [
        (aid, qty)
        for aid, qty in balances.items()
        if aid in accounts and accounts[aid].kind in DEPOSITORY_ACCOUNT_KINDS
    ]
    enough = [(aid, qty) for aid, qty in candidates if qty >= quantity]
    if enough:
        best = min(
            enough,
            key=lambda item: (
                0 if accounts[item[0]].kind == "broker" else 1,
                -item[1],
                item[0],
            ),
        )
        return best[0], False
    positive = [(aid, qty) for aid, qty in candidates if qty > ZERO]
    if positive:
        best = min(
            positive,
            key=lambda item: (
                0 if accounts[item[0]].kind == "broker" else 1,
                -item[1],
                item[0],
            ),
        )
        return best[0], True
    return None, True


def _plan_broker_file(
    plan: SettlementPlan,
    group: Sequence[IncomingRow],
    events: _InstrumentEvents,
    accounts: Mapping[int, _AccountInfo],
) -> None:
    stored = [
        ev
        for ev in events.effective
        if is_depository_row(ev) and not is_hand_made(ev.detail, ev.source_kind)
    ]
    if not stored:
        return
    incoming_ids = {r.ledger_event_id for r in group if r.ledger_event_id is not None}
    trades = [
        BrokerTrade(ev.id, ev.trade_date, abs(ev.quantity), "buy" if ev.event_type == "BUY" else "sell")
        for ev in events.effective
        if ev.event_type in ("BUY", "SELL")
        and not ev.detail.get(DEPOSITORY_TXN_KEY)
        and ev.id not in incoming_ids
    ]
    # Incoming rows use negative refs so commit can tell them apart from existing ledger event ids.
    trades.extend(
        BrokerTrade(
            -(r.row_index + 1),
            r.event.trade_date,
            abs(r.event.quantity),
            "buy" if r.event.event_type == "BUY" else "sell",
        )
        for r in group
    )
    dep_rows = [
        DepositoryRow(
            key=ev.id,
            trade_date=ev.trade_date,
            quantity=abs(ev.quantity),
            side="in" if ev.event_type == "TRANSFER_IN" else "out",
            kind=classify_narration(ev.detail),
            order=ev.id,
        )
        for ev in stored
    ]
    stored_by_id = {ev.id: ev for ev in stored}
    dormant_by_id = {ev.id: ev for ev in events.dormant}
    for m in match_settlements(dep_rows, trades, consumed_capacity(events.dormant)):
        if m.settled <= ZERO:
            continue
        ev = stored_by_id[int(m.row.key)]  # type: ignore[call-overload]
        days = "; ".join(
            f"net {a.side} of {a.quantity:f} on {a.trade_date.isoformat()}" for a in m.allocations
        )
        added_note = (
            " This row was added earlier; these trades now explain it."
            if ev.detail.get(USER_ADDED_KEY)
            or ev.detail.get(SETTLED_QUANTITY_KEY)
            or ev.detail.get(CONFIRMED_TRANSFER_KEY)
            else ""
        )
        plan.stored.append(
            StoredSettlement(
                event=ev,
                account_label=accounts[ev.account_id].label,
                allocations=m.allocations,
                remainder=m.remainder,
                reason=(
                    f"Settled by this file's trades ({days}); the units stay counted once, "
                    f"with the cost from the trades.{added_note}"
                ),
                existing_dormant=dormant_by_id.get(ev.id),
            )
        )


def _pick_target_account(
    balances: Mapping[int, Decimal],
    accounts: Mapping[int, _AccountInfo],
    quantity: Decimal,
    *,
    exclude_account_id: int | None = None,
) -> tuple[int | None, bool]:
    """Pick an account that can cover `quantity` at a date, or the largest one as a fallback."""
    candidates = [
        (aid, qty)
        for aid, qty in balances.items()
        if aid in accounts
        and accounts[aid].kind in DEPOSITORY_ACCOUNT_KINDS
        and aid != exclude_account_id
    ]
    enough = [(aid, qty) for aid, qty in candidates if qty >= quantity]
    if enough:
        best = min(
            enough,
            key=lambda item: (
                0 if accounts[item[0]].kind == "broker" else 1,
                -item[1],
                item[0],
            ),
        )
        return best[0], False
    positive = [(aid, qty) for aid, qty in candidates if qty > ZERO]
    if positive:
        best = min(
            positive,
            key=lambda item: (
                0 if accounts[item[0]].kind == "broker" else 1,
                -item[1],
                item[0],
            ),
        )
        return best[0], True
    return None, True


def plan_stored_debit_rehomes(
    conn: sqlite3.Connection,
    instrument_ids: Sequence[int],
    settled_account_ids: set[int],
) -> list[tuple[LedgerEvent, int]]:
    """Stored depository debits left without lots after their account's credits were settled.

    When a broker file settles the CDSL credit on a demat account, an unmatched debit on that same
    account can be left with no acquisitions. Move it to an account of the same PAN and instrument
    that holds enough units at the debit date (usually the broker account), so FIFO still sees the
    sale and tax keeps it flagged until a broker sell explains it.
    """
    if not settled_account_ids:
        return []
    live, accounts = _load_live(conn, instrument_ids)
    moves: list[tuple[LedgerEvent, int]] = []
    for events in live.values():
        debits = [
            ev
            for ev in events.effective
            if is_depository_row(ev)
            and ev.event_type == "TRANSFER_OUT"
            and ev.account_id in settled_account_ids
        ]
        planned_adjustments: dict[int, Decimal] = defaultdict(Decimal)
        for debit in debits:
            qty = abs(debit.quantity)
            if qty <= ZERO:
                continue
            balances = _account_balances_at(events, debit.trade_date)
            for aid, delta in planned_adjustments.items():
                balances[aid] = balances.get(aid, ZERO) + delta
            # `debit` is already in `events.effective`, so its own quantity is already subtracted:
            # a non-negative balance means the source account covers it and it must stay there.
            if balances.get(debit.account_id, ZERO) >= ZERO:
                continue
            target, _shortfall = _pick_target_account(
                balances, accounts, qty, exclude_account_id=debit.account_id
            )
            if target is not None and target != debit.account_id:
                moves.append((debit, target))
                planned_adjustments[debit.account_id] += qty
                planned_adjustments[target] -= qty
    return moves


# --------------------------------------------------------------------------------------
# Appending rows (commit)
# --------------------------------------------------------------------------------------


def scale_amount(amount: Decimal, part: Decimal, whole: Decimal) -> Decimal:
    if whole <= ZERO or part == whole:
        return amount
    return (amount * part / whole).quantize(Decimal("0.01"))


def settled_detail(
    base: Mapping[str, object],
    allocations: Sequence[Allocation],
    settled: Decimal,
    *,
    source_occurrence: int | None = None,
) -> dict[str, object]:
    detail = {k: v for k, v in base.items() if k not in (SETTLES_KEY, CONFIRMED_TRANSFER_KEY)}
    detail[SETTLES_KEY] = [settles_entry(a) for a in allocations]
    detail[SETTLED_QUANTITY_KEY] = str(settled)
    if source_occurrence is not None:
        detail["source_occurrence_index"] = int(source_occurrence)
    return detail


def remainder_detail(
    base: Mapping[str, object],
    settled: Decimal,
    *,
    confirmed: bool,
    remainder_of: int | None = None,
    source_occurrence: int | None = None,
) -> dict[str, object]:
    """Detail for the unmatched part of a depository row.

    An `add` answer no longer sets `confirmed_transfer`: those units are counted only until a later
    broker tradebook explains them, and then they settle through an append-only reversal like any
    other depository row. Non-market narrations still never match on their own.
    """
    detail = {k: v for k, v in base.items() if k not in (SETTLES_KEY, CONFIRMED_TRANSFER_KEY)}
    if settled > ZERO:
        detail[SETTLED_QUANTITY_KEY] = str(settled)
    if remainder_of is not None:
        detail["remainder_of_event_id"] = remainder_of
    if confirmed:
        detail[USER_ADDED_KEY] = True
    if source_occurrence is not None:
        detail["source_occurrence_index"] = int(source_occurrence)
    return detail


def append_settlement_reversal(
    conn: sqlite3.Connection, target: sqlite3.Row, import_file_id: int, now: str
) -> None:
    """Reverse a stored depository row because broker trades now settle it.

    Unlike a replace-existing reversal this does not say the row was replaced by the importing
    file: undoing that file must not bring the original back, since the settled copy appended next to
    this reversal counts again by itself once its trades are gone.
    """
    dkey = hashlib.sha256(f"REVERSAL|{target['id']}|SETTLE|{import_file_id}".encode()).hexdigest()[:32]
    conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, related_event_id,
            source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at
        ) VALUES ('REVERSAL', ?, ?, ?, ?, ?, ?, ?, '0', ?, ?, 'reversal', ?, ?, 0, ?, ?)
        """,
        (
            target["account_id"],
            target["instrument_id"],
            target["trade_date"],
            target["settle_date"],
            target["quantity"],
            target["price"],
            target["amount"],
            target["currency"],
            target["id"],
            import_file_id,
            dkey,
            json.dumps(
                {
                    "reversed_event_id": target["id"],
                    "reason": "settled_by_broker_import",
                    "settled_by_import_file_id": import_file_id,
                }
            ),
            now,
        ),
    )
