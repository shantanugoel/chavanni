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
from decimal import Decimal

COST_UNKNOWN = "cost_unknown"
PURCHASE_DATE_UNKNOWN = "purchase_date_unknown"
# A depository debit that says it was a market sale but gives no price (issue #14).
SALE_PRICE_UNKNOWN = "sale_price_unknown"
# A taxable sale larger than the units bought on or before its date (issue #15).
UNMATCHED_DISPOSAL = "unmatched_disposal"
# A transfer out (not a fund merger) recorded with no amount, so what the units were worth is not
# known (issue #84).
DISPOSAL_VALUE_UNKNOWN = "disposal_value_unknown"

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
    UNMATCHED_DISPOSAL: "a sale has no matching earlier purchase",
}
# Reasons that also leave an instrument out of TWR: the units left, but what they fetched is unknown
# or has no purchase behind it. An unknown cost is not one: TWR values those units at market.
TWR_LEFT_OUT_REASONS = frozenset({SALE_PRICE_UNKNOWN, DISPOSAL_VALUE_UNKNOWN, UNMATCHED_DISPOSAL})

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
