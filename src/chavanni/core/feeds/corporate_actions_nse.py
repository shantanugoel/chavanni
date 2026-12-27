"""NSE PR zip (`bc*.csv`) corporate-action data feed (stores facts; makes no proposal decisions)."""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.nse_bhavcopy import (
    BROWSER_HEADERS,
    MAX_ZIP_UNCOMPRESSED,
    BhavcopyRow,
    _extract_csv_from_zip,
    parse_bhavcopy_csv,
    record_nse_bhavcopy_membership,
)
from chavanni.core.feeds.nse_bhavcopy import _fetch_day as _fetch_nse_bhavcopy_day
from chavanni.core.ledger.isin_history import (
    clean_isin,
    stored_instrument_on_date,
    valid_isin_format,
)

NSE_PR_ZIP_URL = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR{dmy}.zip"
MAX_PR_ZIP_COMPRESSED = 25 * 1024 * 1024  # 25 MB cap
DEFAULT_CA_GAP_FILL_DAYS = 14
MAX_BACKFILL_SPAN_DAYS = 366

NO_DATA_DAYS_KEY = "feed_state_nse_ca_no_data_days"
# A new name when a change here reads a file better than before, so files already read are read again.
COVERED_DAYS_KEY = "feed_state_nse_ca_covered_days_3"
# The longest run of market holidays and weekends to step over to find the session before a day.
_MAX_DAYS_BETWEEN_SESSIONS = 7

# Equity / ETF / SME series to keep; debt/bond/block series are ignored.
ALLOWED_EQUITY_SERIES = frozenset({"EQ", "BE", "BZ", "SM", "ST"})
_SERIES_PRIORITY: dict[str, int] = {"EQ": 0, "BE": 1, "SM": 2, "ST": 3, "BZ": 4}

_BC_FILENAME_EXACT_RE = re.compile(r"^bc\d{6}\.csv$", re.IGNORECASE)
_BC_FILENAME_FALLBACK_RE = re.compile(r"^bc.*\.csv$", re.IGNORECASE)

# Structural action detectors (case-insensitive). NSE shortens words and can leave out the space
# after them: "CNSLDATNRE1 TO RS10", "RIGHTS97:1000".
_SPLIT_RE = re.compile(
    r"\b(?:FV\s*SPLT|CNSLDATN|(?:FACE\s+VALUE\s+SPLIT|SUB[-\s]?DIVISION|SPLIT|CONSOLIDATION)\b)",
    re.IGNORECASE,
)
_BONUS_RE = re.compile(r"\bBONUS(?![A-Z])", re.IGNORECASE)
_DEMERGER_RE = re.compile(r"\b(?:DEMERGER|DE-MERGER|SPIN[-\s]?OFF|SPINOFF)\b", re.IGNORECASE)
_MERGER_RE = re.compile(r"\b(?:MERGER|AMALGAMATION)\b", re.IGNORECASE)
_RIGHTS_RE = re.compile(r"\b(?:RIGHTS?\s+ISSUE|(?:RIGHTS|RGHTS|RGTS)(?![A-Z]))", re.IGNORECASE)
_CAP_RED_RE = re.compile(
    r"\b(?:CAPITAL\s+REDUCTION|REDUCTION\s+OF\s+CAPITAL|FACE\s+VALUE\s+REDUCTION)\b",
    re.IGNORECASE,
)

# Purely routine clauses that can be skipped ONLY when the entire purpose consists of them.
_ROUTINE_CLAUSE_RE = re.compile(
    r"^(?:"
    # NSE shortens these: "INTDIV - RS 3 PER SH", "INT DIV - RE 1", "SPLDIV-1.50/INTDIV-1.50".
    # A second number can belong to another action it shortened too.
    r"(?:INT|INTERIM|FIN|FINAL|SPL|SPECIAL|ANN|ANNUAL)?[\s.-]*DIV(?:IDEND)?\b\D*(?:\d+(?:\.\d+)?)?\D*"
    r"|AGM\b.*"
    r"|EGM\b.*"
    r"|ANNUAL\s+GENERAL\s+MEETING\b.*"
    r"|EXTRA[-\s]?ORDINARY\s+GENERAL\s+MEETING\b.*"
    r"|BOOK\s+CLOSURE\b.*"
    r"|INTEREST\s+PAYMENT\b.*"
    r"|INTEREST\b.*"
    r"|E[-\s]?VOTING\b.*"
    r"|REDEMPTION\b.*"
    r"|BUY\s*BACK\b.*"
    r"|BUYBACK\b.*"
    r"|RECORD\s+DATE\s+FOR\s+(?:DIVIDEND|INTEREST)\b.*"
    r")$",
    re.IGNORECASE,
)
# Two dividends in one row: "DIV/SPDV - RS 2 & 1", "INTDVSPDVRS 7.50 & 86.50". It must match the whole
# purpose, so a ratio or another action after the amounts is still kept.
_TWO_DIVIDENDS_RE = re.compile(
    r"(?:INT|FIN)?\s*DI?V\s*/?\s*SPL?\s*DI?V[\s-]*(?:R[SE]\.?)?\s*\d+(?:\.\d+)?"
    r"\s*[&/]\s*(?:R[SE]\.?)?\s*\d+(?:\.\d+)?(?:\s*PER\s+SH(?:ARE)?)?",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(r"\s*(?:/|;|,|&|\band\b|\+)\s*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class NseBcRow:
    trade_date: date
    symbol: str
    series: str
    ex_date: date
    record_date: date | None
    raw_purpose: str
    event_category: str
    # NSE gave no ex-date, so `ex_date` holds the record date, which is usually the same day. It is
    # good enough to find who held the share, not to record the action.
    ex_date_from_record_date: bool = False


def parse_nse_ca_date(raw: str | None) -> date | None:
    """Parse NSE `bc` CSV date supporting DD/MM/YYYY, YYYY-MM-DD, DD-MMM-YYYY, and DD-MM-YYYY."""
    text = (raw or "").strip()
    if not text or text.upper() in ("-", "--", "NIL", "N/A", "NA", "NULL"):
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized NSE corporate-action date format: {raw!r}")


def _is_purely_routine_purpose(purpose: str) -> bool:
    """True only when every clause in `purpose` is a routine dividend/AGM/EGM/interest notice."""
    text = purpose.strip()
    if not text:
        return True
    # Any structural keyword anywhere in the text must NEVER be filtered out.
    if (
        _SPLIT_RE.search(text)
        or _BONUS_RE.search(text)
        or _DEMERGER_RE.search(text)
        or _MERGER_RE.search(text)
        or _RIGHTS_RE.search(text)
        or _CAP_RED_RE.search(text)
    ):
        return False
    if _TWO_DIVIDENDS_RE.fullmatch(text):
        return True
    # "RS 5/-" is an amount, not the end of a clause.
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(text.replace("/-", " ")) if c.strip()]
    if not clauses:
        return True
    return all(_ROUTINE_CLAUSE_RE.match(c) is not None for c in clauses)


def classify_nse_purpose(purpose: str) -> str:
    """Tag a structural NSE `bc` purpose string without making proposal decisions."""
    has_split = _SPLIT_RE.search(purpose) is not None
    has_bonus = _BONUS_RE.search(purpose) is not None
    if has_split and has_bonus:
        return "split_and_bonus"
    if has_split:
        return "split"
    if has_bonus:
        return "bonus"
    if _DEMERGER_RE.search(purpose) is not None:
        return "demerger"
    if _MERGER_RE.search(purpose) is not None:
        return "merger"
    if _RIGHTS_RE.search(purpose) is not None:
        return "rights"
    if _CAP_RED_RE.search(purpose) is not None:
        return "capital_reduction"
    return "other_unparsed"


def extract_bc_csv_from_pr_zip(zip_bytes: bytes) -> tuple[str, str]:
    """Extract `(csv_filename, csv_text)` for `bc*.csv` from an NSE `PR<DDMMYY>.zip` bundle.

    Raises `ValueError` if the zip is oversized, corrupt, encrypted, or missing `bc*.csv`.
    """
    if len(zip_bytes) > MAX_PR_ZIP_COMPRESSED:
        raise ValueError(
            f"NSE PR zip exceeds {MAX_PR_ZIP_COMPRESSED // (1024 * 1024)} MB safety limit."
        )
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Corrupt NSE PR zip archive: {exc}") from exc

    with zf_ctx as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        exact = [
            info
            for info in infos
            if _BC_FILENAME_EXACT_RE.match(info.filename.rsplit("/", 1)[-1])
        ]
        candidates = exact or [
            info
            for info in infos
            if _BC_FILENAME_FALLBACK_RE.match(info.filename.rsplit("/", 1)[-1])
        ]
        if not candidates:
            raise ValueError(
                "NSE PR zip archive does not contain a bc*.csv corporate-action file."
            )
        target = candidates[0]
        if target.flag_bits & 0x1:
            raise ValueError(f"NSE PR zip entry '{target.filename}' is encrypted.")
        if target.file_size > MAX_ZIP_UNCOMPRESSED:
            raise ValueError(
                f"NSE PR zip entry '{target.filename}' exceeds uncompressed safety limit."
            )
        raw = zf.read(target.filename)
        if len(raw) > MAX_ZIP_UNCOMPRESSED:
            raise ValueError(
                f"NSE PR zip entry '{target.filename}' exceeds uncompressed safety limit."
            )
        return target.filename.rsplit("/", 1)[-1], raw.decode("utf-8-sig", errors="replace")


def parse_nse_bc_csv(text: str, *, trade_date: date) -> list[NseBcRow]:
    """Parse NSE `bc*.csv` text into structural `NseBcRow` entries.

    Raises `ValueError` loudly if required headers are missing or a structural row has an
    unparseable ex-date. Does NOT collapse repeated series before bundle-date ISIN matching.
    """
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("NSE bc CSV is empty or missing header row.")
    header_map: dict[str, str] = {
        str(col).strip().upper(): col for col in reader.fieldnames if col is not None
    }
    symbol_col = header_map.get("SYMBOL")
    series_col = header_map.get("SERIES")
    purpose_col = header_map.get("PURPOSE")
    ex_dt_col = header_map.get("EX_DT") or header_map.get("EX_DATE") or header_map.get("EXDATE")
    rec_dt_col = header_map.get("RECORD_DT") or header_map.get("RECORD_DATE")

    missing = []
    if not symbol_col:
        missing.append("SYMBOL")
    if not series_col:
        missing.append("SERIES")
    if not purpose_col:
        missing.append("PURPOSE")
    if not ex_dt_col:
        missing.append("EX_DT")
    if missing:
        raise ValueError(
            f"NSE bc CSV is missing required column(s): {', '.join(missing)}. "
            "NSE may have changed the PR file layout."
        )

    out: list[NseBcRow] = []
    for raw in reader:
        symbol = str(raw.get(symbol_col) or "").strip().upper()
        series = str(raw.get(series_col) or "").strip().upper()
        purpose = " ".join(str(raw.get(purpose_col) or "").split())
        if not symbol or not purpose:
            continue
        if series not in ALLOWED_EQUITY_SERIES:
            continue
        if _is_purely_routine_purpose(purpose):
            continue
        ex_date = parse_nse_ca_date(raw.get(ex_dt_col))
        record_date = parse_nse_ca_date(raw.get(rec_dt_col)) if rec_dt_col else None
        dated = ex_date or record_date
        if dated is None:
            # Announced without any date yet (e.g. board meeting / pending date).
            continue
        out.append(
            NseBcRow(
                trade_date=trade_date,
                symbol=symbol,
                series=series,
                ex_date=dated,
                record_date=record_date,
                raw_purpose=purpose,
                event_category=classify_nse_purpose(purpose),
                ex_date_from_record_date=ex_date is None,
            )
        )
    return out


def _fetch_pr_zip_day(client: httpx.Client, d: date) -> httpx.Response:
    url = NSE_PR_ZIP_URL.format(dmy=d.strftime("%d%m%y"))
    return client.get(url, headers=BROWSER_HEADERS)


def _fetch_bundle_bhavcopy(
    client: httpx.Client, d: date
) -> tuple[list[BhavcopyRow], str | None]:
    """Fetch and parse the NSE bhavcopy for `d` to resolve `(symbol, series) -> ISIN`."""
    try:
        resp = _fetch_nse_bhavcopy_day(client, d)
    except httpx.HTTPError as exc:
        return [], f"{type(exc).__name__}: {exc}"
    if resp.status_code != 200 or len(resp.content) <= 100:
        return [], f"HTTP {resp.status_code}"
    try:
        csv_text = _extract_csv_from_zip(resp.content)
        rows = parse_bhavcopy_csv(csv_text)
        return rows, None if rows else "no usable rows"
    except (zipfile.BadZipFile, ValueError) as exc:
        return [], str(exc)


class _DayShares:
    """The shares in one day's price file, by symbol."""

    def __init__(self, rows: list[BhavcopyRow]) -> None:
        self.rows = rows
        self._by_series = {(r.symbol, r.series): r for r in rows}
        self._by_symbol: dict[str, dict[str, BhavcopyRow]] = {}
        for r in rows:
            if r.series in ALLOWED_EQUITY_SERIES:
                self._by_symbol.setdefault(r.symbol, {}).setdefault(r.isin, r)

    def isins(self, symbol: str) -> frozenset[str]:
        """Every ISIN the share had that day, in any series."""
        return frozenset(self._by_symbol.get(symbol, {}))

    def find(self, symbol: str, series: str) -> tuple[BhavcopyRow, str] | None:
        """The share and how it matched. A share can move between series such as EQ and BE."""
        exact = self._by_series.get((symbol, series))
        if exact is not None:
            return exact, "bundle_bhavcopy_exact"
        same_symbol = list(self._by_symbol.get(symbol, {}).values())
        return (same_symbol[0], "bundle_bhavcopy_symbol") if len(same_symbol) == 1 else None


ShareIsins = dict[str, frozenset[str]]


def read_share_isins(
    client: httpx.Client, day: date, symbols: set[str]
) -> tuple[ShareIsins, str | None]:
    """The ISINs `symbols` had in the price file of `day`, or why it couldn't be read."""
    rows, error = _fetch_bundle_bhavcopy(client, day)
    shares = _DayShares(rows)
    return {symbol: shares.isins(symbol) for symbol in symbols}, error


class _PriceFiles:
    """NSE's daily price files for one run. It keeps the last few, as neighbouring days share them."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client
        self._read: dict[date, _DayShares | None] = {}
        self.errors: list[str] = []

    def _get(self, day: date) -> tuple[_DayShares | None, str | None]:
        if day in self._read:
            return self._read[day], None if self._read[day] else "HTTP 404"
        rows, error = _fetch_bundle_bhavcopy(self._client, day)
        if error is not None and error != "HTTP 404":
            return None, error
        while len(self._read) >= _MAX_DAYS_BETWEEN_SESSIONS + 1:
            self._read.pop(next(iter(self._read)))
        self._read[day] = _DayShares(rows) if error is None else None
        return self._read[day], error

    def on(self, day: date) -> _DayShares | None:
        shares, error = self._get(day)
        if error is not None:
            self.errors.append(f"{day.isoformat()}: price file: {error}")
        return shares

    def session_before(self, day: date) -> _DayShares | None:
        back = range(1, _MAX_DAYS_BETWEEN_SESSIONS + 1)
        return self._first_session(
            [day - timedelta(days=n) for n in back], f"the session before {day.isoformat()}"
        )

    def session_from(self, day: date) -> _DayShares | None:
        """The session of `day`, or the next one after a holiday."""
        ahead = range(_MAX_DAYS_BETWEEN_SESSIONS + 1)
        return self._first_session(
            [d for n in ahead if (d := day + timedelta(days=n)) <= today_ist()],
            f"the record date {day.isoformat()}",
        )

    def _first_session(self, days: list[date], what: str) -> _DayShares | None:
        for day in days:
            if day.weekday() >= 5:
                continue
            shares, error = self._get(day)
            if shares is not None:
                return shares
            if error != "HTTP 404":
                self.errors.append(f"{day.isoformat()}: price file: {error}")
                return None
        self.errors.append(f"no price file for {what}")
        return None


@dataclass(frozen=True, slots=True)
class _ResolvedRow:
    row: NseBcRow
    isin: str | None
    new_isin: str | None
    share: BhavcopyRow | None
    match_method: str
    # How the ISIN before the ex-date is known. None when it isn't, and `isin` may be the new one.
    old_isin_from: str | None


_SAME_ACTION = "source = 'nse_pr_bc' AND symbol = ? AND raw_purpose = ?"


def _isins_from_saved_announcement(
    conn: sqlite3.Connection, row: NseBcRow, isin: str
) -> tuple[str, str] | None:
    """The (old, new) ISINs of `row`, from the same action in the file of another day."""
    saved = [
        (r, json.loads(str(r["detail_json"])))
        for r in conn.execute(
            f"SELECT * FROM corporate_action_feed WHERE {_SAME_ACTION} AND ex_date = ? "
            "AND isin IS NOT NULL",
            (row.symbol, row.raw_purpose, row.ex_date.isoformat()),
        )
    ]
    from_price_file = [
        r
        for r, detail in saved
        if str(detail.get("isin_match_method")).startswith("bundle_bhavcopy")
        and not detail.get("ex_date_from_record_date")
    ]
    ex_iso = row.ex_date.isoformat()
    if row.trade_date < row.ex_date:
        # Only the new ISIN of a saved pair was in that day's price file. Its old one can be wrong.
        new = {str(r["new_isin"] or r["isin"]) for r in from_price_file if r["trade_date"] >= ex_iso}
        new.discard(isin)
        return (isin, new.pop()) if len(new) == 1 else None
    old = {
        str(r["isin"])
        for r, detail in saved
        if r["new_isin"] == isin and detail.get("old_isin_from")
    } or {
        str(r["isin"])
        for r in from_price_file
        if not r["new_isin"] and r["trade_date"] < ex_iso and r["isin"] != isin
    }
    return (old.pop(), isin) if len(old) == 1 else None


def _replace_worse_rows(conn: sqlite3.Connection, entry: _ResolvedRow) -> None:
    """Fix rows saved for this action before both of its ISINs were known.

    Both ISINs are in the table's unique key, so saving the action again would only add a row.
    """
    row = entry.row
    current = entry.new_isin or entry.isin
    same_action = (row.symbol, row.raw_purpose, row.ex_date.isoformat())
    worse = [
        int(r["id"])
        for r in conn.execute(
            f"""
            SELECT id FROM corporate_action_feed
            WHERE {_SAME_ACTION} AND ex_date = ?
              AND NOT (isin IS ? AND new_isin IS ?)
              AND (
                new_isin = ? OR (new_isin IS NULL AND (isin IS NULL OR isin IN (?, ?)))
                OR json_extract(detail_json, '$.isin_match_method') = 'instruments_dated'
              )
            ORDER BY close_price IS NULL, trade_date DESC, id
            """,
            (*same_action, entry.isin, entry.new_isin, current, entry.isin, current),
        )
    ]
    if not worse:
        return
    right = conn.execute(
        f"SELECT 1 FROM corporate_action_feed WHERE {_SAME_ACTION} AND ex_date = ? "
        "AND series = ? AND isin IS ? AND new_isin IS ?",
        (*same_action, row.series, entry.isin, entry.new_isin),
    ).fetchone()
    if right is None:
        conn.execute(
            "UPDATE corporate_action_feed SET series = ?, isin = ?, new_isin = ? WHERE id = ?",
            (row.series, entry.isin, entry.new_isin, worse.pop(0)),
        )
    conn.executemany("DELETE FROM corporate_action_feed WHERE id = ?", [(i,) for i in worse])


def ticker_is_another_companys(conn: sqlite3.Connection, symbol: str, isin: str) -> bool:
    """Whether NSE's latest price file has `symbol` for a company other than the one of `isin`."""
    listed = conn.execute(
        "SELECT isin FROM nse_bhavcopy_isins WHERE symbol = ?", (symbol.strip().upper(),)
    ).fetchall()
    # The first 7 characters name the company. A split changes only the ones after them.
    return bool(listed) and all(str(r["isin"])[:7] != isin[:7] for r in listed)


def _dated_instrument_isin_for_symbol(
    conn: sqlite3.Connection, symbol: str, on_date: date
) -> str | None:
    """Fallback dated ISIN lookup from `instruments` using `stored_instrument_on_date`."""
    from chavanni.core.tax.fund_class import indian_listed_answer, is_indian_isin

    rows = conn.execute(
        """
        SELECT id, isin, metadata FROM instruments
        WHERE upper(trim(coalesce(ticker, ''))) = ?
          AND kind IN ('equity', 'etf')
          AND isin IS NOT NULL AND trim(isin) != ''
        ORDER BY id ASC
        """,
        (symbol.upper(),),
    ).fetchall()
    resolved_isins: set[str] = set()
    for r in rows:
        if not is_indian_isin(r["isin"]):
            continue
        try:
            meta = json.loads(r["metadata"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        if indian_listed_answer(meta if isinstance(meta, dict) else {}) is False:
            continue
        dated_id = stored_instrument_on_date(conn, int(r["id"]), on_date)
        drow = conn.execute("SELECT isin FROM instruments WHERE id = ?", (dated_id,)).fetchone()
        if drow is not None and drow["isin"]:
            cleaned = clean_isin(str(drow["isin"]))
            if (
                valid_isin_format(cleaned)
                and is_indian_isin(cleaned)
                and not ticker_is_another_companys(conn, symbol, cleaned)
            ):
                resolved_isins.add(cleaned)
    if len(resolved_isins) == 1:
        return next(iter(resolved_isins))
    return None


def _resolve_and_store_bc_rows(
    conn: sqlite3.Connection,
    bc_rows: list[NseBcRow],
    *,
    trade_date: date,
    source_file: str,
    source_url: str,
    bhavcopy_rows: list[BhavcopyRow] | None = None,
    price_files: _PriceFiles | None = None,
) -> dict[str, int]:
    """Resolve `(symbol, series) -> ISIN` using bundle-date bhavcopy, collapse agreed series, and upsert."""
    shares = _DayShares(bhavcopy_rows or [])
    # By (ex-date, record date): the sessions that show the ISIN before and after the action.
    around: dict[tuple[date, date | None], tuple[_DayShares | None, _DayShares | None]] = {}

    # Step 1: Resolve each bc row BEFORE deduplicating repeated series.
    resolved_entries: list[_ResolvedRow] = []
    for row in bc_rows:
        found = shares.find(row.symbol, row.series)
        if found is None:
            held_isin = _dated_instrument_isin_for_symbol(conn, row.symbol, row.ex_date)
            method = "instruments_dated" if held_isin else "unresolved"
            resolved_entries.append(_ResolvedRow(row, held_isin, None, None, method, None))
            continue
        share, method = found
        if len(shares.isins(row.symbol)) > 1:
            method = "several_isins"
        old_isin, new_isin, old_isin_from = share.isin, None, None
        # The record date can be some days after the ISIN changed, so it says nothing about it. Two
        # ISINs in one day's file don't say which one the share changed to.
        if not row.ex_date_from_record_date and method != "several_isins":
            dates = (row.ex_date, row.record_date)
            if price_files is not None and trade_date >= row.ex_date and dates not in around:
                # When trades took two days to settle, until January 2023, the price changed on the
                # ex-date but the ISIN only on the record date, a day later.
                around[dates] = (
                    price_files.session_before(row.ex_date),
                    price_files.session_from(row.record_date)
                    if row.record_date is not None and row.record_date > trade_date
                    else shares,
                )
            earlier, later = around.get(dates, (None, None))
            before = earlier.isins(row.symbol) if earlier is not None else frozenset()
            after = later.isins(row.symbol) if later is not None else frozenset()
            if len(before) == len(after) == 1:
                [old_isin], [isin_after] = before, after
                old_isin_from = "price_files"
                new_isin = isin_after if isin_after != old_isin else None
            elif pair := _isins_from_saved_announcement(conn, row, share.isin):
                old_isin, new_isin = pair
                old_isin_from = "same_announcement"
        resolved_entries.append(
            _ResolvedRow(row, old_isin, new_isin, share, method, old_isin_from)
        )

    # Step 2: Collapse repeated series ONLY when resolved identities (isin, new_isin) agree.
    grouped: dict[tuple[str, str, str, str, str], list[_ResolvedRow]] = {}
    for entry in resolved_entries:
        gkey = (
            entry.row.symbol,
            entry.row.ex_date.isoformat(),
            " ".join(entry.row.raw_purpose.upper().split()),
            entry.isin or "",
            entry.new_isin or "",
        )
        grouped.setdefault(gkey, []).append(entry)

    now = datetime.now(UTC).isoformat()
    upserted = 0
    resolved_count = 0

    def _apply() -> None:
        nonlocal upserted, resolved_count
        if bhavcopy_rows:
            record_nse_bhavcopy_membership(conn, bhavcopy_rows, in_tx=True)
        for entries in grouped.values():
            entries.sort(key=lambda e: (_SERIES_PRIORITY.get(e.row.series, 99), e.row.series))
            primary = entries[0]
            primary_row, bhav_match = primary.row, primary.share
            deduped_series = [e.row.series for e in entries[1:]]
            if primary.isin is not None:
                resolved_count += 1
            detail: dict[str, Any] = {
                "isin_match_method": primary.match_method,
                "original_series": [e.row.series for e in entries],
            }
            if primary.old_isin_from is not None:
                detail["old_isin_from"] = primary.old_isin_from
                _replace_worse_rows(conn, primary)
            if deduped_series:
                detail["deduped_series"] = deduped_series
            only_record_date = all(e.row.ex_date_from_record_date for e in entries)
            same_action = (
                primary_row.symbol,
                primary_row.raw_purpose,
                primary_row.ex_date.isoformat(),
                primary_row.record_date.isoformat() if primary_row.record_date else None,
            )
            if only_record_date:
                # A file that gave the ex-date wins, whichever is read first.
                if conn.execute(
                    f"SELECT 1 FROM corporate_action_feed WHERE {_SAME_ACTION} "
                    "AND ? IN (ex_date, record_date) AND NOT coalesce("
                    "json_extract(detail_json, '$.ex_date_from_record_date'), 0)",
                    same_action[:3],
                ).fetchone():
                    continue
                detail["ex_date_from_record_date"] = True
            else:
                conn.execute(
                    f"DELETE FROM corporate_action_feed WHERE {_SAME_ACTION} "
                    "AND ex_date IN (?, ?) "
                    "AND json_extract(detail_json, '$.ex_date_from_record_date')",
                    same_action,
                )
            # Only store bhavcopy prices on the actual ex-date so pre-ex announcement days
            # (~1.0x price ratio) are never mistaken for ex-date price evidence.
            is_ex_day = trade_date == primary_row.ex_date and not only_record_date
            prev_close_str = (
                str(bhav_match.prev_close)
                if is_ex_day and bhav_match is not None and bhav_match.prev_close is not None
                else None
            )
            close_price_str = (
                str(bhav_match.close_price) if is_ex_day and bhav_match is not None else None
            )
            conn.execute(
                """
                INSERT INTO corporate_action_feed (
                    source, exchange, trade_date, ex_date, record_date,
                    symbol, series, scrip_code, isin, new_isin,
                    raw_purpose, event_category, prev_close, close_price,
                    source_file, source_url, fetched_at, detail_json
                ) VALUES (
                    'nse_pr_bc', 'NSE', ?, ?, ?,
                    ?, ?, NULL, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT(
                    source, exchange, ex_date, symbol, series,
                    COALESCE(scrip_code, ''), COALESCE(isin, ''), COALESCE(new_isin, ''), raw_purpose
                ) DO UPDATE SET
                    trade_date = CASE
                        WHEN corporate_action_feed.trade_date = corporate_action_feed.ex_date
                        THEN corporate_action_feed.trade_date
                        WHEN excluded.trade_date >= corporate_action_feed.trade_date
                        THEN excluded.trade_date ELSE corporate_action_feed.trade_date
                    END,
                    record_date = COALESCE(excluded.record_date, corporate_action_feed.record_date),
                    event_category = excluded.event_category,
                    prev_close = COALESCE(excluded.prev_close, corporate_action_feed.prev_close),
                    close_price = COALESCE(excluded.close_price, corporate_action_feed.close_price),
                    source_file = CASE
                        WHEN (excluded.record_date IS NOT NULL AND excluded.record_date IS NOT corporate_action_feed.record_date)
                          OR (excluded.prev_close IS NOT NULL AND excluded.prev_close IS NOT corporate_action_feed.prev_close)
                          OR (excluded.close_price IS NOT NULL AND excluded.close_price IS NOT corporate_action_feed.close_price)
                        THEN excluded.source_file
                        ELSE corporate_action_feed.source_file
                    END,
                    source_url = CASE
                        WHEN (excluded.record_date IS NOT NULL AND excluded.record_date IS NOT corporate_action_feed.record_date)
                          OR (excluded.prev_close IS NOT NULL AND excluded.prev_close IS NOT corporate_action_feed.prev_close)
                          OR (excluded.close_price IS NOT NULL AND excluded.close_price IS NOT corporate_action_feed.close_price)
                        THEN excluded.source_url
                        ELSE corporate_action_feed.source_url
                    END,
                    fetched_at = excluded.fetched_at,
                    detail_json = excluded.detail_json
                """,
                (
                    trade_date.isoformat(),
                    primary_row.ex_date.isoformat(),
                    primary_row.record_date.isoformat() if primary_row.record_date else None,
                    primary_row.symbol,
                    primary_row.series,
                    primary.isin,
                    primary.new_isin,
                    primary_row.raw_purpose,
                    primary_row.event_category,
                    prev_close_str,
                    close_price_str,
                    source_file,
                    source_url,
                    now,
                    json.dumps(detail, sort_keys=True),
                ),
            )
            upserted += 1

    with write_tx(conn):
        _apply()
    return {"rows_upserted": upserted, "rows_resolved": resolved_count}


def load_feed_date_set(conn: sqlite3.Connection, key: str) -> set[str]:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    if not row or not row["value"]:
        return set()
    try:
        parsed = json.loads(str(row["value"]))
    except ValueError:
        return set()
    return {str(d) for d in parsed if isinstance(d, str)} if isinstance(parsed, list) else set()


def save_feed_date_set(
    conn: sqlite3.Connection,
    key: str,
    add_days: set[str],
    *,
    prune_before: str | None = None,
) -> None:
    if not add_days and prune_before is None:
        return
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        current = load_feed_date_set(conn, key)
        current.update(add_days)
        if prune_before is not None:
            current = {d for d in current if d >= prune_before}
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, json.dumps(sorted(current)), now),
        )


def _fetch_and_ingest_pr_day(
    conn: sqlite3.Connection,
    client: httpx.Client,
    price_files: _PriceFiles,
    day: date,
    *,
    record_404_as_holiday: bool,
    no_data: set[str],
    added_no_data: set[str],
    added_covered: set[str],
    errors: list[str],
) -> tuple[int | None, bool]:
    """Fetch and ingest one PR weekday; return `(rows_upserted_or_None, reached_ingest)`."""
    key = day.isoformat()
    try:
        resp = _fetch_pr_zip_day(client, day)
    except httpx.HTTPError as exc:
        errors.append(f"{key}: {type(exc).__name__}")
        return None, False
    if resp.status_code == 404:
        if record_404_as_holiday:
            added_no_data.add(key)
            no_data.add(key)
        return None, False
    if resp.status_code != 200:
        errors.append(f"{key}: HTTP {resp.status_code}")
        return None, False
    price_files.errors.clear()
    try:
        shares = price_files.on(day)
        day_res = ingest_nse_pr_zip_bytes(
            conn,
            trade_date=day,
            pr_zip_bytes=resp.content,
            bhavcopy_rows=shares.rows if shares is not None else None,
            price_files=price_files,
        )
    except ValueError as exc:
        errors.append(f"{key}: {exc}")
        return None, True
    if price_files.errors:
        # The actions are saved, but an ISIN change can be missing. Read the day again next time.
        errors.extend(price_files.errors)
    else:
        added_covered.add(key)
    return int(day_res["rows_upserted"]), True


def ingest_nse_pr_zip_bytes(
    conn: sqlite3.Connection,
    *,
    trade_date: date,
    pr_zip_bytes: bytes,
    bhavcopy_rows: list[BhavcopyRow] | None = None,
    source_url: str | None = None,
    price_files: _PriceFiles | None = None,
) -> dict[str, Any]:
    """Parse an NSE PR zip in memory and store resolved structural rows in `corporate_action_feed`."""
    bc_filename, csv_text = extract_bc_csv_from_pr_zip(pr_zip_bytes)
    bc_rows = parse_nse_bc_csv(csv_text, trade_date=trade_date)
    url = source_url or NSE_PR_ZIP_URL.format(dmy=trade_date.strftime("%d%m%y"))
    source_file = f"PR{trade_date.strftime('%d%m%y')}.zip/{bc_filename}"
    stats = _resolve_and_store_bc_rows(
        conn,
        bc_rows,
        trade_date=trade_date,
        source_file=source_file,
        source_url=url,
        bhavcopy_rows=bhavcopy_rows,
        price_files=price_files,
    )
    return {
        "trade_date": trade_date.isoformat(),
        "source_file": source_file,
        "parsed_rows": len(bc_rows),
        **stats,
    }


def sync_nse_corporate_actions(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    as_of: date | None = None,
    max_lookback_days: int = 7,
    gap_fill_days: int = DEFAULT_CA_GAP_FILL_DAYS,
) -> dict[str, Any]:
    """Download the latest NSE PR zip + bundle-date bhavcopy, store rows, and fill recent gaps.

    Never marks an unpublished current-day 404 as a holiday; raises loudly on HTTP 403/5xx,
    missing `bc*.csv`, or altered headers.
    """
    target_date = as_of or today_ist()
    own_client = http is None
    client = http or httpx.Client(timeout=30.0, follow_redirects=True, headers=BROWSER_HEADERS)

    latest_date: date | None = None
    latest_zip: bytes | None = None
    latest_url: str = ""

    try:
        for delta in range(max_lookback_days + 1):
            d = target_date - timedelta(days=delta)
            if d.weekday() >= 5:
                continue
            resp = _fetch_pr_zip_day(client, d)
            if resp.status_code == 404:
                continue
            if resp.status_code != 200:
                raise RuntimeError(
                    f"NSE PR corporate-action download failed for {d.isoformat()} "
                    f"(HTTP {resp.status_code})."
                )
            if len(resp.content) <= 100:
                raise ValueError(
                    f"NSE PR zip for {d.isoformat()} is unexpectedly empty ({len(resp.content)} bytes)."
                )
            latest_date = d
            latest_zip = resp.content
            latest_url = NSE_PR_ZIP_URL.format(dmy=d.strftime("%d%m%y"))
            break

        if latest_date is None or latest_zip is None:
            raise RuntimeError(
                f"Could not download NSE PR corporate-action archive within {max_lookback_days} "
                f"days of {target_date.isoformat()}."
            )

        # Oldest first, so the price file of the session before an ex-date is usually already read.
        no_data = load_feed_date_set(conn, NO_DATA_DAYS_KEY)
        covered = load_feed_date_set(conn, COVERED_DAYS_KEY)
        added_no_data: set[str] = set()
        added_covered: set[str] = set()
        price_files = _PriceFiles(client)
        gaps_filled: list[str] = []
        gap_errors: list[str] = []
        total_rows_upserted = 0

        window_start = latest_date - timedelta(days=gap_fill_days)
        d = window_start
        while d < latest_date:
            day = d
            d += timedelta(days=1)
            key = day.isoformat()
            if day.weekday() >= 5 or key in no_data or key in covered:
                continue
            # Strictly before latest_date: safe to record a 404 as a market holiday.
            upserted, _ = _fetch_and_ingest_pr_day(
                conn,
                client,
                price_files,
                day,
                record_404_as_holiday=True,
                no_data=no_data,
                added_no_data=added_no_data,
                added_covered=added_covered,
                errors=gap_errors,
            )
            if upserted is not None:
                total_rows_upserted += upserted
                gaps_filled.append(key)

        price_files.errors.clear()
        latest_shares = price_files.on(latest_date)
        latest_res = ingest_nse_pr_zip_bytes(
            conn,
            trade_date=latest_date,
            pr_zip_bytes=latest_zip,
            bhavcopy_rows=latest_shares.rows if latest_shares is not None else None,
            source_url=latest_url,
            price_files=price_files,
        )
        if not price_files.errors:
            added_covered.add(latest_date.isoformat())
        total_rows_upserted += int(latest_res["rows_upserted"])

        prune_before = (latest_date - timedelta(days=max(gap_fill_days, 366))).isoformat()
        save_feed_date_set(conn, NO_DATA_DAYS_KEY, added_no_data, prune_before=prune_before)
        save_feed_date_set(conn, COVERED_DAYS_KEY, added_covered, prune_before=prune_before)

        return {
            "data_date": latest_date.isoformat(),
            "trade_date": latest_date.isoformat(),
            "source_file": latest_res["source_file"],
            "parsed_rows": latest_res["parsed_rows"],
            "rows_upserted": total_rows_upserted,
            "rows_resolved": latest_res["rows_resolved"],
            "bhavcopy_matched": latest_shares is not None and bool(latest_shares.rows),
            "bhavcopy_warning": "; ".join(price_files.errors) or None,
            "gaps_filled": gaps_filled,
            "gap_errors": gap_errors,
        }
    finally:
        if own_client:
            client.close()


def backfill_nse_corporate_actions(
    conn: sqlite3.Connection,
    start_date: date,
    end_date: date,
    http: httpx.Client | None = None,
    *,
    delay_seconds: float = 0.0,
    max_span_days: int | None = MAX_BACKFILL_SPAN_DAYS,
) -> dict[str, Any]:
    """Owner-started historical backfill of NSE PR `bc*.csv` archives (oldest-first).

    Does NOT set a daily coverage `data_date` so historical backfills never overwrite current
    daily sync coverage.
    """
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date.")
    today = today_ist()
    if end_date > today:
        end_date = today
    if max_span_days is not None and (end_date - start_date).days > max_span_days:
        raise ValueError(
            f"Backfill span exceeds {max_span_days} days; split into smaller date ranges."
        )

    no_data = load_feed_date_set(conn, NO_DATA_DAYS_KEY)
    covered = load_feed_date_set(conn, COVERED_DAYS_KEY)
    added_no_data: set[str] = set()
    added_covered: set[str] = set()

    days_fetched = 0
    days_skipped = 0
    rows_upserted = 0
    errors: list[str] = []

    own_client = http is None
    client = http or httpx.Client(timeout=30.0, follow_redirects=True, headers=BROWSER_HEADERS)
    price_files = _PriceFiles(client)
    try:
        d = start_date
        while d <= end_date:
            day = d
            d += timedelta(days=1)
            key = day.isoformat()
            if day.weekday() >= 5 or key in no_data or key in covered:
                days_skipped += 1
                continue
            upserted, reached_ingest = _fetch_and_ingest_pr_day(
                conn,
                client,
                price_files,
                day,
                record_404_as_holiday=(day < today),
                no_data=no_data,
                added_no_data=added_no_data,
                added_covered=added_covered,
                errors=errors,
            )
            if upserted is not None:
                days_fetched += 1
                rows_upserted += upserted
            if reached_ingest and delay_seconds > 0:
                time.sleep(delay_seconds)
    finally:
        if own_client:
            client.close()

    save_feed_date_set(conn, NO_DATA_DAYS_KEY, added_no_data)
    save_feed_date_set(conn, COVERED_DAYS_KEY, added_covered)

    return {
        "backfill": True,
        "from_date": start_date.isoformat(),
        "to_date": end_date.isoformat(),
        "days_fetched": days_fetched,
        "days_skipped": days_skipped,
        "rows_upserted": rows_upserted,
        "errors": errors,
    }
