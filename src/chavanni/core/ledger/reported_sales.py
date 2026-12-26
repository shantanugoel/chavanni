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
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from chavanni.core.clock import to_ist_date
from chavanni.core.rsu import (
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

    import_file_id: int
    account_id: int
    # The first import. The file has no download date, and reading it again doesn't make it newer.
    read_on: date
    instrument_ids: tuple[tuple[str, int], ...]
    sales: tuple[ListedSale, ...]
    # None when the file was read before the shares still held were kept.
    balances: tuple[PlanBalance, ...] | None


@dataclass(frozen=True, slots=True)
class UnlistedShares:
    """Shares of one grant, or of the ESPP, that left without a sale in Benefit History."""

    grant: str | None  # None for ESPP
    units: Decimal
    # The vests or purchases they can be from.
    received: tuple[date, ...]
    # False when they may also be from vests outside the period `between` cut out.
    exact: bool = True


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
    unlisted: tuple[UnlistedShares, ...]
    # Vests and purchases in files read before the shares still held were kept.
    unread: tuple[date, ...]
    # Vests and purchases whose files don't say how many shares are still held.
    unknown: tuple[date, ...]

    @property
    def first_unlisted(self) -> date | None:
        """The first vest or purchase that unlisted or unchecked shares can be from."""
        return min(
            (*(day for u in self.unlisted for day in u.received), *self.unread, *self.unknown),
            default=None,
        )

    @property
    def since(self) -> date:
        days = [day for day, _units in self.listed]
        if self.first_unlisted is not None:
            days.append(self.first_unlisted)
        return min(days)

    @property
    def years(self) -> tuple[int, ...]:
        """The calendar years whose Gains & Losses files are asked for."""
        listed = (day for day, _units in self.listed)
        vests = (day for u in self.unlisted if u.grant is not None for day in u.received)
        return tuple(sorted({day.year for day in (*listed, *vests)}))

    @property
    def unlisted_units(self) -> Decimal | None:
        """None when they can't be counted for this period."""
        if self.unread or self.unknown or not all(u.exact for u in self.unlisted):
            return None
        return sum((u.units for u in self.unlisted), _ZERO)

    def between(self, start: date, end: date) -> MissingSales | None:
        """The part dated in this period. Unlisted shares may be from any of several vests."""

        def inside(days: Iterable[date]) -> tuple[date, ...]:
            return tuple(d for d in days if start <= d <= end)

        part = replace(
            self,
            listed=tuple((d, u) for d, u in self.listed if start <= d <= end),
            unlisted=tuple(
                replace(u, received=days, exact=u.exact and days == u.received)
                for u in self.unlisted
                if (days := inside(u.received))
            ),
            unread=inside(self.unread),
            unknown=inside(self.unknown),
        )
        return part if part.listed or part.first_unlisted is not None else None

    def requests(self) -> tuple[str, ...]:
        """What to import or enter, for each kind of gap."""
        out = []
        if self.listed:
            years = _join_years(day for day, _units in self.listed)
            sales = ", ".join(f"{_plain(units)} on {day.isoformat()}" for day, units in self.listed)
            out.append(
                f"Import E*TRADE G&L_Expanded.xlsx for {years}, or enter the {self.symbol} sales of "
                f"{years} by hand in the account that has the RSU or ESPP shares: {sales}."
            )
        if self.unread:
            out.append(
                "In Inbox → History, choose Read this file again on every BenefitHistory.xlsx "
                "imported before the app checked for shares sold for tax. "
                f"{self.symbol} shares of these vests or purchases may have been sold without being "
                f"listed: {_join_days(self.unread)}."
            )
        if self.unknown:
            out.append(
                f"Benefit History doesn't say how many {self.symbol} shares are still held from the "
                f"vests or purchases of {_join_days(self.unknown)}. Download it from E*TRADE again "
                "(Download Expanded) and import it. For a vest that had shares sold for tax, you can "
                "instead enter the shares withheld and lower the shares received to match."
            )
        if grants := [u for u in self.unlisted if u.grant is not None]:
            shares = "; ".join(
                f"{_up_to(u)} of grant {u.grant} (vests {_join_days(u.received)})" for u in grants
            )
            years = _join_years(day for u in grants for day in u.received)
            out.append(
                f"{self.symbol} shares left the plan without a sale in Benefit History, probably "
                f"sold for tax on a vest: {shares}. Import E*TRADE G&L_Expanded.xlsx for {years}. If "
                "it doesn't list them, edit each vest: enter the shares withheld and lower the "
                "shares received to match. Or enter the tax sale by hand and link it to its vest."
            )
        for u in self.unlisted:
            if u.grant is None:
                out.append(
                    f"{_up_to(u)} {self.symbol} ESPP shares left the plan without a sale in Benefit "
                    f"History (purchases {_join_days(u.received)}). Enter their sale or transfer by "
                    "hand in the account that has the ESPP shares."
                )
        return tuple(out)


@dataclass(frozen=True, slots=True)
class ShortSale:
    """A recorded sale that found too few shares, so ones it may have sold are left."""

    event_id: int
    symbol: str
    day: date
    units: Decimal
    # A sale from the employer's plan puts all the person's plan shares in doubt, also from later
    # vests: a grant's total can be right while its withheld shares are on the wrong vests.
    from_plan: bool = False

    def requests(self) -> tuple[str, ...]:
        short = (
            f"The {self.symbol} sale of {self.day.isoformat()} is {_plain(self.units)} shares short."
        )
        if self.from_plan:
            return (
                f"{short} The shares withheld on each vest may be split wrongly. Correct them, or "
                "that sale, first.",
            )
        return (f"{short} Correct that sale, or the vest it is linked to, first.",)


@dataclass(frozen=True, slots=True)
class Doubt:
    """From `since`, the purchases left in one account aren't known."""

    since: date
    missing: MissingSales | ShortSale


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
        return _use(self.near(day, within), units)

    def near(self, day: date, within: int) -> list[_Sale]:
        return sorted(
            (s for s in self.sales if abs((s.day - day).days) <= within),
            key=lambda s: (abs((s.day - day).days), s.day),
        )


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


def _join_days(days: Iterable[date]) -> str:
    return ", ".join(day.isoformat() for day in days)


def _up_to(shares: UnlistedShares) -> str:
    return f"{'' if shares.exact else 'up to '}{_plain(shares.units)}"


def load_benefit_histories(conn: sqlite3.Connection) -> tuple[BenefitHistory, ...]:
    out: list[BenefitHistory] = []
    for row in conn.execute(
        "SELECT ic.content, f.id, "
        "COALESCE(json_extract(f.summary, '$.first_imported_at'), f.imported_at) AS first_imported_at "
        f"{ETRADE_BENEFIT_HISTORY_SQL} "
        "AND json_valid(ic.content) ORDER BY ic.seq"
    ):
        content = json.loads(row["content"])
        facts = content.get("statement", {}).get("source_facts") or {}
        # A Benefit History file has one account.
        for account_id in (content.get("account_ids") or {}).values():
            out.append(
                BenefitHistory(
                    import_file_id=int(row["id"]),
                    account_id=int(account_id),
                    read_on=to_ist_date(row["first_imported_at"]),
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
                        for b in facts["etrade_plan_balances"]
                    )
                    if "etrade_plan_balances" in facts
                    else None,
                )
            )
    return tuple(out)


def _listed_by_part(
    files: list[BenefitHistory], symbol: str
) -> dict[tuple[str, str | None], dict[date, Decimal]]:
    """Each grant's listed sales by day. Exports overlap, so a day counts at its largest."""
    merged: dict[tuple[str, str | None], dict[date, Decimal]] = defaultdict(dict)
    for file in files:
        mine: dict[tuple[str, str | None], dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: _ZERO)
        )
        for sale in file.sales:
            if sale.symbol == symbol:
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
    file_ids = {f.import_file_id for f in files}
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
        elif ev.import_file_id in file_ids and is_espp_detail(ev.detail):
            out.espp.append(ev)
    return out


def _withheld(vest: LedgerEvent) -> bool:
    value = vest.detail.get(RSU_WITHHELD_SHARES_KEY)
    return value not in (None, "") and Decimal(str(value)) > _ZERO


def _days(events: Iterable[LedgerEvent]) -> tuple[date, ...]:
    return tuple(sorted({ev.trade_date for ev in events}))


def _grant_of(vest: LedgerEvent) -> str | None:
    key = rsu_vest_key(vest.detail)
    if key is None or not key.startswith("etrade:rsu:"):
        return None
    return key.removeprefix("etrade:rsu:").rpartition(":")[0]


def _unscaled(_day: date) -> Decimal:
    return Decimal("1")


@dataclass(slots=True)
class _Gap:
    """The unlisted shares of one grant, or of the ESPP, less the departures found so far."""

    grant: str | None
    received: list[LedgerEvent]
    # Which of its figures a file restates after a split isn't known, so both readings are kept.
    readings: list[tuple[Decimal, Callable[[date], Decimal]]]
    found: list[tuple[date, Decimal]] = field(default_factory=list)

    @property
    def units(self) -> Decimal:
        left = [
            gap - sum((units * scale(day) for day, units in self.found), _ZERO)
            for gap, scale in self.readings
        ]
        if any(abs(gap) < _ONE_SHARE for gap in left):
            return _ZERO
        return min((gap for gap in left if gap > _ZERO), default=_ZERO)

    def cover(self, sales: list[_Sale], most: Decimal | None = None) -> None:
        for sale in sales:
            need = self.units if most is None else min(self.units, most)
            if need <= _ZERO:
                return
            taken = _use([sale], need)
            self.found.append((sale.day, taken))
            if most is not None:
                most -= taken


def _gone_unlisted(
    received: list[LedgerEvent],
    balances: list[PlanBalance],
    listed: dict[date, Decimal],
    scale: Callable[[date], Decimal],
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
    by_part = _listed_by_part(files, symbol)

    # Listed sales, first by their own date, so a nearby one never takes another's record.
    left = {d: u for d, u in sorted(_listed_by_day(by_part).items()) if d <= ledger.as_of}
    for day in left:
        left[day] -= records.take(left[day], day=day, within=0)

    unread = any(file.balances is None for file in files)
    balances: dict[tuple[str, str | None], list[PlanBalance]] = defaultdict(list)
    for file in files:
        for balance in file.balances or ():
            if balance.symbol == symbol:
                balances[(balance.plan, balance.grant)].append(balance)
    received: dict[tuple[str, str | None], list[LedgerEvent]] = defaultdict(list)
    for vest in sorted(records.vests, key=lambda ev: (ev.trade_date, ev.id)):
        if (grant := _grant_of(vest)) is not None:
            received[("RS", grant)].append(vest)
    if records.espp:
        received[(_ESPP, None)] = sorted(records.espp, key=lambda ev: (ev.trade_date, ev.id))

    scale = _split_scale(ledger, records.instrument_ids)
    gaps: list[_Gap] = []
    no_balance: list[tuple[str, LedgerEvent]] = []
    for part, shares in received.items():
        held = balances.get(part, [])
        last = max((b.last_received for b in held), default=date.min)
        no_balance.extend((part[0], ev) for ev in shares if ev.trade_date > last)
        if held:
            split = scale(shares[0].trade_date) != 1
            gaps.append(
                _Gap(
                    grant=part[1],
                    received=[ev for ev in shares if ev.trade_date <= last],
                    readings=[
                        (_gone_unlisted(shares, held, by_part.get(part, {}), by), by)
                        for by in ((scale, _unscaled) if split else (_unscaled,))
                    ],
                )
            )
    grants = [gap for gap in gaps if gap.grant is not None]

    # Tax sales: those linked to a vest, then those near one.
    for gap in grants:
        for vest in gap.received:
            key = rsu_vest_key(vest.detail)
            linked = [s for s in records.sales if key and s.vest_key == key]
            gap.cover(linked, abs(vest.quantity))
    # Listed sales a few days off, from the latest back, so what stays missing is dated as early as
    # it can be.
    for day in reversed(left):
        left[day] -= records.take(left[day], day=day, within=_NEARBY_DAYS)
    for gap in grants:
        for vest in gap.received:
            gap.cover(records.near(vest.trade_date, _NEARBY_DAYS), abs(vest.quantity))

    # Shares moved to another account left the plan too. An ESPP sale the file doesn't list can
    # only be told by its record.
    for gap in sorted(gaps, key=lambda g: g.grant is not None):
        part = (_ESPP, None) if gap.grant is None else ("RS", gap.grant)
        # Only a file that shows these shares says when they were already gone.
        read_on = max(
            f.read_on
            for f in files
            if any((b.symbol, b.plan, b.grant) == (symbol, *part) for b in f.balances or ())
        )
        first = gap.received[0].trade_date if gap.received else date.max
        gone = [m for m in records.moved_out if first <= m.day <= read_on]
        if gap.grant is None:
            gone += [s for s in records.sales if first <= s.day <= read_on and s.vest_key is None]
        gap.cover(gone)

    listed = tuple((day, units) for day, units in left.items() if units > _TOLERANCE)
    unlisted = tuple(
        UnlistedShares(gap.grant, gap.units, _days(whole or gap.received))
        for gap in gaps
        if gap.units >= _ONE_SHARE
        for whole in [[ev for ev in gap.received if not _withheld(ev)]]
    )
    acquired = [ev for shares in received.values() for ev in shares]
    missing = MissingSales(
        owner_pan=owner,
        symbol=symbol,
        account_ids=records.account_ids,
        plan_account_id=files[0].account_id,
        instrument_ids=records.instrument_ids,
        listed=listed,
        unlisted=unlisted,
        # Whatever the ledger has can't stand in for reading the file.
        unread=_days(acquired) if unread else (),
        unknown=()
        if unread
        else _days(ev for plan, ev in no_balance if plan == _ESPP or not _withheld(ev)),
    )
    return missing if missing.listed or missing.first_unlisted is not None else None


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
) -> list[dict[tuple[int, int], Doubt]]:
    """For each cause, (account, share) -> the doubt about its purchases."""
    out = [
        _follow(
            ledger,
            replay,
            [
                ((account_id, instrument_id), Doubt(missing.since, missing))
                for account_id in missing.account_ids
                for instrument_id in missing.instrument_ids
            ],
        )
        for missing in missing_sales
    ]
    plan_accounts = {
        (ev.account_id, ev.instrument_id)
        for ev in ledger.events
        if employee_cost_basis(ev.event_type, ev.detail) is not None
    }
    for short in replay.unmatched_disposals:
        inst = ledger.instruments.get(short.instrument_id)
        if inst is None or inst.currency == "INR" or short.units <= _TOLERANCE:
            continue
        sale = ShortSale(short.event_id, inst.ticker or inst.name, short.date, short.units)
        out.append(
            _follow(
                ledger,
                replay,
                [((short.account_id, short.instrument_id), Doubt(short.date, sale))],
            )
        )
        if (short.account_id, short.instrument_id) in plan_accounts:
            owner = ledger.accounts[short.account_id].owner_pan
            doubt = Doubt(short.date, replace(sale, from_plan=True))
            mine = [aid for aid, acc in ledger.accounts.items() if acc.owner_pan == owner]
            # First, as its message is the more useful where both apply.
            out.insert(
                len(out) - 1,
                _follow(ledger, replay, [((aid, short.instrument_id), doubt) for aid in mine]),
            )
    return out


def _follow(
    ledger: Ledger, replay: ReplayResult, queue: list[tuple[tuple[int, int], Doubt]]
) -> dict[tuple[int, int], Doubt]:
    """Follow the shares through own-account transfers, mergers and demergers."""
    doubts: dict[tuple[int, int], Doubt] = {}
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


def _in_doubt(
    m: ClosedLotMatch,
    doubt: Doubt,
    account_id: int,
    lot: LedgerEvent | None,
    origin: LedgerEvent | None,
) -> bool:
    if doubt.since > m.sell_date:
        return False
    here = lot is not None and (lot.account_id, lot.instrument_id) == (account_id, m.instrument_id)
    missing = doubt.missing
    if isinstance(missing, ShortSale) and missing.from_plan:
        return (
            m.sell_event_id != missing.event_id
            and origin is not None
            and employee_cost_basis(origin.event_type, origin.detail) is not None
        )
    if isinstance(missing, ShortSale):
        # Only shares that were there for the short sale can be the ones it sold.
        return (
            m.sell_event_id != missing.event_id
            and m.acq_date <= missing.day
            and not (here and lot is not None and lot.trade_date > missing.day)
        )
    if account_id in missing.account_ids or m.instrument_id not in missing.instrument_ids:
        return True
    # Already in this account before the doubtful shares arrived, so it is sold first.
    return not (here and lot is not None and lot.trade_date < doubt.since)


def missing_before(
    m: ClosedLotMatch,
    doubts: list[dict[tuple[int, int], Doubt]],
    events_by_id: dict[int, LedgerEvent],
) -> MissingSales | ShortSale | None:
    """What may have taken the purchase FIFO gave this sale."""
    if m.linked_vest_key is not None and m.rsu_vest_key == m.linked_vest_key:
        # A cover sale draws only from its own vest.
        return None
    lot = events_by_id.get(m.lot_id)
    origin = lot if m.origin_event_id is None else events_by_id.get(m.origin_event_id)
    for cause in doubts:
        for account_id in (m.account_id, m.lot_account_id):
            doubt = cause.get((account_id, m.instrument_id)) if account_id is not None else None
            if doubt is None or not _in_doubt(m, doubt, account_id, lot, origin):
                continue
            if isinstance(doubt.missing, ShortSale):
                return doubt.missing
            return doubt.missing.between(date.min, m.sell_date)
    return None
