"""E*TRADE Stock Plan XLSX parser (BenefitHistory, G&L_Expanded, Cash Transactions)."""

from __future__ import annotations

import io
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from xml.etree import ElementTree as ET

from chavanni.core.ingest.accounts import account_key
from chavanni.core.ingest.file_guidance import (
    XLSX_MAX_UNPACKED_BYTES,
    etrade_by_benefit_type_error,
    xlsx_sheet_info,
    xlsx_unpacked_size,
)
from chavanni.core.ingest.limited_child import XLSX_REFUSAL, run_limited_job
from chavanni.core.ingest.models import (
    MAX_FIELD_CHARS,
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedStatement,
    compute_dedup_key,
)
from chavanni.core.ingest.parsers.interface import Detection, Parser
from chavanni.core.ingest.xlsx_workbook import open_xlsx_checked
from chavanni.core.ledger.mutations import number_range_problem

PARSER_VERSION = "etrade-v1"
SOURCE_KIND_BENEFIT_HISTORY = "etrade_benefit_history"
SOURCE_KIND_GL = "etrade_gl"
SOURCE_KIND_CASH = "etrade_cash_transactions"
ETRADE_SOURCE_KINDS = frozenset(
    {
        SOURCE_KIND_BENEFIT_HISTORY,
        SOURCE_KIND_GL,
        SOURCE_KIND_CASH,
    }
)

ETRADE_ACCOUNT_KIND = "broker"
ETRADE_INSTITUTION = "E*TRADE"
ETRADE_EXTERNAL_ID = "STOCK-PLAN"
ETRADE_ACCOUNT_KEY = account_key(ETRADE_ACCOUNT_KIND, ETRADE_INSTITUTION, ETRADE_EXTERNAL_ID)

_DIVIDEND_REC_PAY_RE = re.compile(
    r"^(?P<company>.+?)\s+REC\s+\d{1,2}/\d{1,2}/\d{2,4}\s+PAY\s+\d{1,2}/\d{1,2}/\d{2,4}\b",
    re.I,
)
_WITHHOLDING_RE = re.compile(
    r"^(?P<company>.+?)\s+(?:NON\s+RESIDENT\s+WITHHOLDING|NRA\s+WITHHOLDING|FOREIGN\s+TAX\s+WITHHOLDING)\b",
    re.I,
)
_DRIP_RE = re.compile(r"^(?P<company>.+?)\s+DIVIDEND\s+REINVESTMENT\b", re.I)
_CASH_MOVEMENT_RE = re.compile(
    r"\b(?:WIRE\s+OUT|WIRE\s+TRANSFER|ACH\b|CASH\s+TRANSFER|MONEY\s+MARKET|SWEEP|CHECK\s+DISBURSEMENT|JOURNAL)\b",
    re.I,
)
_COVER_TOKENS = (
    "sell to cover",
    "sell-to-cover",
    "tax withholding",
    "cover tax",
    "same day sale for tax",
)
_OPTION_PLAN_TOKENS = ("so", "nq", "iso", "nsq", "option", "options", "esop", "stock option")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _norm_hdr(val: object) -> str:
    return " ".join(str(val or "").strip().casefold().split())


def _clean_text(val: object, *, max_chars: int = MAX_FIELD_CHARS) -> str:
    text = " ".join(str(val or "").strip().split())
    if len(text) > max_chars:
        raise IngestionError(
            f"A cell in this E*TRADE workbook exceeds {max_chars} characters and was refused."
        )
    return text


def _dec_str(val: Decimal) -> str:
    q = val.normalize()
    s = format(q, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _normalize_company_key(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", name.strip().upper()).strip()


def _parse_decimal(val: object) -> Decimal | None:
    """Read a cell's number. One out of range refuses the file, before any sum or detail uses it."""
    dec = _read_decimal(val)
    problem = number_range_problem(dec) if dec is not None else None
    if problem is not None:
        raise IngestionError(
            f"A number in this E*TRADE file {problem}. Correct it and try again. Nothing was saved."
        )
    return dec


def _read_decimal(val: object) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, (int, float)):
        try:
            dec = Decimal(str(val))
        except InvalidOperation:
            return None
        return dec if dec.is_finite() else None
    text = str(val).strip()
    if not text or text in ("--", "-", "N/A", "n/a", "None"):
        return None
    neg = False
    if text.startswith("(") and text.endswith(")"):
        neg = True
        text = text[1:-1].strip()
    text = text.replace("US$", "").replace("$", "").replace(",", "").strip()
    if text.endswith("%"):
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    # Unlike `-dec`, this never rounds, so a tiny number still reaches the range check.
    return dec.copy_negate() if neg else dec


def _is_percent_cell(val: object) -> bool:
    return isinstance(val, str) and val.strip().endswith("%")


def _parse_percent(val: object) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return None
        if text.endswith("%"):
            return _parse_decimal(text[:-1])
        return _parse_decimal(text)
    return _parse_decimal(val)


def _excel_serial_to_date(serial: int | float | Decimal, *, epoch_1904: bool = False) -> date:
    days = int(Decimal(str(serial)))
    if epoch_1904:
        parsed = date(1904, 1, 1) + timedelta(days=days)
    elif days >= 61:
        parsed = date(1899, 12, 30) + timedelta(days=days)
    elif 1 <= days <= 59:
        parsed = date(1899, 12, 31) + timedelta(days=days)
    else:
        raise ValueError(f"Invalid Excel date serial: {serial}")
    if parsed < date(1900, 1, 1):
        raise ValueError(f"Date before 1900: {parsed}")
    return parsed


def _parse_etrade_date(val: object, *, epoch_1904: bool = False) -> date | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, datetime):
        parsed = val.date()
    elif isinstance(val, date):
        parsed = val
    elif isinstance(val, (int, float, Decimal)):
        num = Decimal(str(val))
        if not num.is_finite() or num <= 0:
            return None
        try:
            parsed = _excel_serial_to_date(num, epoch_1904=epoch_1904)
        except ValueError:
            return None
    else:
        text = str(val).strip()
        if not text or text in ("--", "-", "N/A", "n/a"):
            return None
        parsed = None
        for fmt in (
            "%m/%d/%Y",
            "%m/%d/%y",
            "%d-%b-%Y",
            "%Y-%m-%d",
            "%b %d, %Y",
            "%m-%d-%Y",
            "%d/%m/%Y",
        ):
            try:
                parsed = datetime.strptime(text, fmt).date()
                break
            except ValueError:
                continue
        if parsed is None:
            # Handle numeric strings representing Excel serials only if >= 20000 (~1954+)
            dec = _parse_decimal(text)
            if dec is not None and dec >= Decimal("20000"):
                try:
                    parsed = _excel_serial_to_date(dec, epoch_1904=epoch_1904)
                except ValueError:
                    return None
            else:
                return None
    if parsed < date(1900, 1, 1):
        return None
    return parsed


_PEEK_MAX_SHEET_BYTES = 512 * 1024
_PEEK_MAX_SHARED_BYTES = 512 * 1024
_PEEK_MAX_ROW_EVENTS = 50
_PEEK_MAX_CELLS_PER_ROW = 80


def _peek_sheet_rows(raw_bytes: bytes, sheet_path: str, limit: int = 5) -> list[list[str]]:
    """Strictly bounded XML row peek for detection without loading openpyxl in the parent process.

    Bounds BOTH raw XML bytes read (512 KiB) and total `<row>` elements scanned (50), so a
    malicious or styled-empty 2M-row sheet finishes in milliseconds with negligible RSS.
    """
    if not sheet_path:
        return []
    rows: list[list[tuple[str, object] | str]] = []
    needed_shared: set[int] = set()
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        names = set(zf.namelist())
        if sheet_path not in names:
            return []
        parser = ET.XMLPullParser(events=("end",))
        row_events_seen = 0
        bytes_read = 0
        done = False
        with zf.open(sheet_path) as fh:
            while not done and bytes_read < _PEEK_MAX_SHEET_BYTES:
                chunk = fh.read(min(65_536, _PEEK_MAX_SHEET_BYTES - bytes_read))
                if not chunk:
                    break
                bytes_read += len(chunk)
                try:
                    parser.feed(chunk)
                    events_batch = list(parser.read_events())
                except ET.ParseError:
                    return []
                for _, elem in events_batch:
                    if _local(elem.tag) != "row":
                        continue
                    row_events_seen += 1
                    cells: list[tuple[int, tuple[str, object] | str]] = []
                    col_cursor = 0
                    for c in elem:
                        if _local(c.tag) != "c":
                            continue
                        if len(cells) >= _PEEK_MAX_CELLS_PER_ROW:
                            break
                        ref = c.attrib.get("r", "")
                        letters = "".join(ch for ch in ref if ch.isalpha()).upper()
                        col = 0
                        for ch in letters:
                            col = col * 26 + (ord(ch) - 64)
                        if col <= 0:
                            col_cursor += 1
                            col = col_cursor
                        else:
                            col_cursor = col
                        cell_type = c.attrib.get("t", "")
                        value: tuple[str, object] | str = ""
                        if cell_type == "inlineStr":
                            value = "".join(
                                t.text or "" for t in c.iter() if _local(t.tag) == "t"
                            )
                        else:
                            v = next((ch for ch in c if _local(ch.tag) == "v"), None)
                            raw_v = v.text if v is not None and v.text is not None else ""
                            if cell_type == "s":
                                try:
                                    idx = int(raw_v)
                                except ValueError:
                                    idx = -1
                                if idx >= 0:
                                    needed_shared.add(idx)
                                value = ("shared", idx)
                            else:
                                value = raw_v
                        cells.append((col, value))
                    cells.sort(key=lambda item: item[0])
                    row_vals = [val for _, val in cells if val != ""]
                    elem.clear()
                    if row_vals:
                        rows.append(row_vals)
                        if len(rows) >= limit:
                            done = True
                            break
                    if row_events_seen >= _PEEK_MAX_ROW_EVENTS:
                        done = True
                        break
        shared: dict[int, str] = {}
        if needed_shared and "xl/sharedStrings.xml" in names:
            max_needed = max(needed_shared)
            ss_parser = ET.XMLPullParser(events=("end",))
            ss_bytes = 0
            index = 0
            ss_done = False
            with zf.open("xl/sharedStrings.xml") as fh:
                while not ss_done and ss_bytes < _PEEK_MAX_SHARED_BYTES:
                    chunk = fh.read(min(65_536, _PEEK_MAX_SHARED_BYTES - ss_bytes))
                    if not chunk:
                        break
                    ss_bytes += len(chunk)
                    try:
                        ss_parser.feed(chunk)
                        ss_events = list(ss_parser.read_events())
                    except ET.ParseError:
                        break
                    for _, elem in ss_events:
                        if _local(elem.tag) != "si":
                            continue
                        if index in needed_shared:
                            shared[index] = "".join(
                                t.text or "" for t in elem.iter() if _local(t.tag) == "t"
                            )
                        index += 1
                        elem.clear()
                        if index > max_needed:
                            ss_done = True
                            break
    out: list[list[str]] = []
    for row in rows:
        out.append(
            [
                shared.get(int(v[1]), "") if isinstance(v, tuple) and v[0] == "shared" else str(v)
                for v in row
            ]
        )
    return out


def _classify_headers_by_benefit_type(sheet_names_low: set[str], rows: list[list[str]]) -> bool:
    has_etrade_sheet = bool(
        {"restricted stock", "espp", "options", "other holdings"} & sheet_names_low
    )
    if not has_etrade_sheet:
        return False
    for row in rows[:5]:
        norm = {_norm_hdr(c) for c in row if str(c).strip()}
        if "event type" in norm:
            return False
        if (
            "sellable est. market value" in norm
            or "expected gain/loss" in norm
            or "shares traded for taxes" in norm
        ):
            return True
    return False


def _classify_benefit_history_rows(rows: list[list[str]]) -> bool:
    for row in rows[:3]:
        norm = {_norm_hdr(c) for c in row if str(c).strip()}
        if {"record type", "symbol", "event type"} <= norm:
            return True
    return False


def _classify_gl_rows(rows: list[list[str]]) -> bool:
    for row in rows[:3]:
        norm = {_norm_hdr(c) for c in row if str(c).strip()}
        if {"record type", "symbol", "date sold", "total proceeds"} <= norm and bool(
            {"plan type", "vest date fmv", "proceeds per share", "order number"} & norm
        ):
            return True
    return False


def _classify_cash_rows(rows: list[list[str]]) -> bool:
    for row in rows[:3]:
        nonempty = [_norm_hdr(c) for c in row if str(c).strip()]
        if nonempty == ["date", "description", "value $"]:
            return True
    return False


def detect_etrade(
    data: bytes, filename: str, source_kind: str | None = None
) -> Detection | None:
    if source_kind is not None:
        kind = source_kind.strip().lower()
        if kind in ETRADE_SOURCE_KINDS:
            return Detection("etrade", f"source_kind is '{kind}'", 1.0)
        return None
    if not data.startswith(b"PK\x03\x04"):
        return None
    if xlsx_unpacked_size(data) > XLSX_MAX_UNPACKED_BYTES:
        return None
    try:
        sheets = xlsx_sheet_info(data)
    except Exception:  # noqa: BLE001 - damaged zip falls back to Zerodha/refusal cleanly
        return None
    if not sheets:
        return None
    sheet_by_low = {str(s.get("name") or "").strip().casefold(): s for s in sheets}
    sheet_names_low = set(sheet_by_low)

    # 1. G&L_Expanded
    gl_sheet = sheet_by_low.get("g&l_expanded")
    if gl_sheet is not None and gl_sheet.get("path"):
        try:
            rows = _peek_sheet_rows(data, str(gl_sheet["path"]), limit=5)
        except Exception:  # noqa: BLE001
            return None
        if _classify_gl_rows(rows):
            return Detection("etrade", "E*TRADE Gains & Losses Expanded workbook", 0.92)

    # 2. BenefitHistory or ByBenefitType
    if {"restricted stock", "espp", "options"} & sheet_names_low:
        for candidate_name in ("restricted stock", "espp", "options"):
            sheet = sheet_by_low.get(candidate_name)
            if not sheet or not sheet.get("path"):
                continue
            try:
                rows = _peek_sheet_rows(data, str(sheet["path"]), limit=5)
            except Exception:  # noqa: BLE001
                return None
            if _classify_benefit_history_rows(rows):
                return Detection("etrade", "E*TRADE BenefitHistory workbook", 0.92)
            if _classify_headers_by_benefit_type(sheet_names_low, rows):
                return Detection("etrade", "E*TRADE ByBenefitType summary workbook", 0.92)

    # 3. Single-sheet / renamed G&L_Expanded or Cash Transactions
    for sheet in sheets[:3]:
        path = str(sheet.get("path") or "")
        if not path:
            continue
        try:
            rows = _peek_sheet_rows(data, path, limit=5)
        except Exception:  # noqa: BLE001
            return None
        if _classify_gl_rows(rows):
            return Detection("etrade", "E*TRADE Gains & Losses Expanded workbook", 0.92)
        if _classify_cash_rows(rows):
            return Detection("etrade", "E*TRADE Cash Transactions workbook", 0.92)

    return None


def _number_repeated_events(events: list[ParsedEvent]) -> list[ParsedEvent]:
    seen: dict[tuple[str, str], int] = defaultdict(int)
    out: list[ParsedEvent] = []
    for ev in events:
        key = (ev.account_key, ev.dedup_key)
        occ = seen[key]
        seen[key] = occ + 1
        out.append(replace(ev, occurrence_index=occ) if occ else ev)
    return out


def _make_equity_instrument(symbol: str) -> ParsedInstrument:
    sym = symbol.strip().upper()
    return ParsedInstrument(
        instrument_key=f"EQUITY:{sym}",
        kind="equity",
        isin=None,
        amfi_code=None,
        ticker=sym,
        exchange=None,
        name=sym,
        currency="USD",
        metadata={"indian_listed": False},
    )


def _make_account(
    *,
    coverage_start: date | None = None,
    coverage_end: date | None = None,
) -> ParsedAccount:
    return ParsedAccount(
        account_key=ETRADE_ACCOUNT_KEY,
        kind=ETRADE_ACCOUNT_KIND,
        institution=ETRADE_INSTITUTION,
        external_id=ETRADE_EXTERNAL_ID,
        detected_pan=None,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
    )


def _iter_sheet_rows(ws: Any, *, max_col: int | None = None) -> list[list[Any]]:
    from chavanni.core.ingest.child_jobs import _refuse_oversized_cells

    if hasattr(ws, "reset_dimensions"):
        ws.reset_dimensions()
    rows: list[list[Any]] = []
    for raw_row in ws.iter_rows(values_only=True, max_col=max_col or None):
        row = list(raw_row)
        if any(cell is not None and str(cell).strip() != "" for cell in row):
            rows.append(row)
    _refuse_oversized_cells(rows)
    return rows


def _cell(row: list[Any], idx: int | None) -> Any:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    return row[idx]


# Shares of a grant or purchase still in the plan. "Deferred / Pending Release" isn't one: those
# shares aren't released, so they are not in the ledger either.
_HELD_COLUMNS = ("sellable qty.", "blocked qty.", "pending sale qty.")


def _held_shares(row: list[Any], cols: dict[str, int], *, espp: bool) -> Decimal | None:
    """None when the row doesn't say, which is not the same as holding none.

    A Restricted Stock grant can have blocked shares and none sellable, so there the two don't
    overlap. ESPP rows repeat blocked shares as sellable. Where an overlap isn't known, the larger
    figure is taken: counting shares twice would hide that some are gone.
    """
    sellable, blocked, pending = (
        _parse_decimal(_cell(row, cols.get(name))) for name in _HELD_COLUMNS
    )
    if sellable is None:
        return None
    zero = Decimal("0")
    if espp:
        return max(sellable, blocked or zero, pending or zero)
    return max(sellable, pending or zero) + (blocked or zero)


def _map_restricted_stock_columns(header: list[Any]) -> dict[str, int]:
    """Map Restricted Stock columns by block position so duplicate headers never collide."""
    cols: dict[str, int] = {}
    section = "grant"
    for idx, raw in enumerate(header):
        h = _norm_hdr(raw)
        if not h:
            continue
        if h == "event type":
            section = "event"
            cols["event_type"] = idx
            continue
        if h == "vest period":
            section = "vest_schedule"
            cols["vest_period"] = idx
            continue
        if h == "tax description":
            section = "tax_withholding"
            cols["tax_description"] = idx
            continue

        if section == "grant":
            if h == "record type" and "record_type" not in cols:
                cols["record_type"] = idx
            elif h == "symbol" and "symbol" not in cols:
                cols["symbol"] = idx
            elif h == "grant date" and "grant_date" not in cols:
                cols["grant_date"] = idx
            elif h == "grant number" and "grant_number" not in cols:
                cols["grant_number"] = idx
            elif h == "grant type" and "grant_type" not in cols:
                cols["grant_type"] = idx
            elif h in ("granted qty.", "granted qty") and "granted_qty" not in cols:
                cols["granted_qty"] = idx
            elif h in ("withheld qty.", "withheld qty") and "withheld_qty" not in cols:
                cols["withheld_qty"] = idx
            elif h in _HELD_COLUMNS and h not in cols:
                cols[h] = idx
            elif h == "tax collection shares" and "tax_collection_shares" not in cols:
                cols["tax_collection_shares"] = idx
            elif h == "net shares" and "net_shares" not in cols:
                cols["net_shares"] = idx
            elif h == "date" and "event_date" not in cols:
                # Event Date immediately precedes Event Type in BenefitHistory.xlsx.
                cols["event_date"] = idx
        elif section == "event":
            if h == "date" and "event_date" not in cols:
                cols["event_date"] = idx
            elif h in ("qty. or amount", "qty or amount", "quantity", "qty") and "event_qty" not in cols:
                cols["event_qty"] = idx
        elif section == "vest_schedule":
            if h == "vest date" and "vest_date" not in cols:
                cols["vest_date"] = idx
            elif h in ("vested qty.", "vested qty") and "vs_vested_qty" not in cols:
                cols["vs_vested_qty"] = idx
            elif h in ("released qty", "released qty.") and "vs_released_qty" not in cols:
                cols["vs_released_qty"] = idx
            elif h == "released amount" and "vs_released_amount" not in cols:
                cols["vs_released_amount"] = idx
            elif h == "total taxes paid" and "vs_total_taxes_paid" not in cols:
                cols["vs_total_taxes_paid"] = idx
        elif section == "tax_withholding":
            if h == "taxable gain" and "tw_taxable_gain" not in cols:
                cols["tw_taxable_gain"] = idx
            elif h == "effective tax rate" and "tw_effective_tax_rate" not in cols:
                cols["tw_effective_tax_rate"] = idx
            elif h == "withholding amount" and "tw_withholding_amount" not in cols:
                cols["tw_withholding_amount"] = idx
    return cols


@dataclass(slots=True)
class _GrantBlock:
    symbol: str
    grant_number: str
    release_events: list[tuple[date, Decimal]]
    sale_events: list[tuple[date, Decimal]]
    vest_schedules: list[tuple[str, date, Decimal, Decimal | None, Decimal | None]]
    tax_withholdings: list[tuple[str, str, Decimal | None, Decimal | None, Decimal | None]]
    held: Decimal | None = None


def _parse_benefit_history(
    wb: Any,
    used_columns: dict[str, int],
    *,
    epoch_1904: bool,
) -> ParsedStatement:
    sheet_by_low = {name.strip().casefold(): name for name in wb.sheetnames}
    events: list[ParsedEvent] = []
    instruments: dict[str, ParsedInstrument] = {}
    warnings: list[str] = []
    info_notes: list[str] = []
    reported_sales: list[dict[str, Any]] = []
    plan_balances: list[dict[str, Any]] = []
    gross_with_tax_by_symbol: dict[str, int] = defaultdict(int)
    missing_fmv_by_symbol: dict[str, int] = defaultdict(int)
    conflicting_gain_by_symbol: dict[str, int] = defaultdict(int)
    ambiguous_release_by_symbol: dict[str, int] = defaultdict(int)
    unmatched_release_by_symbol: dict[str, int] = defaultdict(int)
    skipped_bad_rows = 0

    # 1. Restricted Stock sheet
    rs_name = sheet_by_low.get("restricted stock")
    if rs_name:
        rows = _iter_sheet_rows(wb[rs_name], max_col=used_columns.get(rs_name) or None)
        if rows:
            header = rows[0]
            cols = _map_restricted_stock_columns(header)
            if "record_type" not in cols or "symbol" not in cols:
                raise IngestionError(
                    "Restricted Stock sheet is missing required Record Type / Symbol columns."
                )
            blocks: dict[tuple[str, str], _GrantBlock] = {}
            block_order: list[tuple[str, str]] = []
            current_key: tuple[str, str] | None = None

            for row in rows[1:]:
                rec = _clean_text(_cell(row, cols.get("record_type"))).casefold()
                if not rec or rec == "summary":
                    continue
                sym = _clean_text(_cell(row, cols.get("symbol"))).upper()
                grant_no = _clean_text(_cell(row, cols.get("grant_number")))
                if sym and grant_no:
                    key = (sym, grant_no)
                    if key not in blocks:
                        blocks[key] = _GrantBlock(sym, grant_no, [], [], [], [])
                        block_order.append(key)
                    current_key = key
                elif current_key is None:
                    continue
                blk = blocks[current_key]

                if rec == "grant":
                    blk.held = _held_shares(row, cols, espp=False)
                elif rec == "event":
                    ev_type = _clean_text(_cell(row, cols.get("event_type"))).casefold()
                    raw_ev_date = _cell(row, cols.get("event_date"))
                    raw_ev_qty = _cell(row, cols.get("event_qty"))
                    ev_date = _parse_etrade_date(raw_ev_date, epoch_1904=epoch_1904)
                    ev_qty = _parse_decimal(raw_ev_qty)
                    if ev_type in ("shares released", "shares sold", "sell", "sale"):
                        if ev_date is None or ev_qty is None:
                            skipped_bad_rows += 1
                            continue
                        if ev_type == "shares released" and ev_qty > 0:
                            blk.release_events.append((ev_date, ev_qty))
                        elif ev_type in ("shares sold", "sell", "sale") and abs(ev_qty) > 0:
                            blk.sale_events.append((ev_date, abs(ev_qty)))
                elif rec == "vest schedule":
                    vp = _clean_text(_cell(row, cols.get("vest_period")))
                    raw_v_date = _cell(row, cols.get("vest_date"))
                    raw_rel_qty = _cell(row, cols.get("vs_released_qty"))
                    v_date = _parse_etrade_date(raw_v_date, epoch_1904=epoch_1904)
                    rel_qty = _parse_decimal(raw_rel_qty)
                    rel_amt = _parse_decimal(_cell(row, cols.get("vs_released_amount")))
                    taxes_paid = _parse_decimal(_cell(row, cols.get("vs_total_taxes_paid")))
                    if rel_qty is None and raw_rel_qty not in (None, "", "--", "-"):
                        skipped_bad_rows += 1
                        continue
                    if v_date is None and rel_qty is not None and rel_qty > 0:
                        skipped_bad_rows += 1
                        continue
                    if v_date is not None and rel_qty is not None and rel_qty > 0:
                        blk.vest_schedules.append((vp, v_date, rel_qty, rel_amt, taxes_paid))
                elif rec == "tax withholding":
                    vp = _clean_text(_cell(row, cols.get("vest_period")))
                    tdesc = _clean_text(_cell(row, cols.get("tax_description")))
                    tgain = _parse_decimal(_cell(row, cols.get("tw_taxable_gain")))
                    etr_idx = cols.get("tw_effective_tax_rate")
                    wh_idx = cols.get("tw_withholding_amount")
                    raw_etr = _cell(row, etr_idx)
                    raw_wh = _cell(row, wh_idx)
                    # 2025 BenefitHistory exports shift Effective Tax Rate into the Withholding
                    # Amount column and place the dollar Withholding Amount in the next blank-header
                    # column (col 43). Detect that shift explicitly without guessing.
                    if (
                        wh_idx is not None
                        and _is_percent_cell(raw_wh)
                        and (wh_idx + 1 >= len(header) or not _norm_hdr(header[wh_idx + 1]))
                        and wh_idx + 1 < len(row)
                    ):
                        etr = _parse_percent(raw_wh)
                        wh_amt = _parse_decimal(row[wh_idx + 1])
                    else:
                        etr = _parse_percent(raw_etr)
                        wh_amt = _parse_decimal(raw_wh)
                    blk.tax_withholdings.append((vp, tdesc, tgain, etr, wh_amt))

            for key in block_order:
                blk = blocks[key]
                sym = blk.symbol
                inst = instruments.get(f"EQUITY:{sym}")
                if inst is None:
                    inst = _make_equity_instrument(sym)
                    instruments[inst.instrument_key] = inst

                for sale_date, sale_qty in blk.sale_events:
                    reported_sales.append(
                        {
                            "symbol": sym,
                            "date": sale_date.isoformat(),
                            "year": sale_date.year,
                            "quantity": _dec_str(sale_qty),
                            "plan_type": "RS",
                            "grant_number": blk.grant_number,
                        }
                    )
                if blk.held is not None and blk.vest_schedules:
                    plan_balances.append(
                        {
                            "symbol": sym,
                            "plan_type": "RS",
                            "grant_number": blk.grant_number,
                            "last_received": max(vs[1] for vs in blk.vest_schedules).isoformat(),
                            "held": _dec_str(blk.held),
                        }
                    )

                # Index Tax Withholding rows by vest_period
                tw_by_vp: dict[str, list[tuple[str, Decimal | None, Decimal | None, Decimal | None]]] = (
                    defaultdict(list)
                )
                for vp, tdesc, tgain, etr, wh_amt in blk.tax_withholdings:
                    tw_by_vp[vp].append((tdesc, tgain, etr, wh_amt))

                # Two-pass release matching so split same-day releases sum together, same-day vests
                # pair cleanly without inventing withholding, and nearby vests never steal another
                # vest's exact-date release.
                rel_by_date: dict[date, list[int]] = defaultdict(list)
                for r_idx, (r_date, _r_qty) in enumerate(blk.release_events):
                    rel_by_date[r_date].append(r_idx)

                vest_indices_by_date: dict[date, list[int]] = defaultdict(list)
                for vs_idx, (_vp, v_date, *_rest) in enumerate(blk.vest_schedules):
                    vest_indices_by_date[v_date].append(vs_idx)

                matched_release: dict[int, tuple[date, Decimal]] = {}
                used_releases: set[int] = set()

                # Pass 1: exact-date matches for all vests first.
                for v_date, vs_idxs in vest_indices_by_date.items():
                    rel_idxs = [i for i in rel_by_date.get(v_date, []) if i not in used_releases]
                    if not rel_idxs:
                        continue
                    if len(vs_idxs) == 1:
                        total_rel = sum((blk.release_events[i][1] for i in rel_idxs), Decimal("0"))
                        matched_release[vs_idxs[0]] = (v_date, total_rel)
                        used_releases.update(rel_idxs)
                        continue
                    # Multiple vests in the same grant on the same date.
                    total_vested = sum((blk.vest_schedules[i][2] for i in vs_idxs), Decimal("0"))
                    total_rel = sum((blk.release_events[i][1] for i in rel_idxs), Decimal("0"))
                    if abs(total_rel - total_vested) <= Decimal("0.0001"):
                        for i in vs_idxs:
                            matched_release[i] = (v_date, blk.vest_schedules[i][2])
                        used_releases.update(rel_idxs)
                        continue
                    # Try exact quantity matches first, then check remaining unambiguously.
                    remaining_vs: list[int] = []
                    remaining_rels = list(rel_idxs)
                    for vi in vs_idxs:
                        vs_qty = blk.vest_schedules[vi][2]
                        exact_ri = next(
                            (ri for ri in remaining_rels if abs(blk.release_events[ri][1] - vs_qty) <= Decimal("0.0001")),
                            None,
                        )
                        if exact_ri is not None:
                            matched_release[vi] = (v_date, blk.release_events[exact_ri][1])
                            used_releases.add(exact_ri)
                            remaining_rels.remove(exact_ri)
                        else:
                            remaining_vs.append(vi)
                    if len(remaining_vs) == 1 and remaining_rels:
                        rem_sum = sum((blk.release_events[ri][1] for ri in remaining_rels), Decimal("0"))
                        matched_release[remaining_vs[0]] = (v_date, rem_sum)
                        used_releases.update(remaining_rels)
                    elif remaining_vs and remaining_rels:
                        # Ambiguous multi-vest same-day release: do not invent withholding by row order.
                        ambiguous_release_by_symbol[sym] += len(remaining_vs)
                        used_releases.update(remaining_rels)

                # Pass 2: nearby (+-5 days) matches only for vests unmatched in Pass 1, using only
                # release dates that were NOT already claimed by an exact-date vest.
                for vs_idx, (_vp, v_date, _vs_q, _ra, _tp) in enumerate(blk.vest_schedules):
                    if vs_idx in matched_release:
                        continue
                    best_date: date | None = None
                    best_delta = 6
                    for r_date, rel_idxs in sorted(rel_by_date.items()):
                        avail = [i for i in rel_idxs if i not in used_releases]
                        if not avail:
                            continue
                        delta = abs((r_date - v_date).days)
                        if delta < best_delta:
                            best_delta = delta
                            best_date = r_date
                    if best_date is not None:
                        avail = [i for i in rel_by_date[best_date] if i not in used_releases]
                        total_rel = sum((blk.release_events[i][1] for i in avail), Decimal("0"))
                        matched_release[vs_idx] = (best_date, total_rel)
                        used_releases.update(avail)

                leftover_rels = len(blk.release_events) - len(used_releases)
                if leftover_rels > 0:
                    unmatched_release_by_symbol[sym] += leftover_rels

                for vs_idx, (vp, v_date, vs_released_qty, vs_released_amt, vs_taxes_paid) in enumerate(
                    blk.vest_schedules
                ):
                    rel_match = matched_release.get(vs_idx)
                    rel_date = rel_match[0] if rel_match is not None else v_date
                    matched_rel_qty = rel_match[1] if rel_match is not None else None

                    # Only attach blank-Vest-Period tax rows when the grant has a single vest;
                    # otherwise blank tax rows cannot be attributed to one tranche without double-counting.
                    tw_rows = tw_by_vp.get(vp, []) if (vp or len(blk.vest_schedules) == 1) else []
                    positive_gains = [g for _td, g, _e, _w in tw_rows if g is not None and g > 0]
                    vest_taxable_gain: Decimal | None = None
                    had_conflicting_gain = False
                    if positive_gains:
                        # Multiple tax rows (e.g. federal + state) for one vest normally repeat the
                        # same Taxable Gain base; deduplicate equal values and refuse to sum
                        # conflicting tax bases.
                        distinct_gains: list[Decimal] = []
                        for g in positive_gains:
                            if not any(abs(g - prev) <= Decimal("0.01") for prev in distinct_gains):
                                distinct_gains.append(g)
                        if len(distinct_gains) == 1:
                            vest_taxable_gain = distinct_gains[0]
                        else:
                            conflicting_gain_by_symbol[sym] += 1
                            had_conflicting_gain = True
                    elif vs_released_amt is not None and vs_released_amt > 0:
                        vest_taxable_gain = vs_released_amt

                    tw_wh_sum = sum(
                        (w for _td, _g, _e, w in tw_rows if w is not None and w > 0),
                        Decimal("0"),
                    )
                    salary_tax = (
                        vs_taxes_paid
                        if (vs_taxes_paid is not None and vs_taxes_paid > 0)
                        else tw_wh_sum
                    )

                    is_net_withheld = (
                        matched_rel_qty is not None
                        and Decimal("0") < matched_rel_qty < vs_released_qty
                    )
                    net_qty = matched_rel_qty if is_net_withheld else vs_released_qty
                    assert net_qty is not None
                    withheld_qty = (
                        vs_released_qty - net_qty if is_net_withheld else Decimal("0")
                    )

                    # Keep the shared grant:vest_date key across same-day tranches so G&L cover
                    # sales and FMV cross-checks match, and later exports adding a second same-day
                    # tranche never alter an existing tranche's dedup key.
                    rsu_key = f"etrade:rsu:{blk.grant_number}:{v_date.isoformat()}"
                    detail: dict[str, Any] = {
                        "rsu_vest_key": rsu_key,
                        "vest_date": v_date.isoformat(),
                        "vested_shares": _dec_str(vs_released_qty),
                        "grant_ref": blk.grant_number,
                    }
                    if rel_date != v_date:
                        detail["release_date"] = rel_date.isoformat()
                    if vp:
                        detail["vest_period"] = vp
                    if salary_tax > 0:
                        detail["salary_tax_withheld"] = _dec_str(salary_tax)

                    if is_net_withheld:
                        detail["withheld_shares"] = _dec_str(withheld_qty)
                        detail["tax_mode"] = "withheld"
                    elif salary_tax > 0:
                        detail["tax_mode"] = "gross_with_tax"
                        gross_with_tax_by_symbol[sym] += 1
                    else:
                        detail["tax_mode"] = "gross"

                    if vest_taxable_gain is not None and vest_taxable_gain > 0:
                        fmv = (vest_taxable_gain / vs_released_qty).quantize(
                            Decimal("0.000001"), rounding=ROUND_HALF_UP
                        )
                        if is_net_withheld:
                            amount = (vest_taxable_gain * net_qty / vs_released_qty).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            )
                        else:
                            amount = vest_taxable_gain.quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            )
                    else:
                        fmv = Decimal("0")
                        amount = Decimal("0")
                        detail["cost_known"] = False
                        if not had_conflicting_gain:
                            missing_fmv_by_symbol[sym] += 1

                    # Date the vest on `v_date` so a same-day sell-to-cover on `v_date` is never
                    # rejected as preceding a delayed settlement release date.
                    dkey = compute_dedup_key(
                        event_type="RSU_VEST",
                        instrument_key=inst.instrument_key,
                        trade_date=v_date,
                        quantity=net_qty,
                        amount=amount,
                        external_ref=f"rsu_vest:{rsu_key}",
                        currency="USD",
                    )
                    events.append(
                        ParsedEvent(
                            account_key=ETRADE_ACCOUNT_KEY,
                            instrument_key=inst.instrument_key,
                            event_type="RSU_VEST",
                            trade_date=v_date,
                            settle_date=rel_date if rel_date != v_date else None,
                            quantity=net_qty,
                            price=fmv,
                            amount=amount,
                            fees=Decimal("0"),
                            currency="USD",
                            dedup_key=dkey,
                            detail=detail,
                            description=f"E*TRADE RSU_VEST {sym} Grant {blk.grant_number}",
                        )
                    )

    # 2. ESPP sheet
    espp_name = sheet_by_low.get("espp")
    if espp_name:
        rows = _iter_sheet_rows(wb[espp_name], max_col=used_columns.get(espp_name) or None)
        if rows:
            espp_cols: dict[str, int] = {}
            for idx, raw in enumerate(rows[0]):
                h = _norm_hdr(raw)
                if h == "record type":
                    espp_cols["record_type"] = idx
                elif h == "symbol":
                    espp_cols["symbol"] = idx
                elif h == "grant date":
                    espp_cols["grant_date"] = idx
                elif h == "purchase date":
                    espp_cols["purchase_date"] = idx
                elif h == "purchase price":
                    espp_cols["purchase_price"] = idx
                elif h in ("purchased qty.", "purchased qty"):
                    espp_cols["purchased_qty"] = idx
                elif h == "tax collection shares":
                    espp_cols["tax_collection_shares"] = idx
                elif h == "net shares":
                    espp_cols["net_shares"] = idx
                elif h in _HELD_COLUMNS:
                    espp_cols[h] = idx
                elif h == "discount percent":
                    espp_cols["discount_pct"] = idx
                elif h == "grant date fmv":
                    espp_cols["grant_date_fmv"] = idx
                elif h == "purchase date fmv":
                    espp_cols["purchase_date_fmv"] = idx
                elif h == "event type":
                    espp_cols["event_type"] = idx
                elif h == "date" and "event_date" not in espp_cols:
                    espp_cols["event_date"] = idx
                elif h in ("qty. or amount", "qty or amount", "quantity", "qty"):
                    espp_cols["event_qty"] = idx

            last_espp_symbol = ""
            espp_fallback_price_count = 0
            espp_held: dict[str, tuple[date, Decimal | None]] = {}
            for row in rows[1:]:
                rec = _clean_text(_cell(row, espp_cols.get("record_type"))).casefold()
                if not rec or rec == "summary":
                    continue
                sym = _clean_text(_cell(row, espp_cols.get("symbol"))).upper() or last_espp_symbol
                if sym:
                    last_espp_symbol = sym
                if not sym:
                    continue

                if rec == "event":
                    ev_type = _clean_text(_cell(row, espp_cols.get("event_type"))).casefold()
                    ev_date = _parse_etrade_date(
                        _cell(row, espp_cols.get("event_date")), epoch_1904=epoch_1904
                    )
                    ev_qty = _parse_decimal(_cell(row, espp_cols.get("event_qty")))
                    if ev_type in ("sell", "shares sold", "sale"):
                        if ev_date is None or ev_qty is None or abs(ev_qty) <= 0:
                            skipped_bad_rows += 1
                            continue
                        reported_sales.append(
                            {
                                "symbol": sym,
                                "date": ev_date.isoformat(),
                                "year": ev_date.year,
                                "quantity": _dec_str(abs(ev_qty)),
                                "plan_type": "ESPP",
                            }
                        )
                    continue

                if rec != "purchase":
                    continue

                p_date = _parse_etrade_date(
                    _cell(row, espp_cols.get("purchase_date")), epoch_1904=epoch_1904
                )
                purchased_qty = _parse_decimal(_cell(row, espp_cols.get("purchased_qty")))
                if p_date is None or purchased_qty is None or purchased_qty <= 0:
                    skipped_bad_rows += 1
                    continue
                tax_col_shares = (
                    _parse_decimal(_cell(row, espp_cols.get("tax_collection_shares")))
                    or Decimal("0")
                )
                net_shares = _parse_decimal(_cell(row, espp_cols.get("net_shares")))
                qty = (
                    net_shares
                    if (net_shares is not None and net_shares > 0)
                    else purchased_qty - tax_col_shares
                )
                if qty <= 0:
                    continue

                held = _held_shares(row, espp_cols, espp=True)
                last, total = espp_held.get(sym, (p_date, Decimal("0")))
                espp_held[sym] = (
                    max(last, p_date),
                    total + held if total is not None and held is not None else None,
                )

                purchase_fmv = _parse_decimal(_cell(row, espp_cols.get("purchase_date_fmv")))
                purchase_price = _parse_decimal(_cell(row, espp_cols.get("purchase_price")))
                grant_date = _parse_etrade_date(
                    _cell(row, espp_cols.get("grant_date")), epoch_1904=epoch_1904
                )
                grant_fmv = _parse_decimal(_cell(row, espp_cols.get("grant_date_fmv")))
                discount_pct = _parse_percent(_cell(row, espp_cols.get("discount_pct")))

                inst = instruments.get(f"EQUITY:{sym}")
                if inst is None:
                    inst = _make_equity_instrument(sym)
                    instruments[inst.instrument_key] = inst

                detail = {
                    "plan_type": "ESPP",
                    "purchased_qty": _dec_str(purchased_qty),
                }
                if purchase_price is not None:
                    detail["purchase_price"] = _dec_str(purchase_price)
                if purchase_fmv is not None:
                    detail["purchase_date_fmv"] = _dec_str(purchase_fmv)
                if discount_pct is not None:
                    detail["discount_pct"] = _dec_str(discount_pct)
                if tax_col_shares > 0:
                    detail["tax_collection_shares"] = _dec_str(tax_col_shares)
                if grant_date is not None:
                    detail["grant_date"] = grant_date.isoformat()
                if grant_fmv is not None:
                    detail["grant_date_fmv"] = _dec_str(grant_fmv)

                if purchase_fmv is not None and purchase_fmv > 0:
                    price = purchase_fmv
                    amount = (qty * purchase_fmv).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                elif purchase_price is not None and purchase_price > 0:
                    price = purchase_price
                    amount = (qty * purchase_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    espp_fallback_price_count += 1
                else:
                    price = Decimal("0")
                    amount = Decimal("0")
                    detail["cost_known"] = False

                dkey = compute_dedup_key(
                    event_type="BUY",
                    instrument_key=inst.instrument_key,
                    trade_date=p_date,
                    quantity=qty,
                    amount=amount,
                    external_ref=f"etrade:espp:{sym}:{p_date.isoformat()}",
                    currency="USD",
                )
                events.append(
                    ParsedEvent(
                        account_key=ETRADE_ACCOUNT_KEY,
                        instrument_key=inst.instrument_key,
                        event_type="BUY",
                        trade_date=p_date,
                        settle_date=None,
                        quantity=qty,
                        price=price,
                        amount=amount,
                        fees=Decimal("0"),
                        currency="USD",
                        dedup_key=dkey,
                        detail=detail,
                        description=f"E*TRADE ESPP BUY {sym}",
                    )
                )
            plan_balances.extend(
                {
                    "symbol": sym,
                    "plan_type": "ESPP",
                    "last_received": last.isoformat(),
                    "held": _dec_str(total),
                }
                for sym, (last, total) in espp_held.items()
                if total is not None
            )
            if espp_fallback_price_count:
                warnings.append(
                    f"{espp_fallback_price_count} ESPP purchase(s) lacked Purchase Date FMV; "
                    "Purchase Price was used as cost instead."
                )

    # 3. Options sheet (out of scope — warn explicitly)
    opt_name = sheet_by_low.get("options")
    if opt_name:
        rows = _iter_sheet_rows(wb[opt_name], max_col=used_columns.get(opt_name) or None)
        if rows:
            opt_cols = {_norm_hdr(raw): idx for idx, raw in enumerate(rows[0]) if _norm_hdr(raw)}
            opt_grants = 0
            opt_exercises = 0
            for row in rows[1:]:
                rec = _clean_text(_cell(row, opt_cols.get("record type"))).casefold()
                if rec == "grant":
                    opt_grants += 1
                elif rec == "event":
                    et = _clean_text(_cell(row, opt_cols.get("event type"))).casefold()
                    if "exercise" in et:
                        opt_exercises += 1
            if opt_grants or opt_exercises:
                warnings.append(
                    f"Skipped E*TRADE Options sheet ({opt_grants} grant(s), {opt_exercises} "
                    "exercise event(s)): stock options (ESOPs) are not supported yet."
                )

    for sym, count in sorted(gross_with_tax_by_symbol.items()):
        warnings.append(
            f"{sym}: {count} RSU vest(s) show gross shares released with taxes paid, without "
            "withheld-share counts in BenefitHistory. Import G&L_Expanded.xlsx (or record the "
            "cover sales manually) so sold-to-cover shares are accounted for."
        )
    for sym, count in sorted(missing_fmv_by_symbol.items()):
        warnings.append(
            f"{sym}: {count} RSU vest(s) had no Taxable Gain or Released Amount in BenefitHistory; "
            "recorded with unknown cost."
        )
    for sym, count in sorted(conflicting_gain_by_symbol.items()):
        warnings.append(
            f"{sym}: {count} RSU vest(s) had conflicting Taxable Gain rows in BenefitHistory; "
            "recorded with unknown cost instead of guessing."
        )
    for sym, count in sorted(ambiguous_release_by_symbol.items()):
        warnings.append(
            f"{sym}: {count} same-day RSU vest(s) had ambiguous release quantities in BenefitHistory; "
            "recorded gross vested shares — check withheld shares or cover sales."
        )
    for sym, count in sorted(unmatched_release_by_symbol.items()):
        warnings.append(
            f"{sym}: {count} release event(s) in BenefitHistory did not match a Vest Schedule row."
        )
    if skipped_bad_rows:
        warnings.append(
            f"Skipped {skipped_bad_rows} unreadable row(s) in BenefitHistory.xlsx with missing or "
            "invalid dates/quantities."
        )

    if reported_sales:
        years = sorted({int(s["year"]) for s in reported_sales})
        year_list = ", ".join(str(y) for y in years)
        note = (
            f"BenefitHistory mentions share sales in {year_list}, without sale proceeds. "
            "Import G&L_Expanded.xlsx for those year(s) to record your sales."
        )
        info_notes.append(note)
        warnings.append(note)

    events = _number_repeated_events(events)
    if not events and not warnings:
        warnings.append("No RSU vests or ESPP purchases found in this E*TRADE BenefitHistory file.")

    source_facts: dict[str, Any] = {}
    if reported_sales:
        source_facts["etrade_reported_sales"] = reported_sales
    # Also when empty: without this key the file was read before balances were kept.
    source_facts["etrade_plan_balances"] = plan_balances

    return ParsedStatement(
        source_kind=SOURCE_KIND_BENEFIT_HISTORY,
        parser_version=PARSER_VERSION,
        accounts=[_make_account()],
        instruments=instruments,
        events=events,
        snapshots=[],
        warnings=warnings,
        info_notes=info_notes,
        source_facts=source_facts,
    )


@dataclass(slots=True)
class _GlSellRow:
    row_index: int
    symbol: str
    plan_type: str
    qty: Decimal
    date_sold: date
    proceeds_per_share: Decimal | None
    total_proceeds: Decimal
    vest_date: date | None
    vest_fmv: Decimal | None
    grant_number: str
    order_number: str
    linked_vest_key: str | None


def _parse_gl_expanded(
    wb: Any,
    used_columns: dict[str, int],
    *,
    epoch_1904: bool,
) -> ParsedStatement:
    target_name: str | None = None
    for name in wb.sheetnames:
        if name.strip().casefold() == "g&l_expanded":
            target_name = name
            break
    if target_name is None:
        for name in wb.sheetnames:
            rows_probe = _iter_sheet_rows(wb[name], max_col=used_columns.get(name) or None)
            if rows_probe and _classify_gl_rows([[str(c or "") for c in r] for r in rows_probe[:3]]):
                target_name = name
                break
    if target_name is None:
        raise IngestionError("This workbook does not look like an E*TRADE G&L_Expanded report.")

    rows = _iter_sheet_rows(wb[target_name], max_col=used_columns.get(target_name) or None)
    if not rows:
        return ParsedStatement(
            source_kind=SOURCE_KIND_GL,
            parser_version=PARSER_VERSION,
            accounts=[_make_account()],
            instruments={},
            events=[],
            snapshots=[],
            warnings=["No sales found in this E*TRADE G&L_Expanded file."],
        )

    header_idx = 0
    for idx, row in enumerate(rows[:5]):
        norm = {_norm_hdr(c) for c in row if str(c or "").strip()}
        if {"record type", "symbol", "date sold", "total proceeds"} <= norm:
            header_idx = idx
            break

    cols: dict[str, int] = {}
    for idx, raw in enumerate(rows[header_idx]):
        h = _norm_hdr(raw)
        if h == "record type":
            cols["record_type"] = idx
        elif h == "symbol":
            cols["symbol"] = idx
        elif h == "plan type":
            cols["plan_type"] = idx
        elif h in ("quantity", "qty.", "qty"):
            cols["qty"] = idx
        elif h == "date acquired":
            cols["date_acquired"] = idx
        elif h == "date sold":
            cols["date_sold"] = idx
        elif h == "proceeds per share":
            cols["proceeds_per_share"] = idx
        elif h == "total proceeds":
            cols["total_proceeds"] = idx
        elif h == "vest date":
            cols["vest_date"] = idx
        elif h == "vest date fmv":
            cols["vest_date_fmv"] = idx
        elif h in ("ordinary income recognized per share", "ordinary income per share"):
            cols["ord_income_per_share"] = idx
        elif h == "grant number":
            cols["grant_number"] = idx
        elif h == "order number":
            cols["order_number"] = idx
        elif h == "order type":
            cols["order_type"] = idx
        elif h == "disposition type":
            cols["disposition_type"] = idx

    if not ({"record_type", "symbol", "date_sold", "total_proceeds"} <= set(cols)):
        raise IngestionError(
            "E*TRADE G&L_Expanded sheet is missing required Record Type, Symbol, Date Sold, or "
            "Total Proceeds columns."
        )

    instruments: dict[str, ParsedInstrument] = {}
    warnings: list[str] = []
    skipped_options = 0
    skipped_bad_gl_rows = 0
    parsed_rows: list[_GlSellRow] = []
    fmv_checks: list[dict[str, str]] = []
    seen_fmv_checks: set[tuple[str, str, str]] = set()

    for r_idx, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        rec = _clean_text(_cell(row, cols.get("record_type"))).casefold()
        if rec != "sell":
            continue
        sym = _clean_text(_cell(row, cols.get("symbol"))).upper()
        if not sym:
            skipped_bad_gl_rows += 1
            continue
        plan_raw = _clean_text(_cell(row, cols.get("plan_type")))
        plan_low = plan_raw.casefold()
        if plan_low in _OPTION_PLAN_TOKENS or "option" in plan_low:
            skipped_options += 1
            continue
        plan_norm = plan_raw.upper() or "RS"

        qty = _parse_decimal(_cell(row, cols.get("qty")))
        date_sold = _parse_etrade_date(_cell(row, cols.get("date_sold")), epoch_1904=epoch_1904)
        if qty is None or qty <= 0 or date_sold is None:
            skipped_bad_gl_rows += 1
            continue

        pps = _parse_decimal(_cell(row, cols.get("proceeds_per_share")))
        if pps is not None and pps <= 0:
            pps = None  # The price then comes from the total proceeds.
        total_proc = _parse_decimal(_cell(row, cols.get("total_proceeds")))
        if total_proc is None and pps is not None:
            total_proc = (qty * pps).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if total_proc is None or total_proc <= 0:
            warnings.append(
                f"Skipped G&L_Expanded row {r_idx} for {sym} on {date_sold.isoformat()}: "
                "missing or non-positive Total Proceeds."
            )
            continue

        vest_date = _parse_etrade_date(
            _cell(row, cols.get("vest_date")), epoch_1904=epoch_1904
        ) or _parse_etrade_date(_cell(row, cols.get("date_acquired")), epoch_1904=epoch_1904)
        vest_fmv = _parse_decimal(_cell(row, cols.get("vest_date_fmv")))
        if vest_fmv is None or vest_fmv <= 0:
            vest_fmv = _parse_decimal(_cell(row, cols.get("ord_income_per_share")))
        grant_no = _clean_text(_cell(row, cols.get("grant_number")))
        order_no = _clean_text(_cell(row, cols.get("order_number")))
        order_type = _clean_text(_cell(row, cols.get("order_type"))).casefold()
        disp_type = _clean_text(_cell(row, cols.get("disposition_type"))).casefold()
        type_blob = f"{order_type} {disp_type}"
        is_cover = any(tok in type_blob for tok in _COVER_TOKENS)

        linked_key: str | None = None
        if is_cover and grant_no and vest_date is not None:
            linked_key = f"etrade:rsu:{grant_no}:{vest_date.isoformat()}"

        if grant_no and vest_date is not None and vest_fmv is not None and vest_fmv > 0:
            rsu_key = f"etrade:rsu:{grant_no}:{vest_date.isoformat()}"
            check_sig = (sym, rsu_key, _dec_str(vest_fmv))
            if check_sig not in seen_fmv_checks:
                seen_fmv_checks.add(check_sig)
                fmv_checks.append(
                    {
                        "symbol": sym,
                        "rsu_vest_key": rsu_key,
                        "vest_date": vest_date.isoformat(),
                        "fmv": _dec_str(vest_fmv),
                    }
                )

        parsed_rows.append(
            _GlSellRow(
                row_index=r_idx,
                symbol=sym,
                plan_type=plan_norm,
                qty=qty,
                date_sold=date_sold,
                proceeds_per_share=pps,
                total_proceeds=total_proc,
                vest_date=vest_date,
                vest_fmv=vest_fmv,
                grant_number=grant_no,
                order_number=order_no,
                linked_vest_key=linked_key,
            )
        )

    # Aggregate lot-split rows that belong to the same E*TRADE Order Number so re-split tax lots
    # across exports never double-count and same-day orders carry a stable trade_id.
    grouped: dict[tuple[Any, ...], list[_GlSellRow]] = {}
    group_order: list[tuple[Any, ...]] = []
    for item in parsed_rows:
        if item.order_number:
            gkey: tuple[Any, ...] = (
                "order",
                item.symbol,
                item.date_sold,
                item.order_number,
                item.plan_type,
                item.linked_vest_key or "",
            )
        else:
            gkey = ("row", item.row_index)
        if gkey not in grouped:
            grouped[gkey] = []
            group_order.append(gkey)
        grouped[gkey].append(item)

    events: list[ParsedEvent] = []
    for gkey in group_order:
        batch = grouped[gkey]
        first = batch[0]
        sym = first.symbol
        inst = instruments.get(f"EQUITY:{sym}")
        if inst is None:
            inst = _make_equity_instrument(sym)
            instruments[inst.instrument_key] = inst

        total_qty = sum((r.qty for r in batch), Decimal("0"))
        total_proceeds = sum((r.total_proceeds for r in batch), Decimal("0")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        distinct_pps = {r.proceeds_per_share for r in batch if r.proceeds_per_share is not None}
        if len(distinct_pps) == 1:
            price = next(iter(distinct_pps))
        else:
            price = (total_proceeds / total_qty).quantize(
                Decimal("0.000001"), rounding=ROUND_HALF_UP
            )

        detail: dict[str, Any] = {
            "plan_type": first.plan_type,
        }
        if first.order_number:
            detail["order_number"] = first.order_number
            detail["trade_id"] = f"etrade:gl:{first.order_number}:{first.plan_type}"
        if len(batch) > 1:
            detail["lot_count"] = str(len(batch))
        if first.linked_vest_key:
            detail["linked_vest_key"] = first.linked_vest_key
            if first.vest_date is not None:
                detail["vest_date"] = first.vest_date.isoformat()
            detail["tax_mode"] = "sell_to_cover"

        ext_ref = ""
        if first.linked_vest_key and first.order_number:
            ext_ref = f"rsu_cover:{first.linked_vest_key}:{first.order_number}"
        elif first.linked_vest_key:
            ext_ref = f"rsu_cover:{first.linked_vest_key}"
        elif first.order_number:
            ext_ref = f"etrade:gl:{first.order_number}:{first.plan_type}"

        dkey = compute_dedup_key(
            event_type="SELL",
            instrument_key=inst.instrument_key,
            trade_date=first.date_sold,
            quantity=total_qty,
            amount=total_proceeds,
            external_ref=ext_ref,
            currency="USD",
        )
        events.append(
            ParsedEvent(
                account_key=ETRADE_ACCOUNT_KEY,
                instrument_key=inst.instrument_key,
                event_type="SELL",
                trade_date=first.date_sold,
                settle_date=None,
                quantity=total_qty,
                price=price,
                amount=total_proceeds,
                fees=Decimal("0"),
                currency="USD",
                dedup_key=dkey,
                detail=detail,
                description=(
                    f"E*TRADE SELL {sym}"
                    + (f" Order {first.order_number}" if first.order_number else "")
                ),
            )
        )

    if skipped_options:
        warnings.append(
            f"Skipped {skipped_options} stock option (ESOP) sale(s) in G&L_Expanded.xlsx: "
            "stock options are not supported yet."
        )
    if skipped_bad_gl_rows:
        warnings.append(
            f"Skipped {skipped_bad_gl_rows} unreadable Sell row(s) in G&L_Expanded.xlsx with "
            "missing or invalid dates/quantities."
        )

    events = _number_repeated_events(events)
    if not events and not warnings:
        warnings.append("No RSU or ESPP sales found in this E*TRADE G&L_Expanded file.")

    source_facts: dict[str, Any] = {}
    if fmv_checks:
        source_facts["etrade_gl_fmv_checks"] = fmv_checks

    return ParsedStatement(
        source_kind=SOURCE_KIND_GL,
        parser_version=PARSER_VERSION,
        accounts=[_make_account()],
        instruments=instruments,
        events=events,
        snapshots=[],
        warnings=warnings,
        source_facts=source_facts,
    )


def _parse_cash_transactions(
    wb: Any,
    used_columns: dict[str, int],
    *,
    epoch_1904: bool,
) -> ParsedStatement:
    target_name: str | None = None
    target_rows: list[list[Any]] = []
    header_idx = 0
    for name in wb.sheetnames:
        rows = _iter_sheet_rows(wb[name], max_col=used_columns.get(name) or None)
        for idx, row in enumerate(rows[:3]):
            nonempty = [_norm_hdr(c) for c in row if str(c or "").strip()]
            if nonempty == ["date", "description", "value $"]:
                target_name = name
                target_rows = rows
                header_idx = idx
                break
        if target_name is not None:
            break
    if target_name is None:
        raise IngestionError(
            "This workbook does not look like an E*TRADE Cash Transactions report "
            "(expected columns: Date, Description, Value $)."
        )

    header = target_rows[header_idx]
    col_date = next(i for i, c in enumerate(header) if _norm_hdr(c) == "date")
    col_desc = next(i for i, c in enumerate(header) if _norm_hdr(c) == "description")
    col_val = next(i for i, c in enumerate(header) if _norm_hdr(c) == "value $")

    credits: dict[tuple[date, str], list[tuple[str, Decimal]]] = defaultdict(list)
    withholdings: dict[tuple[date, str], list[tuple[str, Decimal]]] = defaultdict(list)
    pair_order: list[tuple[date, str]] = []
    seen_pairs: set[tuple[date, str]] = set()
    drip_companies: set[str] = set()
    drip_count = 0
    cash_move_count = 0
    cash_move_total = Decimal("0")
    unrecognized_count = 0
    skipped_bad_cash_rows = 0

    for row in target_rows[header_idx + 1 :]:
        raw_d = _cell(row, col_date)
        raw_desc = _cell(row, col_desc)
        raw_v = _cell(row, col_val)
        if raw_d in (None, "") and raw_desc in (None, "") and raw_v in (None, ""):
            continue
        t_date = _parse_etrade_date(raw_d, epoch_1904=epoch_1904)
        desc = _clean_text(raw_desc)
        val = _parse_decimal(raw_v)
        if t_date is None or not desc or val is None:
            skipped_bad_cash_rows += 1
            continue

        m_div = _DIVIDEND_REC_PAY_RE.match(desc)
        if m_div and val > 0:
            company = _clean_text(m_div.group("company"))
            ckey = _normalize_company_key(company)
            if not ckey:
                continue
            pkey = (t_date, ckey)
            if pkey not in seen_pairs:
                seen_pairs.add(pkey)
                pair_order.append(pkey)
            credits[pkey].append((company, val))
            continue

        m_wh = _WITHHOLDING_RE.match(desc)
        if m_wh and val < 0:
            company = _clean_text(m_wh.group("company"))
            ckey = _normalize_company_key(company)
            if not ckey:
                continue
            pkey = (t_date, ckey)
            if pkey not in seen_pairs:
                seen_pairs.add(pkey)
                pair_order.append(pkey)
            withholdings[pkey].append((company, abs(val)))
            continue

        m_drip = _DRIP_RE.match(desc)
        if m_drip or "dividend reinvestment" in desc.casefold():
            drip_count += 1
            if m_drip:
                drip_companies.add(_clean_text(m_drip.group("company")))
            continue

        if _CASH_MOVEMENT_RE.search(desc):
            cash_move_count += 1
            cash_move_total += abs(val)
            continue

        unrecognized_count += 1

    instruments: dict[str, ParsedInstrument] = {}
    events: list[ParsedEvent] = []
    warnings: list[str] = []
    info_notes: list[str] = []

    for pkey in pair_order:
        t_date, ckey = pkey
        cred_list = credits.get(pkey, [])
        wh_list = withholdings.get(pkey, [])
        if not cred_list:
            for comp, wh_amt in wh_list:
                warnings.append(
                    f"Skipped orphan tax withholding on {t_date.isoformat()} for {comp} "
                    f"(${wh_amt.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}): no matching "
                    "dividend credit on the same date."
                )
            continue

        inst_key = f"ETRADE_CO:{ckey}"
        display_name = cred_list[0][0]
        if inst_key not in instruments:
            instruments[inst_key] = ParsedInstrument(
                instrument_key=inst_key,
                kind="equity",
                isin=None,
                amfi_code=None,
                ticker=None,
                exchange=None,
                name=display_name,
                currency="USD",
                metadata={
                    "indian_listed": False,
                    "etrade_company_name": ckey,
                },
            )

        if len(cred_list) == 1:
            paired_creds = cred_list
            paired_wh = [sum((amt for _, amt in wh_list), Decimal("0"))]
            extra_wh: list[tuple[str, Decimal]] = []
        else:
            # Pair same-day multiple dividends and withholdings by descending amount so a larger
            # dividend ($100) receives the larger tax withholding ($25) regardless of row order.
            cred_indexed = sorted(
                enumerate(cred_list), key=lambda item: item[1][1], reverse=True
            )
            wh_sorted = sorted(wh_list, key=lambda item: item[1], reverse=True)
            assigned_wh: dict[int, Decimal] = {}
            for pos, (orig_idx, _c_item) in enumerate(cred_indexed):
                assigned_wh[orig_idx] = wh_sorted[pos][1] if pos < len(wh_sorted) else Decimal("0")
            paired_creds = cred_list
            paired_wh = [assigned_wh[i] for i in range(len(cred_list))]
            extra_wh = wh_sorted[len(cred_list) :]

        for (comp, gross), wh_amt in zip(paired_creds, paired_wh, strict=True):
            gross_q = gross.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            wh_q = wh_amt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            detail: dict[str, Any] = {
                "etrade_company_name": ckey,
            }
            if wh_q > gross_q:
                warnings.append(
                    f"Tax withholding (${wh_q}) exceeded gross dividend (${gross_q}) on "
                    f"{t_date.isoformat()} for {comp}; recorded dividend without tax withholding."
                )
            elif wh_q > 0:
                detail["foreign_tax_withheld"] = _dec_str(wh_q)
                detail["dividend_tax_date"] = t_date.isoformat()
                detail["dividend_tax_country"] = "US"

            dkey = compute_dedup_key(
                event_type="DIVIDEND",
                instrument_key=inst_key,
                trade_date=t_date,
                quantity=Decimal("0"),
                amount=gross_q,
                currency="USD",
            )
            events.append(
                ParsedEvent(
                    account_key=ETRADE_ACCOUNT_KEY,
                    instrument_key=inst_key,
                    event_type="DIVIDEND",
                    trade_date=t_date,
                    settle_date=None,
                    quantity=Decimal("0"),
                    price=Decimal("0"),
                    amount=gross_q,
                    fees=Decimal("0"),
                    currency="USD",
                    dedup_key=dkey,
                    detail=detail,
                    description=f"E*TRADE DIVIDEND {comp}",
                )
            )

        for comp, wh_amt in extra_wh:
            warnings.append(
                f"Skipped extra tax withholding on {t_date.isoformat()} for {comp} "
                f"(${wh_amt.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}) with no matching "
                "dividend credit."
            )

    if drip_count:
        comp_str = ", ".join(sorted(drip_companies)) if drip_companies else "stock plan"
        warnings.append(
            f"Skipped {drip_count} dividend reinvestment cash debit(s) ({comp_str}): "
            "Cash Transactions does not include reinvested share quantity or price. "
            "Record the reinvested shares manually or via Chavanni CSV."
        )
    if cash_move_count:
        total_q = cash_move_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        note = (
            f"Skipped {cash_move_count} non-trade cash movement(s) (wire / transfer) totaling "
            f"${total_q:,} — Chavanni tracks investments, not brokerage cash balances."
        )
        info_notes.append(note)
        warnings.append(note)
    if unrecognized_count:
        warnings.append(
            f"Skipped {unrecognized_count} unrecognized row(s) in E*TRADE Cash Transactions."
        )
    if skipped_bad_cash_rows:
        warnings.append(
            f"Skipped {skipped_bad_cash_rows} unreadable row(s) in E*TRADE Cash Transactions with "
            "missing or invalid dates/amounts."
        )

    events = _number_repeated_events(events)
    if not events and not warnings:
        warnings.append("No dividends found in this E*TRADE Cash Transactions file.")

    return ParsedStatement(
        source_kind=SOURCE_KIND_CASH,
        parser_version=PARSER_VERSION,
        accounts=[_make_account()],
        instruments=instruments,
        events=events,
        snapshots=[],
        warnings=warnings,
        info_notes=info_notes,
    )


def _peek_ws_rows(ws: Any, *, max_col: int | None = None, limit: int = 5) -> list[list[Any]]:
    if hasattr(ws, "reset_dimensions"):
        ws.reset_dimensions()
    rows: list[list[Any]] = []
    for raw_row in ws.iter_rows(values_only=True, max_col=max_col or None):
        row = list(raw_row)
        if any(cell is not None and str(cell).strip() != "" for cell in row):
            rows.append(row)
            if len(rows) >= limit:
                break
    return rows


def _parse_etrade_xlsx_local(
    data: bytes,
    *,
    filename: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement | dict[str, str]:
    """Run inside the limited child process: check limits, open workbook, parse report."""
    checked = open_xlsx_checked(data, all_sheets=True, read_only=True)
    wb = checked.workbook
    assert wb is not None
    try:
        # Disable openpyxl's automatic Excel-date decoding so numeric FMV cells formatted as dates
        # stay exact raw numbers (openpyxl maps Excel serials 59 and 60 to the same datetime).
        if hasattr(wb, "_date_formats"):
            wb._date_formats = set()
        if hasattr(wb, "_timedelta_formats"):
            wb._timedelta_formats = set()

        epoch_1904 = getattr(wb, "epoch", None) == datetime(1904, 1, 1)
        used_columns = checked.used_columns or {}
        sheet_names_low = {n.strip().casefold() for n in wb.sheetnames}

        # Determine which E*TRADE report this workbook is.
        detected_kind: str | None = None
        if "g&l_expanded" in sheet_names_low:
            detected_kind = SOURCE_KIND_GL
        else:
            for name in wb.sheetnames:
                low = name.strip().casefold()
                probe = _peek_ws_rows(wb[name], max_col=min(used_columns.get(name) or 60, 60), limit=5)
                probe_str = [[str(c or "") for c in r] for r in probe]
                if low in ("restricted stock", "espp", "options"):
                    if _classify_benefit_history_rows(probe_str):
                        detected_kind = SOURCE_KIND_BENEFIT_HISTORY
                        break
                    if _classify_headers_by_benefit_type(sheet_names_low, probe_str):
                        return {"unknown_file_kind": "etrade_by_benefit_type"}
                if _classify_gl_rows(probe_str):
                    detected_kind = SOURCE_KIND_GL
                    break
                if _classify_cash_rows(probe_str):
                    detected_kind = SOURCE_KIND_CASH
                    break

        explicit = source_kind.strip().lower() if source_kind and source_kind.strip() else None
        target_kind = explicit or detected_kind
        if explicit and detected_kind and explicit != detected_kind:
            raise IngestionError(
                f"Expected an E*TRADE '{explicit}' workbook, but this file looks like "
                f"'{detected_kind}'."
            )
        if target_kind == SOURCE_KIND_BENEFIT_HISTORY:
            if detected_kind != SOURCE_KIND_BENEFIT_HISTORY:
                raise IngestionError(
                    "This file does not look like an E*TRADE BenefitHistory.xlsx workbook."
                )
            return _parse_benefit_history(wb, used_columns, epoch_1904=epoch_1904)
        if target_kind == SOURCE_KIND_GL:
            return _parse_gl_expanded(wb, used_columns, epoch_1904=epoch_1904)
        if target_kind == SOURCE_KIND_CASH:
            return _parse_cash_transactions(wb, used_columns, epoch_1904=epoch_1904)
        raise IngestionError("This workbook is not a supported E*TRADE Stock Plan export.")
    finally:
        wb.close()


def parse_etrade(
    data: bytes,
    filename: str | None = None,
    password: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement:
    del password
    from chavanni.core.ingest.child_jobs import statement_from_jsonable

    result = run_limited_job(
        "xlsx_etrade",
        data,
        options={"filename": filename or "", "source_kind": source_kind or ""},
        refusal_message=XLSX_REFUSAL,
    )
    if isinstance(result, dict) and result.get("unknown_file_kind") == "etrade_by_benefit_type":
        raise etrade_by_benefit_type_error(filename or "")
    return statement_from_jsonable(result)


PARSER = Parser("etrade", detect_etrade, parse_etrade)

__all__ = [
    "ETRADE_ACCOUNT_KEY",
    "ETRADE_SOURCE_KINDS",
    "PARSER",
    "PARSER_VERSION",
    "SOURCE_KIND_BENEFIT_HISTORY",
    "SOURCE_KIND_CASH",
    "SOURCE_KIND_GL",
    "detect_etrade",
    "parse_etrade",
]
