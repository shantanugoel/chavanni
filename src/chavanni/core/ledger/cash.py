"""Shared rules for investments whose value comes from recorded cash movements."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

FIXED_DEPOSIT_KIND = "fixed_deposit"
CASH_LEDGER_KINDS = frozenset({"epf", "ppf", FIXED_DEPOSIT_KIND})


def is_summary_deposit(kind: str, metadata: Mapping[str, object]) -> bool:
    terms = metadata.get("fixed_deposit")
    return kind == FIXED_DEPOSIT_KIND and isinstance(terms, dict) and terms.get("tracking") == "summary"


def validate_fixed_deposit_event(
    event_type: str, *, amount: Decimal, fees: Decimal, quantity: Decimal, price: Decimal,
    summary: bool = False,
) -> None:
    """Validate explicit movements or as-of balances (in the deposit currency), one placeholder unit."""
    if summary:
        if event_type != "VALUATION":
            raise ValueError("A summary fixed deposit only accepts an as-of balance.")
        if amount < 0:
            raise ValueError("An as-of FD balance cannot be negative.")
    elif event_type not in ("CONTRIBUTION", "INTEREST", "WITHDRAWAL"):
        raise ValueError(
            "Fixed deposits support CONTRIBUTION, INTEREST credited to the deposit, "
            "and WITHDRAWAL."
        )
    elif amount <= 0:
        raise ValueError("Enter a fixed-deposit amount greater than zero.")
    if quantity != 1 or price != 1:
        raise ValueError("Enter fixed-deposit amounts using quantity 1 and price 1.")
    if fees != 0:
        raise ValueError("Fixed deposits do not support a separate fee amount.")
