"""Bonus stripping: s.94(8) of the 1961 Act / s.175(9)-(10) of the 2025 Act (issue #62).

# See docs/tax-rules.md#bonus-stripping

One rule, worked out in the order things happened on a person's (PAN's) accounts for one
instrument. It runs inside the replay so every later figure (lots, average cost, unrealized gain,
realized gains, harvesting, Schedule 112A CSV and MCP) reads the adjusted lots and matches:

- the three-month purchase window and nine-month sale window count from the action's record date,
  or from its ex-date when no record date was entered (and the row says so);
- units of a mutual fund/ETF are covered every year; shares and other securities from FY 2022-23
  (AY 2023-24);
- a sale between the record date and the bonus allotment date counts as still holding the bonus
  units that are due (the reading that does not understate tax, marked not verified);
- the ignored loss is added to the bonus units still held at that moment in proportion to their
  number. Where two bonus actions would both catch the same loss, the earlier action takes it once.
  Spreading over several bonus lots is not settled by any source, so it is marked not verified;
- a split or consolidation between the dates scales both original and bonus units (not treated as
  a bonus); that reading is also marked not verified;
- a sale matched to a lot whose cost or purchase date is unknown, or whose sale price is unknown,
  stays unknown: no loss or adjustment is invented;
- an intraday/speculative match is not a sale of an original lot and is left alone.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from chavanni.core.ledger.models import (
    ZERO,
    BonusEffect,
    ClosedLotMatch,
    CorporateAction,
    Ledger,
    OpenLot,
    ReplayResult,
    bonus_lot_id,
)
from chavanni.core.tax.rules import (
    TaxRuleDecision,
    add_months,
    classify_disposal,
    grandfathering_applies,
    split_lot_is_gain,
)

PAISE = Decimal("0.01")
BONUS_STRIPPING_RULE_REF = "docs/tax-rules.md#bonus-stripping"
BONUS_STRIPPING_RULE_STATUS = "not_verified"

# Up to FY 2021-22 only units (mutual fund and UTI units) were covered; from FY 2022-23 shares
# and other securities too. See docs/tax-rules.md#bonus-stripping.
SECURITIES_FIRST_FY = "2022-23"
UNIT_KINDS = frozenset({"mutual_fund", "etf"})


def _q2(value: Decimal) -> Decimal:
    return value.quantize(PAISE)


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _join_notes(*notes: str | None) -> str | None:
    kept = [n for n in notes if n]
    return " ".join(kept) if kept else None


def indian_fy(d: date) -> str:
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def bonus_stripping_applies(instrument_kind: str, sale_date: date) -> bool:
    """Units every year; shares and other securities from FY 2022-23."""
    if instrument_kind in UNIT_KINDS:
        return True
    return indian_fy(sale_date) >= SECURITIES_FIRST_FY


def effective_record_date(ca: CorporateAction) -> tuple[date, bool]:
    """(date the rule's limits count from, True when the ex-date was used as fallback)."""
    if ca.record_date is not None:
        return ca.record_date, False
    return ca.ex_date, True


def _buy_window_start(record_date: date) -> date:
    return add_months(record_date, -3)


def _sale_window_end(record_date: date) -> date:
    return add_months(record_date, 9)


def _in_buy_window(acq_date: date, record_date: date, ca: CorporateAction) -> bool:
    # Inclusive of the day exactly 3 months before the record date, and before the record date
    # and the ex-date (a lot bought on/after the ex-date does not receive the bonus in the app).
    return _buy_window_start(record_date) <= acq_date < record_date and acq_date < ca.ex_date


def _in_sale_window(sell_date: date, record_date: date) -> bool:
    # Inclusive of the day exactly 9 months after the record date.
    return record_date < sell_date <= _sale_window_end(record_date)


@dataclass(frozen=True, slots=True)
class MatchTaxOutcome:
    """The tax result of one closed FIFO slice, before bonus-stripping loss disallowance."""

    gain: Decimal
    actual_cost: Decimal
    cost_of_acquisition: Decimal
    fmv_2018_total: Decimal | None
    grandfathered: bool
    decision: TaxRuleDecision


def match_tax_outcome(
    ledger: Ledger, match: ClosedLotMatch, scheme_basis_fn
) -> MatchTaxOutcome:
    """Classify a closed match and work out its gain, using its current (tax) cost.

    `match.cost_amount` already carries any bonus-stripping adjustment allocated to this slice.
    """
    inst = ledger.instruments[match.instrument_id]
    basis = scheme_basis_fn(ledger, match.instrument_id, match.sell_date)
    actual_cost = match.cost_amount + match.allocated_acq_fees
    is_gain = (
        split_lot_is_gain(
            sale=match.sale_amount, sell_costs=match.allocated_sell_fees, cost=actual_cost
        )
        if match.split_date is not None
        else None
    )
    decision = classify_disposal(
        kind=inst.effective_kind,
        scheme_basis=basis,
        acq_date=match.acq_date,
        sell_date=match.sell_date,
        sell_event_type=match.sell_event_type,
        lot_event_type=match.lot_event_type,
        split_date=match.split_date,
        gain=is_gain,
    )
    cost_of_acq = actual_cost
    fmv_total: Decimal | None = None
    grandfathered = False
    if (
        decision.section == "112A"
        and grandfathering_applies(match.acq_date, match.split_date)
        and match.instrument_id in ledger.nav_2018
    ):
        fmv_total = ledger.nav_2018[match.instrument_id] * match.units
        deemed = max(actual_cost, min(fmv_total, match.sale_amount))
        if deemed > actual_cost:
            grandfathered = True
        cost_of_acq = deemed
    sale_q = _q2(match.sale_amount)
    fee_q = _q2(match.allocated_sell_fees)
    cost_q = _q2(cost_of_acq)
    gain_q = sale_q - fee_q - cost_q
    return MatchTaxOutcome(
        gain=gain_q,
        actual_cost=actual_cost,
        cost_of_acquisition=cost_of_acq,
        fmv_2018_total=fmv_total,
        grandfathered=grandfathered,
        decision=decision,
    )


def ignored_loss_note(
    *,
    loss: Decimal,
    sale_date: date,
    record_date: date,
    used_ex_date: bool,
    bonus_units: Decimal,
    split_between: bool = False,
) -> str:
    date_text = (
        f"ex-date {record_date.isoformat()} (no record date was entered)"
        if used_ex_date
        else f"record date {record_date.isoformat()}"
    )
    text = (
        f"Not verified: the bonus-stripping loss of ₹{_money(loss)} on the sale of "
        f"{sale_date.isoformat()} is ignored under s.94(8) / s.175(9)-(10) and added to the cost "
        f"of {_plain(bonus_units)} bonus units still held, in proportion to their number "
        f"({date_text}; spreading over several bonus lots is not verified — "
        f"{BONUS_STRIPPING_RULE_REF})."
    )
    if split_between:
        text += (
            " A split or consolidation between the dates is treated as scaling the original and "
            "bonus units, not as a bonus; that reading is not verified."
        )
    return text


def bonus_cost_adjustment_note(adjustment: Decimal) -> str:
    return (
        f"Not verified: cost includes ₹{_money(adjustment)} added by the bonus-stripping rule "
        f"from an earlier ignored loss ({BONUS_STRIPPING_RULE_REF})."
    )


def _bonus_lot_note(amount: Decimal, records: list[_AdjustmentRecord]) -> str:
    dates = ", ".join(sorted({r.sale_date.isoformat() for r in records}))
    when = f" on {dates}" if dates else ""
    return (
        f"Not verified: this bonus lot's cost includes ₹{_money(amount)} from a bonus-stripping "
        f"loss ignored{when}; spreading it over the bonus units held at that moment is not "
        f"verified ({BONUS_STRIPPING_RULE_REF})."
    )


@dataclass(slots=True)
class _AdjustmentRecord:
    loss: Decimal
    sale_date: date
    record_date: date
    used_ex_date: bool
    action_id: int


@dataclass(slots=True)
class _BonusLotState:
    action_id: int
    account_id: int
    lot_id: int
    credited_on: date
    credited_units: Decimal
    credited: bool = False
    units: Decimal = ZERO
    adjustment_remaining: Decimal = ZERO
    records: list[_AdjustmentRecord] = field(default_factory=list)

    @property
    def held_units(self) -> Decimal:
        if self.credited:
            return self.units
        return self.credited_units


def _group_key(ledger: Ledger, instrument_id: int, owner_pan: str | None, account_id: int) -> tuple:
    if owner_pan:
        return (instrument_id, owner_pan)
    return (instrument_id, f"account:{account_id}")


def _can_strip(match: ClosedLotMatch) -> bool:
    # Non-taxable own-account transfers and fund mergers have no taxable loss to ignore.
    if (
        match.sell_event_type in ("TRANSFER_OUT", "SWITCH_OUT_MERGER")
        and match.sale_price_known
    ):
        return False
    return match.cost_known and match.acquired_known and match.sale_price_known


def _has_split_between(actions: list[CorporateAction], start: date, end: date) -> bool:
    return any(
        ca.action_kind == "SPLIT" and start < ca.ex_date <= end
        for ca in actions
    )


def apply_bonus_stripping(
    ledger: Ledger,
    replay: ReplayResult,
    cutoff: date,
    *,
    scheme_basis_fn,
) -> None:
    """Apply s.94(8) / s.175(9)-(10) to one replay result in place (issue #62).

    Runs after the FIFO replay, in chronological order per (instrument, PAN or account when PAN is
    unknown), across all of that person's accounts for the instrument. The shared result is what
    the engine, Tax page, harvesting, CSV and MCP all read.
    """
    if not replay.closed_matches and not replay.corporate_action_effects:
        return
    actions_by_inst: dict[int, list[CorporateAction]] = defaultdict(list)
    splits_by_inst: dict[int, list[CorporateAction]] = defaultdict(list)
    for inst_id, actions in ledger.corporate_actions.items():
        for ca in actions:
            if ca.ex_date > cutoff:
                continue
            if ca.action_kind == "BONUS":
                actions_by_inst[inst_id].append(ca)
            elif (
                ca.action_kind == "SPLIT"
                and ca.ratio_num > ZERO
                and ca.ratio_den > ZERO
            ):
                splits_by_inst[inst_id].append(ca)
    if not actions_by_inst:
        return
    for cas in actions_by_inst.values():
        cas.sort(key=lambda c: (_effective_sort_key(c)))
    for cas in splits_by_inst.values():
        cas.sort(key=lambda c: (c.ex_date, c.id))

    # One state per bonus lot (one action gave one account a bonus lot).
    states_by_group: dict[tuple, dict[int, _BonusLotState]] = defaultdict(dict)
    state_by_effect: dict[tuple[int, int], _BonusLotState] = {}
    seen_effects: set[tuple[int, int]] = set()
    all_effects: list[BonusEffect] = list(replay.corporate_action_effects)
    for eff in replay.pending_bonus_credits:
        if (eff.action_id, eff.account_id) not in {(e.action_id, e.account_id) for e in all_effects}:
            all_effects.append(eff)
    for eff in all_effects:
        key = (eff.action_id, eff.account_id)
        if key in seen_effects:
            continue
        seen_effects.add(key)
        if eff.credited_units <= ZERO:
            continue
        acct = ledger.accounts.get(eff.account_id)
        owner = acct.owner_pan if acct is not None else None
        gk = _group_key(ledger, eff.instrument_id, owner, eff.account_id)
        st = _BonusLotState(
            action_id=eff.action_id,
            account_id=eff.account_id,
            lot_id=bonus_lot_id(eff.action_id, eff.account_id),
            credited_on=eff.credited_on,
            credited_units=eff.credited_units,
            adjustment_remaining=eff.bonus_stripping_adjustment,
        )
        states_by_group[gk][st.lot_id] = st
        state_by_effect[key] = st
    if not states_by_group:
        return

    matches_by_group: dict[tuple, list[tuple[int, ClosedLotMatch]]] = defaultdict(list)
    for idx, match in enumerate(replay.closed_matches):
        gk = _group_key(
            ledger,
            match.instrument_id,
            match.owner_pan,
            match.lot_account_id if match.lot_account_id is not None else match.account_id,
        )
        matches_by_group[gk].append((idx, match))

    working = list(replay.closed_matches)
    for gk, states in states_by_group.items():
        inst_id = gk[0]
        actions = actions_by_inst.get(inst_id, [])
        if not actions:
            continue
        group_matches = sorted(
            matches_by_group.get(gk, []), key=lambda pair: (pair[1].sell_date, pair[0])
        )
        if not group_matches:
            continue
        action_states: dict[int, list[_BonusLotState]] = defaultdict(list)
        for st in states.values():
            action_states[st.action_id].append(st)
        for lst in action_states.values():
            lst.sort(key=lambda s: (s.account_id, s.lot_id))

        splits = splits_by_inst.get(inst_id, [])
        splits_on: dict[date, list[CorporateAction]] = defaultdict(list)
        for ca in splits:
            splits_on[ca.ex_date].append(ca)
        credits_on: dict[date, list[_BonusLotState]] = defaultdict(list)
        matches_on: dict[date, list[tuple[int, ClosedLotMatch]]] = defaultdict(list)
        dates: set[date] = set()
        for st in states.values():
            if st.credited_on <= cutoff:
                credits_on[st.credited_on].append(st)
                dates.add(st.credited_on)
        for d in splits_on:
            if d <= cutoff:
                dates.add(d)
        for idx, m in group_matches:
            matches_on[m.sell_date].append((idx, m))
            dates.add(m.sell_date)
        instrument = ledger.instruments.get(inst_id)
        if instrument is None:
            continue

        for day in sorted(dates):
            for ca in splits_on.get(day, []):
                factor = ca.ratio_num / ca.ratio_den
                for st in states.values():
                    if st.credited and st.credited_on < day:
                        st.units *= factor
            for st in credits_on.get(day, []):
                st.credited = True
                st.units = st.credited_units
            for idx, _old in matches_on.get(day, []):
                m = working[idx]
                # 1) If this sale draws on a bonus lot, carry its remaining adjustment into the
                #    sold slice in proportion to the units sold (oldest adjustment first).
                st = states.get(m.lot_id)
                if st is not None and st.credited and st.units > ZERO:
                    take_units = min(m.units, st.units)
                    if st.adjustment_remaining > ZERO and take_units > ZERO and m.units > ZERO:
                        if m.units >= st.units:
                            adj_take = st.adjustment_remaining
                        else:
                            adj_take = (
                                st.adjustment_remaining * m.units / st.units
                            ).quantize(PAISE, rounding=ROUND_FLOOR)
                            if adj_take > st.adjustment_remaining:
                                adj_take = st.adjustment_remaining
                        if adj_take > ZERO:
                            m = replace(
                                m,
                                cost_amount=m.cost_amount + adj_take,
                                bonus_stripping_adjustment=(
                                    m.bonus_stripping_adjustment + adj_take
                                ),
                                bonus_stripping_note=_join_notes(
                                    m.bonus_stripping_note,
                                    bonus_cost_adjustment_note(adj_take),
                                ),
                            )
                            st.adjustment_remaining -= adj_take
                    st.units -= take_units
                    if st.units < ZERO:
                        st.units = ZERO

                # 2) Is this a taxable sale slice of an original lot, at a loss, within a bonus
                #    action's windows while that action's bonus units are still held?
                if _can_strip(m) and m.bonus_stripping_loss_ignored <= ZERO:
                    if bonus_stripping_applies(instrument.effective_kind, m.sell_date):
                        outcome = match_tax_outcome(ledger, m, scheme_basis_fn)
                        if outcome.gain < ZERO and outcome.decision.term != "EXEMPT":
                            loss_q = -outcome.gain
                            for ca in actions:
                                rec, used_ex = effective_record_date(ca)
                                if not _in_sale_window(m.sell_date, rec):
                                    continue
                                if not _in_buy_window(m.acq_date, rec, ca):
                                    continue
                                held = [
                                    s
                                    for s in action_states.get(ca.id, [])
                                    if s.held_units > ZERO
                                ]
                                if not held:
                                    continue
                                counts = [s.held_units for s in held]
                                total_units = sum(counts, ZERO)
                                if total_units <= ZERO:
                                    continue
                                remaining = loss_q
                                for i, (target, units) in enumerate(zip(held, counts, strict=False)):
                                    if i == len(held) - 1:
                                        share = remaining
                                    else:
                                        share = (loss_q * units / total_units).quantize(
                                            PAISE, rounding=ROUND_FLOOR
                                        )
                                        if share > remaining:
                                            share = remaining
                                    if share > ZERO:
                                        target.adjustment_remaining += share
                                        target.records.append(
                                            _AdjustmentRecord(
                                                loss=share,
                                                sale_date=m.sell_date,
                                                record_date=rec,
                                                used_ex_date=used_ex,
                                                action_id=ca.id,
                                            )
                                        )
                                    remaining -= share
                                split_between = _has_split_between(
                                    list(ledger.corporate_actions.get(inst_id, [])),
                                    m.acq_date,
                                    m.sell_date,
                                )
                                note = ignored_loss_note(
                                    loss=loss_q,
                                    sale_date=m.sell_date,
                                    record_date=rec,
                                    used_ex_date=used_ex,
                                    bonus_units=total_units,
                                    split_between=split_between,
                                )
                                m = replace(
                                    m,
                                    bonus_stripping_loss_ignored=(
                                        m.bonus_stripping_loss_ignored + loss_q
                                    ),
                                    bonus_stripping_note=_join_notes(
                                        m.bonus_stripping_note, note
                                    ),
                                )
                                break
                working[idx] = m

    replay.closed_matches[:] = working

    # Put the remaining adjustments on open bonus lots and on pending bonus effects.
    open_by_lot: dict[tuple[int, int], OpenLot] = {
        (lot.instrument_id, lot.lot_id): lot for lot in replay.open_lots
    }
    effect_updates: dict[tuple[int, int], BonusEffect] = {}
    for gk, states in states_by_group.items():
        inst_id = gk[0]
        for st in states.values():
            if st.adjustment_remaining <= ZERO:
                continue
            note = _bonus_lot_note(st.adjustment_remaining, st.records)
            if st.credited:
                lot = open_by_lot.get((inst_id, st.lot_id))
                if lot is not None:
                    lot.remaining_cost += st.adjustment_remaining
                    lot.unit_cost = (
                        lot.remaining_cost / lot.remaining_units
                        if lot.remaining_units > ZERO
                        else ZERO
                    )
                    lot.bonus_stripping_adjustment += st.adjustment_remaining
                    lot.bonus_stripping_note = _join_notes(lot.bonus_stripping_note, note)
            else:
                eff = next(
                    (
                        e
                        for e in replay.corporate_action_effects
                        if e.action_id == st.action_id and e.account_id == st.account_id
                    ),
                    None,
                )
                if eff is not None:
                    effect_updates[(st.action_id, st.account_id)] = replace(
                        eff,
                        bonus_stripping_adjustment=(
                            eff.bonus_stripping_adjustment + st.adjustment_remaining
                        ),
                        bonus_stripping_note=_join_notes(eff.bonus_stripping_note, note),
                    )
    if effect_updates:
        replay.corporate_action_effects[:] = [
            effect_updates.get((e.action_id, e.account_id), e)
            for e in replay.corporate_action_effects
        ]
        replay.pending_bonus_credits[:] = [
            effect_updates.get((e.action_id, e.account_id), e)
            for e in replay.pending_bonus_credits
        ]


def _effective_sort_key(ca: CorporateAction) -> tuple[date, date, int]:
    rec, _ = effective_record_date(ca)
    return (rec, ca.ex_date, ca.id)


def harvest_loss_ignored_note(
    ledger: Ledger,
    replay: ReplayResult,
    lot: OpenLot,
    *,
    on_date: date,
    market_value: Decimal | None,
    cost: Decimal,
) -> str | None:
    """Why a hypothetical sale of `lot` at a loss on `on_date` would have its loss ignored.

    Used by tax harvesting so it never suggests a loss this rule would ignore. Returns the
    one-line "not verified" reason, or None when the loss would be allowed.
    """
    if market_value is None:
        return None
    if _q2(market_value) - _q2(cost) >= ZERO:
        return None
    inst = ledger.instruments.get(lot.instrument_id)
    if inst is None or not lot.acquired_known:
        return None
    if not bonus_stripping_applies(inst.effective_kind, on_date):
        return None
    actions = [
        ca
        for ca in ledger.corporate_actions.get(lot.instrument_id, [])
        if ca.action_kind == "BONUS" and ca.ex_date <= on_date
    ]
    actions.sort(key=_effective_sort_key)
    acct = ledger.accounts.get(lot.account_id)
    lot_owner = acct.owner_pan if acct is not None else lot.owner_pan
    for ca in actions:
        rec, used_ex = effective_record_date(ca)
        if not _in_sale_window(on_date, rec):
            continue
        if not _in_buy_window(lot.acq_date, rec, ca):
            continue
        bonus_held = any(
            other.bonus_action_id == ca.id
            and other.instrument_id == lot.instrument_id
            and other.remaining_units > ZERO
            and (
                (ledger.accounts.get(other.account_id).owner_pan
                 if ledger.accounts.get(other.account_id) is not None
                 else other.owner_pan)
                == lot_owner
            )
            for other in replay.open_lots
        )
        if not bonus_held:
            for eff in replay.pending_bonus_credits:
                if eff.action_id != ca.id or eff.credited_units <= ZERO:
                    continue
                eff_acc = ledger.accounts.get(eff.account_id)
                eff_owner = eff_acc.owner_pan if eff_acc is not None else None
                if eff_owner == lot_owner or lot_owner is None:
                    bonus_held = True
                    break
        if bonus_held:
            date_text = (
                f"ex-date {rec.isoformat()} (no record date was entered)"
                if used_ex
                else f"record date {rec.isoformat()}"
            )
            return (
                "Not verified: selling this lot at a loss now would have that loss ignored "
                "under s.94(8) / s.175(9)-(10) because bonus units from the action are still "
                f"held ({date_text}; {BONUS_STRIPPING_RULE_REF})."
            )
    return None
