"""Planning depository (CDSL) settlement for preview and commit (issue #14).

The matching rule itself is in `core/ledger/settlement.py` and is derived at read time by
`load_ledger`. This module runs the same matcher over the ledger plus the rows of a file being
previewed or committed, separately for each `(PAN, instrument)` group. For every group that has
incoming depository rows it computes the holdings change for two answers:

* **add** - the stored rows plus every incoming row;
* **skip** - the stored rows plus only the incoming rows the matcher fully settles against
  capacity left after the stored rows. Unmatched rows are dropped and the matcher is run again
  until the kept set stops changing.

The preview shows the per-group holdings change for both answers. Commit stores exactly the rows
the chosen answer used and checks that the recomputed change equals the previewed value. Nothing
here writes to the ledger.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from chavanni.core.ingest.models import DepositoryGroupPreview, ParsedEvent
from chavanni.core.ledger.models import (
    ZERO,
    Account,
    CorporateAction,
    Instrument,
    Ledger,
    LedgerEvent,
)
from chavanni.core.ledger.quality import is_bonus_credit
from chavanni.core.ledger.settlement import (
    DEPOSITORY_ACCOUNT_KINDS,
    DEPOSITORY_TXN_KEY,
    USER_ADDED_KEY,
    Allocation,
    BrokerTrade,
    depository_order_key,
    depository_row_of,
    is_depository_row,
    is_market_sale,
    match_live_events,
    match_settlements,
)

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
    instrument_name: str = ""
    isin: str | None = None
    instrument_kind: str = ""

    @property
    def account_label(self) -> str:
        _, institution, external_id = self.account_identity
        return f"{institution} · {external_id}"


@dataclass(frozen=True, slots=True)
class DepositoryDecision:
    """How one incoming depository row is labelled in the preview (information only)."""

    row_index: int
    allocations: tuple[Allocation, ...]
    remainder: Decimal
    question: str | None  # a QUESTION_* kind when this row belongs to a question group
    reason: str
    group_key: str = ""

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
    groups: dict[str, DepositoryGroupPreview] = field(default_factory=dict)
    incoming: dict[int, DepositoryDecision] = field(default_factory=dict)
    stored: list[StoredSettlement] = field(default_factory=list)
    row_group: dict[int, str] = field(default_factory=dict)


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
                if ref in events_by_id and events_by_id[ref].account_id in labels
            }
        )
        where = f" ({', '.join(where_labels)})" if where_labels else ""
        parts.append(f"net {a.side} of {a.quantity:f} on {a.trade_date.isoformat()}{where}")
    return "; ".join(parts)


def _qty(q: Decimal) -> str:
    return format(q.normalize(), "f")


def _question_kind_for(ev: ParsedEvent) -> str:
    if ev.event_type == "TRANSFER_IN":
        return QUESTION_BONUS if is_bonus_credit(ev.detail) else QUESTION_CREDIT
    if is_market_sale(ev.event_type, ev.detail):
        return QUESTION_MARKET_SALE
    return QUESTION_DEBIT


def _group_question_kind(dep_rows: Sequence[IncomingRow], dropped: Sequence[IncomingRow]) -> str:
    rows = list(dropped) or list(dep_rows)
    if rows and all(r.event.event_type == "TRANSFER_IN" and is_bonus_credit(r.event.detail) for r in rows):
        return QUESTION_BONUS
    debits = [r for r in rows if r.event.event_type == "TRANSFER_OUT"]
    if debits:
        if any(is_market_sale(r.event.event_type, r.event.detail) for r in debits):
            return QUESTION_MARKET_SALE
        return QUESTION_DEBIT
    return QUESTION_CREDIT


def _group_reason(
    instrument_name: str,
    question_kind: str,
    added: Decimal,
) -> str:
    amount = _qty(abs(added))
    if added > ZERO:
        head = f"This file adds {amount} units of {instrument_name} that no broker trade explains"
    elif added < ZERO:
        head = f"This file removes {amount} units of {instrument_name} that no broker trade explains"
    else:
        head = f"This file changes {instrument_name} in a way no broker trade explains"
    if question_kind == QUESTION_BONUS:
        tail = "add them (cost ₹0) or skip them."
    elif question_kind == QUESTION_CREDIT:
        tail = "add them (cost unknown) or skip them."
    elif question_kind == QUESTION_MARKET_SALE:
        tail = (
            "add them as a sale with unknown proceeds, left out of capital gains until you import "
            "the broker's tradebook, or skip them."
        )
    else:
        tail = "record them or skip them."
    return f"{head}: {tail}"


def _load_source_events(
    conn: sqlite3.Connection, instrument_ids: Sequence[int]
) -> tuple[
    list[LedgerEvent],
    dict[int, Account],
    dict[int, str],
    dict[int, Instrument],
    dict[int, list[CorporateAction]],
]:
    """Live source events, accounts, instruments and corporate actions for the given instruments."""
    ids = sorted(set(int(i) for i in instrument_ids))
    events: list[LedgerEvent] = []
    accounts: dict[int, Account] = {}
    labels: dict[int, str] = {}
    instruments: dict[int, Instrument] = {}
    actions: dict[int, list[CorporateAction]] = defaultdict(list)
    if not ids:
        return events, accounts, labels, instruments, actions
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

    for r in conn.execute(
        f"SELECT * FROM instruments WHERE id IN ({placeholders})", tuple(ids)
    ).fetchall():
        instruments[int(r["id"])] = Instrument(
            id=int(r["id"]),
            kind=r["kind"],
            isin=r["isin"],
            amfi_code=r["amfi_code"],
            ticker=r["ticker"],
            exchange=r["exchange"],
            name=r["name"],
            amc=r["amc"],
            category=r["category"],
            sub_category=r["sub_category"],
            plan_type=r["plan_type"],
            option_type=r["option_type"],
            sector=r["sector"],
            market_cap=r["market_cap"],
            ter=Decimal(r["ter"]) if r["ter"] is not None else None,
            currency=r["currency"],
            metadata=json.loads(r["metadata"] or "{}"),
        )

    for r in conn.execute(
        f"""
        SELECT * FROM corporate_actions WHERE instrument_id IN ({placeholders})
        ORDER BY ex_date ASC,
                 CASE action_kind WHEN 'SPLIT' THEN 0 WHEN 'DEMERGER' THEN 1 ELSE 2 END ASC,
                 id ASC
        """,
        tuple(ids),
    ).fetchall():
        actions[int(r["instrument_id"])].append(
            CorporateAction(
                id=int(r["id"]),
                instrument_id=int(r["instrument_id"]),
                action_kind=r["action_kind"],
                ex_date=date.fromisoformat(r["ex_date"]),
                record_date=date.fromisoformat(r["record_date"]) if r["record_date"] else None,
                ratio_num=Decimal(r["ratio_num"]),
                ratio_den=Decimal(r["ratio_den"]),
                detail=json.loads(r["detail"] or "{}"),
                source=r["source"],
            )
        )
    return events, accounts, labels, instruments, actions


def _synthetic(
    row: IncomingRow, instrument_id: int, source_kind: str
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


def _group_units(
    events: Sequence[LedgerEvent],
    accounts: Mapping[int, Account],
    instruments: Mapping[int, Instrument],
    actions: Mapping[int, list[CorporateAction]],
    instrument_id: int,
) -> Decimal:
    """Holdings units for one instrument after read-time settlement, via the real lot replay."""
    from chavanni.core.ledger.engine import replay_lots
    from chavanni.core.ledger.settlement import apply_settlement

    effective = apply_settlement(events, accounts).events
    if not effective:
        return ZERO
    used_accounts = {e.account_id: accounts[e.account_id] for e in effective if e.account_id in accounts}
    used_instruments = {
        iid: inst for iid, inst in instruments.items() if iid == instrument_id
    }
    if instrument_id not in used_instruments:
        return ZERO
    as_of = max(e.trade_date for e in effective)
    mini = Ledger(
        as_of=as_of,
        pans={},
        accounts=dict(used_accounts),
        instruments=used_instruments,
        events=list(effective),
        corporate_actions={iid: list(actions.get(iid, [])) for iid in used_instruments},
        prices_by_inst={},
        scheme_classes={},
        nav_2018={},
        snapshots=[],
        mf_holdings={},
        import_latest_dates={},
    )
    replay = replay_lots(mini)
    return sum(
        (v for (aid, iid), v in replay.units_by_acc_inst.items() if iid == instrument_id),
        ZERO,
    )


def _skip_kept_rows(
    stored_events: Sequence[LedgerEvent],
    incoming_other: Sequence[LedgerEvent],
    dep_records: Sequence[tuple[IncomingRow, LedgerEvent, Account]],
    accounts: dict[int, Account],
    instruments: Mapping[int, Instrument],
    actions: Mapping[int, list[CorporateAction]],
    instrument_id: int,
) -> set[int]:
    """Row indices of incoming depository rows kept by the `skip` answer.

    Only rows the matcher settles completely against capacity left after the stored rows are kept.
    Dropping partially matched rows frees capacity, so repeat until the kept set is stable; then
    verify with the real matcher ordering that the combined settlement adds no units.
    """
    if not dep_records:
        return set()
    base_source = list(stored_events) + list(incoming_other)
    broker_evs = [
        e
        for e in base_source
        if e.event_type in BROKER_EVENT_TYPES and not e.detail.get(DEPOSITORY_TXN_KEY)
    ]
    net_by_day: dict[date, Decimal] = defaultdict(lambda: ZERO)
    for e in broker_evs:
        q = abs(e.quantity)
        net_by_day[e.trade_date] += q if e.event_type == "BUY" else -q
    capacity: dict[tuple[str, int], Decimal] = {}
    for day, net in net_by_day.items():
        if net > ZERO:
            capacity[("buy", day.toordinal())] = net
        elif net < ZERO:
            capacity[("sell", day.toordinal())] = -net

    base_matches = match_live_events(base_source, accounts)
    for m in base_matches.values():
        for a in m.allocations:
            key = (a.side, a.trade_date.toordinal())
            capacity[key] = max(ZERO, capacity.get(key, ZERO) - a.quantity)

    pseudo_trades = [
        BrokerTrade(
            ref=-(i + 1),
            trade_date=date.fromordinal(ordinal),
            quantity=qty,
            side=side,
        )
        for i, ((side, ordinal), qty) in enumerate(sorted(capacity.items()))
        if qty > ZERO
    ]

    sorted_records = sorted(
        dep_records,
        key=lambda rec: depository_order_key(rec[1], rec[2]),
    )
    keep = list(sorted_records)
    while keep:
        rows = [depository_row_of(rec[1], idx) for idx, rec in enumerate(keep)]
        matches = {m.row.key: m for m in match_settlements(rows, pseudo_trades)}
        # A partially matched row steals capacity from a later row that may settle fully on
        # its own. Drop partial rows first, then rows with no match at all, and rerun the
        # matcher so released capacity is used.
        partial = {
            rec[1].id
            for rec in keep
            if rec[1].id in matches and ZERO < matches[rec[1].id].settled < abs(rec[1].quantity)
        }
        if partial:
            keep = [rec for rec in keep if rec[1].id not in partial]
            continue
        zero = {
            rec[1].id
            for rec in keep
            if rec[1].id not in matches or matches[rec[1].id].settled <= ZERO
        }
        if zero:
            keep = [rec for rec in keep if rec[1].id not in zero]
            continue
        break

    base_units = _group_units(
        base_source, accounts, instruments, actions, instrument_id
    )
    while keep:
        combined = base_source + [rec[1] for rec in keep]
        combined_matches = match_live_events(combined, accounts)
        # Drop rows that became partially matched in the real matcher ordering.
        dropped_combined = [
            rec
            for rec in keep
            if combined_matches.get(rec[1].id) is None
            or combined_matches[rec[1].id].settled < abs(rec[1].quantity)
        ]
        if dropped_combined:
            drop_ids = {rec[1].id for rec in dropped_combined}
            keep = [rec for rec in keep if rec[1].id not in drop_ids]
            continue
        if _group_units(combined, accounts, instruments, actions, instrument_id) == base_units:
            break
        # All kept rows are fully matched, yet stored rows woke up: drop rows using trade-day
        # capacity that the stored rows used without them.
        stored_dep_ids = {e.id for e in stored_events if is_depository_row(e)}
        base_usage: dict[tuple[str, date], Decimal] = defaultdict(lambda: ZERO)
        for ev_id, m in base_matches.items():
            if ev_id in stored_dep_ids:
                for a in m.allocations:
                    base_usage[(a.side, a.trade_date)] += a.quantity
        after_usage: dict[tuple[str, date], Decimal] = defaultdict(lambda: ZERO)
        for ev_id, m in combined_matches.items():
            if ev_id in stored_dep_ids:
                for a in m.allocations:
                    after_usage[(a.side, a.trade_date)] += a.quantity
        lost = {
            key
            for key in set(base_usage) | set(after_usage)
            if after_usage.get(key, ZERO) < base_usage.get(key, ZERO)
        }
        culprits = {
            rec[1].id
            for rec in keep
            if any(
                (a.side, a.trade_date) in lost
                for a in (combined_matches.get(rec[1].id).allocations if combined_matches.get(rec[1].id) else ())
            )
        }
        if not culprits:
            culprits = {keep[-1][1].id}
        keep = [rec for rec in keep if rec[1].id not in culprits]
    return {rec[0].row_index for rec in keep}


def plan_settlements(
    conn: sqlite3.Connection,
    rows: Sequence[IncomingRow],
    *,
    source_kind: str,
    replaced_ids: frozenset[int] = frozenset(),
) -> SettlementPlan:
    """Plan the incoming file separately for each `(PAN, instrument)` group (read only).

    `rows` are only the rows that would otherwise be added (not duplicates, not ignored).
    """
    plan = SettlementPlan()
    relevant = [
        (r, r.instrument_id)
        for r in rows
        if r.pan
        and r.account_identity[0] in DEPOSITORY_ACCOUNT_KINDS
        and (
            (
                r.event.event_type in DEPOSITORY_EVENT_TYPES
                and r.event.detail.get(DEPOSITORY_TXN_KEY)
            )
            or (r.instrument_id is not None and r.event.event_type in BROKER_EVENT_TYPES)
        )
    ]
    if not relevant:
        return plan

    real_events, real_accounts, labels, instruments, actions = _load_source_events(
        conn, [instrument_id for _, instrument_id in relevant if instrument_id is not None]
    )
    events_by_id: dict[int, LedgerEvent] = {ev.id: ev for ev in real_events}
    base_events = [ev for ev in real_events if ev.id not in replaced_ids]

    stored_by_group: dict[tuple[str, int], list[LedgerEvent]] = defaultdict(list)
    for ev in base_events:
        acc = real_accounts.get(ev.account_id)
        if acc is not None and acc.owner_pan:
            stored_by_group[(acc.owner_pan, int(ev.instrument_id))].append(ev)

    grouped_rows: dict[
        tuple[str, int | None, str], list[tuple[IncomingRow, LedgerEvent, Account]]
    ] = defaultdict(list)
    for r, instrument_id in relevant:
        syn_ev, syn_acc = _synthetic(r, instrument_id or 0, source_kind)
        group_key_tuple = (
            str(r.pan),
            instrument_id,
            r.event.instrument_key if instrument_id is None else "",
        )
        grouped_rows[group_key_tuple].append((r, syn_ev, syn_acc))
        events_by_id[syn_ev.id] = syn_ev
        labels[syn_acc.id] = r.account_label

    for key, records in grouped_rows.items():
        pan, instrument_id, _instrument_key = key
        first_dep = next((rec[0] for rec in records if is_depository_row(rec[1])), None)
        if instrument_id is None:
            if first_dep is None:
                continue
            dep_records = [rec for rec in records if is_depository_row(rec[1])]
            accounts: dict[int, Account] = {}
            for _, _syn_ev, syn_acc in records:
                accounts[syn_acc.id] = syn_acc
                labels[syn_acc.id] = f"{syn_acc.institution} · {syn_acc.external_id}"
            instrument_id = 0
            inst = Instrument(
                id=0,
                kind=first_dep.instrument_kind or "equity",
                isin=first_dep.isin,
                amfi_code=None,
                ticker=None,
                exchange=None,
                name=first_dep.instrument_name or first_dep.event.instrument_key,
                amc=None,
                category=None,
                sub_category=None,
                plan_type=None,
                option_type=None,
                sector=None,
                market_cap=None,
                ter=None,
                currency="INR",
                metadata={},
            )
            synthetic_instruments = {0: inst}
            source_events = [rec[1] for rec in records]
            add_units = _group_units(
                source_events, accounts, synthetic_instruments, {}, 0
            )
            group_key = f"{pan}:{first_dep.event.instrument_key}"
            all_dep_row_indices = tuple(sorted(rec[0].row_index for rec in dep_records))
            plan.groups[group_key] = DepositoryGroupPreview(
                group_key=group_key,
                pan=pan,
                instrument_key=first_dep.event.instrument_key,
                instrument_name=inst.name,
                isin=inst.isin,
                row_indices=all_dep_row_indices,
                add_units=add_units,
                skip_units=add_units,
                skip_row_indices=all_dep_row_indices,
                question_kind=None,
                reason="",
            )
            for rec in dep_records:
                plan.row_group[rec[0].row_index] = group_key
            continue
        stored_events = stored_by_group.get((pan, instrument_id), [])
        dep_records = [rec for rec in records if is_depository_row(rec[1])]
        other_records = [rec for rec in records if not is_depository_row(rec[1])]
        accounts: dict[int, Account] = dict(real_accounts)
        for _, _syn_ev, syn_acc in records:
            accounts[syn_acc.id] = syn_acc
            labels[syn_acc.id] = f"{syn_acc.institution} · {syn_acc.external_id}"

        first_dep = dep_records[0][0] if dep_records else records[0][0]
        instrument_key = first_dep.event.instrument_key
        inst = instruments.get(instrument_id)
        instrument_name = inst.name if inst is not None else (first_dep.event.instrument_key or "")
        isin = inst.isin if inst is not None else None
        group_key = f"{pan}:{instrument_key}"

        if not dep_records:
            # Broker-only incoming group: report stored depository rows this file settles.
            combined_matches = match_live_events(
                stored_events + [rec[1] for rec in other_records], accounts
            )
            base_matches = match_live_events(stored_events, accounts)
            for ev in stored_events:
                if not is_depository_row(ev):
                    continue
                before = base_matches.get(ev.id)
                after = combined_matches.get(ev.id)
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
            continue

        # A group with incoming depository rows.
        stored_dep_ids = {ev.id for ev in stored_events if is_depository_row(ev)}
        base_has_broker = any(
            ev.event_type in BROKER_EVENT_TYPES and not is_depository_row(ev)
            for ev in stored_events
        )
        incoming_has_broker = any(
            rec[1].event_type in BROKER_EVENT_TYPES and not is_depository_row(rec[1])
            for rec in other_records
        )
        has_broker = base_has_broker or incoming_has_broker

        base_units = _group_units(
            stored_events, accounts, instruments, actions, instrument_id
        )
        add_source = stored_events + [rec[1] for rec in records]
        add_units = _group_units(add_source, accounts, instruments, actions, instrument_id)
        add_change = add_units - base_units

        all_dep_row_indices = tuple(sorted(rec[0].row_index for rec in dep_records))
        if not has_broker:
            kept_indices = set(all_dep_row_indices)
            skip_change = add_change
            question_kind: str | None = None
            reason = ""
            dropped_rows: list[IncomingRow] = []
        else:
            kept_indices = _skip_kept_rows(
                stored_events,
                [rec[1] for rec in other_records],
                dep_records,
                accounts,
                instruments,
                actions,
                instrument_id,
            )
            skip_source = stored_events + [rec[1] for rec in other_records] + [
                rec[1] for rec in dep_records if rec[0].row_index in kept_indices
            ]
            skip_units = _group_units(skip_source, accounts, instruments, actions, instrument_id)
            skip_change = skip_units - base_units
            dropped_rows = [rec[0] for rec in dep_records if rec[0].row_index not in kept_indices]
            if dropped_rows:
                question_kind = _group_question_kind(
                    [rec[0] for rec in dep_records], dropped_rows
                )
                reason = _group_reason(instrument_name, question_kind, add_change - skip_change)
            else:
                question_kind = None
                reason = ""

        plan.groups[group_key] = DepositoryGroupPreview(
            group_key=group_key,
            pan=pan,
            instrument_key=instrument_key,
            instrument_name=instrument_name,
            isin=isin,
            row_indices=all_dep_row_indices,
            add_units=add_change,
            skip_units=skip_change,
            skip_row_indices=tuple(sorted(kept_indices)),
            question_kind=question_kind,
            reason=reason,
        )

        if not has_broker:
            # A depository-only group stays ordinary `new` rows; no add/skip question.
            for rec in dep_records:
                plan.row_group[rec[0].row_index] = group_key
            continue

        combined_matches = match_live_events(add_source, accounts)
        skip_source = stored_events + [rec[1] for rec in other_records] + [
            rec[1] for rec in dep_records if rec[0].row_index in kept_indices
        ]
        skip_matches = match_live_events(skip_source, accounts)
        for r, syn_ev, _syn_acc in dep_records:
            plan.row_group[r.row_index] = group_key
            qty = abs(r.event.quantity)
            if r.row_index in kept_indices:
                m = skip_matches.get(syn_ev.id) or combined_matches.get(syn_ev.id)
                own_remainder = max(ZERO, qty - (m.settled if m is not None else ZERO))
                allocations = m.allocations if m is not None else ()
                alloc_text = _trade_text(allocations, events_by_id, labels)
                row_reason = (
                    f"Settles existing broker trades: {alloc_text}. No units are added."
                    if m is not None and own_remainder <= ZERO
                    else "Settles existing broker trades. No units are added."
                )
                plan.incoming[r.row_index] = DepositoryDecision(
                    row_index=r.row_index,
                    allocations=allocations,
                    remainder=own_remainder,
                    question=None,
                    reason=row_reason,
                    group_key=group_key,
                )
            else:
                m = combined_matches.get(syn_ev.id)
                own_remainder = max(ZERO, qty - (m.settled if m is not None else ZERO))
                allocations = m.allocations if m is not None else ()
                plan.incoming[r.row_index] = DepositoryDecision(
                    row_index=r.row_index,
                    allocations=allocations,
                    remainder=own_remainder,
                    question=question_kind or QUESTION_CREDIT,
                    reason=reason,
                    group_key=group_key,
                )

        # Report stored rows that incoming broker rows settle (if any are in this file).
        if incoming_has_broker:
            combined_all = match_live_events(
                stored_events + [rec[1] for rec in records], accounts
            )
            base_matches = match_live_events(stored_events, accounts)
            for ev in stored_events:
                if ev.id not in stored_dep_ids:
                    continue
                before = base_matches.get(ev.id)
                after = combined_all.get(ev.id)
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
