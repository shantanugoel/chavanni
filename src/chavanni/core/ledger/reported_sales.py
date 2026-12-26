"""Shares that E*TRADE's Benefit History says are gone but the ledger still has.

Benefit History gives each sale's date and shares without its proceeds, so the import can't record
them. It doesn't list shares sold for tax on a vest at all: they show only as shares released,
less those sold and still held. Until every such share is recorded as sold, withheld or moved, FIFO
gives later sales the wrong purchases. The Quality reminder and foreign gains both read
`missing_reported_sales`, so they start and stop together.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from chavanni.core.clock import to_ist_date
from chavanni.core.rsu import (
    RSU_SALARY_TAX_WITHHELD_KEY,
    RSU_WITHHELD_SHARES_KEY,
    employee_cost_basis,
    is_espp_detail,
    rsu_linked_vest_key,
    rsu_vest_key,
)

if TYPE_CHECKING:
    from chavanni.core.ledger.models import ClosedLotMatch, Ledger, LedgerEvent, ReplayResult

_ZERO = Decimal("0")
_TOLERANCE = Decimal("0.0001")
# A fraction of a share is paid in cash, so it can be missing without a sale.
_ONE_SHARE = Decimal("1") - _TOLERANCE
# One report may give the trade date and another the settlement date.
_NEARBY_DAYS = 7
_ESPP = "ESPP"

ETRADE_BENEFIT_HISTORY_SQL = """
    FROM import_commits ic JOIN import_files f ON f.id = ic.import_file_id
    WHERE f.status = 'committed' AND f.source_kind = 'etrade_benefit_history'
      AND ic.seq = (SELECT MAX(seq) FROM import_commits WHERE import_file_id = f.id)
"""


@dataclass(frozen=True, slots=True)
class ListedSale:
    symbol: str
    plan: str
    grant: str | None  # None for ESPP, and in files read before grants were kept
    day: date
    units: Decimal


@dataclass(frozen=True, slots=True)
class PlanBalance:
    """What one grant, or the ESPP, still holds in one file."""

    symbol: str
    plan: str
    grant: str | None
    last_received: date
    held: Decimal


@dataclass(frozen=True, slots=True)
class BenefitHistory:
    """What one committed Benefit History file says about shares leaving the plan."""

    account_id: int
    read_on: date
    instrument_ids: tuple[tuple[str, int], ...]
    sales: tuple[ListedSale, ...]
    balances: tuple[PlanBalance, ...]


@dataclass(frozen=True, slots=True)
class MissingSales:
    """One person's shares of one plan that left it without a record of how."""

    owner_pan: str | None
    symbol: str
    # The accounts with the person's RSU or ESPP shares. Only their sales count as recorded.
    account_ids: frozenset[int]
    plan_account_id: int
    instrument_ids: tuple[int, ...]
    # Listed sales not recorded, oldest first.
    listed: tuple[tuple[date, Decimal], ...]
    # Shares that left without a listed sale, and the vests they can be from.
    unlisted_units: Decimal
    unlisted_vests: tuple[date, ...]
    # False when the shares may also be from vests outside the period `between` cut out.
    unlisted_exact: bool
    # Taxed vests of files that weren't checked for such shares.
    unchecked_vests: tuple[date, ...]

    @property
    def since(self) -> date:
        listed = (day for day, _units in self.listed)
        return min((*listed, *self.unlisted_vests, *self.unchecked_vests))

    @property
    def years(self) -> tuple[int, ...]:
        """The calendar years whose Gains & Losses files are asked for."""
        listed = (day for day, _units in self.listed)
        return tuple(sorted({day.year for day in (*listed, *self.unlisted_vests)}))

    def between(self, start: date, end: date) -> MissingSales | None:
        """The part dated in this period. Unlisted shares may be from any of several vests."""

        def inside(days: Iterable[date]) -> tuple[date, ...]:
            return tuple(d for d in days if start <= d <= end)

        vests = inside(self.unlisted_vests)
        part = MissingSales(
            owner_pan=self.owner_pan,
            symbol=self.symbol,
            account_ids=self.account_ids,
            plan_account_id=self.plan_account_id,
            instrument_ids=self.instrument_ids,
            listed=tuple((d, u) for d, u in self.listed if start <= d <= end),
            unlisted_units=self.unlisted_units,
            unlisted_vests=vests,
            unlisted_exact=self.unlisted_exact and vests == self.unlisted_vests,
            unchecked_vests=inside(self.unchecked_vests),
        )
        return part if part.listed or part.unlisted_vests or part.unchecked_vests else None

    def requests(self) -> tuple[str, ...]:
        """What to import or enter, one sentence or two for each kind of gap."""
        out = []
        if self.listed:
            years = _join_years(day for day, _units in self.listed)
            sales = _some([f"{_plain(units)} on {day.isoformat()}" for day, units in self.listed])
            out.append(
                f"Import E*TRADE G&L_Expanded.xlsx for {years}, or enter the {self.symbol} sales of "
                f"{years} by hand in the account that has the RSU or ESPP shares: {sales}."
            )
        if self.unlisted_vests:
            vests = _some([day.isoformat() for day in self.unlisted_vests])
            years = _join_years(self.unlisted_vests)
            count = f"{'' if self.unlisted_exact else 'Up to '}{_plain(self.unlisted_units)}"
            out.append(
                f"{count} {self.symbol} shares left the plan without a sale in "
                f"Benefit History, probably sold for tax on a vest ({vests}). Import E*TRADE "
                f"G&L_Expanded.xlsx for {years}. If it doesn't list them, edit each vest to enter "
                "the shares withheld, or enter its tax sale by hand and link it to the vest."
            )
        if self.unchecked_vests:
            vests = _some([day.isoformat() for day in self.unchecked_vests])
            out.append(
                "In Inbox → History, choose Read this file again on BenefitHistory.xlsx, to check "
                f"whether {self.symbol} shares were sold for tax on a vest ({vests}). If this stays, "
                "edit each vest to enter the shares withheld, or enter its tax sale by hand and link "
                "it to the vest."
            )
        return tuple(out)


@dataclass(frozen=True, slots=True)
class Doubt:
    """From `since`, the purchases left in one account aren't known."""

    since: date
    missing: MissingSales


@dataclass(slots=True)
class _Sale:
    day: date
    units: Decimal
    vest_key: str | None = None


@dataclass(slots=True)
class _Records:
    """What the ledger has for one person's share, in the accounts with their plan shares."""

    instrument_ids: tuple[int, ...]
    account_ids: frozenset[int]
    vests: list[LedgerEvent] = field(default_factory=list)
    espp: list[LedgerEvent] = field(default_factory=list)
    sales: list[_Sale] = field(default_factory=list)
    moved_out: list[_Sale] = field(default_factory=list)

    def take(self, units: Decimal, *, day: date, within: int) -> Decimal:
        """Use up recorded sales on or near a day; returns the units found."""
        near = sorted(
            (s for s in self.sales if abs((s.day - day).days) <= within),
            key=lambda s: (abs((s.day - day).days), s.day),
        )
        return _use(near, units)

    def take_linked(self, units: Decimal, vest_key: str | None) -> Decimal:
        return _use([s for s in self.sales if vest_key and s.vest_key == vest_key], units)


def _use(sales: Iterable[_Sale], units: Decimal) -> Decimal:
    found = _ZERO
    for sale in sales:
        part = min(sale.units, units - found)
        if part <= _ZERO:
            continue
        sale.units -= part
        found += part
    return found


def _plain(units: Decimal) -> str:
    return format(units.normalize(), "f")


def _join_years(days: Iterable[date]) -> str:
    return ", ".join(str(year) for year in sorted({day.year for day in days}))


def _some(items: list[str]) -> str:
    return (
        ", ".join(items) if len(items) <= 4 else f"{', '.join(items[:3])} and {len(items) - 3} more dates"
    )


def load_benefit_histories(conn: sqlite3.Connection) -> tuple[BenefitHistory, ...]:
    out: list[BenefitHistory] = []
    for row in conn.execute(
        f"SELECT ic.content, f.imported_at {ETRADE_BENEFIT_HISTORY_SQL} "
        "AND json_valid(ic.content) ORDER BY ic.seq"
    ):
        content = json.loads(row["content"])
        facts = content.get("statement", {}).get("source_facts") or {}
        # A Benefit History file has one account.
        for account_id in (content.get("account_ids") or {}).values():
            out.append(
                BenefitHistory(
                    account_id=int(account_id),
                    read_on=to_ist_date(row["imported_at"]),
                    instrument_ids=tuple(
                        (key.removeprefix("EQUITY:"), int(iid))
                        for key, iid in (content.get("instrument_ids") or {}).items()
                        if key.startswith("EQUITY:")
                    ),
                    sales=tuple(
                        ListedSale(
                            symbol=str(s["symbol"]).strip().upper(),
                            plan=str(s["plan_type"]),
                            grant=s.get("grant_number"),
                            day=date.fromisoformat(s["date"]),
                            units=Decimal(s["quantity"]),
                        )
                        for s in facts.get("etrade_reported_sales") or ()
                    ),
                    balances=tuple(
                        PlanBalance(
                            symbol=b["symbol"],
                            plan=b["plan_type"],
                            grant=b.get("grant_number"),
                            last_received=date.fromisoformat(b["last_received"]),
                            held=Decimal(b["held"]),
                        )
                        for b in facts.get("etrade_plan_balances") or ()
                    ),
                )
            )
    return tuple(out)


def _listed_by_part(
    files: list[BenefitHistory], symbol: str, as_of: date
) -> dict[tuple[str, str | None], dict[date, Decimal]]:
    """Each grant's listed sales by day. Exports overlap, so a day counts at its largest."""
    merged: dict[tuple[str, str | None], dict[date, Decimal]] = defaultdict(dict)
    for file in files:
        mine: dict[tuple[str, str | None], dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: _ZERO)
        )
        for sale in file.sales:
            if sale.symbol == symbol and sale.day <= as_of:
                mine[(sale.plan, sale.grant)][sale.day] += sale.units
        for part, days in mine.items():
            for day, units in days.items():
                merged[part][day] = max(units, merged[part].get(day, _ZERO))
    return merged


def _listed_by_day(
    by_part: dict[tuple[str, str | None], dict[date, Decimal]],
) -> dict[date, Decimal]:
    by_plan: dict[tuple[str, date], list[Decimal]] = defaultdict(lambda: [_ZERO, _ZERO])
    for (plan, grant), days in by_part.items():
        for day, units in days.items():
            by_plan[(plan, day)][grant is None] += units
    out: dict[date, Decimal] = defaultdict(lambda: _ZERO)
    for (_plan, day), (by_grant, no_grant) in by_plan.items():
        # Files read before grants were kept have the same sales in one figure.
        out[day] += max(by_grant, no_grant)
    return out


def _records(
    ledger: Ledger, owner: str | None, symbol: str, files: list[BenefitHistory]
) -> _Records:
    resolve = ledger.link_resolution.survivor if ledger.link_resolution else int
    linked = {resolve(iid) for f in files for sym, iid in f.instrument_ids if sym == symbol}
    events: list[LedgerEvent] = []
    for ev in ledger.events:
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.owner_pan != owner:
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        inst = ledger.instruments.get(ev.instrument_id)
        if inst is None or inst.currency == "INR":
            continue
        if inst.id in linked or (inst.ticker or "").strip().upper() == symbol:
            events.append(ev)
    account_ids = {f.account_id for f in files} | {
        ev.account_id for ev in events if employee_cost_basis(ev.event_type, ev.detail) is not None
    }
    out = _Records(
        instrument_ids=tuple(dict.fromkeys(ev.instrument_id for ev in events)),
        account_ids=frozenset(account_ids),
    )
    for ev in events:
        if ev.account_id not in account_ids:
            continue
        if ev.event_type == "SELL":
            out.sales.append(_Sale(ev.trade_date, abs(ev.quantity), rsu_linked_vest_key(ev.detail)))
        elif ev.event_type == "TRANSFER_OUT":
            out.moved_out.append(_Sale(ev.trade_date, abs(ev.quantity)))
        elif ev.event_type == "RSU_VEST":
            out.vests.append(ev)
        elif ev.event_type == "BUY" and is_espp_detail(ev.detail):
            out.espp.append(ev)
    return out


def _positive(value: object) -> bool:
    return value not in (None, "") and Decimal(str(value)) > _ZERO


def _grant_of(vest: LedgerEvent) -> str | None:
    key = rsu_vest_key(vest.detail)
    if key is None or not key.startswith("etrade:rsu:"):
        return None
    return key.removeprefix("etrade:rsu:").rpartition(":")[0]


def _unscaled(_day: date) -> Decimal:
    return Decimal("1")


def _gone_unlisted(
    received: list[LedgerEvent],
    balances: list[PlanBalance],
    listed: dict[date, Decimal],
    scale: Callable[[date], Decimal] = _unscaled,
) -> Decimal:
    """Shares of one grant the ledger received that a file neither lists as sold nor still holds.

    Counting every listed sale makes an older file's figure too small, never too large, so the
    largest is from the file that shows the most.
    """
    sold = sum((units * scale(day) for day, units in listed.items()), _ZERO)
    return max(
        sum(
            (
                abs(ev.quantity) * scale(ev.trade_date)
                for ev in received
                if ev.trade_date <= b.last_received
            ),
            _ZERO,
        )
        - sold
        - b.held
        for b in balances
    )


def _split_scale(ledger: Ledger, instrument_ids: tuple[int, ...]) -> Callable[[date], Decimal]:
    """How many of today's shares one share of a past day is."""
    splits = {
        (a.ex_date, a.ratio_num, a.ratio_den)
        for iid in instrument_ids
        for a in ledger.corporate_actions.get(iid, ())
        if a.action_kind == "SPLIT" and a.ratio_num > _ZERO and a.ratio_den > _ZERO
    }

    def scale(day: date) -> Decimal:
        out = Decimal("1")
        for ex_date, num, den in splits:
            if day < ex_date <= ledger.as_of:
                out = out * num / den
        return out

    return scale


def _missing_for(
    ledger: Ledger, owner: str | None, symbol: str, files: list[BenefitHistory]
) -> MissingSales | None:
    records = _records(ledger, owner, symbol, files)
    by_part = _listed_by_part(files, symbol, ledger.as_of)

    # Listed sales, first by their own date, so a nearby one never takes another's record.
    left = dict(sorted(_listed_by_day(by_part).items()))
    for day in left:
        left[day] -= records.take(left[day], day=day, within=0)

    balances: dict[tuple[str, str | None], list[PlanBalance]] = defaultdict(list)
    for file in files:
        for balance in file.balances:
            if balance.symbol == symbol:
                balances[(balance.plan, balance.grant)].append(balance)
    vests_by_grant: dict[str | None, list[LedgerEvent]] = defaultdict(list)
    for vest in sorted(records.vests, key=lambda ev: (ev.trade_date, ev.id)):
        vests_by_grant[_grant_of(vest)].append(vest)

    scale = _split_scale(ledger, records.instrument_ids)

    # Shares gone without a listed sale: known for a grant with a balance, else only possible.
    gaps: list[tuple[list[LedgerEvent], Decimal | None]] = []
    for grant, vests in vests_by_grant.items():
        if grant is None:
            continue
        whole = [v for v in vests if not _positive(v.detail.get(RSU_WITHHELD_SHARES_KEY))]
        held = balances.get(("RS", grant))
        sold = by_part.get(("RS", grant), {})
        if held and scale(vests[0].trade_date) == 1:
            gap = _gone_unlisted(vests, held, sold)
            if gap >= _ONE_SHARE:
                gaps.append((whole or vests, gap))
        elif held and any(
            abs(_gone_unlisted(vests, held, sold, by)) < _ONE_SHARE for by in (scale, _unscaled)
        ):
            # Which of its figures a file restates after a split isn't known, so only an exact
            # match settles it.
            continue
        elif taxed := [v for v in whole if _positive(v.detail.get(RSU_SALARY_TAX_WITHHELD_KEY))]:
            gaps.append((taxed, None))

    covered: dict[int, Decimal] = defaultdict(lambda: _ZERO)

    def wanted(vest: LedgerEvent, gap: Decimal | None) -> Decimal:
        rest = abs(vest.quantity) - covered[vest.id]
        return rest if gap is None else min(rest, gap)

    for within in (None, _NEARBY_DAYS):
        for i, (vests, gap) in enumerate(gaps):
            for vest in vests:
                need = wanted(vest, gap)
                found = (
                    records.take_linked(need, rsu_vest_key(vest.detail))
                    if within is None
                    else records.take(need, day=vest.trade_date, within=within)
                )
                covered[vest.id] += found
                if gap is not None:
                    gap -= found
            gaps[i] = (vests, gap)
        if within is None:
            # From the latest back, so what stays missing is dated as early as it can be.
            for day in reversed(left):
                left[day] -= records.take(left[day], day=day, within=_NEARBY_DAYS)

    # Shares moved to another account left the plan too. ESPP shares may be among them.
    read_on = max(file.read_on for file in files)
    moved = [m for m in records.moved_out if m.day <= read_on]
    if espp := balances.get((_ESPP, None)):
        _use(moved, max(_ZERO, _gone_unlisted(records.espp, espp, by_part.get((_ESPP, None), {}))))

    unlisted_units = _ZERO
    unlisted_vests: set[date] = set()
    unchecked_vests: set[date] = set()
    for vests, gap in gaps:
        open_vests = [v for v in vests if covered[v.id] <= _ZERO]
        if gap is None:
            unchecked_vests.update(v.trade_date for v in open_vests)
            continue
        gap -= _use([m for m in moved if m.day >= vests[0].trade_date], gap)
        if gap >= _ONE_SHARE:
            unlisted_units += gap
            unlisted_vests.update(v.trade_date for v in open_vests or vests)

    listed = tuple((day, units) for day, units in left.items() if units > _TOLERANCE)
    if not (listed or unlisted_vests or unchecked_vests):
        return None
    return MissingSales(
        owner_pan=owner,
        symbol=symbol,
        account_ids=records.account_ids,
        plan_account_id=files[0].account_id,
        instrument_ids=records.instrument_ids,
        listed=listed,
        unlisted_units=unlisted_units,
        unlisted_vests=tuple(sorted(unlisted_vests)),
        unlisted_exact=True,
        unchecked_vests=tuple(sorted(unchecked_vests)),
    )


def missing_reported_sales(ledger: Ledger) -> tuple[MissingSales, ...]:
    """The plan shares that are gone but not recorded as such, for each person and share.

    Sales are matched by date, not by year: a year's total can agree while one of its sales is
    missing. Only sales in accounts with the person's plan shares count.
    """
    files_by_owner: dict[str | None, list[BenefitHistory]] = defaultdict(list)
    for file in ledger.benefit_histories:
        acc = ledger.accounts.get(file.account_id)
        files_by_owner[acc.owner_pan if acc is not None else None].append(file)
    out: list[MissingSales] = []
    for owner, files in sorted(files_by_owner.items(), key=lambda kv: kv[0] or ""):
        for symbol in sorted({sym for f in files for sym, _iid in f.instrument_ids}):
            missing = _missing_for(ledger, owner, symbol, files)
            if missing is not None:
                out.append(missing)
    return tuple(out)


def holdings_in_doubt(
    ledger: Ledger, replay: ReplayResult, missing_sales: Iterable[MissingSales]
) -> dict[tuple[int, int], Doubt]:
    """(account, share) -> the doubt about its purchases.

    It follows the shares through own-account transfers, mergers and demergers.
    """
    doubts: dict[tuple[int, int], Doubt] = {}
    queue = [
        ((account_id, instrument_id), Doubt(missing.since, missing))
        for missing in missing_sales
        for account_id in missing.account_ids
        for instrument_id in missing.instrument_ids
    ]
    if not queue:
        return doubts
    accounts = {ev.id: ev.account_id for ev in ledger.events}
    while queue:
        key, doubt = queue.pop()
        if key in doubts and doubts[key].since <= doubt.since:
            continue
        doubts[key] = doubt
        account_id, instrument_id = key
        for move in replay.matched_moves:
            if (
                move.out_instrument_id == instrument_id
                and accounts.get(move.out_event_id) == account_id
                and move.out_date >= doubt.since
            ):
                target = (accounts[move.in_event_id], move.in_instrument_id)
                queue.append((target, Doubt(max(doubt.since, move.in_date), doubt.missing)))
        for action in ledger.corporate_actions.get(instrument_id, ()):
            if action.new_instrument_id is not None and action.ex_date >= doubt.since:
                target = (account_id, action.new_instrument_id)
                queue.append((target, Doubt(action.ex_date, doubt.missing)))
    return doubts


def missing_before(
    m: ClosedLotMatch,
    doubts: dict[tuple[int, int], Doubt],
    events_by_id: dict[int, LedgerEvent],
) -> MissingSales | None:
    """The unrecorded sales that may have taken the purchase FIFO gave this sale."""
    if m.linked_vest_key is not None and m.rsu_vest_key == m.linked_vest_key:
        # A cover sale draws only from its own vest.
        return None
    for account_id in (m.account_id, m.lot_account_id):
        doubt = doubts.get((account_id, m.instrument_id)) if account_id is not None else None
        if doubt is None or doubt.since > m.sell_date:
            continue
        lot = events_by_id.get(m.lot_id)
        if (
            account_id not in doubt.missing.account_ids
            and lot is not None
            and (lot.account_id, lot.instrument_id) == (account_id, m.instrument_id)
            and m.instrument_id in doubt.missing.instrument_ids
            and lot.trade_date < doubt.since
        ):
            # Already in this account before the doubtful shares arrived, so it is sold first.
            continue
        return doubt.missing.between(date.min, m.sell_date)
    return None
