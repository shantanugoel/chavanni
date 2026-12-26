"""Sales that E*TRADE's Benefit History lists but the ledger doesn't have.

Benefit History gives each sale's date and shares without its proceeds, so the import can't record
them. Until they are recorded, FIFO gives later sales the wrong purchases. The Quality reminder
and foreign gains both read `missing_reported_sales`, so they start and stop together.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from chavanni.core.rsu import employee_cost_basis

if TYPE_CHECKING:
    from chavanni.core.ledger.models import Account, ClosedLotMatch, Ledger, ReplayResult

_ZERO = Decimal("0")
_TOLERANCE = Decimal("0.0001")

ETRADE_BENEFIT_HISTORY_SQL = """
    FROM import_commits ic JOIN import_files f ON f.id = ic.import_file_id
    WHERE f.status = 'committed' AND f.source_kind = 'etrade_benefit_history'
      AND ic.seq = (SELECT MAX(seq) FROM import_commits WHERE import_file_id = f.id)
"""


@dataclass(frozen=True, slots=True)
class ReportedSales:
    """One share's sales in one committed Benefit History file."""

    account_id: int
    symbol: str
    instrument_id: int | None
    sales: tuple[tuple[date, Decimal], ...]


@dataclass(frozen=True, slots=True)
class MissingSales:
    """One person's sales of one share that are reported but not recorded."""

    owner_pan: str | None
    symbol: str
    # The plan account, and any other that holds the person's shares of it from the employer.
    account_ids: frozenset[int]
    instrument_ids: tuple[int, ...]
    # (calendar year, first date in it with fewer shares recorded than reported), oldest first.
    first_dates: tuple[tuple[int, date], ...]

    @property
    def years(self) -> tuple[int, ...]:
        return tuple(year for year, _first in self.first_dates)

    def request(self, sold_on: date) -> str:
        """What to import or enter before a sale on this day can be worked out."""
        years = ", ".join(str(year) for year, first in self.first_dates if first <= sold_on)
        return (
            f"Import E*TRADE G&L_Expanded.xlsx for {years}, or enter the {self.symbol} sales of "
            f"{years} by hand."
        )


def load_reported_sales(conn: sqlite3.Connection) -> tuple[ReportedSales, ...]:
    out: list[ReportedSales] = []
    for row in conn.execute(
        f"SELECT ic.content {ETRADE_BENEFIT_HISTORY_SQL} AND json_valid(ic.content) ORDER BY ic.seq"
    ):
        content = json.loads(row["content"])
        facts = content.get("statement", {}).get("source_facts") or {}
        account_ids = content.get("account_ids") or {}
        by_symbol: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
        for sale in facts.get("etrade_reported_sales") or ():
            by_symbol[str(sale["symbol"]).strip().upper()].append(
                (date.fromisoformat(sale["date"]), Decimal(sale["quantity"]))
            )
        # A Benefit History file has one account.
        for account_id in account_ids.values():
            for symbol, sales in by_symbol.items():
                instrument_id = (content.get("instrument_ids") or {}).get(f"EQUITY:{symbol}")
                out.append(ReportedSales(int(account_id), symbol, instrument_id, tuple(sales)))
    return tuple(out)


def _is_live(acc: Account | None) -> bool:
    return acc is not None and acc.status != "superseded" and acc.superseded_by is None


def missing_reported_sales(ledger: Ledger) -> tuple[MissingSales, ...]:
    """What is reported but not recorded, for each person and share.

    Benefit History is cumulative, so each file is compared on its own and never added to another.
    Shares are compared by calendar year, as each Gains & Losses file covers one.
    """
    reported: dict[tuple[str | None, str], list[ReportedSales]] = defaultdict(list)
    for entry in ledger.reported_sales:
        acc = ledger.accounts.get(entry.account_id)
        reported[(acc.owner_pan if acc is not None else None, entry.symbol)].append(entry)

    out: list[MissingSales] = []
    for (owner, symbol), files in sorted(reported.items(), key=lambda kv: (kv[0][0] or "", kv[0][1])):
        resolve = ledger.link_resolution.survivor if ledger.link_resolution else int
        linked = {resolve(f.instrument_id) for f in files if f.instrument_id is not None}
        instrument_ids: dict[int, None] = {}
        account_ids = {f.account_id for f in files}
        by_date: dict[date, Decimal] = defaultdict(lambda: _ZERO)
        by_year: dict[int, Decimal] = defaultdict(lambda: _ZERO)
        for ev in ledger.events:
            acc = ledger.accounts.get(ev.account_id)
            if not _is_live(acc) or acc.owner_pan != owner:
                continue
            inst = ledger.instruments.get(ev.instrument_id)
            if inst is None or inst.currency == "INR":
                continue
            if inst.id not in linked and (inst.ticker or "").strip().upper() != symbol:
                continue
            instrument_ids[inst.id] = None
            if ev.event_type == "SELL":
                by_date[ev.trade_date] += abs(ev.quantity)
                by_year[ev.trade_date.year] += abs(ev.quantity)
            elif employee_cost_basis(ev.event_type, ev.detail) is not None:
                account_ids.add(ev.account_id)

        first_dates: dict[int, date] = {}
        for file in files:
            file_dates: dict[date, Decimal] = defaultdict(lambda: _ZERO)
            file_years: dict[int, Decimal] = defaultdict(lambda: _ZERO)
            for day, units in file.sales:
                if day <= ledger.as_of:
                    file_dates[day] += units
                    file_years[day.year] += units
            for day, units in file_dates.items():
                year = day.year
                if by_year[year] + _TOLERANCE >= file_years[year]:
                    continue
                if by_date[day] < units:
                    first_dates[year] = min(day, first_dates.get(year, day))
        if first_dates:
            out.append(
                MissingSales(
                    owner_pan=owner,
                    symbol=symbol,
                    account_ids=frozenset(account_ids),
                    instrument_ids=tuple(instrument_ids),
                    first_dates=tuple(sorted(first_dates.items())),
                )
            )
    return tuple(out)


def holdings_in_doubt(
    ledger: Ledger, replay: ReplayResult
) -> dict[tuple[int, int], tuple[date, MissingSales]]:
    """(account, share) -> the day its FIFO order is in doubt from, and the sales behind that.

    The doubt follows the shares through own-account transfers, mergers and demergers.
    """
    doubt: dict[tuple[int, int], tuple[date, MissingSales]] = {}
    queue: list[tuple[tuple[int, int], date, MissingSales]] = [
        ((account_id, instrument_id), missing.first_dates[0][1], missing)
        for missing in missing_reported_sales(ledger)
        for account_id in missing.account_ids
        for instrument_id in missing.instrument_ids
    ]
    if not queue:
        return doubt
    accounts = {ev.id: ev.account_id for ev in ledger.events}
    while queue:
        key, since, missing = queue.pop()
        if key in doubt and doubt[key][0] <= since:
            continue
        doubt[key] = (since, missing)
        account_id, instrument_id = key
        for move in replay.matched_moves:
            if (
                move.out_instrument_id == instrument_id
                and accounts.get(move.out_event_id) == account_id
                and move.out_date >= since
            ):
                target = (accounts[move.in_event_id], move.in_instrument_id)
                queue.append((target, max(since, move.in_date), missing))
        for action in ledger.corporate_actions.get(instrument_id, ()):
            if action.new_instrument_id is not None and action.ex_date >= since:
                queue.append(((account_id, action.new_instrument_id), action.ex_date, missing))
    return doubt


def missing_before(
    m: ClosedLotMatch, doubt: dict[tuple[int, int], tuple[date, MissingSales]]
) -> MissingSales | None:
    """The unrecorded sales that may have taken the purchase FIFO gave this sale."""
    if m.linked_vest_key is not None and m.rsu_vest_key == m.linked_vest_key:
        # A cover sale draws only from its own vest.
        return None
    for account_id in (m.account_id, m.lot_account_id):
        found = doubt.get((account_id, m.instrument_id)) if account_id is not None else None
        if found is not None and found[0] <= m.sell_date:
            return found[1]
    return None
