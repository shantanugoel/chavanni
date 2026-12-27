"""Schedule FA table A3 by calendar year, and foreign tax by country for Form 67 or Form 44.

Both are worksheets to copy from, for one person who was resident and ordinarily resident. A figure
is worked out only when everything behind it is known; otherwise it is None and says what is
missing. See docs/tax-rules.md#schedule-fa-and-foreign-tax-worksheets
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING

from chavanni.core.analytics.family_gifts import GIFT_DAY_WINDOW_DAYS
from chavanni.core.analytics.returns import family_gift_match
from chavanni.core.feeds.historical_equity import is_us_exchange
from chavanni.core.fx import FxRateLookup
from chavanni.core.labels import event_type_label
from chavanni.core.ledger.engine import fy_bounds, latest_price_status, replay_lots
from chavanni.core.ledger.models import (
    ZERO,
    ClosedLotMatch,
    Instrument,
    Ledger,
    LedgerEvent,
    MatchedMove,
    OpenLot,
    ReplayResult,
    normalize_currency,
)
from chavanni.core.ledger.moves import OWN_TRANSFER_MATCH_DAYS, says_gift
from chavanni.core.ledger.reported_sales import (
    Doubt,
    MissingVest,
    ShortSale,
    UnheldDividends,
    award_sale_request,
    holdings_in_doubt,
    missing_reported_sales,
    missing_vests,
    unheld_dividend_request,
    unheld_dividends,
)
from chavanni.core.log_redaction import mask_pans_in_text
from chavanni.core.rounding import PAISE, to_paisa
from chavanni.core.rsu import (
    ESPP_MARKET_VALUE_KEY,
    SCHWAB_AWARDS_KIND,
    check_vests_note,
    employee_cost_basis,
    is_espp_detail,
)
from chavanni.core.tax.foreign import (
    detail_decimal,
    foreign_tax_status,
    is_foreign_company_share,
    is_foreign_currency,
    payment_correction_request,
    rate_request,
)
from chavanni.core.tax.rules import uses_2025_act
from chavanni.core.us_market_days import last_us_trading_day

if TYPE_CHECKING:
    from chavanni.core.analytics.income import IncomeReport

FOREIGN_ASSETS_DISCLAIMER = (
    "Best effort, not verified. The department's notes don't say every rate or date to use, so "
    "check this with a chartered accountant before you file."
)
FOREIGN_ASSETS_NOTES = (
    "For table A3, which covers shares. Add the brokerage account itself in table A2, and bank "
    "accounts and cash in tables A1 and A2, by hand.",
    "Fill in the country code, the company's address and ZIP code, and the nature of the entity "
    "yourself. The app doesn't have them.",
    "Highest value uses daily closing prices, and is found in dollars before it's converted.",
    "Dividends and sale proceeds use the rate of 31 December. Sources differ on that rate.",
    "Shares sold are matched first-in, first-out. Your broker's statement may name other lots.",
    "Only holdings recorded in a foreign currency are listed.",
)
FUND_TABLE_NOTE = "The department doesn't say whether an ETF or fund belongs in table A3. Ask which table to use."
BONUS_NOTE = "Bonus shares have no price paid. Enter the first value by hand."
CARRIED_NOTE = "These shares came from a merger or demerger. Enter the first value by hand."
GIFT_NOTE = "Given away on {day}."
HIGHEST_BELOW_NOTE = (
    "The highest value is found in {currency} and converted at that day's rate, so a later rate can "
    "make another value larger."
)
MERGER_STEPS = (
    "delete this row and the transfer in of the new shares, then record the merger under corporate "
    "actions on the holding."
)
MOVED_NOTE = (
    "Moved out on {day}, with no matching transfer in. To your own account: add or correct the "
    f"transfer in, with the same shares and no more than {OWN_TRANSFER_MATCH_DAYS} days later. To "
    "someone else: add the transfer into an account under their PAN, with the same shares and no "
    f"more than {GIFT_DAY_WINDOW_DAYS} days apart. If it was a merger: {MERGER_STEPS}"
)
MERGED_NOTE = "Shares left in a merger on {day}. If you got new shares: " + MERGER_STEPS
ACCOUNTANT_THRESHOLD = Decimal("100000")
ACCOUNTANT_NOTES = {
    "needed": "Foreign tax is ₹1,00,000 or more, so an accountant must verify Form 44.",
    "not_reached": (
        "Form 44 needs an accountant from ₹1,00,000 of foreign tax in the year. Count foreign tax "
        "not recorded here too."
    ),
    "unknown": (
        "Some foreign tax isn't known. An accountant must verify Form 44 if the year's total is "
        "₹1,00,000 or more."
    ),
}
FOREIGN_TAX_NOTES = (
    "By financial year and at month-end rates, so these don't match the Schedule FA figures.",
    "Dividends only. Foreign tax on sales or salary isn't recorded here, so add it by hand.",
    "The credit itself isn't worked out. It depends on your Indian tax on the same income.",
    "Fill in your taxpayer number abroad and the tax treaty article yourself.",
)

# The return form or the department's guide names the calendar year of these tax years.
_CONFIRMED_YEARS = frozenset({"2024-25", "2025-26"})
_MAX_STEP_BACK_DAYS = 7
_USD = "USD"
_US_NAMES = frozenset({"US", "USA", "UNITED STATES"})

KNOWN = "known"
MISSING = "missing"
NOT_DUE = "not_due"

FIRST = "first"
HIGHEST = "highest"
CLOSING = "closing"
DIVIDENDS = "dividends"
PROCEEDS = "proceeds"
_AFTER_FIRST = (HIGHEST, CLOSING, DIVIDENDS, PROCEEDS)


@dataclass(frozen=True, slots=True)
class AssetFigure:
    """One figure in both currencies. `amount` is None unless `state` is "known"."""

    state: str  # known | missing | not_due
    native: Decimal | None = None
    amount: Decimal | None = None
    # The day the value is for, and the day its price and rate were published.
    on: date | None = None
    price_date: date | None = None
    rate: Decimal | None = None
    rate_date: date | None = None


_NOTHING = AssetFigure(KNOWN, ZERO, ZERO)
_MISSING = AssetFigure(MISSING)
_NOT_DUE = AssetFigure(NOT_DUE)


@dataclass(frozen=True, slots=True)
class AssetPayment:
    """One dividend's or sale's part for a lot, also in rupees at that day's own rate."""

    event_id: int
    day: date
    native: Decimal
    own_day_amount: Decimal | None
    own_day_rate: Decimal | None
    own_day_rate_date: date | None


@dataclass(frozen=True, slots=True)
class ForeignAssetRow:
    row_id: str
    instrument_id: int
    instrument_name: str
    ticker: str | None
    isin: str | None
    # First two letters of the ISIN: often, but not always, the company's country.
    isin_country: str | None
    kind: str  # company_share | fund | unknown
    currency: str
    acquired: date | None
    acquired_as: str
    units_first: Decimal
    units_end: Decimal | None
    first: AssetFigure
    highest: AssetFigure
    closing: AssetFigure
    dividends: AssetFigure
    proceeds: AssetFigure
    dividend_payments: tuple[AssetPayment, ...] = ()
    sale_payments: tuple[AssetPayment, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UntiedAmount:
    """Dividends or proceeds that belong to a share but to none of its lots."""

    instrument_id: int
    instrument_name: str
    column: str  # dividends | proceeds
    figure: AssetFigure
    payments: tuple[AssetPayment, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class MissingAssetFact:
    kind: str  # price | rate | purchase | transfer | earlier_sales | sale_price | payment | by_hand
    instrument_id: int
    instrument_name: str
    columns: tuple[str, ...]
    dates: tuple[date, ...]
    what_to_do: str


@dataclass(frozen=True, slots=True)
class ForeignAssetsWorksheet:
    fy: str
    start: date
    end: date
    residency: str  # yes | no | unknown
    # False until 31 December is over: its price and rate don't exist yet.
    year_over: bool
    year_confirmed: bool
    rows: tuple[ForeignAssetRow, ...] = ()
    untied: tuple[UntiedAmount, ...] = ()
    # None when nothing was worked out, which without a "yes" on residency is always.
    closing_total: AssetFigure | None = None
    dividends_total: AssetFigure | None = None
    proceeds_total: AssetFigure | None = None
    missing: tuple[MissingAssetFact, ...] = ()
    # Shares that asking Yahoo Finance again may complete.
    price_instrument_ids: tuple[int, ...] = ()
    disclaimer: str = FOREIGN_ASSETS_DISCLAIMER
    notes: tuple[str, ...] = FOREIGN_ASSETS_NOTES


_LotKey = tuple[int, int | None, int | None, date]


def _origin_id(origin: int | None, lot_id: int) -> int | None:
    """The event that opened the lot. Negative ids are made up by each replay, so never a key."""
    found = lot_id if origin is None else origin
    return found if found > 0 else None


def _lot_key(lot: OpenLot | ClosedLotMatch) -> _LotKey:
    return (
        lot.instrument_id,
        _origin_id(lot.origin_event_id, lot.lot_id),
        lot.bonus_action_id,
        lot.acq_date,
    )


def _paid(lot: OpenLot | ClosedLotMatch) -> Decimal:
    cost = lot.remaining_cost if isinstance(lot, OpenLot) else lot.cost_amount
    return cost - lot.bonus_stripping_adjustment


@dataclass(slots=True)
class _Left:
    """Units of a lot that a sale, a gift or a transfer took, seen on the days they still count."""

    match: ClosedLotMatch
    first: date
    last: date
    in_transit: bool = False


@dataclass(slots=True)
class _Lot:
    key: _LotKey
    acquired_known: bool
    event_type: str
    left: list[_Left] = field(default_factory=list)
    sales: list[ClosedLotMatch] = field(default_factory=list)
    unmatched_out: date | None = None
    left_in_merger: bool = False
    given_on: date | None = None
    order_uncertain: bool = False
    by_hand: str | None = None
    lost: dict[str, None] = field(default_factory=dict)
    # From this day the lot's own units aren't certain, so nor is its part of a payment.
    doubt_from: date | None = None


def split_paise(total: Decimal, weights: Sequence[Decimal]) -> list[Decimal]:
    """Split an amount by weight in whole paise that add up to it. The first of equals gets more."""
    paise = int(to_paisa(total) / PAISE)
    whole = sum(weights, ZERO)
    exact = [Decimal(paise) * w / whole for w in weights]
    parts = [int(x) for x in exact]
    by_remainder = sorted(range(len(parts)), key=lambda i: parts[i] - exact[i])
    for i in by_remainder[: paise - sum(parts)]:
        parts[i] += 1
    return [Decimal(p) * PAISE for p in parts]


class _Builder:
    def __init__(self, ledger: Ledger, native: Ledger, fy: str, pan: str) -> None:
        self.ledger = ledger
        self.native = native
        self.fy = fy
        self.pan = pan
        year = fy_bounds(fy)[0].year
        self.start, self.end = date(year, 1, 1), date(year, 12, 31)
        self.year_over = ledger.as_of > self.end
        self.last = min(self.end, ledger.as_of)
        self.full = replay_lots(native)
        self.events = {ev.id: ev for ev in native.events}
        self.moves: dict[int, tuple[date, date]] = {}
        for move in self.full.matched_moves:
            self._add_move(move)
        self.replays: dict[date, dict[_LotKey, list[OpenLot]]] = {}
        self.lots: dict[_LotKey, _Lot] = {}
        self.missing: dict[tuple[object, ...], MissingAssetFact] = {}
        self.closes: dict[tuple[int, date], tuple[Decimal, date] | None] = {}
        self.missing_prices: dict[int, set[date]] = defaultdict(set)
        self.missing_rates: dict[tuple[int, date], set[str]] = defaultdict(set)
        # Payments with no rate for their own day, which only the optional comparison needs.
        self.own_day_missing: set[tuple[str, str, date]] = set()
        # Shares with a payment whose amount can't be used, so no total of theirs is right.
        self.unusable_payments: set[int] = set()
        self.change_days = self._change_days()

    def _add_move(self, move: MatchedMove) -> None:
        out, into = self.events.get(move.out_event_id), self.events.get(move.in_event_id)
        if out is not None and into is not None:
            self.moves[move.out_event_id] = (out.trade_date, into.trade_date)

    # --- Units held on each day ----------------------------------------------------------------

    def _mine(self, account_id: int) -> bool:
        acc = self.native.accounts.get(account_id)
        return acc is not None and acc.owner_pan == self.pan and acc.status != "superseded"

    def _foreign(self, instrument_id: int) -> bool:
        return is_foreign_currency(self.native.instruments.get(instrument_id))

    def _change_days(self) -> list[date]:
        """Days in the year after which someone's foreign lots can differ from the day before."""
        days = {
            ev.trade_date
            for ev in self.native.events
            if ev.event_type != "DIVIDEND" and self._foreign(ev.instrument_id)
        }
        for instrument_id, actions in self.native.corporate_actions.items():
            for ca in actions:
                if self._foreign(instrument_id) or (
                    ca.new_instrument_id is not None and self._foreign(ca.new_instrument_id)
                ):
                    days.update(d for d in (ca.ex_date, ca.allotment_date) if d is not None)
        return sorted(d for d in days if self.start <= d <= self.last)

    def _held_at_end_of(self, day: date) -> dict[_LotKey, list[OpenLot]]:
        changes = bisect_right(self.change_days, day)
        at = self.change_days[changes - 1] if changes else min(day, self.start - timedelta(days=1))
        found = self.replays.get(at)
        if found is None:
            found = defaultdict(list)
            for lot in replay_lots(self.native, as_of=at).open_lots:
                if (
                    lot.remaining_units > ZERO
                    and self._mine(lot.account_id)
                    and self._foreign(lot.instrument_id)
                ):
                    found[_lot_key(lot)].append(lot)
            self.replays[at] = found
        return found

    def _is_sale(self, m: ClosedLotMatch) -> bool:
        return not (
            m.sell_event_type in ("TRANSFER_OUT", "SWITCH_OUT_MERGER") and m.sale_price_known
        )

    def _given_away(self, ev: LedgerEvent) -> bool:
        """Whether the row says so, or all its shares arrived with someone else in the ledger."""
        inside = family_gift_match(self.ledger, self.ledger.as_of).inside_units.get(ev.id, ZERO)
        return says_gift(ev) or inside >= abs(ev.quantity)

    def _collect_lots(self) -> None:
        def lot_for(source: OpenLot | ClosedLotMatch) -> _Lot:
            key = _lot_key(source)
            found = self.lots.get(key)
            if found is None:
                event_type = (
                    source.event_type if isinstance(source, OpenLot) else source.lot_event_type
                )
                found = self.lots[key] = _Lot(key, source.acquired_known, event_type)
            return found

        for day in (self.start - timedelta(days=1), *self.change_days):
            for lots in self._held_at_end_of(day).values():
                lot_for(lots[0])
        for m in self.full.closed_matches:
            if not self._mine(m.account_id) or not self._foreign(m.instrument_id):
                continue
            move = self.moves.get(m.sell_event_id)
            if move is not None:
                # Already open in the other account from the day it arrives.
                arrives = move[1] - timedelta(days=1)
                if move[0] <= self.last and self.start <= arrives and move[0] <= arrives:
                    lot_for(m).left.append(_Left(m, move[0], arrives, in_transit=True))
                continue
            if not self.start <= m.sell_date <= self.last:
                continue
            lot = lot_for(m)
            lot.left.append(_Left(m, m.sell_date, m.sell_date))
            if self._is_sale(m):
                lot.sales.append(m)
                lot.order_uncertain = lot.order_uncertain or m.order_uncertain
            elif self._given_away(self.events[m.sell_event_id]):
                lot.given_on = m.sell_date
            else:
                lot.unmatched_out = m.sell_date
                lot.left_in_merger = m.sell_event_type == "SWITCH_OUT_MERGER"

    def _units(self, lot: _Lot, day: date) -> Decimal:
        open_units = sum(
            (o.remaining_units for o in self._held_at_end_of(day).get(lot.key, ())), ZERO
        )
        return open_units + sum(
            (x.match.units for x in lot.left if x.first <= day <= x.last), ZERO
        )

    # --- Prices, rates and what is missing -----------------------------------------------------

    def _inst(self, instrument_id: int) -> Instrument:
        return self.native.instruments[instrument_id]

    def _note_missing(
        self, kind: str, instrument_id: int, columns: Iterable[str], what: str, *days: date
    ) -> None:
        key = (kind, instrument_id, what)
        old = self.missing.get(key)
        self.missing[key] = MissingAssetFact(
            kind=kind,
            instrument_id=instrument_id,
            instrument_name=self._inst(instrument_id).name,
            columns=tuple(dict.fromkeys((*(old.columns if old else ()), *columns))),
            dates=tuple(sorted({*(old.dates if old else ()), *days})),
            what_to_do=what,
        )

    def _close(self, instrument_id: int, day: date) -> tuple[Decimal, date] | None:
        """The close of the last day the market traded, never an older one in its place."""
        if (instrument_id, day) not in self.closes:
            self.closes[(instrument_id, day)] = self._find_close(instrument_id, day)
        return self.closes[(instrument_id, day)]

    def _find_close(self, instrument_id: int, day: date) -> tuple[Decimal, date] | None:
        traded = last_us_trading_day(day)
        point, _ = latest_price_status(
            self.native,
            instrument_id,
            day,
            max_step_back_days=_MAX_STEP_BACK_DAYS,
            pan=self.pan,
        )
        if (
            point is None
            or point.as_of < traded
            or normalize_currency(point.currency) != _USD
            or point.price <= ZERO
        ):
            self.missing_prices[instrument_id].add(traded)
            return None
        return point.price, point.as_of

    def _rate(self, currency: str, day: date) -> FxRateLookup | None:
        store = self.ledger.fx_store
        return None if store is None else store.tax_lookup(currency, day)

    def _figure(
        self, instrument_id: int, column: str, native: Decimal, on: date, price_date: date | None
    ) -> AssetFigure:
        native = to_paisa(native)
        rate = self._rate(normalize_currency(self._inst(instrument_id).currency), on)
        if rate is None:
            self.missing_rates[(instrument_id, on)].add(column)
            return AssetFigure(MISSING, native, None, on, price_date)
        return AssetFigure(
            KNOWN, native, to_paisa(native * rate.rate), on, price_date, rate.rate, rate.as_of
        )

    # --- One lot -------------------------------------------------------------------------------

    def _origin(self, lot: _Lot) -> LedgerEvent | None:
        origin = lot.key[1]
        return None if origin is None else self.events.get(origin)

    def _first_held(self, lot: _Lot) -> date | None:
        days = [self.start, *self.change_days, *(max(x.first, self.start) for x in lot.left)]
        return min((d for d in days if d <= self.last and self._units(lot, d) > ZERO), default=None)

    def _first_native(self, lot: _Lot, day: date) -> Decimal | None:
        """What the units first held in the year were worth when they were acquired."""
        sources: list[OpenLot | ClosedLotMatch] = [
            *self._held_at_end_of(day).get(lot.key, ()),
            *(x.match for x in lot.left if x.first <= day <= x.last),
        ]
        origin = self._origin(lot)
        if origin is not None and is_espp_detail(origin.detail):
            market_value = detail_decimal(origin.detail.get(ESPP_MARKET_VALUE_KEY))
            if market_value is not None and market_value > ZERO:
                units = self._units(lot, day)
                for ca in self.native.corporate_actions.get(lot.key[0], ()):
                    if ca.action_kind == "SPLIT" and lot.key[3] < ca.ex_date <= day:
                        units = units * ca.ratio_den / ca.ratio_num
                return units * market_value
        if not all(s.cost_known for s in sources):
            return None
        return sum((_paid(s) for s in sources), ZERO)

    def _highest(
        self, lot: _Lot, first_day: date, first_native: Decimal | None
    ) -> AssetFigure | None:
        """The dollar peak at its own day's rate; None when a trading day has no close."""
        instrument_id, _origin, _bonus, acquired = lot.key
        best: tuple[Decimal, date, date | None] | None = None
        complete = True
        day = first_day
        while day <= self.last:
            units = self._units(lot, day)
            if units > ZERO:
                close = self._close(instrument_id, day)
                if close is None:
                    complete = False
                values: list[tuple[Decimal, date | None]] = (
                    [] if close is None else [(units * close[0], close[1])]
                )
                # Its own trades that day are prices too, so the peak is never below them.
                if day == acquired and first_native is not None:
                    values.append((first_native, None))
                values.extend(
                    (units * m.sale_amount / m.units, None)
                    for m in lot.sales
                    if m.sell_date == day and m.sale_price_known and m.units > ZERO
                )
                for value, priced in values:
                    if best is None or to_paisa(value) > to_paisa(best[0]):
                        best = (value, day, priced)
            day += timedelta(days=1)
        if not complete or best is None:
            return None
        return self._figure(instrument_id, HIGHEST, *best)

    def _lose(self, lot: _Lot, kind: str, columns: Iterable[str], what: str, *days: date) -> None:
        cols = tuple(columns)
        lot.lost.update(dict.fromkeys(cols))
        self._note_missing(kind, lot.key[0], cols, what, *days)

    def _mark_doubts(self) -> None:
        causes = holdings_in_doubt(self.native, self.full, missing_reported_sales(self.native))
        reduced: dict[_LotKey, date] = {}
        for m in self.full.closed_matches:
            if m.sell_date <= self.last:
                key = _lot_key(m)
                reduced[key] = max(reduced.get(key, date.min), m.sell_date)
        for lot in self.lots.values():
            instrument_id, _origin, _bonus, acquired = lot.key
            for doubts in causes:
                for (account_id, inst_id), doubt in doubts.items():
                    missing = doubt.missing
                    if isinstance(missing, UnheldDividends) and account_id == missing.account_id:
                        self._doubt_unheld(lot, doubt, missing, reduced.get(lot.key, date.min))
                        continue
                    if (
                        inst_id != instrument_id
                        or doubt.since > self.last
                        or not self._mine(account_id)
                        or not self._in_doubt(lot, account_id, doubt)
                    ):
                        continue
                    columns = list(_AFTER_FIRST)
                    if doubt.since < self.start and acquired < self.start:
                        columns.insert(0, FIRST)
                    lot.doubt_from = min(lot.doubt_from or doubt.since, doubt.since)
                    self._lose(lot, "earlier_sales", columns, " ".join(doubt.missing.requests()))
            if lot.order_uncertain:
                lot.doubt_from = self.start
                self._lose(
                    lot,
                    "earlier_sales",
                    (FIRST, *_AFTER_FIRST),
                    "Shares with an unknown purchase date may have been sold first. Enter that date.",
                )

    def _doubt_unheld(
        self, lot: _Lot, doubt: Doubt, missing: UnheldDividends, reduced: date
    ) -> None:
        """Vests are missing, so this lot's part of any dividend that year may be too large."""
        if (
            lot.key[0] != missing.instrument_id
            or doubt.since > self.last
            or not self._mine(missing.account_id)
            # The vests were missing before the payment that shows it.
            or not self._in_doubt(lot, missing.account_id, replace(doubt, since=self.start))
        ):
            return
        columns = [DIVIDENDS]
        # A sale since then may have been of the missing shares. An untouched lot stays certain.
        if reduced >= doubt.since:
            columns = list(_AFTER_FIRST)
            if doubt.since < self.start and lot.key[3] < self.start:
                columns.insert(0, FIRST)
            lot.doubt_from = min(lot.doubt_from or doubt.since, doubt.since)
        self._lose(lot, "earlier_sales", columns, " ".join(missing.requests()))

    def _ask_for_vests(self) -> None:
        """Ask even when no lot listed is affected: shares left from such a vest aren't listed."""
        for unheld in unheld_dividends(self.native):
            if unheld.since <= self.last and self._mine(unheld.account_id):
                self._note_missing(
                    "earlier_sales", unheld.instrument_id, (), " ".join(unheld.requests()),
                    *(day for _id, day in unheld.paid if day <= self.last),
                )
        for missing in missing_vests(self.native, self.full):
            if missing.day <= self.last and self._mine(missing.account_id):
                self._note_missing(
                    "earlier_sales", missing.instrument_id, (), " ".join(missing.requests()),
                    missing.day,
                )

    def _in_doubt(self, lot: _Lot, account_id: int, doubt: Doubt) -> bool:
        """Whether the units of this lot a sale took, or left, may be wrong."""
        since = max(doubt.since, self.start)
        missing = doubt.missing
        # The sale named a vest that isn't here, so it took these shares only for want of it.
        if isinstance(missing, MissingVest) and any(
            x.match.sell_event_id == missing.event_id for x in lot.left
        ):
            return True
        short = isinstance(missing, (ShortSale, MissingVest))

        def here(day: date) -> bool:
            held = self._held_at_end_of(day).get(lot.key, ())
            # A short sale is complete at the end of its day; a missing one could be that day too.
            return any(o.account_id == account_id for o in held) or (
                not short
                and any(x.match.account_id == account_id and x.first == day for x in lot.left)
            )

        days = (since, *(d for d in self.change_days if d > since))
        if not any(here(day) for day in days):
            return False
        if not isinstance(missing, (ShortSale, MissingVest)):
            return True
        if isinstance(missing, ShortSale) and missing.from_plan:
            origin = self._origin(lot)
            return origin is not None and (
                employee_cost_basis(origin.event_type, origin.detail) is not None
            )
        if lot.key[3] <= missing.day:
            return True
        # That sale used everything it could reach, so later purchases are safe unless it left older
        # shares behind.
        return any(
            key[0] == lot.key[0] and key[3] <= missing.day and o.account_id == account_id
            for key, held in self._held_at_end_of(since).items()
            for o in held
        )

    def _basic_reasons(self, lot: _Lot, first_day: date) -> None:
        instrument_id, origin_id, bonus, acquired = lot.key
        inst = self._inst(instrument_id)
        currency = normalize_currency(inst.currency)
        every = (FIRST, *_AFTER_FIRST)
        if inst.effective_kind not in ("equity", "etf"):
            self._lose(lot, "by_hand", every, "Only shares and ETFs are worked out. Add this by hand.")
        elif currency != _USD:
            self._lose(
                lot, "by_hand", every, f"The app has no {currency} exchange rates. Add this by hand."
            )
        elif not is_us_exchange(inst.exchange):
            self._lose(
                lot, "by_hand", (HIGHEST, CLOSING),
                "The app has no daily prices for this exchange. Add these by hand.",
            )
        origin = self._origin(lot)
        if bonus is not None:
            self._lose(lot, "purchase", (FIRST,), BONUS_NOTE)
        elif origin is None or origin.instrument_id != instrument_id:
            self._lose(lot, "purchase", (FIRST,), CARRIED_NOTE)
        elif not lot.acquired_known:
            self._lose(lot, "purchase", (FIRST,), "Enter the purchase date.")
        recorded_late = first_day > max(self.start, acquired) or (
            not lot.acquired_known and first_day > self.start
        )
        if recorded_late and bonus is None and origin_id is not None and (
            origin is None or origin.instrument_id == instrument_id
        ):
            self._lose(
                lot, "purchase", (HIGHEST,),
                "First recorded after it was bought. Add the original purchase, so the days before "
                "count too.",
                first_day,
            )
        if lot.unmatched_out is not None:
            self._lose(
                lot, "transfer", (HIGHEST, CLOSING),
                (MERGED_NOTE if lot.left_in_merger else MOVED_NOTE).format(
                    day=lot.unmatched_out.isoformat()
                ),
                lot.unmatched_out,
            )

    # --- Dividends and sale proceeds -----------------------------------------------------------

    def _payment_parts(
        self, event: LedgerEvent, native: Decimal, weights: Sequence[Decimal]
    ) -> list[tuple[AssetPayment, Decimal | None]]:
        """Each weight's part of one payment, with its rupees at the 31 December rate."""
        currency = normalize_currency(event.raw_currency)
        native = to_paisa(native)
        own = self._rate(currency, event.trade_date)
        if own is None:
            name = self._inst(event.instrument_id).name
            self.own_day_missing.add((name, currency, event.trade_date))
        closing = self._rate(currency, self.end) if self.year_over else None
        natives = split_paise(native, weights)
        owns = split_paise(native * own.rate, weights) if own else [None] * len(weights)
        rupees = split_paise(native * closing.rate, weights) if closing else [None] * len(weights)
        return [
            (
                AssetPayment(
                    event.id,
                    event.trade_date,
                    part,
                    own_part,
                    own.rate if own else None,
                    own.as_of if own else None,
                ),
                rupee,
            )
            for part, own_part, rupee in zip(natives, owns, rupees, strict=True)
        ]

    def _total(
        self, instrument_id: int, column: str, parts: Sequence[tuple[AssetPayment, Decimal | None]]
    ) -> AssetFigure:
        if not parts:
            return _NOTHING
        native = sum((p.native for p, _ in parts), ZERO)
        if not self.year_over:
            return AssetFigure(NOT_DUE, native, None, self.end)
        rate = self._rate(normalize_currency(self._inst(instrument_id).currency), self.end)
        if rate is None:
            self.missing_rates[(instrument_id, self.end)].add(column)
            return AssetFigure(MISSING, native, None, self.end)
        amount = sum((a for _, a in parts if a is not None), ZERO)
        return AssetFigure(KNOWN, native, amount, self.end, None, rate.rate, rate.as_of)

    # --- The whole worksheet -------------------------------------------------------------------

    def build(self) -> ForeignAssetsWorksheet:
        self._collect_lots()
        first_days = {
            key: day
            for key, lot in self.lots.items()
            if (day := self._first_held(lot)) is not None
        }
        self.lots = {key: self.lots[key] for key in sorted(first_days, key=self._row_order)}
        for key, lot in self.lots.items():
            self._basic_reasons(lot, first_days[key])
        self._mark_doubts()
        self._ask_for_vests()

        payments: dict[
            tuple[_LotKey, str], list[tuple[AssetPayment, Decimal | None]]
        ] = defaultdict(list)
        loose: dict[
            tuple[int, str, str], list[tuple[AssetPayment, Decimal | None]]
        ] = defaultdict(list)
        by_event: dict[tuple[int, str], list[tuple[AssetPayment, Decimal | None]]] = defaultdict(
            list
        )
        self._share_out_dividends(payments, loose, by_event)
        self._share_out_sales(payments, loose, by_event)

        rows = [
            self._row(lot, first_days[key], payments) for key, lot in self.lots.items()
        ]
        untied = tuple(
            UntiedAmount(
                instrument_id,
                self._inst(instrument_id).name,
                column,
                _MISSING
                if column == DIVIDENDS and instrument_id in self.unusable_payments
                else self._total(instrument_id, column, parts),
                tuple(p for p, _ in parts),
                reason,
            )
            for (instrument_id, column, reason), parts in loose.items()
        )
        price_ids = self._list_missing_market_facts()
        return ForeignAssetsWorksheet(
            fy=self.fy,
            start=self.start,
            end=self.end,
            residency="yes",
            year_over=self.year_over,
            year_confirmed=self.fy in _CONFIRMED_YEARS,
            rows=tuple(rows),
            untied=untied,
            closing_total=_MISSING
            if _vests_missing(self.native, self.full, self.pan, self.last)
            else _sum_figures(r.closing for r in rows),
            dividends_total=self._payments_total(DIVIDENDS, by_event),
            proceeds_total=self._payments_total(PROCEEDS, by_event),
            missing=tuple(self.missing.values()),
            price_instrument_ids=price_ids,
            notes=(*FOREIGN_ASSETS_NOTES, *self._vests_note(), *self._own_day_notes()),
        )

    def _vests_note(self) -> tuple[str, ...]:
        symbols = {
            inst.ticker or inst.name
            for ev in self.native.events
            if ev.source_kind == SCHWAB_AWARDS_KIND
            and ev.trade_date <= self.last
            and self._mine(ev.account_id)
            and (inst := self._inst(ev.instrument_id))
        }
        return (check_vests_note(symbols),) if symbols else ()

    def _own_day_notes(self) -> tuple[str, ...]:
        return tuple(
            f"{name}: the optional figure at the payment day's own rate is unknown. "
            f"{rate_request(currency, day)}"
            for name, currency, day in sorted(self.own_day_missing)
        )

    def _row_order(self, key: _LotKey) -> tuple[object, ...]:
        return (self._inst(key[0]).name.casefold(), key[0], key[3], key[1] or 0, key[2] or 0)

    def _share_out_dividends(self, payments, loose, by_event) -> None:
        for ev in self.native.events:
            if (
                ev.event_type not in ("DIVIDEND", "DIVIDEND_REINVEST")
                or not self.start <= ev.trade_date <= self.last
                or not self._mine(ev.account_id)
                or not self._foreign(ev.instrument_id)
            ):
                continue
            correction = payment_correction_request(ev)
            if correction is not None:
                self.unusable_payments.add(ev.instrument_id)
                self._note_missing(
                    "payment", ev.instrument_id, (DIVIDENDS,), correction, ev.trade_date
                )
                for key, lot in self.lots.items():
                    if key[0] == ev.instrument_id:
                        lot.lost[DIVIDENDS] = None
                continue
            before = self._held_at_end_of(ev.trade_date - timedelta(days=1))
            holders = [
                (key, sum((o.remaining_units for o in before.get(key, ()) if o.account_id == ev.account_id), ZERO))
                for key in self.lots
                if key[0] == ev.instrument_id
            ]
            holders = [(key, units) for key, units in holders if units > ZERO]
            by_event[(ev.id, DIVIDENDS)] = parts = self._payment_parts(
                ev, ev.raw_amount, [units for _, units in holders] or [Decimal(1)]
            )
            if not holders:
                reason = unheld_dividend_request(self.native, ev) or (
                    "Paid when the account held none of these shares, so it isn't tied to a lot."
                )
                loose[(ev.instrument_id, DIVIDENDS, reason)].extend(parts)
                continue
            self._assign([key for key, _ in holders], ev.trade_date, DIVIDENDS, parts, payments)

    def _share_out_sales(self, payments, loose, by_event) -> None:
        takers: dict[int, list[tuple[_LotKey, Decimal]]] = defaultdict(list)
        proceeds: dict[int, Decimal] = defaultdict(lambda: ZERO)
        unmatched: dict[int, Decimal] = defaultdict(lambda: ZERO)
        unpriced: set[int] = set()
        for key, lot in self.lots.items():
            for m in lot.sales:
                takers[m.sell_event_id].append((key, m.units))
                proceeds[m.sell_event_id] += m.sale_amount
                if not m.sale_price_known:
                    unpriced.add(m.sell_event_id)
                    self._lose(
                        lot, "sale_price", (HIGHEST, PROCEEDS),
                        "Enter the sale price or the cash received.", m.sell_date,
                    )
        for short in self.full.unmatched_disposals:
            if (
                self.start <= short.date <= self.last
                and self._mine(short.account_id)
                and self._foreign(short.instrument_id)
                and short.event_type not in ("TRANSFER_OUT", "SWITCH_OUT_MERGER")
            ):
                unmatched[short.event_id] += short.units
                proceeds[short.event_id] += short.sale_amount
        for event_id in sorted({*takers, *unmatched}, key=lambda e: (self._sold_on(e), e)):
            ev = self.events.get(event_id)
            if ev is None or event_id in unpriced:
                continue
            holders = takers.get(event_id, [])
            weights = [units for _, units in holders]
            if event_id in unmatched:
                weights.append(unmatched[event_id])
            by_event[(event_id, PROCEEDS)] = parts = self._payment_parts(
                ev, proceeds[event_id], weights
            )
            if event_id in unmatched:
                request = award_sale_request(self.native, self.full, ev)
                what = request or "Add the purchase of the shares sold, which isn't recorded."
                loose[(ev.instrument_id, PROCEEDS, what)].append(parts[-1])
                self._note_missing(
                    "earlier_sales" if request else "purchase",
                    ev.instrument_id, (), what, ev.trade_date,
                )
                parts = parts[:-1]
            self._assign([key for key, _ in holders], ev.trade_date, PROCEEDS, parts, payments)

    def _sold_on(self, event_id: int) -> date:
        ev = self.events.get(event_id)
        return self.start if ev is None else ev.trade_date

    def _assign(self, keys: list[_LotKey], day: date, column: str, parts, payments) -> None:
        doubted = any(
            (since := self.lots[key].doubt_from) is not None and since <= day for key in keys
        )
        for key, part in zip(keys, parts, strict=True):
            payments[(key, column)].append(part)
            if doubted:
                self.lots[key].lost[column] = None

    def _payments_total(self, column: str, by_event) -> AssetFigure:
        """What the person was paid in the year. Known even when its split across lots is not."""
        unusable = any(
            m.kind in ("payment", "sale_price", "by_hand") and column in m.columns
            for m in self.missing.values()
        )
        by_instrument: dict[int, list[tuple[AssetPayment, Decimal | None]]] = defaultdict(list)
        for (event_id, col), parts in by_event.items():
            if col == column:
                by_instrument[self.events[event_id].instrument_id].extend(parts)
        if unusable:
            return _MISSING
        return _sum_figures(
            self._total(instrument_id, column, parts) for instrument_id, parts in by_instrument.items()
        )

    def _row(self, lot: _Lot, first_day: date, payments) -> ForeignAssetRow:
        instrument_id, origin_id, bonus, acquired = lot.key
        inst = self._inst(instrument_id)
        origin = self._origin(lot)
        lost = lot.lost
        first_native = None if FIRST in lost else self._first_native(lot, first_day)
        if first_native is None and FIRST not in lost:
            self._lose(lot, "purchase", (FIRST,), "Enter what was paid, or the market value.", acquired)
        first = (
            _MISSING
            if first_native is None
            else self._figure(instrument_id, FIRST, first_native, acquired, None)
        )
        # What was sold or given away on the last day itself isn't left at its end.
        units_last = self._units(lot, self.last) - sum(
            (x.match.units for x in lot.left if x.first == self.last and not x.in_transit), ZERO
        )
        still_held = units_last > ZERO
        if HIGHEST in lost:
            highest = _MISSING
        elif still_held and not self.year_over:
            highest = _NOT_DUE
        else:
            highest = self._highest(lot, first_day, first_native) or _MISSING
        if CLOSING in lost:
            closing = _MISSING
        elif not still_held:
            closing = replace(_NOTHING, on=self.end if self.year_over else None)
        elif not self.year_over:
            closing = _NOT_DUE
        else:
            close = self._close(instrument_id, self.end)
            closing = (
                _MISSING
                if close is None
                else self._figure(instrument_id, CLOSING, units_last * close[0], self.end, close[1])
            )
        dividend_parts = [] if DIVIDENDS in lost else payments.get((lot.key, DIVIDENDS), [])
        sale_parts = [] if PROCEEDS in lost else payments.get((lot.key, PROCEEDS), [])
        company = is_foreign_company_share(self.native, inst)
        notes = []
        if company is False:
            notes.append(FUND_TABLE_NOTE)
        if lot.given_on is not None:
            notes.append(GIFT_NOTE.format(day=lot.given_on.isoformat()))
        if highest.amount is not None and any(
            other.amount is not None and highest.amount < other.amount for other in (first, closing)
        ):
            notes.append(HIGHEST_BELOW_NOTE.format(currency=normalize_currency(inst.currency)))
        prefix = (inst.isin or "")[:2].upper()
        return ForeignAssetRow(
            row_id="-".join(str(part) for part in lot.key),
            instrument_id=instrument_id,
            instrument_name=inst.name,
            ticker=inst.ticker,
            isin=inst.isin,
            isin_country=prefix if len(prefix) == 2 and prefix.isalpha() else None,
            kind="unknown" if company is None else "company_share" if company else "fund",
            currency=normalize_currency(inst.currency),
            acquired=acquired if lot.acquired_known else None,
            acquired_as=(
                "Bonus shares"
                if bonus is not None
                else "ESPP purchase"
                if origin is not None and is_espp_detail(origin.detail)
                else event_type_label(lot.event_type)
            ),
            units_first=self._units(lot, first_day),
            units_end=None if CLOSING in lost else units_last,
            first=first,
            highest=highest,
            closing=closing,
            dividends=_MISSING
            if DIVIDENDS in lost
            else self._total(instrument_id, DIVIDENDS, dividend_parts),
            proceeds=_MISSING
            if PROCEEDS in lost
            else self._total(instrument_id, PROCEEDS, sale_parts),
            dividend_payments=tuple(p for p, _ in dividend_parts),
            sale_payments=tuple(p for p, _ in sale_parts),
            notes=tuple(notes),
        )

    def _list_missing_market_facts(self) -> tuple[int, ...]:
        for instrument_id, days in self.missing_prices.items():
            columns = [HIGHEST]
            if last_us_trading_day(self.end) in days and self.year_over:
                columns.append(CLOSING)
            self._note_missing(
                "price", instrument_id, columns,
                "Get the missing prices, or enter each day's closing price on the holding. If the "
                "market was closed, enter the previous close.",
                *days,
            )
        for (instrument_id, day), rate_columns in sorted(self.missing_rates.items()):
            currency = normalize_currency(self._inst(instrument_id).currency)
            store = self.ledger.fx_store
            starts = store.first_published_date(currency) if store is not None else None
            before = starts is not None and day < starts
            self._note_missing(
                "rate", instrument_id, sorted(rate_columns),
                f"Enter SBI's {currency} buying rate for this day in Settings."
                if before
                else f"Sync exchange rates, or enter SBI's {currency} buying rate in Settings.",
                day,
            )
        return tuple(
            sorted(iid for iid in self.missing_prices if self._inst(iid).ticker)
        )


def _sum_figures(figures: Iterable[AssetFigure]) -> AssetFigure:
    found = list(figures)
    for state in (MISSING, NOT_DUE):
        if any(f.state == state for f in found):
            return AssetFigure(state)
    return AssetFigure(KNOWN, None, sum((f.amount or ZERO for f in found), ZERO))


def _vests_missing(ledger: Ledger, replay: ReplayResult, pan: str, last: date) -> bool:
    """Whether shares that aren't recorded may have been held on `last`."""
    return any(u.owner_pan == pan and u.since <= last for u in unheld_dividends(ledger)) or any(
        v.owner_pan == pan and v.day <= last for v in missing_vests(ledger, replay)
    )


def foreign_assets_worksheet(
    ledger: Ledger, native: Ledger | None, fy: str, pan: str, replay: ReplayResult
) -> ForeignAssetsWorksheet | None:
    """One row per purchase held in the calendar year a tax year's return asks about.

    `native` is the same ledger without rupee conversion, None when nothing is foreign. None means
    the person had nothing foreign that year. Without a "yes" on residency there are no figures.
    """
    if native is None:
        return None
    year = fy_bounds(fy)[0].year
    period = (date(year, 1, 1), date(year, 12, 31))
    status = foreign_tax_status(
        ledger, fy, pan, replay, period=period,
        involved=_vests_missing(ledger, replay, pan, period[1]),
    )
    if status is None or ledger.as_of < period[0]:
        return None
    if status.residency != "yes":
        return ForeignAssetsWorksheet(
            fy, *period, status.residency, ledger.as_of > period[1], fy in _CONFIRMED_YEARS
        )
    with localcontext() as ctx:
        ctx.prec = 60
        return _Builder(ledger, native, fy, pan).build()


# --- Foreign tax for Form 67 or Form 44 ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForeignTaxRow:
    country: str | None
    currency: str
    # taxed: foreign tax recorded; none: recorded as zero; not_recorded: nobody said.
    tax_status: str
    dividends: int
    native_income: Decimal | None
    income: Decimal | None
    native_tax: Decimal | None
    tax: Decimal | None


@dataclass(frozen=True, slots=True)
class ForeignTaxWorksheet:
    fy: str
    form: str
    rows: tuple[ForeignTaxRow, ...]
    tax_total: Decimal | None
    # needed | not_reached | unknown, and None for Form 67, which has no such rule.
    accountant: str | None
    left_out: tuple[str, ...] = ()
    disclaimer: str = FOREIGN_ASSETS_DISCLAIMER
    notes: tuple[str, ...] = FOREIGN_TAX_NOTES


def _country(value: str | None) -> str | None:
    name = " ".join((value or "").split())
    if not name:
        return None
    return "US" if name.upper() in _US_NAMES else name


def foreign_tax_worksheet(income: IncomeReport) -> ForeignTaxWorksheet | None:
    """Foreign dividends and the tax taken from them, by country, from one person's income report.

    Tax counts in the dividend's own year even when it was taken in another (Rules 128(1), 76(1)).
    """
    if income.foreign_tax is None or income.foreign_tax.residency != "yes":
        return None
    form = "Form 44" if uses_2025_act(income.fy) else "Form 67"
    groups: dict[tuple[str, str, str], list[tuple[str | None, Decimal, Decimal | None, Decimal | None, Decimal | None]]] = defaultdict(list)
    left_out: list[str] = []
    # Once for each share, currency and day, however many payments wait for that rate.
    missing_rates: set[tuple[str, str, date]] = set()
    # A payment to correct belongs with an unknown one of the same share's others.
    to_correct = {ev.instrument_id for ev in income.events if ev.amount_request is not None}
    unsure: set[tuple[str, str, str]] = set()
    for ev in income.events:
        if ev.currency == "INR":
            continue
        if ev.amount_request is not None:
            left_out.append(
                f"{event_type_label(ev.event_type)} of {ev.instrument_name} on "
                f"{ev.trade_date.isoformat()}: {ev.amount_request}"
            )
            continue
        if ev.foreign is None:
            left_out.append(
                f"{event_type_label(ev.event_type)} of {ev.instrument_name} on "
                f"{ev.trade_date.isoformat()}: add it by hand."
            )
            continue
        assert ev.native_amount is not None
        for day in (ev.foreign.gross_missing_for, ev.foreign.foreign_tax_missing_for):
            if day is not None:
                missing_rates.add((ev.instrument_name, ev.currency, day))
        withheld = ev.foreign_tax_withheld
        status = "not_recorded" if withheld is None else "taxed" if withheld > ZERO else "none"
        country = _country(ev.dividend_tax_country)
        key = ((country or "").casefold(), ev.currency, status)
        if ev.instrument_id in to_correct:
            unsure.add(key)
        groups[key].append(
            (country, ev.native_amount, ev.foreign.gross, withheld, ev.foreign.foreign_tax)
        )
    rows = []
    for key, items in sorted(groups.items(), key=lambda kv: (kv[0][0] == "", kv[0])):
        _folded, currency, status = key
        sure = key not in unsure
        incomes = [i[2] for i in items if i[2] is not None]
        taxes = [i[4] for i in items if i[4] is not None]
        rows.append(
            ForeignTaxRow(
                country=items[0][0],
                currency=currency,
                tax_status=status,
                dividends=len(items),
                native_income=sum((i[1] for i in items), ZERO) if sure else None,
                income=sum(incomes, ZERO) if sure and len(incomes) == len(items) else None,
                native_tax=None
                if status == "not_recorded" or not sure
                else sum((i[3] for i in items if i[3] is not None), ZERO),
                tax=sum(taxes, ZERO) if sure and len(taxes) == len(items) else None,
            )
        )
    known = sum(
        (
            i[4]
            for key, items in groups.items()
            if key not in unsure
            for i in items
            if i[4] is not None
        ),
        ZERO,
    )
    complete = all(r.tax is not None for r in rows) and not left_out
    accountant = None
    if form == "Form 44":
        # See docs/tax-rules.md#schedule-fa-and-foreign-tax-worksheets
        accountant = (
            "needed" if known >= ACCOUNTANT_THRESHOLD else "not_reached" if complete else "unknown"
        )
    return ForeignTaxWorksheet(
        fy=income.fy,
        form=form,
        rows=tuple(rows),
        tax_total=known if complete else None,
        accountant=accountant,
        left_out=tuple(left_out),
        notes=(
            *FOREIGN_TAX_NOTES,
            *(
                f"{name}: {rate_request(currency, day)}"
                for name, currency, day in sorted(missing_rates)
            ),
        ),
    )


# --- The shared Web API and MCP form -------------------------------------------------------------


def _text(value: Decimal | None, places: bool = True) -> str | None:
    if value is None:
        return None
    return f"{to_paisa(value):.2f}" if places else format(value.normalize(), "f")


def _day(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


def _figure_payload(figure: AssetFigure) -> dict[str, object]:
    return {
        "state": figure.state,
        "amount": _text(figure.amount),
        "native": _text(figure.native),
        "on": _day(figure.on),
        "price_date": _day(figure.price_date),
        "rate": _text(figure.rate, places=False),
        "rate_date": _day(figure.rate_date),
    }


def _total_payload(figure: AssetFigure | None) -> dict[str, object] | None:
    return None if figure is None else _figure_payload(figure)


def _payments_payload(payments: Iterable[AssetPayment]) -> list[dict[str, object]]:
    return [
        {
            "event_id": p.event_id,
            "date": p.day.isoformat(),
            "native": _text(p.native),
            "own_day_amount": _text(p.own_day_amount),
            "own_day_rate": _text(p.own_day_rate, places=False),
            "own_day_rate_date": _day(p.own_day_rate_date),
        }
        for p in payments
    ]


def _assets_payload(sheet: ForeignAssetsWorksheet) -> dict[str, object]:
    return {
        "start": sheet.start.isoformat(),
        "end": sheet.end.isoformat(),
        "residency": sheet.residency,
        "year_over": sheet.year_over,
        "year_confirmed": sheet.year_confirmed,
        "rows": [
            {
                "row_id": r.row_id,
                "instrument_id": r.instrument_id,
                "instrument_name": mask_pans_in_text(r.instrument_name),
                "ticker": r.ticker,
                "isin": r.isin,
                "isin_country": r.isin_country,
                "kind": r.kind,
                "currency": r.currency,
                "acquired": _day(r.acquired),
                "acquired_as": r.acquired_as,
                "units_first": _text(r.units_first, places=False),
                "units_end": _text(r.units_end, places=False),
                **{
                    column: _figure_payload(getattr(r, column))
                    for column in (FIRST, *_AFTER_FIRST)
                },
                "dividend_payments": _payments_payload(r.dividend_payments),
                "sale_payments": _payments_payload(r.sale_payments),
                "notes": list(r.notes),
            }
            for r in sheet.rows
        ],
        "untied": [
            {
                "instrument_id": u.instrument_id,
                "instrument_name": mask_pans_in_text(u.instrument_name),
                "column": u.column,
                "figure": _figure_payload(u.figure),
                "payments": _payments_payload(u.payments),
                "reason": u.reason,
            }
            for u in sheet.untied
        ],
        "closing_total": _total_payload(sheet.closing_total),
        "dividends_total": _total_payload(sheet.dividends_total),
        "proceeds_total": _total_payload(sheet.proceeds_total),
        "missing": [
            {
                "kind": m.kind,
                "instrument_id": m.instrument_id,
                "instrument_name": mask_pans_in_text(m.instrument_name),
                "columns": list(m.columns),
                "dates": [d.isoformat() for d in m.dates],
                "what_to_do": mask_pans_in_text(m.what_to_do),
            }
            for m in sheet.missing
        ],
        "can_fetch_prices": bool(sheet.price_instrument_ids),
        "disclaimer": sheet.disclaimer,
        "notes": [mask_pans_in_text(item) for item in sheet.notes],
    }


def _tax_payload(sheet: ForeignTaxWorksheet) -> dict[str, object]:
    return {
        "form": sheet.form,
        "rows": [
            {
                "country": None if r.country is None else mask_pans_in_text(r.country),
                "income_type": "Dividend",
                "currency": r.currency,
                "tax_status": r.tax_status,
                "dividends": r.dividends,
                "native_income": _text(r.native_income),
                "income": _text(r.income),
                "native_tax": _text(r.native_tax),
                "tax": _text(r.tax),
            }
            for r in sheet.rows
        ],
        "tax_total": _text(sheet.tax_total),
        "accountant": sheet.accountant,
        "accountant_note": ACCOUNTANT_NOTES[sheet.accountant] if sheet.accountant else None,
        "left_out": [mask_pans_in_text(item) for item in sheet.left_out],
        "disclaimer": sheet.disclaimer,
        "notes": [mask_pans_in_text(item) for item in sheet.notes],
    }


def foreign_worksheets_payload(
    fy: str, assets: ForeignAssetsWorksheet | None, tax: ForeignTaxWorksheet | None
) -> dict[str, object]:
    return {
        "fy": fy,
        "assets": None if assets is None else _assets_payload(assets),
        "tax": None if tax is None else _tax_payload(tax),
    }
