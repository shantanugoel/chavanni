"""Historical NSE/BSE equity, ETF, and SGB EOD price backfill via Yahoo Finance chart API."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import defaultdict
from collections.abc import Collection, Mapping
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from chavanni.core.clock import IST, today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.lookups import PER_HOLDING_LOOKUPS_KEY, per_holding_lookups_enabled
from chavanni.core.ledger.isin_history import instrument_group_ids
from chavanni.core.ledger.listed_splits import YAHOO_LISTED_SPLITS_KEY
from chavanni.core.ledger.scope import instruments_that_matter

YAHOO_CHART_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    "?period1={period1}&period2={period2}&interval=1d&events=split"
)
# Generic User-Agent, as for NPS NAVs. Yahoo answers one that claims to be Chrome with HTTP 429.
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json,text/plain,*/*",
}
# A longer time without any price is a gap: exchange holidays are never this long.
HISTORY_GAP_DAYS = 15
# How far Yahoo's date for a split may be from the real one, as in the ledger's `split_date_conflicts`.
SPLIT_DATE_SLACK_DAYS = 7
# `instruments.metadata`: the edited or removed splits and bonuses whose effect on saved closes is
# settled. The instrument id is kept with them, as an ISIN change copies metadata to the new share.
CHECKED_CORRECTIONS_KEY = "yahoo_split_corrections_checked"
# How far rounding to paise can move a saved or downloaded close.
_PAISE_ROUNDING = Decimal("0.005")
US_PRICE_SOURCE = "yahoo_us"
DEFAULT_US_TIMEZONE = ZoneInfo("America/New_York")
# Blocklist known non-US venues so free-text US spellings (NasdaqGS, XNAS, XNYS, ARCX, NYSE ARCA,
# PINK, OTCMKTS, or blank manual entries) still query Yahoo Finance.
_NON_US_EXCHANGES = frozenset(
    {
        "NSE",
        "BSE",
        "MCX",
        "NCDEX",
        "LSE",
        "LON",
        "XLON",
        "TSX",
        "TSE",
        "XTSE",
        "TSXV",
        "XETRA",
        "FRA",
        "XFRA",
        "AMS",
        "XAMS",
        "EPA",
        "XPAR",
        "SWX",
        "XSWX",
        "SIX",
        "HKEX",
        "HKG",
        "XHKG",
        "ASX",
        "XASX",
        "SGX",
        "XSES",
        "TYO",
        "JPX",
        "XTKS",
        "KRX",
        "XKOS",
        "TWSE",
        "SHG",
        "SHE",
    }
)
# Recognised US venues where a discounted trade (ESPP / option exercise) shouldn't be mistaken
# for a wrong-exchange ticker collision. Any blank or unrecognised exchange (e.g. LSEETF, IBIS,
# "London", "LSE - USD") still runs the own-price check unless the ISIN starts with "US".
_KNOWN_US_EXCHANGES = frozenset(
    {
        "NASDAQ",
        "NASDAQGS",
        "NASDAQGM",
        "NASDAQCM",
        "NMS",
        "NGM",
        "NCM",
        "XNAS",
        "NASD",
        "NYSE",
        "NYQ",
        "XNYS",
        "ARCA",
        "NYSEARCA",
        "NYSE ARCA",
        "ARCX",
        "PCX",
        "AMEX",
        "NYSE AMERICAN",
        "NYSEAMERICAN",
        "ASE",
        "XASE",
        "BATS",
        "CBOE",
        "BZX",
        "BYX",
        "EDGX",
        "EDGA",
        "IEX",
        "IEXG",
        "MEMX",
        "OTC",
        "OTCQX",
        "OTCQB",
        "OTCMKTS",
        "PINK",
        "PNK",
        "US",
        "USA",
    }
)
_UNIT_CHANGING_EVENTS = (
    "OPENING_LOT",
    "BUY",
    "SELL",
    "TRANSFER_IN",
    "TRANSFER_OUT",
    "RSU_VEST",
    "SWITCH_IN",
    "SWITCH_OUT",
    "SWITCH_IN_MERGER",
    "SWITCH_OUT_MERGER",
    "REDEMPTION",
    "DIVIDEND_REINVEST",
    "SEGREGATION",
)
_BHAVCOPY_SOURCES = ("nse_bhavcopy", "bse_bhavcopy")
_US_INCREMENTAL_OVERLAP_DAYS = 14


class HistoryUnavailableError(RuntimeError):
    """Yahoo Finance answered none of the requests, so no price history could be loaded."""


def _yahoo_splits(entry: dict, *, tz: tzinfo = IST) -> dict[date, float]:
    """Yahoo's splits and bonuses: ex-date (in exchange timezone) -> units after for one before."""
    splits: dict[date, float] = {}
    raw_splits = ((entry.get("events") or {}).get("splits") or {})
    if isinstance(raw_splits, dict):
        for sdata in raw_splits.values():
            if not isinstance(sdata, dict):
                continue
            ts = sdata.get("date")
            num = sdata.get("numerator")
            den = sdata.get("denominator")
            if ts is None or num is None or den is None:
                continue
            try:
                num_f = float(num)
                den_f = float(den)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(num_f) and math.isfinite(den_f) and num_f > 0 and den_f > 0):
                continue
            ex_d = datetime.fromtimestamp(int(ts), tz=tz).date()
            splits[ex_d] = splits.get(ex_d, 1.0) * num_f / den_f
    return splits


def _as_fraction(ratio: float) -> Fraction:
    """The simple fraction behind a split ratio, also for one far below 1."""
    if ratio < 1:
        return 1 / Fraction(1 / ratio).limit_denominator(1000)
    return Fraction(ratio).limit_denominator(1000)


def iter_yahoo_chart_closes(entry: dict, *, tz: tzinfo = IST) -> list[tuple[date, float]]:
    """Extract valid positive ``(exchange_date, close_float)`` pairs from one Yahoo chart entry."""
    timestamps = entry.get("timestamp") or []
    closes = ((entry.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    out: list[tuple[date, float]] = []
    for ts, close in zip(timestamps, closes, strict=False):
        if ts is None or close is None:
            continue
        try:
            close_f = float(close)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(close_f) or close_f <= 0:
            continue
        out.append((datetime.fromtimestamp(int(ts), tz=tz).date(), close_f))
    return out


def yahoo_us_symbol(ticker: str) -> str | None:
    """Normalize a stored US ticker for Yahoo Finance (e.g. BRK.B / BRK B / BRK/B -> BRK-B)."""
    clean = " ".join(str(ticker or "").strip().upper().split())
    if not clean or ".." in clean or "/" in clean and clean.startswith("/"):
        return None
    if not re.match(r"^[A-Z0-9][A-Z0-9.\-/ ^]{0,19}$", clean):
        return None
    # US class shares use dot, space (IBKR), or slash in broker files and hyphen on Yahoo Finance.
    sym = clean.replace(".", "-").replace(" ", "-").replace("/", "-")
    if "--" in sym or sym.endswith("-"):
        return None
    return sym


def is_us_exchange(exchange: object) -> bool:
    """True when the stored exchange is blank or not a known non-US exchange."""
    return str(exchange or "").strip().upper() not in _NON_US_EXCHANGES


def _format_us_price(unadj: float) -> Decimal:
    """Plain decimal price rounded to 4dp (keeping 2dp when exact) without scientific notation."""
    rounded = round(unadj, 4)
    d = Decimal(f"{rounded:.4f}")
    d2 = Decimal(f"{round(unadj, 2):.2f}")
    if d == d2:
        return d2
    text = format(d, "f").rstrip("0")
    return Decimal(text + "0" if text.endswith(".") else text)


def _exchange_timezone(meta: Mapping[str, object]) -> tzinfo:
    tz_name = str(meta.get("exchangeTimezoneName") or "").strip()
    if tz_name:
        try:
            return ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            pass
    return DEFAULT_US_TIMEZONE


def _parse_yahoo_us_chart(
    payload: dict,
    recorded_splits: Mapping[date, float],
    *,
    expected_currency: str = "USD",
    now_utc: datetime | None = None,
) -> tuple[list[tuple[date, Decimal, Decimal | None]], dict[date, float], str | None]:
    """Parse settled daily US closes (and previous closes) dated in the exchange timezone.

    - Refuses the response when Yahoo's `meta.currency` doesn't match `expected_currency`.
    - Skips any session that has not yet closed according to `meta.currentTradingPeriod.regular`
      (handles open trading days at 21:00 IST and half-days like Christmas Eve).
    - Deduplicates duplicate dates before pairing `prev_close`, and leaves `prev_close` None
      across a null/missing bar.
    """
    result = (payload.get("chart") or {}).get("result") or []
    if not result or not isinstance(result[0], dict):
        return [], {}, None
    entry = result[0]
    meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
    got_ccy = str(meta.get("currency") or "").strip().upper()
    want_ccy = expected_currency.strip().upper()
    if got_ccy != want_ccy:
        return [], {}, f"Yahoo returned currency {got_ccy or 'unknown'}, expected {want_ccy}"

    exch_tz = _exchange_timezone(meta)
    now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    skip_on_or_after: date | None = None
    ctp = meta.get("currentTradingPeriod")
    reg = ctp.get("regular") if isinstance(ctp, dict) else None
    if isinstance(reg, dict) and reg.get("start") is not None and reg.get("end") is not None:
        try:
            reg_start = int(reg["start"])
            reg_end = int(reg["end"])
            if now.timestamp() < reg_end:
                skip_on_or_after = datetime.fromtimestamp(reg_start, tz=exch_tz).date()
        except (TypeError, ValueError):
            reg = None
    if skip_on_or_after is None and not (
        isinstance(reg, dict) and reg.get("start") is not None and reg.get("end") is not None
    ):
        now_local = now.astimezone(exch_tz)
        skip_on_or_after = (
            now_local.date()
            if now_local.time() < time(16, 0)
            else (now_local.date() + timedelta(days=1))
        )

    yahoo_splits = _yahoo_splits(entry, tz=exch_tz)
    splits = {
        day: max(factor, recorded_splits.get(day, 0.0))
        for day, factor in yahoo_splits.items()
    }

    timestamps = entry.get("timestamp") or []
    closes = ((entry.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    # Keep track of settled bars in chronological order; a null close breaks prev_close continuity.
    by_date: dict[date, Decimal] = {}
    null_gap_before: dict[date, bool] = {}
    saw_null_since_last = False
    for ts, close in zip(timestamps, closes, strict=False):
        if ts is None:
            saw_null_since_last = True
            continue
        try:
            d = datetime.fromtimestamp(int(ts), tz=exch_tz).date()
        except (TypeError, ValueError, OSError):
            saw_null_since_last = True
            continue
        if skip_on_or_after is not None and d >= skip_on_or_after:
            continue
        if close is None:
            saw_null_since_last = True
            continue
        try:
            close_f = float(close)
        except (TypeError, ValueError):
            saw_null_since_last = True
            continue
        if not math.isfinite(close_f) or close_f <= 0:
            saw_null_since_last = True
            continue
        unadj = close_f
        for ex_d, factor in splits.items():
            if d < ex_d:
                unadj *= factor
        if not (math.isfinite(unadj) and unadj > 0):
            saw_null_since_last = True
            continue
        if d not in by_date:
            null_gap_before[d] = saw_null_since_last
        by_date[d] = _format_us_price(unadj)
        saw_null_since_last = False

    ordered: list[tuple[date, Decimal, Decimal | None]] = []
    prev_px: Decimal | None = None
    for d in sorted(by_date):
        px = by_date[d]
        pc = None if null_gap_before.get(d, False) else prev_px
        ordered.append((d, px, pc))
        prev_px = px
    return ordered, yahoo_splits, None


def _parse_yahoo_chart(
    payload: dict, recorded_splits: Mapping[date, float]
) -> tuple[list[tuple[date, Decimal]], dict[date, float]]:
    """Closes as they were traded, and the splits Yahoo adjusts them for, as it lists them.

    Yahoo lists one event for a split and a bonus on the same day but adjusts for both, so the
    actions recorded for that day count when they give more units.
    """
    result = (payload.get("chart") or {}).get("result") or []
    if not result:
        return [], {}
    entry = result[0]
    listed = _yahoo_splits(entry)
    splits = {day: max(factor, recorded_splits.get(day, 0.0)) for day, factor in listed.items()}

    out_by_date: dict[date, Decimal] = {}
    for d, close_f in iter_yahoo_chart_closes(entry):
        # Reverse Yahoo's backward split adjustment so prices match pre-split units in FIFO replay
        unadj = close_f
        for ex_d, factor in splits.items():
            if d < ex_d:
                unadj *= factor
        if math.isfinite(unadj) and unadj > 0:
            out_by_date[d] = Decimal(str(round(unadj, 2)))

    return sorted(out_by_date.items()), dict(sorted(listed.items()))


def _units_factor(action: sqlite3.Row) -> float:
    """Units after a split or bonus for one unit before."""
    ratio = float(action["ratio_num"]) / float(action["ratio_den"])
    return ratio if action["action_kind"] == "SPLIT" else 1 + ratio


def _recorded_splits(conn: sqlite3.Connection, ids: Collection[int]) -> dict[date, float]:
    """The recorded splits and bonuses of a share: ex-date -> units after for one unit before."""
    factors: dict[date, float] = {}
    for r in conn.execute(
        "SELECT action_kind, ex_date, ratio_num, ratio_den FROM corporate_actions "
        "WHERE retired_at IS NULL AND action_kind IN ('SPLIT', 'BONUS') "
        f"AND instrument_id IN ({','.join('?' for _ in ids)})",
        tuple(ids),
    ):
        try:
            day = date.fromisoformat(str(r["ex_date"])[:10])
            factor = _units_factor(r)
        except (ValueError, ZeroDivisionError):
            continue
        factors[day] = factors.get(day, 1.0) * factor
    return factors


def _retired_splits(
    conn: sqlite3.Connection, ids: Collection[int]
) -> dict[date, list[tuple[int, float]]]:
    """The edited or removed splits and bonuses of a share: ex-date -> (action id, units factor).

    The factor is the whole day's just before the action was retired.
    """
    actions = conn.execute(
        "SELECT id, action_kind, ex_date, ratio_num, ratio_den, created_at, retired_at "
        "FROM corporate_actions WHERE action_kind IN ('SPLIT', 'BONUS') "
        f"AND instrument_id IN ({','.join('?' for _ in ids)})",
        tuple(ids),
    ).fetchall()
    retired: dict[date, list[tuple[int, float]]] = defaultdict(list)
    for action in actions:
        until = action["retired_at"]
        if until is None:
            continue
        try:
            day = date.fromisoformat(str(action["ex_date"])[:10])
            factor = math.prod(
                _units_factor(other)
                for other in actions
                if other["ex_date"] == action["ex_date"]
                and (
                    other["id"] == action["id"]
                    or other["created_at"] < until
                    and (other["retired_at"] is None or other["retired_at"] >= until)
                )
            )
        except (ValueError, ZeroDivisionError):
            continue
        retired[day].append((int(action["id"]), factor))
    return retired


def _metadata(raw: object) -> dict:
    try:
        meta = json.loads(str(raw or "{}"))
    except ValueError:
        return {}
    return meta if isinstance(meta, dict) else {}


def _listed_days(meta: Mapping[str, object]) -> set[date]:
    """The split days Yahoo listed before, leaving out what isn't a date."""
    listed = meta.get(YAHOO_LISTED_SPLITS_KEY)
    days: set[date] = set()
    for text in listed if isinstance(listed, dict) else ():
        try:
            days.add(date.fromisoformat(text))
        except ValueError:
            continue
    return days


def _near(day: date, dates: Collection[date]) -> bool:
    """Whether one of `dates` can be Yahoo's or the ledger's date for a split on `day`."""
    return any(abs((day - d).days) <= SPLIT_DATE_SLACK_DAYS for d in dates)


def _checked_corrections(meta: Mapping[str, object], instrument_id: int) -> set[int]:
    checked = meta.get(CHECKED_CORRECTIONS_KEY)
    if not isinstance(checked, dict) or checked.get("instrument_id") != instrument_id:
        return set()
    ids = checked.get("action_ids")
    return {i for i in ids if isinstance(i, int)} if isinstance(ids, list) else set()


def _recorded_demerger_dates(conn: sqlite3.Connection, ids: Collection[int]) -> set[date]:
    """Dates of recorded DEMERGER actions, so Yahoo spin-off ratios on those dates are explained."""
    dates: set[date] = set()
    for r in conn.execute(
        "SELECT ex_date FROM corporate_actions "
        "WHERE retired_at IS NULL AND action_kind = 'DEMERGER' "
        f"AND instrument_id IN ({','.join('?' for _ in ids)})",
        tuple(ids),
    ):
        try:
            dates.add(date.fromisoformat(str(r["ex_date"])[:10]))
        except ValueError:
            continue
    return dates


def _own_prices(conn: sqlite3.Connection, ids: Collection[int]) -> list[tuple[date, Decimal]]:
    """Prices of the user's own trades and statement balances of a share, by day."""
    out: list[tuple[date, Decimal]] = []
    for r in conn.execute(
        f"""
        SELECT le.trade_date, le.amount, le.quantity FROM ledger_events le
        WHERE le.event_type IN ('BUY', 'SELL', 'OPENING_LOT')
          AND le.instrument_id IN ({','.join('?' for _ in ids)})
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """,
        tuple(ids),
    ):
        try:
            day = date.fromisoformat(str(r["trade_date"])[:10])
            out.append((day, Decimal(str(r["amount"])) / abs(Decimal(str(r["quantity"])))))
        except (ValueError, ArithmeticError):
            continue
    return sorted(out)


def _believable_prices(
    prices: list[tuple[date, Decimal]],
    yahoo_splits: Collection[date],
    recorded_splits: Collection[date],
    own_prices: list[tuple[date, Decimal]],
    *,
    isin_current_on: date | None,
    cut_after_last_trade: bool = True,
) -> list[tuple[date, Decimal]]:
    """Leave out the days when a split makes Yahoo's prices wrong for this share's units.

    - Before a split that Yahoo reports too small or not at all: the user's own price of that time
      is then far above the close.
    - From the first split after the last trade, unless it is recorded or a price file had this ISIN
      since (`isin_current_on`): a split gives a share a new ISIN, and the ticker follows that one.
      `cut_after_last_trade=False` leaves this to the caller, which checks the units held instead.
    """
    splits = sorted({*yahoo_splits, *recorded_splits})
    if not splits:
        return prices
    closes = dict(prices)
    unlisted = max(set(recorded_splits) - set(yahoo_splits), default=date.min)
    right_since: date | None = None  # an own price that fits: every split after it is right
    wrong: list[date] = []
    for day, own in own_prices:
        near = next((closes[d] for n in range(5) if (d := day - timedelta(days=n)) in closes), None)
        if near is None or own <= 0:
            continue
        # Half as much again is surely not a day's price move. Less is enough when a recorded
        # split or bonus is missing from Yahoo's list and can explain it.
        if own > near * Decimal("1.2" if day < unlisted else "1.5"):
            wrong.append(day)
        elif right_since is None:
            right_since = day
    start = max(
        (s for s in splits for day in wrong if day < s and (right_since is None or s <= right_since)),
        default=date.min,
    )
    end = date.max
    if own_prices and cut_after_last_trade:
        last_trade = own_prices[-1][0]
        end = next(
            (
                s
                for s in splits
                if s > last_trade
                and s not in recorded_splits
                and (isin_current_on is None or isin_current_on < s)
            ),
            date.max,
        )
    return [(d, px) for d, px in prices if start <= d < end]


def _has_history_gap(first_trade: date, price_days: Collection[date]) -> bool:
    """Whether a time after the first trade has no price: no history, or prices of only a few days."""
    known = first_trade
    for day in sorted(price_days):
        if (day - known).days > HISTORY_GAP_DAYS:
            return True
        known = max(known, day)
    return not price_days


def _too_low_before(
    yahoo: Mapping[date, Decimal],
    closes: Mapping[date, Decimal],
    recorded_splits: Mapping[date, float],
    today: date,
) -> date | None:
    """The last recorded split or bonus that shows a share's saved Yahoo closes before it too low.

    Yahoo can adjust for an action that it doesn't list: one of a split and a bonus on the same day,
    or a very recent one. Closes saved before the action was recorded then don't fall enough on its
    day. `closes` also has the closes from the exchanges' price files.
    """
    found: list[date] = []
    for ex, factor in recorded_splits.items():
        before = max((d for d in yahoo if d < ex), default=None)
        if before is None or ex > today or factor <= 1:  # a consolidation makes them too high
            continue
        after = min((d for d in closes if d > before), default=None)
        if after is None:
            found.append(ex)  # The history was cut at a split that wasn't recorded yet.
        elif (after - before).days <= HISTORY_GAP_DAYS:
            fall = Decimal(str(factor)) if after >= ex else 1
            # A day's price rarely rises by more than a fifth.
            if yahoo[before] * Decimal("1.2") < closes[after] * fall:
                found.append(ex)
    return max(found, default=None)


def _misses_a_consolidation(
    parsed: Collection[tuple[date, Decimal]],
    splits: Collection[date],
    closes: Mapping[date, Decimal],
    recorded_splits: Mapping[date, float],
    since: date,
    today: date,
) -> bool:
    """Whether Yahoo's answer seems to miss a consolidation after `since` that it adjusts for.

    Its prices are then too high: a recorded consolidation isn't in its list, or its prices from
    `since` on are well above the saved ones.
    """
    return any(
        since < ex <= today and factor < 1 and ex not in splits
        for ex, factor in recorded_splits.items()
    ) or any(
        day >= since and day in closes and px > closes[day] * Decimal("1.2") for day, px in parsed
    )


def _would_fill_a_gap_too_high(
    parsed: list[tuple[date, Decimal]],
    splits: Collection[date],
    yahoo: Mapping[date, Decimal],
    exchange: Mapping[date, Decimal],
    recorded_splits: Mapping[date, float],
    today: date,
) -> bool:
    """Whether Yahoo's answer for a share with a gap seems to miss a consolidation it adjusts for.

    `yahoo` and `exchange` are the saved closes. Unlike in `_misses_a_consolidation`, Yahoo's can be
    too low because of any split or bonus that wasn't known when they were saved.
    """

    for ex, factor in recorded_splits.items():
        if factor < 1 and ex <= today and not _near(ex, splits):
            before = next((px for day, px in reversed(parsed) if day < ex), None)
            after = next((px for day, px in parsed if day >= ex), None)
            if before is None or after is None:
                continue
            # What it should be before that day: the exchange's close, or else as much lower as the
            # consolidation makes it. Halfway to a price adjusted for it decides, as prices move too.
            before, right = next(
                (
                    (px, exchange[d])
                    for d, px in reversed(parsed)
                    if d < ex and d in exchange and not _near(d, splits)
                ),
                (before, after * Decimal(str(factor))),
            )
            if before > right / Decimal(str(math.sqrt(factor))):
                return True
    # Such a split or bonus makes all of Yahoo's closes before it too low, so between two of them a
    # rise in only the older ones is a consolidation. The exchange's closes are never too low. Left
    # out are closes under 10 paise, which rounding alone changes too much, and days near a split,
    # which Yahoo can count on the wrong side of it.
    known = {*splits, *recorded_splits}
    raising = sorted(ex for ex in known if ex <= today and recorded_splits.get(ex, 2) > 1)
    compared = [(d, px) for d, px in parsed if not _near(d, known)]
    for start, end in pairwise([date.min, *raising, date.max]):
        for saved, can_be_low in ((yahoo, end != date.max), (exchange, False)):
            rises = [
                px / saved[d]
                for d, px in compared
                if start <= d < end and saved.get(d, 0) >= Decimal("0.1")
            ]
            if rises and rises[0] > Decimal("1.2") * (max(rises[-1], 1) if can_be_low else 1):
                return True
    return False


def _left_out_splits(known: Collection[date], listed: Collection[date]) -> set[date]:
    """The days in `known` without a listed split of their own, on that day or a few days off."""
    pairs = sorted(
        (abs((day - other).days), day, other)
        for day in known
        for other in listed
        if abs((day - other).days) <= SPLIT_DATE_SLACK_DAYS
    )
    matched: dict[date, date] = {}
    for _apart, day, other in pairs:
        if day not in matched and other not in matched.values():
            matched[day] = other
    return set(known) - matched.keys()


def _lowered_after_correction(
    pending: Mapping[date, Collection[float]],
    recorded: Mapping[date, float],
    listed: Mapping[date, float],
    split_days: Collection[date],
    missing: Collection[date],
    parsed: Mapping[date, Decimal],
    yahoo: Mapping[date, Decimal],
    saved: Mapping[date, Decimal],
    since: date,
) -> tuple[dict[date, Decimal], set[date]]:
    """The saved Yahoo closes that a since-corrected split or bonus left too high, as they should be.

    `pending` has, per split day, its units factors before it was edited or removed; `recorded` the
    factors now and `listed` those of this answer, whose closes are `parsed` (from `since` on).
    `missing` has the splits recorded now or listed before that this answer leaves out: its closes
    before one are too low by that split, so none before one is changed. `yahoo` has this share's
    saved closes on days without an exchange's, `saved` any saved close.
    Also returns the days of `pending` to check again later.

    A close only goes down, and only by exactly what the retired factors explain: closes asked for
    under one show a jump of that size across its day.
    """
    contributing: dict[date, Decimal] = {}  # split day -> how much too high it made earlier closes
    waiting: set[date] = set()
    newest_missing = max(missing, default=date.min)

    def too_high(day: date) -> Decimal:
        return math.prod((f for ex, f in contributing.items() if ex > day), start=Decimal(1))

    def about(ratio: Decimal, expected: Decimal, *prices: Decimal) -> bool:
        rounding = sum(_PAISE_ROUNDING / price for price in prices)
        return abs(ratio / expected - 1) <= Decimal("0.01") + rounding

    compared = sorted(saved.keys() & parsed.keys())
    # Newest first: a later correction also changes the closes around an earlier split.
    for ex in sorted(pending, reverse=True):
        now = Decimal(str(recorded.get(ex, 1)))
        versions = [v for v in (Decimal(str(f)) for f in pending[ex]) if v > now]
        ours = [d for d in yahoo if d < ex]
        if not versions or not ours:
            continue
        asked_for = {d for d in ours if d >= since}
        # An answer without the saved bars on one side of the day settles nothing.
        if (asked_for and not asked_for & parsed.keys()) or (
            any(d >= ex for d in saved) and not any(d >= ex for d in parsed)
        ):
            waiting.add(ex)
            continue
        before = max((d for d in compared if d < ex), default=None)
        if before is None:
            continue
        after = min((d for d in compared if d >= ex), default=None)
        days = (before,) if after is None else (before, after)
        prices = [price for d in days for price in (saved[d], parsed[d])]
        ratios = [saved[d] / parsed[d] / (too_high(d) if d in yahoo else 1) for d in days]
        jump = ratios[0] / ratios[1] if after is not None else ratios[0]
        if about(jump, Decimal(1), *prices):
            continue
        if ex not in listed:
            # Yahoo may list it again.
            if any(about(jump, e, *prices) for v in versions for e in (v, v / now)):
                waiting.add(ex)
            continue
        factor = Decimal(str(listed[ex]))
        matches = [
            e
            for v in versions
            if (e := max(factor, v) / max(factor, now)) > 1 and about(jump, e, *prices)
        ]
        if newest_missing > ex:
            # No close before `ex` can be judged until an answer has that later split again.
            if matches:
                waiting.add(ex)
            continue
        if after is None or max((ex - before).days, (after - ex).days) > HISTORY_GAP_DAYS:
            continue
        if any(before < d < ex or ex < d <= after for d in split_days):
            continue
        from_ex = saved[after]
        later = too_high(after)
        if after in yahoo and later > 1 and about(from_ex / parsed[after], later, from_ex, parsed[after]):
            from_ex = parsed[after]
        # An answer that misses another split doesn't fit across this one.
        if parsed[before] * Decimal("1.2") < from_ex * max(factor, now):
            continue
        if matches:
            contributing[ex] = min(matches, key=lambda e: abs(jump - e))

    lowered = {
        day: parsed[day]
        for day, close in yahoo.items()
        if day >= newest_missing
        and day in parsed
        and parsed[day] < close
        and (factor := too_high(day)) > 1
        and about(close / parsed[day], factor, close, parsed[day])
    }
    return lowered, waiting


def sync_historical_equity_prices(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    only_gaps: bool = False,
    as_of: date | None = None,
    instrument_ids: set[int] | list[int] | tuple[int, ...] | None = None,
) -> dict[str, object]:
    """Backfill historical daily closes for held equities, ETFs, and SGBs.

    Yahoo Finance is asked about one ticker at a time, so it learns what is held. Nothing is sent
    when the `per_holding_lookups_enabled` setting is off. `only_gaps` skips a share whose stored
    prices already cover the time since its first trade, unless a recorded split or bonus shows that
    they are too low. Then only prices from before it change, and they only go up. They stay as they
    are while Yahoo's answer misses a later consolidation. A gap isn't filled while it seems to miss
    one either. A share is also asked about after a split or bonus is edited or removed, and a saved
    close goes down only where that action had made it too high.

    Raises `HistoryUnavailableError` when every request failed, so the job isn't shown as done.
    """
    today = as_of or today_ist()
    matter = instruments_that_matter(conn).priced
    allowed = {int(i) for i in instrument_ids} if instrument_ids is not None else None
    from chavanni.core.ledger.models import effective_instrument_kind
    from chavanni.core.tax.fund_class import LISTING_STATUS_INDIAN, listing_status

    held = []
    for r in conn.execute(
        """
        SELECT i.id, i.kind, i.isin, i.amfi_code, i.ticker, i.exchange, i.name,
               i.category, i.sub_category, i.currency, i.metadata, MIN(le.trade_date) AS first_trade
        FROM instruments i
        JOIN ledger_events le ON le.instrument_id = i.id
        WHERE i.kind IN ('equity', 'etf', 'sgb')
          AND i.ticker IS NOT NULL AND trim(i.ticker) != ''
        GROUP BY i.id, i.kind, i.isin, i.amfi_code, i.ticker, i.exchange, i.name,
                 i.category, i.sub_category, i.currency, i.metadata
        """
    ):
        iid = int(r["id"])
        if iid not in matter or (allowed is not None and iid not in allowed):
            continue
        if str(r["kind"]) != "sgb":
            meta = _metadata(r["metadata"])
            eff_kind = effective_instrument_kind(
                kind=str(r["kind"]),
                isin=r["isin"],
                ticker=r["ticker"],
                name=str(r["name"] or ""),
                category=r["category"],
                sub_category=r["sub_category"],
                metadata=meta,
            )
            if (
                listing_status(
                    r["kind"],
                    r["isin"],
                    metadata=meta,
                    effective_kind=eff_kind,
                    amfi_code=r["amfi_code"],
                    currency=r["currency"],
                )
                != LISTING_STATUS_INDIAN
            ):
                continue
        held.append(r)

    if not held:
        return {
            "held_instruments": 0,
            "synced_instruments": 0,
            "prices_upserted": 0,
            "failed_tickers": [],
        }

    if not per_holding_lookups_enabled(conn):
        return {
            "held_instruments": len(held),
            "synced_instruments": 0,
            "prices_upserted": 0,
            "failed_tickers": [],
            "skipped": f"Per-holding lookups are off ({PER_HOLDING_LOOKUPS_KEY} = false); "
            "Yahoo Finance was not asked about any ticker.",
        }

    held_ids = [int(r["id"]) for r in held]
    existing_bhav_dates = {
        (int(r["instrument_id"]), str(r["as_of"]))
        for r in conn.execute(
            f"SELECT instrument_id, as_of FROM prices WHERE source IN {_BHAVCOPY_SOURCES} "
            f"AND instrument_id IN ({','.join('?' for _ in held_ids)})",
            tuple(held_ids),
        ).fetchall()
    }

    own_client = http is None
    client = http or httpx.Client(timeout=20.0, follow_redirects=True, headers=HEADERS)
    synced_instruments = 0
    prices_upserted = 0
    failed_tickers: list[str] = []
    errored_instruments: list[int] = []
    asked = 0

    period2 = int(datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=UTC).timestamp())

    try:
        for r in held:
            inst_id = int(r["id"])
            ticker = str(r["ticker"]).strip().upper()
            group = instrument_group_ids(conn, inst_id)
            price_days: set[date] = set()
            closes: dict[date, Decimal] = {}
            yahoo: dict[date, Decimal] = {}  # this share's, for days without an exchange's close
            exchange: dict[date, Decimal] = {}
            isin_current_on: date | None = None if r["isin"] else date.max
            for p in conn.execute(
                "SELECT instrument_id, as_of, source, price FROM prices "
                f"WHERE instrument_id IN ({','.join('?' for _ in group)})",
                group,
            ):
                day = date.fromisoformat(str(p["as_of"])[:10])
                price_days.add(day)
                if p["source"] in ("yahoo_historical", *_BHAVCOPY_SOURCES):
                    close = Decimal(p["price"])
                    closes[day] = max(closes.get(day, close), close)
                    if (
                        p["source"] == "yahoo_historical"
                        and p["instrument_id"] == inst_id
                        and (inst_id, day.isoformat()) not in existing_bhav_dates
                    ):
                        yahoo[day] = close
                if p["source"] in _BHAVCOPY_SOURCES:
                    exchange[day] = max(exchange.get(day, close), close)
                    if isin_current_on is None or day > isin_current_on:
                        isin_current_on = day

            try:
                first_trade = date.fromisoformat(str(r["first_trade"])[:10])
                start_d = first_trade - timedelta(days=7)
            except ValueError:
                first_trade = start_d = today - timedelta(days=365 * 5)
            recorded_splits = _recorded_splits(conn, group)
            meta = _metadata(r["metadata"])
            # Without a gap only saved closes that are wrong change; a gap replaces them all.
            repairing = only_gaps and not _has_history_gap(first_trade, price_days)
            too_low_before: date | None = None
            retired: dict[date, list[tuple[int, float]]] = {}
            checked: set[int] = set()
            pending: dict[date, list[float]] = {}
            if repairing:
                too_low_before = _too_low_before(yahoo, closes, recorded_splits, today)
                retired = _retired_splits(conn, group)
                checked = _checked_corrections(meta, inst_id)
                pending = {
                    day: [factor for _id, factor in versions]
                    for day, versions in retired.items()
                    if any(action_id not in checked for action_id, _factor in versions)
                }
                if too_low_before is None and not pending:
                    continue
            asked += 1
            period1 = int(datetime.combine(start_d, datetime.min.time(), tzinfo=UTC).timestamp())

            exch = str(r["exchange"] or "NSE").strip().upper()
            suffixes = (".BO", ".NS") if exch == "BSE" else (".NS", ".BO")

            parsed: list[tuple[date, Decimal]] = []
            splits: dict[date, float] = {}
            had_network_error = False
            for suf in suffixes:
                sym = ticker if ("." in ticker) else f"{ticker}{suf}"
                url = YAHOO_CHART_URL.format(symbol=sym, period1=period1, period2=period2)
                try:
                    resp = client.get(url)
                    if resp.status_code != 200:
                        if resp.status_code in (401, 403, 429) or resp.status_code >= 500:
                            had_network_error = True
                        continue
                    parsed, splits = _parse_yahoo_chart(resp.json(), recorded_splits)
                    if parsed:
                        break
                except Exception:  # counted as a failed download
                    had_network_error = True
                    continue

            if not parsed:
                failed_tickers.append(ticker)
                if had_network_error:
                    errored_instruments.append(inst_id)
                continue

            if (
                _misses_a_consolidation(parsed, splits, closes, recorded_splits, too_low_before, today)
                if too_low_before is not None
                else only_gaps
                and _would_fill_a_gap_too_high(parsed, splits, yahoo, exchange, recorded_splits, today)
            ):
                continue  # The next sync asks again.

            believable = _believable_prices(
                parsed,
                splits,
                recorded_splits,
                _own_prices(conn, group),
                isin_current_on=isin_current_on,
            )
            lowered: dict[date, Decimal] = {}
            waiting: set[date] = set()
            if pending:
                # What Yahoo listed before, under any of the share's ISINs.
                listed_before = {
                    day
                    for (raw,) in conn.execute(
                        "SELECT metadata FROM instruments "
                        f"WHERE id IN ({','.join('?' for _ in group)})",
                        group,
                    )
                    for day in _listed_days(_metadata(raw))
                }
                lowered, waiting = _lowered_after_correction(
                    pending,
                    recorded_splits,
                    splits,
                    {*recorded_splits, *retired, *splits, *listed_before},
                    _left_out_splits(recorded_splits, splits) | _left_out_splits(listed_before, splits),
                    {d: px for d, px in parsed if px > 0},
                    {d: px for d, px in yahoo.items() if d not in exchange and px > 0},
                    {d: px for d, px in {**closes, **yahoo, **exchange}.items() if px > 0},
                    start_d,
                )
            if repairing:
                # A smaller difference is the other exchange's close, not a missed split or bonus.
                believable = [
                    (d, px)
                    for d, px in believable
                    if d in lowered
                    or too_low_before is not None
                    and (
                        d not in price_days
                        or (d < too_low_before and d in yahoo and px > yahoo[d] * Decimal("1.05"))
                    )
                ]
            batch = [
                (inst_id, d.isoformat(), str(px))
                for d, px in believable
                if (inst_id, d.isoformat()) not in existing_bhav_dates
            ]
            kept = {d for d, _px in believable}
            left_out = [
                (inst_id, d.isoformat()) for d, _px in parsed if d not in kept and not repairing
            ]
            # The ledger needs the ratios, for splits nobody has recorded.
            listed = {
                day.isoformat(): str(_as_fraction(ratio))
                for day, ratio in splits.items()
                if believable
            }
            # Merged in: a later answer that leaves a split out doesn't undo it.
            patch: dict[str, object] = {YAHOO_LISTED_SPLITS_KEY: listed} if listed else {}
            settled = {
                action_id
                for day in pending
                if day not in waiting
                for action_id, _factor in retired[day]
            }
            if settled - checked:
                patch[CHECKED_CORRECTIONS_KEY] = {
                    "instrument_id": inst_id,
                    "action_ids": sorted(checked | settled),
                }
            if batch or left_out or patch:
                with write_tx(conn):
                    if patch:
                        conn.execute(
                            "UPDATE instruments SET metadata = json_patch(CASE WHEN "
                            "json_valid(coalesce(metadata, '')) THEN metadata ELSE '{}' END, ?) "
                            "WHERE id = ?",
                            (json.dumps(patch), inst_id),
                        )
                    # A price stored before the split was known is wrong too.
                    conn.executemany(
                        "DELETE FROM prices WHERE instrument_id = ? AND as_of = ? "
                        "AND source = 'yahoo_historical'",
                        left_out,
                    )
                    conn.executemany(
                        """
                        INSERT INTO prices (instrument_id, as_of, source, price, currency)
                        VALUES (?, ?, 'yahoo_historical', ?, 'INR')
                        ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET price = excluded.price
                        """,
                        batch,
                    )
                prices_upserted += len(batch)
            synced_instruments += 1
    finally:
        if own_client:
            client.close()

    if asked and len(errored_instruments) == asked:
        shares = "the share" if asked == 1 else f"any of the {asked} shares"
        raise HistoryUnavailableError(
            f"Yahoo Finance gave no price history for {shares} it was asked about. "
            "Chavanni tries again at the next sync."
        )
    return {
        "held_instruments": len(held),
        "synced_instruments": synced_instruments,
        "prices_upserted": prices_upserted,
        "failed_tickers": failed_tickers,
        "errored_instruments": errored_instruments,
    }


def us_price_feed_enabled(conn: sqlite3.Connection) -> bool:
    """Whether daily US price sync is enabled (requires both per-holding lookups and schedule)."""
    from chavanni.core.settings import get_app_settings

    if not per_holding_lookups_enabled(conn):
        return False
    return get_app_settings(conn).get("sched_sync_us_prices_enabled", "true") == "true"


def _open_usd_holdings(
    conn: sqlite3.Connection, *, as_of: date
) -> tuple[dict[int, date | None], object]:
    """Return `(canonical_id -> earliest_open_lot_acq_date, native_ledger)` for open US holdings."""
    from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots

    ledger = load_ledger(conn, as_of=as_of, basis="native")
    rep = replay_lots(ledger)
    earliest_lot: dict[int, date] = {}
    for lot in rep.open_lots:
        if lot.remaining_units <= Decimal("0"):
            continue
        cur = earliest_lot.get(lot.instrument_id)
        if cur is None or lot.acq_date < cur:
            earliest_lot[lot.instrument_id] = lot.acq_date
    out: dict[int, date | None] = {}
    for h in compute_holdings(ledger, rep):
        if h.units <= Decimal("0"):
            continue
        inst = ledger.instruments.get(h.instrument_id)
        if inst is None:
            continue
        if inst.kind not in ("equity", "etf"):
            continue
        if str(inst.currency or "INR").strip().upper() != "USD":
            continue
        if not str(inst.ticker or "").strip() or not is_us_exchange(inst.exchange):
            continue
        out[int(h.instrument_id)] = earliest_lot.get(int(h.instrument_id))
    return out, ledger


def has_us_equity_holdings(
    conn: sqlite3.Connection, *, open_only: bool = True, as_of: date | None = None
) -> bool:
    """True when the ledger has a US-listed USD equity/ETF with a ticker (open-only by default)."""
    if open_only:
        open_map, _ = _open_usd_holdings(conn, as_of=as_of or today_ist())
        return bool(open_map)
    rows = conn.execute(
        """
        SELECT i.exchange
        FROM instruments i
        WHERE i.kind IN ('equity', 'etf')
          AND upper(trim(coalesce(i.currency, 'INR'))) = 'USD'
          AND i.ticker IS NOT NULL AND trim(i.ticker) != ''
          AND (
              EXISTS (
                  SELECT 1 FROM ledger_events le
                  WHERE le.instrument_id = i.id AND le.event_type != 'REVERSAL'
                    AND NOT EXISTS (
                        SELECT 1 FROM ledger_events rev
                        WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                    )
              )
              OR EXISTS (
                  SELECT 1 FROM corporate_actions ca
                  WHERE ca.retired_at IS NULL AND ca.new_instrument_id = i.id
              )
          )
        """
    ).fetchall()
    return any(is_us_exchange(r["exchange"]) for r in rows)


def _own_trade_prices(conn: sqlite3.Connection, ids: Collection[int]) -> list[tuple[date, Decimal]]:
    """Own BUY/SELL trade prices (excluding OPENING_LOT, whose price is average cost, not market)."""
    out: list[tuple[date, Decimal]] = []
    for r in conn.execute(
        f"""
        SELECT le.trade_date, le.amount, le.quantity FROM ledger_events le
        WHERE le.event_type IN ('BUY', 'SELL')
          AND le.instrument_id IN ({','.join('?' for _ in ids)})
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """,
        tuple(ids),
    ):
        try:
            day = date.fromisoformat(str(r["trade_date"])[:10])
            out.append((day, Decimal(str(r["amount"])) / abs(Decimal(str(r["quantity"])))))
        except (ValueError, ArithmeticError):
            continue
    return sorted(out)


def _matches_split_adjusted_close(
    day: date,
    own: Decimal,
    near: Decimal,
    unexplained: list[date],
    yahoo_splits: Mapping[date, float],
    *,
    min_split_date: date | None = None,
) -> bool:
    """True if `own` matches `near / (product of unexplained split factors after day up to some t)`."""
    cum_factor = Decimal("1")
    for u in unexplained:
        if u <= day:
            continue
        raw_factor = yahoo_splits.get(u)
        if raw_factor is None or raw_factor <= 0:
            continue
        cum_factor *= Decimal(str(raw_factor))
        if min_split_date is not None and u < min_split_date:
            continue
        expected = near / cum_factor
        if expected * Decimal("0.65") <= own <= expected * Decimal("1.5"):
            return True
    return False


def _matches_own_prices_for_exchange(
    parsed: list[tuple[date, Decimal, Decimal | None]],
    trade_prices: list[tuple[date, Decimal]],
    yahoo_splits: Mapping[date, float],
    explained_dates: set[date],
    *,
    isin: str | None,
    exchange: str | None,
) -> bool:
    """Reject a wrong-exchange Yahoo ticker unless a US ISIN or known US venue proves US listing."""
    clean_isin = str(isin or "").strip().upper()
    clean_exch = " ".join(str(exchange or "").strip().upper().split())
    # A US ISIN or recognised US venue identifies a US listing; don't reject discounted employee
    # purchases or option exercises there. Blank or unrecognised exchanges still run the check.
    if clean_isin.startswith("US") or clean_exch in _KNOWN_US_EXCHANGES:
        return True
    if not trade_prices or not parsed:
        return True
    unexplained = [s for s in sorted(yahoo_splits) if s not in explained_dates]
    closes = {d: px for d, px, _ in parsed}
    compared = 0
    matched = 0
    for day, own in trade_prices:
        if own <= Decimal("0"):
            continue
        near = next(
            (closes[d] for n in range(5) if (d := day - timedelta(days=n)) in closes),
            None,
        )
        if near is None or near <= Decimal("0"):
            continue
        compared += 1
        if (
            near * Decimal("0.65") <= own <= near * Decimal("1.5")
            or _matches_split_adjusted_close(day, own, near, unexplained, yahoo_splits)
        ):
            matched += 1
    return compared == 0 or matched > 0


def _closes_miss_trades(
    closes: Mapping[date, Decimal], trade_prices: list[tuple[date, Decimal]]
) -> bool:
    """Whether a saved close is far from what was paid or received that day.

    Closes from before a split that the trades already count look like this. An incremental window
    shows neither the split nor those days.
    """
    for day, own in trade_prices:
        near = next(
            (closes[d] for n in range(5) if (d := day - timedelta(days=n)) in closes), None
        )
        if (
            near is not None
            and own > Decimal("0")
            and not near * Decimal("0.65") <= own <= near * Decimal("1.5")
        ):
            return True
    return False


def _unrecorded_pre_split_cutoff(
    native_ledger,
    inst_id: int,
    parsed: list[tuple[date, Decimal, Decimal | None]],
    yahoo_splits: Mapping[date, float],
    explained_dates: set[date],
    trade_prices: list[tuple[date, Decimal]],
) -> tuple[date, list[date], list[date]]:
    """Detect unrecorded Yahoo splits where units were actually held on the split date.

    - Replays the native ledger on `s - 1 day`: if no units were held (e.g. sold before split and
      rebought after), the split is NOT blocking.
    - Covers BUY, RSU_VEST, TRANSFER_IN, OPENING_LOT, and demerger children equally.
    - Exempts split `s` only when a pre-split BUY/SELL trade price (never OPENING_LOT average
      cost) matches `near / (product of unexplained split factors after the trade up to some
      t >= s)`. That recognises both forward and reverse splits already folded into imported lots
      while rejecting discounted buys whose price does not fit the split ratio. This holds whether
      or not units were still held at `s`: the history before it is in the new shares either way.

    Returns the first blocking split, all blocking splits, and the exempted ones, whose earlier
    closes are per share as it was before and so don't fit the lots.
    """
    unexplained = [s for s in sorted(yahoo_splits) if s not in explained_dates]
    if not unexplained:
        return date.max, [], []
    from chavanni.core.ledger.engine import replay_lots

    closes = {d: px for d, px, _ in parsed}
    blocking: list[date] = []
    already_counted: list[date] = []
    for s in unexplained:
        pre_trades = [(d, px) for d, px in trade_prices if d < s and px > Decimal("0")]
        saw_pre_split_match = False
        saw_post_split_price = False
        for day, own in pre_trades:
            near = next(
                (closes[d] for n in range(5) if (d := day - timedelta(days=n)) in closes),
                None,
            )
            if near is None or near <= Decimal("0"):
                continue
            if near * Decimal("0.65") <= own <= near * Decimal("1.5"):
                saw_pre_split_match = True
                break
            if _matches_split_adjusted_close(
                day, own, near, unexplained, yahoo_splits, min_split_date=s
            ):
                saw_post_split_price = True
        if saw_post_split_price and not saw_pre_split_match:
            already_counted.append(s)
            continue
        rep_before = replay_lots(native_ledger, as_of=s - timedelta(days=1))
        units_before = sum(
            (
                lot.remaining_units
                for lot in rep_before.open_lots
                if lot.instrument_id == inst_id and lot.remaining_units > Decimal("0")
            ),
            Decimal("0"),
        )
        if units_before <= Decimal("0"):
            continue
        blocking.append(s)
    return min(blocking, default=date.max), blocking, already_counted


def sync_us_equity_prices(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    as_of: date | None = None,
    now_utc: datetime | None = None,
    instrument_ids: set[int] | list[int] | tuple[int, ...] | None = None,
    refetch_history: bool = False,
) -> dict[str, object]:
    """Fetch daily and historical EOD USD closes from Yahoo Finance for US equities/ETFs.

    - Respects `per_holding_lookups_enabled`: makes zero network requests when off.
    - Daily sync (no `instrument_ids`) asks ONLY for open US holdings (including spun-off
      demerger children with no direct ledger events) so sold-out positions aren't polled again.
    - Sold-out shares (only when named in `instrument_ids`) request through today so Yahoo includes later splits for accurate unadjustment, then discard bars
      after the last unit-changing trade date.
    - `refetch_history` asks again from the first trade, to fill single missing days that are too
      short to count as a gap.
    - Dates bars and splits in the exchange timezone, skips open sessions, refuses mismatched
      currencies and wrong-exchange tickers, preserves saved `prev_close` across incremental
      windows, and withholds prices from any unrecorded split affecting held units.
    """
    today = as_of or today_ist()
    if not per_holding_lookups_enabled(conn):
        return {
            "skipped": True,
            "reason": (
                f"Per-holding lookups are off ({PER_HOLDING_LOOKUPS_KEY} = false); "
                "Yahoo Finance was not asked about any ticker."
            ),
            "held_instruments": 0,
            "synced_instruments": 0,
            "prices_upserted": 0,
            "failed_tickers": [],
        }

    from chavanni.core.ledger.isin_history import canonical_instrument_id

    allowed = {int(i) for i in instrument_ids} if instrument_ids is not None else None
    open_holdings, native_ledger = _open_usd_holdings(conn, as_of=today)
    # Build candidate instrument IDs: open USD holdings always; sold-out only when explicitly asked.
    candidate_ids: set[int] = set(open_holdings)
    if allowed is not None:
        matter = instruments_that_matter(conn).priced
        unit_ev_marks = ",".join("?" for _ in _UNIT_CHANGING_EVENTS)
        for r in conn.execute(
            f"""
            SELECT DISTINCT i.id, i.exchange
            FROM instruments i
            JOIN ledger_events le ON le.instrument_id = i.id
            WHERE i.kind IN ('equity', 'etf')
              AND upper(trim(coalesce(i.currency, 'INR'))) = 'USD'
              AND i.ticker IS NOT NULL AND trim(i.ticker) != ''
              AND le.event_type IN ({unit_ev_marks})
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """,
            _UNIT_CHANGING_EVENTS,
        ):
            iid = int(r["id"])
            if iid in matter and is_us_exchange(r["exchange"]):
                candidate_ids.add(canonical_instrument_id(conn, iid))
    if allowed is not None:
        allowed_canon = {canonical_instrument_id(conn, i) for i in allowed}
        candidate_ids &= allowed_canon

    if not candidate_ids:
        return {
            "skipped": True,
            "reason": "No US shares held.",
            "held_instruments": 0,
            "synced_instruments": 0,
            "prices_upserted": 0,
            "failed_tickers": [],
        }

    inst_rows = conn.execute(
        f"""
        SELECT id, kind, isin, ticker, exchange, name, currency
        FROM instruments
        WHERE id IN ({','.join('?' for _ in candidate_ids)})
        ORDER BY id
        """,
        tuple(sorted(candidate_ids)),
    ).fetchall()
    candidates = [
        r
        for r in inst_rows
        if r["kind"] in ("equity", "etf")
        and str(r["currency"] or "INR").strip().upper() == "USD"
        and str(r["ticker"] or "").strip() != ""
        and is_us_exchange(r["exchange"])
    ]
    if not candidates:
        return {
            "skipped": True,
            "reason": "No US shares held.",
            "held_instruments": 0,
            "synced_instruments": 0,
            "prices_upserted": 0,
            "failed_tickers": [],
        }

    own_client = http is None
    client = http or httpx.Client(timeout=20.0, follow_redirects=True, headers=HEADERS)
    synced_instruments = 0
    prices_upserted = 0
    failed_tickers: list[str] = []
    errored_instruments: list[int] = []
    asked = 0
    newest_saved_date: date | None = None
    unit_ev_marks = ",".join("?" for _ in _UNIT_CHANGING_EVENTS)

    try:
        for r in candidates:
            inst_id = int(r["id"])
            is_open = inst_id in open_holdings
            ticker = str(r["ticker"]).strip().upper()
            sym = yahoo_us_symbol(ticker)
            if sym is None:
                failed_tickers.append(ticker)
                continue
            group = sorted(set(instrument_group_ids(conn, inst_id)) | {inst_id})
            group_marks = ",".join("?" for _ in group)
            # Count only yahoo_us rows for history gaps so one manual price never hides missing history.
            us_closes = {
                date.fromisoformat(str(p["as_of"])[:10]): Decimal(p["price"])
                for p in conn.execute(
                    f"SELECT as_of, price FROM prices WHERE source = ? "
                    f"AND instrument_id IN ({group_marks})",
                    (US_PRICE_SOURCE, *group),
                )
            }
            us_price_days = us_closes.keys()
            ev_bounds = conn.execute(
                f"""
                SELECT MIN(le.trade_date) AS first_trade, MAX(le.trade_date) AS last_trade
                FROM ledger_events le
                WHERE le.instrument_id IN ({group_marks})
                  AND le.event_type IN ({unit_ev_marks})
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                """,
                (*group, *_UNIT_CHANGING_EVENTS),
            ).fetchone()
            first_trade: date | None = None
            last_unit_trade: date | None = None
            if ev_bounds is not None and ev_bounds["first_trade"]:
                try:
                    first_trade = date.fromisoformat(str(ev_bounds["first_trade"])[:10])
                    last_unit_trade = date.fromisoformat(str(ev_bounds["last_trade"])[:10])
                except ValueError:
                    first_trade = None
                    last_unit_trade = None
            if first_trade is None:
                # Demerger/merger child with no direct events: start from corporate action ex-date or open lot.
                ca_row = conn.execute(
                    f"SELECT MIN(ex_date) AS d FROM corporate_actions "
                    f"WHERE retired_at IS NULL AND new_instrument_id IN ({group_marks})",
                    tuple(group),
                ).fetchone()
                if ca_row is not None and ca_row["d"]:
                    try:
                        first_trade = date.fromisoformat(str(ca_row["d"])[:10])
                    except ValueError:
                        first_trade = None
            if first_trade is None:
                first_trade = open_holdings.get(inst_id) or (today - timedelta(days=365 * 5))
            if last_unit_trade is None:
                last_unit_trade = today

            trade_px = _own_trade_prices(conn, group)
            needs_history = _has_history_gap(first_trade, us_price_days) or _closes_miss_trades(
                us_closes, trade_px
            )
            is_incremental = False
            if refetch_history:
                start_d = first_trade - timedelta(days=7)
            elif not is_open:
                if not needs_history and max(us_price_days) >= last_unit_trade:
                    continue
                start_d = first_trade - timedelta(days=7)
            else:
                if needs_history:
                    start_d = first_trade - timedelta(days=7)
                else:
                    latest_us = max(us_price_days)
                    cand_start = latest_us - timedelta(days=_US_INCREMENTAL_OVERLAP_DAYS)
                    full_start = first_trade - timedelta(days=7)
                    if cand_start > full_start:
                        start_d = cand_start
                        is_incremental = True
                    else:
                        start_d = full_start

            # Always request through today so Yahoo returns every later split for accurate unadjustment.
            end_d = today + timedelta(days=2)
            asked += 1
            period1 = int(datetime.combine(start_d, datetime.min.time(), tzinfo=UTC).timestamp())
            period2 = int(datetime.combine(end_d, datetime.min.time(), tzinfo=UTC).timestamp())
            url = YAHOO_CHART_URL.format(symbol=sym, period1=period1, period2=period2)

            recorded_splits = _recorded_splits(conn, group)
            recorded_demergers = _recorded_demerger_dates(conn, group)
            explained_dates = set(recorded_splits) | recorded_demergers
            parsed: list[tuple[date, Decimal, Decimal | None]] = []
            yahoo_splits_map: dict[date, float] = {}
            had_network_error = False
            try:
                resp = client.get(url)
                if resp.status_code != 200:
                    if resp.status_code in (401, 403, 429) or resp.status_code >= 500:
                        had_network_error = True
                else:
                    parsed, yahoo_splits_map, ccy_err = _parse_yahoo_us_chart(
                        resp.json(),
                        recorded_splits,
                        expected_currency=str(r["currency"] or "USD"),
                        now_utc=now_utc,
                    )
                    if ccy_err is not None:
                        parsed = []
            except Exception:  # counted as a failed download
                had_network_error = True

            if not parsed:
                failed_tickers.append(ticker)
                if had_network_error:
                    errored_instruments.append(inst_id)
                continue

            # If an incremental window sees an unexplained split, refetch full history so the
            # split guard can compare pre-split trade prices instead of missing them and blocking.
            if is_incremental and any(s not in explained_dates for s in yahoo_splits_map):
                full_p1 = int(
                    datetime.combine(
                        first_trade - timedelta(days=7), datetime.min.time(), tzinfo=UTC
                    ).timestamp()
                )
                full_url = YAHOO_CHART_URL.format(symbol=sym, period1=full_p1, period2=period2)
                full_parsed: list[tuple[date, Decimal, Decimal | None]] = []
                full_splits_map: dict[date, float] = {}
                try:
                    full_resp = client.get(full_url)
                    if full_resp.status_code != 200:
                        if full_resp.status_code in (401, 403, 429) or full_resp.status_code >= 500:
                            had_network_error = True
                    else:
                        full_parsed, full_splits_map, full_ccy_err = _parse_yahoo_us_chart(
                            full_resp.json(),
                            recorded_splits,
                            expected_currency=str(r["currency"] or "USD"),
                            now_utc=now_utc,
                        )
                        if full_ccy_err is not None:
                            full_parsed = []
                except Exception:  # counted as a failed download
                    had_network_error = True
                if not full_parsed:
                    failed_tickers.append(ticker)
                    if had_network_error:
                        errored_instruments.append(inst_id)
                    continue
                parsed = full_parsed
                yahoo_splits_map = full_splits_map
                is_incremental = False

            yahoo_splits = sorted(yahoo_splits_map)
            own_px = _own_prices(conn, group)
            if not _matches_own_prices_for_exchange(
                parsed,
                trade_px,
                yahoo_splits_map,
                explained_dates,
                isin=r["isin"],
                exchange=r["exchange"],
            ):
                with write_tx(conn):
                    conn.executemany(
                        """
                        UPDATE instruments
                        SET metadata = json_set(
                            CASE WHEN json_valid(coalesce(metadata, '')) THEN metadata ELSE '{}' END,
                            '$.yahoo_us_exchange_mismatch',
                            ?
                        )
                        WHERE id = ?
                        """,
                        [(ticker, gid) for gid in group],
                    )
                failed_tickers.append(ticker)
                continue

            # For sold-out shares, discard bars after the last unit-changing trade after unadjustment.
            effective_parsed = (
                parsed if is_open else [row for row in parsed if row[0] <= last_unit_trade]
            )
            if not effective_parsed:
                failed_tickers.append(ticker)
                continue

            believable = _believable_prices(
                [(d, px) for d, px, _pc in effective_parsed],
                yahoo_splits,
                explained_dates,
                own_px,
                isin_current_on=None,
                # A US split keeps the ISIN, and shares can arrive later without a trade.
                cut_after_last_trade=False,
            )
            pre_split_cutoff, blocking_splits, already_counted = _unrecorded_pre_split_cutoff(
                native_ledger,
                inst_id,
                effective_parsed,
                yahoo_splits_map,
                explained_dates,
                trade_px,
            )
            if pre_split_cutoff < date.max:
                believable = [(d, px) for d, px in believable if d < pre_split_cutoff]
            # These lots already count the split's new shares; an older close is per old share.
            counted_from = max(already_counted, default=date.min)
            believable = [(d, px) for d, px in believable if d >= counted_from]

            kept = {d for d, _px in believable}
            prev_by_date = {d: pc for d, _px, pc in effective_parsed}
            if already_counted and believable:
                prev_by_date[believable[0][0]] = None  # the close before it is per old share
            first_parsed_date = effective_parsed[0][0]
            batch = [
                (
                    inst_id,
                    d.isoformat(),
                    US_PRICE_SOURCE,
                    str(px),
                    str(prev_by_date[d]) if prev_by_date.get(d) is not None else None,
                    "USD",
                )
                for d, px in believable
                # Skip the anchor bar of an incremental window so its stored prev_close isn't erased.
                if not (
                    is_incremental
                    and d == first_parsed_date
                    and prev_by_date.get(d) is None
                    and d in us_price_days
                )
            ]
            left_out = [
                (gid, d.isoformat(), US_PRICE_SOURCE)
                for gid in group
                for d, _px, _pc in effective_parsed
                if d not in kept
            ]
            withheld_split_dates = sorted(
                {
                    *(s.isoformat() for s in blocking_splits),
                    *(
                        s.isoformat()
                        for s in yahoo_splits
                        if s not in explained_dates
                        and s not in already_counted
                        and any(d >= s and d not in kept for d, _px, _pc in effective_parsed)
                    ),
                }
            )
            with write_tx(conn):
                if left_out:
                    conn.executemany(
                        "DELETE FROM prices WHERE instrument_id = ? AND as_of = ? AND source = ?",
                        left_out,
                    )
                if pre_split_cutoff < date.max:
                    conn.execute(
                        f"DELETE FROM prices WHERE instrument_id IN ({group_marks}) "
                        f"AND source = ? AND as_of >= ?",
                        (*group, US_PRICE_SOURCE, pre_split_cutoff.isoformat()),
                    )
                if already_counted:
                    # Also days this answer doesn't have, saved by an earlier sync.
                    conn.execute(
                        f"DELETE FROM prices WHERE instrument_id IN ({group_marks}) "
                        f"AND source = ? AND as_of < ?",
                        (*group, US_PRICE_SOURCE, counted_from.isoformat()),
                    )
                if batch:
                    conn.executemany(
                        """
                        INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET
                            price = excluded.price,
                            prev_close = excluded.prev_close,
                            currency = excluded.currency
                        """,
                        batch,
                    )
                if withheld_split_dates:
                    split_factors = json.dumps(
                        {d: yahoo_splits_map[date.fromisoformat(d)] for d in withheld_split_dates}
                    )
                    conn.executemany(
                        """
                        UPDATE instruments
                        SET metadata = json_remove(
                            json_set(
                                CASE WHEN json_valid(coalesce(metadata, '')) THEN metadata ELSE '{}' END,
                                '$.yahoo_us_unrecorded_split_dates',
                                json(?),
                                '$.yahoo_us_unrecorded_split_factors',
                                json(?)
                            ),
                            '$.yahoo_us_exchange_mismatch'
                        )
                        WHERE id = ?
                        """,
                        [
                            (json.dumps(withheld_split_dates), split_factors, gid)
                            for gid in group
                        ],
                    )
                else:
                    conn.executemany(
                        """
                        UPDATE instruments
                        SET metadata = json_remove(
                            CASE WHEN json_valid(coalesce(metadata, '')) THEN metadata ELSE '{}' END,
                            '$.yahoo_us_unrecorded_split_dates',
                            '$.yahoo_us_unrecorded_split_factors',
                            '$.yahoo_us_exchange_mismatch'
                        )
                        WHERE id = ?
                        """,
                        [(gid,) for gid in group],
                    )
                # Keep Yahoo's ratio even when it matches today: the user can edit the
                # split after this date leaves the daily sync window. These observations
                # are for advice only, separate from the dates that withhold prices.
                meta = native_ledger.instruments[inst_id].metadata
                previous = (
                    meta.get("yahoo_us_split_ratio_checks") if isinstance(meta, dict) else None
                )
                checks = {
                    day.isoformat(): factor
                    for day, factor in yahoo_splits_map.items()
                    if day in recorded_splits and day not in recorded_demergers
                }
                if is_incremental and isinstance(previous, dict):
                    # An edit may have moved the recorded split since the full sync.
                    checks.update({d: f for d, f in previous.items() if d < start_d.isoformat()})
                if checks != (previous or {}):
                    conn.executemany(
                        """
                        UPDATE instruments
                        SET metadata = json_patch(
                            json_remove(metadata, '$.yahoo_us_split_ratio_checks'), json(?)
                        )
                        WHERE id = ?
                        """,
                        [
                            (json.dumps({"yahoo_us_split_ratio_checks": checks or None}), gid)
                            for gid in group
                        ],
                    )
            if believable:
                max_d = max(d for d, _px in believable)
                if newest_saved_date is None or max_d > newest_saved_date:
                    newest_saved_date = max_d
            prices_upserted += len(batch)
            synced_instruments += 1
    finally:
        if own_client:
            client.close()

    if asked and len(errored_instruments) == asked:
        shares = "the US share" if asked == 1 else f"any of the {asked} US shares"
        raise HistoryUnavailableError(
            f"Yahoo Finance gave no prices for {shares} it was asked about. "
            "Chavanni tries again at the next sync."
        )
    if newest_saved_date is None:
        row = conn.execute(
            "SELECT MAX(as_of) AS d FROM prices WHERE source = ?", (US_PRICE_SOURCE,)
        ).fetchone()
        if row is not None and row["d"]:
            try:
                newest_saved_date = date.fromisoformat(str(row["d"])[:10])
            except ValueError:
                newest_saved_date = None
    if asked == 0:
        return {
            "skipped": True,
            "reason": "No open US shares needed a price update.",
            "held_instruments": len(candidates),
            "synced_instruments": 0,
            "prices_upserted": 0,
            "failed_tickers": failed_tickers,
            "errored_instruments": errored_instruments,
            "data_date": newest_saved_date.isoformat() if newest_saved_date else None,
        }
    return {
        "held_instruments": len(candidates),
        "synced_instruments": synced_instruments,
        "prices_upserted": prices_upserted,
        "failed_tickers": failed_tickers,
        "errored_instruments": errored_instruments,
        "data_date": newest_saved_date.isoformat() if newest_saved_date else None,
    }
