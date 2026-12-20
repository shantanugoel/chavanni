"""Small review points from PR #178: damaged trade-time cells and offsets."""

from __future__ import annotations

import time

from chavanni.core.ledger import settlement


def test_parse_trade_time_refuses_impossible_offsets():
    parse = settlement.parse_trade_time_key
    # Offset more than 14 hours is impossible, both in ISO and in the printed date form.
    for text in (
        "2024-01-10T09:30:00+14:01",
        "2024-01-10T09:30:00+15:00",
        "2024-01-10T09:30:00-14:01",
        "10-01-2024 09:30:00 +14:01",
        "10-01-2024 09:30:00 +15:00",
        "10-01-2024 09:30:00 -15:00",
        "10-01-2024 09:30:00 +9999",
        "10-01-2024 09:30:00 +05:60",
    ):
        assert parse(text) is None, text
    # The largest valid offsets still work.
    assert parse("2024-01-10T09:30:00+14:00") == 3600 * 1_000_000
    assert parse("10-01-2024 09:30:00 +14:00") == 3600 * 1_000_000
    assert parse("10-01-2024 09:30:00 -14:00") == 18000 * 1_000_000
    # Converting at the date limits can overflow: treat as no readable time, never crash.
    for text in (
        "0001-01-01T00:00:00+14:00",
        "9999-12-31T23:59:59-14:00",
    ):
        assert parse(text) is None, text
    # The opposite edge offsets stay within the date range and still parse.
    assert parse("0001-01-01T00:00:00-14:00") == 70200 * 1_000_000
    assert parse("9999-12-31T23:59:59+14:00") == 55799 * 1_000_000


def test_parse_trade_time_collapses_whitespace_and_ignores_overlong_text():
    parse = settlement.parse_trade_time_key
    # Many spaces collapse first, so this is still just "10-01-2024 09:30".
    assert parse("10-01-2024" + " " * 300 + "09:30") == 34200 * 1_000_000
    # Longer than about 80 characters after collapsing gives up before regex matching.
    assert parse("a" * 100 + " 09:30") is None
    assert parse("x" * 200 + ":") is None
    # 300 spaces in a damaged cell does not make the parser quadratic.
    started = time.perf_counter()
    for _ in range(200):
        assert parse("10-01-2024" + " " * 300 + "x:") is None
    assert time.perf_counter() - started < 0.5


def test_pooled_instrument_kinds_is_gone():
    assert not hasattr(settlement, "POOLED_INSTRUMENT_KINDS")
