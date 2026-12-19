"""Sale-order certainty for unknown purchase-date lots (issue #129).

The replay keeps its own order and units.  This module runs once after a replay group and works
out which units of each sale could have come from unknown-date lots placed anywhere from their
earliest possible queue date to their latest one.  Small FIFO runs over the pool (all unknown
lots at earliest and at latest, plus a conservative main-account-order check for multi-account
pools with a broker) give the lowest number of units a known lot can contribute to a sale; units
above that are marked uncertain on the replay's slices.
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

_PAISE = Decimal("0.01")
BONUS_BETWEEN_NOTE = (
    "A bonus came between this sale and the statement, so the units that are bonus shares "
    "are not known."
)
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
    carried_order_early: int | None = None
    carried_order_late: int | None = None
    origin_order_id: int | None = None


@dataclass(slots=True)
class _OrderSale:
    event_id: int
    day: date
    units: Decimal
    source_accounts: tuple[int, ...]
    taxable: bool
    merged_pair: bool = False
    is_move_out: bool = False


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
            origin_order_id = (
                self.lot_key_by_lot_id.get(lot.carried_origin_lot_id)
                if lot.carried_origin_lot_id is not None
                else None
            )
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
                    carried_order_early=lot.carried_order_early,
                    carried_order_late=lot.carried_order_late,
                    origin_order_id=origin_order_id,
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
        is_move_out: bool = False,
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
                is_move_out=is_move_out,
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
    if not split_actions:
        return units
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


def split_marked_match(
    match: ClosedLotMatch,
    mark_units: Decimal,
    source_event_id: int | None,
    *,
    uncertain_note: str | None = None,
    known_order_early: int | None = None,
    known_order_late: int | None = None,
    uncertain_order_early: int | None = None,
    uncertain_order_late: int | None = None,
) -> list[ClosedLotMatch]:
    """Split one replay match into its known and uncertain part (also used by premark passes)."""
    if mark_units <= ZERO:
        return [
            replace(
                match,
                order_early=(
                    known_order_early if known_order_early is not None else match.order_early
                ),
                order_late=(
                    known_order_late if known_order_late is not None else match.order_late
                ),
            )
        ]
    if mark_units >= match.units:
        marked = (
            _mark_match_noted(match, source_event_id, uncertain_note)
            if uncertain_note
            else _mark_uncertain_match(match, source_event_id)
        )
        return [
            replace(
                marked,
                order_early=uncertain_order_early,
                order_late=uncertain_order_late,
            )
        ]
    known_part, uncertain_part = _split_match_units(match, match.units - mark_units)
    if uncertain_note:
        uncertain_part = _mark_match_noted(uncertain_part, source_event_id, uncertain_note)
    else:
        uncertain_part = _mark_uncertain_match(uncertain_part, source_event_id)
    known_part = replace(
        known_part,
        order_early=known_order_early,
        order_late=known_order_late,
    )
    uncertain_part = replace(
        uncertain_part,
        order_early=uncertain_order_early,
        order_late=uncertain_order_late,
    )
    return [known_part, uncertain_part]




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


def _account_role_for_order(ledger: Ledger, aid: int) -> str:
    acc = ledger.accounts.get(aid)
    if acc is None:
        return "other"
    if acc.kind == "broker":
        return "broker"
    if acc.kind == "demat":
        inst = (acc.institution or "").strip().upper()
        if inst in ("CDSL", "NSDL"):
            return "demat"
        return "broker"
    return "other"


def _mark_match_noted(
    match: ClosedLotMatch,
    source_event_id: int | None,
    note: str,
) -> ClosedLotMatch:
    existing = match.quality_note
    if existing and note in existing:
        joined = existing
    elif existing:
        joined = f"{existing} {note}"
    else:
        joined = note
    return replace(
        match,
        cost_known=False,
        acquired_known=False,
        quality_note=joined,
        order_uncertain=True,
        order_source_event_id=source_event_id,
    )


def apply_sale_order(
    ledger: Ledger,
    recorder: SaleOrderRecorder,
    matches: list[ClosedLotMatch],
    *,
    match_index_start: int,
) -> list[ClosedLotMatch]:
    """Mark sale slices whose order is not certain (issue #129, fix148b)."""
    if not matches and not recorder.sales:
        return matches
    instrument_id = recorder.instrument_id
    cutoff = recorder.cutoff
    splits = recorder.split_actions
    role_by_account = {
        aid: _account_role_for_order(ledger, aid) for aid in recorder.accounts
    }
    has_moves = any(sale.is_move_out for sale in recorder.sales) or any(
        lot.carried_order_early is not None
        or lot.carried_order_late is not None
        or lot.origin_order_id is not None
        for lot in recorder.lots
    )
    bonus_actions = [
        ca
        for ca in ledger.corporate_actions.get(instrument_id, ())
        if ca.action_kind == "BONUS"
    ]

    # Baseline match lookup and known units per (sale, order lot).
    slice_keys: list[int | None] = []
    slice_final_units: list[Decimal] = []
    baseline_known: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    known_keys_by_event: dict[int, set[int]] = defaultdict(set)
    matches_by_event: dict[int, list[int]] = defaultdict(list)
    for offset, match in enumerate(matches):
        global_index = match_index_start + offset
        key = recorder.match_keys.get(global_index)
        if key is None:
            key = recorder.lot_key_by_lot_id.get(match.lot_id)
        slice_keys.append(key)
        final_units = _split_scale_units(
            match.units, after_day=match.sell_date, split_actions=splits
        )
        slice_final_units.append(final_units)
        matches_by_event[match.sell_event_id].append(offset)
        if key is not None and match.acquired_known:
            baseline_known[(match.sell_event_id, key)] += final_units
            known_keys_by_event[match.sell_event_id].add(key)

    unknown_lots = [lot for lot in recorder.lots if not lot.acquired_known]
    if not unknown_lots and not recorder.sales:
        return matches
    if not unknown_lots and not has_moves and not bonus_actions:
        sale_final_quick = {
            sale.event_id: _split_scale_units(
                sale.units, after_day=sale.day, split_actions=splits
            )
            for sale in recorder.sales
        }
        needs_check = False
        for sale in recorder.sales:
            matched = ZERO
            selling = sale.source_accounts[0] if sale.source_accounts else None
            for offset in matches_by_event.get(sale.event_id, ()):
                match = matches[offset]
                matched += slice_final_units[offset]
                src_acct = match.lot_account_id
                if src_acct is not None and src_acct != selling:
                    r1 = role_by_account.get(selling, "other") if selling is not None else "other"
                    r2 = role_by_account.get(src_acct, "other")
                    if not (r1 == "broker" and r2 == "demat"):
                        needs_check = True
                        break
            if needs_check or matched + Decimal("0.000001") < sale_final_quick[sale.event_id]:
                needs_check = True
                break
        if not needs_check:
            return matches

    # Earliest and latest queue dates of unknown lots.
    balances = _statement_balances(ledger, sorted(recorder.accounts), instrument_id, cutoff)
    earliest: dict[int, date | None] = {}
    latest: dict[int, date] = {}
    for lot in recorder.lots:
        latest[lot.order_id] = lot.queue_date
        if lot.acquired_known:
            continue
        if lot.transfer_like:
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
    sale_final: dict[int, Decimal] = {}
    for sale in recorder.sales:
        sale_final[sale.event_id] = _split_scale_units(
            sale.units, after_day=sale.day, split_actions=splits
        )
    sale_days = {sale.event_id: sale.day for sale in recorder.sales}
    sale_accounts = {sale.event_id: frozenset(sale.source_accounts) for sale in recorder.sales}
    first_lot_day_by_account: dict[int, date] = {}
    for lot in recorder.lots:
        aid = lot.account_id
        day = lot.creation_day
        if aid not in first_lot_day_by_account or day < first_lot_day_by_account[aid]:
            first_lot_day_by_account[aid] = day
    sale_positions = {
        sale.event_id: idx for idx, sale in enumerate(recorder.sales)
    }
    first_sale_by_account: dict[int, tuple[date, int]] = {}
    for sale in recorder.sales:
        selling = sale.source_accounts[0] if sale.source_accounts else None
        if selling is None:
            continue
        key = (sale.day, sale_positions[sale.event_id])
        if selling not in first_sale_by_account or key < first_sale_by_account[selling]:
            first_sale_by_account[selling] = key
    lot_account = {lot.order_id: lot.account_id for lot in recorder.lots}

    # Old-queue places and current queue ranks for carried-slice ordering (fix148b point 4).
    lots_by_oid = {lot.order_id: lot for lot in recorder.lots}
    carried_old_e: dict[int, int | None] = {
        oid: lot.carried_order_early for oid, lot in lots_by_oid.items()
    }
    carried_old_l: dict[int, int | None] = {
        oid: lot.carried_order_late for oid, lot in lots_by_oid.items()
    }
    queue_rank_e: dict[int, int] = {oid: 0 for oid in lots_by_oid}
    queue_rank_l: dict[int, int] = {oid: 0 for oid in lots_by_oid}
    for _iter in range(8 if has_moves else 0):
        changed = False
        by_account_lots: dict[int, list[_OrderLot]] = defaultdict(list)
        for lot in recorder.lots:
            by_account_lots[lot.account_id].append(lot)
        for aid_lots in by_account_lots.values():
            def _carried(lot: _OrderLot) -> bool:
                return (
                    lot.carried_order_early is not None
                    or lot.carried_order_late is not None
                    or lot.origin_order_id is not None
                )

            early_sorted = sorted(
                aid_lots,
                key=lambda lot: (
                    (
                        lot.queue_date
                        if _carried(lot)
                        else (
                            lot.queue_date
                            if lot.acquired_known
                            else (
                                earliest.get(lot.order_id)
                                if earliest.get(lot.order_id) is not None
                                else date.min
                            )
                        )
                    ),
                    (carried_old_e.get(lot.order_id) or 0) if _carried(lot) else 0,
                    lot.order_id,
                ),
            )
            late_sorted = sorted(
                aid_lots,
                key=lambda lot: (
                    lot.queue_date,
                    (carried_old_l.get(lot.order_id) or 0) if _carried(lot) else 0,
                    lot.order_id,
                ),
            )
            for idx, lot in enumerate(early_sorted):
                queue_rank_e[lot.order_id] = idx
            for idx, lot in enumerate(late_sorted):
                queue_rank_l[lot.order_id] = idx
        for oid, lot in lots_by_oid.items():
            if lot.origin_order_id is None or lot.carried_order_early is not None:
                continue
            src = lot.origin_order_id
            if src in queue_rank_e:
                ne, nl = queue_rank_e[src], queue_rank_l[src]
                if carried_old_e.get(oid) != ne or carried_old_l.get(oid) != nl:
                    carried_old_e[oid] = ne
                    carried_old_l[oid] = nl
                    changed = True
        if not changed:
            break
    max_rank = max(
        [*queue_rank_e.values(), *queue_rank_l.values(), 0]
    ) + 2
    match_order: dict[int, tuple[int, int]] = (
        {
            oid: (queue_rank_e.get(oid, 0), queue_rank_l.get(oid, 0))
            for oid in lots_by_oid
        }
        if has_moves
        else {}
    )

    # Missing purchases for each sale: units the replay could not match from the accounts
    # that can be the same demat for that sale (fix148b points 2 and 3).
    missing_by_selling_account: dict[int, Decimal] = defaultdict(lambda: ZERO)
    missing_by_event: dict[int, Decimal] = {}
    sale_compat: dict[int, set[int]] = {}
    sale_pair: dict[int, bool] = {}
    sale_has_broker: dict[int, bool] = {}
    for sale in recorder.sales:
        sale_key = (sale.day, sale_positions[sale.event_id])
        accounts_in_pool = {
            aid
            for aid in sale_accounts[sale.event_id]
            if aid in first_lot_day_by_account or aid in first_sale_by_account
        }
        held = {
            aid
            for aid in accounts_in_pool
            if (
                aid in first_lot_day_by_account
                and first_lot_day_by_account[aid] <= sale.day
            )
            or (
                aid in first_sale_by_account
                and first_sale_by_account[aid] <= sale_key
            )
        }
        selling = sale.source_accounts[0] if sale.source_accounts else None
        if selling is not None and selling in recorder.accounts:
            held.add(selling)
        roles = {role_by_account.get(aid, "other") for aid in held}
        has_broker = "broker" in roles
        is_pair = len(held) == 2 and roles == {"broker", "demat"}
        if has_broker:
            compatible = set(held)
        else:
            compatible = {selling} & held if selling is not None else set()
        sale_compat[sale.event_id] = compatible
        sale_pair[sale.event_id] = is_pair
        sale_has_broker[sale.event_id] = has_broker
        matched_compatible = ZERO
        for offset in matches_by_event.get(sale.event_id, ()):
            match = matches[offset]
            key = slice_keys[offset]
            aid = lot_account.get(key) if key is not None else match.lot_account_id
            if aid in compatible:
                matched_compatible += slice_final_units[offset]
        missing = max(ZERO, sale_final[sale.event_id] - matched_compatible)
        missing_by_event[sale.event_id] = missing
        if selling is not None and missing > ZERO and sale.taxable:
            missing_by_selling_account[selling] += missing

    # Bonus between a sale and the statement: keep main's units and mark that sale unknown.
    bonus_sales: dict[int, int | None] = {}
    if bonus_actions and recorder.sales:
        statements: list[tuple[date, int]] = []
        for ev in ledger.events:
            if (
                ev.instrument_id != instrument_id
                or ev.account_id not in recorder.accounts
                or ev.event_type != "OPENING_LOT"
            ):
                continue
            detail = ev.detail if isinstance(ev.detail, dict) else {}
            if not is_opening_balance(detail):
                continue
            raw = detail.get("_statement_date")
            try:
                stmt_day = date.fromisoformat(str(raw)) if raw else ev.trade_date
            except ValueError:
                stmt_day = ev.trade_date
            statements.append((stmt_day, ev.id))
        for sale in recorder.sales:
            for stmt_day, ev_id in statements:
                if stmt_day <= sale.day:
                    continue
                if any(sale.day < ca.ex_date <= stmt_day for ca in bonus_actions):
                    bonus_sales[sale.event_id] = ev_id
                    break

    # Two FIFO runs over each pool: early (unknown/missing at earliest/front) and late (unknown
    # at latest, no missing units).  Queues are built once per pool.
    early_taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    late_taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    account_early_taken: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    account_early_checked_events: set[int] = set()
    # One pool per connected set of accounts that a sale can draw from together (a transfer
    # from one account to another joins them, a folio stays on its own).
    parent: dict[int, int] = {aid: aid for aid in recorder.accounts}

    def _find(aid: int) -> int:
        while parent[aid] != aid:
            parent[aid] = parent[parent[aid]]
            aid = parent[aid]
        return aid

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for sale in recorder.sales:
        accts = [a for a in sale.source_accounts if a in parent]
        for other in accts[1:]:
            _union(accts[0], other)
    components: dict[int, set[int]] = defaultdict(set)
    for aid in recorder.accounts:
        components[_find(aid)].add(aid)
    sale_pool_root = {
        sale.event_id: _find(sale.source_accounts[0])
        for sale in recorder.sales
        if sale.source_accounts and sale.source_accounts[0] in parent
    }
    for root, component_accounts in components.items():
        pool_key = frozenset(component_accounts)
        pool_lots = [lot for lot in recorder.lots if lot.account_id in pool_key]
        pool_sales = [
            sale
            for sale in recorder.sales
            if sale_pool_root.get(sale.event_id) == root
        ]
        if not pool_lots or not pool_sales:
            continue

        def _make_entries(
            early: bool,
            pool_lots_local: Sequence[_OrderLot],
            pool_key_local: frozenset[int],
        ) -> dict[int, list[list[object]]]:
            by_account: dict[int, list[list[object]]] = defaultdict(list)
            for lot in pool_lots_local:
                units = lot_final[lot.order_id]
                if units <= ZERO:
                    continue
                carried = (
                    lot.carried_order_early is not None
                    or lot.carried_order_late is not None
                    or lot.origin_order_id is not None
                )
                if carried:
                    day = lot.queue_date
                    secondary = (
                        (carried_old_e.get(lot.order_id) or 0)
                        if early
                        else (carried_old_l.get(lot.order_id) or 0)
                    )
                elif early:
                    if lot.acquired_known:
                        day = lot.queue_date
                    else:
                        lo = earliest.get(lot.order_id)
                        day = lo if lo is not None else date.min
                    secondary = 0
                else:
                    day = lot.queue_date
                    secondary = 0
                by_account[lot.account_id].append(
                    [
                        day,
                        (secondary, lot.order_id),
                        units,
                        lot.order_id,
                        lot.acquired_known,
                        lot.account_id,
                    ]
                )
            if early:
                for aid, units in missing_by_selling_account.items():
                    if aid in pool_key_local and units > ZERO:
                        by_account[aid].append(
                            [
                                date.min,
                                (-1, -aid - 1),
                                units,
                                -aid - 1,
                                False,
                                aid,
                            ]
                        )
            for aid in by_account:
                by_account[aid].sort(key=lambda item: (item[0], item[1]))
            return by_account

        def _consume(
            early: bool,
            taken: dict[tuple[int, int], Decimal],
            pool_key_local: frozenset[int],
            pool_sales_local: Sequence[_OrderSale],
            pool_lots_local: Sequence[_OrderLot],
            *,
            force_account_order: bool = False,
        ) -> None:
            by_account = _make_entries(early, pool_lots_local, pool_key_local)
            pointers = {aid: 0 for aid in by_account}
            pair_pointers: dict[int, int] = {}
            known_by_account: dict[int, list[list[object]]] | None = None
            known_pointers: dict[int, int] = {}
            for sale in pool_sales_local:
                left = sale_final[sale.event_id]
                if left <= ZERO:
                    continue
                use_pair_global = sale_pair.get(sale.event_id, False) and not force_account_order
                broker_early = (
                    early
                    and not force_account_order
                    and not use_pair_global
                    and sale_has_broker.get(sale.event_id, False)
                )
                if use_pair_global:
                    while left > ZERO:
                        best: tuple[date, int, object, int, list[object]] | None = None
                        for priority_idx, aid in enumerate(sale.source_accounts):
                            queue = by_account.get(aid)
                            if not queue:
                                continue
                            ptr = pair_pointers.get(aid, 0)
                            while ptr < len(queue) and queue[ptr][2] <= ZERO:
                                ptr += 1
                            pair_pointers[aid] = ptr
                            if ptr >= len(queue):
                                continue
                            entry = queue[ptr]
                            if entry[0] > sale.day:
                                continue
                            candidate = (
                                entry[0],
                                priority_idx,
                                entry[1],
                                aid,
                                entry,
                            )
                            if best is None or candidate[:3] < best[:3]:
                                best = candidate
                        if best is None:
                            break
                        entry = best[4]
                        take = min(left, entry[2])
                        entry[2] = entry[2] - take
                        taken[(sale.event_id, entry[3])] += take
                        left -= take
                        if entry[2] <= ZERO:
                            pair_pointers[best[3]] = pair_pointers.get(best[3], 0) + 1
                elif broker_early:
                    # With more accounts and at least one broker, undated/missing units of every
                    # compatible account can be taken before known lots; among compatible
                    # accounts, a lot from an earlier source account is already ahead of a later
                    # account's known lot, otherwise earlier dates come first.
                    if known_by_account is None:
                        known_by_account = {}
                        unknown_by_account: dict[int, list[list[object]]] = {}
                        for aid, entries in by_account.items():
                            known = []
                            unknown = []
                            for entry in entries:
                                if entry[4]:
                                    known.append(entry)
                                else:
                                    unknown.append(entry)
                            known_by_account[aid] = known
                            unknown_by_account[aid] = unknown
                        unknown_pointers: dict[int, int] = {}
                    while left > ZERO:
                        priority = {
                            aid: idx for idx, aid in enumerate(sale.source_accounts)
                        }
                        known_head = None
                        known_aid = None
                        known_priority = 1_000_000
                        for aid in sale.source_accounts:
                            queue = known_by_account.get(aid)
                            if not queue:
                                continue
                            if aid not in known_pointers:
                                known_pointers[aid] = 0
                            ptr = known_pointers[aid]
                            while ptr < len(queue) and queue[ptr][2] <= ZERO:
                                ptr += 1
                            known_pointers[aid] = ptr
                            if ptr < len(queue) and queue[ptr][0] <= sale.day:
                                known_head = queue[ptr]
                                known_aid = aid
                                known_priority = priority[aid]
                                break
                        unknown_entry = None
                        unknown_aid = None
                        unknown_key = None
                        for aid in sale.source_accounts:
                            queue = unknown_by_account.get(aid)
                            if not queue:
                                continue
                            if aid not in unknown_pointers:
                                unknown_pointers[aid] = 0
                            ptr = unknown_pointers[aid]
                            while ptr < len(queue) and queue[ptr][2] <= ZERO:
                                ptr += 1
                            unknown_pointers[aid] = ptr
                            if ptr >= len(queue):
                                continue
                            entry = queue[ptr]
                            if entry[0] > sale.day:
                                continue
                            if known_head is not None and not (
                                priority[aid] < known_priority
                                or entry[0] <= known_head[0]
                            ):
                                continue
                            key = (entry[0], priority[aid], entry[1])
                            if unknown_key is None or key < unknown_key:
                                unknown_key = key
                                unknown_entry = entry
                                unknown_aid = aid
                        if unknown_entry is not None:
                            take = min(left, unknown_entry[2])
                            unknown_entry[2] = unknown_entry[2] - take
                            taken[(sale.event_id, unknown_entry[3])] += take
                            left -= take
                            assert unknown_aid is not None
                            if unknown_entry[2] <= ZERO:
                                unknown_pointers[unknown_aid] += 1
                        elif known_head is not None:
                            assert known_aid is not None
                            take = min(left, known_head[2])
                            known_head[2] = known_head[2] - take
                            taken[(sale.event_id, known_head[3])] += take
                            left -= take
                            if known_head[2] <= ZERO:
                                known_pointers[known_aid] += 1
                        else:
                            break
                else:
                    for aid in sale.source_accounts:
                        if left <= ZERO:
                            break
                        queue = by_account.get(aid, ())
                        if aid not in pointers:
                            pointers[aid] = 0
                        while left > ZERO and pointers[aid] < len(queue):
                            entry = queue[pointers[aid]]
                            if entry[0] > sale.day:
                                break
                            avail = entry[2]
                            if avail <= ZERO:
                                pointers[aid] += 1
                                continue
                            take = min(left, avail)
                            entry[2] = avail - take
                            taken[(sale.event_id, entry[3])] += take
                            left -= take
                            if entry[2] <= ZERO:
                                pointers[aid] += 1

        _consume(True, early_taken, pool_key, pool_sales, pool_lots)
        _consume(False, late_taken, pool_key, pool_sales, pool_lots)
        if unknown_lots or missing_by_selling_account:
            if any(
                not sale_pair.get(sale.event_id, False)
                and sale_has_broker.get(sale.event_id, False)
                for sale in pool_sales
            ):
                _consume(
                    True,
                    account_early_taken,
                    pool_key,
                    pool_sales,
                    pool_lots,
                    force_account_order=True,
                )
                account_early_checked_events.update(
                    sale.event_id for sale in pool_sales
                )

    uncertain_final: dict[tuple[int, int], Decimal] = {}
    for (event_id, key), base_units in baseline_known.items():
        early_units = early_taken.get((event_id, key), ZERO)
        late_units = late_taken.get((event_id, key), ZERO)
        certain = min(base_units, early_units, late_units)
        if (
            event_id in account_early_checked_events
            and not sale_pair.get(event_id, False)
            and sale_has_broker.get(event_id, False)
        ):
            certain = min(certain, account_early_taken.get((event_id, key), ZERO))
        extra = base_units - certain
        if extra > ZERO:
            uncertain_final[(event_id, key)] = extra

    # Which baseline known slices become uncertain (latest units first).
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
            factor_units = slice_final_units[idx]
            if factor_units <= ZERO:
                continue
            if remaining >= factor_units:
                mark_units[idx] = match.units
                remaining -= factor_units
            else:
                mark_units[idx] = match.units * (remaining / factor_units)
                remaining = ZERO

    uncertain_by_sale: dict[int, int | None] = {}
    for idx, match in enumerate(matches):
        if match.sell_event_id not in bonus_sales:
            continue
        key = slice_keys[idx]
        if key is None or not match.acquired_known:
            continue
        mark_units[idx] = match.units
    pool_unknown_cache: dict[frozenset[int], list[_OrderLot]] = {}

    def _pool_unknown(sale_obj: _OrderSale | None) -> list[_OrderLot]:
        if sale_obj is None:
            return unknown_lots
        key = frozenset(sale_obj.source_accounts)
        cached = pool_unknown_cache.get(key)
        if cached is None:
            cached = [
                lot
                for lot in recorder.lots
                if not lot.acquired_known and lot.account_id in key
            ]
            pool_unknown_cache[key] = cached
        return cached

    rebuilt: list[ClosedLotMatch] = []
    for idx, match in enumerate(matches):
        key = slice_keys[idx]
        base_order = (
            match_order.get(key, (None, None))
            if has_moves and key is not None
            else (None, None)
        )
        base_order_e, base_order_l = base_order
        mark = mark_units.get(idx)
        if mark is None or mark <= ZERO:
            if not has_moves:
                rebuilt.append(match)
                continue
            keep_early = (
                match.order_early
                if match.order_uncertain and match.order_early is not None
                else base_order_e
            )
            keep_late = (
                match.order_late
                if match.order_uncertain and match.order_late is not None
                else base_order_l
            )
            rebuilt.append(
                replace(
                    match,
                    order_early=keep_early,
                    order_late=keep_late,
                )
            )
            continue
        if match.sell_event_id not in uncertain_by_sale:
            sale_day = sale_days.get(match.sell_event_id, match.sell_date)
            sale_obj = next(
                (sale for sale in recorder.sales if sale.event_id == match.sell_event_id),
                None,
            )
            candidates = _pool_unknown(sale_obj)
            uncertain_by_sale[match.sell_event_id] = _unknown_source_event(
                candidates, earliest, sale_day
            )
        if match.sell_event_id in bonus_sales:
            source_event = bonus_sales[match.sell_event_id]
            rebuilt.append(
                replace(
                    _mark_match_noted(match, source_event, BONUS_BETWEEN_NOTE),
                    order_early=-1,
                    order_late=max_rank,
                )
            )
            continue
        source_event = uncertain_by_sale[match.sell_event_id]
        recorder.applied_marks[(match.sell_event_id, match.lot_id)] += mark
        rebuilt.extend(
            split_marked_match(
                match,
                mark,
                source_event,
                known_order_early=base_order_e,
                known_order_late=base_order_l,
                uncertain_order_early=-1,
                uncertain_order_late=max_rank,
            )
        )
    return rebuilt
