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
    # The incoming row of the matched move that brought the lot to this account.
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
    own: deque[OpenLot], other: deque[OpenLot], units: Decimal, next_lot_id: list[int]
) -> tuple[deque[OpenLot], deque[OpenLot]]:
    """Exchange lots of one demat's two accounts so that `own` holds the oldest units to sell.

    Both accounts keep the units they have. On one day `own` comes first, as in the replay. Both
    queues are in queue order, so only the lots that the sale needs are looked at.
    """
    if not own or not other:
        return own, other
    account_id, other_id = own[0].account_id, other[0].account_id
    # The units that the sale takes from `own`; the rest of it comes from `other` anyway.
    wanted = ZERO
    for lot in own:
        wanted += lot.remaining_units
        if wanted >= units:
            wanted = units
            break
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
            front.append(replace(lot, account_id=account_id) if from_other else lot)
        elif from_other or borrowed > ZERO:
            # This part is sold at once, so it can share the lot's id with what stays.
            front.append(replace(_part(lot, take), account_id=account_id))
        else:
            break  # the sale ends inside one of its own lots, with nothing borrowed
    # What the other account gave is replaced by this account's next units.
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
                replace(_part(lot, take), lot_id=next_lot_id[0], account_id=other_id)
            )
            next_lot_id[0] -= 1
    own.extendleft(reversed(front))
    if returned:
        other = deque(sorted([*other, *returned], key=lot_order_key))
    return own, other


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


def _direct(extra: StatementUnits, same_demat: Callable[[int, int], bool]):
    """Whether a slice of a sale before the statement could have been one of its units."""

    def could_fill(sl: SaleSlice) -> bool:
        day = sl.match.sell_date
        if extra.not_before is not None and min(sl.queued_on, day) < extra.not_before:
            return False
        if extra.entered_on is not None and extra.entered_on >= min(sl.queued_on, day):
            return False
        return _near(sl, extra.account_id, same_demat)

    return could_fill


def keep_sold_units_undated(
    lot: OpenLot,
    extra: StatementUnits,
    sold: Sequence[SaleSlice],
    same_demat: Callable[[int, int], bool],
    actions: Sequence[CorporateAction],
    next_lot_id: list[int],
) -> list[OpenLot]:
    """A statement's lot whose entered date is older than sales that the records already have.

    Those sales took the old units first, so as many of the units on the statement are really
    younger ones. Which ones is only known once the purchase is its own transaction.
    """
    could_fill = _direct(extra, same_demat)
    units = sum(
        (
            sl.match.units * _split_scale(actions, sl.match.sell_date, extra.statement_day)
            for sl in sold
            if could_fill(sl)
        ),
        ZERO,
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


def mark_sales_before_statements(
    slices: Sequence[SaleSlice],
    added: Sequence[StatementUnits],
    same_demat: Callable[[int, int], bool],
    actions: Sequence[CorporateAction],
    moves: Mapping[int, int],
) -> list[SaleSlice]:
    """Sales before a statement that shows more units than the records: those may be older.

    The units stay where the replay added them, on the statement's day. `moves` gives the incoming
    row of every matched move: what a move may have taken, the receiver may have sold later.
    """
    by_sale: dict[int, list[SaleSlice]] = defaultdict(list)
    position: dict[int, int] = {}
    for idx, sl in enumerate(slices):
        by_sale[sl.match.sell_event_id].append(sl)
        position.setdefault(sl.match.sell_event_id, idx)
    out: list[SaleSlice] = []
    in_doubt = InDoubt()
    # What each move may have taken of a statement's units, by statement row: the move's incoming
    # row, its day, and how many units of which purchase are in doubt.
    moved: dict[int, list[tuple[int, date, dict[int, Decimal]]]] = defaultdict(list)
    for event_id, sale in by_sale.items():
        day = sale[0].match.sell_date
        undated: list[_Undated] = []
        for extra in added:
            before = position[event_id] < extra.sales_before
            scale = _split_scale(actions, extra.statement_day, day)
            # The account's own queue, and the part of every move: each one counts by itself.
            ways = [(_direct(extra, same_demat), extra.units * scale)] if before else []
            for row, move_day, units_of in moved[extra.event_id]:
                factor = _split_scale(actions, move_day, day)
                # The units in doubt themselves, and as many at the end of the receiver's sale.
                ways += [
                    (
                        lambda sl, _row=row, _lot=lot: sl.moved_in == _row
                        and _purchase(sl) == _lot,
                        units * factor,
                    )
                    for lot, units in units_of.items()
                ]
                ways.append(
                    (
                        lambda sl, _row=row: sl.moved_in == _row,
                        sum(units_of.values(), ZERO) * factor,
                    )
                )
            undated += [
                _Undated(
                    extra.event_id,
                    units,
                    # Units that moved can push one lot back in several queues, so after a move
                    # only the limit per sale holds.
                    UNLIMITED if moved[extra.event_id] else extra.units,
                    could_fill,
                    UNKNOWN_ORDER_BEFORE_STATEMENT_NOTE,
                    scale,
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
            for source, units_of in marked.items():
                moved[source].append((moves[event_id], day, units_of))
    return out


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
