"""Foreign exchange rates (SBI TT buying rate + manual overrides, #328).

Rates come from State Bank of India's daily Telegraphic Transfer (TT) buying rate, archived by
`sahilgupta/sbi-fx-ratekeeper`. A bundled copy ships under `src/chavanni/data/sbi_tt_buy_usd.csv`
(verified by SHA-256 and read through when the database has no synced row for a date), while live
sync writes rows into `fx_rates(source='sbi_tt_buy')` and user-entered overrides live in
`fx_rates(source='manual')`.

Lookup rules:
- USD -> INR only for now (`SUPPORTED_FX_BASES = {"USD"}`).
- A zero rate counts as missing.
- Multiple rows on the same date use the last non-zero rate of the day.
- A missing day carries back the latest published rate up to 7 calendar days (`[d - 7d, d]`).
  Beyond 7 days (or before the archive begins on 2020-01-06 with no manual override), lookup
  returns `None`.
- On any given date `d`, `manual` wins over `sbi_tt_buy` (DB), which wins over the bundled copy.
  Across dates within the 7-day window, the most recent date wins (so a manual rate on an older
  date does not beat a newer published SBI rate).
- Tax (`tax_lookup`) carries an earlier rate back only once SBI's own rates (synced or bundled)
  reach the day asked for. Until then SBI may still publish one for it.
- "Previous month-end" is a pure Python date helper (`previous_month_end`), not a stored rate type.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from importlib import resources
from typing import Any

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx

logger = logging.getLogger(__name__)

SUPPORTED_FX_BASES: frozenset[str] = frozenset({"USD"})
DEFAULT_QUOTE = "INR"
MAX_FX_LOOKBACK_DAYS = 7
MIN_FX_DATE = date(1900, 1, 1)

SOURCE_SBI_TT_BUY = "sbi_tt_buy"
SOURCE_SBI_BUNDLED = "sbi_tt_buy_bundled"
SOURCE_MANUAL = "manual"
SOURCE_IDENTITY = "identity"
ALLOWED_DB_FX_SOURCES: frozenset[str] = frozenset({SOURCE_SBI_TT_BUY, SOURCE_MANUAL})

BUNDLED_SBI_USD_FILE = "sbi_tt_buy_usd.csv"
BUNDLED_SBI_USD_SHA256 = "0702988e0982f95493d4aaee5cbf12be14f8e86b0d987c3d9c096ef38b5629cc"
SBI_GITHUB_REF_PREFIX = "https://github.com/sahilgupta/"

_SOURCE_LABELS: dict[str, str] = {
    SOURCE_MANUAL: "Entered by you",
    SOURCE_SBI_TT_BUY: "SBI TT buying rate",
    SOURCE_SBI_BUNDLED: "SBI TT buying rate (bundled copy)",
    SOURCE_IDENTITY: "Same currency",
}


@dataclass(frozen=True, slots=True)
class FxRateLookup:
    base: str
    quote: str
    requested_date: date
    as_of: date
    rate: Decimal
    source: str
    source_label: str
    source_ref: str | None
    carried_back_days: int


def source_label_for(source: str) -> str:
    return _SOURCE_LABELS.get(source, source)


def safe_sbi_source_ref(ref: str | None) -> str | None:
    """Return `ref` only if it is an HTTPS link to the upstream SBI archive repo."""
    text = (ref or "").strip()
    if text.startswith(SBI_GITHUB_REF_PREFIX):
        return text
    return None


def previous_month_end(d: date) -> date:
    """Last calendar day of the month immediately preceding `d`."""
    return d.replace(day=1) - timedelta(days=1)


def _parse_sbi_datetime(raw: str, line_no: int) -> tuple[date, tuple[int, int, int]]:
    text = raw.strip()
    if not text:
        raise ValueError(f"SBI FX CSV line {line_no}: blank DATE.")
    parts = text.split()
    if len(parts) not in (1, 2):
        raise ValueError(f"SBI FX CSV line {line_no}: invalid DATE {raw!r}.")
    date_part = parts[0]
    try:
        parsed_date = date.fromisoformat(date_part)
    except ValueError as exc:
        raise ValueError(f"SBI FX CSV line {line_no}: invalid DATE {raw!r}.") from exc
    if parsed_date.isoformat() != date_part:
        raise ValueError(f"SBI FX CSV line {line_no}: non-ISO DATE {raw!r}.")
    if len(parts) == 1:
        return parsed_date, (0, 0, 0)
    time_bits = parts[1].split(":")
    if len(time_bits) not in (2, 3) or not all(b.isascii() and b.isdigit() for b in time_bits):
        raise ValueError(f"SBI FX CSV line {line_no}: invalid time in DATE {raw!r}.")
    hh = int(time_bits[0])
    mm = int(time_bits[1])
    ss = int(time_bits[2]) if len(time_bits) == 3 else 0
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        raise ValueError(f"SBI FX CSV line {line_no}: out-of-range time in DATE {raw!r}.")
    return parsed_date, (hh, mm, ss)


def _parse_sbi_rate(raw: str, line_no: int) -> Decimal | None:
    """Parse `TT BUY` as Decimal. Blank or zero returns None (missing); malformed raises."""
    text = raw.strip()
    if not text:
        return None
    try:
        val = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"SBI FX CSV line {line_no}: invalid TT BUY rate {raw!r}.") from exc
    if not val.is_finite():
        raise ValueError(f"SBI FX CSV line {line_no}: non-finite TT BUY rate {raw!r}.")
    if val < 0:
        raise ValueError(f"SBI FX CSV line {line_no}: negative TT BUY rate {raw!r}.")
    if val == 0:
        return None
    return val


def parse_sbi_usd_csv(
    text: str,
    *,
    max_date: date | None = None,
) -> dict[date, tuple[Decimal, str | None]]:
    """Parse an `SBI_REFERENCE_RATES_USD.csv` payload strictly into `{date: (rate, source_ref)}`.

    - Rejects missing required headers (`DATE`, `TT BUY`), truncated/ragged rows, unparseable
      dates/rates, negative rates, and (when `max_date` is set) future dates.
    - Treats zero or blank `TT BUY` as missing without erasing an earlier non-zero rate on the
      same day.
    - Keeps the last non-zero rate of the day ordered by `(timestamp, row_index)`.
    """
    if not text or not text.strip():
        raise ValueError("SBI FX CSV is empty.")
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    try:
        raw_header = next(reader)
    except StopIteration as exc:
        raise ValueError("SBI FX CSV has no header row.") from exc
    except csv.Error as exc:
        raise ValueError(f"SBI FX CSV could not be parsed: {exc}") from exc
    header = [col.strip() for col in raw_header]
    expected_cols = len(header)
    if "DATE" not in header or "TT BUY" not in header:
        raise ValueError("SBI FX CSV is missing required DATE or TT BUY column.")
    date_idx = header.index("DATE")
    tt_buy_idx = header.index("TT BUY")
    pdf_idx = header.index("PDF FILE") if "PDF FILE" in header else None

    best_by_date: dict[date, tuple[tuple[int, int, int], int, Decimal, str | None]] = {}
    try:
        for line_no, row in enumerate(reader, start=2):
            if not row or not any(cell.strip() for cell in row):
                continue
            if len(row) != expected_cols:
                raise ValueError(
                    f"SBI FX CSV line {line_no}: expected {expected_cols} columns, got {len(row)}."
                )
            parsed_date, time_key = _parse_sbi_datetime(row[date_idx], line_no)
            if max_date is not None and parsed_date > max_date:
                raise ValueError(
                    f"SBI FX CSV line {line_no}: future date {parsed_date.isoformat()} "
                    f"is after {max_date.isoformat()}."
                )
            rate = _parse_sbi_rate(row[tt_buy_idx], line_no)
            if rate is None:
                continue
            ref = safe_sbi_source_ref(row[pdf_idx]) if pdf_idx is not None else None
            order_key = (time_key, line_no)
            prev = best_by_date.get(parsed_date)
            if prev is None or order_key >= (prev[0], prev[1]):
                best_by_date[parsed_date] = (time_key, line_no, rate, ref)
    except csv.Error as exc:
        raise ValueError(f"SBI FX CSV could not be parsed: {exc}") from exc

    return {d: (entry[2], entry[3]) for d, entry in sorted(best_by_date.items())}


@lru_cache(maxsize=1)
def load_bundled_sbi_usd_rates() -> Mapping[date, tuple[Decimal, str | None]]:
    """Load and SHA-256 verify the bundled SBI USD TT buying rate archive.

    Does not apply a `today_ist()` cutoff so tests with pinned earlier clocks still read the
    verified bundled archive cleanly; fails closed on hash or parse error.
    """
    try:
        raw = resources.files("chavanni").joinpath("data", BUNDLED_SBI_USD_FILE).read_bytes()
    except OSError as exc:
        logger.error("Could not read bundled SBI FX archive %s: %s", BUNDLED_SBI_USD_FILE, exc)
        return {}
    digest = hashlib.sha256(raw).hexdigest()
    if digest != BUNDLED_SBI_USD_SHA256:
        logger.error(
            "Bundled SBI FX archive SHA-256 mismatch (got %s, expected %s); ignoring bundle.",
            digest,
            BUNDLED_SBI_USD_SHA256,
        )
        return {}
    try:
        return parse_sbi_usd_csv(raw.decode("utf-8"), max_date=None)
    except (UnicodeDecodeError, ValueError) as exc:
        logger.error("Bundled SBI FX archive failed validation: %s", exc)
        return {}


@dataclass(frozen=True, slots=True)
class FxRateStore:
    """In-memory FX rate index (manual > synced SBI > bundled SBI) for fast ledger reads."""

    quote: str
    manual: Mapping[str, Mapping[date, tuple[Decimal, str | None]]]
    sbi: Mapping[str, Mapping[date, tuple[Decimal, str | None]]]
    bundled: Mapping[str, Mapping[date, tuple[Decimal, str | None]]]
    _published_through: Mapping[str, date] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        through: dict[str, date] = {}
        for rates in (self.sbi, self.bundled):
            for base, by_day in rates.items():
                if by_day:
                    through[base] = max(through.get(base, date.min), max(by_day))
        object.__setattr__(self, "_published_through", through)

    def latest_date(self, base: str) -> date | None:
        clean_base = base.strip().upper()
        dates = [
            *self.manual.get(clean_base, {}).keys(),
            *self.sbi.get(clean_base, {}).keys(),
            *self.bundled.get(clean_base, {}).keys(),
        ]
        return max(dates) if dates else None

    def first_published_date(self, base: str) -> date | None:
        """The first day SBI's own rates cover. Only a manual rate can fill an earlier one."""
        clean_base = base.strip().upper()
        dates = [
            *self.sbi.get(clean_base, {}).keys(),
            *self.bundled.get(clean_base, {}).keys(),
        ]
        return min(dates) if dates else None

    def tax_lookup(self, base: str, target_date: date) -> FxRateLookup | None:
        """`lookup` for tax figures: an earlier rate waits until SBI's rates reach the day."""
        found = self.lookup(base, target_date)
        if found is None or found.as_of == target_date:
            return found
        through = self._published_through.get(found.base)
        return found if through is not None and through >= target_date else None

    def lookup(
        self,
        base: str,
        target_date: date,
        *,
        quote: str = DEFAULT_QUOTE,
        max_lookback_days: int = MAX_FX_LOOKBACK_DAYS,
    ) -> FxRateLookup | None:
        clean_base = base.strip().upper()
        clean_quote = quote.strip().upper()
        if clean_base == clean_quote:
            return FxRateLookup(
                base=clean_base,
                quote=clean_quote,
                requested_date=target_date,
                as_of=target_date,
                rate=Decimal("1"),
                source=SOURCE_IDENTITY,
                source_label=source_label_for(SOURCE_IDENTITY),
                source_ref=None,
                carried_back_days=0,
            )
        if clean_quote != self.quote or clean_base not in SUPPORTED_FX_BASES:
            return None
        if target_date < MIN_FX_DATE:
            return None
        manual_map = self.manual.get(clean_base, {})
        sbi_map = self.sbi.get(clean_base, {})
        bundled_map = self.bundled.get(clean_base, {})
        for delta in range(max_lookback_days + 1):
            cand_date = target_date - timedelta(days=delta)
            if cand_date in manual_map:
                rate, ref = manual_map[cand_date]
                return FxRateLookup(
                    base=clean_base,
                    quote=clean_quote,
                    requested_date=target_date,
                    as_of=cand_date,
                    rate=rate,
                    source=SOURCE_MANUAL,
                    source_label=source_label_for(SOURCE_MANUAL),
                    source_ref=ref,
                    carried_back_days=delta,
                )
            if cand_date in sbi_map:
                rate, ref = sbi_map[cand_date]
                return FxRateLookup(
                    base=clean_base,
                    quote=clean_quote,
                    requested_date=target_date,
                    as_of=cand_date,
                    rate=rate,
                    source=SOURCE_SBI_TT_BUY,
                    source_label=source_label_for(SOURCE_SBI_TT_BUY),
                    source_ref=ref,
                    carried_back_days=delta,
                )
            if cand_date in bundled_map:
                rate, ref = bundled_map[cand_date]
                return FxRateLookup(
                    base=clean_base,
                    quote=clean_quote,
                    requested_date=target_date,
                    as_of=cand_date,
                    rate=rate,
                    source=SOURCE_SBI_BUNDLED,
                    source_label=source_label_for(SOURCE_SBI_BUNDLED),
                    source_ref=ref,
                    carried_back_days=delta,
                )
        return None


def load_fx_store(
    conn: sqlite3.Connection,
    *,
    bases: Collection[str] = SUPPORTED_FX_BASES,
    quote: str = DEFAULT_QUOTE,
) -> FxRateStore:
    """Load DB FX rates for `bases` merged with the bundled SBI copy."""
    clean_quote = quote.strip().upper()
    clean_bases = sorted({b.strip().upper() for b in bases if b.strip().upper() in SUPPORTED_FX_BASES})
    manual: dict[str, dict[date, tuple[Decimal, str | None]]] = {b: {} for b in clean_bases}
    sbi: dict[str, dict[date, tuple[Decimal, str | None]]] = {b: {} for b in clean_bases}
    bundled: dict[str, Mapping[date, tuple[Decimal, str | None]]] = {}
    if clean_bases:
        marks = ",".join("?" for _ in clean_bases)
        rows = conn.execute(
            f"""
            SELECT base, as_of, source, rate, source_ref
            FROM fx_rates
            WHERE quote = ? AND base IN ({marks})
            """,
            (clean_quote, *clean_bases),
        ).fetchall()
        for r in rows:
            b = str(r["base"]).strip().upper()
            src = str(r["source"])
            try:
                as_of_d = date.fromisoformat(str(r["as_of"]))
                rate_val = Decimal(str(r["rate"]))
            except (ValueError, InvalidOperation):
                continue
            if not rate_val.is_finite() or rate_val <= 0:
                continue
            ref = safe_sbi_source_ref(r["source_ref"]) if src == SOURCE_SBI_TT_BUY else None
            if src == SOURCE_MANUAL:
                manual[b][as_of_d] = (rate_val, ref)
            elif src == SOURCE_SBI_TT_BUY:
                sbi[b][as_of_d] = (rate_val, ref)
        if clean_quote == DEFAULT_QUOTE and "USD" in clean_bases:
            bundled["USD"] = load_bundled_sbi_usd_rates()
    return FxRateStore(quote=clean_quote, manual=manual, sbi=sbi, bundled=bundled)


def has_foreign_trades(
    conn: sqlite3.Connection,
    *,
    bases: Collection[str] = SUPPORTED_FX_BASES,
) -> bool:
    """True if any non-reversed ledger event uses a supported foreign currency (including sold shares)."""
    clean_bases = sorted({b.strip().upper() for b in bases if b.strip()})
    if not clean_bases:
        return False
    marks = ",".join("?" for _ in clean_bases)
    row = conn.execute(
        f"""
        SELECT 1
        FROM ledger_events le
        JOIN instruments i ON i.id = le.instrument_id
        WHERE le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
          AND (
              upper(trim(coalesce(le.currency, 'INR'))) IN ({marks})
              OR upper(trim(coalesce(i.currency, 'INR'))) IN ({marks})
          )
        LIMIT 1
        """,
        (*clean_bases, *clean_bases),
    ).fetchone()
    return row is not None


def validate_fx_currency(base: str, quote: str = DEFAULT_QUOTE) -> tuple[str, str]:
    clean_base = base.strip().upper()
    clean_quote = quote.strip().upper()
    if clean_base not in SUPPORTED_FX_BASES:
        raise ValueError(
            f"Unsupported currency {base!r}. Supported currencies: {', '.join(sorted(SUPPORTED_FX_BASES))}."
        )
    if clean_quote != DEFAULT_QUOTE:
        raise ValueError(f"Unsupported quote currency {quote!r}; only {DEFAULT_QUOTE} is supported.")
    return clean_base, clean_quote


def parse_manual_fx_rate(raw_rate: str) -> Decimal:
    from chavanni.core.ledger.mutations import parse_event_decimal

    val = parse_event_decimal("rate", raw_rate)
    if val <= 0:
        raise ValueError("Rate must be greater than zero.")
    if val > Decimal("1000000"):
        raise ValueError("Rate is unreasonably large.")
    return val


def set_manual_fx_rate(
    conn: sqlite3.Connection,
    *,
    base: str,
    as_of: date,
    rate: str | Decimal,
    quote: str = DEFAULT_QUOTE,
) -> dict[str, Any]:
    """Save or update a manual FX rate override (`source='manual'`), winning over SBI for `as_of`."""
    clean_base, clean_quote = validate_fx_currency(base, quote)
    if as_of < MIN_FX_DATE:
        raise ValueError(f"Exchange rate date must be {MIN_FX_DATE.isoformat()} or later.")
    if as_of > today_ist():
        raise ValueError("Exchange rate date cannot be in the future.")
    clean_rate = rate if isinstance(rate, Decimal) else parse_manual_fx_rate(rate)
    if not clean_rate.is_finite() or clean_rate <= 0:
        raise ValueError("Rate must be greater than zero.")
    rate_str = format(clean_rate, "f")
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO fx_rates (base, quote, as_of, source, rate, source_ref)
            VALUES (?, ?, ?, ?, ?, NULL)
            ON CONFLICT(base, quote, as_of, source) DO UPDATE SET
                rate = excluded.rate,
                source_ref = NULL
            """,
            (clean_base, clean_quote, as_of.isoformat(), SOURCE_MANUAL, rate_str),
        )
    return {
        "base": clean_base,
        "quote": clean_quote,
        "as_of": as_of.isoformat(),
        "source": SOURCE_MANUAL,
        "source_label": source_label_for(SOURCE_MANUAL),
        "rate": rate_str,
        "source_ref": None,
    }


def delete_manual_fx_rate(
    conn: sqlite3.Connection,
    *,
    base: str,
    as_of: date,
    quote: str = DEFAULT_QUOTE,
) -> bool:
    """Remove a manual FX rate override so the archive/bundled rate takes over again."""
    clean_base, clean_quote = validate_fx_currency(base, quote)
    with write_tx(conn):
        cur = conn.execute(
            """
            DELETE FROM fx_rates
            WHERE base = ? AND quote = ? AND as_of = ? AND source = ?
            """,
            (clean_base, clean_quote, as_of.isoformat(), SOURCE_MANUAL),
        )
    return cur.rowcount > 0


def export_fx_rate_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Rows to write to `fx_rates.csv` in a ledger archive export.

    Always exports every row stored in `fx_rates` (including manual overrides). When the ledger
    has foreign trades, also merges bundled SBI USD days missing from `fx_rates` as `sbi_tt_buy`
    so an exported archive carries complete rates even if the sync job never ran. Rupee-only
    ledgers keep `fx_rates.csv` empty unless rates were synced or entered manually.
    """
    rows = conn.execute(
        """
        SELECT base, quote, as_of, source, rate, source_ref
        FROM fx_rates
        ORDER BY base, quote, as_of, source
        """
    ).fetchall()
    out: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        key = (str(d["base"]), str(d["quote"]), str(d["as_of"]), str(d["source"]))
        out[key] = d
    if has_foreign_trades(conn):
        for as_of_d, (rate_val, ref) in load_bundled_sbi_usd_rates().items():
            key = ("USD", DEFAULT_QUOTE, as_of_d.isoformat(), SOURCE_SBI_TT_BUY)
            if key not in out:
                out[key] = {
                    "base": "USD",
                    "quote": DEFAULT_QUOTE,
                    "as_of": as_of_d.isoformat(),
                    "source": SOURCE_SBI_TT_BUY,
                    "rate": str(rate_val),
                    "source_ref": ref,
                }
    return [out[k] for k in sorted(out)]
