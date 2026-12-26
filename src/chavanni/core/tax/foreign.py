"""Indian tax on foreign company shares and foreign dividends, for one person and tax year.

Every figure here is a best effort and "Not verified": the rules give the exchange-rate date for
income but don't clearly say how to convert what was paid. See
docs/tax-rules.md#foreign-shares-and-dividends
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from chavanni.core.clock import indian_fy
from chavanni.core.fx import SUPPORTED_FX_BASES, FxRateLookup, previous_month_end
from chavanni.core.ledger.engine import fy_bounds, tax_basis_ledger, tax_basis_replay
from chavanni.core.ledger.models import (
    EMPLOYEE_COST_EMPLOYER_VALUE,
    ZERO,
    ClosedLotMatch,
    Instrument,
    Ledger,
    LedgerEvent,
    OpenLot,
    ReplayResult,
    normalize_currency,
)
from chavanni.core.ledger.quality import (
    CUSTOM_ASSET_TAX_UNSUPPORTED,
    FOREIGN_BY_HAND_RULE_ID,
    FOREIGN_KIND_NOT_KNOWN,
    RESIDENCY_NOT_KNOWN,
    fx_missing_reason,
)
from chavanni.core.ledger.reported_sales import (
    LotSale,
    MissingSales,
    ShortSale,
    holdings_in_doubt,
    missing_before,
    missing_reported_sales,
)
from chavanni.core.number_format import format_inr
from chavanni.core.rounding import to_paisa
from chavanni.core.rsu import ESPP_PRICE_PAID_KEY
from chavanni.core.tax.fund_class import company_share_answer
from chavanni.core.tax.rules import BUDGET_2024_CUTOFF, classify_foreign_share

if TYPE_CHECKING:
    from chavanni.core.tax.gains import IncompleteGainRow, RealizedGainRow

FOREIGN_TAX_DISCLAIMER = (
    "Best effort, not verified. Tax rules don't clearly say which exchange rate to use for what "
    "you paid. Chavanni uses the month-end rate before each purchase and sale. The tax pack also "
    "shows the other common method. Ask a chartered accountant which to use."
)

NO_FOREIGN_TAX_CREDIT_NOTE = "No Foreign Tax Credit is worked out."

COST_AT_MARKET_RATE = "market_rate"

_COST_NOTES = {
    COST_AT_MARKET_RATE: (
        "Not verified: the rules don't clearly say which exchange rate to use for what you paid."
    ),
    EMPLOYEE_COST_EMPLOYER_VALUE: (
        "Not verified: the cost is the rupee value your employer used for salary tax."
    ),
}
EMPLOYER_VALUE_NEEDED_NOTE = (
    "Not verified: the cost is the market value on the vest or purchase date at the month-end "
    "rate. Enter the rupee value per share your employer used for salary tax."
)
ETRADE_LOTS_ASSUMPTION = (
    "E*TRADE's own report may name different lots for this sale, so its cost can differ."
)
TRADE_DAY_FIGURES_NOTE = (
    "These rupee figures use the exchange rate on each trade day. They aren't tax figures."
)
SAME_DAY_LOSS_NOTE = (
    "Not verified: these shares were bought and sold on the same day, so this loss is not set off."
)
SAME_DAY_NOTE = "Not verified: this same-day trade counts as a capital gain, not speculation."
OTHER_METHOD_RUPEE_COST_NOTE = "Doesn't apply: an employee share keeps the same rupee cost."
OTHER_METHOD_BONUS_NOTE = "Not worked out: the bonus-stripping rule changed this sale's cost."
OTHER_METHOD_RATE_NOTE = "Not worked out: an exchange rate is missing."

# The employer's rate is for another day than the month-end, so only a clear gap is a mistake.
_BELOW_PRICE_PAID = Decimal("0.9")


@dataclass(frozen=True, slots=True)
class ForeignGainDetail:
    """The foreign-currency side of one worked-out sale, and the same sale by the other method."""

    currency: str
    cost_basis: str  # market_rate | employer_value | month_end_fallback
    # The purchase or vest that gave the cost, to enter the employer's value on.
    origin_event_id: int | None
    # Native figures and the other gain stay unrounded: a slice is a share of whole rupee paise.
    native_cost: Decimal | None  # with purchase fees; None when the cost is a rupee figure
    native_purchase_fees: Decimal | None
    native_sale: Decimal
    native_sale_fees: Decimal
    purchase_rate: Decimal | None
    purchase_rate_date: date | None
    purchase_rate_for: date | None
    sale_rate: Decimal
    sale_rate_date: date
    sale_rate_for: date
    # The whole foreign-currency gain at the sale's rate, with its own term.
    other_gain: Decimal | None
    other_term: str | None
    other_note: str | None
    warning: str | None = None

    @property
    def needs_employer_value(self) -> bool:
        return self.cost_basis not in (COST_AT_MARKET_RATE, EMPLOYEE_COST_EMPLOYER_VALUE)


@dataclass(frozen=True, slots=True)
class OtherMethodTotals:
    """One person's foreign gains by the other method. None when a sale has no such figure."""

    short_gain: Decimal | None
    long_gain: Decimal | None
    # Employee shares keep their rupee cost in both methods.
    employee_sales: int
    # "<share> sold on <date>" of each sale with no figure by this method.
    missing: tuple[str, ...] = ()
    by_hand_sales: int = 0

    @property
    def missing_sales(self) -> int:
        return len(self.missing)

    @property
    def note(self) -> str:
        n = self.missing_sales
        return self._note(f"{n} {_plural(n)}")

    @property
    def note_naming_sales(self) -> str:
        return self._note(", ".join(self.missing))

    def _note(self, missing: str) -> str:
        notes = []
        if self.employee_sales:
            n = self.employee_sales
            notes.append(f"Includes {n} employee share {_plural(n)} at the same rupee cost.")
        if self.missing:
            verb = "has" if self.missing_sales == 1 else "have"
            notes.append(f"Not known: {missing} {verb} no figure by this method.")
        if self.by_hand_sales:
            n = self.by_hand_sales
            notes.append(
                f"Covers worked-out sales only; {n} {_plural(n)} {'is' if n == 1 else 'are'} left to "
                "work out by hand."
            )
        return " ".join(notes)


def _plural(n: int) -> str:
    return "sale" if n == 1 else "sales"


@dataclass(frozen=True, slots=True)
class ForeignTaxStatus:
    """Shown for a person with foreign holdings or income in the year; others never see it."""

    residency: str  # yes | no | unknown
    disclaimer: str = FOREIGN_TAX_DISCLAIMER


def is_foreign_currency(inst: Instrument | None) -> bool:
    return inst is not None and normalize_currency(inst.currency) != "INR"


def is_foreign_company_share(ledger: Ledger, inst: Instrument) -> bool | None:
    """True for a company share, False for an ETF or fund, None when not known.

    A stored kind of "equity" proves nothing: imports use it when a file names no kind. A share
    anyone got from an employer is a company share.
    """
    answer = company_share_answer(inst.metadata)
    if answer is not None:
        return answer
    if inst.effective_kind in ("etf", "mutual_fund"):
        return False
    return True if inst.id in ledger.employer_share_ids else None


def foreign_company_share_status(ledger: Ledger, inst: Instrument | None) -> str | None:
    """`company_share`, `fund` or `unknown` for a holding the question applies to, else None."""
    if inst is None or not is_foreign_currency(inst) or inst.kind != "equity":
        return None
    company = is_foreign_company_share(ledger, inst)
    return "unknown" if company is None else "company_share" if company else "fund"


def foreign_sale_by_hand(
    ledger: Ledger, inst: Instrument, *, pan: str, fy: str, sell_date: date
) -> tuple[str, str, str] | None:
    """`(reason code, note, rule id)` when this foreign sale is not worked out, else None."""
    if inst.effective_kind not in ("equity", "etf", "mutual_fund"):
        return (
            CUSTOM_ASSET_TAX_UNSUPPORTED,
            "The app has no tax rule for custom assets or bonds; work this sale out by hand.",
            "custom_asset_tax_by_hand",
        )
    if sell_date < BUDGET_2024_CUTOFF:
        note = "Foreign shares sold before 23 July 2024 are not worked out; work this sale out by hand."
        return CUSTOM_ASSET_TAX_UNSUPPORTED, note, FOREIGN_BY_HAND_RULE_ID
    company = is_foreign_company_share(ledger, inst)
    if company is False:
        note = "Foreign ETFs and funds are not worked out; work this sale out by hand."
        return CUSTOM_ASSET_TAX_UNSUPPORTED, note, FOREIGN_BY_HAND_RULE_ID
    if company is None:
        note = (
            "Not known whether this is a company share, or an ETF or fund. Answer in Quality, or "
            "work this sale out by hand."
        )
        return FOREIGN_KIND_NOT_KNOWN, note, FOREIGN_BY_HAND_RULE_ID
    resident = ledger.tax_residency.get((pan, fy))
    if resident is None:
        note = (
            f"Answer on the Tax page whether you were resident and ordinarily resident in FY {fy}, "
            "or work this sale out by hand."
        )
        return RESIDENCY_NOT_KNOWN, note, FOREIGN_BY_HAND_RULE_ID
    if not resident:
        note = (
            f"Not resident and ordinarily resident in FY {fy}, so foreign gains are not worked "
            "out; work this sale out by hand."
        )
        return CUSTOM_ASSET_TAX_UNSUPPORTED, note, FOREIGN_BY_HAND_RULE_ID
    return None


def _missing_before_lot(ledger: Ledger, lot: OpenLot, on_date: date) -> object | None:
    """What may already have taken this lot, by the same rules as for a recorded sale."""
    converted = tax_basis_ledger(ledger)
    # Worked out once per ledger; the lots of a page ask for it one by one.
    cached = converted.memo.get("open_lot_doubts")
    if cached is None or cached[0] is not converted.events:
        doubts = holdings_in_doubt(
            ledger, tax_basis_replay(ledger), missing_reported_sales(ledger)
        )
        events = {ev.id: ev for ev in converted.events}
        cached = converted.memo["open_lot_doubts"] = (converted.events, doubts, events)
    _events, doubts, events_by_id = cached
    sale = LotSale(
        lot_id=lot.lot_id,
        origin_event_id=lot.origin_event_id,
        account_id=lot.account_id,
        instrument_id=lot.instrument_id,
        acq_date=lot.acq_date,
        sell_date=on_date,
    )
    return missing_before(sale, doubts, events_by_id)


def foreign_lot_no_term_reason(ledger: Ledger, lot: OpenLot, on_date: date) -> str | None:
    """Why an open foreign lot has no term if sold on this day, by the rules for sales, else None."""
    by_hand = foreign_sale_by_hand(
        ledger,
        ledger.instruments[lot.instrument_id],
        pan=lot.owner_pan or "",
        fy=(fy := indian_fy(on_date)),
        sell_date=on_date,
    )
    if by_hand is None:
        missing = _missing_before_lot(ledger, lot, on_date)
        if missing is not None:
            cause = (
                "Earlier sales may not be recorded"
                if isinstance(missing, MissingSales)
                else "An earlier sale is short"
                if isinstance(missing, ShortSale)
                else "A vest may be missing"
            )
            return f"{cause}, so it isn't known which shares are left. See Quality."
        if lot.split_date is not None and lot.acquired_known:
            terms = {
                classify_foreign_share(
                    acq_date=lot.acq_date, sell_date=on_date, gain=gain, split_date=lot.split_date
                ).term
                for gain in (True, False)
            }
            if len(terms) > 1:
                # A price in rupees can't settle it: a sale is converted at month-end rates.
                when = f"{lot.split_date.day} {lot.split_date:%b %Y}"
                return f"Split on {when}, so the term depends on whether the sale is at a gain."
        return None
    code, note, _rule_id = by_hand
    if code == FOREIGN_KIND_NOT_KNOWN:
        return "Company share or fund? Answer in its Holdings panel."
    if code == RESIDENCY_NOT_KNOWN:
        if not lot.owner_pan:
            return "Set the account's owner in Settings."
        return f"Answer the residency question for FY {fy} on the Tax page."
    return f"{note.partition(';')[0]}."


def rate_request(currency: str, *days: date) -> str:
    """Asks for the rates a figure waits for. Settings takes only some currencies."""
    if currency not in SUPPORTED_FX_BASES:
        return fx_missing_reason(currency, min(days)).detail
    named = " and ".join(day.isoformat() for day in sorted(set(days)))
    return f"Enter the {currency} exchange rate for {named} in Settings."


def employer_value_request(currency: str, rate_date: date | None) -> str:
    """Asks for the employer's value; `rate_date` is the missing rate that would do instead."""
    text = (
        "Enter the full market value per share, in rupees, that your employer used for salary tax."
    )
    if rate_date is None:
        return text
    return f"{text} Or enter the {currency} exchange rate for {rate_date.isoformat()} in Settings."


def cost_note(cost_basis: str) -> str:
    return _COST_NOTES.get(cost_basis, EMPLOYER_VALUE_NEEDED_NOTE)


def is_same_day_market_buy(m: ClosedLotMatch, origin: LedgerEvent | None) -> bool:
    """A lot bought in the market and sold the same day; a vest or ESPP purchase is not one."""
    return (
        m.lot_event_type == "BUY"
        and m.acq_date == m.sell_date
        and (origin is None or origin.employee_cost is None)
    )


def _employer_value_warning(origin: LedgerEvent | None) -> str | None:
    if (
        origin is None
        or origin.employee_cost != EMPLOYEE_COST_EMPLOYER_VALUE
        or origin.event_type != "BUY"
        or origin.fx_rate is None
    ):
        return None
    try:
        paid = Decimal(str(origin.raw_detail.get(ESPP_PRICE_PAID_KEY) or origin.raw_price))
    except InvalidOperation:
        return None
    paid_inr = paid * origin.fx_rate
    if origin.price >= paid_inr * _BELOW_PRICE_PAID:
        return None
    return (
        f"The employer's value ({format_inr(to_paisa(origin.price))} per share) is below the price "
        f"you paid (about {format_inr(to_paisa(paid_inr))}). Enter the full market value per share, "
        "not the discount alone."
    )


def foreign_gain_detail(
    m: ClosedLotMatch, *, currency: str, origin: LedgerEvent | None, sale: LedgerEvent
) -> ForeignGainDetail:
    """The dollar figures behind one tax-basis FIFO slice, and its gain by the other method."""
    if sale.fx_rate is None or sale.fx_date is None or sale.fx_requested_date is None:
        raise ValueError("A worked-out foreign sale needs its exchange rate.")
    cost_basis = (origin.employee_cost if origin is not None else None) or COST_AT_MARKET_RATE
    rupee_cost = m.cost_amount + m.allocated_acq_fees
    employer_valued = cost_basis == EMPLOYEE_COST_EMPLOYER_VALUE
    # A rate is shown only when it turned something into rupees.
    converted = m.allocated_acq_fees if employer_valued else rupee_cost
    purchase = origin if origin is not None and converted != ZERO else None
    purchase_rate = purchase.fx_rate if purchase is not None else None

    def native(rupees: Decimal) -> Decimal | None:
        if rupees == ZERO:
            return ZERO
        return rupees / purchase_rate if purchase_rate is not None else None

    native_cost = None if employer_valued else native(rupee_cost)
    native_sale = m.sale_amount / sale.fx_rate
    native_fees = m.allocated_sell_fees / sale.fx_rate

    other_gain: Decimal | None = None
    other_term: str | None = None
    if cost_basis != COST_AT_MARKET_RATE:
        other_note: str | None = OTHER_METHOD_RUPEE_COST_NOTE
    elif m.bonus_stripping_adjustment > ZERO or m.bonus_stripping_loss_ignored > ZERO:
        other_note = OTHER_METHOD_BONUS_NOTE
    elif native_cost is None:
        other_note = OTHER_METHOD_RATE_NOTE
    else:
        other_note = None
        other_gain = (native_sale - native_fees - native_cost) * sale.fx_rate
        other_term = classify_foreign_share(
            acq_date=m.acq_date,
            sell_date=m.sell_date,
            gain=to_paisa(other_gain) > ZERO,
            split_date=m.split_date,
        ).term
    return ForeignGainDetail(
        currency=currency,
        cost_basis=cost_basis,
        origin_event_id=origin.id if origin is not None else None,
        native_cost=native_cost,
        native_purchase_fees=native(m.allocated_acq_fees),
        native_sale=native_sale,
        native_sale_fees=native_fees,
        purchase_rate=purchase_rate,
        purchase_rate_date=purchase.fx_date if purchase is not None else None,
        purchase_rate_for=purchase.fx_requested_date if purchase is not None else None,
        sale_rate=sale.fx_rate,
        sale_rate_date=sale.fx_date,
        sale_rate_for=sale.fx_requested_date,
        other_gain=other_gain,
        other_term=other_term,
        other_note=other_note,
        warning=_employer_value_warning(origin),
    )


def other_method_totals(
    rows: Iterable[RealizedGainRow], incomplete: Iterable[IncompleteGainRow]
) -> OtherMethodTotals | None:
    """Totals of the person's foreign sales; None when none is due to be worked out.

    An employee share's cost is a rupee figure, so its gain is the same under both methods. A
    held-out loss is not set off in either. A sale with anything missing makes both totals
    unknown; one left to work out by hand is only counted.
    """
    totals = {"STCG": ZERO, "LTCG": ZERO}
    employee: set[int] = set()
    missing: dict[int, str] = {}
    by_hand: set[int] = set()
    seen = False

    def add_missing(r: RealizedGainRow | IncompleteGainRow) -> None:
        missing[r.sell_event_id] = f"{r.instrument_name} sold on {r.sell_date.isoformat()}"

    for r in rows:
        detail = r.foreign
        if detail is None:
            continue
        seen = True
        if r.loss_not_set_off:
            continue
        if detail.cost_basis != COST_AT_MARKET_RATE:
            employee.add(r.sell_event_id)
            totals[r.term] += r.gain
        elif detail.other_gain is None or detail.other_term is None:
            add_missing(r)
        else:
            totals[detail.other_term] += detail.other_gain
    for left_out in incomplete:
        if left_out.incomplete_foreign:
            seen = True
            add_missing(left_out)
        elif left_out.foreign:
            by_hand.add(left_out.sell_event_id)
    if not seen:
        return None
    return OtherMethodTotals(
        short_gain=None if missing else to_paisa(totals["STCG"]),
        long_gain=None if missing else to_paisa(totals["LTCG"]),
        employee_sales=len(employee),
        missing=tuple(missing.values()),
        by_hand_sales=len(by_hand),
    )


def foreign_tax_status(
    ledger: Ledger,
    fy: str,
    pan: str,
    replay: ReplayResult,
    *,
    period: tuple[date, date] | None = None,
    involved: bool = False,
) -> ForeignTaxStatus | None:
    """The residency answer for a person who sold, held or was paid by a foreign asset in the year.

    `period` looks for that in other dates, for a schedule that isn't by tax year.
    `involved` says that the caller already knows of one the ledger doesn't hold.
    """
    if not ledger.has_foreign_currency:
        return None
    start, end = period or fy_bounds(fy)

    def foreign(instrument_id: int) -> bool:
        return is_foreign_currency(ledger.instruments.get(instrument_id))

    def mine(account_id: int) -> bool:
        acc = ledger.accounts.get(account_id)
        return acc is not None and acc.owner_pan == pan

    # An event in the year is a purchase, sale or payment in it; a lot may also be held through it.
    involved = (
        involved
        or any(
            start <= ev.trade_date <= end and foreign(ev.instrument_id) and mine(ev.account_id)
            for ev in ledger.events
        )
        or any(
            lot.owner_pan == pan and lot.acq_date <= end and foreign(lot.instrument_id)
            for lot in replay.open_lots
        )
        or any(
            m.owner_pan == pan
            and m.acq_date <= end
            and m.sell_date >= start
            and foreign(m.instrument_id)
            for m in replay.closed_matches
        )
    )
    if not involved:
        return None
    answer = ledger.tax_residency.get((pan, fy))
    return ForeignTaxStatus("unknown" if answer is None else "yes" if answer else "no")


@dataclass(frozen=True, slots=True)
class ForeignDividend:
    """A foreign dividend in rupees. Each `*_missing_for` names the date a rate is needed for."""

    gross: Decimal | None
    gross_rate: FxRateLookup | None
    gross_missing_for: date | None
    foreign_tax: Decimal | None
    foreign_tax_rate: FxRateLookup | None
    foreign_tax_missing_for: date | None


def payment_correction_request(ev: LedgerEvent) -> str | None:
    """What to correct when a foreign payment's amount can't be used. An amount left blank in a
    file is stored as zero, so zero is never taken as a known nil."""
    amount = to_paisa(ev.raw_amount)
    if amount > ZERO:
        return None
    if amount < ZERO:
        return (
            "This payment is negative. Edit the payment it corrects to the right amount, then "
            "delete this row."
        )
    return "No amount is recorded. Edit this payment to enter it, or delete it if nothing was paid."


def detail_decimal(value: object) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def convert_foreign_dividend(ledger: Ledger, ev: LedgerEvent) -> ForeignDividend:
    """Gross at the month-end before payment, foreign tax at the month-end before the tax.

    The two dates can be in different months, so neither rate ever stands in for the other.
    """

    def rate(day: date) -> tuple[FxRateLookup | None, date | None]:
        wanted = previous_month_end(day)
        fx = ledger.fx_store.tax_lookup(ev.raw_currency, wanted) if ledger.fx_store else None
        return fx, None if fx is not None else wanted

    gross_rate, gross_missing = rate(ev.trade_date)
    withheld = detail_decimal(ev.raw_detail.get("foreign_tax_withheld"))
    tax_rate: FxRateLookup | None = None
    tax_missing: date | None = None
    foreign_tax: Decimal | None = None
    if withheld is not None:
        tax_date = ev.raw_detail.get("dividend_tax_date")
        tax_rate, tax_missing = rate(
            date.fromisoformat(str(tax_date)) if tax_date else ev.trade_date
        )
    if withheld == ZERO:
        # Nil is nil in rupees at any rate.
        foreign_tax, tax_missing = ZERO, None
    elif withheld is not None and tax_rate is not None:
        foreign_tax = to_paisa(withheld * tax_rate.rate)
    return ForeignDividend(
        gross=to_paisa(ev.raw_amount * gross_rate.rate) if gross_rate is not None else None,
        gross_rate=gross_rate,
        gross_missing_for=gross_missing,
        foreign_tax=foreign_tax,
        foreign_tax_rate=tax_rate,
        foreign_tax_missing_for=tax_missing,
    )


def _amount(value: Decimal | None) -> str | None:
    return None if value is None else f"{to_paisa(value):.2f}"


def _rate_payload(
    rate: Decimal | None, published: date | None, needed_for: date | None
) -> dict[str, str | None] | None:
    if needed_for is None:
        return None
    return {
        "rate": None if rate is None else format(rate, "f"),
        "published_on": published.isoformat() if published else None,
        "needed_for": needed_for.isoformat(),
    }


def _lookup_payload(
    fx: FxRateLookup | None, missing_for: date | None
) -> dict[str, str | None] | None:
    if fx is None:
        return _rate_payload(None, None, missing_for)
    return _rate_payload(fx.rate, fx.as_of, fx.requested_date)


def foreign_gain_payload(detail: ForeignGainDetail) -> dict[str, object]:
    """The shared Web API / MCP form of one sale's foreign-currency figures."""
    return {
        "currency": detail.currency,
        "cost_basis": detail.cost_basis,
        "native_cost": _amount(detail.native_cost),
        "native_purchase_fees": _amount(detail.native_purchase_fees),
        "native_sale": _amount(detail.native_sale),
        "native_sale_fees": _amount(detail.native_sale_fees),
        "purchase_rate": _rate_payload(
            detail.purchase_rate, detail.purchase_rate_date, detail.purchase_rate_for
        ),
        "sale_rate": _rate_payload(detail.sale_rate, detail.sale_rate_date, detail.sale_rate_for),
        "other_gain": _amount(detail.other_gain),
        "other_term": detail.other_term,
        "other_note": detail.other_note,
        "needs_employer_value": detail.needs_employer_value,
        "warning": detail.warning,
    }


def other_method_payload(totals: OtherMethodTotals) -> dict[str, object]:
    return {
        "short_gain": _amount(totals.short_gain),
        "long_gain": _amount(totals.long_gain),
        "employee_sales": totals.employee_sales,
        "missing_sales": totals.missing_sales,
        "note": totals.note,
    }


def foreign_dividend_payload(dividend: ForeignDividend) -> dict[str, object]:
    return {
        "gross_rate": _lookup_payload(dividend.gross_rate, dividend.gross_missing_for),
        "foreign_tax": _amount(dividend.foreign_tax),
        "foreign_tax_rate": _lookup_payload(
            dividend.foreign_tax_rate, dividend.foreign_tax_missing_for
        ),
    }
