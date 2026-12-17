"""Depository statements settle broker trades; they are not more units (issue #14).

A CDSL credit says that shares bought through a broker arrived in the demat account. The broker's
tradebook already lists those trades, so counting both doubles the units. This module decides, for one
PAN and one instrument, which depository rows are the delivery of which broker trades.

The rule (deterministic, one to one, documented in docs/architecture.md):

1. Broker trades are netted per trade date: buys minus sells. A positive net is a day on which the
   depository delivered shares in (a credit); a negative net is a day on which it took shares out (a
   debit). The depository only reports the net, so fills of 4 + 6 settle as one credit of 10.
2. A depository row can settle a trade day of the same direction when the day is on or up to
   `SETTLEMENT_WINDOW_DAYS` (5) calendar days before the row's date. That covers T+1 and T+2 settlement
   over weekends and holidays. A row never settles a trade that happened after it.
3. Rows are taken in date order (credits before debits on the same date, then in file order). Each row
   takes quantity from the matching trade day nearest before it first, then from earlier days, until
   the row is used up or no capacity is left. A trade day's quantity can be used once.
4. A row whose narration says off-market, gift, IPO, bonus, corporate action and so on is never matched:
   those units did not come from a broker trade. It is asked about instead.
5. Whatever a row could not settle is its remainder. The importer asks the user what to do with it.

The same rule runs on a depository file being imported, on a broker file being imported over stored
depository rows, and on a stored ledger (to report databases that were doubled before this existed).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from chavanni.core.ledger.models import Ledger, LedgerEvent

ZERO = Decimal("0")

# How many calendar days before a depository row's date a broker trade may have happened.
SETTLEMENT_WINDOW_DAYS = 5

DEPOSITORY_ACCOUNT_KINDS = ("demat", "broker")

# Keys in `ledger_events.detail`.
DEPOSITORY_TXN_KEY = "cdsl_depository_txn"
SETTLES_KEY = "settles"
CONFIRMED_TRANSFER_KEY = "confirmed_transfer"
USER_ADDED_KEY = "user_added"
SETTLED_QUANTITY_KEY = "settled_quantity"

KIND_MARKET = "market"
KIND_OFF_MARKET = "off_market"
KIND_UNKNOWN = "unknown"

_OFF_MARKET_RE = re.compile(
    r"off[\s\-]*market|inter[\s\-]*depository|\bgift|\bipo\b|\ballot|\bbonus\b|corporate\s+action"
    r"|\brights?\b|transmission|\bpledge|\bremat|\bsplit\b|\bmerger|\bdemerger|\bamalgamation"
    r"|\bbuy[\s\-]*back|\bdelivery[\s\-]*out",
    re.IGNORECASE,
)
_MARKET_RE = re.compile(
    r"\bmarket\s+(purchase|sale|buy|sell|trade)\b|\bpay[\s\-]*(in|out)\b|\bclearing\b|\bexchange\s+(trade|settlement)\b",
    re.IGNORECASE,
)
_SALE_RE = re.compile(r"\b(sale|sell|pay[\s\-]*(?:in|out))\b", re.IGNORECASE)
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
    if _OFF_MARKET_RE.search(text):
        return KIND_OFF_MARKET
    if _MARKET_RE.search(text):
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
    return bool(_SALE_RE.search(narration_of(detail)))


# --------------------------------------------------------------------------------------
# The matcher
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DepositoryRow:
    """One depository credit (`side` "in") or debit ("out") to settle."""

    key: Hashable
    trade_date: date
    quantity: Decimal  # positive
    side: str  # "in" | "out"
    kind: str = KIND_UNKNOWN
    order: int = 0


@dataclass(frozen=True, slots=True)
class BrokerTrade:
    """One broker fill. `ref` identifies it to the caller (a ledger event id)."""

    ref: Hashable
    trade_date: date
    quantity: Decimal  # positive
    side: str  # "buy" | "sell"


@dataclass(frozen=True, slots=True)
class Allocation:
    """Part of a depository row settled by the net of one trade day."""

    trade_date: date
    side: str  # "buy" | "sell": the direction of the trade day
    quantity: Decimal
    refs: tuple[Hashable, ...]  # every trade of that day, for liveness checks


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
    consumed: Mapping[tuple[str, date], Decimal] | None = None,
    *,
    window_days: int = SETTLEMENT_WINDOW_DAYS,
) -> list[RowMatch]:
    """Settle depository rows against broker trades (one PAN, one instrument). See the module doc.

    `consumed` is the quantity of each (side, trade date) that earlier, stored settlements already
    used. Returns one `RowMatch` per row, in processing order.
    """
    by_day: dict[date, list[BrokerTrade]] = defaultdict(list)
    for t in trades:
        if t.quantity > ZERO:
            by_day[t.trade_date].append(t)

    capacity: dict[tuple[str, date], Decimal] = {}
    day_refs: dict[tuple[str, date], tuple[Hashable, ...]] = {}
    for day, day_trades in by_day.items():
        net = sum((t.quantity if t.side == "buy" else -t.quantity for t in day_trades), ZERO)
        if net == ZERO:
            continue
        side = "buy" if net > ZERO else "sell"
        free = abs(net) - (consumed or {}).get((side, day), ZERO)
        if free > ZERO:
            capacity[(side, day)] = free
            day_refs[(side, day)] = tuple(t.ref for t in day_trades)

    ordered = sorted(rows, key=lambda r: (r.trade_date, 0 if r.side == "in" else 1, r.order))
    out: list[RowMatch] = []
    for row in ordered:
        allocations: list[Allocation] = []
        if row.kind != KIND_OFF_MARKET and row.quantity > ZERO:
            side = _side_for(row)
            need = row.quantity
            # Nearest trade day on or before the row first.
            days = sorted(
                (d for (s, d) in capacity if s == side and 0 <= (row.trade_date - d).days <= window_days),
                reverse=True,
            )
            for day in days:
                if need <= ZERO:
                    break
                free = capacity[(side, day)]
                if free <= ZERO:
                    continue
                take = min(free, need)
                capacity[(side, day)] = free - take
                need -= take
                allocations.append(Allocation(day, side, take, day_refs[(side, day)]))
        out.append(RowMatch(row, tuple(allocations)))
    return out


# --------------------------------------------------------------------------------------
# Stored settlements: rows kept in the ledger but counted as nothing while their trades exist
# --------------------------------------------------------------------------------------


def settles_of(detail: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The settled trade days recorded on a stored depository row (empty for an ordinary row)."""
    raw = detail.get(SETTLES_KEY)
    if not isinstance(raw, list):
        return []
    return [e for e in raw if isinstance(e, dict) and e.get("event_ids")]


def settles_entry(allocation: Allocation) -> dict[str, Any]:
    return {
        "trade_date": allocation.trade_date.isoformat(),
        "side": allocation.side,
        "quantity": str(allocation.quantity),
        "event_ids": [int(r) for r in allocation.refs],  # type: ignore[call-overload]
    }


_LINEAGE_KEYS = ("edited_from_event_id", "replaces_event_id", "restored_from", "restored_root")


def lineage_roots(
    events: Iterable[tuple[int, Mapping[str, Any]]],
) -> dict[int, int]:
    """Connected lineage components over every event, reversed rows included.

    A user edit appends a reversal and a new row (`edited_from_event_id`); a conflict resolution with
    `replace_existing` appends a new row (`replaces_event_id`); undoing an import appends a copy of a
    replaced row (`restored_from`, and the original position as `restored_root`). All links are
    followed transitively in both directions, so an intermediate reversed row never hides an
    ancestor.
    """
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for ev_id, detail in events:
        find(ev_id)
        for key in _LINEAGE_KEYS:
            p = detail.get(key)
            if isinstance(p, int):
                union(ev_id, p)
    return {node: find(node) for node in parent}


def lineage_ids(
    events: Iterable[tuple[int, Mapping[str, Any]]],
    live_ids: Iterable[int] | None = None,
) -> set[int]:
    """Every event id in a lineage component that still has a live event.

    Pass every event (including reversed rows) so chains A <- B <- C survive a reversed middle row.
    `live_ids` defaults to all supplied ids; callers that include reversed rows pass the live set.
    """
    roots = lineage_roots(events)
    if live_ids is None:
        live = [ev_id for ev_id, _ in events]
    else:
        live = list(live_ids)
    live_roots = {roots.get(i, i) for i in live}
    return {ev_id for ev_id, root in roots.items() if root in live_roots}


def is_dormant(detail: Mapping[str, Any], live_lineage: set[int]) -> bool:
    """A stored settlement whose broker trades are all still live counts for no units."""
    entries = settles_of(detail)
    if not entries:
        return False
    return all(int(i) in live_lineage for e in entries for i in e["event_ids"])


def _scale_amount(amount: Decimal, part: Decimal, whole: Decimal) -> Decimal:
    if whole <= ZERO or part == whole:
        return amount
    return (amount * part / whole).quantize(Decimal("0.01"))


def _live_settled_entries(
    detail: Mapping[str, Any],
    roots: Mapping[int, int],
    remaining_by_root: dict[int, Decimal],
    row_date: date,
) -> tuple[list[dict[str, Any]], Decimal]:
    """Settlement entries still backed by live broker trades, and their total quantity.

    A settlement can point at several fills of one netted trade day. If one fill is deleted or
    edited, the rest of that day's net still settles the same side up to the remaining capacity.
    `remaining_by_root` is shared across all stored rows in the partition pass and is reduced as
    capacity is claimed, so two dormant rows pointing at the same live trade(s) cannot both claim
    the same units. Entries are taken nearest-first to the row's own date, like matching.
    """
    entries = settles_of(detail)

    def _entry_order(item: tuple[int, dict[str, Any]]) -> tuple[int, int]:
        idx, entry = item
        try:
            entry_date = date.fromisoformat(str(entry["trade_date"]))
        except ValueError:
            entry_date = date.min
        return (abs((row_date - entry_date).days), idx)

    adjusted: list[dict[str, Any]] = []
    total = ZERO
    for _idx, entry in sorted(enumerate(entries), key=_entry_order):
        side = str(entry["side"])
        if side not in ("buy", "sell"):
            continue
        qty = Decimal(str(entry["quantity"]))
        ref_roots = {roots.get(int(i), int(i)) for i in entry["event_ids"]}
        net = sum((remaining_by_root.get(root, ZERO) for root in ref_roots), ZERO)
        supported = (
            abs(net)
            if (side == "buy" and net > ZERO) or (side == "sell" and net < ZERO)
            else ZERO
        )
        to_take = min(qty, supported)
        if to_take <= ZERO:
            continue
        left = to_take
        for root in sorted(ref_roots):
            if left <= ZERO:
                break
            available = remaining_by_root.get(root, ZERO)
            if side == "buy":
                if available <= ZERO:
                    continue
                used = min(available, left)
                remaining_by_root[root] = available - used
            else:
                if available >= ZERO:
                    continue
                used = min(-available, left)
                remaining_by_root[root] = available + used
            left -= used
        actual = to_take - left
        if actual > ZERO:
            adjusted.append({**entry, "quantity": str(actual)})
            total += actual
    return adjusted, total


def partition_dormant(
    all_events: Sequence[LedgerEvent],
    live_ids: set[int],
    *,
    lineage: Iterable[tuple[int, Mapping[str, Any]]] | None = None,
) -> tuple[list[LedgerEvent], list[LedgerEvent]]:
    """Split live events into effective rows and dormant settlement rows.

    `lineage` may carry `(id, detail)` pairs for every event, including reversed rows, when
    `all_events` itself holds only live events so multi-hop lineage is visible without building full
    objects for reversed rows. A stored settlement whose live trade capacity is only partial keeps
    the settled part dormant and leaves the rest as an active remainder row (with its original
    detail minus `settles`). `dormant` rows carry only the live settlement capacity in
    `detail.settles`, which is what `consumed_capacity()` reads.
    """
    roots = lineage_roots(
        lineage if lineage is not None else ((ev.id, ev.detail) for ev in all_events)
    )
    live_events = [ev for ev in all_events if ev.id in live_ids]
    remaining_by_root: dict[int, Decimal] = defaultdict(Decimal)
    for ev in live_events:
        if ev.event_type in ("BUY", "SELL") and not ev.detail.get(DEPOSITORY_TXN_KEY):
            root = roots.get(ev.id, ev.id)
            qty = abs(ev.quantity)
            remaining_by_root[root] += qty if ev.event_type == "BUY" else -qty

    candidates = [ev for ev in live_events if settles_of(ev.detail)]
    candidates.sort(
        key=lambda ev: (ev.trade_date, 0 if ev.event_type == "TRANSFER_IN" else 1, ev.id)
    )
    allocations: dict[int, tuple[list[dict[str, Any]], Decimal]] = {}
    for ev in candidates:
        allocations[ev.id] = _live_settled_entries(
            ev.detail, roots, remaining_by_root, ev.trade_date
        )

    effective: list[LedgerEvent] = []
    dormant: list[LedgerEvent] = []
    for ev in live_events:
        entries = settles_of(ev.detail)
        if not entries:
            effective.append(ev)
            continue
        adjusted_entries, settled = allocations[ev.id]
        qty = abs(ev.quantity)
        settled = min(qty, settled)
        if settled <= ZERO:
            effective.append(ev)
            continue
        dormant_detail = {
            **ev.detail,
            SETTLES_KEY: adjusted_entries,
            SETTLED_QUANTITY_KEY: str(settled),
        }
        dormant.append(
            replace(
                ev,
                quantity=settled,
                amount=_scale_amount(ev.amount, settled, qty),
                detail=dormant_detail,
            )
        )
        if settled < qty:
            remainder = qty - settled
            active_detail = {k: v for k, v in ev.detail.items() if k != SETTLES_KEY}
            active_detail[SETTLED_QUANTITY_KEY] = str(settled)
            effective.append(
                replace(
                    ev,
                    quantity=remainder,
                    amount=_scale_amount(ev.amount, remainder, qty),
                    detail=active_detail,
                )
            )
    return effective, dormant


def consumed_capacity(dormant: Iterable[LedgerEvent]) -> dict[tuple[str, date], Decimal]:
    """Trade-day quantity already used by live stored settlements."""
    used: dict[tuple[str, date], Decimal] = defaultdict(Decimal)
    for ev in dormant:
        for e in settles_of(ev.detail):
            used[(str(e["side"]), date.fromisoformat(str(e["trade_date"])))] += Decimal(str(e["quantity"]))
    return dict(used)


# --------------------------------------------------------------------------------------
# Ledger-level helpers
# --------------------------------------------------------------------------------------


def is_depository_row(ev: LedgerEvent) -> bool:
    return ev.event_type in ("TRANSFER_IN", "TRANSFER_OUT") and bool(ev.detail.get(DEPOSITORY_TXN_KEY))


def is_hand_made(detail: Mapping[str, Any], source_kind: str) -> bool:
    """A depository row the user manually edited: never taken over automatically.

    An `add` answer to an unmatched question is not hand-made: those units count only until a
    later broker tradebook explains them and then settle through an append-only reversal.
    """
    return source_kind == "manual_edit" or "edited_from_event_id" in detail


def depository_row_of(ev: LedgerEvent, order: int = 0) -> DepositoryRow:
    return DepositoryRow(
        key=ev.id,
        trade_date=ev.trade_date,
        quantity=abs(ev.quantity),
        side="in" if ev.event_type == "TRANSFER_IN" else "out",
        kind=classify_narration(ev.detail),
        order=order or ev.id,
    )


def broker_trades_of(events: Iterable[LedgerEvent]) -> list[BrokerTrade]:
    return [
        BrokerTrade(ev.id, ev.trade_date, abs(ev.quantity), "buy" if ev.event_type == "BUY" else "sell")
        for ev in events
        if ev.event_type in ("BUY", "SELL") and not ev.detail.get(DEPOSITORY_TXN_KEY)
    ]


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
    """Report depository rows in the ledger that the broker's own trades already explain.

    Report only: nothing is changed. Rows the user added or edited on purpose are included, since a
    hand-entered cost for shares bought through the broker is still the same shares.
    """
    by_key: dict[tuple[str, int], tuple[list[LedgerEvent], list[LedgerEvent]]] = defaultdict(lambda: ([], []))
    for ev in ledger.events:
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or not acc.owner_pan or acc.kind not in DEPOSITORY_ACCOUNT_KINDS:
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if is_depository_row(ev):
            by_key[(acc.owner_pan, ev.instrument_id)][0].append(ev)
        elif ev.event_type in ("BUY", "SELL"):
            by_key[(acc.owner_pan, ev.instrument_id)][1].append(ev)

    dormant_by_key: dict[tuple[str, int], list[LedgerEvent]] = defaultdict(list)
    for ev in getattr(ledger, "dormant_events", []):
        acc = ledger.accounts.get(ev.account_id)
        if acc is not None and acc.owner_pan:
            dormant_by_key[(acc.owner_pan, ev.instrument_id)].append(ev)

    found: list[PossibleDoubleCount] = []
    for (pan, inst_id), (dep_events, broker_events) in by_key.items():
        if not dep_events or not broker_events:
            continue
        rows = [depository_row_of(ev, i) for i, ev in enumerate(sorted(dep_events, key=lambda e: (e.trade_date, e.id)), 1)]
        matches = match_settlements(
            rows, broker_trades_of(broker_events), consumed_capacity(dormant_by_key.get((pan, inst_id), ()))
        )
        hit = [m for m in matches if m.settled > ZERO]
        if not hit:
            continue
        dep_by_id = {ev.id: ev for ev in dep_events}
        broker_by_id = {ev.id: ev for ev in broker_events}
        inst = ledger.instruments[inst_id]
        broker_ids = sorted({int(r) for m in hit for a in m.allocations for r in a.refs})  # type: ignore[call-overload]
        dep_ids = sorted(int(m.row.key) for m in hit)  # type: ignore[call-overload]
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


def sequence(events: Sequence[LedgerEvent]) -> list[LedgerEvent]:
    """Stable order for matching: by date, then id."""
    return sorted(events, key=lambda e: (e.trade_date, e.id))
