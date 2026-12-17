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
from collections import defaultdict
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
    depository_order_key,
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


def _question_kind_for(ev: ParsedEvent) -> str:
    if ev.event_type == "TRANSFER_IN":
        return QUESTION_BONUS if is_bonus_credit(ev.detail) else QUESTION_CREDIT
    if is_market_sale(ev.event_type, ev.detail):
        return QUESTION_MARKET_SALE
    return QUESTION_DEBIT


def _depository_reason(
    ev: ParsedEvent, settled: Decimal, remainder: Decimal, allocs_text: str, kind: str
) -> tuple[str | None, str]:
    """(question kind or None, preview text) for one incoming depository row."""
    side = "credit" if ev.event_type == "TRANSFER_IN" else "debit"
    narration = narration_of(ev.detail)
    if remainder <= ZERO:
        return None, f"Settles existing broker trades: {allocs_text}. No units are added."
    qkind = _question_kind_for(ev)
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


def _displacement_reason(
    ev: ParsedEvent,
    settled: Decimal,
    own_remainder: Decimal,
    extra: Decimal,
    allocs_text: str,
    kind: str,
    lost_text: str,
) -> tuple[str, str]:
    side = "credit" if ev.event_type == "TRANSFER_IN" else "debit"
    narration = narration_of(ev.detail)
    qkind = _question_kind_for(ev)
    why = (
        f"The statement calls it '{narration}', which is not a broker trade. "
        if kind == KIND_OFF_MARKET and narration
        else ""
    )
    if own_remainder > ZERO:
        if settled > ZERO:
            head = (
                f"{_qty(settled)} of {_qty(ev.quantity)} units settle existing broker trades "
                f"({allocs_text}); {_qty(own_remainder)} units match no broker trade within "
                f"{SETTLEMENT_WINDOW_DAYS} days before this {side}. {why}"
            )
        else:
            head = (
                f"{_qty(own_remainder)} units of this {side} match no broker trade within "
                f"{SETTLEMENT_WINDOW_DAYS} days before it. {why}"
            )
        displaced = (
            f"Adding this row also takes the broker match from stored depository units ({lost_text}), "
            f"leaving {_qty(extra)} more unit(s) unexplained by broker trades."
        )
    else:
        head = (
            f"{_qty(ev.quantity)} units of this {side} settle existing broker trades "
            f"({allocs_text}), but adding this row takes the match from stored depository units "
            f"({lost_text}), leaving {_qty(extra)} unit(s) unexplained by broker trades."
        )
        displaced = ""
    total_add = own_remainder + extra
    if qkind == QUESTION_BONUS:
        tail = (
            f"Choose whether to add this row (counts {_qty(total_add)} unit(s) at cost "
            f"\u20b90) or skip it."
        )
    elif qkind == QUESTION_CREDIT:
        tail = (
            f"Choose whether to add this row (counts {_qty(total_add)} extra unit(s), cost unknown) "
            "or skip it (leaves holdings unchanged)."
        )
    elif qkind == QUESTION_MARKET_SALE:
        tail = (
            f"Choose whether to add this row (counts {_qty(total_add)} unit(s) as a sale with "
            "unknown proceeds) or skip it (leaves holdings unchanged)."
        )
    else:
        tail = (
            f"Choose whether to record this row (counts {_qty(total_add)} extra unit(s), cost unknown) "
            "or skip it (leaves holdings unchanged)."
        )
    return qkind, " ".join(part for part in (head, displaced, tail) if part)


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
    Preview labels carry the net effect on depository units: an incoming row that takes a broker
    trade match away from an already-stored row is a question for the units that would wake up.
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
    base_events = [ev for ev in real_events if ev.id not in replaced_ids]
    all_events = list(base_events)
    accounts: dict[int, Account] = dict(real_accounts)
    incoming_depository: list[IncomingRow] = []
    incoming_groups: set[tuple[str, int]] = set()
    synthetic_by_row: dict[int, LedgerEvent] = {}
    for r, instrument_id in relevant:
        syn_ev, syn_acc = _synthetic(r, instrument_id, source_kind)
        all_events.append(syn_ev)
        accounts[syn_acc.id] = syn_acc
        labels[syn_acc.id] = r.account_label
        events_by_id[syn_ev.id] = syn_ev
        synthetic_by_row[r.row_index] = syn_ev
        if is_depository_row(syn_ev):
            incoming_depository.append(r)
        else:
            incoming_groups.add((str(r.pan), instrument_id))

    baseline = match_live_events(base_events, real_accounts)
    combined = match_live_events(all_events, accounts)

    def _usage(match: object) -> dict[tuple[str, date], Decimal]:
        usage: dict[tuple[str, date], Decimal] = defaultdict(lambda: ZERO)
        allocations = getattr(match, "allocations", ())
        for a in allocations:
            usage[(a.side, a.trade_date)] += a.quantity
        return usage

    stored_net = ZERO
    day_loss: dict[tuple[str, date], Decimal] = defaultdict(lambda: ZERO)
    lost_stored: list[tuple[LedgerEvent, Decimal, str]] = []
    for ev in base_events:
        if not is_depository_row(ev):
            continue
        before_m = baseline.get(ev.id)
        after_m = combined.get(ev.id)
        before_settled = before_m.settled if before_m is not None else ZERO
        after_settled = after_m.settled if after_m is not None else ZERO
        if before_settled == after_settled:
            continue
        stored_net += before_settled - after_settled
        if after_settled < before_settled:
            lost_stored.append(
                (ev, before_settled - after_settled, labels.get(ev.account_id, ""))
            )
        before_use = _usage(before_m)
        after_use = _usage(after_m)
        for key in set(before_use) | set(after_use):
            day_loss[key] += before_use.get(key, ZERO) - after_use.get(key, ZERO)

    infos: dict[int, tuple[IncomingRow, object | None, Decimal]] = {}
    for r in incoming_depository:
        m = combined.get(-(r.row_index + 1))
        qty = abs(r.event.quantity)
        own_remainder = max(ZERO, qty - (m.settled if m is not None else ZERO))
        infos[r.row_index] = (r, m, own_remainder)

    extra_by_row: dict[int, Decimal] = {}
    if stored_net > ZERO and incoming_depository:
        allocated_on: dict[tuple[str, date], dict[int, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        for r_idx, (_, m, _) in infos.items():
            if m is None:
                continue
            for a in m.allocations:
                allocated_on[(a.side, a.trade_date)][r_idx] += a.quantity
        scores: dict[int, Decimal] = {r_idx: ZERO for r_idx in infos}
        for key, by_row in allocated_on.items():
            loss = day_loss.get(key, ZERO)
            if loss <= ZERO:
                continue
            total_alloc = sum(by_row.values(), ZERO)
            if total_alloc <= ZERO:
                continue
            for r_idx, qty in by_row.items():
                scores[r_idx] += loss * qty / total_alloc
        ordered_rows = sorted(
            incoming_depository,
            key=lambda r: depository_order_key(
                synthetic_by_row[r.row_index],
                accounts[synthetic_by_row[r.row_index].account_id],
            ),
        )
        ordered_ids = [r.row_index for r in ordered_rows]
        caps: dict[int, Decimal] = {}
        for r_idx in ordered_ids:
            m = infos[r_idx][1]
            caps[r_idx] = m.settled if m is not None else ZERO
        active = [r_idx for r_idx in ordered_ids if caps[r_idx] > ZERO]
        if not active:
            active = ordered_ids
        weights = {r_idx: scores.get(r_idx, ZERO) for r_idx in active}
        if sum(weights.values(), ZERO) <= ZERO:
            weights = {r_idx: Decimal("1") for r_idx in active}
        remaining = stored_net
        while remaining > ZERO and active:
            total_weight = sum((weights[r_idx] for r_idx in active), ZERO)
            if total_weight <= ZERO:
                weights = {r_idx: Decimal("1") for r_idx in active}
                total_weight = Decimal(len(active))
            capped_now: list[tuple[int, Decimal]] = []
            for r_idx in active:
                share = remaining * weights[r_idx] / total_weight
                room = caps[r_idx] - extra_by_row.get(r_idx, ZERO)
                if share >= room:
                    capped_now.append((r_idx, room))
            if capped_now:
                capped_ids = set()
                for r_idx, room in capped_now:
                    if room > ZERO:
                        extra_by_row[r_idx] = extra_by_row.get(r_idx, ZERO) + room
                        remaining -= room
                    capped_ids.add(r_idx)
                active = [r_idx for r_idx in active if r_idx not in capped_ids]
                continue
            distributed = ZERO
            for idx, r_idx in enumerate(active):
                if idx == len(active) - 1:
                    share = remaining - distributed
                else:
                    share = (remaining * weights[r_idx] / total_weight).quantize(
                        Decimal("0.000000000001")
                    )
                if share > ZERO:
                    extra_by_row[r_idx] = extra_by_row.get(r_idx, ZERO) + share
                    distributed += share
            remaining = ZERO

    lost_text = ", ".join(
        f"#{ev.id} {_qty(lost)} units on {ev.trade_date.isoformat()}"
        + (f" ({label})" if label else "")
        for ev, lost, label in lost_stored[:4]
    )
    if len(lost_stored) > 4:
        lost_text += f", and {len(lost_stored) - 4} more"
    if not lost_text:
        lost_text = "an existing depository row"

    for r in incoming_depository:
        m = infos[r.row_index][1]
        if m is None:
            continue  # no broker trades for this PAN and instrument: stays `new`
        own_remainder = infos[r.row_index][2]
        ev = r.event
        alloc_text = _trade_text(m.allocations, events_by_id, labels)
        extra = extra_by_row.get(r.row_index, ZERO)
        if extra > ZERO:
            qkind, reason = _displacement_reason(
                ev,
                m.settled,
                own_remainder,
                extra,
                alloc_text,
                classify_narration(ev.detail),
                lost_text,
            )
            remainder = own_remainder + extra
        else:
            qkind, reason = _depository_reason(
                ev,
                m.settled,
                own_remainder,
                alloc_text,
                classify_narration(ev.detail),
            )
            remainder = own_remainder
        plan.incoming[r.row_index] = DepositoryDecision(
            row_index=r.row_index,
            allocations=m.allocations,
            remainder=remainder,
            question=qkind,
            reason=reason,
        )
    if not incoming_groups:
        return plan

    # Broker file: report stored depository rows whose settled quantity this file increases.
    for ev in base_events:
        if not is_depository_row(ev):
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
