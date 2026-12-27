"""Shares a broker's file says left the plan, or came from a vest, that the ledger doesn't show.

Benefit History gives each sale's date and shares without its proceeds, so the import can't record
them. It doesn't list shares sold for tax on a vest at all: they show only as shares released,
less those sold and still held. Until every such share is recorded as sold, withheld or moved, FIFO
gives later sales the wrong purchases. The Quality reminder and foreign gains both read
`missing_reported_sales`, so they start and stop together.

A Schwab award sale is the opposite: it is recorded, and names the vests it sold, but the file can't
give those vests. `missing_vests` finds the ones not entered yet. Until then FIFO gives the sale
other purchases, or none.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import chain
from typing import TYPE_CHECKING

from chavanni.core.account_labels import account_label
from chavanni.core.clock import to_ist_date
from chavanni.core.ledger.quality import UNMATCHED_INDIAN_SHARE_SALE_NOTE, UNMATCHED_SALE_NOTE
from chavanni.core.rsu import (
    RSU_VEST_DATE_KEY,
    RSU_WITHHELD_SHARES_KEY,
    SCHWAB_AWARDS_KIND,
    SCHWAB_BROKERAGE_KIND,
    WHERE_SCHWAB_VESTS_ARE,
    AwardLot,
    add_vests_request,
    employee_cost_basis,
    is_espp_detail,
    rsu_linked_vest_key,
    rsu_vest_key,
    sold_award_lots,
    unmatched_cause_note,
)

if TYPE_CHECKING:
    from chavanni.core.ledger.models import (
        ClosedLotMatch,
        Instrument,
        Ledger,
        LedgerEvent,
        ReplayResult,
        UnmatchedDisposal,
    )

_ZERO = Decimal("0")
_TOLERANCE = Decimal("0.0001")
# A fraction of a share is paid in cash, so it can be missing without a sale.
_ONE_SHARE = Decimal("1") - _TOLERANCE
# One report may give the trade date and another the settlement date.
_NEARBY_DAYS = 7
_ESPP = "ESPP"
# A vest entered by hand may have the day the shares arrived instead.
_VEST_ENTRY_DAYS = 5
# Shares sold after the day that fixes who is paid still get the dividend, which comes weeks later.
_DIVIDEND_AFTER_SALE_DAYS = 60
_PURCHASE_TYPES = frozenset({"RSU_VEST", "BUY", "OPENING_LOT", "TRANSFER_IN"})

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
    # The vests Schwab names for this sale, when all of them are recorded.
    recorded_vests: tuple[date, ...] = ()
    # The vests it names that aren't recorded, which come before any other advice.
    missing_vest: MissingVest | None = None

    def requests(self) -> tuple[str, ...]:
        if self.missing_vest is not None:
            return self.missing_vest.requests()
        short = (
            f"The {self.symbol} sale of {self.day.isoformat()} is {_plain(self.units)} shares short."
        )
        if self.recorded_vests:
            one = len(self.recorded_vests) == 1
            return (
                f"{short} The {_join_days(self.recorded_vests)} "
                f"{'vest is' if one else 'vests are'} recorded. Check that "
                f"{'it is' if one else 'they are'} dated on or before the sale, and check the shares "
                "you received and any split.",
            )
        if self.from_plan:
            return (
                f"{short} The shares withheld on each vest may be split wrongly. Correct them, or "
                "that sale, first.",
            )
        return (f"{short} Correct that sale, or the vest it is linked to, first.",)


@dataclass(frozen=True, slots=True)
class MissingVest:
    """An award sale that names vests its account doesn't have."""

    event_id: int
    symbol: str
    day: date
    owner_pan: str | None
    account_id: int
    instrument_id: int
    account_name: str
    # Shares of the sale that found no purchase at all.
    units_short: Decimal
    not_recorded: tuple[AwardLot, ...]
    # Another of the person's accounts -> its vests, which no recorded transfer brought here.
    elsewhere: tuple[tuple[str, tuple[date, ...]], ...]

    def requests(self) -> tuple[str, ...]:
        sale = f"The {self.symbol} sale of {self.day.isoformat()}"
        out = [
            f"{sale} is {_plain(self.units_short)} shares short."
            if self.units_short > _TOLERANCE
            else f"{sale} used other purchases, because "
            + (
                "a vest it sold isn't recorded."
                if self.not_recorded
                else "a vest it sold is in another account."
            )
        ]
        if self.not_recorded:
            out.append(add_vests_request(self.symbol, self.not_recorded))
        for name, days in self.elsewhere:
            one = len(days) == 1
            out.append(
                f"The {_join_days(days)} {'vest is' if one else 'vests are'} in {name}. Don't add "
                f"{'it' if one else 'them'} again. Enter a Transfer Out there and a Transfer In to "
                f"{self.account_name}, dated on or before this sale and no more than "
                f"{_transfer_days()} days apart."
            )
        if self.not_recorded:
            out.append(WHERE_SCHWAB_VESTS_ARE)
        return tuple(out)


@dataclass(frozen=True, slots=True)
class UnheldDividends:
    """Dividends of a share that the awards account held none of, so vests must be missing."""

    symbol: str
    owner_pan: str | None
    account_id: int
    instrument_id: int
    account_name: str
    # Event id -> payment day, oldest first.
    paid: tuple[tuple[int, date], ...]

    @property
    def since(self) -> date:
        return self.paid[0][1]

    @property
    def account_ids(self) -> tuple[int, ...]:
        return (self.account_id,)

    @property
    def instrument_ids(self) -> tuple[int, ...]:
        return (self.instrument_id,)

    def requests(self) -> tuple[str, ...]:
        first = self.since.isoformat()
        what = (
            f"The {self.symbol} dividend of {first} was paid"
            if len(self.paid) == 1
            else f"{len(self.paid)} {self.symbol} dividends, the first on {first}, were paid"
        )
        return (
            f"{what} though {self.account_name} held no {self.symbol} shares in the "
            f"{_DIVIDEND_AFTER_SALE_DAYS} days before, so vests are missing. Add every {self.symbol} "
            "RSU vest to that account, also those you haven't sold. If a dividend was paid "
            "on unvested shares, or long after all were sold, delete it and enter it again by hand.",
            WHERE_SCHWAB_VESTS_ARE,
        )


@dataclass(frozen=True, slots=True)
class Doubt:
    """From `since`, the purchases left in one account aren't known."""

    since: date
    missing: MissingSales | ShortSale | MissingVest | UnheldDividends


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


def _transfer_days() -> int:
    from chavanni.core.ledger.moves import OWN_TRANSFER_MATCH_DAYS

    return OWN_TRANSFER_MATCH_DAYS


def _live(ledger: Ledger, account_id: int) -> bool:
    acc = ledger.accounts.get(account_id)
    return acc is not None and acc.status != "superseded" and acc.superseded_by is None


@dataclass(slots=True)
class _Purchases:
    """Every purchase that can be a named vest, and the shares one share came from."""

    by_share: dict[int, list[tuple[LedgerEvent, frozenset[date]]]]
    account_of: dict[int, int]
    came_from: dict[int, set[int]]

    def shares(self, ledger: Ledger, instrument_id: int) -> set[int]:
        """The share, those linked to it, and those a merger turned into it."""
        found: set[int] = set()
        queue = [instrument_id]
        while queue:
            iid = queue.pop()
            if iid in found:
                continue
            found.add(iid)
            if ledger.link_resolution is not None:
                queue.extend(ledger.link_resolution.group_of(iid))
            queue.extend(self.came_from.get(iid, ()))
        return found


def _purchases(ledger: Ledger) -> _Purchases:
    from chavanni.core.ledger.engine import ACQUIRED_ON_KEY, acquisition_date

    cached = ledger.memo.get("award_purchases")
    if cached is not None:
        return cached
    by_share: dict[int, list[tuple[LedgerEvent, frozenset[date]]]] = defaultdict(list)
    for ev in ledger.events:
        if (
            ev.event_type not in _PURCHASE_TYPES
            # A buy or reinvestment that happens to be near a vest would hide that it's missing.
            or ev.source_kind == SCHWAB_BROKERAGE_KIND
            or (ev.event_type == "TRANSFER_IN" and not ev.detail.get(ACQUIRED_ON_KEY))
            or not _live(ledger, ev.account_id)
        ):
            continue
        days = {acquisition_date(ev)}
        if vested := ev.detail.get(RSU_VEST_DATE_KEY):
            days.add(date.fromisoformat(str(vested)))
        by_share[ev.instrument_id].append((ev, frozenset(days)))
    came_from: dict[int, set[int]] = defaultdict(set)
    for action in chain.from_iterable(ledger.corporate_actions.values()):
        if action.new_instrument_id is not None:
            came_from[action.new_instrument_id].add(action.instrument_id)
    found = _Purchases(dict(by_share), {ev.id: ev.account_id for ev in ledger.events}, dict(came_from))
    ledger.memo["award_purchases"] = found
    return found


def _missing_vest(ledger: Ledger, replay: ReplayResult, sale: LedgerEvent) -> MissingVest | None:
    lots = sold_award_lots(sale.detail)
    inst = ledger.instruments.get(sale.instrument_id)
    if not lots or inst is None or not _live(ledger, sale.account_id):
        return None
    index = _purchases(ledger)
    shares = index.shares(ledger, sale.instrument_id)
    # Each account from which transfers lead here in time, with the last day they left it. Which
    # shares they carried doesn't matter: FIFO may have moved older ones.
    leads_here = {sale.account_id: sale.trade_date}
    queue = [sale.account_id]
    while queue:
        account_id = queue.pop()
        for move in replay.matched_moves:
            if (
                move.kind != "own_transfer"
                or move.in_instrument_id not in shares
                or index.account_of.get(move.in_event_id) != account_id
                or move.in_date > leads_here[account_id]
            ):
                continue
            source = index.account_of[move.out_event_id]
            if move.out_date > leads_here.get(source, date.min):
                leads_here[source] = move.out_date
                queue.append(source)
    owner = ledger.accounts[sale.account_id].owner_pan
    not_recorded: list[AwardLot] = []
    elsewhere: dict[int, list[date]] = defaultdict(list)
    for lot in lots:
        bought = [
            ev
            for iid in shares
            for ev, days in index.by_share.get(iid, ())
            if ledger.accounts[ev.account_id].owner_pan == owner
            and any(abs((day - lot.vested).days) <= _VEST_ENTRY_DAYS for day in days)
        ]
        if any(
            ev.account_id == sale.account_id
            or ev.trade_date <= leads_here.get(ev.account_id, date.min)
            for ev in bought
        ):
            continue
        if bought:
            where = elsewhere[min(ev.account_id for ev in bought)]
            if lot.vested not in where:
                where.append(lot.vested)
        else:
            not_recorded.append(lot)
    if not not_recorded and not elsewhere:
        return None

    def name(account_id: int) -> str:
        acc = ledger.accounts[account_id]
        return account_label(acc.institution, acc.external_id, acc.kind)

    return MissingVest(
        event_id=sale.id,
        symbol=inst.ticker or inst.name,
        day=sale.trade_date,
        owner_pan=owner,
        account_id=sale.account_id,
        instrument_id=sale.instrument_id,
        account_name=name(sale.account_id),
        units_short=sum(
            (ud.units for ud in replay.unmatched_disposals if ud.event_id == sale.id), _ZERO
        ),
        not_recorded=tuple(not_recorded),
        elsewhere=tuple((name(aid), tuple(sorted(days))) for aid, days in elsewhere.items()),
    )


def missing_vests(ledger: Ledger, replay: ReplayResult) -> tuple[MissingVest, ...]:
    """The award sales whose file names a vest that their account doesn't have."""
    found = (
        _missing_vest(ledger, replay, ev)
        for ev in ledger.events
        if ev.event_type == "SELL" and ev.trade_date <= ledger.as_of
    )
    return tuple(missing for missing in found if missing is not None)


def unheld_dividends(ledger: Ledger) -> tuple[UnheldDividends, ...]:
    """Dividends in Schwab's awards file for shares its account hadn't held for weeks."""
    from chavanni.core.ledger.engine import ACQUISITION_EVENTS, replay_checkpoints

    cached = ledger.memo.get("unheld_dividends")
    if cached is not None:
        return cached
    paid = [
        ev
        for ev in ledger.events
        if ev.event_type == "DIVIDEND"
        and ev.source_kind == SCHWAB_AWARDS_KIND
        and ev.trade_date <= ledger.as_of
        and _live(ledger, ev.account_id)
    ]
    found: dict[tuple[int, int], list[LedgerEvent]] = defaultdict(list)
    if paid:
        index = _purchases(ledger)
        arrived: dict[tuple[int, int], list[date]] = defaultdict(list)
        for ev in ledger.events:
            if ev.event_type in ACQUISITION_EVENTS:
                arrived[(ev.account_id, ev.instrument_id)].append(ev.trade_date)
        # Shares held on any of those days were there when they began, or arrived during them or that day.
        begins = {
            ev.id: ev.trade_date - timedelta(days=_DIVIDEND_AFTER_SALE_DAYS + 1) for ev in paid
        }
        days = sorted(set(begins.values()))
        states = replay_checkpoints(ledger, days)
        for ev in paid:
            begin = begins[ev.id]
            keys = [(ev.account_id, iid) for iid in index.shares(ledger, ev.instrument_id)]
            if not any(
                (key in states and states[key][days.index(begin)][0] > _TOLERANCE)
                or any(begin < day <= ev.trade_date for day in arrived[key])
                for key in keys
            ):
                found[(ev.account_id, ev.instrument_id)].append(ev)
    out = []
    for (account_id, instrument_id), events in found.items():
        acc, inst = ledger.accounts[account_id], ledger.instruments[instrument_id]
        out.append(
            UnheldDividends(
                symbol=inst.ticker or inst.name,
                owner_pan=acc.owner_pan,
                account_id=account_id,
                instrument_id=instrument_id,
                account_name=account_label(acc.institution, acc.external_id, acc.kind),
                paid=tuple(sorted(((ev.id, ev.trade_date) for ev in events), key=lambda p: (p[1], p[0]))),
            )
        )
    ledger.memo["unheld_dividends"] = tuple(out)
    return tuple(out)


def unheld_dividend_request(ledger: Ledger, dividend: LedgerEvent) -> str | None:
    for unheld in unheld_dividends(ledger):
        if any(event_id == dividend.id for event_id, _day in unheld.paid):
            return " ".join(unheld.requests())
    return None


def vest_requests(ledger: Ledger, replay: ReplayResult, pan: str | None) -> dict[int, list[str]]:
    """Share -> what its award dividends and sales still need, each cause as one text."""
    out: dict[int, list[str]] = defaultdict(list)
    for unheld in unheld_dividends(ledger):
        if not pan or unheld.owner_pan == pan:
            out[unheld.instrument_id].append(" ".join(unheld.requests()))
    for ev in ledger.events:
        if (
            ev.event_type == "SELL"
            and ev.trade_date <= ledger.as_of
            and (not pan or ledger.accounts[ev.account_id].owner_pan == pan)
            and (request := award_sale_request(ledger, replay, ev)) is not None
        ):
            out[ev.instrument_id].append(request)
    return out


def award_sale_request(ledger: Ledger, replay: ReplayResult, sale: LedgerEvent) -> str | None:
    """What an award sale still needs: a vest, a transfer, or more shares on a recorded vest."""
    lots = sold_award_lots(sale.detail)
    if not lots:
        return None
    missing = _missing_vest(ledger, replay, sale)
    if missing is not None:
        return " ".join(missing.requests())
    for short in replay.unmatched_disposals:
        if short.event_id == sale.id and short.units > _TOLERANCE:
            return " ".join(_short_sale(ledger, short, lots).requests())
    return None


def unmatched_cause(inst: Instrument | None, reason: str | None) -> str:
    """Why a sale of `inst` can be short of purchases."""
    note = unmatched_cause_note(reason, foreign=inst is not None and inst.currency != "INR")
    if note == UNMATCHED_SALE_NOTE and inst is not None and inst.effective_kind in ("equity", "etf"):
        return UNMATCHED_INDIAN_SHARE_SALE_NOTE
    return note


def unmatched_sale_note(ledger: Ledger, replay: ReplayResult, short: UnmatchedDisposal) -> str:
    """Why a sale found too few shares, and what to enter where that is known."""
    inst = ledger.instruments.get(short.instrument_id)
    if inst is None or inst.currency == "INR":
        return unmatched_cause(inst, short.unmatched_reason)
    sale = next((ev for ev in ledger.events if ev.id == short.event_id), None)
    request = award_sale_request(ledger, replay, sale) if sale is not None else None
    return request or unmatched_cause(inst, short.unmatched_reason)


def _short_sale(
    ledger: Ledger,
    short: UnmatchedDisposal,
    lots: tuple[AwardLot, ...] = (),
    missing_vest: MissingVest | None = None,
) -> ShortSale:
    inst = ledger.instruments[short.instrument_id]
    return ShortSale(
        short.event_id,
        inst.ticker or inst.name,
        short.date,
        short.units,
        recorded_vests=tuple(sorted({lot.vested for lot in lots})),
        missing_vest=missing_vest,
    )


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
    without_vest: dict[int, MissingVest] = {}
    for vest in missing_vests(ledger, replay):
        without_vest[vest.event_id] = vest
        out.append(
            _follow(
                ledger, replay, [((vest.account_id, vest.instrument_id), Doubt(vest.day, vest))]
            )
        )
    award_lots = {
        ev.id: lots
        for ev in ledger.events
        if ev.event_type == "SELL" and (lots := sold_award_lots(ev.detail))
    }
    plan_accounts = {
        (ev.account_id, ev.instrument_id)
        for ev in ledger.events
        if employee_cost_basis(ev.event_type, ev.detail) is not None
    }
    for short in replay.unmatched_disposals:
        inst = ledger.instruments.get(short.instrument_id)
        if inst is None or inst.currency == "INR" or short.units <= _TOLERANCE:
            continue
        sale = _short_sale(
            ledger, short, award_lots.get(short.event_id, ()), without_vest.get(short.event_id)
        )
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
    for unheld in unheld_dividends(ledger):
        key = (unheld.account_id, unheld.instrument_id)
        out.append(_follow(ledger, replay, [(key, Doubt(unheld.since, unheld))]))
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


@dataclass(frozen=True, slots=True)
class LotSale:
    """A sale of an open lot that hasn't happened, for the checks a recorded sale goes through."""

    lot_id: int
    origin_event_id: int | None
    account_id: int
    instrument_id: int
    acq_date: date
    sell_date: date
    lot_account_id: int | None = None
    sell_event_id: int | None = None
    linked_vest_key: str | None = None
    rsu_vest_key: str | None = None


def _in_doubt(
    m: ClosedLotMatch | LotSale,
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
    if isinstance(missing, MissingVest) and m.sell_event_id == missing.event_id:
        return True
    if isinstance(missing, (ShortSale, MissingVest)):
        # Only shares that were there for that sale can be the ones it sold.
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
    m: ClosedLotMatch | LotSale,
    doubts: list[dict[tuple[int, int], Doubt]],
    events_by_id: dict[int, LedgerEvent],
) -> MissingSales | ShortSale | MissingVest | UnheldDividends | None:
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
            if isinstance(doubt.missing, MissingSales):
                return doubt.missing.between(date.min, m.sell_date)
            return doubt.missing
    return None
