"""Depository statements settle broker trades; they are not more units (issue #14).

A CDSL credit says that shares bought through a broker arrived in the demat account. The broker's
tradebook already lists those trades, so counting both doubles the units. This module decides, for
one PAN and one instrument, which depository rows are the delivery of which broker trades.

The rule (deterministic, one to one, documented in docs/architecture.md):

1. Broker trades are netted per trade date: buys minus sells. A positive net is a day on which the
   depository delivered shares in (a credit); a negative net is a day on which it took shares out (a
   debit). The depository only reports the net, so fills of 4 + 6 settle as one credit of 10.
2. A depository row can settle a trade day of the same direction when the day is on or up to
   `SETTLEMENT_WINDOW_DAYS` (5) calendar days before the row's date. That covers T+1 and T+2 settlement
   over weekends and holidays. A row never settles a trade that happened after it.
3. Rows are taken in date order (credits before debits on the same date, then a stable source key).
   Each row takes quantity from the nearest matching trade day first, then earlier days in the
   window. A trade day's quantity can be used once.
4. A row whose narration says off-market, gift, IPO, bonus, corporate action and so on is never matched:
   those units did not come from a broker trade. It is asked about instead.
5. Whatever a row could not settle is its remainder. The importer asks the user what to do with it.

Settlement is derived from the live source rows every time the ledger is read (`apply_settlement`), so
stored rows are never reversed or split when a later file arrives. Preview uses the same matcher over
the ledger plus the file's rows.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from chavanni.core.ledger.models import ZERO, Account, Ledger, LedgerEvent
from chavanni.core.ledger.quality import ACQUIRED_ON_KEY, COST_KNOWN_KEY

# How many calendar days before a depository row's date a broker trade may have happened.
SETTLEMENT_WINDOW_DAYS = 5

DEPOSITORY_ACCOUNT_KINDS = ("demat", "broker")
# Read-time debit routing pools only these instruments across a PAN's demat and broker accounts.
POOLED_INSTRUMENT_KINDS = frozenset({"equity", "etf", "sgb", "mutual_fund"})

# Keys in `ledger_events.detail`.
DEPOSITORY_TXN_KEY = "cdsl_depository_txn"
USER_ADDED_KEY = "user_added"

KIND_MARKET = "market"
KIND_OFF_MARKET = "off_market"
KIND_UNKNOWN = "unknown"

_OFF_MARKET_RE = re.compile(
    r"off\s*market|inter\s*depository|\bgift|\bipo\b|\ballot|\bbonus\b|corporate\s+action"
    r"|\brights?\b|transmission|\bpledge|\bremat|\bsplit\b|\bmerger|\bdemerger|\bamalgamation"
    r"|\bbuy\s*back|\bdelivery\s*out",
    re.IGNORECASE,
)
_MARKET_RE = re.compile(
    r"\bmarket\s+(purchase|sale|buy|sell|trade)\b|\bpay[\s\-]*(in|out)\b|\bclearing\b|\bexchange\s+(trade|settlement)\b",
    re.IGNORECASE,
)
_SALE_RE = re.compile(r"\b(sale|sell|pay[\s\-]*(?:in|out))\b", re.IGNORECASE)
# `-`, `_` and whitespace are equal separators in depository narrations.
_SEPARATOR_RE = re.compile(r"[\s_-]+")


def _normalize_narration(text: str) -> str:
    return _SEPARATOR_RE.sub(" ", text).strip()
# The parser's own placeholder when a row has no narration: not text from the statement.
_PLACEHOLDER_RE = re.compile(r"^CDSL\s+(CR|DR|C|D|IN|OUT|CREDIT|DEBIT)\b", re.IGNORECASE)


def narration_of(detail: Mapping[str, Any]) -> str:
    """The statement's own words for the row, or '' when it had none."""
    text = str(detail.get("narration") or detail.get("description") or "").strip()
    return "" if _PLACEHOLDER_RE.match(text) else text


def classify_narration(detail: Mapping[str, Any]) -> str:
    """`off_market`, `market` or `unknown` from the statement's narration."""
    text = narration_of(detail)
    if not text:
        return KIND_UNKNOWN
    norm = _normalize_narration(text)
    if _OFF_MARKET_RE.search(norm):
        return KIND_OFF_MARKET
    if _MARKET_RE.search(norm):
        return KIND_MARKET
    return KIND_UNKNOWN


def is_market_sale(event_type: str, detail: Mapping[str, Any]) -> bool:
    """A depository debit whose narration says it was a sale on the exchange.

    The statement gives no price for it, so it is not a transfer between own accounts: the sale is
    taxable and its proceeds are unknown (see core/tax/gains.py).
    """
    if event_type != "TRANSFER_OUT" or not detail.get(DEPOSITORY_TXN_KEY):
        return False
    if classify_narration(detail) != KIND_MARKET:
        return False
    return bool(_SALE_RE.search(_normalize_narration(narration_of(detail))))


# --------------------------------------------------------------------------------------
# The matcher
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DepositoryRow:
    """One depository credit (`side` "in") or debit ("out") to settle."""

    key: int
    trade_date: date
    quantity: Decimal  # positive
    side: str  # "in" | "out"
    kind: str = KIND_UNKNOWN
    order: int = 0


@dataclass(frozen=True, slots=True)
class BrokerTrade:
    """One broker fill. `ref` identifies it to the caller (a ledger event id)."""

    ref: int
    trade_date: date
    quantity: Decimal  # positive
    side: str  # "buy" | "sell"


@dataclass(frozen=True, slots=True)
class Allocation:
    """Part of a depository row settled by the net of one trade day."""

    trade_date: date
    side: str  # "buy" | "sell": the direction of the trade day
    quantity: Decimal
    refs: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class RowMatch:
    row: DepositoryRow
    allocations: tuple[Allocation, ...]

    @property
    def settled(self) -> Decimal:
        return sum((a.quantity for a in self.allocations), ZERO)

    @property
    def remainder(self) -> Decimal:
        return self.row.quantity - self.settled


def _side_for(row: DepositoryRow) -> str:
    return "buy" if row.side == "in" else "sell"


def match_settlements(
    rows: Iterable[DepositoryRow],
    trades: Iterable[BrokerTrade],
    *,
    window_days: int = SETTLEMENT_WINDOW_DAYS,
) -> list[RowMatch]:
    """Settle depository rows against broker trades (one PAN, one instrument). See the module doc."""
    by_day: dict[date, list[BrokerTrade]] = defaultdict(list)
    for t in trades:
        if t.quantity > ZERO:
            by_day[t.trade_date].append(t)

    capacity: dict[tuple[str, int], Decimal] = {}
    trade_days: dict[int, tuple[date, tuple[int, ...]]] = {}
    for day, day_trades in by_day.items():
        net = sum((t.quantity if t.side == "buy" else -t.quantity for t in day_trades), ZERO)
        if net == ZERO:
            continue
        side = "buy" if net > ZERO else "sell"
        ordinal = day.toordinal()
        capacity[(side, ordinal)] = abs(net)
        trade_days[ordinal] = day, tuple(t.ref for t in day_trades)

    ordered = sorted(rows, key=lambda r: (r.trade_date, 0 if r.side == "in" else 1, r.order))
    out: list[RowMatch] = []
    for row in ordered:
        allocations: list[Allocation] = []
        if row.kind != KIND_OFF_MARKET and row.quantity > ZERO:
            side = _side_for(row)
            need = row.quantity
            # Nearest trade day on or before the row first.
            nearest = row.trade_date.toordinal()
            for ordinal in range(nearest, nearest - window_days - 1, -1):
                if need <= ZERO:
                    break
                key = (side, ordinal)
                free = capacity.get(key, ZERO)
                if free <= ZERO:
                    continue
                take = min(free, need)
                capacity[key] = free - take
                need -= take
                day, refs = trade_days[ordinal]
                allocations.append(Allocation(day, side, take, refs))
        out.append(RowMatch(row, tuple(allocations)))
    return out


# --------------------------------------------------------------------------------------
# Read-time derivation over live source rows
# --------------------------------------------------------------------------------------


def is_depository_row(ev: LedgerEvent) -> bool:
    return ev.event_type in ("TRANSFER_IN", "TRANSFER_OUT") and bool(
        ev.detail.get(DEPOSITORY_TXN_KEY)
    )


def _eligible_account(acc: Account | None) -> bool:
    return (
        acc is not None
        and acc.status == "active"
        and acc.superseded_by is None
        and bool(acc.owner_pan)
        and acc.kind in DEPOSITORY_ACCOUNT_KINDS
    )


def account_order_key(acc: Account) -> tuple[str, str, str]:
    return acc.kind, acc.institution, acc.external_id


def source_event_order_key(ev: LedgerEvent) -> tuple[object, ...]:
    """Order economically distinct same-day events by their source attributes."""
    detail = ev.detail
    return (
        str(detail.get("settlement_id") or ""),
        str(detail.get("trade_id") or ""),
        narration_of(detail).casefold(),
        ev.event_type,
        ev.quantity,
        ev.amount,
        ev.price,
        ev.fees,
        str(detail.get("stt") or ""),
        str(detail.get("original_acq_date") or ""),
        str(detail.get("cost_known")),
        str(detail.get("acquired_known")),
        str(detail.get("post_2018_split_factor") or ""),
        ev.source_kind,
        ev.dedup_key,
        ev.occurrence_index,
    )


def depository_order_key(ev: LedgerEvent, acc: Account) -> tuple[object, ...]:
    """Deterministic order in which the matcher consumes depository rows (one group)."""
    return (
        ev.trade_date,
        0 if ev.event_type == "TRANSFER_IN" else 1,
        account_order_key(acc),
        str(ev.detail.get("settlement_id") or ""),
        narration_of(ev.detail).casefold(),
        ev.quantity,
        # Equally plausible credits can overlap. Keep the unsupported cost or date
        # visible in the remainder when the broker already supplies the matched facts.
        not bool(ev.detail.get(COST_KNOWN_KEY)),
        not bool(ev.detail.get(ACQUIRED_ON_KEY)),
        source_event_order_key(ev),
        ev.id < 0,
        abs(ev.id),
    )


def match_live_events(
    events: Sequence[LedgerEvent],
    accounts: Mapping[int, Account],
) -> dict[int, RowMatch]:
    """Match every live depository row against live broker trades, per PAN and instrument.

    Returns a match for every live depository row in a group that has at least one broker trade;
    rows in groups with no broker trades are omitted (a depository-only holding stays ordinary).
    """
    dep_by_group: dict[tuple[str, int], list[LedgerEvent]] = defaultdict(list)
    trades_by_group: dict[tuple[str, int], list[LedgerEvent]] = defaultdict(list)
    for ev in events:
        acc = accounts.get(ev.account_id)
        if not _eligible_account(acc):
            continue
        assert acc is not None and acc.owner_pan is not None
        key = (acc.owner_pan, ev.instrument_id)
        if is_depository_row(ev):
            if abs(ev.quantity) > ZERO:
                dep_by_group[key].append(ev)
        elif ev.event_type in ("BUY", "SELL") and not ev.detail.get(DEPOSITORY_TXN_KEY):
            if abs(ev.quantity) > ZERO:
                trades_by_group[key].append(ev)

    matches: dict[int, RowMatch] = {}
    for key, dep_events in dep_by_group.items():
        trade_events = trades_by_group.get(key)
        if not trade_events:
            continue
        ordered = sorted(
            dep_events,
            key=lambda ev: depository_order_key(ev, accounts[ev.account_id]),
        )
        rows = [depository_row_of(ev, idx) for idx, ev in enumerate(ordered)]
        for m in match_settlements(rows, broker_trades_of(trade_events)):
            matches[m.row.key] = m
    return matches


@dataclass(frozen=True, slots=True)
class SettlementResult:
    """Derived live events plus the settlement matches used to make them."""

    events: list[LedgerEvent]
    remainders: dict[int, LedgerEvent]


def apply_settlement(
    events: Sequence[LedgerEvent],
    accounts: Mapping[int, Account],
) -> SettlementResult:
    """Hide matched depository quantities from lot replay and make partial remainders explicit.

    A fully matched depository row is hidden (its units are the broker trade's). A partly matched
    row becomes an in-memory remainder row (never stored), carrying the source row's own cost/date
    facts (unknown for a parsed CDSL credit, or what the user entered on the source row). Everything
    else is unchanged. No rows are written.
    """
    matches = match_live_events(events, accounts)
    effective: list[LedgerEvent] = []
    remainders: dict[int, LedgerEvent] = {}
    for ev in events:
        match = matches.get(ev.id)
        if match is None:
            effective.append(ev)
            continue
        qty = abs(ev.quantity)
        settled = match.settled
        if settled <= ZERO:
            effective.append(ev)
            continue
        if settled >= qty:
            continue
        remainder = qty - settled
        detail = ev.detail
        if "stt" in detail:
            detail = {**detail, "stt": str(Decimal(str(detail["stt"])) * remainder / qty)}
        effective.append(
            replace(
                ev,
                quantity=remainder.copy_sign(ev.quantity),
                amount=ev.amount * remainder / qty,
                fees=ev.fees * remainder / qty,
                detail=detail,
            )
        )
        remainders[ev.id] = ev
    return SettlementResult(events=effective, remainders=remainders)


def depository_row_of(ev: LedgerEvent, order: int = 0) -> DepositoryRow:
    return DepositoryRow(
        key=ev.id,
        trade_date=ev.trade_date,
        quantity=abs(ev.quantity),
        side="in" if ev.event_type == "TRANSFER_IN" else "out",
        kind=classify_narration(ev.detail),
        order=order,
    )


def broker_trades_of(events: Iterable[LedgerEvent]) -> list[BrokerTrade]:
    return [
        BrokerTrade(ev.id, ev.trade_date, abs(ev.quantity), "buy" if ev.event_type == "BUY" else "sell")
        for ev in events
        if ev.event_type in ("BUY", "SELL") and not ev.detail.get(DEPOSITORY_TXN_KEY)
    ]


# --------------------------------------------------------------------------------------
# Possible double counts left in the derived ledger (report only)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PossibleDoubleCount:
    """Units that look counted twice: the broker's trades and a depository row for the same shares."""

    pan: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    units: Decimal
    depository_event_ids: tuple[int, ...]
    depository_import_ids: tuple[int, ...]
    broker_event_ids: tuple[int, ...]
    depository_accounts: tuple[str, ...] = field(default_factory=tuple)
    broker_accounts: tuple[str, ...] = field(default_factory=tuple)
    depository_noun: str = "depository credit"


def find_possible_double_counts(ledger: Ledger) -> list[PossibleDoubleCount]:
    """Report active depository rows that broker trades could explain if not already settled.

    Read-time settlement already hides fully matched rows and marks partial remainders; what is
    left here is a surplus depository row (for example an overlapping file imported with a new
    settlement id) that a broker trade in the same PAN and instrument could also explain. Report
    only: nothing is changed.
    """
    per_key: dict[tuple[str, int], tuple[list[LedgerEvent], list[LedgerEvent]]] = defaultdict(
        lambda: ([], [])
    )
    for ev in ledger.events:
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or not acc.owner_pan or acc.kind not in DEPOSITORY_ACCOUNT_KINDS:
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if is_depository_row(ev):
            if ev.id not in ledger.settlement_remainders:
                per_key[(acc.owner_pan, ev.instrument_id)][0].append(ev)
        elif ev.event_type in ("BUY", "SELL"):
            per_key[(acc.owner_pan, ev.instrument_id)][1].append(ev)

    found: list[PossibleDoubleCount] = []
    for (pan, inst_id), (dep_events, broker_events) in sorted(per_key.items()):
        if not dep_events or not broker_events:
            continue
        ordered = sorted(
            dep_events,
            key=lambda ev: (
                ev.trade_date,
                account_order_key(ledger.accounts[ev.account_id]),
                source_event_order_key(ev),
            ),
        )
        rows = [depository_row_of(ev, i) for i, ev in enumerate(ordered)]
        matches = match_settlements(rows, broker_trades_of(broker_events))
        hit = [m for m in matches if m.settled > ZERO]
        if not hit:
            continue
        dep_by_id = {ev.id: ev for ev in dep_events}
        broker_by_id = {ev.id: ev for ev in broker_events}
        inst = ledger.instruments[inst_id]
        broker_ids = sorted({ref for m in hit for a in m.allocations for ref in a.refs})
        dep_ids = sorted(m.row.key for m in hit)
        dep_types = {dep_by_id[i].event_type for i in dep_ids}
        if dep_types == {"TRANSFER_OUT"}:
            dep_noun = "depository debit"
        elif dep_types == {"TRANSFER_IN"}:
            dep_noun = "depository credit"
        else:
            dep_noun = "depository row"
        found.append(
            PossibleDoubleCount(
                pan=pan,
                instrument_id=inst_id,
                instrument_name=inst.name,
                isin=inst.isin,
                units=sum((m.settled for m in hit), ZERO),
                depository_event_ids=tuple(dep_ids),
                depository_import_ids=tuple(
                    sorted({dep_by_id[i].import_file_id for i in dep_ids if dep_by_id[i].import_file_id is not None})
                ),
                broker_event_ids=tuple(broker_ids),
                depository_accounts=tuple(
                    sorted({_label(ledger, dep_by_id[i].account_id) for i in dep_ids})
                ),
                broker_accounts=tuple(
                    sorted({_label(ledger, broker_by_id[i].account_id) for i in broker_ids if i in broker_by_id})
                ),
                depository_noun=dep_noun,
            )
        )
    found.sort(key=lambda f: (f.instrument_name, f.pan))
    return found


def _label(ledger: Ledger, account_id: int) -> str:
    acc = ledger.accounts[account_id]
    return f"{acc.institution} · {acc.external_id}"
