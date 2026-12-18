"""Realized FIFO capital gains, grandfathering, Schedule 112A CSV export, and tax harvesting."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from chavanni.core.ledger.engine import (
    fy_bounds,
    latest_price,
    replay_lots,
    scheme_class_on,
)
from chavanni.core.ledger.models import (
    HUNDRED,
    ZERO,
    Ledger,
    LedgerEvent,
    PricePoint,
    ReplayResult,
)
from chavanni.core.ledger.quality import (
    COST_UNKNOWN,
    PURCHASE_DATE_UNKNOWN,
    SALE_PRICE_UNKNOWN,
    UNMATCHED_DISPOSAL,
    UNMATCHED_SALE_NOTE,
)
from chavanni.core.tax.fund_class import (
    GUESSED_NOTE,
    SOURCE_AMFI,
    SOURCE_GUESS,
    elss_status,
)
from chavanni.core.tax.rules import (
    GRANDFATHERING_DATE,
    add_months,
    classify_disposal,
    equity_ltcg_exemption,
    grandfathering_applies,
    lot_is_gain,
    ltcg_112a_rate,
    open_lot_term,
)


@dataclass(frozen=True, slots=True)
class RealizedGainRow:
    sell_event_id: int
    lot_id: int
    account_id: int
    account_label: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    scheme_basis: str
    acq_date: date
    sell_date: date
    holding_days: int
    # The date `holding_days` counts from: `acq_date`, or the split date for a gain on split shares.
    holding_from: date
    units: Decimal
    actual_cost: Decimal
    fmv_2018_total: Decimal | None
    grandfathered: bool
    cost_of_acquisition: Decimal
    sale_consideration: Decimal
    transfer_expenses: Decimal
    stt: Decimal
    gain: Decimal
    term: str  # LTCG | STCG | EXEMPT
    section: str  # 112A | 111A | 112 | 50AA | EXEMPT | SLAB
    tax_rate_pct: Decimal | None
    rule_version: str
    # Set when the term rests on a reading the docs mark "not verified": a gold bond treated as
    # listed or not listed, shares that went through a split, or a fund whose tax class is a guess.
    rule_note: str | None = None
    # Who decided `scheme_basis`: user | amfi | guess | kind. A guess is "not verified".
    basis_source: str = SOURCE_AMFI


def _note_with_guess(note: str | None, source: str) -> str | None:
    """Add the "class is a guess" note to a row's own note when its tax class is a guess."""
    if source != SOURCE_GUESS:
        return note
    if note and "class is a guess" in note.lower():
        return note
    return f"{note} {GUESSED_NOTE}" if note else GUESSED_NOTE


SALE_PRICE_NOTE = (
    "Your depository statement shows this as a sale on the exchange but lists no price. Import the "
    "broker's tradebook to record the sale with its real price."
)


# See docs/tax-rules.md#intraday-speculative
SPECULATIVE_RULE_STATUS = "not_verified"
SPECULATIVE_RULE_REF = "docs/tax-rules.md#intraday-speculative"
SPECULATIVE_NOTE = (
    "Not verified: matching same-day buys and sells in the same account before FIFO is not "
    "prescribed by the Income-tax Act, Rules or any circular (docs/tax-rules.md#intraday-speculative). "
    "Speculation income is taxed at slab rates and is not included in the capital-gains tax estimate "
    "because Chavanni does not know your slab. A speculation loss can be set off only against "
    "speculation profit, so it never reduces capital gains."
)


@dataclass(frozen=True, slots=True)
class SpeculativeGainRow:
    """One same-day intraday match in an account (issue #16, not verified).

    ``gain = sale_amount - sale_fees - buy_amount - buy_fees``. STT is split and shown separately,
    never deducted from the gain here (same convention as capital-gains rows). The row is kept out
    of every capital-gains total, tax estimate, 112A headroom, harvesting and Schedule 112A CSV.
    """

    buy_event_id: int
    sell_event_id: int
    account_id: int
    account_label: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    scheme_basis: str
    buy_date: date
    sell_date: date
    units: Decimal
    buy_amount: Decimal
    buy_fees: Decimal
    buy_stt: Decimal
    sale_amount: Decimal
    sale_fees: Decimal
    sale_stt: Decimal
    gain: Decimal
    basis_source: str = SOURCE_AMFI


@dataclass(frozen=True, slots=True)
class IncompleteGainRow:
    """A sale (one FIFO slice or unmatched units) whose gain can't be worked out. It is listed,
    but left out of every total and tax estimate.

    `lot_id` is None when no earlier purchase matched the sale at all. `acq_date`, `section`,
    `term` and `holding_days` are None when the purchase date is unknown; `actual_cost` is None
    when the cost is unknown; `sale_consideration` is None when the sale price is unknown (a
    CDSL market-sale debit, which lists no price).
    """

    sell_event_id: int
    lot_id: int | None
    account_id: int
    account_label: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    scheme_basis: str
    acq_date: date | None
    sell_date: date
    holding_days: int | None
    units: Decimal
    actual_cost: Decimal | None
    sale_consideration: Decimal | None
    transfer_expenses: Decimal
    stt: Decimal
    term: str | None
    section: str | None
    possibly_112a: bool
    reasons: tuple[str, ...]
    note: str | None
    basis_source: str = SOURCE_AMFI

    @property
    def status(self) -> str:
        """`needs_earlier_purchase`, `needs_sale_price`, `needs_cost`, `needs_purchase_date` or
        `needs_cost_and_purchase_date`."""
        if UNMATCHED_DISPOSAL in self.reasons:
            return "needs_earlier_purchase"
        if SALE_PRICE_UNKNOWN in self.reasons:
            return "needs_sale_price"
        cost = COST_UNKNOWN in self.reasons
        when = PURCHASE_DATE_UNKNOWN in self.reasons
        if cost and when:
            return "needs_cost_and_purchase_date"
        return "needs_cost" if cost else "needs_purchase_date"


@dataclass(frozen=True, slots=True)
class GainsReport:
    """Realized gains for one PAN and FY.

    Every total, the 112A headroom and the tax estimate cover all of the PAN's assets. `rows_filter`
    (an asset-type filter such as "stocks") only chooses which disposals are listed in `rows`.
    """

    fy: str
    pan: str
    rows: list[RealizedGainRow]
    stcg_111a_gain: Decimal
    stcg_slab_gain: Decimal
    ltcg_112a_gain: Decimal
    ltcg_112_gain: Decimal
    exempt_gain: Decimal
    ltcg_112a_exemption_limit: Decimal
    ltcg_112a_exemption_used: Decimal
    ltcg_112a_taxable: Decimal
    ltcg_112a_headroom: Decimal
    estimated_stcg_111a_tax: Decimal
    estimated_ltcg_112a_tax: Decimal
    estimated_ltcg_112_tax: Decimal
    rows_filter: str = "all"
    # Sales left out of every total above because a lot's cost or purchase date is unknown.
    # `incomplete_rows` follows `rows_filter`; `excluded_sales_count` counts the whole PAN.
    incomplete_rows: list[IncompleteGainRow] = field(default_factory=list)
    excluded_sales_count: int = 0
    # Same-day speculative/intraday matches (issue #16): separate from all capital-gains figures.
    # `speculative_rows` follows `rows_filter`; `speculative_gain` and `speculative_rows_count`
    # cover the whole PAN.
    speculative_rows: list[SpeculativeGainRow] = field(default_factory=list)
    speculative_gain: Decimal = ZERO
    speculative_rows_count: int = 0
    # Sales in `rows` (the whole PAN, whatever `rows_filter` is) whose tax class is a guess. Their
    # section and rate, and so every total above, are "not verified".
    guessed_class_count: int = 0
    # Set when a sale counted in the totals has a `rule_note`: the tax estimate and the 112A headroom
    # then rest on that reading too. Covers the whole PAN, whatever `rows_filter` lists.
    estimate_note: str | None = None

    @property
    def totals_complete(self) -> bool:
        return self.excluded_sales_count == 0


@dataclass(frozen=True, slots=True)
class HarvestWarning:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class HarvestSuggestion:
    """One option to discuss: sell `units` of the oldest units of one account and instrument.

    The figures come from the app's own replay and realized-gains code with an in-memory sell
    event on `sale_date` at `price`, so recording that sale gives the same result to the paisa.
    `short_term_gain` and `long_term_gain` are signed sums of the sale's rows (one may be a loss
    while the other is a gain); `total_gain` is their sum.
    """

    account_id: int
    account_label: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    scheme_basis: str
    scheme_basis_source: str
    sale_date: date
    price: Decimal
    price_date: date
    sale_amount: Decimal
    units: Decimal
    short_term_gain: Decimal
    long_term_gain: Decimal
    total_gain: Decimal
    warnings: tuple[HarvestWarning, ...] = ()
    rule_notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HarvestLeftOut:
    """A holding or lot left out of suggestions, with why; `unlocks_on` is set for locked ELSS."""

    account_id: int
    account_label: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    reason_code: str
    reason: str
    units: Decimal
    unlocks_on: date | None = None


HARVEST_OPTION_NOTE = (
    "These are options to discuss with a tax adviser, not advice. Each figure uses Chavanni's "
    "recorded prices and the app's own tax calculation, and leaves out costs it does not know "
    "(such as exit load). No chartered accountant or other tax professional has reviewed them."
)
HARVEST_PRICE_MAX_AGE_DAYS = 30
HEADROOM_UNKNOWN_NOTE = (
    "ltcg_112a_headroom is null: some sales need a cost, purchase date or sale price, or an "
    "earlier purchase on record (excluded_sales_count), and each may hold a gain or a loss, so "
    "the Section 112A room left is unknown until they are resolved."
)
_EVALUATION_UNUSABLE_REASON = (
    "The result depends on the fund's tax class, which is a guess (not verified). Set the class "
    "on the holding or wait for the AMFI category before treating this as an option."
)


@dataclass(frozen=True, slots=True)
class TaxHarvestReport:
    """Harvesting options for one PAN and FY, from the same calculation as the Tax page.

    The realized figures and the 112A headroom cover all of the PAN's assets. `rows_filter` only
    chooses which suggestions and left-out entries are listed.
    """

    fy: str
    pan: str
    ltcg_112a_realized: Decimal
    ltcg_112a_limit: Decimal
    ltcg_112a_headroom: Decimal
    stcg_realized: Decimal
    gain_suggestions: list[HarvestSuggestion]
    loss_suggestions: list[HarvestSuggestion]
    left_out: list[HarvestLeftOut]
    rows_filter: str = "all"
    # Sales this FY left out of the realized figures because a cost, purchase date or price is
    # unknown, or there is an unmatched sale. While any are, gain suggestions are withheld.
    excluded_sales_count: int = 0
    # See GainsReport.estimate_note
    estimate_note: str | None = None
    # Set when a loss could not be suggested because there is nothing (of the right term) to
    # offset it against, or the realised gains were already used up.
    loss_offset_note: str | None = None
    option_note: str = HARVEST_OPTION_NOTE
    headroom_note: str | None = None

    @property
    def totals_complete(self) -> bool:
        return self.excluded_sales_count == 0


@dataclass(frozen=True, slots=True)
class _SaleEval:
    """One in-memory hypothetical sale's result, from the same realized_gains code."""

    valid: bool = True
    invalid_reason_code: str | None = None
    invalid_reason: str | None = None
    rows: tuple[RealizedGainRow, ...] = ()
    short_term_gain: Decimal = ZERO
    long_term_gain: Decimal = ZERO
    long_term_112a_gain: Decimal = ZERO
    total_gain: Decimal = ZERO
    has_short_term: bool = False
    bonus_held: bool = False

def _estimate_note(rows: list[RealizedGainRow]) -> str | None:
    """Say what the estimated tax and the tax-free room rest on when a counted sale is not verified.

    One line covers every reason a counted sale is marked not verified: a guessed fund class, split
    shares, or a gold bond treated as not listed. A gold bond sale's note says nothing about splits.
    """
    flagged = [r for r in rows if r.rule_note and r.term != "EXEMPT"]
    if not flagged:
        return None
    sales = {r.sell_event_id for r in flagged}
    guessed = {r.sell_event_id for r in flagged if r.basis_source == SOURCE_GUESS}
    split = {
        r.sell_event_id
        for r in flagged
        if r.sell_event_id not in guessed and "split" in (r.rule_note or "").lower()
    }
    other = sales - guessed - split
    n = len(sales)
    sale_word = "sale" if n == 1 else "sales"
    if guessed and not split and not other:
        return (
            f"Not verified: the estimated tax counts {n} {sale_word} whose fund class is a guess. "
            "A gain uses the class with more tax; a loss after 12 months is counted under section "
            "112. The tax-free room rests on the same reading. (docs/tax-rules.md#fund-classifier)"
        )
    if not guessed and not split:
        return (
            f"Not verified: the estimated tax counts {n} {sale_word} whose holding period no "
            "official source settles (each sale has its own note). With another reading the tax "
            "could be higher, and any tax-free room smaller."
        )
    if not guessed:
        return (
            f"Not verified: the estimated tax counts {n} {sale_word} whose holding period no "
            "official source settles (split shares; each sale has its own note). With another "
            "reading the tax could be higher, and any tax-free room smaller. "
            "(docs/tax-rules.md#corporate-actions-and-transfers)"
        )
    parts: list[str] = []
    if guessed:
        parts.append(f"{len(guessed)} whose fund class is a guess")
    if split:
        parts.append(f"{len(split)} of split shares")
    if other:
        parts.append(f"{len(other)} whose holding period no official source settles")
    return (
        f"Not verified: the estimated tax counts {n} {sale_word} whose term or fund class no "
        f"official source settles: {'; '.join(parts)}. A guessed class uses the class with more "
        "tax at a gain and counts a loss after 12 months under section 112; with another reading "
        "the tax could be higher and any tax-free room smaller (each sale has its own note). "
        "(docs/tax-rules.md#fund-classifier, docs/tax-rules.md#corporate-actions-and-transfers)"
    )

def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"))


def _csv_safe(val: object) -> str:
    s = str(val if val is not None else "")
    if s and (s[0] in ("=", "+", "-", "@", "\t", "\r") or s.lstrip(" ").startswith(("=", "+", "-", "@"))):
        return "'" + s
    return s


def _section_totals(rows: list[RealizedGainRow]) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Net gain per bucket: (111A STCG, slab STCG incl. 50AA, 112A LTCG, 112 LTCG)."""
    stcg_111a = sum((r.gain for r in rows if r.section == "111A"), ZERO)
    stcg_slab = sum((r.gain for r in rows if r.section in ("50AA", "SLAB")), ZERO)
    ltcg_112a = sum((r.gain for r in rows if r.section == "112A"), ZERO)
    ltcg_112 = sum((r.gain for r in rows if r.section == "112"), ZERO)
    return stcg_111a, stcg_slab, ltcg_112a, ltcg_112


# Capital-loss set-off. The Act does not say in what order a loss goes against gains taxed at
# different rates, so the order is an assumption and is labelled "not verified".
# See docs/tax-rules.md#loss-set-off
LOSS_SET_OFF_RULE_STATUS = "not_verified"
LOSS_SET_OFF_RULE_REF = "docs/tax-rules.md#loss-set-off"
LOSS_SET_OFF_NOTE = (
    "Not verified: the Act doesn't say which gains a loss goes against first when they are taxed at "
    "different rates. Short-term results taxed at the same rate are netted first, and so are "
    "long-term ones, as in Form ITR-2. Each net loss then goes against the lowest-taxed eligible "
    "gains first (a long-term loss can't go against short-term gains): equity LTCG (112A), then "
    "lower rates before higher ones, and slab-rate gains last. The tax on filing may be lower "
    "(docs/tax-rules.md#loss-set-off)."
)

_SHORT_TERM = ("111A", "SLAB")
_LONG_TERM = ("112A", "112")
# Which set-off bucket a row's section belongs to. Exempt rows take no part.
_BUCKET = {"111A": "111A", "112A": "112A", "112": "112", "SLAB": "SLAB", "50AA": "SLAB"}
_Group = tuple[str, Decimal | None]  # (bucket, rate_pct); slab gains have no rate


@dataclass(frozen=True, slots=True)
class SetOff:
    """Result of setting the year's losses off against its gains (not rounded)."""

    tax_111a: Decimal
    tax_112a: Decimal
    tax_112: Decimal
    ltcg_112a_after_losses: Decimal  # the 112A gain the exemption is applied to
    # Slab-rate gain left after losses, in the loss order that leaves more of it. Its tax isn't in
    # the estimate (the slab is unknown), so the headroom checks it separately.
    slab_left: Decimal

    @property
    def total_tax(self) -> Decimal:
        return self.tax_111a + self.tax_112a + self.tax_112


def _raw_groups(rows: list[RealizedGainRow]) -> dict[_Group, Decimal]:
    groups: dict[_Group, Decimal] = defaultdict(Decimal)
    for r in rows:
        bucket = _BUCKET.get(r.section)
        if bucket is not None:
            groups[(bucket, None if bucket == "SLAB" else r.tax_rate_pct)] += r.gain
    return groups


def _gain_groups(rows: list[RealizedGainRow]) -> dict[_Group, Decimal]:
    """Net gain per (bucket, rate), netted as Schedule CG of Form ITR-2 does. Negative is a loss.

    The form adds up gains and losses of the same term and rate before any set-off between rates.
    Sections 112 and 112A share one such group when their rate is the same (12.5%).
    """
    return _net_same_rate_ltcg(_raw_groups(rows))


def _net_same_rate_ltcg(groups: Mapping[_Group, Decimal]) -> dict[_Group, Decimal]:
    """Net a 112A result with a 112 result of the opposite sign at the same rate."""
    out = defaultdict(Decimal, groups)
    for bucket, rate in groups:
        a, b = out[("112A", rate)], out[("112", rate)]
        if bucket == "112A" and (a > ZERO) != (b > ZERO):
            used = min(abs(a), abs(b))
            out[("112A", rate)] -= used if a > ZERO else -used
            out[("112", rate)] -= used if b > ZERO else -used
    return out


def _set_off(groups: dict[_Group, Decimal], limit: Decimal) -> SetOff:
    """The one place that holds the order in which losses are set off. Not verified.

    `groups` are already netted within each rate (`_gain_groups`). Each net loss then goes against
    the lowest-taxed eligible gain first. The order of the gains:

    1. 112A gains, lower rate first. The exemption comes after the losses. A loss against the
       112A gain saves the 112A rate on the part above the exemption and nothing on the part the
       exemption covers, and that covered part is the last part a loss reaches. Once the taxed
       part is used up, the rest of the 112A gain is taxed at zero, so the whole 112A gain is the
       lowest-taxed (its rate is no higher than any other rate in the rule table).
    2. 112 and 111A gains by rate, lowest first (long-term before short-term at the same rate).
    3. Slab-rate gains, taxed at the highest slab, last.

    A short-term loss (111A or slab) can use any gain, a long-term loss (112 or 112A) only
    long-term gains, so which kind goes first can change the result: a short-term loss that takes
    the lowest-taxed long-term gain can leave a long-term loss with nothing to use, and a
    long-term loss that goes first can push a short-term loss onto a cheaper gain than it would
    take otherwise. Both orders are tried and the one with more tax is used, so the estimate is
    never lower than either (and, checked by brute force on small cases, never lower than any
    mix of the two). Losses come before the 112A exemption.
    """
    short_loss = sum((-g for (b, _), g in groups.items() if g < 0 and b in _SHORT_TERM), ZERO)
    long_loss = sum((-g for (b, _), g in groups.items() if g < 0 and b in _LONG_TERM), ZERO)
    infinity = Decimal("Infinity")
    pools = sorted(
        ((b, rate) for (b, rate), g in groups.items() if g > 0),
        key=lambda p: (p[0] != "112A", infinity if p[1] is None else p[1], p[0] not in _LONG_TERM),
    )

    def run(losses: list[tuple[Decimal, tuple[str, ...]]]) -> SetOff:
        left = {p: groups[p] for p in pools}
        for loss, buckets in losses:
            for pool in pools:
                if pool[0] in buckets and loss > ZERO:
                    used = min(loss, left[pool])
                    left[pool] -= used
                    loss -= used

        def tax(bucket: str) -> Decimal:
            return sum((g * rate / HUNDRED for (b, rate), g in left.items() if b == bucket and rate), ZERO)

        # The 112A exemption takes the lowest-rate gain first, so the dearer gain stays taxed.
        exemption = max(ZERO, limit)
        tax_112a = after_losses = ZERO
        for pool in (p for p in pools if p[0] == "112A"):
            covered = min(exemption, left[pool])
            exemption -= covered
            after_losses += left[pool]
            tax_112a += (left[pool] - covered) * (pool[1] or ZERO) / HUNDRED
        slab_left = sum((g for (b, _), g in left.items() if b == "SLAB"), ZERO)
        return SetOff(tax("111A"), tax_112a, tax("112"), after_losses, slab_left)

    anything = (*_SHORT_TERM, *_LONG_TERM)
    short_first = run([(short_loss, anything), (long_loss, _LONG_TERM)])
    long_first = run([(long_loss, _LONG_TERM), (short_loss, anything)])

    result = long_first if long_first.total_tax > short_first.total_tax else short_first
    return replace(result, slab_left=max(short_first.slab_left, long_first.slab_left))


def set_off_losses(rows: list[RealizedGainRow], limit: Decimal) -> SetOff:
    """Set the losses of `rows` off against their gains and apply the 112A exemption `limit`."""
    return _set_off(_gain_groups(rows), limit)


def estimate_capital_gains_tax(
    rows: list[RealizedGainRow], limit: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """Estimated tax `(111A, 112A, 112)` after loss set-off and the 112A exemption `limit`."""
    so = set_off_losses(rows, limit)
    return _q2(so.tax_111a), _q2(so.tax_112a), _q2(so.tax_112)


def ltcg_112a_headroom(rows: list[RealizedGainRow], limit: Decimal, rate_pct: Decimal) -> Decimal:
    """Most new 112A gain, taxed at `rate_pct`, that can be realized without more tax.

    "More tax" is a higher estimate, or more slab-rate gain left after losses: its tax isn't in the
    estimate, but a new gain that takes a loss away from it still costs the user money.

    It is found from `_set_off` itself, so it cannot disagree with the estimate: adding a 112A gain
    never lowers the tax and, past the headroom, raises it. New 112A gains go first in the set-off
    order, so they also take losses from other gains; the headroom stops where that raises the tax.
    """
    # See docs/tax-rules.md#section-112a-exemption and docs/tax-rules.md#loss-set-off
    raw = _raw_groups(rows)
    base = _set_off(_net_same_rate_ltcg(raw), limit)
    losses = sum((-g for g in raw.values() if g < 0), ZERO)
    new_group: _Group = ("112A", rate_pct)

    def tax_unchanged(paise: int) -> bool:
        more = defaultdict(Decimal, raw)
        more[new_group] += Decimal(paise) / 100
        so = _set_off(_net_same_rate_ltcg(more), limit)
        return so.total_tax <= base.total_tax and so.slab_left <= base.slab_left

    # Above the exemption plus every loss, the new gain is taxed whatever the set-off does.
    low, high = 0, int((max(ZERO, limit) + losses) * 100) + 100
    while low < high:
        mid = (low + high + 1) // 2
        if tax_unchanged(mid):
            low = mid
        else:
            high = mid - 1
    return Decimal(low) / 100


def realized_gains(
    ledger: Ledger,
    fy: str,
    pan: str,
    replay: ReplayResult | None = None,
    *,
    bucket: str | None = None,
) -> GainsReport:
    """Compute per-PAN realized FIFO capital gains for an Indian financial year.

    The 112A exemption and loss set-off apply across all of a PAN's assets, so the totals, headroom
    and tax estimate always use every disposal. `bucket` only filters the rows returned in `rows`.
    """
    fy_start, fy_end = fy_bounds(fy)
    rep = replay or replay_lots(ledger)

    # See docs/tax-rules.md#intraday-speculative (issue #16): speculative/intraday matches are
    # reported in their own section and never enter any capital-gains row or total below.
    speculative_all: list[SpeculativeGainRow] = []
    for sm in rep.speculative_matches:
        if sm.owner_pan != pan:
            continue
        if sm.trade_date < fy_start or sm.trade_date > fy_end:
            continue
        inst = ledger.instruments[sm.instrument_id]
        acc = ledger.accounts[sm.account_id]
        spec_class = scheme_class_on(ledger, sm.instrument_id, sm.trade_date)
        speculative_all.append(
            SpeculativeGainRow(
                buy_event_id=sm.buy_event_id,
                sell_event_id=sm.sell_event_id,
                account_id=sm.account_id,
                account_label=f"{acc.institution} · {acc.external_id}",
                instrument_id=sm.instrument_id,
                instrument_name=inst.name,
                isin=inst.isin,
                kind=inst.kind,
                scheme_basis=spec_class.basis,
                basis_source=spec_class.source,
                buy_date=sm.trade_date,
                sell_date=sm.trade_date,
                units=sm.units,
                buy_amount=_q2(sm.buy_amount),
                buy_fees=_q2(sm.buy_fees),
                buy_stt=_q2(sm.buy_stt),
                sale_amount=_q2(sm.sale_amount),
                sale_fees=_q2(sm.sale_fees),
                sale_stt=_q2(sm.sale_stt),
                gain=_q2(sm.sale_amount - sm.sale_fees - sm.buy_amount - sm.buy_fees),
            )
        )
    speculative_all.sort(
        key=lambda r: (r.sell_date, r.sell_event_id, r.buy_event_id, r.instrument_id)
    )
    speculative_gain = sum((r.gain for r in speculative_all), ZERO)

    rows: list[RealizedGainRow] = []
    incomplete: list[IncompleteGainRow] = []
    for m in rep.closed_matches:
        if m.owner_pan != pan:
            continue
        if m.sell_date < fy_start or m.sell_date > fy_end:
            continue
        # Transfers between own demats & Section 47(xviii) MF mergers are non-taxable
        # See docs/tax-rules.md#corporate-actions-and-transfers
        if m.sell_event_type in ("TRANSFER_OUT", "SWITCH_OUT_MERGER") and m.sale_price_known:
            continue

        inst = ledger.instruments[m.instrument_id]
        acc = ledger.accounts[m.account_id]
        cls = scheme_class_on(ledger, m.instrument_id, m.sell_date)
        basis = cls.basis

        if not m.sale_price_known:
            # A depository "market sale" debit: a taxable sale, but the statement gives no price.
            # Never treat it as a transfer and never work out a gain: list it, out of the totals.
            incomplete.append(
                IncompleteGainRow(
                    sell_event_id=m.sell_event_id,
                    lot_id=m.lot_id,
                    account_id=m.account_id,
                    account_label=f"{acc.institution} · {acc.external_id}",
                    instrument_id=m.instrument_id,
                    instrument_name=inst.name,
                    isin=inst.isin,
                    kind=inst.kind,
                    scheme_basis=basis,
                    basis_source=cls.source,
                    acq_date=m.acq_date if m.acquired_known else None,
                    sell_date=m.sell_date,
                    holding_days=None,
                    units=m.units,
                    actual_cost=_q2(m.cost_amount + m.allocated_acq_fees) if m.cost_known else None,
                    sale_consideration=None,
                    transfer_expenses=_q2(m.allocated_sell_fees),
                    stt=_q2(m.stt),
                    term=None,
                    section=None,
                    possibly_112a=basis == "equity_oriented",
                    reasons=tuple(
                        r
                        for r, missing in (
                            (SALE_PRICE_UNKNOWN, True),
                            (COST_UNKNOWN, not m.cost_known),
                            (PURCHASE_DATE_UNKNOWN, not m.acquired_known),
                        )
                        if missing
                    ),
                    note=SALE_PRICE_NOTE,
                )
            )
            continue

        if not (m.cost_known and m.acquired_known):
            # See core/ledger/quality.py: never work out a gain or tax class from a made-up
            # cost or date. The sale stays visible and out of the totals.
            # A split lot's term depends on whether the sale is a gain or a loss. With the cost or the
            # date unknown that is not known, so no term is shown (docs/tax-rules.md, decision 1, #68).
            needs_gain = m.split_date is not None or (
                cls.guessed and m.acquired_known and m.sell_date > add_months(m.acq_date, 12)
            )
            known_decision = (
                classify_disposal(
                    kind=inst.effective_kind,
                    scheme_basis=basis,
                    acq_date=m.acq_date,
                    sell_date=m.sell_date,
                    sell_event_type=m.sell_event_type,
                    lot_event_type=m.lot_event_type,
                    guessed=cls.guessed,
                )
                if m.acquired_known and not needs_gain
                else None
            )
            reasons = tuple(
                r
                for r, missing in ((COST_UNKNOWN, not m.cost_known), (PURCHASE_DATE_UNKNOWN, not m.acquired_known))
                if missing
            )
            incomplete.append(
                IncompleteGainRow(
                    sell_event_id=m.sell_event_id,
                    lot_id=m.lot_id,
                    account_id=m.account_id,
                    account_label=f"{acc.institution} · {acc.external_id}",
                    instrument_id=m.instrument_id,
                    instrument_name=inst.name,
                    isin=inst.isin,
                    kind=inst.kind,
                    scheme_basis=basis,
                    basis_source=cls.source,
                    acq_date=m.acq_date if m.acquired_known else None,
                    sell_date=m.sell_date,
                    holding_days=known_decision.holding_days if known_decision else None,
                    units=m.units,
                    actual_cost=_q2(m.cost_amount + m.allocated_acq_fees) if m.cost_known else None,
                    sale_consideration=_q2(m.sale_amount),
                    transfer_expenses=_q2(m.allocated_sell_fees),
                    stt=_q2(m.stt),
                    term=known_decision.term if known_decision else None,
                    section=known_decision.section if known_decision else None,
                    possibly_112a=(
                        known_decision.section == "112A"
                        if known_decision
                        else basis == "equity_oriented"
                    ),
                    reasons=reasons,
                    note=m.quality_note,
                )
            )
            continue

        actual_cost = m.cost_amount + m.allocated_acq_fees
        cost_of_acq = actual_cost
        fmv_total: Decimal | None = None
        grandfathered = False

        # Split shares: is this row a gain? (docs/tax-rules.md#corporate-actions-and-transfers,
        # decision 1.) The gain decides the date, and the date decides whether the 31-Jan-2018
        # value applies, so the gain is worked out from the actual cost alone, never from the
        # value: otherwise the rule would go round in a circle. It does not need the value: a lot
        # split after 31 Jan 2018 gets none at a gain or a loss (`grandfathering_applies`), and one
        # split before it counts as acquired before it either way. A gain counts from the split
        # date, anything else from the original date.
        is_gain = (
            lot_is_gain(sale=m.sale_amount, sell_costs=m.allocated_sell_fees, cost=actual_cost)
            if m.split_date is not None or cls.guessed
            else None
        )
        decision = classify_disposal(
            kind=inst.effective_kind,
            scheme_basis=basis,
            acq_date=m.acq_date,
            sell_date=m.sell_date,
            sell_event_type=m.sell_event_type,
            lot_event_type=m.lot_event_type,
            split_date=m.split_date,
            gain=is_gain,
            guessed=cls.guessed,
        )

        # 31-Jan-2018 grandfathering applies to LTCG under 112A for acquisitions <= 31 Jan 2018.
        # Shares split after that date get no value, at a gain or a loss.
        # See docs/tax-rules.md#grandfathering-31-jan-2018
        if (
            decision.section == "112A"
            and grandfathering_applies(m.acq_date, m.split_date)
            and m.instrument_id in ledger.nav_2018
        ):
            fmv_total = ledger.nav_2018[m.instrument_id] * m.units
            deemed = max(actual_cost, min(fmv_total, m.sale_amount))
            if deemed > actual_cost:
                grandfathered = True
            cost_of_acq = deemed

        sale_q = _q2(m.sale_amount)
        sell_fee_q = _q2(m.allocated_sell_fees)
        cost_q = _q2(cost_of_acq)
        gain_q = sale_q - sell_fee_q - cost_q
        rows.append(
            RealizedGainRow(
                sell_event_id=m.sell_event_id,
                lot_id=m.lot_id,
                account_id=m.account_id,
                account_label=f"{acc.institution} · {acc.external_id}",
                instrument_id=m.instrument_id,
                instrument_name=inst.name,
                isin=inst.isin,
                kind=inst.kind,
                scheme_basis=basis,
                basis_source=cls.source,
                acq_date=m.acq_date,
                sell_date=m.sell_date,
                holding_days=decision.holding_days,
                holding_from=decision.holding_from,
                units=m.units,
                actual_cost=_q2(actual_cost),
                fmv_2018_total=_q2(fmv_total) if fmv_total is not None else None,
                grandfathered=grandfathered,
                cost_of_acquisition=cost_q,
                sale_consideration=sale_q,
                transfer_expenses=sell_fee_q,
                stt=_q2(m.stt),
                gain=gain_q,
                term=decision.term,
                section=decision.section,
                tax_rate_pct=decision.rate_pct,
                rule_version=decision.rule_version,
                rule_note=_note_with_guess(decision.not_verified_note, cls.source),
            )
        )

    # Taxable disposals with no matching purchase on or before their date (issue #15): list the
    # unmatched units as incomplete, never invent a cost or count them as a zero-cost sale.
    for ud in rep.unmatched_disposals:
        if not ud.taxable:
            continue
        acc = ledger.accounts.get(ud.account_id)
        if acc is None or acc.owner_pan != pan:
            continue
        if ud.date < fy_start or ud.date > fy_end:
            continue
        inst = ledger.instruments[ud.instrument_id]
        ud_class = scheme_class_on(ledger, ud.instrument_id, ud.date)
        basis = ud_class.basis
        sale_consideration: Decimal | None = None
        transfer_expenses = ZERO
        stt = ZERO
        if ud.sale_price_known:
            # Use the conserved remainders recorded by the replay; never recompute from the source
            # event or the earlier slices lose their paise rounding difference (issue #16).
            sale_consideration = _q2(ud.sale_amount)
            transfer_expenses = _q2(ud.sell_fees)
            stt = _q2(ud.stt)
        reasons = [UNMATCHED_DISPOSAL]
        if not ud.sale_price_known:
            reasons.append(SALE_PRICE_UNKNOWN)
        incomplete.append(
            IncompleteGainRow(
                sell_event_id=ud.event_id,
                lot_id=None,
                account_id=ud.account_id,
                account_label=f"{acc.institution} · {acc.external_id}",
                instrument_id=ud.instrument_id,
                instrument_name=inst.name,
                isin=inst.isin,
                kind=inst.kind,
                scheme_basis=basis,
                basis_source=ud_class.source,
                acq_date=None,
                sell_date=ud.date,
                holding_days=None,
                units=ud.units,
                actual_cost=None,
                sale_consideration=sale_consideration,
                transfer_expenses=transfer_expenses,
                stt=stt,
                term=None,
                section=None,
                possibly_112a=basis == "equity_oriented",
                reasons=tuple(reasons),
                note=UNMATCHED_SALE_NOTE,
            )
        )

    rows.sort(key=lambda r: (r.sell_date, r.sell_event_id, r.lot_id))

    stcg_111a, stcg_slab, ltcg_112a, ltcg_112 = _section_totals(rows)
    exempt = sum((r.gain for r in rows if r.term == "EXEMPT"), ZERO)

    # Loss set-off and the 112A exemption: one function holds the order (the headroom and the
    # estimate both use it). See docs/tax-rules.md#loss-set-off and docs/tax-rules.md#section-112a-exemption
    limit = equity_ltcg_exemption(fy)
    so = set_off_losses(rows, limit)
    exemption_used = min(so.ltcg_112a_after_losses, limit)
    taxable_112a = so.ltcg_112a_after_losses - exemption_used
    headroom = ltcg_112a_headroom(rows, limit, ltcg_112a_rate(fy))
    est_stcg_111a, est_ltcg_112a, est_ltcg_112 = (_q2(so.tax_111a), _q2(so.tax_112a), _q2(so.tax_112))

    listed = [r for r in rows if ledger.instruments[r.instrument_id].matches_bucket(bucket)]
    listed_speculative = [
        r for r in speculative_all if ledger.instruments[r.instrument_id].matches_bucket(bucket)
    ]
    incomplete.sort(
        key=lambda r: (r.sell_date, r.sell_event_id, r.lot_id is None, r.lot_id or 0)
    )
    listed_incomplete = [
        r for r in incomplete if ledger.instruments[r.instrument_id].matches_bucket(bucket)
    ]

    return GainsReport(
        fy=fy,
        pan=pan,
        rows=listed,
        stcg_111a_gain=_q2(stcg_111a),
        stcg_slab_gain=_q2(stcg_slab),
        ltcg_112a_gain=_q2(ltcg_112a),
        ltcg_112_gain=_q2(ltcg_112),
        exempt_gain=_q2(exempt),
        ltcg_112a_exemption_limit=limit,
        ltcg_112a_exemption_used=_q2(exemption_used),
        ltcg_112a_taxable=_q2(taxable_112a),
        ltcg_112a_headroom=_q2(headroom),
        estimated_stcg_111a_tax=est_stcg_111a,
        estimated_ltcg_112a_tax=est_ltcg_112a,
        estimated_ltcg_112_tax=est_ltcg_112,
        rows_filter=bucket or "all",
        incomplete_rows=listed_incomplete,
        excluded_sales_count=len({r.sell_event_id for r in incomplete}),
        speculative_rows=listed_speculative,
        speculative_gain=_q2(speculative_gain),
        speculative_rows_count=len(speculative_all),
        guessed_class_count=sum(1 for r in rows if r.basis_source == SOURCE_GUESS),
        estimate_note=_estimate_note(rows),
    )


_GUESSED_STATUS = " - tax class guessed, not verified"

_STATUS_LABELS = {
    "needs_earlier_purchase": "Needs earlier purchase",
    "needs_sale_price": "Needs sale price",
    "needs_cost": "Needs cost",
    "needs_purchase_date": "Needs purchase date",
    "needs_cost_and_purchase_date": "Needs cost and purchase date",
}


def export_schedule_112a_csv(report: GainsReport) -> str:
    """Export Section 112A rows into ITR Schedule 112A compatible CSV.

    Sales that may belong in Schedule 112A but whose cost or purchase date is unknown are listed
    after the complete rows with empty cost and gain cells, and the Status column says what is
    missing. They are not part of any total.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "PAN",
            "FY",
            "Share/Unit Acquired",
            "ISIN Code",
            "Name of Share/Unit",
            "No. of Shares/Units",
            "Sale Price per Share/Unit",
            "Full Value of Consideration",
            "Cost of Acquisition (without indexation)",
            "Cost of Acquisition (Actual)",
            "FMV on 31-Jan-2018 (Total)",
            "Grandfathered",
            "Acquisition Date",
            "Sale Date",
            "Expenditure Wholly & Exclusively",
            "Total Deductions",
            "Balance (Capital Gain)",
            "Lot ID",
            "Sell Event ID",
            "Rule Version",
            "Status",
        ]
    )

    for r in report.rows:
        if r.section != "112A":
            continue
        # A gain on split shares counts as acquired on the split date (docs/tax-rules.md, #68).
        acquired_tag = (
            "On or before 31st Jan 2018" if r.holding_from <= GRANDFATHERING_DATE else "After 31st Jan 2018"
        )
        sale_per_unit = (r.sale_consideration / r.units).quantize(Decimal("0.0001")) if r.units else ZERO
        total_deductions = r.cost_of_acquisition + r.transfer_expenses
        writer.writerow(
            [
                _csv_safe(report.pan),
                _csv_safe(report.fy),
                acquired_tag,
                _csv_safe(r.isin or ""),
                _csv_safe(r.instrument_name),
                f"{r.units:.4f}",
                f"{sale_per_unit:.4f}",
                f"{r.sale_consideration:.2f}",
                f"{r.cost_of_acquisition:.2f}",
                f"{r.actual_cost:.2f}",
                f"{r.fmv_2018_total:.2f}" if r.fmv_2018_total is not None else "",
                "YES" if r.grandfathered else "NO",
                r.holding_from.isoformat(),
                r.sell_date.isoformat(),
                f"{r.transfer_expenses:.2f}",
                f"{total_deductions:.2f}",
                f"{r.gain:.2f}",
                r.lot_id,
                r.sell_event_id,
                _csv_safe(r.rule_version),
                (
                    "Complete" + _GUESSED_STATUS
                    if r.basis_source == SOURCE_GUESS
                    else ("Complete, not verified" if r.rule_note is not None else "Complete")
                ),
            ]
        )

    for ir in report.incomplete_rows:
        if not ir.possibly_112a:
            continue
        if ir.acq_date is None:
            acquired_tag = "Unknown"
        elif ir.acq_date <= GRANDFATHERING_DATE:
            acquired_tag = "On or before 31st Jan 2018"
        else:
            acquired_tag = "After 31st Jan 2018"
        sale_per_unit = (
            (ir.sale_consideration / ir.units).quantize(Decimal("0.0001"))
            if ir.units and ir.sale_consideration is not None
            else None
        )
        writer.writerow(
            [
                _csv_safe(report.pan),
                _csv_safe(report.fy),
                acquired_tag,
                _csv_safe(ir.isin or ""),
                _csv_safe(ir.instrument_name),
                f"{ir.units:.4f}",
                f"{sale_per_unit:.4f}" if sale_per_unit is not None else "",
                f"{ir.sale_consideration:.2f}" if ir.sale_consideration is not None else "",
                "",
                f"{ir.actual_cost:.2f}" if ir.actual_cost is not None else "",
                "",
                "",
                ir.acq_date.isoformat() if ir.acq_date else "",
                ir.sell_date.isoformat(),
                f"{ir.transfer_expenses:.2f}",
                "",
                "",
                ir.lot_id if ir.lot_id is not None else "",
                ir.sell_event_id,
                "",
                _STATUS_LABELS[ir.status] + (_GUESSED_STATUS if ir.basis_source == SOURCE_GUESS else ""),
            ]
        )

    return buf.getvalue()


def harvest_decimal_text(value: Decimal, min_places: int) -> str:
    """Exact decimal text with at least `min_places` decimals, shared by API and MCP."""
    if value == ZERO:
        value = ZERO
    text = format(value, "f")
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    int_part, dot, frac = text.partition(".")
    if not dot:
        frac = ""
    if len(frac) < min_places:
        frac = frac.ljust(min_places, "0")
    else:
        trimmed = frac.rstrip("0")
        frac = trimmed if len(trimmed) >= min_places else frac[:min_places]
    return f"{sign}{int_part}.{frac}"


def _step_for(kind: str) -> Decimal:
    """What can be sold: whole units for shares and ETFs, statement decimals for fund units."""
    return Decimal("0.001") if kind == "mutual_fund" else Decimal("1")


def _floor_to_step(units: Decimal, step: Decimal) -> Decimal:
    if units <= ZERO:
        return ZERO
    return (units / step).to_integral_value(rounding=ROUND_FLOOR) * step


def _harvest_price(
    ledger: Ledger, instrument_id: int, eval_date: date
) -> tuple[PricePoint | None, str | None, str | None]:
    """The price to use, or why it cannot be used (unknown or stale)."""
    pt = latest_price(ledger, instrument_id, eval_date)
    if pt is not None and pt.price > ZERO:
        return pt, None, None
    series = ledger.prices_by_inst.get(instrument_id, ())
    prior: PricePoint | None = None
    for p in series:
        if p.as_of <= eval_date:
            prior = p
        else:
            break
    if prior is None:
        return (
            None,
            "price_unknown",
            f"No price is known on or before {eval_date.isoformat()}, so a sale value and gain "
            "cannot be worked out.",
        )
    if prior.price <= ZERO:
        return (
            None,
            "price_unknown",
            f"The latest price on {prior.as_of.isoformat()} is not greater than zero, so a sale "
            "value and gain cannot be worked out.",
        )
    days = (eval_date - prior.as_of).days
    return (
        None,
        "price_stale",
        f"The latest price is from {prior.as_of.isoformat()}, {days} days before "
        f"{eval_date.isoformat()} (more than {HARVEST_PRICE_MAX_AGE_DAYS} days old), so it is "
        "stale and not used for a suggestion.",
    )


def _harvest_breakpoints(prefix_lots, step: Decimal, max_units: Decimal) -> list[Decimal]:
    """Lot-boundary quantities inside [0, max_units], snapped to the sellable unit step."""
    points = {ZERO, max_units}
    cumulative = ZERO
    for lot in prefix_lots:
        cumulative += lot.remaining_units
        raw = cumulative / step
        lo = raw.to_integral_value(rounding=ROUND_FLOOR) * step
        hi = raw.to_integral_value(rounding=ROUND_CEILING) * step
        for q in (lo, hi):
            if ZERO < q < max_units:
                points.add(q)
    return sorted(points)


def _last_true_step(
    lo: int, hi: int, evaluate_at_step, predicate
) -> int:
    """Largest step index in [lo, hi] whose result satisfies `predicate` (true then false)."""
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if predicate(evaluate_at_step(mid)):
            lo = mid
        else:
            hi = mid - 1
    return lo


def _loss_offset_capacities(rows: list[RealizedGainRow]) -> tuple[Decimal, Decimal]:
    """Gains still available in the FY for new losses: (long-term only, any term).

    Same-rate netting and the documented set-off rule are applied first to the already realised
    gains and losses (issue #61): a long-term loss can use only long-term gains, and an existing
    short-term loss uses the lowest-taxed (long-term) gains first. What remains is the room a new
    loss can offset this year; a loss beyond it would be carried forward, not set off.
    """
    groups = _gain_groups(rows)
    lt_gain = sum(
        (g for (bucket, _rate), g in groups.items() if bucket in _LONG_TERM and g > ZERO), ZERO
    )
    st_gain = sum(
        (g for (bucket, _rate), g in groups.items() if bucket in _SHORT_TERM and g > ZERO), ZERO
    )
    lt_loss = sum(
        (-g for (bucket, _rate), g in groups.items() if bucket in _LONG_TERM and g < ZERO), ZERO
    )
    st_loss = sum(
        (-g for (bucket, _rate), g in groups.items() if bucket in _SHORT_TERM and g < ZERO), ZERO
    )
    lt_after_existing_lt = max(ZERO, lt_gain - lt_loss)
    # Existing short-term loss is set against the remaining lowest-taxed (long-term) gains first.
    lt_remaining = max(ZERO, lt_after_existing_lt - st_loss)
    st_loss_left = max(ZERO, st_loss - lt_after_existing_lt)
    st_remaining = max(ZERO, st_gain - st_loss_left)
    return lt_remaining, lt_remaining + st_remaining


def _bonus_stripping_warning(
    ledger: Ledger,
    instrument_id: int,
    rows: tuple[RealizedGainRow, ...],
    sale_date: date,
    bonus_held: bool,
) -> HarvestWarning | None:
    """Warn about a loss on a purchase near a bonus record date (docs: bonus stripping)."""
    if not bonus_held:
        return None
    actions = [
        ca
        for ca in ledger.corporate_actions.get(instrument_id, ())
        if ca.action_kind == "BONUS"
    ]
    for row in rows:
        if row.gain >= ZERO:
            continue
        for ca in actions:
            if ca.ex_date > sale_date:
                continue
            record = ca.record_date or ca.ex_date
            if (
                add_months(record, -3) <= row.acq_date <= record
                and record <= sale_date <= add_months(record, 9)
            ):
                return HarvestWarning(
                    code="bonus_stripping",
                    message=(
                        "Possible bonus-stripping rule (s.94(8) / s.175(9)): this sale includes a "
                        "loss on units bought within 3 months before a bonus record date (or the "
                        "ex-date where no record date is recorded), and bonus units are still held. "
                        "A loss on such a purchase sold within 9 months after that date can be "
                        "ignored and added to the bonus units' cost; check the dates "
                        "(docs/tax-rules.md#bonus-stripping)."
                    ),
                )
    return None


def _sale_warnings(
    ledger: Ledger,
    instrument,
    rows: tuple[RealizedGainRow, ...],
    sale_date: date,
    *,
    has_short_term: bool,
    total_gain: Decimal,
    bonus_held: bool,
) -> tuple[HarvestWarning, ...]:
    warnings: list[HarvestWarning] = []
    if instrument.effective_kind == "mutual_fund":
        exit_msg = (
            "Exit load is not known: Chavanni has no exit-load data for this fund, so the gain "
            "does not include any exit load."
        )
    else:
        exit_msg = (
            "Exit load is not known for this holding: Chavanni has no exit-load data, so the "
            "gain does not include any exit load."
        )
    warnings.append(HarvestWarning("exit_load_unknown", exit_msg))
    if has_short_term:
        warnings.append(
            HarvestWarning(
                code="short_term_part",
                message=(
                    "Part of this sale is short term, so short-term rules apply to that part "
                    "rather than the Section 112A long-term exemption (docs/tax-rules.md#holding-periods)."
                ),
            )
        )
    if total_gain < ZERO:
        bonus = _bonus_stripping_warning(
            ledger, instrument.id, rows, sale_date, bonus_held
        )
        if bonus is not None:
            warnings.append(bonus)
    return tuple(warnings)


def _evaluate_hypothetical_sale(
    ledger: Ledger,
    fy: str,
    pan: str,
    *,
    account_id: int,
    instrument_id: int,
    qty: Decimal,
    price: Decimal,
    eval_date: date,
    inst_events: list[LedgerEvent],
    next_event_id: int,
) -> _SaleEval:
    """Replay the ledger with one in-memory SELL event and read the same realized-gains rows.

    Nothing is written to SQLite. The mini ledger holds every event, account and corporate action
    of this instrument so FIFO and same-day matching are the app's own, and `realized_gains()` is
    the same code the Tax page uses.
    """
    if qty <= ZERO:
        return _SaleEval()
    sale_event = LedgerEvent(
        id=next_event_id,
        event_type="SELL",
        account_id=account_id,
        instrument_id=instrument_id,
        trade_date=eval_date,
        settle_date=None,
        quantity=qty,
        price=price,
        amount=_q2(qty * price),
        fees=ZERO,
        currency="INR",
        related_event_id=None,
        source_kind="manual",
        import_file_id=None,
        dedup_key="harvest-option",
        occurrence_index=0,
        detail={},
    )
    draft = replace(
        ledger,
        events=[*inst_events, sale_event],
        corporate_actions={
            instrument_id: list(ledger.corporate_actions.get(instrument_id, ()))
        },
        memo=dict(ledger.memo),
    )
    rep = replay_lots(draft, as_of=eval_date)
    if any(
        m.sell_event_id == sale_event.id and m.units > ZERO for m in rep.speculative_matches
    ):
        return _SaleEval(
            valid=False,
            invalid_reason_code="intraday_match",
            invalid_reason=(
                f"A sale on {eval_date.isoformat()} in this account would match a same-day buy as "
                "speculative/intraday, so it is not a capital-gains sale."
            ),
        )
    gains = realized_gains(draft, fy, pan, replay=rep)
    incomplete = any(ir.sell_event_id == sale_event.id for ir in gains.incomplete_rows)
    rows = tuple(r for r in gains.rows if r.sell_event_id == sale_event.id)
    matched_units = sum((r.units for r in rows), ZERO)
    if incomplete or matched_units != qty:
        return _SaleEval(
            valid=False,
            invalid_reason_code="sale_not_matched",
            invalid_reason=(
                "The hypothetical sale could not be matched to known lots for the whole "
                "quantity, so no gain is guessed."
            ),
        )
    if any(r.term == "EXEMPT" for r in rows):
        return _SaleEval(
            valid=False,
            invalid_reason_code="exempt_disposal",
            invalid_reason=(
                "This sale would be exempt from capital gains, so there is no taxable gain or "
                "loss to harvest."
            ),
        )
    short_term = _q2(sum((r.gain for r in rows if r.term == "STCG"), ZERO))
    long_term = _q2(sum((r.gain for r in rows if r.term == "LTCG"), ZERO))
    long_term_112a = _q2(
        sum((r.gain for r in rows if r.term == "LTCG" and r.section == "112A"), ZERO)
    )
    has_short_term = any(r.term == "STCG" for r in rows)
    bonus_held = any(
        lot.account_id == account_id
        and lot.instrument_id == instrument_id
        and lot.event_type == "BONUS"
        and lot.remaining_units > ZERO
        for lot in rep.open_lots
    )
    return _SaleEval(
        rows=rows,
        short_term_gain=short_term,
        long_term_gain=long_term,
        long_term_112a_gain=long_term_112a,
        total_gain=short_term + long_term,
        has_short_term=has_short_term,
        bonus_held=bonus_held,
    )


def _find_gain_quantity(
    evaluate,
    breakpoints: list[Decimal],
    max_units: Decimal,
    step: Decimal,
    budget_total: Decimal,
    budget_112a: Decimal,
) -> Decimal | None:
    """Largest sellable quantity whose result is a positive 112A gain within both budgets."""

    def fits(result: _SaleEval) -> bool:
        return (
            result.valid
            and result.total_gain <= budget_total
            and result.long_term_112a_gain <= budget_112a
        )

    def valid(result: _SaleEval) -> bool:
        return (
            result.valid
            and result.total_gain > ZERO
            and result.long_term_112a_gain > ZERO
            and fits(result)
        )

    full = evaluate(max_units)
    if valid(full):
        return max_units
    if not full.valid:
        return None
    if full.total_gain <= ZERO or full.long_term_112a_gain <= ZERO:
        return None

    def step_index(q: Decimal) -> int:
        return int((q / step).to_integral_value(rounding=ROUND_FLOOR))

    def qty_at(idx: int) -> Decimal:
        return step * idx

    # Breakpoints include the lot boundaries, so within an interval the result is monotonic.
    for i in range(len(breakpoints) - 1, 0, -1):
        q_hi = breakpoints[i]
        q_lo = breakpoints[i - 1]
        r_hi = evaluate(q_hi)
        r_lo = evaluate(q_lo)
        if valid(r_hi):
            return q_hi
        if fits(r_lo) and not fits(r_hi):
            lo_idx, hi_idx = step_index(q_lo), step_index(q_hi)
            idx = _last_true_step(
                lo_idx,
                hi_idx,
                lambda k: evaluate(qty_at(k)),
                lambda r: fits(r),
            )
            q = qty_at(idx)
            if valid(evaluate(q)):
                return q
    # Fallback for a single monotonic gain region split differently by rounding.
    if fits(evaluate(ZERO)) and not fits(full):
        idx = _last_true_step(
            0,
            step_index(max_units),
            lambda k: evaluate(qty_at(k)),
            lambda r: fits(r),
        )
        q = qty_at(idx)
        if valid(evaluate(q)):
            return q
    return None


def _find_loss_quantity(
    evaluate,
    breakpoints: list[Decimal],
    max_units: Decimal,
    step: Decimal,
    lt_capacity: Decimal,
    total_capacity: Decimal,
) -> Decimal | None:
    """Largest sellable quantity whose result is a loss within the gains it can offset."""

    def fits(result: _SaleEval) -> bool:
        if not result.valid:
            return False
        lt_loss = max(ZERO, -result.long_term_gain)
        total_loss = max(ZERO, -result.total_gain)
        return lt_loss <= lt_capacity and total_loss <= total_capacity

    def valid(result: _SaleEval) -> bool:
        return result.valid and result.total_gain < ZERO and fits(result)

    full = evaluate(max_units)
    if valid(full):
        return max_units
    if not full.valid:
        return None
    if full.total_gain >= ZERO:
        return None

    def step_index(q: Decimal) -> int:
        return int((q / step).to_integral_value(rounding=ROUND_FLOOR))

    def qty_at(idx: int) -> Decimal:
        return step * idx

    for i in range(len(breakpoints) - 1, 0, -1):
        q_hi = breakpoints[i]
        q_lo = breakpoints[i - 1]
        r_hi = evaluate(q_hi)
        r_lo = evaluate(q_lo)
        if valid(r_hi):
            return q_hi
        if fits(r_lo) and not fits(r_hi):
            idx = _last_true_step(
                step_index(q_lo),
                step_index(q_hi),
                lambda k: evaluate(qty_at(k)),
                lambda r: fits(r),
            )
            q = qty_at(idx)
            if valid(evaluate(q)):
                return q
    if fits(evaluate(ZERO)):
        idx = _last_true_step(
            0,
            step_index(max_units),
            lambda k: evaluate(qty_at(k)),
            lambda r: fits(r),
        )
        q = qty_at(idx)
        if valid(evaluate(q)):
            return q
    return None


def tax_harvesting(
    ledger: Ledger,
    fy: str,
    pan: str,
    replay: ReplayResult | None = None,
    *,
    bucket: str | None = None,
) -> TaxHarvestReport:
    """Work out harvesting options by replaying a hypothetical sale through the app's own code.

    One suggestion is made per account and instrument: the oldest units FIFO would sell, with the
    resulting short-term and long-term gain or loss split out. Gain suggestions are sized to the
    remaining Section 112A headroom (also after set-off of already realised gains and losses), and
    loss suggestions to the realised gains they can offset under [tax-rules.md](loss-set-off).
    A lock-in (ELSS) lot stops FIFO, so it and anything behind it is never suggested.
    """
    fy_start, fy_end = fy_bounds(fy)
    eval_date = min(ledger.as_of, fy_end)
    rep = (
        replay
        if (replay is not None and eval_date == ledger.as_of)
        else replay_lots(ledger, as_of=eval_date)
    )
    gains = realized_gains(ledger, fy, pan, replay=rep)

    # Realised gains already in the FY set the two loss capacities once; suggestions share them.
    lt_capacity, total_capacity = _loss_offset_capacities(gains.rows)
    gain_budget_total = (
        gains.ltcg_112a_headroom
        if gains.totals_complete and eval_date >= fy_start
        else ZERO
    )
    gain_budget_112a = gain_budget_total
    loss_offset_skipped: list[str] = []
    left_out: list[HarvestLeftOut] = []
    gain_suggestions: list[HarvestSuggestion] = []
    loss_suggestions: list[HarvestSuggestion] = []

    # One group per account and instrument, in FIFO order (open_lots keeps each account's order).
    groups: dict[tuple[int, int], list] = defaultdict(list)
    for lot in rep.open_lots:
        if lot.owner_pan != pan or lot.remaining_units <= ZERO:
            continue
        groups[(lot.account_id, lot.instrument_id)].append(lot)

    ordered_keys = sorted(
        groups,
        key=lambda k: (
            ledger.instruments[k[1]].name,
            ledger.accounts[k[0]].institution,
            ledger.accounts[k[0]].external_id,
            k[1],
            k[0],
        ),
    )

    for account_id, instrument_id in ordered_keys:
        lots = groups[(account_id, instrument_id)]
        inst = ledger.instruments[instrument_id]
        acc = ledger.accounts[account_id]
        account_label = f"{acc.institution} · {acc.external_id}"
        total_units = sum((lot.remaining_units for lot in lots), ZERO)
        matches_bucket = inst.matches_bucket(bucket)

        def add_left_out(
            reason_code: str,
            reason: str,
            units: Decimal,
            unlocks_on: date | None = None,
            *,
            _matches_bucket: bool = matches_bucket,
            _account_id: int = account_id,
            _account_label: str = account_label,
            _instrument_id: int = instrument_id,
            _instrument: object = inst,
            _left_out: list[HarvestLeftOut] = left_out,
        ) -> None:
            if not _matches_bucket:
                return
            _left_out.append(
                HarvestLeftOut(
                    account_id=_account_id,
                    account_label=_account_label,
                    instrument_id=_instrument_id,
                    instrument_name=_instrument.name,
                    isin=_instrument.isin,
                    kind=_instrument.kind,
                    reason_code=reason_code,
                    reason=reason,
                    units=units,
                    unlocks_on=unlocks_on,
                )
            )

        # ELSS lock-in: decide only from the fund classifier / AMFI category, never a guess.
        elss = elss_status(
            kind=inst.effective_kind,
            name=inst.name,
            category=inst.category,
            sub_category=inst.sub_category,
            ticker=inst.ticker,
        )
        first_blocked_index: int | None = None
        # Quality blockers stop FIFO at the first lot whose cost or purchase date is unknown.
        missing_cost_units = ZERO
        missing_date_units = ZERO
        for idx, lot in enumerate(lots):
            if not lot.cost_known:
                missing_cost_units += lot.remaining_units
            if not lot.acquired_known:
                missing_date_units += lot.remaining_units
            if first_blocked_index is None and (not lot.cost_known or not lot.acquired_known):
                first_blocked_index = idx
        if missing_cost_units > ZERO:
            add_left_out(
                "cost_unknown",
                "Cost is unknown for some units; FIFO stops at the first such lot, so no gain "
                "or loss is guessed for them or anything behind them.",
                missing_cost_units,
            )
        if missing_date_units > ZERO:
            add_left_out(
                "purchase_date_unknown",
                "Purchase date is unknown for some units; FIFO stops at the first such lot, so "
                "no holding period, gain or loss is guessed for them or anything behind them.",
                missing_date_units,
            )
        if elss is None:
            add_left_out(
                "elss_unknown",
                "Cannot tell whether this fund is an ELSS with a 3-year lock-in: its AMFI "
                "category is not known, so no sale is suggested until the category is known.",
                total_units,
            )
            first_blocked_index = 0
        elif elss:
            for idx, lot in enumerate(lots):
                if not lot.acquired_known:
                    continue
                unlock = add_months(lot.acq_date, 36)
                if eval_date < unlock:
                    if first_blocked_index is None or idx < first_blocked_index:
                        first_blocked_index = idx
                    add_left_out(
                        "elss_locked",
                        f"Locked ELSS units: this lot unlocks on {unlock.isoformat()}. FIFO "
                        "cannot sell it, or any newer units behind it, before then.",
                        lot.remaining_units,
                        unlocks_on=unlock,
                    )

        # Units FIFO can actually sell: the prefix before the first blocker, rounded to sellable step.
        prefix_lots = (
            lots if first_blocked_index is None else lots[:first_blocked_index]
        )
        step = _step_for(inst.effective_kind)
        max_units = _floor_to_step(
            sum((lot.remaining_units for lot in prefix_lots), ZERO), step
        )
        if max_units <= ZERO:
            if (
                prefix_lots
                and first_blocked_index is None
                and elss is not None
            ):
                add_left_out(
                    "below_minimum_quantity",
                    f"Less than one sellable unit step ({step}) is held, so no sale is suggested.",
                    sum((lot.remaining_units for lot in prefix_lots), ZERO),
                )
            continue

        pt, price_code, price_reason = _harvest_price(ledger, instrument_id, eval_date)
        if pt is None:
            add_left_out(
                price_code or "price_unknown",
                price_reason or "Price is unknown.",
                sum((lot.remaining_units for lot in prefix_lots), ZERO),
            )
            continue

        cls = scheme_class_on(ledger, instrument_id, eval_date)
        inst_events = [ev for ev in ledger.events if ev.instrument_id == instrument_id]
        next_event_id = max((ev.id for ev in inst_events), default=0) + 1
        cache: dict[Decimal, _SaleEval] = {}

        def evaluate(
            qty: Decimal,
            *,
            _cache: dict[Decimal, _SaleEval] = cache,
            _account_id: int = account_id,
            _instrument_id: int = instrument_id,
            _price: Decimal = pt.price,
            _inst_events: list[LedgerEvent] = inst_events,
            _next_event_id: int = next_event_id,
        ) -> _SaleEval:
            if qty not in _cache:
                _cache[qty] = _evaluate_hypothetical_sale(
                    ledger,
                    fy,
                    pan,
                    account_id=_account_id,
                    instrument_id=_instrument_id,
                    qty=qty,
                    price=_price,
                    eval_date=eval_date,
                    inst_events=_inst_events,
                    next_event_id=_next_event_id,
                )
            return _cache[qty]

        full = evaluate(max_units)
        if not full.valid:
            add_left_out(
                full.invalid_reason_code or "sale_not_possible",
                full.invalid_reason or "This sale could not be matched to known lots.",
                max_units,
            )
            continue

        # A guessed tax class is left out when the result depends on it (e.g. a gain, or a
        # long-term result). A loss on units held 12 months or less is short-term under every
        # class and is identical in every class, so it can still be offered as a loss.
        if cls.guessed:
            independent = (
                full.total_gain <= ZERO
                and all(row.term == "STCG" and row.gain <= ZERO for row in full.rows)
            )
            if not independent:
                add_left_out(
                    "tax_class_guessed",
                    _EVALUATION_UNUSABLE_REASON,
                    total_units,
                )
                continue

        breakpoints = _harvest_breakpoints(prefix_lots, step, max_units)
        if full.total_gain > ZERO:
            # Gain harvesting is for Section 112A long-term equity gains.
            if (
                cls.basis != "equity_oriented"
                or full.long_term_112a_gain <= ZERO
                or gain_budget_total <= ZERO
                or gain_budget_112a <= ZERO
                or not gains.totals_complete
            ):
                if matches_bucket and cls.basis == "equity_oriented" and full.long_term_112a_gain <= ZERO:
                    add_left_out(
                        "not_112a_long_term_gain",
                        "This sale's gain is not a long-term Section 112A equity gain, so it is not "
                        "a tax-gain harvesting option.",
                        max_units,
                    )
                continue
            qty = _find_gain_quantity(
                evaluate,
                breakpoints,
                max_units,
                step,
                gain_budget_total,
                gain_budget_112a,
            )
            if qty is None:
                continue
            chosen = evaluate(qty)
            if not (
                chosen.valid
                and chosen.total_gain > ZERO
                and chosen.long_term_112a_gain > ZERO
            ):
                continue
            gain_budget_total -= chosen.total_gain
            gain_budget_112a -= chosen.long_term_112a_gain
            warnings = _sale_warnings(
                ledger,
                inst,
                chosen.rows,
                eval_date,
                has_short_term=chosen.has_short_term,
                total_gain=chosen.total_gain,
                bonus_held=chosen.bonus_held,
            )
            gain_suggestions.append(
                HarvestSuggestion(
                    account_id=account_id,
                    account_label=account_label,
                    instrument_id=instrument_id,
                    instrument_name=inst.name,
                    isin=inst.isin,
                    kind=inst.kind,
                    scheme_basis=cls.basis,
                    scheme_basis_source=cls.source,
                    sale_date=eval_date,
                    price=pt.price,
                    price_date=pt.as_of,
                    sale_amount=_q2(qty * pt.price),
                    units=qty,
                    short_term_gain=chosen.short_term_gain,
                    long_term_gain=chosen.long_term_gain,
                    total_gain=chosen.total_gain,
                    warnings=warnings,
                    rule_notes=tuple(
                        dict.fromkeys(row.rule_note for row in chosen.rows if row.rule_note)
                    ),
                )
            )
        elif full.total_gain < ZERO:
            if lt_capacity <= ZERO and total_capacity <= ZERO:
                if matches_bucket:
                    add_left_out(
                        "no_offsettable_gains",
                        "There are no realised capital gains left in this year for this loss to "
                        "offset, so no loss sale is suggested.",
                        total_units,
                    )
                loss_offset_skipped.append("no realised gains left to offset")
                continue
            if max(ZERO, -full.long_term_gain) > lt_capacity and total_capacity > ZERO and lt_capacity <= ZERO:
                if matches_bucket:
                    add_left_out(
                        "long_term_loss_needs_long_term_gains",
                        "A long-term loss can be set off only against long-term gains, and there "
                        "are no long-term realised gains left to offset this one.",
                        total_units,
                    )
                loss_offset_skipped.append(
                    "a long-term loss needs long-term gains to offset, and none are left"
                )
                continue
            qty = _find_loss_quantity(
                evaluate,
                breakpoints,
                max_units,
                step,
                lt_capacity,
                total_capacity,
            )
            if qty is None:
                if matches_bucket:
                    add_left_out(
                        "offset_capacity_used",
                        "The realised gains this loss could offset are already used up, or are of "
                        "the wrong term (a long-term loss can offset only long-term gains).",
                        total_units,
                    )
                loss_offset_skipped.append("the gains available to offset it are used up")
                continue
            chosen = evaluate(qty)
            if not (chosen.valid and chosen.total_gain < ZERO):
                continue
            lt_loss = max(ZERO, -chosen.long_term_gain)
            total_loss = max(ZERO, -chosen.total_gain)
            if lt_loss > lt_capacity or total_loss > total_capacity:
                continue
            # Spend the shared offset budgets: a long-term loss uses long-term gains; a
            # short-term loss can use any gain, and the documented order spends lowest-taxed
            # (long-term) gains first. A loss suggestion with a positive long-term part and a
            # larger short-term loss (total loss) spends that short-term loss the same way.
            if chosen.long_term_gain > ZERO:
                lt_capacity -= min(lt_capacity, total_loss)
            else:
                lt_capacity -= lt_loss
                if chosen.short_term_gain < ZERO:
                    lt_capacity -= min(lt_capacity, -chosen.short_term_gain)
            total_capacity -= total_loss
            warnings = _sale_warnings(
                ledger,
                inst,
                chosen.rows,
                eval_date,
                has_short_term=chosen.has_short_term,
                total_gain=chosen.total_gain,
                bonus_held=chosen.bonus_held,
            )
            loss_suggestions.append(
                HarvestSuggestion(
                    account_id=account_id,
                    account_label=account_label,
                    instrument_id=instrument_id,
                    instrument_name=inst.name,
                    isin=inst.isin,
                    kind=inst.kind,
                    scheme_basis=cls.basis,
                    scheme_basis_source=cls.source,
                    sale_date=eval_date,
                    price=pt.price,
                    price_date=pt.as_of,
                    sale_amount=_q2(qty * pt.price),
                    units=qty,
                    short_term_gain=chosen.short_term_gain,
                    long_term_gain=chosen.long_term_gain,
                    total_gain=chosen.total_gain,
                    warnings=warnings,
                    rule_notes=tuple(
                        dict.fromkeys(row.rule_note for row in chosen.rows if row.rule_note)
                    ),
                )
            )

    gain_suggestions.sort(key=lambda s: (-s.total_gain, s.instrument_name, s.account_label))
    loss_suggestions.sort(key=lambda s: (s.total_gain, s.instrument_name, s.account_label))
    left_out.sort(
        key=lambda e: (
            e.instrument_name,
            e.account_label,
            e.reason_code,
            e.unlocks_on or date.min,
            e.units,
        )
    )
    if bucket and bucket != "all":
        gain_suggestions = [
            s
            for s in gain_suggestions
            if ledger.instruments[s.instrument_id].matches_bucket(bucket)
        ]
        loss_suggestions = [
            s
            for s in loss_suggestions
            if ledger.instruments[s.instrument_id].matches_bucket(bucket)
        ]
        left_out = [
            e
            for e in left_out
            if ledger.instruments[e.instrument_id].matches_bucket(bucket)
        ]

    loss_offset_note = None
    if loss_offset_skipped:
        reasons = "; ".join(dict.fromkeys(loss_offset_skipped))
        loss_offset_note = (
            "A loss sale is suggested only up to the realised gains it can offset under the "
            f"set-off rules; some losses are left out because {reasons}. A long-term loss can "
            "offset only long-term gains (docs/tax-rules.md#loss-set-off)."
        )

    return TaxHarvestReport(
        fy=fy,
        pan=pan,
        ltcg_112a_realized=gains.ltcg_112a_gain,
        ltcg_112a_limit=gains.ltcg_112a_exemption_limit,
        ltcg_112a_headroom=gains.ltcg_112a_headroom,
        stcg_realized=gains.stcg_111a_gain,
        gain_suggestions=gain_suggestions,
        loss_suggestions=loss_suggestions,
        left_out=left_out,
        rows_filter=bucket or "all",
        excluded_sales_count=gains.excluded_sales_count,
        estimate_note=gains.estimate_note,
        loss_offset_note=loss_offset_note,
        headroom_note=(None if gains.totals_complete else HEADROOM_UNKNOWN_NOTE),
    )

def has_approaching_ltcg_lot(
    ledger: Ledger, *, pan: str | None = None, within_days: int = 30
) -> list[tuple[str, int, date, str | None]]:
    """Return `(name, days, date, note)` for lots crossing the 12-month equity LTCG boundary within
    `within_days`. `note` is the "not verified" line when the date rests on a reading nothing settles
    (a split lot), else None.

    A lot's term comes from `open_lot_term`, as on Holdings, Lots and the Tax page. For a lot that
    went through a split it depends on whether the lot is at a gain, so one with no price or an
    unknown cost is left out: its term is unknown.
    """
    rep = replay_lots(ledger)
    hits: list[tuple[str, int, date, str | None]] = []
    for lot in rep.open_lots:
        if pan and lot.owner_pan != pan:
            continue
        if lot.remaining_units <= ZERO or not lot.acquired_known:
            continue
        inst = ledger.instruments[lot.instrument_id]
        cls = scheme_class_on(ledger, lot.instrument_id, ledger.as_of)
        if cls.basis != "equity_oriented" or cls.guessed:
            continue
        pt = latest_price(ledger, lot.instrument_id) if lot.split_date is not None else None
        decision = open_lot_term(
            kind=inst.effective_kind,
            scheme_basis=cls.basis,
            acq_date=lot.acq_date,
            on_date=ledger.as_of,
            split_date=lot.split_date,
            market_value=lot.remaining_units * pt.price if pt is not None else None,
            cost=lot.cost_with_fees if lot.cost_known else None,
            guessed=cls.guessed,
        )
        if decision is None:
            continue
        # See docs/tax-rules.md#holding-periods: long-term from the day after the 12-month mark.
        delta = decision.ltcg_threshold_days + 1 - decision.holding_days
        if 0 <= delta <= within_days:
            hits.append((inst.name, delta, ledger.as_of + timedelta(days=delta), decision.not_verified_note))
    return hits
