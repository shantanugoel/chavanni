"""Bonus stripping: s.94(8) of the 1961 Act / s.175(9)-(10) of the 2025 Act (issue #62).

# See docs/tax-rules.md#bonus-stripping

One rule, worked out inside the replay after all events of each day, per person (PAN) and
instrument across all of that person's accounts:

- the three-month purchase window and nine-month sale window count from the action's record date,
  or from its ex-date when no record date was entered (and the row says so);
- units of a mutual fund/ETF are covered every year; shares and other securities from FY 2022-23
  (AY 2023-24);
- "still held" means held at the end of the sale day after every sale of that day, whatever order
  the sales were entered in. A sale of 150 that leaves 50 bonus units still held gives the ignored
  loss to those 50 only;
- a sale between the record date and the bonus allotment date counts the bonus units that are due
  as held (the reading that does not understate tax, marked not verified);
- the ignored loss is added to the bonus units still held at the end of that day (open lots and
  units due but not yet allotted alike), in proportion to their number. Where two bonus actions
  would both catch the same loss, the earlier action takes it once. Spreading over several bonus
  lots is not settled by any source, so it is marked not verified;
- bonus units that left by a transfer still count as held if the same PAN has an incoming transfer
  of that share within the window. The lot that should carry the loss cannot be identified until
  issue #24 carries lots across transfers, so the loss is ignored and the row says the amount was
  not added to any lot yet and the cost must be checked by hand. A transfer out with no incoming
  transfer in the PAN means the units are gone: the rule does not apply, with a note;
- if the original lot's cost or purchase date is unknown, the ignored loss is unknown, so the
  bonus units that would carry it are marked cost unknown (never zero) and a later sale of them is
  incomplete like any other unknown cost. If the rule certainly cannot apply (outside the 9 months,
  no bonus unit held, purchase date known outside the 3 months), nothing changes;
- a split or consolidation between the dates scales both original and bonus units (not a bonus);
  a demerger scales the bonus lot's cost, including the added loss, through the normal replay;
- a sale matched to a lot whose sale price is unknown stays unknown: no adjustment is invented;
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
)
from chavanni.core.tax.rules import (
    TaxRuleDecision,
    add_months,
    classify_disposal,
    grandfathering_applies,
    lot_is_gain,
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
    # Inclusive of the day exactly 3 months before the record date, before the record date, and
    # before the ex-date (a lot bought on/after the ex-date does not receive the bonus in the app).
    return _buy_window_start(record_date) <= acq_date < record_date and acq_date < ca.ex_date


def _in_sale_window(sell_date: date, record_date: date) -> bool:
    # Inclusive of the day exactly 9 months after the record date. A sale on the record date (or
    # between the ex-date and a later record date) is not "after" it, so its loss stays allowed;
    # docs/tax-rules.md#bonus-stripping states this reading is not verified.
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
    ledger: Ledger, match: ClosedLotMatch, scheme_class_fn
) -> MatchTaxOutcome:
    """Classify a closed match and work out its gain, using its current (tax) cost.

    `match.cost_amount` already carries any bonus-stripping adjustment allocated to this slice.
    `scheme_class_fn(ledger, instrument_id, date)` returns a ClassDecision with basis/source.
    """
    inst = ledger.instruments[match.instrument_id]
    cls = scheme_class_fn(ledger, match.instrument_id, match.sell_date)
    basis = cls.basis
    guessed = cls.guessed
    actual_cost = match.cost_amount + match.allocated_acq_fees
    is_gain = (
        lot_is_gain(
            sale=match.sale_amount, sell_costs=match.allocated_sell_fees, cost=actual_cost
        )
        if match.split_date is not None or guessed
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
        guessed=guessed,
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


def _date_text(record_date: date, used_ex_date: bool) -> str:
    return (
        f"ex-date {record_date.isoformat()} (no record date was entered)"
        if used_ex_date
        else f"record date {record_date.isoformat()}"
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
    text = (
        f"Not verified: the bonus-stripping loss of ₹{_money(loss)} on the sale of "
        f"{sale_date.isoformat()} is ignored under s.94(8) / s.175(9)-(10) and added to the cost "
        f"of {_plain(bonus_units)} bonus units still held at the end of that day, in proportion "
        f"to their number ({_date_text(record_date, used_ex_date)}; spreading over several bonus "
        f"lots is not verified — {BONUS_STRIPPING_RULE_REF})."
    )
    if split_between:
        text += (
            " A split or consolidation between the dates is treated as scaling the original and "
            "bonus units, not as a bonus; that reading is not verified."
        )
    return text


def unallocated_loss_note(
    *,
    loss: Decimal,
    sale_date: date,
    record_date: date,
    used_ex_date: bool,
    moved_adjustment: Decimal,
) -> str:
    text = (
        f"Not verified: the bonus-stripping loss of ₹{_money(loss)} on the sale of "
        f"{sale_date.isoformat()} is ignored under s.94(8) / s.175(9)-(10) because bonus units "
        "from the action left by a transfer and the same PAN has an incoming transfer of this "
        f"share within the window ({_date_text(record_date, used_ex_date)}). The amount is NOT "
        "added to any lot yet because the moved bonus lot cannot be identified; the cost must be "
        f"checked by hand ({BONUS_STRIPPING_RULE_REF})."
    )
    if moved_adjustment > ZERO:
        text += (
            f" ₹{_money(moved_adjustment)} of bonus-stripping adjustment already on the moved "
            "bonus units was not carried across the transfer; check that cost by hand too."
        )
    return text


def gone_transfer_note(
    *, record_date: date, used_ex_date: bool, moved_adjustment: Decimal
) -> str:
    text = (
        "Not verified: bonus units from this action left by a transfer and there is no incoming "
        "transfer of this share in this PAN within the window, so they are treated as gone and "
        f"this loss is allowed ({_date_text(record_date, used_ex_date)}; "
        f"{BONUS_STRIPPING_RULE_REF}). If this was a move between your own accounts, check it."
    )
    if moved_adjustment > ZERO:
        text += (
            f" ₹{_money(moved_adjustment)} of bonus-stripping adjustment already on the moved "
            "bonus units was not carried across the transfer; check that cost by hand."
        )
    return text


def unknown_loss_note(
    *,
    sale_date: date,
    record_date: date,
    used_ex_date: bool,
    bonus_units: Decimal,
    moved: bool,
    moved_adjustment: Decimal,
) -> str:
    if moved:
        text = (
            "Not verified: this sale's cost or purchase date is unknown, so whether a "
            "bonus-stripping loss arose and the cost to add to the bonus units are unknown; the "
            "bonus units left by a transfer and an incoming transfer is present in this PAN "
            f"({_date_text(record_date, used_ex_date)}). The unknown cost is not added to any "
            f"lot; check it by hand ({BONUS_STRIPPING_RULE_REF})."
        )
    else:
        text = (
            "Not verified: this sale's cost or purchase date is unknown, so whether a "
            f"bonus-stripping loss arose on {sale_date.isoformat()} and the cost to add to the "
            f"{_plain(bonus_units)} bonus units still held are unknown. Those bonus units' cost "
            f"is marked unknown, never zero ({_date_text(record_date, used_ex_date)}; "
            f"{BONUS_STRIPPING_RULE_REF})."
        )
    if moved_adjustment > ZERO:
        text += (
            f" ₹{_money(moved_adjustment)} of bonus-stripping adjustment already on the moved "
            "bonus units was not carried across the transfer; check that cost by hand."
        )
    return text


def unknown_bonus_cost_note(*, sale_date: date, record_date: date, used_ex_date: bool) -> str:
    return (
        "Not verified: a bonus-stripping loss on the original units sold on "
        f"{sale_date.isoformat()} is unknown because their cost or purchase date is unknown, so "
        "this bonus lot's cost is unknown, never zero "
        f"({_date_text(record_date, used_ex_date)}; {BONUS_STRIPPING_RULE_REF})."
    )


def bonus_cost_adjustment_note(adjustment: Decimal) -> str:
    return (
        f"Not verified: cost includes ₹{_money(adjustment)} added by the bonus-stripping rule "
        f"from an earlier ignored loss ({BONUS_STRIPPING_RULE_REF})."
    )


@dataclass(slots=True)
class BonusTransferTracker:
    """Bonus units that left by TRANSFER_OUT, and any adjustment already on them (issue #62/#24)."""

    left_units: dict[int, Decimal] = field(default_factory=dict)
    left_adjustment: dict[int, Decimal] = field(default_factory=dict)
    left_dates: dict[int, list[date]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PendingBonusUpdate:
    """Change to a pending (entitled, not yet credited) bonus effect at the end of a day."""

    action_id: int
    account_id: int
    add_amount: Decimal = ZERO
    add_note: str | None = None
    cost_unknown_note: str | None = None


def _effective_sort_key(ca: CorporateAction) -> tuple[date, date, int]:
    rec, _ = effective_record_date(ca)
    return (rec, ca.ex_date, ca.id)


def _can_strip(match: ClosedLotMatch) -> bool:
    if (
        match.sell_event_type in ("TRANSFER_OUT", "SWITCH_OUT_MERGER")
        and match.sale_price_known
    ):
        return False
    return match.cost_known and match.acquired_known and match.sale_price_known


def _has_split_between(actions: list[CorporateAction], start: date, end: date) -> bool:
    return any(ca.action_kind == "SPLIT" and start < ca.ex_date <= end for ca in actions)


def apply_bonus_stripping_day(
    ledger: Ledger,
    *,
    instrument_id: int,
    owner_pan: str | None,
    day: date,
    actions: list[CorporateAction],
    closed_matches: list[ClosedLotMatch],
    day_match_indices: list[int],
    lots_by_acc: dict[int, object],
    account_ids: list[int],
    pending_effects: list[BonusEffect],
    tracker: BonusTransferTracker,
    transfer_in_dates: list[date],
    scheme_class_fn,
) -> list[PendingBonusUpdate]:
    """Apply s.94(8) / s.175(9)-(10) at the end of one replay day (issue #62).

    The replay has already applied every action and event of `day`: FIFO matches exist and bonus
    lots/pending units are the ones still held at the end of the day, whatever order the day's
    sales were entered in. This function only reads those matches and adjusts the cost of the
    bonus units still held at the end of the day (credit lots or pending effects); splits,
    demergers and later sales then follow from the normal replay.
    """
    _ = owner_pan
    if not day_match_indices:
        return []
    inst = ledger.instruments.get(instrument_id)
    if inst is None or not bonus_stripping_applies(inst.effective_kind, day):
        return []
    bonus_actions = sorted(
        [ca for ca in actions if ca.action_kind == "BONUS" and ca.ex_date <= day],
        key=_effective_sort_key,
    )
    if not bonus_actions:
        return []

    # Record bonus units that left by a transfer today, and carry the "earlier adjustment" note
    # onto every slice that includes a bonus-stripping adjustment.
    for idx in day_match_indices:
        m = closed_matches[idx]
        if (
            m.sell_event_type == "TRANSFER_OUT"
            and m.sale_price_known
            and m.bonus_action_id is not None
        ):
            tracker.left_units[m.bonus_action_id] = (
                tracker.left_units.get(m.bonus_action_id, ZERO) + m.units
            )
            tracker.left_dates.setdefault(m.bonus_action_id, []).append(day)
            if m.bonus_stripping_adjustment > ZERO:
                tracker.left_adjustment[m.bonus_action_id] = (
                    tracker.left_adjustment.get(m.bonus_action_id, ZERO)
                    + m.bonus_stripping_adjustment
                )
        if m.bonus_stripping_adjustment > ZERO:
            m = replace(
                m,
                bonus_stripping_note=_join_notes(
                    m.bonus_stripping_note,
                    bonus_cost_adjustment_note(m.bonus_stripping_adjustment),
                ),
            )
            closed_matches[idx] = m

    # Bonus units still held at the end of the day, by action: credited open lots and pending
    # (due but not yet allotted) effects.
    bonus_lots_by_action: dict[int, list[OpenLot]] = defaultdict(list)
    for aid in account_ids:
        for lot in lots_by_acc[aid]:
            if (
                lot.bonus_action_id is not None
                and lot.remaining_units > ZERO
            ):
                bonus_lots_by_action[lot.bonus_action_id].append(lot)
    for lst in bonus_lots_by_action.values():
        lst.sort(key=lambda lot: (lot.account_id, lot.lot_id))
    pending_by_action: dict[int, list[BonusEffect]] = defaultdict(list)
    for eff in pending_effects:
        if eff.credited_units > ZERO:
            pending_by_action[eff.action_id].append(eff)
    for lst in pending_by_action.values():
        lst.sort(key=lambda e: e.account_id)

    def direct_units(action_id: int) -> Decimal:
        return sum(
            (lot.remaining_units for lot in bonus_lots_by_action.get(action_id, [])), ZERO
        ) + sum(
            (eff.credited_units for eff in pending_by_action.get(action_id, [])), ZERO
        )

    def held_status(ca: CorporateAction, record_date: date) -> str:
        if direct_units(ca.id) > ZERO:
            return "direct"
        if tracker.left_units.get(ca.id, ZERO) > ZERO:
            last_left = max(tracker.left_dates.get(ca.id, [day]))
            incoming = any(
                record_date < td <= day and td >= last_left
                for td in transfer_in_dates
            )
            return "indirect" if incoming else "gone"
        return "none"

    loss_by_action: dict[int, Decimal] = defaultdict(lambda: ZERO)
    unknown_by_action: dict[int, tuple[date, date, bool]] = {}
    pending_updates: dict[tuple[int, int], dict[str, object]] = {}

    def add_pending(
        action_id: int,
        account_id: int,
        *,
        amount: Decimal = ZERO,
        note: str | None = None,
        unknown_note: str | None = None,
    ) -> None:
        slot = pending_updates.setdefault(
            (action_id, account_id),
            {"amount": ZERO, "notes": [], "unknown_notes": []},
        )
        slot["amount"] = slot["amount"] + amount
        if note:
            slot["notes"].append(note)
        if unknown_note:
            slot["unknown_notes"].append(unknown_note)

    actions_for_note = list(ledger.corporate_actions.get(instrument_id, []))

    for idx in day_match_indices:
        m = closed_matches[idx]
        if not (
            m.sell_event_type not in ("TRANSFER_OUT", "SWITCH_OUT_MERGER")
            or not m.sale_price_known
        ) or not m.sale_price_known:
            continue
        # Unknown cost or purchase date (finding 5): if the windows and held bonus units make the
        # rule possibly apply, the ignored loss and the bonus cost are unknown, never zero.
        if not (m.cost_known and m.acquired_known):
            chosen: tuple[CorporateAction, date, bool, str] | None = None
            gone: tuple[CorporateAction, date, bool] | None = None
            for ca in bonus_actions:
                rec, used_ex = effective_record_date(ca)
                if not _in_sale_window(m.sell_date, rec):
                    continue
                if m.acquired_known and not _in_buy_window(m.acq_date, rec, ca):
                    continue
                status = held_status(ca, rec)
                if status in ("direct", "indirect"):
                    chosen = (ca, rec, used_ex, status)
                    break
                if status == "gone" and gone is None:
                    gone = (ca, rec, used_ex)
            if chosen is not None:
                ca, rec, used_ex, status = chosen
                moved = status == "indirect"
                note = unknown_loss_note(
                    sale_date=m.sell_date,
                    record_date=rec,
                    used_ex_date=used_ex,
                    bonus_units=direct_units(ca.id),
                    moved=moved,
                    moved_adjustment=tracker.left_adjustment.get(ca.id, ZERO),
                )
                m = replace(
                    m,
                    bonus_stripping_note=_join_notes(m.bonus_stripping_note, note),
                )
                closed_matches[idx] = m
                if not moved:
                    unknown_by_action.setdefault(ca.id, (m.sell_date, rec, used_ex))
            elif gone is not None:
                ca, rec, used_ex = gone
                note = gone_transfer_note(
                    record_date=rec,
                    used_ex_date=used_ex,
                    moved_adjustment=tracker.left_adjustment.get(ca.id, ZERO),
                )
                m = replace(
                    m,
                    bonus_stripping_note=_join_notes(m.bonus_stripping_note, note),
                )
                closed_matches[idx] = m
            continue

        if not _can_strip(m):
            continue
        if m.bonus_stripping_loss_ignored > ZERO:
            continue
        outcome = match_tax_outcome(ledger, m, scheme_class_fn)
        if outcome.gain >= ZERO or outcome.decision.term == "EXEMPT":
            continue
        loss_q = -outcome.gain
        chosen: tuple[CorporateAction, date, bool, str] | None = None
        gone: tuple[CorporateAction, date, bool] | None = None
        for ca in bonus_actions:
            rec, used_ex = effective_record_date(ca)
            if not _in_sale_window(m.sell_date, rec):
                continue
            if not _in_buy_window(m.acq_date, rec, ca):
                continue
            status = held_status(ca, rec)
            if status in ("direct", "indirect"):
                chosen = (ca, rec, used_ex, status)
                break
            if status == "gone" and gone is None:
                gone = (ca, rec, used_ex)
        if chosen is not None:
            ca, rec, used_ex, status = chosen
            if status == "indirect":
                note = unallocated_loss_note(
                    loss=loss_q,
                    sale_date=m.sell_date,
                    record_date=rec,
                    used_ex_date=used_ex,
                    moved_adjustment=tracker.left_adjustment.get(ca.id, ZERO),
                )
                m = replace(
                    m,
                    bonus_stripping_loss_ignored=loss_q,
                    bonus_stripping_unallocated_loss=loss_q,
                    bonus_stripping_note=_join_notes(m.bonus_stripping_note, note),
                )
            else:
                units = direct_units(ca.id)
                split_between = _has_split_between(
                    actions_for_note, m.acq_date, m.sell_date
                )
                note = ignored_loss_note(
                    loss=loss_q,
                    sale_date=m.sell_date,
                    record_date=rec,
                    used_ex_date=used_ex,
                    bonus_units=units,
                    split_between=split_between,
                )
                loss_by_action[ca.id] += loss_q
                m = replace(
                    m,
                    bonus_stripping_loss_ignored=loss_q,
                    bonus_stripping_note=_join_notes(m.bonus_stripping_note, note),
                )
            closed_matches[idx] = m
        elif gone is not None:
            ca, rec, used_ex = gone
            note = gone_transfer_note(
                record_date=rec,
                used_ex_date=used_ex,
                moved_adjustment=tracker.left_adjustment.get(ca.id, ZERO),
            )
            m = replace(
                m,
                bonus_stripping_note=_join_notes(m.bonus_stripping_note, note),
            )
            closed_matches[idx] = m

    # Mark bonus units whose cost becomes unknown, never zero (finding 5).
    for action_id, (sale_date, rec, used_ex) in unknown_by_action.items():
        lot_note = unknown_bonus_cost_note(
            sale_date=sale_date, record_date=rec, used_ex_date=used_ex
        )
        for lot in bonus_lots_by_action.get(action_id, []):
            lot.cost_known = False
            lot.quality_note = _join_notes(lot.quality_note, lot_note)
            lot.bonus_stripping_note = _join_notes(lot.bonus_stripping_note, lot_note)
        for eff in pending_by_action.get(action_id, []):
            add_pending(
                action_id,
                eff.account_id,
                unknown_note=lot_note,
            )

    # Add each action's total ignored loss for the day to the bonus units still held at day end,
    # once, in proportion to their number (paise, last target takes the remainder). Allocating
    # after looking at every sale of the day makes the result independent of entry order.
    for action_id, total_loss in loss_by_action.items():
        if total_loss <= ZERO:
            continue
        targets: list[tuple[str, object, int, Decimal]] = []
        for lot in bonus_lots_by_action.get(action_id, []):
            targets.append(("lot", lot, lot.account_id, lot.remaining_units))
        for eff in pending_by_action.get(action_id, []):
            targets.append(("pending", eff, eff.account_id, eff.credited_units))
        targets.sort(key=lambda t: (t[2], 0 if t[0] == "lot" else 1, getattr(t[1], "lot_id", 0)))
        total_units = sum((u for *_, u in targets), ZERO)
        if total_units <= ZERO:
            continue
        remaining = total_loss
        for i, (kind, target, _account_id, units) in enumerate(targets):
            if i == len(targets) - 1:
                share = remaining
            else:
                share = (total_loss * units / total_units).quantize(
                    PAISE, rounding=ROUND_FLOOR
                )
                if share > remaining:
                    share = remaining
            if share > ZERO:
                note = bonus_cost_adjustment_note(share)
                if kind == "lot":
                    lot = target
                    assert isinstance(lot, OpenLot)
                    lot.remaining_cost += share
                    lot.bonus_stripping_adjustment += share
                    lot.unit_cost = (
                        lot.remaining_cost / lot.remaining_units
                        if lot.remaining_units > ZERO
                        else ZERO
                    )
                    lot.bonus_stripping_note = _join_notes(
                        lot.bonus_stripping_note, note
                    )
                else:
                    eff = target
                    assert isinstance(eff, BonusEffect)
                    add_pending(action_id, eff.account_id, amount=share, note=note)
            remaining -= share

    updates: list[PendingBonusUpdate] = []
    for (action_id, account_id), slot in pending_updates.items():
        notes = [n for n in slot["notes"] if n]
        unk = [n for n in slot["unknown_notes"] if n]
        updates.append(
            PendingBonusUpdate(
                action_id=action_id,
                account_id=account_id,
                add_amount=slot["amount"],
                add_note=" ".join(notes) if notes else None,
                cost_unknown_note=" ".join(unk) if unk else None,
            )
        )
    return updates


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
                (
                    ledger.accounts.get(other.account_id).owner_pan
                    if ledger.accounts.get(other.account_id) is not None
                    else other.owner_pan
                )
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
        if not bonus_held and lot_owner:
            acct_ids = {
                a.id
                for a in ledger.accounts.values()
                if a.owner_pan == lot_owner
            }
            transfer_out_dates = [
                ev.trade_date
                for ev in ledger.events
                if ev.instrument_id == lot.instrument_id
                and ev.event_type == "TRANSFER_OUT"
                and ev.account_id in acct_ids
                and rec < ev.trade_date <= on_date
                and abs(ev.quantity) > ZERO
            ]
            if transfer_out_dates:
                last_left = max(transfer_out_dates)
                if any(
                    ev.instrument_id == lot.instrument_id
                    and ev.event_type == "TRANSFER_IN"
                    and ev.account_id in acct_ids
                    and last_left <= ev.trade_date <= on_date
                    and abs(ev.quantity) > ZERO
                    for ev in ledger.events
                ):
                    bonus_held = True
        if bonus_held:
            date_text = _date_text(rec, used_ex)
            return (
                "Not verified: selling this lot at a loss now would have that loss ignored "
                "under s.94(8) / s.175(9)-(10) because bonus units from the action are still "
                f"held ({date_text}; {BONUS_STRIPPING_RULE_REF})."
            )
    return None
