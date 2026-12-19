"""Sale-order certainty for unknown purchase-date lots (issue #129).

The replay keeps its own order and units.  This module runs once after a replay group and works
out which units of each sale could have come from unknown-date lots placed anywhere from their
earliest possible queue date to their latest one.  Two small FIFO runs over the pool (all unknown
lots at earliest, then all at latest) give the lowest number of units a known lot can contribute
to a sale; units above that are marked uncertain on the replay's slices.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from chavanni.core.ledger.models import ZERO, ClosedLotMatch, Ledger, OpenLot, bonus_lot_id
from chavanni.core.ledger.quality import UNKNOWN_ORDER_NOTE, is_opening_balance

_ONE = Decimal("1")
_PAISE = Decimal("0.01")
_MATCH_MONEY_FIELDS = (
    "cost_amount",
    "allocated_acq_fees",
    "sale_amount",
    "allocated_sell_fees",
    "stt",
    "bonus_stripping_adjustment",
    "bonus_stripping_loss_ignored",
    "bonus_stripping_unallocated_loss",
)


@dataclass(slots=True)
class _OrderLot:
    order_id: int
    lot_id: int
    account_id: int
    instrument_id: int
    creation_day: date
    queue_date: date
    units: Decimal
    acquired_known: bool
    transfer_like: bool
    event_type: str
    origin_event_id: int
    quality_note: str | None


@dataclass(slots=True)
class _OrderSale:
    event_id: int
    day: date
    units: Decimal
    source_accounts: tuple[int, ...]
    taxable: bool
    merged_pair: bool = False


class SaleOrderRecorder:
    """Compact record of what the replay group created and sold, used for the two FIFO runs."""

    def __init__(
        self,
        ledger: Ledger,
        instrument_id: int,
        account_ids: Sequence[int],
        cutoff: date,
    ) -> None:
        self.ledger = ledger
        self.instrument_id = instrument_id
        self.cutoff = cutoff
        self.accounts = set(account_ids)
        self._next_order_id = 1
        self.lots: list[_OrderLot] = []
        self.sales: list[_OrderSale] = []
        self.lot_key_by_lot_id: dict[int, int] = {}
        self.match_keys: dict[int, int] = {}
        self.applied_marks: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
        self.applied_sources: dict[int, int | None] = {}
        self.account_units: dict[date, dict[int, Decimal]] = {}
        self.capture_dates = self._statement_dates()
        actions = ledger.corporate_actions.get(instrument_id, [])
        self.split_actions = sorted(
            (
                ca
                for ca in actions
                if ca.action_kind == "SPLIT"
                and ca.ex_date <= cutoff
                and ca.ratio_den > ZERO
                and ca.ratio_num > ZERO
            ),
            key=lambda ca: (ca.ex_date, ca.id),
        )

    def _statement_dates(self) -> set[date]:
        dates: set[date] = set()
        for snap in self.ledger.snapshots:
            if (
                snap.instrument_id == self.instrument_id
                and snap.account_id in self.accounts
                and snap.as_of <= self.cutoff
            ):
                dates.add(snap.as_of)
        for listed in getattr(self.ledger, "statement_account_lists", ()):
            if (
                listed.complete
                and listed.account_id in self.accounts
                and listed.as_of <= self.cutoff
                and listed.source_kind in ("cas_cdsl", "cas_nsdl")
            ):
                dates.add(listed.as_of)
        for ev in self.ledger.events:
            if (
                ev.instrument_id != self.instrument_id
                or ev.account_id not in self.accounts
                or ev.trade_date > self.cutoff
                or ev.event_type != "OPENING_LOT"
            ):
                continue
            detail = ev.detail if isinstance(ev.detail, dict) else {}
            if not is_opening_balance(detail):
                continue
            raw = detail.get("_statement_date")
            if raw:
                try:
                    dates.add(date.fromisoformat(str(raw)))
                except ValueError:
                    dates.add(ev.trade_date)
            else:
                dates.add(ev.trade_date)
        return dates

    def wants_day(self, day: date) -> bool:
        return day in self.capture_dates

    def capture_units(self, day: date, units_by_account: dict[int, Decimal]) -> None:
        self.account_units[day] = dict(units_by_account)

    def add_lots(
        self,
        lots: Sequence[OpenLot],
        *,
        day: date,
        transfer_like: bool,
    ) -> None:
        for lot in lots:
            if lot.remaining_units <= ZERO and lot.original_units <= ZERO:
                continue
            units = lot.remaining_units if lot.remaining_units > ZERO else lot.original_units
            order_id = self._next_order_id
            self._next_order_id += 1
            self.lot_key_by_lot_id[lot.lot_id] = order_id
            self.lots.append(
                _OrderLot(
                    order_id=order_id,
                    lot_id=lot.lot_id,
                    account_id=lot.account_id,
                    instrument_id=lot.instrument_id,
                    creation_day=day,
                    queue_date=lot.queue_date or lot.acq_date,
                    units=units,
                    acquired_known=lot.acquired_known,
                    transfer_like=transfer_like,
                    event_type=lot.event_type,
                    origin_event_id=(
                        lot.origin_event_id
                        if lot.origin_event_id is not None
                        else lot.lot_id
                    ),
                    quality_note=lot.quality_note,
                )
            )

    def add_bonus_effect(self, effect: Any) -> None:
        if effect.credited_units <= ZERO:
            return
        lot_id = bonus_lot_id(effect.action_id, effect.account_id)
        order_id = self._next_order_id
        self._next_order_id += 1
        self.lot_key_by_lot_id[lot_id] = order_id
        self.lots.append(
            _OrderLot(
                order_id=order_id,
                lot_id=lot_id,
                account_id=effect.account_id,
                instrument_id=effect.instrument_id,
                creation_day=effect.credited_on,
                queue_date=effect.credited_on,
                units=effect.credited_units,
                acquired_known=True,
                transfer_like=False,
                event_type="BONUS",
                origin_event_id=lot_id,
                quality_note=effect.bonus_stripping_note,
            )
        )

    def alias_lot(self, new_lot_id: int, old_lot_id: int) -> None:
        key = self.lot_key_by_lot_id.get(old_lot_id)
        if key is not None:
            self.lot_key_by_lot_id[new_lot_id] = key

    def add_sale(
        self,
        event_id: int,
        day: date,
        units: Decimal,
        source_accounts: Sequence[int],
        *,
        taxable: bool,
        merged_pair: bool = False,
    ) -> None:
        if units <= ZERO:
            return
        self.sales.append(
            _OrderSale(
                event_id=event_id,
                day=day,
                units=units,
                source_accounts=tuple(source_accounts),
                taxable=taxable,
                merged_pair=merged_pair,
            )
        )

    def record_match(self, match_index: int, lot_id: int) -> None:
        key = self.lot_key_by_lot_id.get(lot_id)
        if key is not None:
            self.match_keys[match_index] = key


def _split_scale_units(
    units: Decimal,
    *,
    after_day: date,
    split_actions: Sequence[Any],
) -> Decimal:
    """Convert units at `after_day` to the common scale at the cutoff."""
    with localcontext() as ctx:
        ctx.prec = 60
        for ca in split_actions:
            if ca.ex_date > after_day:
                units = units * ca.ratio_num / ca.ratio_den
    return units


def _statement_balances(
    ledger: Ledger,
    account_ids: Sequence[int],
    instrument_id: int,
    cutoff: date,
) -> dict[int, dict[date, Decimal]]:
    """Statement balance per demat account instrument date; absent from a complete list is 0."""
    accounts = set(account_ids)
    out: dict[int, dict[date, Decimal]] = defaultdict(dict)
    for snap in ledger.snapshots:
        if (
            snap.account_id not in accounts
            or snap.instrument_id != instrument_id
            or snap.as_of > cutoff
        ):
            continue
        acc = ledger.accounts.get(snap.account_id)
        if acc is None or acc.kind != "demat":
            continue
        out[snap.account_id][snap.as_of] = abs(snap.reported_units)
    for listed in getattr(ledger, "statement_account_lists", ()):
        if (
            not listed.complete
            or listed.account_id not in accounts
            or listed.as_of > cutoff
            or listed.source_kind not in ("cas_cdsl", "cas_nsdl")
        ):
            continue
        acc = ledger.accounts.get(listed.account_id)
        if acc is None or acc.kind != "demat":
            continue
        out[listed.account_id].setdefault(listed.as_of, ZERO)
    # Statement opening-balance rows are statements of the account too.
    for ev in ledger.events:
        if (
            ev.instrument_id != instrument_id
            or ev.account_id not in accounts
            or ev.trade_date > cutoff
            or ev.event_type != "OPENING_LOT"
        ):
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.kind != "demat":
            continue
        detail = ev.detail if isinstance(ev.detail, dict) else {}
        if not is_opening_balance(detail):
            continue
        raw = detail.get("_statement_date")
        try:
            stmt_day = date.fromisoformat(str(raw)) if raw else ev.trade_date
        except ValueError:
            stmt_day = ev.trade_date
        if stmt_day > cutoff:
            continue
        balance = abs(ev.statement_units) if ev.statement_units is not None else abs(ev.quantity)
        out[ev.account_id].setdefault(stmt_day, balance)
    return out


def _mark_uncertain_match(match: ClosedLotMatch, source_event_id: int | None) -> ClosedLotMatch:
    note = match.quality_note
    if note and UNKNOWN_ORDER_NOTE in note:
        joined = note
    elif note:
        joined = f"{note} {UNKNOWN_ORDER_NOTE}"
    else:
        joined = UNKNOWN_ORDER_NOTE
    return replace(
        match,
        cost_known=False,
        acquired_known=False,
        quality_note=joined,
        order_uncertain=True,
        order_source_event_id=source_event_id,
    )


def _split_match_units(
    match: ClosedLotMatch, known_units: Decimal
) -> tuple[ClosedLotMatch, ClosedLotMatch]:
    uncertain_units = match.units - known_units
    frac = uncertain_units / match.units
    uncertain_changes: dict[str, Decimal] = {}
    known_changes: dict[str, Decimal] = {}
    for name in _MATCH_MONEY_FIELDS:
        total = getattr(match, name)
        uncertain_value = (total * frac).quantize(_PAISE, rounding=ROUND_HALF_UP)
        if total >= ZERO:
            uncertain_value = max(ZERO, min(total, uncertain_value))
        else:
            uncertain_value = min(ZERO, max(total, uncertain_value))
        uncertain_changes[name] = uncertain_value
        known_changes[name] = total - uncertain_value
    known = replace(match, units=known_units, **known_changes)
    uncertain = replace(match, units=uncertain_units, **uncertain_changes)
    return known, uncertain


def _run_fifo(
    lots: Sequence[tuple[int, int, date, Decimal]],
    sales: Sequence[_OrderSale],
    sale_units: dict[int, Decimal],
) -> dict[tuple[int, int], Decimal]:
    """Consume lots for each sale in replay order; returns (sale event id, order id) -> units.

    One demat and one broker account holding the share are one queue sorted by queue date (#129).
    With more accounts the order stays as on main: the selling account's queue first, then the
    other source accounts in replay order.
    """
    queues: dict[int, list[tuple[date, int, Decimal]]] = defaultdict(list)
    remaining: dict[int, Decimal] = {}
    for order_id, account_id, queue_day, units in lots:
        if units <= ZERO:
            continue
        queues[account_id].append((queue_day, order_id, units))
        remaining[order_id] = units
    for aid in queues:
        queues[aid].sort(key=lambda item: (item[0], item[1]))
    pos = {aid: 0 for aid in queues}
    taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)

    def _advance(aid: int) -> None:
        queue = queues.get(aid, [])
        while pos[aid] < len(queue) and remaining.get(queue[pos[aid]][1], ZERO) <= ZERO:
            pos[aid] += 1

    for sale in sales:
        left = sale_units.get(sale.event_id, ZERO)
        if left <= ZERO:
            continue
        sources = [aid for aid in sale.source_accounts if aid in queues]
        if not sources:
            continue
        if sale.merged_pair:
            priority = {aid: idx for idx, aid in enumerate(sources)}
            while left > ZERO:
                best: tuple[tuple[date, int], int, tuple[date, int, Decimal]] | None = None
                for aid in sources:
                    _advance(aid)
                    queue = queues[aid]
                    if pos[aid] >= len(queue):
                        continue
                    item = queue[pos[aid]]
                    if item[0] > sale.day:
                        continue
                    key = (item[0], priority[aid])
                    if best is None or key < best[0]:
                        best = (key, aid, item)
                if best is None:
                    break
                _key, aid, item = best
                queue_day, order_id, _orig = item
                take = min(left, remaining[order_id])
                if take <= ZERO:
                    _advance(aid)
                    continue
                remaining[order_id] -= take
                taken[(sale.event_id, order_id)] += take
                left -= take
                _ = queue_day
        else:
            for aid in sources:
                while left > ZERO:
                    _advance(aid)
                    queue = queues[aid]
                    if pos[aid] >= len(queue):
                        break
                    queue_day, order_id, _orig = queue[pos[aid]]
                    if queue_day > sale.day:
                        break
                    take = min(left, remaining[order_id])
                    if take <= ZERO:
                        _advance(aid)
                        continue
                    remaining[order_id] -= take
                    taken[(sale.event_id, order_id)] += take
                    left -= take
                    if remaining[order_id] <= ZERO:
                        pos[aid] += 1
    return taken


def _unknown_source_event(
    unknown_lots: Sequence[_OrderLot],
    earliest: dict[int, date | None],
    sale_day: date,
) -> int | None:
    candidates = []
    for lot in unknown_lots:
        lo = earliest.get(lot.order_id)
        first = lo if lo is not None else date.min
        if first <= sale_day:
            candidates.append((first, lot.queue_date, lot.order_id, lot))
    if not candidates:
        candidates = [
            (
                earliest.get(lot.order_id) or date.min,
                lot.queue_date,
                lot.order_id,
                lot,
            )
            for lot in unknown_lots
        ]
    for _first, _latest, _oid, lot in sorted(candidates, key=lambda item: item[:3]):
        eid = lot.origin_event_id if lot.origin_event_id is not None else lot.lot_id
        if eid is not None and eid > 0:
            return int(eid)
    return None


def apply_sale_order(
    ledger: Ledger,
    recorder: SaleOrderRecorder,
    matches: list[ClosedLotMatch],
    *,
    match_index_start: int,
) -> list[ClosedLotMatch]:
    """Mark sale slices whose units may have come from unknown-date lots (issue #129)."""
    if not matches or not recorder.lots:
        return matches
    unknown_lots = [lot for lot in recorder.lots if not lot.acquired_known]
    if not unknown_lots:
        return matches

    instrument_id = recorder.instrument_id
    cutoff = recorder.cutoff
    splits = recorder.split_actions

    # Earliest and latest queue date of every unknown lot.
    balances = _statement_balances(ledger, sorted(recorder.accounts), instrument_id, cutoff)
    earliest: dict[int, date | None] = {}
    latest: dict[int, date] = {}
    for lot in recorder.lots:
        latest[lot.order_id] = lot.queue_date
        if lot.acquired_known:
            continue
        if lot.transfer_like:
            # Circular 768: a transfer or merger credit joins the queue on its credit date.
            earliest[lot.order_id] = lot.queue_date
            continue
        best: date | None = None
        for stmt_day, balance in balances.get(lot.account_id, {}).items():
            if stmt_day >= lot.queue_date:
                continue
            on_record = recorder.account_units.get(stmt_day, {}).get(lot.account_id, ZERO)
            if balance <= on_record and (best is None or stmt_day > best):
                best = stmt_day
        earliest[lot.order_id] = best + timedelta(days=1) if best is not None else None

    lot_final = {
        lot.order_id: _split_scale_units(
            lot.units, after_day=lot.creation_day, split_actions=splits
        )
        for lot in recorder.lots
    }
    sales_final = [
        (
            sale.event_id,
            sale.day,
            _split_scale_units(sale.units, after_day=sale.day, split_actions=splits),
        )
        for sale in recorder.sales
    ]

    # Two extreme FIFO runs per pool (the accounts a sale may draw from), all unknown lots as early
    # as possible and as late as possible.  A sale in a folio never sees another pool's lots.
    # Lots are grouped with every sale whose source accounts contain the lot's account (the sale
    # may draw from it); a folio sale's source is just its own account.
    pool_keys = {frozenset(sale.source_accounts) for sale in recorder.sales}
    pool_unknown: dict[frozenset[int], list[_OrderLot]] = {}
    sale_units_by_event = {sale.event_id: units for sale, (_, _day, units) in zip(recorder.sales, sales_final, strict=True)}
    early_taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    late_taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    for pool_key in pool_keys:
        pool_lots = [lot for lot in recorder.lots if lot.account_id in pool_key]
        pool_unknown_lots = [lot for lot in pool_lots if not lot.acquired_known]
        pool_unknown[pool_key] = pool_unknown_lots
        if not pool_unknown_lots:
            continue
        pool_sales = [
            sale
            for sale in recorder.sales
            if frozenset(sale.source_accounts) == pool_key
        ]
        early_lots: list[tuple[int, int, date, Decimal]] = []
        late_lots: list[tuple[int, int, date, Decimal]] = []
        for lot in pool_lots:
            units = lot_final[lot.order_id]
            if units <= ZERO:
                continue
            if lot.acquired_known:
                early_lots.append((lot.order_id, lot.account_id, lot.queue_date, units))
                late_lots.append((lot.order_id, lot.account_id, lot.queue_date, units))
            else:
                lo = earliest[lot.order_id]
                early_day = lo if lo is not None else date.min
                late_day = latest[lot.order_id]
                early_lots.append((lot.order_id, lot.account_id, early_day, units))
                late_lots.append((lot.order_id, lot.account_id, late_day, units))
        for pair_key, units in _run_fifo(early_lots, pool_sales, sale_units_by_event).items():
            early_taken[pair_key] += units
        for pair_key, units in _run_fifo(late_lots, pool_sales, sale_units_by_event).items():
            late_taken[pair_key] += units

    # Baseline taken per sale and lot, from the replay's own slices (same common scale).
    baseline_taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    slice_keys: list[int | None] = []
    for offset, match in enumerate(matches):
        global_index = match_index_start + offset
        key = recorder.match_keys.get(global_index)
        if key is None:
            key = recorder.lot_key_by_lot_id.get(match.lot_id)
        slice_keys.append(key)
        if key is None:
            continue
        unit_final = _split_scale_units(
            match.units, after_day=match.sell_date, split_actions=splits
        )
        baseline_taken[(match.sell_event_id, key)] += unit_final

    # For each known lot and sale, the certain units are the smallest of replay, early and late.
    sale_pool_by_event = {
        sale.event_id: frozenset(sale.source_accounts) for sale in recorder.sales
    }
    uncertain_final: dict[tuple[int, int], Decimal] = {}
    for (event_id, key), base_units in baseline_taken.items():
        if not pool_unknown.get(sale_pool_by_event.get(event_id, frozenset())):
            continue
        known = any(
            slice_keys[idx] == key and matches[idx].acquired_known
            for idx in range(len(matches))
            if matches[idx].sell_event_id == event_id
        )
        if not known:
            continue
        early_units = early_taken.get((event_id, key), ZERO)
        late_units = late_taken.get((event_id, key), ZERO)
        certain = min(base_units, early_units, late_units)
        extra = base_units - certain
        if extra > ZERO:
            uncertain_final[(event_id, key)] = extra

    if not uncertain_final:
        return matches

    sale_days = {sale.event_id: sale.day for sale in recorder.sales}
    uncertain_by_sale: dict[int, int | None] = {}

    # Work out which baseline slices to mark uncertain (latest units first, as before).
    indices_by_key: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, match in enumerate(matches):
        key = slice_keys[idx]
        if key is None or not match.acquired_known:
            continue
        if (match.sell_event_id, key) in uncertain_final:
            indices_by_key[(match.sell_event_id, key)].append(idx)

    mark_units: dict[int, Decimal] = {}
    for (event_id, key), indices in indices_by_key.items():
        remaining = uncertain_final[(event_id, key)]
        for idx in reversed(indices):
            if remaining <= ZERO:
                break
            match = matches[idx]
            factor_units = _split_scale_units(
                match.units, after_day=match.sell_date, split_actions=splits
            )
            if factor_units <= ZERO:
                continue
            if remaining >= factor_units:
                mark_units[idx] = match.units
                remaining -= factor_units
            else:
                ratio = remaining / factor_units
                mark_units[idx] = match.units * ratio
                remaining = ZERO

    rebuilt: list[ClosedLotMatch] = []
    for idx, match in enumerate(matches):
        mark = mark_units.get(idx)
        if mark is None or mark <= ZERO:
            rebuilt.append(match)
            continue
        if match.sell_event_id not in uncertain_by_sale:
            sale_day = sale_days.get(match.sell_event_id, match.sell_date)
            sale_obj = next(
                (sale for sale in recorder.sales if sale.event_id == match.sell_event_id),
                None,
            )
            candidates = (
                pool_unknown.get(frozenset(sale_obj.source_accounts), unknown_lots)
                if sale_obj is not None
                else unknown_lots
            )
            uncertain_by_sale[match.sell_event_id] = _unknown_source_event(
                candidates, earliest, sale_day
            )
        source_event = uncertain_by_sale[match.sell_event_id]
        recorder.applied_sources[match.sell_event_id] = source_event
        recorder.applied_marks[(match.sell_event_id, match.lot_id)] += mark
        if mark >= match.units:
            rebuilt.append(_mark_uncertain_match(match, source_event))
        else:
            known_part, uncertain_part = _split_match_units(match, match.units - mark)
            rebuilt.append(known_part)
            rebuilt.append(_mark_uncertain_match(uncertain_part, source_event))
    return rebuilt


def apply_premarks(
    matches: list[ClosedLotMatch],
    match_index_start: int,
    marks: dict[tuple[int, int], Decimal],
    sources: dict[int, int | None],
) -> list[ClosedLotMatch]:
    """Apply the first replay's uncertain units before bonus stripping in a second replay."""
    if not marks or not matches:
        return matches
    remaining: dict[tuple[int, int], Decimal] = dict(marks)
    indices_by_key: dict[tuple[int, int], list[int]] = defaultdict(list)
    for offset, match in enumerate(matches):
        key = (match.sell_event_id, match.lot_id)
        if key in remaining and match.acquired_known and match.units > ZERO:
            indices_by_key[key].append(offset)
    mark_units: dict[int, Decimal] = {}
    for key, indices in indices_by_key.items():
        left = remaining.get(key, ZERO)
        for offset in reversed(indices):
            if left <= ZERO:
                break
            match = matches[offset]
            if left >= match.units:
                mark_units[offset] = match.units
                left -= match.units
            else:
                mark_units[offset] = left
                left = ZERO
    if not mark_units:
        return matches
    rebuilt: list[ClosedLotMatch] = []
    for offset, match in enumerate(matches):
        mark = mark_units.get(offset)
        if mark is None or mark <= ZERO:
            rebuilt.append(match)
            continue
        source_event = sources.get(match.sell_event_id)
        if mark >= match.units:
            rebuilt.append(_mark_uncertain_match(match, source_event))
        else:
            known_part, uncertain_part = _split_match_units(match, match.units - mark)
            rebuilt.append(known_part)
            rebuilt.append(_mark_uncertain_match(uncertain_part, source_event))
    return rebuilt


def has_order_candidates(
    ledger: Ledger,
    account_ids: Sequence[int],
    instrument_id: int,
    cutoff: date,
) -> bool:
    """Whether a replay group may have unknown-date lots or opening/statement balances to place."""
    accounts = frozenset(account_ids)
    key = (
        "sale_order_candidates",
        id(ledger.events),
        id(ledger.snapshots),
        instrument_id,
        accounts,
        cutoff,
    )
    cached = ledger.memo.get(key)
    if cached is not None:
        return bool(cached)
    need = False
    for ev in ledger.events:
        if (
            ev.instrument_id != instrument_id
            or ev.account_id not in accounts
            or ev.trade_date > cutoff
        ):
            continue
        if ev.event_type in ("OPENING_LOT", "TRANSFER_IN", "SWITCH_IN_MERGER"):
            need = True
            break
        detail = ev.detail if isinstance(ev.detail, dict) else {}
        if (
            detail.get("cost_known") is False
            or detail.get("acquired_known") is False
            or detail.get("opening_balance_only") is True
        ):
            need = True
            break
    if not need:
        for snap in ledger.snapshots:
            if (
                snap.instrument_id == instrument_id
                and snap.account_id in accounts
                and snap.as_of <= cutoff
            ):
                need = True
                break
    if not need:
        for listed in getattr(ledger, "statement_account_lists", ()):
            if listed.account_id in accounts and listed.as_of <= cutoff:
                need = True
                break
    ledger.memo[key] = need
    return need


def ledger_has_order_candidates(ledger: Ledger, cutoff: date) -> bool:
    """Whether the module may have anything to do for this ledger (fast path for no dates)."""
    key = ("sale_order_ledger_candidates", id(ledger.events), id(ledger.snapshots), cutoff)
    cached = ledger.memo.get(key)
    if cached is not None:
        return bool(cached)
    need = False
    for ev in ledger.events:
        if ev.trade_date > cutoff:
            continue
        if ev.event_type in ("OPENING_LOT", "TRANSFER_IN", "SWITCH_IN_MERGER"):
            need = True
            break
        detail = ev.detail if isinstance(ev.detail, dict) else {}
        if (
            detail.get("cost_known") is False
            or detail.get("acquired_known") is False
            or detail.get("opening_balance_only") is True
        ):
            need = True
            break
    if not need and (ledger.snapshots or getattr(ledger, "statement_account_lists", ())):
        need = True
    ledger.memo[key] = need
    return need
