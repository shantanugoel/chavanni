"""Rounding of worked-out amounts, the same whatever the order of the rows behind them.

Dividing a cost into parts leaves noise in the last of the 28 digits, and that noise depends on the
order of the sales. It must not decide which way an exact half paisa is rounded: the same trades
would then show two different gains. Round every worked-out cost or gain with `to_paisa()`.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Context, Decimal

PAISE = Decimal("0.01")
_KEPT = Decimal("1E-12")
_CONTEXT = Context(prec=60)


def without_noise(value: Decimal) -> Decimal:
    return value.quantize(_KEPT, rounding=ROUND_HALF_UP, context=_CONTEXT)


def to_paisa(value: Decimal) -> Decimal:
    return without_noise(value).quantize(PAISE, rounding=ROUND_HALF_UP, context=_CONTEXT)
