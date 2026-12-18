"""Whether a lot's cost and purchase date are known (issue #13).

A demat or summary CAS lists the units held and their market value, not what they cost or when
they were bought. A CDSL credit says units arrived, not what they cost. The importers still have to
store some amount and date on the event, so this module says which of those are facts:

- `cost_known`: the event's amount (plus fees) is what was paid for the units.
- `acquired_known`: the acquisition date (`original_acq_date` in the detail, else the trade date)
  is the real purchase date.

Statement importers write both flags into the event `detail` when a fact may be unknown. The user supplies the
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
OPENING_PARTIAL_NOTE = (
    "Only the units not already in your records were added from this statement balance; "
    "their cost and purchase date are unknown."
)

_FOLIO_SEPARATOR_RE = re.compile(r"[\s/\-]+")
_UNNUMBERED_FOLIO_KEYS = frozenset({"", "SOAMF", "UNKNOWN"})


def normalize_folio_key(folio: str) -> str:
    """Compare folio numbers without spaces, slashes or dashes."""
    return _FOLIO_SEPARATOR_RE.sub("", str(folio or "")).upper()


def is_unnumbered_folio(folio: str) -> bool:
    """True for a balance/folder with no folio number (the parser uses SOA-MF)."""
    return normalize_folio_key(folio) in _UNNUMBERED_FOLIO_KEYS


def plain_units(value: Decimal) -> str:
    if value == Decimal("0"):
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def statement_balance_note(statement_units: Decimal, explained: Decimal) -> str | None:
    """The note shown where a statement balance event is listed (only when some was already known)."""
    if explained <= Decimal("0"):
        return None
    return (
        f"Statement says {plain_units(statement_units)} units, "
        f"{plain_units(explained)} already in your records."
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


def acquisition_facts(
    event_type: str,
    detail: Mapping[str, object],
    amount: Decimal,
    fees: Decimal,
) -> AcquisitionFacts:
    """Read acquisition flags, with unknown cost as the default for zero-cost non-bonus credits."""
    zero_cost_transfer = (
        event_type == "TRANSFER_IN" and amount + fees == 0 and not is_bonus_credit(detail)
    )
    cost_known = detail.get(COST_KNOWN_KEY, not zero_cost_transfer) is not False
    acquired_known = detail.get(
        ACQUIRED_KNOWN_KEY, not zero_cost_transfer or bool(detail.get(ACQUIRED_ON_KEY))
    ) is not False
    if cost_known and acquired_known:
        return KNOWN
    note = None
    if event_type == "OPENING_LOT" and is_opening_balance(detail):
        note = OPENING_BALANCE_NOTE
    elif event_type == "TRANSFER_IN" and (
        zero_cost_transfer or detail.get("cdsl_depository_txn") or detail.get("transfer_reason")
    ):
        note = TRANSFER_NOTE
    return AcquisitionFacts(cost_known=cost_known, acquired_known=acquired_known, note=note)
