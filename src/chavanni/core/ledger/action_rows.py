"""Rows that name a share after a merger, or a split with a new ISIN, replaced it (issue #26).

From the effective date on the old share doesn't exist. A row of that day or later that still names
it (a transfer between own demats, a gift, an old statement) is about the shares as they were before:
it is replayed at the end of the day before, and the action then converts what is left. The
depository's own record of the action, the old shares out and the new ones in, is left out: the
action itself does that. See docs/tax-rules.md#corporate-actions-and-transfers, decision 5.

Only the loaded ledger changes; the stored rows stay as they were printed.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal, localcontext

from chavanni.core.ledger.models import ZERO, Account, CorporateAction, Ledger, LedgerEvent
from chavanni.core.ledger.moves import (
    OWN_TRANSFER_MATCH_DAYS,
    counterparty_ok,
    move_row_blocked,
    mutual_unique,
    row_words,
)
from chavanni.core.ledger.settlement import (
    DEPOSITORY_TXN_KEY,
    KIND_MARKET,
    classify_narration,
    is_market_sale,
)

# How long after the effective date a credit counts as the action's: in the action's own units, and
# in any other units.
EXACT_CREDIT_DAYS = 365
OTHER_CREDIT_DAYS = 60
# A split's new ISIN may be recorded with another date than the split itself.
_LINK_DAYS = 60

ACTION_WORDS_RE = re.compile(
    r"\b(?:demerger|demerged|merger|merged|amalgamation|amalgamated|amalgamating|"
    r"corporate\s+action|scheme\s+merger)\b",
    re.IGNORECASE,
)
_REPLACED_WORDS_RE = re.compile(
    r"\b(?:split|sub[\s-]*division|consolidation|scheme\s+of\s+arrangement)\b", re.IGNORECASE
)
_OTHER_WORDS_RE = re.compile(
    r"\b(?:gift|transmission|off[\s-]*market|transfer|sale|sold|sell|market\s+sale)\b",
    re.IGNORECASE,
)

Mismatch = tuple[int, int, str, Decimal, Decimal]
# (ledger, instrument, day) -> units of every account at the end of the day, and which are brokers.
HeldBefore = Callable[[Ledger, int, date], tuple[dict[int, Decimal], set[int]]]


@dataclass(frozen=True, slots=True)
class _Replaced:
    """One share that another one replaced on `action.ex_date`, by the ids rows are stored under."""

    action: CorporateAction
    old_ids: frozenset[int]
    new_ids: frozenset[int]
    old_id: int
    new_id: int


def whole_units(
    units: Decimal, action: CorporateAction, *, whole: bool = True
) -> Decimal:
    """New shares for `units` old ones (floored to whole shares for Indian INR shares/ETFs)."""
    with localcontext() as ctx:
        ctx.prec = 60
        exact = units * action.ratio_num / action.ratio_den
        if not whole:
            return exact
        # 28-digit quotients drift by far less than any real fraction of a share.
        return (exact + Decimal("1e-12")).to_integral_value(rounding=ROUND_FLOOR)


def _stored(ev: LedgerEvent) -> int:
    return int(ev.instrument_id if ev.stored_instrument_id is None else ev.stored_instrument_id)


def _replaced_shares(ledger: Ledger) -> list[_Replaced]:
    resolution = ledger.link_resolution or ledger.memo.get("_link_resolution")

    def group(iid: int) -> frozenset[int]:
        return frozenset(resolution.group_of(iid)) if resolution is not None else frozenset({iid})

    links = [
        (int(old), int(new), date.fromisoformat(str(day)[:10]))
        for old, new, day in ledger.instrument_links or ledger.memo.get("_instrument_links") or ()
    ]
    out: list[_Replaced] = []
    for iid, actions in ledger.corporate_actions.items():
        for ca in actions:
            if ca.ratio_num <= ZERO or ca.ratio_den <= ZERO:
                continue
            if ca.action_kind == "MERGER" and ca.new_instrument_id is not None:
                target = int(ca.new_instrument_id)
                if target != iid:
                    out.append(_Replaced(ca, group(iid), group(target), iid, target))
            elif ca.action_kind == "SPLIT":
                near = [
                    (abs((day - ca.ex_date).days), old)
                    for old, _new, day in links
                    if old in group(iid) and abs((day - ca.ex_date).days) <= _LINK_DAYS
                ]
                if not near:
                    continue
                old_ids = {min(near)[1]}
                while more := {old for old, new, _day in links if new in old_ids} - old_ids:
                    old_ids |= more
                out.append(_Replaced(ca, frozenset(old_ids), group(iid) - old_ids, iid, iid))
    return sorted(out, key=lambda r: (r.action.ex_date, r.action.id))


def settle_replaced_share_rows(
    ledger: Ledger, held_before: HeldBefore
) -> None:
    """Put every row of a replaced share where the replay needs it, in `ledger.events`."""
    printed = list(ledger.events)
    mismatches: list[Mismatch] = []
    for replaced in _replaced_shares(ledger):
        _settle_one(ledger, replaced, held_before, mismatches)
    now = {ev.id: ev for ev in ledger.events}
    ledger.moved_rows = {ev.id: ev for ev in printed if now.get(ev.id) is not ev}
    ledger.statement_action_records = tuple(mismatches)


def _settle_one(
    ledger: Ledger,
    replaced: _Replaced,
    held_before: HeldBefore,
    mismatches: list[Mismatch],
) -> None:
    action = replaced.action
    first_day = action.ex_date
    live: list[tuple[LedgerEvent, Account]] = []
    for ev in ledger.events:
        acc = ledger.accounts.get(ev.account_id)
        if (
            acc is not None
            and acc.status != "superseded"
            and acc.superseded_by is None
            and _stored(ev) in replaced.old_ids | replaced.new_ids
        ):
            live.append((ev, acc))
    late = [
        (ev, acc)
        for ev, acc in live
        if _stored(ev) in replaced.old_ids
        and ev.printed_date is None
        and ev.trade_date >= first_day
        and ev.event_type in ("TRANSFER_OUT", "TRANSFER_IN", "OPENING_LOT")
    ]
    new_moves = [
        (ev, acc)
        for ev, acc in live
        if _stored(ev) in replaced.new_ids
        and ev.trade_date >= first_day
        and ev.event_type in ("TRANSFER_OUT", "TRANSFER_IN", "BUY")
    ]
    if not late and not new_moves:
        return
    day_before = first_day - timedelta(days=1)
    changed: dict[int, LedgerEvent | None] = {
        ev.id: replace(ev, trade_date=day_before, printed_date=ev.trade_date) for ev, _acc in late
    }
    records = _action_records(ledger, replaced, late, new_moves, changed, held_before, mismatches)
    changed.update(dict.fromkeys(records))
    late = [(ev, acc) for ev, acc in late if ev.id not in records]
    new_moves = [(ev, acc) for ev, acc in new_moves if ev.id not in records]
    old_moves = [
        (ev, acc)
        for ev, acc in live
        if _stored(ev) in replaced.old_ids
        and ev.id not in records
        and (ev.printed_date or ev.trade_date)
        >= first_day - timedelta(days=OWN_TRANSFER_MATCH_DAYS)
    ]
    # One transfer whose two rows name different shares: the new share's row is about old ones too.
    for out_side in (True, False):
        for new_row, old_row in _transfers_across(replaced, old_moves, new_moves, out_side):
            changed[new_row.id] = replace(
                new_row,
                instrument_id=replaced.old_id,
                stored_instrument_id=_stored(old_row),
                quantity=old_row.quantity.copy_abs().copy_sign(new_row.quantity),
                trade_date=day_before,
                printed_date=new_row.trade_date,
            )
    if changed:
        ledger.events = [
            row for ev in ledger.events if (row := changed.get(ev.id, ev)) is not None
        ]


def _own_transfer(
    out: tuple[LedgerEvent, Account], into: tuple[LedgerEvent, Account]
) -> bool:
    """Whether two rows can be one transfer between a person's accounts, apart from their units."""
    (lev, lacc), (rev, racc) = out, into
    return bool(
        lacc.owner_pan
        and lacc.owner_pan == racc.owner_pan
        and lev.account_id != rev.account_id
        and 0 <= (rev.trade_date - lev.trade_date).days <= OWN_TRANSFER_MATCH_DAYS
        and counterparty_ok(lev, lacc, rev, racc)
    )


def _partners(
    rows: list[tuple[LedgerEvent, Account]],
) -> set[int]:
    """Rows with a row of the same share and units on the other side of an own transfer."""
    outs = [row for row in rows if row[0].event_type == "TRANSFER_OUT"]
    ins = [row for row in rows if row[0].event_type in ("TRANSFER_IN", "BUY")]
    return {
        ev.id
        for out in outs
        for into in ins
        if abs(out[0].quantity) == abs(into[0].quantity) and _own_transfer(out, into)
        for ev in (out[0], into[0])
    }


def _transfers_across(
    replaced: _Replaced,
    old_moves: list[tuple[LedgerEvent, Account]],
    new_moves: list[tuple[LedgerEvent, Account]],
    old_goes_out: bool,
) -> list[tuple[LedgerEvent, LedgerEvent]]:
    """(new share's row, old share's row) of transfers with one row in each share."""
    alone_old = _partners(old_moves)
    alone_new = _partners(new_moves)

    def rows(moves: list[tuple[LedgerEvent, Account]], paired: set[int], kind: str):
        return [
            (ev, acc)
            for ev, acc in moves
            if ev.event_type == kind and ev.id not in paired and not move_row_blocked(ev)
        ]

    old_rows = rows(old_moves, alone_old, "TRANSFER_OUT" if old_goes_out else "TRANSFER_IN")
    new_rows = rows(new_moves, alone_new, "TRANSFER_IN" if old_goes_out else "TRANSFER_OUT")
    if not old_rows or not new_rows:
        return []

    def accepts(lev: LedgerEvent, lacc: Account, rev: LedgerEvent, racc: Account) -> bool:
        old, new = (lev, rev) if old_goes_out else (rev, lev)
        with localcontext() as ctx:
            ctx.prec = 60
            exact = abs(old.quantity) * replaced.action.ratio_num
            fits = exact == abs(new.quantity) * replaced.action.ratio_den
        return (
            fits or abs(new.quantity) == whole_units(abs(old.quantity), replaced.action) > ZERO
        ) and _own_transfer((lev, lacc), (rev, racc))

    outs, ins = (old_rows, new_rows) if old_goes_out else (new_rows, old_rows)
    by_id = {ev.id: ev for ev, _acc in (*outs, *ins)}
    pairs = [(by_id[o], by_id[i]) for o, i in mutual_unique(outs, ins, accepts).items()]
    return [(new, old) for old, new in pairs] if old_goes_out else pairs


def _is_depository(ev: LedgerEvent) -> bool:
    return bool(isinstance(ev.detail, dict) and ev.detail.get(DEPOSITORY_TXN_KEY))


def _says_action(ev: LedgerEvent) -> bool:
    words = row_words(ev)
    return bool(words and (ACTION_WORDS_RE.search(words) or _REPLACED_WORDS_RE.search(words)))


def _action_records(
    ledger: Ledger,
    replaced: _Replaced,
    late: list[tuple[LedgerEvent, Account]],
    new_moves: list[tuple[LedgerEvent, Account]],
    changed: dict[int, LedgerEvent | None],
    held_before: HeldBefore,
    mismatches: list[Mismatch],
) -> set[int]:
    """The rows with which a depository recorded the action itself.

    A debit that says so always is one. A debit without words is one when its units are what the
    account, or with its other such debits the person, held, or when the account got exactly the
    new shares for it; a plain transfer, gift or sale never is.
    """
    action = replaced.action
    old_pairs = _partners([row for row in late if row[0].event_type != "OPENING_LOT"])
    said: list[tuple[LedgerEvent, Account]] = []
    silent: list[tuple[LedgerEvent, Account]] = []
    for ev, acc in late:
        if ev.event_type != "TRANSFER_OUT" or not _is_depository(ev) or not ev.quantity:
            continue
        if _says_action(ev):
            said.append((ev, acc))
        elif not (
            ev.id in old_pairs
            or is_market_sale(ev.event_type, ev.detail)
            or classify_narration(ev.detail) == KIND_MARKET
            or _OTHER_WORDS_RE.search(row_words(ev))
        ):
            silent.append((ev, acc))
    if not said and not silent:
        return set()
    new_pairs = _partners(new_moves)
    credits: dict[int, list[LedgerEvent]] = defaultdict(list)
    for ev, _acc in new_moves:
        if (
            ev.event_type != "TRANSFER_OUT"
            and _is_depository(ev)
            and ev.quantity
            and (ev.id not in new_pairs or _says_action(ev))
        ):
            credits[ev.account_id].append(ev)
    debits = [ev.id for ev, _acc in (*said, *silent)]
    before = replace(
        ledger,
        events=[
            row
            for ev in ledger.events
            if ev.id not in debits and (row := changed.get(ev.id, ev)) is not None
        ],
        memo=dict(ledger.memo),
    )
    held, brokers = held_before(before, replaced.old_id, action.ex_date - timedelta(days=1))

    def person(acc: Account) -> object:
        return acc.owner_pan or acc.id

    held_by: dict[object, Decimal] = defaultdict(Decimal)
    broker_held: dict[object, Decimal] = defaultdict(Decimal)
    for aid, units in held.items():
        acc = ledger.accounts[aid]
        held_by[person(acc)] += units
        if aid in brokers:
            broker_held[person(acc)] += units
    debited: dict[object, Decimal] = defaultdict(Decimal)
    for ev, acc in (*said, *silent):
        debited[person(acc)] += abs(ev.quantity)

    def in_time(debit: LedgerEvent, credit: LedgerEvent, days: int) -> bool:
        return (
            credit.trade_date >= debit.trade_date
            and (credit.trade_date - action.ex_date).days <= days
        )

    def exact(debit: LedgerEvent, credit: LedgerEvent) -> bool:
        from chavanni.core.ledger.engine import uses_whole_units

        target_inst = ledger.instruments.get(replaced.new_id)
        is_whole = uses_whole_units(target_inst) if target_inst is not None else True
        return abs(credit.quantity) == whole_units(
            abs(debit.quantity), action, whole=is_whole
        ) and in_time(
            debit, credit, EXACT_CREDIT_DAYS
        )

    records = list(said)
    for ev, acc in silent:
        mine = credits[ev.account_id]
        units = abs(ev.quantity)
        own = held.get(ev.account_id, ZERO)
        with_brokers = own + broker_held[person(acc)]
        all_held = units in (own, with_brokers) or debited[person(acc)] == held_by[person(acc)]
        if any(exact(ev, cr) for cr in mine) and units <= with_brokers:
            records.append((ev, acc))
        elif all_held and any(in_time(ev, cr, OTHER_CREDIT_DAYS) for cr in mine):
            records.append((ev, acc))
    out = {ev.id for ev, _acc in records}
    recorded: dict[object, Decimal] = defaultdict(Decimal)
    for ev, acc in records:
        recorded[person(acc)] += abs(ev.quantity)
    # The credits are the action's too when the records hold what it took; otherwise the replay
    # compares them with what the action gives and keeps the rest.
    covered = [(ev, acc) for ev, acc in records if recorded[person(acc)] <= held_by[person(acc)]]
    covered.sort(key=lambda row: (row[0].trade_date, row[0].id))
    paired: set[int] = set()
    for fits in (True, False):
        for ev, _acc in covered:
            if ev.id in paired:
                continue
            credit = min(
                (
                    cr
                    for cr in credits[ev.account_id]
                    if cr.id not in out
                    and (exact(ev, cr) if fits else in_time(ev, cr, OTHER_CREDIT_DAYS))
                ),
                key=lambda cr: (cr.trade_date, cr.id),
                default=None,
            )
            if credit is None:
                continue
            paired.add(ev.id)
            out.add(credit.id)
            if not fits:
                from chavanni.core.ledger.engine import uses_whole_units

                target_inst = ledger.instruments.get(replaced.new_id)
                is_whole = uses_whole_units(target_inst) if target_inst is not None else True
                mismatches.append(
                    (
                        ev.account_id,
                        replaced.new_id,
                        action.action_kind.lower(),
                        abs(credit.quantity),
                        whole_units(abs(ev.quantity), action, whole=is_whole),
                    )
                )
    return out
