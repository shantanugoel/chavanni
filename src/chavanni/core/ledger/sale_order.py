"""Which lots a sale used when some units have no purchase date (issue #129).

See docs/tax-rules.md#corporate-actions-and-transfers, decision 4. The replay alone decides how
many units every account holds, sells and misses; nothing here changes that. This module

* lets a sale take the oldest units first when a person's only demat and only broker account hold
  the share (they are one demat), by exchanging lots between the two accounts, unit for unit;
* marks the part of a sale that undated units could have filled instead as unknown.

The bounds behind the marks: undated units bought earlier push the dated lots back in the queue by
their own number. So at most the undated units still held after a sale leave it, from its youngest
dated lot first, and over all its sales a lot is in doubt for no more units than the undated ones.
The rest came from the same lots in every possible order.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from chavanni.core.ledger.models import ZERO, ClosedLotMatch, CorporateAction, Ledger, OpenLot
from chavanni.core.ledger.moves import lot_order_key, lot_queue_date
from chavanni.core.ledger.quality import (
    UNKNOWN_ORDER_BEFORE_STATEMENT_NOTE,
    UNKNOWN_ORDER_NOTE,
    is_opening_balance,
)
from chavanni.core.tax.bonus_stripping import updated_bonus_cost_adjustment_note

_PAISE = Decimal("0.01")
# Less than the smallest unit any file states (four decimals): what uneven splits leave behind.
_DUST = Decimal("0.00005")
UNLIMITED = Decimal("Infinity")
_MONEY_FIELDS = (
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
class SaleSlice:
    """One lot's part of a disposal, with what the replay still needs to know about the lot."""

    match: ClosedLotMatch
    queued_on: date
    full_lot: bool
    recorded_on: date | None
    carried: bool
    # The incoming row of the matched move that brought the lot to this account, or the id of the
    # merger or demerger that brought it to this company.
    moved_in: int | None = None


@dataclass(frozen=True, slots=True)
class StatementUnits:
    """Units a statement added because the records didn't explain them."""

    account_id: int
    event_id: int
    statement_day: date
    units: Decimal
    # How many slices of earlier sales the replay had: an unsettled sale follows the statement
    # although it is dated before it, and a fund folio's sales of that day come before it.
    sales_before: int
    # The purchase date the user entered, when there is one.
    entered_on: date | None
    # They can't have been in the account before this day: an earlier statement lacks them.
    not_before: date | None


@dataclass(slots=True)
class SaleBook:
    """A person's disposals of one company's share, in the order in which the replay made them."""

    instrument_id: int
    slices: list[SaleSlice]
    added: list[StatementUnits]
    same_demat: Callable[[int, int], bool]


class Companies:
    """How units of one company's share count in another's, by the splits and mergers between."""

    def __init__(self, ledger: Ledger, skipped_actions: Iterable[int] = ()) -> None:
        self.ledger = ledger
        self._came_from: dict[int, list[tuple[int, CorporateAction]]] = defaultdict(list)
        self._became: dict[int, list[tuple[int, CorporateAction]]] = defaultdict(list)
        skipped = set(skipped_actions)
        for instrument_id, actions in ledger.corporate_actions.items():
            for ca in actions:
                if (
                    ca.action_kind in ("MERGER", "DEMERGER")
                    and ca.new_instrument_id is not None
                    and ca.id not in skipped
                    and min(ca.ratio_num, ca.ratio_den) > ZERO
                ):
                    self._came_from[int(ca.new_instrument_id)].append((instrument_id, ca))
                    self._became[instrument_id].append((int(ca.new_instrument_id), ca))
        self._not_before: dict[tuple[int, int, date], date | None] = {}

    def sources(self, instrument_id: int, day: date) -> dict[int, list[tuple[int, CorporateAction]]]:
        """The companies whose shares may have become this one's by `day`, with the way back."""
        found: dict[int, list[tuple[int, CorporateAction]]] = {}
        todo: list[tuple[int, date, list[tuple[int, CorporateAction]]]] = [(instrument_id, day, [])]
        while todo:
            current, until, way = todo.pop(0)
            for source, ca in self._came_from[current]:
                if ca.ex_date <= until and source not in found and source != instrument_id:
                    found[source] = [*way, (source, ca)]
                    todo.append((source, ca.ex_date, found[source]))
        return found

    def became(self, instrument_id: int) -> Sequence[tuple[int, CorporateAction]]:
        return self._became[instrument_id]

    def splits(self, instrument_id: int, start: date, end: date) -> Decimal:
        """Units on `end` for one unit on `start`."""
        return _split_scale(self.ledger.corporate_actions.get(instrument_id, ()), start, end)

    def back(
        self, instrument_id: int, day: date, way: Sequence[tuple[int, CorporateAction]], end: date
    ) -> Decimal:
        """Units of the last company of `way` on `end` for one unit of this one on `day`."""
        scale = Decimal("1")
        with localcontext() as ctx:
            ctx.prec = 60
            for source, ca in way:
                scale *= self.splits(instrument_id, day, ca.ex_date) * ca.ratio_den / ca.ratio_num
                instrument_id, day = source, ca.ex_date
            return scale * self.splits(instrument_id, day, end)

    def not_before(self, extra: StatementUnits, instrument_id: int) -> date | None:
        """The first day on which the units may have been there as another company's shares."""
        key = (extra.account_id, instrument_id, extra.statement_day)
        if key not in self._not_before:
            self._not_before[key] = statement_not_before(self.ledger, *key)
        days = [day for day in (extra.not_before, self._not_before[key]) if day is not None]
        return max(days, default=None)


def arrival_id(instrument_id: int, day: date) -> int:
    """`moved_in` of the lots that a merger or demerger brought to a company on one day."""
    return -(instrument_id * 10_000_000 + day.toordinal())


def statement_not_before(
    ledger: Ledger, account_id: int, instrument_id: int, statement_day: date
) -> date | None:
    """The day after the account's last earlier statement, which didn't have these units."""
    days = [
        listed.as_of
        for listed in ledger.statement_account_lists
        if listed.account_id == account_id
        and listed.complete
        and listed.source_kind in ("cas_cdsl", "cas_nsdl")
    ]
    days += [
        ev.trade_date
        for ev in ledger.events
        if ev.account_id == account_id
        and ev.instrument_id == instrument_id
        and ev.event_type == "OPENING_LOT"
        and is_opening_balance(ev.detail)
    ]
    last = max((day for day in days if day < statement_day), default=None)
    return last + timedelta(days=1) if last is not None else None


def _part(lot: OpenLot, units: Decimal) -> OpenLot:
    """Take `units` out of a lot with their share of its money; the lot keeps the rest."""
    share = units / lot.remaining_units
    cost = lot.remaining_cost * share
    fees = lot.remaining_fees * share
    adjustment = lot.bonus_stripping_adjustment * share
    part = replace(
        lot,
        original_units=units,
        remaining_units=units,
        remaining_cost=cost,
        remaining_fees=fees,
        bonus_stripping_adjustment=adjustment,
    )
    lot.remaining_units -= units
    lot.remaining_cost -= cost
    lot.remaining_fees -= fees
    lot.bonus_stripping_adjustment -= adjustment
    if adjustment > ZERO and lot.bonus_stripping_note:
        for piece in (part, lot):
            piece.bonus_stripping_note = updated_bonus_cost_adjustment_note(
                piece.bonus_stripping_note, piece.bonus_stripping_adjustment
            )
    return part


def _comes_first(lot: OpenLot, own: OpenLot) -> bool:
    """Whether another account's lot leaves before an own one; on one day `own` goes first."""
    if lot.fifo_key and own.fifo_key:
        return lot_order_key(lot) < lot_order_key(own)  # e.g. both came through one merger
    return lot_queue_date(lot) < lot_queue_date(own)


def put_oldest_first(
    own: deque[OpenLot],
    others: Mapping[int, deque[OpenLot]],
    units: Decimal,
    next_lot_id: list[int],
    *,
    own_id: int | None = None,
    take_caps: Mapping[int, Decimal] | None = None,
) -> tuple[deque[OpenLot], dict[int, deque[OpenLot]]]:
    """Exchange lots of one demat's accounts so a sale in `own` takes the oldest units first.

    All accounts in the same demat are one queue. Each account keeps the units it has; only the
    lots move, unit for unit. On one day the selling account (`own`) comes first, as in the replay.
    The queues are in queue order, so only the lots that the sale needs are looked at.
    """
    if own_id is None:
        if not own:
            return own, dict(others)
        own_id = own[0].account_id
    if units <= ZERO or not own:
        return own, dict(others)
    queues: dict[int, deque[OpenLot]] = {own_id: own, **others}
    order = [own_id, *[aid for aid in others if aid != own_id]]
    caps: dict[int, Decimal] = {}
    total = ZERO
    for aid in order:
        queue = queues.get(aid)
        cap = sum((lot.remaining_units for lot in queue), ZERO) if queue else ZERO
        caps[aid] = cap
        total += cap
    if take_caps is not None:
        target_caps = {aid: min(take_caps.get(aid, ZERO), caps[aid]) for aid in order}
        need = min(total, sum(target_caps.values(), ZERO))
    else:
        target_caps = {aid: caps[aid] for aid in order}
        need = min(units, total)
    if need <= ZERO:
        return own, dict(others)
    if take_caps is not None and len(order) == 2:
        other_id = order[1]
        other = queues.get(other_id) or deque()
        wanted = min(take_caps.get(own_id, ZERO), caps[own_id])
        if wanted > ZERO:
            front: list[OpenLot] = []
            borrowed = ZERO
            left = wanted
            while left > ZERO:
                from_other = bool(other) and (not own or _comes_first(other[0], own[0]))
                queue = other if from_other else own
                if not queue:
                    break
                lot = queue[0]
                take = min(left, lot.remaining_units)
                left -= take
                if from_other:
                    borrowed += take
                if take == lot.remaining_units:
                    queue.popleft()
                    front.append(
                        replace(lot, account_id=own_id) if from_other else lot
                    )
                elif from_other or borrowed > ZERO:
                    front.append(replace(_part(lot, take), account_id=own_id))
                else:
                    break
            returned: list[OpenLot] = []
            while borrowed > ZERO and own:
                lot = own[0]
                take = min(borrowed, lot.remaining_units)
                borrowed -= take
                if take == lot.remaining_units:
                    own.popleft()
                    returned.append(replace(lot, account_id=other_id))
                else:
                    returned.append(
                        replace(
                            _part(lot, take),
                            lot_id=next_lot_id[0],
                            account_id=other_id,
                        )
                    )
                    next_lot_id[0] -= 1
            own.extendleft(reversed(front))
            if returned:
                other = deque([*other, *returned])
                moved = any(lot.fifo_key for lot in other)
                other = deque(sorted(other, key=lot_order_key if moved else lot_queue_date))
            result = {aid: queues[aid] for aid in order if aid != own_id}
            result[other_id] = other
            return own, result

    # Walk the fronts of the accounts' queues together, without changing them yet.
    cursors: list[list[object]] = []
    for aid in order:
        queue = queues.get(aid) or deque()
        if queue:
            it = iter(queue)
            lot = next(it, None)
            if lot is not None:
                cursors.append([aid, it, lot, lot.remaining_units])
    selected: list[tuple[int, OpenLot, Decimal]] = []
    left = need
    while left > ZERO and cursors:
        best_idx = 0
        best = cursors[0]
        for idx in range(1, len(cursors)):
            cur = cursors[idx]
            cand, top = cur[2], best[2]
            d_c, d_b = lot_queue_date(cand), lot_queue_date(top)
            if d_c < d_b:
                best_idx, best = idx, cur
                continue
            if d_c > d_b:
                continue
            if cand.fifo_key and top.fifo_key:
                if lot_order_key(cand) < lot_order_key(top):
                    best_idx, best = idx, cur
                continue
            if cur[0] == own_id and best[0] != own_id:
                best_idx, best = idx, cur
        aid, it, lot, avail = best
        take = min(left, avail)
        selected.append((aid, lot, take))
        left -= take
        best[3] = avail - take
        if best[3] <= ZERO:
            nxt = next(it, None)
            if nxt is None:
                cursors.pop(best_idx)
            else:
                cursors[best_idx] = [aid, it, nxt, nxt.remaining_units]

    # Give the prefix to the accounts in the order a sale draws from them (own first, then the
    # other accounts of the same demat in source order).
    allocations: list[tuple[int, int, OpenLot, Decimal]] = []
    target_pos = 0
    target_left = target_caps[order[0]]
    p: dict[int, Decimal] = {aid: ZERO for aid in order}
    q: dict[int, Decimal] = {aid: ZERO for aid in order}
    for orig, lot, take in selected:
        q[orig] += take
        while take > ZERO:
            while target_pos < len(order) and target_left <= ZERO:
                target_pos += 1
                if target_pos < len(order):
                    target_left = target_caps[order[target_pos]]
            if target_pos >= len(order):
                break
            give = min(take, target_left)
            target = order[target_pos]
            allocations.append((orig, target, lot, give))
            p[target] += give
            target_left -= give
            take -= give
    if all(orig == target for orig, target, _lot, _u in allocations):
        return own, dict(others)

    # Every account keeps its units. Usually a moved lot goes only to accounts that receive no
    # units of their own from the selected prefix; then the kept units stay in their lots and only
    # the moved units are split off. Otherwise the selected prefix is split per account.
    allocs_by_key: dict[tuple[int, int], list[tuple[int, Decimal]]] = defaultdict(list)
    selected_order: list[tuple[int, OpenLot]] = []
    seen_keys: set[tuple[int, int]] = set()
    for orig, lot, _take in selected:
        key = (orig, id(lot))
        if key not in seen_keys:
            seen_keys.add(key)
            selected_order.append((orig, lot))
    target_has_moved: set[int] = set()
    target_has_own: set[int] = set()
    for orig, target, lot, give in allocations:
        allocs_by_key[(orig, id(lot))].append((target, give))
        if target == orig:
            target_has_own.add(target)
        else:
            target_has_moved.add(target)
    suffix: dict[int, deque[OpenLot]] = {aid: deque(queues[aid]) for aid in order}
    prefix_for: dict[int, deque[OpenLot]] = {aid: deque() for aid in order}
    if not (target_has_moved & target_has_own):
        for orig, lot in selected_order:
            moves = [
                (target, give)
                for target, give in allocs_by_key[(orig, id(lot))]
                if target != orig
            ]
            if not moves:
                continue
            total_moved = sum((give for _target, give in moves), ZERO)
            queue = suffix[orig]
            if total_moved >= lot.remaining_units:
                if queue and queue[0] is lot:
                    queue.popleft()
                else:
                    queue.remove(lot)
                cursor = lot
            else:
                cursor = _part(lot, total_moved)
            for target, give in moves:
                if give >= cursor.remaining_units:
                    piece = cursor
                else:
                    piece = _part(cursor, give)
                prefix_for[target].append(replace(piece, account_id=target))
    else:
        for orig, lot in selected_order:
            pieces = allocs_by_key[(orig, id(lot))]
            queue = suffix[orig]
            if not queue or queue[0] is not lot:
                if lot in queue:
                    queue.remove(lot)
                queue.appendleft(lot)
            full = sum((give for _t, give in pieces), ZERO) >= lot.remaining_units
            cursor = lot
            for target, give in pieces:
                if give >= cursor.remaining_units:
                    piece = cursor
                    if full and queue and queue[0] is cursor:
                        queue.popleft()
                else:
                    piece = _part(cursor, give)
                if piece.account_id != target:
                    piece = replace(piece, account_id=target)
                prefix_for[target].append(piece)

    # Accounts that received more prefix units than they gave (`p > q`) give their earliest
    # suffix units to accounts with `p < q`.
    donated: deque[OpenLot] = deque()
    for donor in order:
        excess = p[donor] - q[donor]
        if excess <= ZERO:
            continue
        queue = suffix[donor]
        need_out = excess
        while need_out > ZERO and queue:
            lot = queue[0]
            take = min(need_out, lot.remaining_units)
            if take >= lot.remaining_units:
                queue.popleft()
                piece = lot
            else:
                piece = replace(_part(lot, take), lot_id=next_lot_id[0])
                next_lot_id[0] -= 1
            donated.append(piece)
            need_out -= take
    for receiver in order:
        deficit = q[receiver] - p[receiver]
        if deficit <= ZERO:
            continue
        queue = suffix[receiver]
        while deficit > ZERO and donated:
            lot = donated[0]
            take = min(deficit, lot.remaining_units)
            if take >= lot.remaining_units:
                piece = donated.popleft()
            else:
                piece = replace(_part(lot, take), lot_id=next_lot_id[0])
                next_lot_id[0] -= 1
            queue.append(replace(piece, account_id=receiver))
            deficit -= take
        if any(lot.fifo_key for lot in queue):
            suffix[receiver] = deque(sorted(queue, key=lot_order_key))
        elif queue:
            suffix[receiver] = deque(sorted(queue, key=lot_queue_date))

    result_others: dict[int, deque[OpenLot]] = {}
    result_own: deque[OpenLot] | None = None
    for aid in order:
        full = prefix_for[aid]
        full.extend(suffix[aid])
        if aid == own_id:
            result_own = full
        else:
            result_others[aid] = full
    return result_own if result_own is not None else own, result_others


def join_slices(slices: list[SaleSlice]) -> list[SaleSlice]:
    """One slice per lot again when a sale took a lot's units in two steps."""
    out: list[SaleSlice] = []
    for sl in slices:
        last = out[-1] if out else None
        if last is None or last.match.lot_id != sl.match.lot_id or last.carried != sl.carried:
            out.append(sl)
            continue
        sums = {
            name: getattr(last.match, name) + getattr(sl.match, name)
            for name in ("units", *_MONEY_FIELDS)
        }
        out[-1] = replace(sl, match=replace(last.match, **sums))
    return out


@dataclass(slots=True)
class InDoubt:
    """Units already marked, so that many small sales aren't all marked for a few undated units."""

    # By undated source, lot, and the move that brought the lot: a moved part counts anew.
    units: dict[tuple[int, int, int | None], Decimal] = field(default_factory=dict)
    # The undated units of each source before any were sold.
    source_units: dict[int, Decimal] = field(default_factory=dict)

    def clear(self) -> None:
        """After a split or bonus the counts are in other units."""
        self.units.clear()
        self.source_units.clear()


@dataclass(frozen=True, slots=True)
class _Undated:
    """Undated units that could have been sold in place of a sale's dated ones."""

    event_id: int
    # At most this many units of the sale, and this many of any one lot over all its sales.
    units: Decimal
    per_lot: Decimal
    could_fill: Callable[[SaleSlice], bool]
    note: str
    # Units on the sale's day for one unit of `per_lot` (a split may lie between them).
    scale: Decimal = Decimal("1")


def _joined(note: str | None, more: str) -> str:
    return note if note and more in note else f"{note} {more}" if note else more


def _unknown(match: ClosedLotMatch, source_event_id: int, note: str) -> ClosedLotMatch:
    return replace(
        match,
        cost_known=False,
        acquired_known=False,
        quality_note=_joined(match.quality_note, note),
        order_uncertain=True,
        order_source_event_id=source_event_id,
    )


def _split(match: ClosedLotMatch, units: Decimal) -> tuple[ClosedLotMatch, ClosedLotMatch]:
    """(rest, `units`): the two parts add up to the match in units and to the paisa in money."""
    part: dict[str, Decimal] = {}
    rest: dict[str, Decimal] = {}
    for name in _MONEY_FIELDS:
        total = getattr(match, name)
        value = (total * units / match.units).quantize(_PAISE, rounding=ROUND_HALF_UP)
        value = max(ZERO, min(total, value)) if total >= ZERO else min(ZERO, max(total, value))
        part[name], rest[name] = value, total - value
    return (
        replace(match, units=match.units - units, **rest),
        replace(match, units=units, **part),
    )


def _mark(
    slices: list[SaleSlice],
    undated: list[_Undated],
    in_doubt: InDoubt,
    marked: dict[int, dict[int, Decimal]] | None = None,
) -> list[SaleSlice]:
    """Mark what undated units could have filled, from the youngest dated lot of the sale.

    `marked` collects the units marked for each undated source and purchase.
    """
    unknown = [ZERO] * len(slices)
    source: list[_Undated | None] = [None] * len(slices)
    for extra in undated:
        budget = extra.units
        for idx in range(len(slices) - 1, -1, -1):
            if budget <= _DUST:
                break
            sl = slices[idx]
            if not sl.match.acquired_known or not extra.could_fill(sl):
                continue
            key = (extra.event_id, sl.match.lot_id, sl.moved_in)
            before = in_doubt.units.get(key, ZERO)
            take = min(
                budget, sl.match.units - unknown[idx], (extra.per_lot - before) * extra.scale
            )
            if take <= _DUST:
                continue
            in_doubt.units[key] = before + take / extra.scale
            unknown[idx] += take
            source[idx] = source[idx] or extra
            budget -= take
            if marked is not None:
                marked[extra.event_id][_purchase(sl)] += take
    out: list[SaleSlice] = []
    for sl, units, extra in zip(slices, unknown, source, strict=True):
        if extra is None:
            out.append(sl)
        elif sl.match.units - units <= _DUST:
            out.append(replace(sl, match=_unknown(sl.match, extra.event_id, extra.note)))
        else:
            rest, part = _split(sl.match, units)
            out.append(replace(sl, match=rest, full_lot=False))
            out.append(replace(sl, match=_unknown(part, extra.event_id, extra.note), full_lot=False))
    return out


def _purchase(sl: SaleSlice) -> int:
    """The row of the purchase, which a lot keeps when it moves."""
    origin = sl.match.origin_event_id
    return origin if origin is not None else sl.match.lot_id


def _near(sl: SaleSlice, account_id: int, same_demat: Callable[[int, int], bool]) -> bool:
    """Whether the account can be the demat that sold, or the one the sale took the lot from."""
    lot_account = sl.match.lot_account_id
    return same_demat(sl.match.account_id, account_id) or (
        lot_account is not None and same_demat(lot_account, account_id)
    )


def mark_undated_still_held(
    slices: list[SaleSlice],
    held: Iterable[OpenLot],
    same_demat: Callable[[int, int], bool],
    not_before: dict[int, date | None],
    in_doubt: InDoubt,
) -> list[SaleSlice]:
    """A disposal's slices, with the part that undated units still held could have filled."""
    by_source: list[tuple[int, OpenLot]] = []
    source_units: dict[int, Decimal] = defaultdict(Decimal)
    for lot in held:
        if lot.acquired_known or lot.remaining_units <= _DUST:
            continue
        event_id = lot.origin_event_id if lot.origin_event_id is not None else lot.lot_id
        by_source.append((event_id, lot))
        source_units[event_id] += max(lot.original_units, lot.remaining_units)
    for event_id, units in source_units.items():
        in_doubt.source_units[event_id] = max(units, in_doubt.source_units.get(event_id, ZERO))
    undated: list[_Undated] = []
    for event_id, lot in by_source:
        if lot.queue_date is not None and lot.moved_in is None:
            continue  # credited from elsewhere: its place in the queue is its credit day
        earliest = not_before.get(event_id)

        def could_fill(
            sl: SaleSlice,
            _account=lot.account_id,
            _moved_in=lot.moved_in,
            _earliest=earliest,
        ) -> bool:
            if _moved_in is not None:
                # The parts of one move queue on one day, in the order the sender held them.
                if sl.moved_in != _moved_in:
                    return False
            elif _earliest is not None and sl.queued_on < _earliest:
                return False
            return _near(sl, _account, same_demat)

        undated.append(
            _Undated(
                event_id,
                lot.remaining_units,
                in_doubt.source_units[event_id],
                could_fill,
                # A date that the user entered but that sales before the statement contradict.
                UNKNOWN_ORDER_BEFORE_STATEMENT_NOTE
                if lot.quality_note == UNKNOWN_ORDER_BEFORE_STATEMENT_NOTE
                else UNKNOWN_ORDER_NOTE,
            )
        )
    return _mark(slices, undated, in_doubt) if undated else slices


def _direct(
    extra: StatementUnits, same_demat: Callable[[int, int], bool], not_before: date | None
):
    """Whether a slice of a sale before the statement could have been one of its units."""

    def could_fill(sl: SaleSlice) -> bool:
        day = sl.match.sell_date
        if not_before is not None and min(sl.queued_on, day) < not_before:
            return False
        if extra.entered_on is not None and extra.entered_on >= min(sl.queued_on, day):
            return False
        return _near(sl, extra.account_id, same_demat)

    return could_fill


def keep_sold_units_undated(
    lot: OpenLot,
    extra: StatementUnits,
    books: Sequence[SaleBook],
    companies: Companies,
    next_lot_id: list[int],
) -> list[OpenLot]:
    """A statement's lot whose entered date is older than sales that the records already have.

    Those sales took the old units first, so as many of the units on the statement are really
    younger ones. Which ones is only known once the purchase is its own transaction. The sales may
    be of a company whose shares became these (`books` ends with the share's own sales).
    """
    units = ZERO
    ways = companies.sources(lot.instrument_id, extra.statement_day)
    for book in books:
        own = book.instrument_id == lot.instrument_id
        if not own and book.instrument_id not in ways:
            continue
        could_fill = _direct(
            extra,
            book.same_demat,
            extra.not_before if own else companies.not_before(extra, book.instrument_id),
        )
        way = [] if own else ways[book.instrument_id]
        for sl in book.slices:
            if could_fill(sl):
                units += sl.match.units / companies.back(
                    lot.instrument_id, extra.statement_day, way, sl.match.sell_date
                )
    if units <= _DUST:
        return [lot]
    unknown = lot if lot.remaining_units - units <= _DUST else _part(lot, units)
    undated = replace(
        unknown,
        lot_id=lot.lot_id if unknown is lot else next_lot_id[0],
        acq_date=extra.statement_day,
        cost_known=False,
        acquired_known=False,
        quality_note=UNKNOWN_ORDER_BEFORE_STATEMENT_NOTE,
    )
    if unknown is lot:
        return [undated]
    next_lot_id[0] -= 1
    return [lot, undated]


@dataclass(frozen=True, slots=True)
class _Part:
    """Units in doubt among the lots that one transfer, merger or demerger brought somewhere."""

    instrument_id: int
    account_id: int
    day: date
    units: Decimal
    # What a transfer brought: the lots' `moved_in`, and how many units of which purchase are in
    # doubt themselves. None and nothing for units that an action may have brought besides: they
    # push back every lot that came that day or later.
    row: int | None = None
    units_of: Mapping[int, Decimal] = field(default_factory=dict)

    def has(self, sl: SaleSlice, same_demat: Callable[[int, int], bool]) -> bool:
        there = sl.queued_on >= self.day if self.row is None else sl.moved_in == self.row
        return there and _near(sl, self.account_id, same_demat)


def _after_actions(part: _Part, companies: Companies) -> list[_Part]:
    """The same units in the shares of every company that this one's became later."""
    out: list[_Part] = []
    for company, ca in companies.became(part.instrument_id):
        # Rows of a day come after its mergers and demergers, what another action brought before.
        if ca.ex_date < part.day or (ca.ex_date == part.day and (part.row or 0) > 0):
            continue
        scale = companies.splits(part.instrument_id, part.day, ca.ex_date) * (
            ca.ratio_num / ca.ratio_den
        )
        out.append(
            replace(
                part,
                instrument_id=company,
                row=None if part.row is None else arrival_id(company, ca.ex_date),
                day=ca.ex_date,
                units=part.units * scale,
                units_of={lot: units * scale for lot, units in part.units_of.items()},
            )
        )
    return out


def _parts_of_other_companies(
    extra: StatementUnits,
    home: int,
    sources: Mapping[int, Sequence[tuple[int, CorporateAction]]],
    companies: Companies,
) -> list[_Part]:
    """A statement's units may have been there at a demerger, and the other company's with them."""
    out: list[_Part] = []
    for company, way in ((home, ()), *sources.items()):
        first = extra.not_before if company == home else companies.not_before(extra, company)
        for other, ca in companies.became(company):
            if (
                other == home
                or other in sources
                or ca.ex_date > extra.statement_day
                or (first is not None and first >= ca.ex_date)
                or (extra.entered_on is not None and extra.entered_on >= ca.ex_date)
            ):
                continue
            units = extra.units * companies.back(home, extra.statement_day, way, ca.ex_date)
            units = units * ca.ratio_num / ca.ratio_den
            out.append(_Part(other, extra.account_id, ca.ex_date, units))
    return out


def mark_sales_before_statements(
    books: Sequence[SaleBook], companies: Companies, moves: Mapping[int, tuple[int, int]]
) -> None:
    """Sales before a statement that shows more units than the records: those may be older.

    The units stay where the replay added them, on the statement's day. `moves` gives the incoming
    row of every matched move and its account: what a move may have taken, the receiver may have
    sold later. `books` are one person's, each company after the ones its shares came from: what
    is in doubt about a share stays so when a merger or demerger makes it another company's.
    """
    added = [
        (book.instrument_id, extra, companies.sources(book.instrument_id, extra.statement_day))
        for book in books
        for extra in book.added
    ]
    if not added:
        return
    in_doubt = InDoubt()
    parts: dict[int, dict[int, list[_Part]]] = defaultdict(lambda: defaultdict(list))
    for home, extra, sources in added:
        for part in _parts_of_other_companies(extra, home, sources, companies):
            parts[part.instrument_id][extra.event_id].append(part)
    for book in books:
        here, near = book.instrument_id, book.same_demat
        in_parts = parts[here]
        relevant = [
            (home, extra, sources.get(here))
            for home, extra, sources in added
            if home == here or here in sources or extra.event_id in in_parts
        ]
        if not relevant:
            continue
        by_sale: dict[int, list[SaleSlice]] = defaultdict(list)
        position: dict[int, int] = {}
        for idx, sl in enumerate(book.slices):
            by_sale[sl.match.sell_event_id].append(sl)
            position.setdefault(sl.match.sell_event_id, idx)
        out: list[SaleSlice] = []
        for event_id, sale in by_sale.items():
            day = sale[0].match.sell_date
            undated: list[_Undated] = []
            for home, extra, way in relevant:
                scale = Decimal("1")
                # The account's own queue, and the part of every move: each one counts by itself.
                ways: list[tuple[Callable[[SaleSlice], bool], Decimal]] = []
                if home == here:
                    before = position[event_id] < extra.sales_before
                else:
                    # Also after the statement: it doesn't list this company's units.
                    before = way is not None
                if before:
                    scale = companies.back(home, extra.statement_day, way or (), day)
                    first = extra.not_before if home == here else companies.not_before(extra, here)
                    ways.append((_direct(extra, near, first), extra.units * scale))
                moved = False
                for part in in_parts.get(extra.event_id, ()):
                    factor = companies.splits(here, part.day, day)
                    moved = moved or part.row is not None
                    # The units in doubt themselves, and as many at the end of the receiver's sale.
                    ways += [
                        (
                            lambda sl, _part=part, _lot=lot, _near=near: _part.has(sl, _near)
                            and _purchase(sl) == _lot,
                            units * factor,
                        )
                        for lot, units in part.units_of.items()
                    ]
                    ways.append(
                        (lambda sl, _part=part, _near=near: _part.has(sl, _near), part.units * factor)
                    )
                undated += [
                    _Undated(
                        extra.event_id,
                        units,
                        # Units that moved can push one lot back in several queues, so after a
                        # move only the limit per sale holds.
                        UNLIMITED if moved else extra.units,
                        could_fill,
                        UNKNOWN_ORDER_BEFORE_STATEMENT_NOTE,
                        scale if before else units / extra.units,
                    )
                    for could_fill, units in ways
                    if any(map(could_fill, sale))
                ]
            if not undated:
                out.extend(sale)
                continue
            marked: dict[int, dict[int, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
            out.extend(_mark(sale, undated, in_doubt, marked))
            if event_id in moves:
                row, account_id = moves[event_id]
                for source, units_of in marked.items():
                    in_parts[source].append(
                        _Part(
                            here, account_id, day, sum(units_of.values(), ZERO), row, dict(units_of)
                        )
                    )
        book.slices = out
        for event_id, moved_parts in in_parts.items():
            for part in moved_parts:
                for later in _after_actions(part, companies):
                    parts[later.instrument_id][event_id].append(later)


def _split_scale(actions: Sequence[CorporateAction], start: date, end: date) -> Decimal:
    """Units on `end` for one unit on `start`, by the splits between them (in either order)."""
    scale = Decimal("1")
    with localcontext() as ctx:
        ctx.prec = 60
        for action in actions:
            num, den = action.ratio_num, action.ratio_den
            if action.action_kind != "SPLIT" or num <= ZERO or den <= ZERO:
                continue
            if end < action.ex_date <= start:
                scale = scale * den / num
            elif start < action.ex_date <= end:
                scale = scale * num / den
    return scale
