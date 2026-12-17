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
from chavanni.core.ledger.settlement import (
    CONFIRMED_TRANSFER_KEY,
    DEPOSITORY_ACCOUNT_KINDS,
    DEPOSITORY_TXN_KEY,
    SETTLED_QUANTITY_KEY,
    SETTLEMENT_WINDOW_DAYS,
    SETTLES_KEY,
    Allocation,
    BrokerTrade,
    DepositoryRow,
    broker_trades_of,
    classify_narration,
    consumed_capacity,
    is_depository_row,
    is_dormant,
    is_hand_made,
    is_market_sale,
    lineage_ids,
    match_settlements,
    narration_of,
    settles_entry,
)

ZERO = Decimal("0")
DEPOSITORY_SOURCE_KIND = "cdsl_dpc9"
BROKER_EVENT_TYPES = frozenset({"BUY", "SELL"})
DEPOSITORY_EVENT_TYPES = frozenset({"TRANSFER_IN", "TRANSFER_OUT"})

# Preview question kinds.
QUESTION_CREDIT = "credit"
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
    """Live demat/broker events of the given instruments, grouped by (PAN, instrument)."""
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
               a.institution AS a_inst, a.external_id AS a_ext
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.instrument_id IN ({placeholders})
          AND le.event_type != 'REVERSAL'
          AND a.status = 'active' AND a.superseded_by IS NULL
          AND a.owner_pan IS NOT NULL AND a.kind IN ({kinds})
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.trade_date ASC, le.id ASC
        """,
        (*ids, *DEPOSITORY_ACCOUNT_KINDS),
    ).fetchall()
    events: list[LedgerEvent] = []
    for r in rows:
        try:
            detail = json.loads(r["detail"] or "{}")
        except json.JSONDecodeError:
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        accounts[int(r["account_id"])] = _AccountInfo(r["a_pan"], r["a_kind"], f"{r['a_inst']} · {r['a_ext']}")
        events.append(
            LedgerEvent(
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
        )
    lineage = lineage_ids((ev.id, ev.detail) for ev in events)
    for ev in events:
        pan = accounts[ev.account_id].pan
        if pan is None:
            continue
        bucket = out[(pan, ev.instrument_id)]
        if is_dormant(ev.detail, lineage):
            bucket.dormant.append(ev)
        else:
            bucket.effective.append(ev)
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
        qkind = QUESTION_CREDIT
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
    if qkind == QUESTION_CREDIT:
        tail = "An off-market transfer, IPO allotment or bonus? Choose whether to add the units (cost unknown) or skip them."
    elif qkind == QUESTION_MARKET_SALE:
        tail = (
            "The statement calls this a market sale but gives no price, and no broker sell matches. "
            "Adding it records a sale with unknown proceeds, left out of capital gains until you import the "
            "broker's tradebook; skipping leaves the units in your holdings."
        )
    else:
        tail = "A transfer out to another demat account? Choose whether to record it or skip it."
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
    home_account = _home_account(events)
    for m in match_settlements(dep_rows, trades, consumed_capacity(events.dormant)):
        row = by_index[int(m.row.key)]  # type: ignore[call-overload]
        ev = row.event
        text = _trade_text(m.allocations, trades_by_ref, accounts)
        qkind, reason = _depository_reason(ev, m.settled, m.remainder, text, m.row.kind)
        plan.incoming[row.row_index] = DepositoryDecision(
            row_index=row.row_index,
            allocations=m.allocations,
            remainder=m.remainder,
            question=qkind,
            reason=reason,
            home_account_id=home_account if ev.event_type == "TRANSFER_OUT" else None,
        )


def _home_account(events: _InstrumentEvents) -> int | None:
    """The account whose lots a depository debit would consume, when it is not the depository's.

    None when a depository account holds acquisitions of its own (its lots are used); otherwise the
    broker account with the most bought units (lowest id on a tie).
    """
    if any(ev.event_type == "TRANSFER_IN" for ev in events.effective):
        return None
    bought: dict[int, Decimal] = defaultdict(Decimal)
    for ev in events.effective:
        if ev.event_type == "BUY" and not ev.detail.get(DEPOSITORY_TXN_KEY):
            bought[ev.account_id] += abs(ev.quantity)
    if not bought:
        return None
    return min(bought, key=lambda a: (-bought[a], a))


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
    trades = [
        BrokerTrade(r.row_index, r.event.trade_date, abs(r.event.quantity), "buy" if r.event.event_type == "BUY" else "sell")
        for r in group
    ]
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
    for m in match_settlements(dep_rows, trades):
        if m.settled <= ZERO:
            continue
        ev = stored_by_id[int(m.row.key)]  # type: ignore[call-overload]
        days = "; ".join(
            f"net {a.side} of {a.quantity:f} on {a.trade_date.isoformat()}" for a in m.allocations
        )
        plan.stored.append(
            StoredSettlement(
                event=ev,
                account_label=accounts[ev.account_id].label,
                allocations=m.allocations,
                remainder=m.remainder,
                reason=f"Settled by this file's trades ({days}); the units stay counted once, with the cost from the trades.",
            )
        )


# --------------------------------------------------------------------------------------
# Appending rows (commit)
# --------------------------------------------------------------------------------------


def scale_amount(amount: Decimal, part: Decimal, whole: Decimal) -> Decimal:
    if whole <= ZERO or part == whole:
        return amount
    return (amount * part / whole).quantize(Decimal("0.01"))


def settled_detail(
    base: Mapping[str, object], allocations: Sequence[Allocation], settled: Decimal
) -> dict[str, object]:
    detail = {k: v for k, v in base.items() if k not in (SETTLES_KEY, CONFIRMED_TRANSFER_KEY)}
    detail[SETTLES_KEY] = [settles_entry(a) for a in allocations]
    detail[SETTLED_QUANTITY_KEY] = str(settled)
    return detail


def remainder_detail(
    base: Mapping[str, object], settled: Decimal, *, confirmed: bool, remainder_of: int | None = None
) -> dict[str, object]:
    detail = {k: v for k, v in base.items() if k not in (SETTLES_KEY, CONFIRMED_TRANSFER_KEY)}
    if settled > ZERO:
        detail[SETTLED_QUANTITY_KEY] = str(settled)
    if confirmed:
        detail[CONFIRMED_TRANSFER_KEY] = True
    if remainder_of is not None:
        detail["remainder_of_event_id"] = remainder_of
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
