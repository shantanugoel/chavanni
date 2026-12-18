"""Whether a lot's cost and purchase date are known (issue #13).

A demat or summary CAS lists the units held and their market value, not what they cost or when
they were bought. A CDSL credit says units arrived, not what they cost. The importers still have to
store some amount and date on the event, so this module says which of those are facts:

- `cost_known`: the event's amount (plus fees) is what was paid for the units.
- `acquired_known`: the acquisition date (`original_acq_date` in the detail, else the trade date)
  is the real purchase date.

New imports write both flags into the event `detail`. Older rows can't be updated (the ledger is
append-only), so their state is inferred from the markers they already carry. The user supplies the
real cost and date through the event edit (`PATCH /api/events/{id}`), which appends a reversal and a
corrected row with `cost_known` / `acquired_known` set.

Reason codes follow the names planned for the app-wide data-quality model (#17).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from chavanni.core.config import DEFAULT_STALENESS_DAYS

COST_UNKNOWN = "cost_unknown"
PURCHASE_DATE_UNKNOWN = "purchase_date_unknown"
# A depository debit that says it was a market sale but gives no price (issue #14).
SALE_PRICE_UNKNOWN = "sale_price_unknown"
# A taxable sale larger than the units bought on or before its date (issue #15).
UNMATCHED_DISPOSAL = "unmatched_disposal"
# A transfer out (not a fund merger) recorded with no amount, so what the units were worth is not
# known (issue #84).
DISPOSAL_VALUE_UNKNOWN = "disposal_value_unknown"
# Units are held but there is no current price, so their value and return cannot be worked out
# (issue #111).
PRICE_MISSING = "price_missing"

# Keys in `ledger_events.detail`.
COST_KNOWN_KEY = "cost_known"
ACQUIRED_KNOWN_KEY = "acquired_known"
ACQUIRED_ON_KEY = "original_acq_date"

OPENING_BALANCE_NOTE = (
    "Opening balance from a statement that lists units and value, not what was paid or when."
)
TRANSFER_NOTE = "Units transferred in: the statement does not say what they cost or when they were bought."
USER_NOTE = "Cost or purchase date entered by you."
UNMATCHED_SALE_NOTE = (
    "No earlier purchase on record — an earlier statement may be missing."
)

# Why an instrument is left out of XIRR (and, for the disposal reasons, TWR), in the words shown to
# the user (issue #84). The rule itself is `returns_left_out()` in core/analytics/returns.py.
RETURN_LEFT_OUT_LABELS = {
    COST_UNKNOWN: "an acquisition has no known cost",
    PURCHASE_DATE_UNKNOWN: "an acquisition has no known purchase date",
    SALE_PRICE_UNKNOWN: "a sale has no known price",
    DISPOSAL_VALUE_UNKNOWN: "a transfer out has no known value",
    PRICE_MISSING: "a holding has no known price",
    UNMATCHED_DISPOSAL: "a sale has no matching earlier purchase",
}
# Reasons that also leave an instrument out of TWR: the units left without a value, or with no
# purchase behind them. An unknown cost is not one: TWR values those units at market.
TWR_LEFT_OUT_REASONS = frozenset(
    {SALE_PRICE_UNKNOWN, DISPOSAL_VALUE_UNKNOWN, PRICE_MISSING, UNMATCHED_DISPOSAL}
)

def left_out_note(reasons: Collection[str]) -> str | None:
    """The sentence shown when an instrument's return is left out, or None when it is not."""
    labels = [RETURN_LEFT_OUT_LABELS[code] for code in RETURN_LEFT_OUT_LABELS if code in reasons]
    return f"Left out of returns: {'; '.join(labels)}." if labels else None


_BONUS_RE = re.compile(r"\bbonus\b", re.IGNORECASE)
# `-`, `_` and whitespace are equal separators in statement narrations (issue #14).
_NARRATION_SEPARATOR_RE = re.compile(r"[\s_-]+")
_OPENING_MARKERS = ("demat_opening_balance", "opening_balance_only", "summary_cas")


@dataclass(frozen=True, slots=True)
class AcquisitionFacts:
    """What is known about one acquisition. `note` explains an unknown in plain words."""

    cost_known: bool = True
    acquired_known: bool = True
    note: str | None = None

    @property
    def complete(self) -> bool:
        return self.cost_known and self.acquired_known

    @property
    def reasons(self) -> tuple[str, ...]:
        out: list[str] = []
        if not self.cost_known:
            out.append(COST_UNKNOWN)
        if not self.acquired_known:
            out.append(PURCHASE_DATE_UNKNOWN)
        return tuple(out)


KNOWN = AcquisitionFacts()
_ZERO = Decimal("0")


def is_opening_balance(detail: Mapping[str, object]) -> bool:
    return any(bool(detail.get(k)) for k in _OPENING_MARKERS)


def is_bonus_credit(detail: Mapping[str, object]) -> bool:
    """A depository credit whose narration says it is a bonus issue (cost is nil by law)."""
    text = f"{detail.get('description') or ''} {detail.get('narration') or ''}"
    normalized = _NARRATION_SEPARATOR_RE.sub(" ", text)
    return bool(_BONUS_RE.search(normalized))


def _explicit(detail: Mapping[str, object], key: str) -> bool | None:
    val = detail.get(key)
    return val if isinstance(val, bool) else None


def acquisition_facts(
    event_type: str,
    detail: Mapping[str, object],
    amount: Decimal,
    fees: Decimal,
    *,
    statement_values: Collection[Decimal] = (),
    instrument_kind: str | None = None,
) -> AcquisitionFacts:
    """Return whether an acquisition event's cost and purchase date are known.

    `statement_values` are the market values the same statement reported for this account,
    instrument and date, and `instrument_kind` is the instrument's kind. Both are only used for
    opening balances imported before the flags existed. Then the importer used the market value as
    the cost unless a mutual fund row gave a real total cost; shares and bonds never had one, while
    an ETF listed under mutual funds may report one too and keeps it as a known cost.
    """
    explicit_cost = _explicit(detail, COST_KNOWN_KEY)
    explicit_date = _explicit(detail, ACQUIRED_KNOWN_KEY)
    has_acq_date = bool(detail.get(ACQUIRED_ON_KEY))

    inferred_cost = True
    inferred_date = True
    note: str | None = None
    if event_type == "OPENING_LOT" and is_opening_balance(detail):
        note = OPENING_BALANCE_NOTE
        inferred_date = has_acq_date
        # Rows from before the flags: only a mutual_fund-kind row is inferred to carry a real total
        # cost, and only when it differs from every market value the statement reported for it. No
        # value to compare with means unknown.
        inferred_cost = (
            instrument_kind == "mutual_fund"
            and bool(statement_values)
            and amount > Decimal("0")
            and all(amount != v for v in statement_values)
        )
    elif event_type == "TRANSFER_IN" and not is_bonus_credit(detail):
        if detail.get("cdsl_depository_txn") or (amount + fees) == Decimal("0"):
            note = TRANSFER_NOTE
            inferred_cost = False
            inferred_date = has_acq_date

    cost_known = explicit_cost if explicit_cost is not None else inferred_cost
    acquired_known = explicit_date if explicit_date is not None else inferred_date
    if cost_known and acquired_known:
        return KNOWN
    return AcquisitionFacts(cost_known=cost_known, acquired_known=acquired_known, note=note)

# ----------------------------------------------------------------------------------------------
# App-wide data-quality model (issue #17).
#
# One definition of the four states, every reason code, their order (worst wins) and the words
# shown in the web UI, API and MCP. Callers pass the facts they already have; nothing else decides
# a state or invents a label.
# ----------------------------------------------------------------------------------------------

EXACT = "exact"
ESTIMATED = "estimated"
UNKNOWN = "unknown"
INCOMPLETE = "incomplete"

# The four states in the order used in the API documentation. "Worst" for a total is the highest
# severity: exact < estimated < incomplete < unknown.
STATES = (EXACT, ESTIMATED, UNKNOWN, INCOMPLETE)
STATE_LABELS = {
    EXACT: "Exact",
    ESTIMATED: "Estimated",
    UNKNOWN: "Unknown",
    INCOMPLETE: "Incomplete",
}
STATE_SEVERITY = {
    EXACT: 0,
    ESTIMATED: 1,
    INCOMPLETE: 2,
    UNKNOWN: 3,
}

# Reason codes added by the data-quality model (#17) and the open issues that feed them.
#   - `price_missing` / `price_stale`: holding has no price / an old price (issue #111, #20).
#   - `classification_guessed`: a fund's tax class is a guess (issue #21 / PR #117).
#   - `fmv_2018_missing`: a pre-1-Feb-2018 lot has no 31-Jan-2018 value (issue #24).
#   - `units_mismatch`: a statement balance differs from the ledger (issue #14/#15).
PRICE_STALE = "price_stale"
CLASSIFICATION_GUESSED = "classification_guessed"
FMV_2018_MISSING = "fmv_2018_missing"
UNITS_MISMATCH = "units_mismatch"
# A term or tax reading the docs mark "not verified" (split shares, SGB term, ...).
HOLDING_PERIOD_UNVERIFIED = "holding_period_unverified"


@dataclass(frozen=True, slots=True)
class ReasonSpec:
    code: str
    label: str
    explanation: str
    state: str
    screen: str  # "/holdings", "/tax", "/inbox", "/reconcile"
    link_label: str


# Display/order of reason codes: worst states first, then the established #13/#14/#15 order.
_REASON_SPECS: dict[str, ReasonSpec] = {
    COST_UNKNOWN: ReasonSpec(
        COST_UNKNOWN,
        "Cost unknown",
        "The statement lists the units but not what was paid for them. Gain, return and tax leave "
        "them out rather than guessing.",
        UNKNOWN,
        "/holdings",
        "Enter cost & date",
    ),
    PURCHASE_DATE_UNKNOWN: ReasonSpec(
        PURCHASE_DATE_UNKNOWN,
        "Purchase date unknown",
        "The statement lists the units but not when they were bought. Holding period, XIRR and tax "
        "leave them out rather than guessing.",
        UNKNOWN,
        "/holdings",
        "Enter purchase date",
    ),
    SALE_PRICE_UNKNOWN: ReasonSpec(
        SALE_PRICE_UNKNOWN,
        "Sale price unknown",
        "The depository statement shows a sale but no price. Import the broker's tradebook or enter "
        "the sale amount; gain and tax stay empty until then.",
        UNKNOWN,
        "/tax",
        "Fix sale",
    ),
    DISPOSAL_VALUE_UNKNOWN: ReasonSpec(
        DISPOSAL_VALUE_UNKNOWN,
        "Transfer value unknown",
        "A transfer out has no amount, so the value of the units that left is not known. Enter the "
        "amount in the holding's transactions.",
        UNKNOWN,
        "/holdings",
        "Enter transfer value",
    ),
    PRICE_MISSING: ReasonSpec(
        PRICE_MISSING,
        "Price missing",
        "No price is stored for these units, so their value and returns cannot be worked out. Sync "
        "the price feeds or add a price.",
        UNKNOWN,
        "/inbox",
        "Sync prices",
    ),
    UNMATCHED_DISPOSAL: ReasonSpec(
        UNMATCHED_DISPOSAL,
        "No matching purchase",
        "A sale has no earlier purchase on record — an earlier statement may be missing. Gain and "
        "tax leave it out instead of guessing; add the earlier purchase or import the statement.",
        INCOMPLETE,
        "/tax",
        "Add earlier purchase",
    ),
    FMV_2018_MISSING: ReasonSpec(
        FMV_2018_MISSING,
        "31 Jan 2018 value missing",
        "These units were bought on or before 31 January 2018, but no 31-Jan-2018 fair-market value "
        "is stored, so the grandfathering step-up is left out. Add the 2018 value.",
        INCOMPLETE,
        "/holdings",
        "Add 2018 value",
    ),
    UNITS_MISMATCH: ReasonSpec(
        UNITS_MISMATCH,
        "Units mismatch",
        "The statement's closing units differ from the ledger's computed units. Fix the missing "
        "trade or opening lot in Reconcile before relying on this figure.",
        INCOMPLETE,
        "/reconcile",
        "Review Reconcile",
    ),
    PRICE_STALE: ReasonSpec(
        PRICE_STALE,
        "Price is old",
        "The latest price is older than the limit for this kind of holding. The value is estimated "
        "from that old price; sync the price feeds to refresh it.",
        ESTIMATED,
        "/inbox",
        "Sync prices",
    ),
    CLASSIFICATION_GUESSED: ReasonSpec(
        CLASSIFICATION_GUESSED,
        "Tax class guessed",
        "The fund's tax class is a guess because its AMFI category is not known. The tax shown is "
        "an estimate; sync the fund list or set the tax class yourself.",
        ESTIMATED,
        "/holdings",
        "Set tax class",
    ),
    HOLDING_PERIOD_UNVERIFIED: ReasonSpec(
        HOLDING_PERIOD_UNVERIFIED,
        "Holding period not verified",
        "The holding period rests on a reading the docs mark not verified (for example split "
        "shares). Treat the term and tax as an estimate.",
        ESTIMATED,
        "/tax",
        "Review tax",
    ),
}
# The codes in output order (worst first, then established order), one place for every reader.
REASON_ORDER: tuple[str, ...] = (
    COST_UNKNOWN,
    PURCHASE_DATE_UNKNOWN,
    SALE_PRICE_UNKNOWN,
    DISPOSAL_VALUE_UNKNOWN,
    PRICE_MISSING,
    UNMATCHED_DISPOSAL,
    FMV_2018_MISSING,
    UNITS_MISMATCH,
    PRICE_STALE,
    CLASSIFICATION_GUESSED,
    HOLDING_PERIOD_UNVERIFIED,
)
_REASON_INDEX = {code: i for i, code in enumerate(REASON_ORDER)}


@dataclass(frozen=True, slots=True)
class QualityReason:
    """One reason once, with how many items it affects and their value (None = amount unknown)."""

    code: str
    count: int = 1
    value: Decimal | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class Quality:
    state: str
    reasons: tuple[QualityReason, ...] = ()
    label: str = ""
    note: str | None = None
    link_path: str | None = None
    link_label: str | None = None

    @property
    def exact(self) -> bool:
        return self.state == EXACT and not self.reasons

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(r.code for r in self.reasons)


def _pct_pan_id(pan_id: str | None) -> str | None:
    """Only the opaque p<12 digits> id may ever enter a link; a raw PAN never does."""
    if pan_id and re.fullmatch(r"p[0-9]{12}", pan_id):
        return pan_id
    return None


def _link_for(
    screen: str,
    *,
    pan_id: str | None = None,
    instrument_id: int | None = None,
    extra: dict[str, str] | None = None,
) -> str:
    # Screen paths only: deterministic across databases and never a PAN (not even an id that
    # could differ between the Web API and an MCP tool reading another copy).
    return screen


def _reason_link(
    code: str,
    *,
    pan_id: str | None = None,
    instrument_id: int | None = None,
) -> tuple[str, str]:
    spec = _REASON_SPECS[code]
    return _link_for(spec.screen, pan_id=pan_id, instrument_id=instrument_id), spec.link_label


def _reason_sort(code: str) -> tuple[int, int, str]:
    spec = _REASON_SPECS.get(code)
    rank = STATE_SEVERITY[spec.state] if spec else 1
    return (-rank, _REASON_INDEX.get(code, 999), code)


def make_reason(
    code: str,
    *,
    count: int = 1,
    value: Decimal | None = None,
    detail: str | None = None,
) -> QualityReason:
    if code not in _REASON_SPECS:
        raise ValueError(f"Unknown quality reason code: {code!r}")
    return QualityReason(code=code, count=max(1, int(count)), value=value, detail=detail)


def merge_reasons(reasons: Collection[QualityReason]) -> tuple[QualityReason, ...]:
    """Merge the same code once: counts add; a value is summed only when every amount is known."""
    grouped: dict[str, dict[str, object]] = {}
    for r in reasons:
        slot = grouped.setdefault(r.code, {"count": 0, "value": _ZERO, "unknown": False, "detail": None})
        slot["count"] = int(slot["count"]) + max(1, int(r.count))
        if r.value is None:
            slot["unknown"] = True
        else:
            slot["value"] = slot["value"] + r.value
        if r.detail and not slot["detail"]:
            slot["detail"] = r.detail
    out = [
        QualityReason(
            code=code,
            count=int(slot["count"]),
            value=None if slot["unknown"] else slot["value"],
            detail=slot["detail"],  # type: ignore[arg-type]
        )
        for code, slot in grouped.items()
    ]
    out.sort(key=lambda r: _reason_sort(r.code))
    return tuple(out)


def worst_state(states: Collection[str]) -> str:
    """The worst state by severity (exact < estimated < incomplete < unknown)."""
    if not states:
        return EXACT
    return max(states, key=lambda s: STATE_SEVERITY.get(s, 0))


def _state_of(reasons: Collection[QualityReason], *, figure_known: bool = True, cap_unknown: bool = False) -> str:
    if not figure_known:
        return UNKNOWN
    if not reasons:
        return EXACT
    state = worst_state([_REASON_SPECS[r.code].state for r in reasons])
    if cap_unknown and state == UNKNOWN:
        return INCOMPLETE
    return state


def _label_for(state: str, reasons: Collection[QualityReason]) -> str:
    codes = {r.code for r in reasons}
    if not codes:
        return STATE_LABELS[state]
    if codes == {COST_UNKNOWN, PURCHASE_DATE_UNKNOWN}:
        return "Cost & date unknown"
    if len(codes) == 1:
        return _REASON_SPECS[next(iter(codes))].label
    return STATE_LABELS[state]


def _fmt_value(value: Decimal | None) -> str:
    if value is None:
        return "affected value not known"
    return f"affected value ₹{value:,.2f}"


def _note_for(state: str, reasons: Collection[QualityReason], *, empty: bool, empty_note: str | None) -> str:
    if empty:
        return empty_note or "No holdings yet — there is nothing to judge."
    if state == EXACT and not reasons:
        return "All inputs are known."
    parts = [
        f"{_REASON_SPECS[r.code].label}: {r.count} {'item' if r.count == 1 else 'items'}, {_fmt_value(r.value)}"
        for r in reasons
    ]
    body = "; ".join(parts)
    if state == UNKNOWN:
        return f"Unknown — cannot be given. {body}."
    if state == INCOMPLETE:
        return f"Incomplete — leaves something out. {body}."
    return f"Estimated. {body}."


def build_quality(
    reasons: Collection[QualityReason],
    *,
    figure_known: bool = True,
    cap_unknown: bool = False,
    empty: bool = False,
    pan_id: str | None = None,
    instrument_id: int | None = None,
    link_path: str | None = None,
    link_label: str | None = None,
    note: str | None = None,
) -> Quality:
    """Turn reasons into a state, plain-language note and one fix link (worst reason first)."""
    merged = merge_reasons(reasons)
    state = _state_of(merged, figure_known=figure_known, cap_unknown=cap_unknown)
    if empty:
        state = UNKNOWN
    if state == EXACT:
        link_path, link_label = None, None
    elif link_path is None and merged:
        link_path, link_label = _reason_link(
            merged[0].code, pan_id=pan_id, instrument_id=instrument_id
        )
    return Quality(
        state=state,
        reasons=merged,
        label=_label_for(state, merged),
        note=note if note is not None else _note_for(state, merged, empty=empty, empty_note=None),
        link_path=link_path,
        link_label=link_label,
    )


def exact_quality(*, note: str | None = "All inputs are known.") -> Quality:
    return Quality(
        state=EXACT,
        reasons=(),
        label=STATE_LABELS[EXACT],
        note=note,
        link_path=None,
        link_label=None,
    )


def empty_quality(note: str | None = None) -> Quality:
    """An empty portfolio has no figures to judge: unknown, never exact (#17)."""
    return Quality(
        state=UNKNOWN,
        reasons=(),
        label=STATE_LABELS[UNKNOWN],
        note=note or "No holdings yet — there is nothing to judge.",
        link_path=None,
        link_label=None,
    )


def _reason_note(r: QualityReason) -> str:
    spec = _REASON_SPECS[r.code]
    detail = f" {r.detail.strip()}" if r.detail and r.detail.strip() else ""
    # Repeated so every reader says how much is affected, in plain words.
    amount = _fmt_value(r.value)
    return f"{spec.explanation}{detail} {r.count} {'item' if r.count == 1 else 'items'} affected; {amount}."


def quality_payload(
    q: Quality,
    *,
    pan_id: str | None = None,
    instrument_id: int | None = None,
) -> dict[str, object]:
    """JSON-safe shape shared by the Web API and MCP, so both say exactly the same thing."""
    return {
        "state": q.state,
        "label": q.label or STATE_LABELS[q.state],
        "note": q.note,
        "link_path": q.link_path,
        "link_label": q.link_label,
        "reasons": [
            {
                "code": r.code,
                "label": _REASON_SPECS[r.code].label,
                "note": _reason_note(r),
                "count": r.count,
                "value": f"{r.value:.2f}" if r.value is not None else None,
                "value_unknown": r.value is None,
                "link_path": _reason_link(
                    r.code, pan_id=pan_id, instrument_id=instrument_id
                )[0],
                "link_label": _reason_link(
                    r.code, pan_id=pan_id, instrument_id=instrument_id
                )[1],
            }
            for r in q.reasons
        ],
    }


# ----------------------------------------------------------------------------------------------
# Price freshness: one definition of "old" per kind of instrument (#17).
# Uses the existing feed staleness limits in core.config (calendar days, so weekends and holidays
# are included): AMFI NAV for funds, NSE Bhavcopy for listed shares/ETFs/SGBs.
# ----------------------------------------------------------------------------------------------

PRICE_STALE_AFTER_DAYS: dict[str, int] = {
    "mutual_fund": int(DEFAULT_STALENESS_DAYS["amfi_nav"]),
    "equity": int(DEFAULT_STALENESS_DAYS["nse_bhavcopy"]),
    "etf": int(DEFAULT_STALENESS_DAYS["nse_bhavcopy"]),
    "sgb": int(DEFAULT_STALENESS_DAYS["nse_bhavcopy"]),
}
# Instruments valued from the ledger itself (EPF/PPF/custom valuation) have no feed price.
_LEDGER_VALUED_KINDS = frozenset({"epf", "ppf", "custom", "benchmark"})


def price_stale_days(kind: str | None) -> int | None:
    """The one limit, in calendar days, for a kind of instrument's price to be old."""
    if kind is None:
        return None
    return PRICE_STALE_AFTER_DAYS.get(kind)


def price_is_stale(kind: str | None, price_date: date | None, as_of: date) -> bool:
    """True when `price_date` is older than the one limit for this kind (weekends/holidays included)."""
    limit = price_stale_days(kind)
    if limit is None or price_date is None or kind in _LEDGER_VALUED_KINDS:
        return False
    return (as_of - price_date).days > limit


# ----------------------------------------------------------------------------------------------
# Builders from the data the engine already returns.
# ----------------------------------------------------------------------------------------------


def _scheme_basis_for_quality(ledger, instrument_id: int, on_date: date) -> str:
    # Local import avoids the engine -> quality import cycle at module load.
    from chavanni.core.ledger.engine import scheme_basis_on

    return scheme_basis_on(ledger, instrument_id, on_date)


def fmv_2018_applies(ledger, instrument_id: int, acq_date: date | None) -> bool:
    """Whether the 31-Jan-2018 grandfathering rule applies to this acquisition (and value is needed)."""
    if acq_date is None or acq_date > date(2018, 1, 31):
        return False
    inst = ledger.instruments.get(instrument_id)
    if inst is None:
        return False
    # Section 112A equity LTCG: listed equity/ETF or an equity-oriented fund. The engine's own
    # scheme basis decides (one place); gold/debt funds are not 112A.
    return _scheme_basis_for_quality(ledger, instrument_id, acq_date) == "equity_oriented"


def fmv_2018_missing(ledger, instrument_id: int, acq_date: date | None) -> bool:
    return (
        fmv_2018_applies(ledger, instrument_id, acq_date)
        and instrument_id not in ledger.nav_2018
    )


def event_quality(ledger, ev, *, pan_id: str | None = None) -> Quality:
    """Quality of one ledger event (cost/date knowledge, or a disposal with an unknown value)."""
    from chavanni.core.ledger.engine import ACQUISITION_EVENTS, event_facts
    from chavanni.core.ledger.settlement import is_market_sale

    reasons: list[QualityReason] = []
    if ev.event_type in ACQUISITION_EVENTS:
        facts = event_facts(ledger, ev)
        if not facts.cost_known:
            reasons.append(make_reason(COST_UNKNOWN, value=None, detail=facts.note))
        if not facts.acquired_known:
            reasons.append(
                make_reason(
                    PURCHASE_DATE_UNKNOWN,
                    value=ev.amount + ev.fees if facts.cost_known and ev.amount > _ZERO else None,
                    detail=facts.note,
                )
            )
    elif is_market_sale(ev.event_type, ev.detail):
        reasons.append(make_reason(SALE_PRICE_UNKNOWN))
    elif ev.event_type == "TRANSFER_OUT" and ev.amount == _ZERO and not ev.detail.get("merger"):
        reasons.append(make_reason(DISPOSAL_VALUE_UNKNOWN))
    figure_known = not any(
        _REASON_SPECS[r.code].state == UNKNOWN for r in reasons
    )
    q = build_quality(
        reasons,
        figure_known=figure_known if reasons else True,
        pan_id=pan_id,
        instrument_id=ev.instrument_id,
    )
    if not reasons:
        return exact_quality(note="This transaction has all its inputs.")
    return q


def _is_guessed(obj) -> bool:
    """One flag for a guessed fund tax class, whichever field a caller/PR #117 provides."""
    return bool(
        getattr(obj, "classification_guessed", False) is True
        or getattr(obj, "guessed", False) is True
        or getattr(obj, "scheme_basis_source", None) == "guess"
        or getattr(obj, "basis_source", None) == "guess"
    )


def lot_quality(
    ledger,
    lot,
    *,
    price: Decimal | None = None,
    scheme_basis: str | None = None,
    pan_id: str | None = None,
    classification_guessed: bool = False,
    rule_note: str | None = None,
) -> Quality:
    """Quality of one open lot: cost/date knowledge, 31-Jan-2018 value, split/unverified term."""
    value = lot.remaining_units * price if price is not None else None
    reasons: list[QualityReason] = []
    detail = lot.quality_note
    if not lot.cost_known:
        reasons.append(make_reason(COST_UNKNOWN, value=value, detail=detail))
    if not lot.acquired_known:
        reasons.append(make_reason(PURCHASE_DATE_UNKNOWN, value=value, detail=detail))
    if lot.acquired_known and fmv_2018_missing(ledger, lot.instrument_id, lot.acq_date):
        reasons.append(make_reason(FMV_2018_MISSING, value=value))
    # A split lot (or an SGB term) rests on a reading the docs mark not verified (#116 / #60).
    if getattr(lot, "split_date", None) is not None or rule_note:
        reasons.append(make_reason(HOLDING_PERIOD_UNVERIFIED, value=value, detail=rule_note))
    # PR #117 (still open): `scheme_basis_source == "guess"` is connected when that field exists.
    if classification_guessed or _is_guessed(lot):
        reasons.append(make_reason(CLASSIFICATION_GUESSED, value=value))
    return build_quality(
        reasons,
        figure_known=True,
        pan_id=pan_id,
        instrument_id=lot.instrument_id,
    )


def _instrument_event_reasons(ledger, instrument_id: int, pan: str | None) -> list[QualityReason]:
    """Event-level disposal reasons for a holding's instrument in scope (unknowns never guessed)."""
    from chavanni.core.ledger.settlement import is_market_sale

    out: list[QualityReason] = []
    seen_sale = False
    seen_transfer = False
    for ev in ledger.events:
        if ev.instrument_id != instrument_id or ev.trade_date > ledger.as_of:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        if not seen_sale and is_market_sale(ev.event_type, ev.detail):
            out.append(make_reason(SALE_PRICE_UNKNOWN))
            seen_sale = True
        if (
            not seen_transfer
            and ev.event_type == "TRANSFER_OUT"
            and ev.amount == _ZERO
            and not ev.detail.get("merger")
        ):
            out.append(make_reason(DISPOSAL_VALUE_UNKNOWN))
            seen_transfer = True
    return out


def _reconcile_mismatches_for(
    reconcile_rows, instrument_id: int
) -> list:
    return [
        r
        for r in reconcile_rows or ()
        if getattr(r, "instrument_id", None) == instrument_id
        and getattr(r, "status", None) == "mismatch"
    ]


def holding_quality(
    ledger,
    h,
    *,
    replay=None,
    reconcile_rows=(),
    pan: str | None = None,
    pan_id: str | None = None,
    classification_guessed: bool = False,
) -> Quality:
    """Quality of one holding summary, built from the engine's existing fields."""
    reasons: list[QualityReason] = []
    price = h.latest_price
    market_value = h.market_value
    has_units = h.units is not None and h.units > _ZERO
    cost_value = (
        h.cost_unknown_units * price
        if price is not None and getattr(h, "cost_unknown_units", _ZERO) > _ZERO
        else (market_value if market_value is not None else None)
    )
    if not h.cost_known:
        reasons.append(make_reason(COST_UNKNOWN, value=cost_value, detail=h.quality_note))
    if not h.acquired_known:
        reasons.append(make_reason(PURCHASE_DATE_UNKNOWN, value=market_value, detail=h.quality_note))
    if h.unmatched_sales:
        reasons.append(make_reason(UNMATCHED_DISPOSAL, count=len(h.unmatched_sales)))
    if has_units and h.latest_price is None and h.market_value is None:
        reasons.append(make_reason(PRICE_MISSING))
    elif (
        h.latest_price is not None
        and h.price_date is not None
        and getattr(h, "price_source", None) != "ledger"
        and price_is_stale(h.kind, h.price_date, ledger.as_of)
    ):
        reasons.append(make_reason(PRICE_STALE, value=market_value))
    reasons.extend(_instrument_event_reasons(ledger, h.instrument_id, pan))
    # 31-Jan-2018 value missing on an open pre-2018 equity lot; split term not verified (#116).
    rep = replay
    if rep is None:
        from chavanni.core.ledger.engine import replay_lots

        rep = replay_lots(ledger)
    fmv_lots = []
    split_lots = []
    for lot in rep.open_lots:
        if lot.instrument_id != h.instrument_id or lot.remaining_units <= _ZERO:
            continue
        if pan and lot.owner_pan != pan:
            continue
        if lot.acquired_known and fmv_2018_missing(ledger, lot.instrument_id, lot.acq_date):
            fmv_lots.append(lot)
        if getattr(lot, "split_date", None) is not None:
            split_lots.append(lot)
    if fmv_lots:
        units = sum((lot.remaining_units for lot in fmv_lots), _ZERO)
        reasons.append(
            make_reason(
                FMV_2018_MISSING,
                count=len(fmv_lots),
                value=units * price if price is not None else None,
            )
        )
    if split_lots:
        units = sum((lot.remaining_units for lot in split_lots), _ZERO)
        reasons.append(
            make_reason(
                HOLDING_PERIOD_UNVERIFIED,
                count=len(split_lots),
                value=units * price if price is not None else None,
            )
        )
    mismatch_rows = _reconcile_mismatches_for(reconcile_rows, h.instrument_id)
    if mismatch_rows:
        reasons.append(
            make_reason(
                UNITS_MISMATCH,
                count=len(mismatch_rows),
                value=market_value,
            )
        )
    if classification_guessed or _is_guessed(h):
        reasons.append(make_reason(CLASSIFICATION_GUESSED, value=market_value))
    # Keep every reason the one returns rule (returns_left_out) gives, including a sold-out
    # instrument's history reason (issue #84) and a missing current price (issue #111).
    covered = {r.code for r in reasons}
    for code in getattr(h, "xirr_left_out_reasons", ()):
        if code in covered:
            continue
        reasons.append(make_reason(code, value=None if code == PRICE_MISSING else market_value))
        covered.add(code)
    return build_quality(
        reasons,
        figure_known=True,
        pan_id=pan_id,
        instrument_id=h.instrument_id,
    )


def reconcile_row_quality(row, *, pan_id: str | None = None) -> Quality:
    if getattr(row, "status", None) == "mismatch":
        return build_quality(
            [
                make_reason(
                    UNITS_MISMATCH,
                    value=getattr(row, "reported_value", None),
                )
            ],
            figure_known=True,
            pan_id=pan_id,
        )
    return exact_quality(note="Statement units match the ledger.")


def realized_row_quality(ledger, row, *, pan_id: str | None = None) -> Quality:
    """Quality of one complete realized-gain tax row."""
    reasons: list[QualityReason] = []
    value = row.sale_consideration
    guessed = _is_guessed(row)
    if guessed:
        reasons.append(make_reason(CLASSIFICATION_GUESSED, value=value))
    rule_note = getattr(row, "rule_note", None)
    if rule_note and not guessed:
        reasons.append(make_reason(HOLDING_PERIOD_UNVERIFIED, value=value, detail=rule_note))
    if (
        getattr(row, "section", None) == "112A"
        and fmv_2018_missing(ledger, row.instrument_id, getattr(row, "acq_date", None))
    ):
        reasons.append(make_reason(FMV_2018_MISSING, value=value))
    return build_quality(
        reasons,
        figure_known=True,
        pan_id=pan_id,
        link_path=_link_for("/tax", pan_id=pan_id),
        link_label="Review tax",
    )


def incomplete_row_quality(row, *, pan_id: str | None = None) -> Quality:
    """Quality of one left-out sale: the gain cannot be given, so the state is unknown."""
    reasons = [make_reason(code, value=row.sale_consideration) for code in row.reasons]
    if _is_guessed(row):
        reasons.append(make_reason(CLASSIFICATION_GUESSED, value=row.sale_consideration))
    return build_quality(
        reasons,
        figure_known=False,
        pan_id=pan_id,
        link_path=_link_for("/tax", pan_id=pan_id),
        link_label="Fix sale",
    )


def gains_report_quality(
    ledger,
    report,
    *,
    pan_id: str | None = None,
    tax: bool = False,
) -> Quality:
    """Quality of the realized gains totals (or the tax estimate built on them)."""
    reasons: list[QualityReason] = []
    for row in report.rows:
        qrow = realized_row_quality(ledger, row, pan_id=pan_id)
        reasons.extend(qrow.reasons)
    for ir in report.incomplete_rows:
        qir = incomplete_row_quality(ir, pan_id=pan_id)
        reasons.extend(qir.reasons)
    # `report.rows`/`incomplete_rows` follow rows_filter; `excluded_sales_count` is PAN-wide.
    # The caller passes an all-assets report for quality when a bucket filter is in use.
    has_complete = bool(report.rows)
    has_incomplete = bool(report.incomplete_rows)
    if not has_complete and not has_incomplete:
        return empty_quality("No realized gains in this financial year — there is nothing to judge.")
    figure_known = has_complete or not has_incomplete
    if tax and has_complete and report.excluded_sales_count:
        # Estimated tax leaves out the same sales as the gain totals: keep the reasons above.
        pass
    return build_quality(
        reasons,
        figure_known=figure_known,
        cap_unknown=figure_known,
        pan_id=pan_id,
        link_path=_link_for("/tax", pan_id=pan_id),
        link_label="Review tax" if tax else "Review gains",
    )


def harvest_candidate_quality(ledger, cand, *, pan_id: str | None = None) -> Quality:
    reasons: list[QualityReason] = []
    value = getattr(cand, "market_value", None)
    guessed = _is_guessed(cand)
    if guessed:
        reasons.append(make_reason(CLASSIFICATION_GUESSED, value=value))
    rule_note = getattr(cand, "rule_note", None)
    if rule_note and not guessed:
        reasons.append(make_reason(HOLDING_PERIOD_UNVERIFIED, value=value, detail=rule_note))
    if fmv_2018_missing(ledger, cand.instrument_id, getattr(cand, "acq_date", None)):
        reasons.append(make_reason(FMV_2018_MISSING, value=value))
    return build_quality(
        reasons,
        figure_known=True,
        pan_id=pan_id,
        link_path=_link_for("/tax", pan_id=pan_id),
        link_label="Review tax",
    )


def returns_quality(
    left_out,
    holdings: Collection,
    holding_qualities: Mapping[int, Quality],
    *,
    mode: str = "xirr",
    figure_known: bool = True,
    empty: bool = False,
    pan_id: str | None = None,
) -> Quality:
    """Quality of XIRR or TWR from the one `returns_left_out` rule (`mode` = xirr | twr).

    One reason once with the number of instruments left out for it and their current market value
    where known; a missing price has no known value. Reasons that make a return an estimate
    (`price_stale`, `classification_guessed`, ...) are carried from the holding qualities.
    """
    if empty:
        return empty_quality()
    ids = left_out.xirr_ids if mode == "xirr" else left_out.twr_ids
    values_by_id = {h.instrument_id: h.market_value for h in holdings}
    reasons: list[QualityReason] = []
    for code in RETURN_LEFT_OUT_LABELS:
        if mode != "xirr" and code not in TWR_LEFT_OUT_REASONS:
            continue
        affected = [i for i in ids if code in left_out.reasons.get(i, ())]
        if not affected:
            continue
        vals = [values_by_id.get(i) for i in affected]
        value = None if any(v is None for v in vals) else sum(vals, _ZERO)  # type: ignore[arg-type]
        reasons.append(make_reason(code, count=len(affected), value=value))
    estimate_codes = {
        PRICE_STALE,
        CLASSIFICATION_GUESSED,
        FMV_2018_MISSING,
        UNITS_MISMATCH,
        HOLDING_PERIOD_UNVERIFIED,
    }
    for q in holding_qualities.values():
        for r in q.reasons:
            if r.code in estimate_codes:
                reasons.append(r)
    return build_quality(
        reasons,
        figure_known=figure_known,
        cap_unknown=figure_known,
        empty=False,
        pan_id=pan_id,
    )


def total_quality(
    parts,
    *,
    figure_known: bool = True,
    empty: bool = False,
    pan_id: str | None = None,
    link_path: str | None = None,
    link_label: str | None = None,
    cap_unknown: bool = True,
) -> Quality:
    """A total takes the worst state of its parts, keeping every reason once with its count/value.

    A total that can still be given is never called unknown because one part is unknown: it is
    incomplete and says what it leaves out. A total whose figure cannot be given (or an empty
    portfolio) is unknown, never exact.
    """
    if empty:
        return empty_quality()
    reasons: list[QualityReason] = []
    for part in parts:
        if isinstance(part, Quality):
            reasons.extend(part.reasons)
        else:
            reasons.extend(part)
    return build_quality(
        reasons,
        figure_known=figure_known,
        cap_unknown=cap_unknown,
        pan_id=pan_id,
        link_path=link_path,
        link_label=link_label,
    )


def provenance_dates(ledger, holdings_list, *, lookthrough=None) -> dict[str, object]:
    """Price, statement and look-through dates for the API and MCP (issue #17).

    Same values for Web and MCP: distinct latest price dates of the holdings in scope, the latest
    imported statement date per source kind, and the months of fund portfolio disclosures read.
    """
    price_dates = sorted(
        {h.price_date.isoformat() for h in holdings_list if getattr(h, "price_date", None)}
    )
    statement_dates = {
        k: d.isoformat() for k, d in sorted(ledger.import_latest_dates.items())
    }
    held_ids = {h.instrument_id for h in holdings_list}
    look_through_dates = []
    for inst_id in sorted(held_ids):
        rows = ledger.mf_holdings.get(inst_id) or []
        if not rows:
            continue
        months = sorted({r.month for r in rows})
        sources = sorted({r.source for r in rows})
        look_through_dates.append(
            {
                "instrument_id": inst_id,
                "months": months,
                "latest_month": months[-1] if months else None,
                "sources": sources,
            }
        )
    return {
        "price_dates": price_dates,
        "statement_dates": statement_dates,
        "look_through_dates": look_through_dates,
    }
