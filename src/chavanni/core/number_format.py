"""Rupees and units as people in India write them, for sentences and printed pages.

API values, CSV files and stored values stay plain numbers.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
from typing import Any

from chavanni.core.rounding import without_noise

_CONTEXT = Context(prec=60)


def _grouped(digits: str) -> str:
    """Digits in the Indian grouping: 49398115 becomes 4,93,98,115."""
    head, last_three = digits[:-3], digits[-3:]
    pairs: list[str] = []
    while head:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([*pairs, last_three])


def format_inr(amount: Decimal, decimals: int = 0) -> str:
    """₹4,93,98,115.20, rounded half up like every other figure (`to_paisa`)."""
    value = without_noise(amount).quantize(
        Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP, context=_CONTEXT
    )
    whole, dot, frac = format(value.copy_abs(), "f").partition(".")
    return f"{'−' if value < 0 else ''}₹{_grouped(whole)}{dot}{frac}"


def format_units(value: Decimal, decimals: int | None = None) -> str:
    """12,34,567.891 units, without zeros at the end unless `decimals` asks for a fixed number."""
    if decimals is not None:
        value = value.quantize(Decimal(1).scaleb(-decimals), context=_CONTEXT)
    whole, dot, frac = format(value.copy_abs(), "f").partition(".")
    if decimals is None:
        frac = frac.rstrip("0")
        dot = "." if frac else ""
    return f"{'−' if value < 0 else ''}{_grouped(whole)}{dot}{frac}"


def plain_decimal(value: Decimal) -> str:
    """A Decimal as exact plain digits without trailing fractional zeros or an exponent."""
    if value == 0:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def unit_change_texts(before: Decimal, after: Decimal) -> tuple[str, str, str]:
    """Units before, after and the difference as plain digits, never hiding that they differ.

    A figure with at most the 8 places a person can enter is exact. A split or merger can leave an
    endless fraction, which is cut to 4 places, or to as many as it takes to show the change.
    """

    def text(value: Decimal, places: int) -> str:
        full = plain_decimal(value)
        if len(full.partition(".")[2]) <= 8:
            return full
        step = Decimal(1).scaleb(-places)
        return plain_decimal(value.quantize(step, rounding=ROUND_HALF_UP, context=_CONTEXT))

    delta = after - before
    for places in (4, 8):
        shown = (text(before, places), text(after, places), text(delta, places))
        if before == after or (shown[0] != shown[1] and shown[2] != "0"):
            return shown
    return plain_decimal(before), plain_decimal(after), plain_decimal(delta)


def normalized_decimal(value: Decimal) -> str:
    """Plain digits after rounding to the context's 28 digits. Saved dedup keys depend on this text."""
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def format_decimal_min_places(value: Decimal, min_places: int) -> str:
    """Exact decimal text with at least ``min_places`` decimals and no trailing noise beyond that."""
    if value == 0:
        value = Decimal("0")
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


def plain_detail_decimal(detail: Mapping[str, Any], key: str) -> str | None:
    """An event detail as a plain number, or as stored when it isn't one."""
    raw = detail.get(key)
    if raw is None or raw == "":
        return None
    try:
        return plain_decimal(Decimal(str(raw)))
    except InvalidOperation:
        return str(raw)
