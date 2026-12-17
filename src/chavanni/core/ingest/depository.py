"""Planning depository (CDSL) settlement for preview and commit (issue #14).

The matching rule itself is in `core/ledger/settlement.py` and is derived at read time by
`load_ledger`. This module runs the same matcher over the ledger plus the rows of a file being
previewed or committed, to label incoming rows `settles`, `question` or `new` and to explain which
stored depository rows the file's broker trades now settle. Preview and commit both read the ledger;
nothing here writes to it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from chavanni.core.ingest.models import ParsedEvent
from chavanni.core.ledger.models import Account, LedgerEvent
from chavanni.core.ledger.quality import is_bonus_credit
from chavanni.core.ledger.settlement import (
    DEPOSITORY_ACCOUNT_KINDS,
    DEPOSITORY_TXN_KEY,
    KIND_OFF_MARKET,
    SETTLEMENT_WINDOW_DAYS,
    USER_ADDED_KEY,
    Allocation,
    classify_narration,
    is_depository_row,
    is_market_sale,
    match_live_events,
    narration_of,
)

ZERO = Decimal("0")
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
    account_identity: tuple[str, str, str]

    @property
    def account_label(self) -> str:
        _, institution, external_id = self.account_identity
        return f"{institution} · {external_id}"


@dataclass(frozen=True, slots=True)
class DepositoryDecision:
    """What to do with one incoming depository row."""

    row_index: int
    allocations: tuple[Allocation, ...]
    remainder: Decimal
    question: str | None  # a QUESTION_* kind when the user must decide about `remainder`
    reason: str

    @property
    def settled(self) -> Decimal:
        return sum((a.quantity for a in self.allocations), ZERO)


@dataclass(frozen=True, slots=True)
class StoredSettlement:
    """A depository row already in the ledger that incoming broker trades now settle."""

    event: LedgerEvent
    account_label: str
    allocations: tuple[Allocation, ...]
    remainder: Decimal
    reason: str

    @property
    def settled(self) -> Decimal:
        return sum((a.quantity for a in self.allocations), ZERO)


@dataclass(slots=True)
class SettlementPlan:
    incoming: dict[int, DepositoryDecision] = field(default_factory=dict)
    stored: list[StoredSettlement] = field(default_factory=list)


def _trade_text(
    allocs: Sequence[Allocation],
    events_by_id: Mapping[int, LedgerEvent],
    labels: Mapping[int, str],
) -> str:
    parts: list[str] = []
    for a in allocs:
        where_labels = sorted(
            {
                labels[events_by_id[ref].account_id]
                for ref in a.refs
                if ref in events_by_id
                and events_by_id[ref].account_id in labels
            }
        )
        where = f" ({', '.join(where_labels)})" if where_labels else ""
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
        if kind == KIND_OFF_MARKET and narration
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


def _load_source_events(
    conn: sqlite3.Connection, instrument_ids: Sequence[int]
) -> tuple[list[LedgerEvent], dict[int, Account], dict[int, str]]:
    """Live source events of the given instruments on active demat/broker accounts."""
    ids = sorted(set(int(i) for i in instrument_ids))
    events: list[LedgerEvent] = []
    accounts: dict[int, Account] = {}
    labels: dict[int, str] = {}
    if not ids:
        return events, accounts, labels
    placeholders = ",".join("?" for _ in ids)
    kinds = ",".join("?" for _ in DEPOSITORY_ACCOUNT_KINDS)
    rows = conn.execute(
        f"""
        SELECT le.*, a.owner_pan AS a_pan, a.kind AS a_kind,
               a.institution AS a_inst, a.external_id AS a_ext
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.instrument_id IN ({placeholders})
          AND le.event_type IN ('BUY', 'SELL', 'TRANSFER_IN', 'TRANSFER_OUT')
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
          AND a.status = 'active' AND a.superseded_by IS NULL
          AND a.owner_pan IS NOT NULL AND a.kind IN ({kinds})
        ORDER BY le.trade_date ASC, le.id ASC
        """,
        (*ids, *DEPOSITORY_ACCOUNT_KINDS),
    ).fetchall()
    for r in rows:
        aid = int(r["account_id"])
        if aid not in accounts:
            accounts[aid] = Account(
                id=aid,
                kind=str(r["a_kind"]),
                institution=str(r["a_inst"] or ""),
                external_id=str(r["a_ext"] or ""),
                owner_pan=r["a_pan"],
                holding_pattern="single",
                owner_confirmed_at=None,
                status="active",
                superseded_by=None,
            )
            labels[aid] = f"{r['a_inst']} · {r['a_ext']}"
        try:
            detail = json.loads(r["detail"] or "{}")
        except json.JSONDecodeError:
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        events.append(
            LedgerEvent(
                id=int(r["id"]),
                event_type=r["event_type"],
                account_id=aid,
                instrument_id=int(r["instrument_id"]),
                trade_date=date.fromisoformat(r["trade_date"]),
                settle_date=date.fromisoformat(r["settle_date"]) if r["settle_date"] else None,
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
    return events, accounts, labels


def _synthetic(
    row: IncomingRow, instrument_id: int, source_kind: str,
) -> tuple[LedgerEvent, Account]:
    ev = row.event
    acc_id = -(row.row_index + 1)
    kind, institution, external_id = row.account_identity
    acc = Account(
        id=acc_id,
        kind=kind,
        institution=institution,
        external_id=external_id,
        owner_pan=row.pan,
        holding_pattern="single",
        owner_confirmed_at=None,
        status="active",
        superseded_by=None,
    )
    ledger_ev = LedgerEvent(
        id=acc_id,
        event_type=ev.event_type,
        account_id=acc_id,
        instrument_id=instrument_id,
        trade_date=ev.trade_date,
        settle_date=ev.settle_date,
        quantity=ev.quantity,
        price=ev.price,
        amount=ev.amount,
        fees=ev.fees,
        currency=ev.currency,
        related_event_id=None,
        source_kind=source_kind,
        import_file_id=None,
        dedup_key=ev.dedup_key,
        occurrence_index=ev.occurrence_index,
        detail=dict(ev.detail),
    )
    return ledger_ev, acc


def plan_settlements(
    conn: sqlite3.Connection,
    rows: Sequence[IncomingRow],
    *,
    source_kind: str,
    replaced_ids: frozenset[int] = frozenset(),
) -> SettlementPlan:
    """Plan how the rows of an incoming file settle against the ledger (read only).

    `rows` are only the rows that would otherwise be added (not duplicates, not ignored).
    """
    plan = SettlementPlan()

    relevant = [
        (r, r.instrument_id)
        for r in rows
        if r.pan and r.instrument_id is not None and r.account_identity[0] in DEPOSITORY_ACCOUNT_KINDS
        and (
            r.event.event_type in BROKER_EVENT_TYPES
            or (
                r.event.event_type in DEPOSITORY_EVENT_TYPES
                and r.event.detail.get(DEPOSITORY_TXN_KEY)
            )
        )
    ]
    if not relevant:
        return plan

    real_events, real_accounts, labels = _load_source_events(
        conn, [instrument_id for _, instrument_id in relevant]
    )
    events_by_id: dict[int, LedgerEvent] = {ev.id: ev for ev in real_events}
    all_events = [ev for ev in real_events if ev.id not in replaced_ids]
    accounts: dict[int, Account] = dict(real_accounts)
    incoming_depository: list[IncomingRow] = []
    incoming_groups: set[tuple[str, int]] = set()
    for r, instrument_id in relevant:
        syn_ev, syn_acc = _synthetic(r, instrument_id, source_kind)
        all_events.append(syn_ev)
        accounts[syn_acc.id] = syn_acc
        labels[syn_acc.id] = r.account_label
        events_by_id[syn_ev.id] = syn_ev
        if is_depository_row(syn_ev):
            incoming_depository.append(r)
        else:
            incoming_groups.add((str(r.pan), instrument_id))

    combined = match_live_events(all_events, accounts)

    for r in incoming_depository:
        m = combined.get(-(r.row_index + 1))
        if m is None:
            continue  # no broker trades for this PAN and instrument: stays `new`
        ev = r.event
        alloc_text = _trade_text(m.allocations, events_by_id, labels)
        qkind, reason = _depository_reason(
            ev, m.settled, m.remainder, alloc_text, classify_narration(ev.detail),
        )
        plan.incoming[r.row_index] = DepositoryDecision(
            row_index=r.row_index,
            allocations=m.allocations,
            remainder=m.remainder,
            question=qkind,
            reason=reason,
        )
    if not incoming_groups:
        return plan

    # Broker file: report stored depository rows whose settled quantity this file increases.
    baseline = match_live_events(real_events, real_accounts)
    for ev in real_events:
        if ev.id in replaced_ids or not is_depository_row(ev):
            continue
        acc = real_accounts.get(ev.account_id)
        if acc is None or acc.owner_pan is None:
            continue
        if (acc.owner_pan, ev.instrument_id) not in incoming_groups:
            continue
        before = baseline.get(ev.id)
        after = combined.get(ev.id)
        before_settled = before.settled if before is not None else ZERO
        after_settled = after.settled if after is not None else ZERO
        if after is None or after_settled <= before_settled:
            continue
        qty = abs(ev.quantity)
        remainder = max(ZERO, qty - after_settled)
        days = _trade_text(after.allocations, events_by_id, labels)
        added_note = (
            " This row was added earlier; these trades now explain it."
            if ev.detail.get(USER_ADDED_KEY)
            else ""
        )
        plan.stored.append(
            StoredSettlement(
                event=ev,
                account_label=labels.get(ev.account_id, ""),
                allocations=after.allocations,
                remainder=remainder,
                reason=(
                    f"Settled by this file's trades ({days}); the units stay counted once, "
                    f"with the cost from the trades.{added_note}"
                ),
            )
        )
    return plan
