"""Realized FIFO capital gains, grandfathering, Schedule 112A CSV export, and tax harvesting."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from chavanni.core.ledger.engine import (
    fy_bounds,
    latest_price,
    replay_lots,
    scheme_class_on,
)
from chavanni.core.ledger.models import HUNDRED, ZERO, Ledger, ReplayResult
from chavanni.core.ledger.quality import (
    COST_UNKNOWN,
    PURCHASE_DATE_UNKNOWN,
    SALE_PRICE_UNKNOWN,
    SGB_MATURITY_UNKNOWN,
    UNMATCHED_DISPOSAL,
    UNMATCHED_SALE_NOTE,
    USER_ENTERED_COST_KEY,
)
from chavanni.core.sgb import effective_sgb_details
from chavanni.core.tax.bonus_stripping import harvest_loss_ignored_note
from chavanni.core.tax.fund_class import GUESSED_NOTE, SOURCE_AMFI, SOURCE_GUESS
from chavanni.core.tax.rules import (
    ESTIMATE_OMISSION_ORDER,
    ESTIMATE_OMISSION_TEXTS,
    GRANDFATHERING_DATE,
    RULES_DISCLAIMER,
    add_months,
    classify_disposal,
    equity_ltcg_exemption,
    estimate_leaves_out,
    grandfathering_applies,
    lot_is_gain,
    ltcg_112a_rate,
    open_lot_term,
    rule_evidence_for,
    rules_for,
    section_label,
    rules_payload,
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
    # Issue #23: the rules behind the row, its cost provenance, its assumptions and any unsupported
    # or upper-limit figure. `rule_ids` point into the one table in rules.py.
    rule_ids: tuple[str, ...] = ()
    section_label: str | None = None
    cost_source: str = "actual"  # actual | 31-Jan-2018 value | user-entered | unknown | nil
    assumptions: tuple[str, ...] = ()
    rule_evidence: str | None = None
    unsupported: bool = False
    upper_limit: bool = False
    unsupported_note: str | None = None
    # Set when the term rests on a reading the docs mark "not verified": a gold bond treated as
    # listed or not listed, shares that went through a split, or a fund whose tax class is a guess;
    # also when bonus stripping applies (#62).
    rule_note: str | None = None
    # Bonus-stripping loss ignored on this row, the adjustment carried into its cost, and the
    # bonus-stripping note (e.g. unallocated loss, or unknown cost) (#62).
    bonus_stripping_loss_ignored: Decimal = ZERO
    bonus_stripping_cost_adjustment: Decimal = ZERO
    bonus_stripping_unallocated_loss: Decimal = ZERO
    bonus_stripping_note: str | None = None
    # Who decided `scheme_basis`: user | amfi | guess | kind. A guess is "not verified".
    basis_source: str = SOURCE_AMFI
    # Latest split/consolidation date of the lot, if any (used to decide grandfathering).
    split_date: date | None = None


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
    rule_ids: tuple[str, ...] = ("speculative_same_day",)
    section_label: str | None = "Slab rate"
    cost_source: str = "actual"
    assumptions: tuple[str, ...] = ()
    rule_evidence: str | None = "unverified"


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
    bonus_stripping_note: str | None = None
    split_date: date | None = None
    rule_ids: tuple[str, ...] = ()
    section_label: str | None = None
    cost_source: str = "unknown"
    assumptions: tuple[str, ...] = ()
    rule_evidence: str | None = None
    unsupported: bool = False
    upper_limit: bool = False
    unsupported_note: str | None = None

    @property
    def status(self) -> str:
        """`needs_earlier_purchase`, `needs_sale_price`, `needs_cost`, `needs_purchase_date` or
        `needs_cost_and_purchase_date`."""
        if UNMATCHED_DISPOSAL in self.reasons:
            return "needs_earlier_purchase"
        if SALE_PRICE_UNKNOWN in self.reasons:
            return "needs_sale_price"
        if SGB_MATURITY_UNKNOWN in self.reasons:
            return "needs_sgb_details"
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
    # What the tax estimate leaves out, in order; only entries that can matter for this page (#23).
    estimate_leaves_out: tuple[str, ...] = ()

    @property
    def totals_complete(self) -> bool:
        return self.excluded_sales_count == 0


@dataclass(frozen=True, slots=True)
class HarvestCandidate:
    lot_id: int
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: str
    account_label: str
    acq_date: date
    holding_days: int
    units: Decimal
    cost_basis: Decimal
    market_value: Decimal
    unrealized_gain: Decimal
    term: str  # LTCG | STCG
    eligible_for: str  # LTCG_EXEMPTION | LOSS_OFFSET
    # The date `holding_days` counts from (the split date for a gain on split shares), and the
    # "not verified" line for such a lot.
    holding_from: date
    rule_note: str | None = None
    bonus_stripping_adjustment: Decimal = ZERO
    bonus_stripping_note: str | None = None
    price_date: date | None = None
    split_date: date | None = None
    rule_ids: tuple[str, ...] = ()
    rule_evidence: str | None = None
    assumptions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TaxHarvestReport:
    """Harvest candidates for one PAN and FY.

    The realized figures and the 112A headroom cover all of the PAN's assets. `rows_filter` only
    chooses which open lots are listed as candidates.
    """

    fy: str
    pan: str
    ltcg_112a_realized: Decimal
    ltcg_112a_limit: Decimal
    ltcg_112a_headroom: Decimal
    stcg_realized: Decimal
    gain_harvest_candidates: list[HarvestCandidate]
    loss_harvest_candidates: list[HarvestCandidate]
    rows_filter: str = "all"
    # Sales this FY left out of the realized figures because a cost or purchase date is unknown.
    # While any are, the 112A headroom is not known, so no gain-harvesting candidates are listed.
    excluded_sales_count: int = 0
    # See GainsReport.estimate_note
    estimate_note: str | None = None
    estimate_leaves_out: tuple[str, ...] = ()

    @property
    def totals_complete(self) -> bool:
        return self.excluded_sales_count == 0


def _estimate_note(rows: list[RealizedGainRow]) -> str | None:
    """Say what the estimated tax and the tax-free room rest on when a counted sale is not verified.

    One line covers every reason a counted sale is marked not verified: a guessed fund class, split
    shares, a gold bond treated as not listed, and bonus stripping. A sale with more than one reason
    is counted in every group it belongs to.
    """
    def base_note(r: RealizedGainRow) -> str:
        note = r.rule_note or ""
        bonus = r.bonus_stripping_note or ""
        if bonus and note.endswith(bonus):
            return note[: -len(bonus)].strip()
        return note

    flagged: list[tuple[RealizedGainRow, str]] = []
    bonus_sales: set[int] = set()
    for r in rows:
        if r.term == "EXEMPT":
            continue
        base = base_note(r)
        if base:
            flagged.append((r, base))
        if (
            r.bonus_stripping_note
            or r.bonus_stripping_loss_ignored != ZERO
            or r.bonus_stripping_cost_adjustment != ZERO
            or r.bonus_stripping_unallocated_loss != ZERO
        ):
            bonus_sales.add(r.sell_event_id)

    parts: list[str] = []
    if flagged:
        sales = {r.sell_event_id for r, _base in flagged}
        guessed = {
            r.sell_event_id
            for r, _base in flagged
            if r.basis_source == SOURCE_GUESS
        }
        split = {
            r.sell_event_id
            for r, base in flagged
            if "split" in base.lower()
        }
        other = sales - guessed - split
        n = len(sales)
        sale_word = "sale" if n == 1 else "sales"
        if guessed and not split and not other:
            parts.append(
                f"Not verified: the estimated tax counts {n} {sale_word} whose fund class is a guess. "
                "A gain uses the class with more tax; a loss after 12 months is counted under section "
                "112. The tax-free room rests on the same reading. (docs/tax-rules.md#fund-classifier)"
            )
        elif not guessed and not split:
            parts.append(
                f"Not verified: the estimated tax counts {n} {sale_word} whose holding period no "
                "official source settles (each sale has its own note). With another reading the tax "
                "could be higher, and any tax-free room smaller."
            )
        elif not guessed:
            parts.append(
                f"Not verified: the estimated tax counts {n} {sale_word} whose holding period no "
                "official source settles (split shares; each sale has its own note). With another "
                "reading the tax could be higher, and any tax-free room smaller. "
                "(docs/tax-rules.md#corporate-actions-and-transfers)"
            )
        else:
            bits: list[str] = []
            if guessed:
                bits.append(f"{len(guessed)} whose fund class is a guess")
            if split:
                bits.append(f"{len(split)} of split shares")
            if other:
                bits.append(f"{len(other)} whose holding period no official source settles")
            parts.append(
                f"Not verified: the estimated tax counts {n} {sale_word} whose term or fund class no "
                f"official source settles: {'; '.join(bits)}. A guessed class uses the class with more "
                "tax at a gain and counts a loss after 12 months under section 112; with another reading "
                "the tax could be higher and any tax-free room smaller (each sale has its own note). "
                "(docs/tax-rules.md#fund-classifier, docs/tax-rules.md#corporate-actions-and-transfers)"
            )
    if bonus_sales:
        m = len(bonus_sales)
        parts.append(
            f"Not verified: the estimated tax counts {m} sale{'' if m == 1 else 's'} affected by "
            "bonus stripping, whose spreading or transfer treatment no official source settles "
            "(docs/tax-rules.md#bonus-stripping)."
        )
    unsupported_sales = {r.sell_event_id for r in rows if getattr(r, "unsupported", False)}
    if unsupported_sales:
        m = len(unsupported_sales)
        parts.append(
            f"Unsupported: the estimated tax counts {m} sale{'' if m == 1 else 's'} that needs "
            "indexation before 23 July 2024, which the app does not apply; the figure is an "
            "unindexed upper limit where that is valid (docs/tax-rules.md#section-112-ltcg)."
        )
    return " ".join(parts) if parts else None


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"))


def _join_notes(*notes: str | None) -> str | None:
    kept = [n for n in notes if n]
    return " ".join(kept) if kept else None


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


_COST_SOURCE_ASSUMPTIONS = {
    "actual": "Cost is the actual amount paid including purchase fees.",
    "31-Jan-2018 value": "Cost uses the higher 31-Jan-2018 fair-market value instead of the actual cost.",
    "user-entered": "The cost was entered by you.",
    "unknown": "The cost is unknown.",
    "nil": "Bonus shares or units have nil cost.",
}


def _assumptions_for(
    rule_ids: tuple[str, ...] | list[str],
    cost_source: str | None,
    extra: tuple[str, ...] = (),
) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        if text and text not in seen:
            seen.add(text)
            out.append(text)

    for rule in rules_for(tuple(rule_ids)):
        for item in rule.assumptions:
            add(item)
    if cost_source and cost_source in _COST_SOURCE_ASSUMPTIONS:
        add(_COST_SOURCE_ASSUMPTIONS[cost_source])
    for item in extra:
        add(item)
    return tuple(out)


def _cost_source_for_match(m, *, grandfathered: bool = False, event=None) -> str:
    """Where a row's acquisition cost came from (#23)."""
    if grandfathered:
        return "31-Jan-2018 value"
    if m.lot_event_type == "BONUS" or getattr(m, "bonus_action_id", None) is not None:
        return "nil"
    if not getattr(m, "cost_known", True):
        return "unknown"
    if event is not None:
        detail = event.detail if isinstance(event.detail, dict) else {}
        if detail.get(USER_ENTERED_COST_KEY) is True:
            return "user-entered"
        if event.source_kind == "manual" and event.event_type in ("OPENING_LOT", "TRANSFER_IN"):
            return "user-entered"
    return "actual"


def _omission_ids_for(
    rows: list[RealizedGainRow],
    speculative_all: list[SpeculativeGainRow],
    fy: str,
    *,
    estimated_tax_total: Decimal,
    speculative_gain: Decimal,
    taxable_112a: Decimal,
) -> tuple[str, ...]:
    """The leaves-out entries that can matter for what this page shows (#23)."""
    ids: list[str] = []
    slab_rows = any(r.section in ("50AA", "SLAB") for r in rows)
    slab_positive = any(r.section in ("50AA", "SLAB") and r.gain > ZERO for r in rows) or speculative_gain > ZERO
    tax_possible = estimated_tax_total > ZERO or slab_positive
    if tax_possible:
        ids.extend(["surcharge", "cess", "tds_advance_tax"])
    if slab_rows or speculative_all:
        ids.append("slab_gains")
    if any(r.term != "EXEMPT" and r.gain > ZERO for r in rows):
        ids.append("brought_forward_capital_losses")
    if speculative_gain > ZERO:
        ids.append("brought_forward_speculation_losses")
    if any(r.section in ("111A", "112A") and r.gain > ZERO for r in rows) or taxable_112a > ZERO:
        ids.append("basic_exemption")
    if any(r.section in ("111A", "112A") for r in rows):
        ids.append("stt_conditions")
    if any(r.unsupported for r in rows):
        ids.append("indexation_before_2024")
    if fy == "2017-18" and any(r.section == "10(38)" for r in rows):
        ids.append("s10_38_loss_bar")
    return ids


def merge_estimate_leaves_out(reports) -> tuple[str, ...]:
    """Merge per-PAN leaves-out lists into one list in the canonical order."""
    texts = {text for rep in reports for text in getattr(rep, "estimate_leaves_out", ())}
    order = {ESTIMATE_OMISSION_TEXTS[oid]: i for i, oid in enumerate(ESTIMATE_OMISSION_ORDER)}
    return tuple(sorted(texts, key=lambda text: order.get(text, 999)))


def _sgb_details_for(inst):
    """Tranche details for an SGB instrument, else None (issue #22/#63, used by #23)."""
    if inst.effective_kind != "sgb":
        return None
    return effective_sgb_details(inst.isin, inst.metadata if isinstance(inst.metadata, dict) else {})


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
    events_by_id = {ev.id: ev for ev in ledger.events}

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
                assumptions=_assumptions_for(("speculative_same_day",), "actual"),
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
                    split_date=m.split_date,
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
                    note=_join_notes(SALE_PRICE_NOTE, m.bonus_stripping_note),
                    bonus_stripping_note=m.bonus_stripping_note,
                    cost_source=_cost_source_for_match(m, event=events_by_id.get(m.lot_id)),
                    assumptions=_assumptions_for(
                        (),
                        _cost_source_for_match(m, event=events_by_id.get(m.lot_id)),
                        ("Sale price is unknown, so the gain is left out of every total.",),
                    ),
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
                    sgb_details=_sgb_details_for(inst),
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
                    split_date=m.split_date,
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
                    note=_join_notes(m.quality_note, m.bonus_stripping_note),
                    bonus_stripping_note=m.bonus_stripping_note,
                    rule_ids=known_decision.rule_ids if known_decision else (),
                    section_label=(
                        section_label(known_decision.section, fy) if known_decision else None
                    ),
                    cost_source=_cost_source_for_match(m, event=events_by_id.get(m.lot_id)),
                    assumptions=_assumptions_for(
                        known_decision.rule_ids if known_decision else (),
                        _cost_source_for_match(m, event=events_by_id.get(m.lot_id)),
                        (
                            "This sale is left out of every total until its cost, purchase date or sale price is known.",
                        ),
                    ),
                    rule_evidence=(
                        rule_evidence_for(known_decision.rule_ids) if known_decision else None
                    ),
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
            sgb_details=_sgb_details_for(inst),
        )
        if decision.incomplete_reason:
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
                    split_date=m.split_date,
                    acq_date=m.acq_date,
                    sell_date=m.sell_date,
                    holding_days=None,
                    units=m.units,
                    actual_cost=_q2(actual_cost),
                    sale_consideration=_q2(m.sale_amount),
                    transfer_expenses=_q2(m.allocated_sell_fees),
                    stt=_q2(m.stt),
                    term=None,
                    section=None,
                    possibly_112a=False,
                    reasons=(decision.incomplete_reason,),
                    note=_join_notes(decision.incomplete_note, m.bonus_stripping_note),
                    bonus_stripping_note=m.bonus_stripping_note,
                    rule_ids=decision.rule_ids,
                    cost_source=_cost_source_for_match(m, event=events_by_id.get(m.lot_id)),
                    assumptions=_assumptions_for(
                        decision.rule_ids,
                        _cost_source_for_match(m, event=events_by_id.get(m.lot_id)),
                        (
                            "The sale is left out of every total until the missing SGB details are entered.",
                        ),
                    ),
                    rule_evidence=rule_evidence_for(decision.rule_ids),
                )
            )
            continue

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
        if m.bonus_stripping_loss_ignored > ZERO:
            gain_q = ZERO
        row_rule_ids = list(decision.rule_ids)
        if grandfathered and "grandfathering_112a" not in row_rule_ids:
            row_rule_ids.append("grandfathering_112a")
        if cls.guessed and "holding_guessed_class" not in row_rule_ids:
            row_rule_ids.append("holding_guessed_class")
        if (
            m.bonus_stripping_loss_ignored > ZERO
            or m.bonus_stripping_adjustment > ZERO
            or m.bonus_stripping_unallocated_loss > ZERO
            or m.bonus_stripping_note
        ) and "bonus_stripping" not in row_rule_ids:
            row_rule_ids.append("bonus_stripping")
        row_rule_ids_tuple = tuple(dict.fromkeys(row_rule_ids))
        row_cost_source = _cost_source_for_match(
            m, grandfathered=grandfathered, event=events_by_id.get(m.lot_id)
        )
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
                split_date=m.split_date,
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
                rule_ids=row_rule_ids_tuple,
                section_label=section_label(decision.section, fy),
                cost_source=row_cost_source,
                assumptions=_assumptions_for(row_rule_ids_tuple, row_cost_source),
                rule_evidence=rule_evidence_for(row_rule_ids_tuple),
                unsupported=decision.unsupported,
                upper_limit=decision.upper_limit,
                unsupported_note=decision.unsupported_note,
                rule_note=_join_notes(
                    _note_with_guess(decision.not_verified_note, cls.source),
                    m.bonus_stripping_note,
                ),
                bonus_stripping_loss_ignored=_q2(m.bonus_stripping_loss_ignored),
                bonus_stripping_cost_adjustment=_q2(m.bonus_stripping_adjustment),
                bonus_stripping_unallocated_loss=_q2(m.bonus_stripping_unallocated_loss),
                bonus_stripping_note=m.bonus_stripping_note,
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
                cost_source="unknown",
                assumptions=("No earlier purchase is on record, so no gain is worked out.",),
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
    omission_ids = _omission_ids_for(
        rows,
        speculative_all,
        fy,
        estimated_tax_total=est_stcg_111a + est_ltcg_112a + est_ltcg_112,
        speculative_gain=speculative_gain,
        taxable_112a=taxable_112a,
    )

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
        estimate_leaves_out=estimate_leaves_out(omission_ids),
    )


_GUESSED_STATUS = " - tax class guessed, not verified"

_STATUS_LABELS = {
    "needs_earlier_purchase": "Needs earlier purchase",
    "needs_sale_price": "Needs sale price",
    "needs_cost": "Needs cost",
    "needs_purchase_date": "Needs purchase date",
    "needs_cost_and_purchase_date": "Needs cost and purchase date",
    "needs_sgb_details": "Needs SGB details",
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
            "Bonus Stripping Cost Adjustment",
            "Bonus Stripping Loss Ignored",
            "Bonus Stripping Unallocated Loss",
            "Lot ID",
            "Sell Event ID",
            "Rule IDs",
            "Section",
            "Rule Evidence",
            "Cost Source",
            "Assumptions",
            "Rule Explanation",
            "Rule Version",
            "Status",
        ]
    )

    def _rule_explanation(rule_ids: tuple[str, ...]) -> str:
        return " ".join(item["sentence"] for item in rules_payload(rule_ids, report.fy))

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
                f"{r.bonus_stripping_cost_adjustment:.2f}",
                f"{r.bonus_stripping_loss_ignored:.2f}",
                f"{r.bonus_stripping_unallocated_loss:.2f}",
                r.lot_id,
                r.sell_event_id,
                _csv_safe("; ".join(r.rule_ids)),
                _csv_safe(r.section_label or section_label(r.section, report.fy) or ""),
                _csv_safe(r.rule_evidence or ""),
                _csv_safe(r.cost_source),
                _csv_safe(" | ".join(r.assumptions)),
                _csv_safe(_rule_explanation(r.rule_ids)),
                _csv_safe(r.rule_version),
                (
                    "Complete" + _GUESSED_STATUS
                    if r.basis_source == SOURCE_GUESS
                    else (
                        "Complete, not verified"
                        if r.rule_note is not None
                        else ("Complete, unsupported" if r.unsupported else "Complete")
                    )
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
                "",
                "",
                "",
                ir.lot_id if ir.lot_id is not None else "",
                ir.sell_event_id,
                _csv_safe("; ".join(ir.rule_ids)),
                _csv_safe(ir.section_label or ""),
                _csv_safe(ir.rule_evidence or ""),
                _csv_safe(ir.cost_source),
                _csv_safe(" | ".join(ir.assumptions)),
                _csv_safe(_rule_explanation(ir.rule_ids)),
                "",
                _STATUS_LABELS[ir.status] + (_GUESSED_STATUS if ir.basis_source == SOURCE_GUESS else ""),
            ]
        )

    if report.estimate_leaves_out:
        writer.writerow(["# Estimate leaves out:"])
        for item in report.estimate_leaves_out:
            writer.writerow([f"# - {item}"])
    writer.writerow([f"# {RULES_DISCLAIMER}"])
    return buf.getvalue()


def tax_harvesting(
    ledger: Ledger,
    fy: str,
    pan: str,
    replay: ReplayResult | None = None,
    *,
    bucket: str | None = None,
) -> TaxHarvestReport:
    """Identify LTCG exemption harvest candidates and tax-loss harvesting lots.

    The headroom is PAN-wide (all assets); `bucket` only filters which open lots are listed.
    """
    _, fy_end = fy_bounds(fy)
    eval_date = min(ledger.as_of, fy_end)
    rep = replay if (replay is not None and eval_date == ledger.as_of) else replay_lots(ledger, as_of=eval_date)
    gains = realized_gains(ledger, fy, pan, replay=rep)

    gain_candidates: list[HarvestCandidate] = []
    loss_candidates: list[HarvestCandidate] = []

    for lot in rep.open_lots:
        if lot.owner_pan != pan or lot.remaining_units <= ZERO:
            continue
        # A lot with an unknown cost or date has no gain or term to harvest.
        if not (lot.cost_known and lot.acquired_known):
            continue
        inst = ledger.instruments[lot.instrument_id]
        if not inst.matches_bucket(bucket):
            continue
        cls = scheme_class_on(ledger, lot.instrument_id, eval_date)
        basis = cls.basis
        # A guessed class is not a basis for suggesting a sale to use up the 112A exemption.
        if basis != "equity_oriented" or cls.guessed:
            continue
        pt = latest_price(ledger, lot.instrument_id, eval_date, max_step_back_days=None)
        if pt is None:
            continue

        acc = ledger.accounts[lot.account_id]
        mkt_val = lot.remaining_units * pt.price
        cost = lot.cost_with_fees
        # The term of a split lot depends on gain or loss, decided from the actual cost before any
        # 31-Jan-2018 value (see realized_gains). Same function as Holdings, Lots and MCP.
        decision = open_lot_term(
            kind=inst.effective_kind,
            scheme_basis=basis,
            acq_date=lot.acq_date,
            on_date=eval_date,
            split_date=lot.split_date,
            market_value=mkt_val,
            cost=cost,
            guessed=cls.guessed,
        )
        assert decision is not None  # the price and the cost are both known here
        # Shares split after 31 Jan 2018 get no value, at a gain or a loss.
        # See docs/tax-rules.md#grandfathering-31-jan-2018
        if grandfathering_applies(lot.acq_date, lot.split_date) and lot.instrument_id in ledger.nav_2018:
            cost = max(cost, min(ledger.nav_2018[lot.instrument_id] * lot.remaining_units, mkt_val))

        unrealized = _q2(mkt_val - cost)
        term = decision.term

        cand = HarvestCandidate(
            lot_id=lot.lot_id,
            instrument_id=lot.instrument_id,
            instrument_name=inst.name,
            isin=inst.isin,
            kind=inst.kind,
            account_label=f"{acc.institution} · {acc.external_id}",
            acq_date=lot.acq_date,
            holding_days=decision.holding_days,
            units=lot.remaining_units,
            cost_basis=_q2(cost),
            market_value=_q2(mkt_val),
            unrealized_gain=unrealized,
            term=term,
            eligible_for="LTCG_EXEMPTION" if unrealized > ZERO else "LOSS_OFFSET",
            holding_from=decision.holding_from,
            rule_note=_join_notes(decision.not_verified_note, lot.bonus_stripping_note),
            bonus_stripping_adjustment=lot.bonus_stripping_adjustment,
            bonus_stripping_note=lot.bonus_stripping_note,
            price_date=pt.as_of,
            split_date=lot.split_date,
            rule_ids=tuple(dict.fromkeys([
                *decision.rule_ids,
                *(["bonus_stripping"] if lot.bonus_stripping_note else []),
            ])),
            rule_evidence=rule_evidence_for(
                tuple(dict.fromkeys([
                    *decision.rule_ids,
                    *(["bonus_stripping"] if lot.bonus_stripping_note else []),
                ]))
            ),
            assumptions=_assumptions_for(
                tuple(dict.fromkeys([
                    *decision.rule_ids,
                    *(["bonus_stripping"] if lot.bonus_stripping_note else []),
                ])),
                "actual",
            ),
        )
        if (
            unrealized > HUNDRED
            and term == "LTCG"
            and gains.totals_complete
            and gains.ltcg_112a_headroom > ZERO
        ):
            gain_candidates.append(cand)
        elif unrealized < -HUNDRED:
            ignored_note = harvest_loss_ignored_note(
                ledger,
                rep,
                lot,
                on_date=eval_date,
                market_value=mkt_val,
                cost=cost,
            )
            if ignored_note is None:
                loss_candidates.append(cand)

    gain_candidates.sort(key=lambda c: c.unrealized_gain, reverse=True)
    loss_candidates.sort(key=lambda c: c.unrealized_gain)

    return TaxHarvestReport(
        fy=fy,
        pan=pan,
        ltcg_112a_realized=gains.ltcg_112a_gain,
        ltcg_112a_limit=gains.ltcg_112a_exemption_limit,
        ltcg_112a_headroom=gains.ltcg_112a_headroom,
        stcg_realized=gains.stcg_111a_gain,
        gain_harvest_candidates=gain_candidates,
        loss_harvest_candidates=loss_candidates,
        rows_filter=bucket or "all",
        excluded_sales_count=gains.excluded_sales_count,
        estimate_note=gains.estimate_note,
        estimate_leaves_out=gains.estimate_leaves_out,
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
        pt = (
            latest_price(ledger, lot.instrument_id, max_step_back_days=None)
            if lot.split_date is not None
            else None
        )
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
