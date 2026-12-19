"""Zerodha Console Tradebook CSV and XLSX parser."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree.ElementTree import ParseError

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException

from chavanni.core.ingest.accounts import account_key, broker_external_id
from chavanni.core.ingest.file_guidance import (
    XLSX_MAX_COLUMNS,
    XLSX_MAX_ROWS,
    XLSX_MAX_UNPACKED_BYTES,
    XLSX_MAX_USED_COLUMNS,
    xlsx_sheet_info,
    xlsx_sheet_scan,
    xlsx_unpacked_size,
)
from chavanni.core.ingest.instrument_kind import instrument_kind_for_row
from chavanni.core.ingest.models import (
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedStatement,
    compute_dedup_key,
)
from chavanni.core.ingest.parsers.interface import Detection, Parser

PARSER_VERSION = "zerodha-v2"

ALLOWED_SEGMENTS = frozenset({"", "EQ", "MF", "SM", "BE", "BZ", "GB", "SLB"})
CLIENT_ID_FOR_RE = re.compile(
    r"tradebook\s+(?:for|of)\s+((?=[A-Z0-9]*\d)[A-Z]{2,3}[A-Z0-9]{3,5})\b", re.I
)
CLIENT_ID_TOKEN_RE = re.compile(r"\b((?=[A-Z0-9]*\d)[A-Z]{2,3}[A-Z0-9]{3,5})\b")
FILENAME_CLIENT_RE = re.compile(
    r"tradebook[-_]((?=[A-Z0-9]*\d)[A-Z]{2,3}[A-Z0-9]{3,5})\b", re.I
)


def _clean_ref_id(val: object) -> str:
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val or "").strip()


def _parse_date(val: object) -> date:
    if isinstance(val, datetime):
        parsed = val.date()
    elif isinstance(val, date):
        parsed = val
    else:
        s = str(val or "").strip()
        if not s:
            raise ValueError("Empty trade date")
        parsed = None
        if len(s) >= 10 and s[4] in ("-", "/") and s[7] in ("-", "/"):
            date_part = s[:10].replace("/", "-")
            try:
                parsed = date.fromisoformat(date_part)
            except ValueError:
                parsed = None
        if parsed is None:
            for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"):
                try:
                    parsed = datetime.strptime(s[:11].strip(), fmt).date()
                    break
                except ValueError:
                    continue
            if parsed is None:
                parsed = date.fromisoformat(s[:10])
    if parsed < date(1900, 1, 1):
        raise ValueError("Trade date is before 1900")
    return parsed


def _clean_decimal(val: object) -> Decimal | None:
    s = str(val if val is not None else "").replace(",", "").strip()
    if not s:
        return None
    try:
        dec = Decimal(s)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _normalize_symbol(symbol: str) -> str:
    sym = symbol.strip().upper()
    for suffix in ("-EQ", "-BE", "-BZ", "-SM"):
        if sym.endswith(suffix) and len(sym) > len(suffix):
            return sym[: -len(suffix)]
    return sym


def _norm_header(cell: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(cell or "").strip().lower()).strip("_")


HEADER_ALIASES: dict[str, str] = {
    "symbol": "symbol",
    "scrip": "symbol",
    "scrip_name": "symbol",
    "trading_symbol": "symbol",
    "tradingsymbol": "symbol",
    "stock_symbol": "symbol",
    "scheme_name": "symbol",
    "fund_name": "symbol",
    "security": "symbol",
    "instrument": "symbol",
    "trade_date": "trade_date",
    "date": "trade_date",
    "execution_date": "trade_date",
    "txn_date": "trade_date",
    "transaction_date": "trade_date",
    "order_date": "trade_date",
    "order_execution_time": "order_execution_time",
    "execution_time": "order_execution_time",
    "trade_time": "order_execution_time",
    "order_time": "order_execution_time",
    "trade_type": "trade_type",
    "type": "trade_type",
    "buy_sell": "trade_type",
    "transaction_type": "trade_type",
    "txn_type": "trade_type",
    "action": "trade_type",
    "side": "trade_type",
    "quantity": "quantity",
    "qty": "quantity",
    "units": "quantity",
    "trade_qty": "quantity",
    "traded_qty": "quantity",
    "price": "price",
    "trade_price": "price",
    "avg_price": "price",
    "average_price": "price",
    "rate": "price",
    "nav": "price",
    "execution_price": "price",
    "isin": "isin",
    "isin_code": "isin",
    "exchange": "exchange",
    "exch": "exchange",
    "segment": "segment",
    "market_segment": "segment",
    "series": "series",
    "trade_id": "trade_id",
    "trade_no": "trade_id",
    "trade_number": "trade_id",
    "order_id": "order_id",
    "order_no": "order_id",
    "order_number": "order_id",
}


def _canonical_headers(cells: list[object]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for cell in cells:
        norm = _norm_header(cell)
        canon = HEADER_ALIASES.get(norm, norm)
        # Keep first canonical column if duplicate alias appears later
        if canon and canon in seen:
            out.append("")
            continue
        if canon:
            seen.add(canon)
        out.append(canon)
    return out


def _is_tradebook_header(canon: list[str]) -> bool:
    cols = {c for c in canon if c}
    return (
        {"symbol", "trade_type", "quantity", "price"} <= cols
        and bool({"trade_date", "order_execution_time"} & cols)
    )


def _detect_client_id_in_cells(cells: list[object]) -> str | None:
    non_empty = [str(c).strip() for c in cells if c is not None and str(c).strip()]
    joined = " ".join(non_empty)
    m = CLIENT_ID_FOR_RE.search(joined)
    if m:
        return m.group(1).upper()
    for idx, cell_txt in enumerate(non_empty):
        if "client id" in cell_txt.lower() or "user id" in cell_txt.lower():
            m1 = CLIENT_ID_TOKEN_RE.search(cell_txt)
            if m1:
                return m1.group(1).upper()
            if idx + 1 < len(non_empty):
                m2 = CLIENT_ID_TOKEN_RE.search(non_empty[idx + 1])
                if m2:
                    return m2.group(1).upper()
    return None


def _extract_client_id_from_filename(filename: str | None) -> str | None:
    if not filename:
        return None
    m = FILENAME_CLIENT_RE.search(filename)
    if m:
        return m.group(1).upper()
    return None


def _rows_from_csv(data: bytes) -> tuple[list[dict[str, str]], str | None, bool, list[str]]:
    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    headers: list[str] | None = None
    out: list[dict[str, str]] = []
    detected_client_id: str | None = None
    sample_rows: list[str] = []

    for raw in reader:
        if headers is None:
            if detected_client_id is None:
                detected_client_id = _detect_client_id_in_cells(list(raw))
            non_empty = [str(c).strip() for c in raw if str(c or "").strip()]
            if non_empty and len(sample_rows) < 3:
                sample_rows.append(", ".join(non_empty[:8]))
            canon = _canonical_headers(list(raw))
            if _is_tradebook_header(canon):
                headers = canon
            continue
        if not any(str(c).strip() for c in raw):
            continue
        row = {headers[i]: str(raw[i] or "").strip() for i in range(min(len(headers), len(raw))) if headers[i]}
        if row.get("symbol"):
            out.append(row)

    return out, detected_client_id, headers is not None, sample_rows


def _scan_workbook(
    wb: openpyxl.Workbook,
    *,
    read_only: bool,
    used_columns: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool, list[str], set[str]]:
    out: list[dict[str, Any]] = []
    detected_client_id: str | None = None
    found_header = False
    sample_rows: list[str] = []
    seen_norm_tokens: set[str] = set()

    for ws in wb.worksheets:
        if read_only and hasattr(ws, "reset_dimensions"):
            ws.reset_dimensions()
        headers: list[str] | None = None
        max_col = max((used_columns or {}).get(ws.title, 0), 1)
        for raw in ws.iter_rows(min_col=1, max_col=max_col, values_only=True):
            cells = list(raw)
            if headers is None:
                if detected_client_id is None:
                    detected_client_id = _detect_client_id_in_cells(cells)
                non_empty = [str(c).strip() for c in cells if c is not None and str(c).strip()]
                if non_empty:
                    for c in non_empty:
                        seen_norm_tokens.add(_norm_header(c))
                    if len(sample_rows) < 5:
                        sample_rows.append(f"[{ws.title}] " + ", ".join(non_empty[:8]))
                canon = _canonical_headers(cells)
                if _is_tradebook_header(canon):
                    headers = canon
                    found_header = True
                continue
            if not any(cells):
                continue
            row = {headers[i]: cells[i] for i in range(min(len(headers), len(cells))) if headers[i]}
            if row.get("symbol"):
                out.append(row)

    return out, detected_client_id, found_header, sample_rows, seen_norm_tokens


def _xlsx_sheet_limits(data: bytes) -> dict[str, int]:
    unpacked = xlsx_unpacked_size(data)
    if unpacked > XLSX_MAX_UNPACKED_BYTES:
        raise IngestionError(
            f"Could not read the Excel file: the file unpacks to "
            f"{unpacked / (1024 * 1024):.0f} MB; files over 100 MB are refused before reading."
        )
    try:
        infos = xlsx_sheet_info(data)
    except Exception as exc:  # noqa: BLE001 - damaged workbook gets a plain refusal
        raise IngestionError(f"Could not read the Excel file: {exc}") from exc
    used: dict[str, int] = {}
    for info in infos:
        path = str(info.get("path") or "")
        try:
            max_row, max_col, used_col, _formulas = xlsx_sheet_scan(data, path)
        except IngestionError:
            raise
        except Exception as exc:  # noqa: BLE001 - damaged sheet XML
            raise IngestionError(
                f"Could not read the Excel file: {exc}"
            ) from exc
        if max_row > XLSX_MAX_ROWS:
            raise IngestionError(
                f"This sheet has more than {XLSX_MAX_ROWS:,} rows; it was refused before reading."
            )
        if max_col > XLSX_MAX_COLUMNS:
            raise IngestionError(
                f"This sheet has more than {XLSX_MAX_COLUMNS:,} columns; it was refused before reading."
            )
        if used_col > XLSX_MAX_USED_COLUMNS:
            raise IngestionError(
                f"This sheet uses more than {XLSX_MAX_USED_COLUMNS} columns "
                f"({used_col:,} columns have values); it was refused before reading. "
                "Delete the unused columns or save only the table."
            )
        used[str(info.get("name") or "")] = used_col
    return used


def _rows_from_xlsx(data: bytes) -> tuple[list[dict[str, Any]], str | None, bool, list[str]]:
    sheet_names: list[str] = []
    used_columns = _xlsx_sheet_limits(data)
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (
        OSError,
        zipfile.BadZipFile,
        InvalidFileException,
        EOFError,
        ValueError,
        KeyError,
        ParseError,
    ) as exc:
        raise IngestionError(f"Could not read the Excel file: {exc}") from exc

    try:
        sheet_names = list(wb.sheetnames)
        out, detected_client_id, found_header, sample_rows, seen_tokens = _scan_workbook(
            wb, read_only=True, used_columns=used_columns
        )
    except IngestionError:
        raise
    except Exception as exc:  # noqa: BLE001 - a damaged sheet XML gets a plain read refusal
        raise IngestionError(f"Could not read the Excel file: {exc}") from exc
    finally:
        wb.close()

    if not found_header:
        # Fallback to standard workbook mode in case sparse/custom Console XLSX XML breaks read_only streaming.
        try:
            wb_full = openpyxl.load_workbook(io.BytesIO(data), read_only=False, data_only=True)
        except Exception:  # noqa: BLE001 - fallback workbook also unreadable
            wb_full = None
        if wb_full is not None:
            try:
                sheet_names = sheet_names or list(wb_full.sheetnames)
                out2, cid2, found2, samples2, tokens2 = _scan_workbook(
                    wb_full, read_only=False, used_columns=used_columns
                )
                if found2:
                    return out2, cid2 or detected_client_id, True, samples2
                sample_rows = samples2 or sample_rows
                seen_tokens |= tokens2
            except IngestionError:
                raise
            except Exception as exc:  # noqa: BLE001 - a damaged sheet XML gets a plain refusal
                raise IngestionError(f"Could not read the Excel file: {exc}") from exc
            finally:
                wb_full.close()

        if {"quantity_available", "average_price", "unrealized_p_l"} & seen_tokens or (
            "present_value" in seen_tokens and "unrealized_p_l_pct" in seen_tokens
        ):
            raise IngestionError(
                "This file looks like a Zerodha Holdings snapshot rather than a Tradebook. "
                "Please export your Tradebook from Zerodha Console → Reports → Tradebook (CSV or XLSX)."
            )
        if ({"entry_date", "exit_date"} <= seen_tokens) or ({"buy_value", "sell_value"} <= seen_tokens):
            raise IngestionError(
                "This file looks like a Zerodha Tax P&L / P&L report rather than a Tradebook. "
                "Please export your Tradebook from Zerodha Console → Reports → Tradebook (CSV or XLSX)."
            )

        diag_parts: list[str] = []
        if sheet_names:
            diag_parts.append(f"sheets={sheet_names}")
        if sample_rows:
            diag_parts.append("found rows: " + " | ".join(sample_rows[:3]))
        return out, detected_client_id, False, diag_parts

    return out, detected_client_id, found_header, sample_rows


def parse_zerodha_tradebook(
    data: bytes,
    *,
    is_xlsx: bool = False,
    filename: str | None = None,
) -> ParsedStatement:
    """Parse Zerodha Console equity/ETF tradebook CSV or XLSX."""
    if not data.strip():
        raise IngestionError("Zerodha tradebook file is empty.")

    if is_xlsx:
        rows, detected_client_id, found_header, diag = _rows_from_xlsx(data)
    else:
        rows, detected_client_id, found_header, diag = _rows_from_csv(data)

    if not found_header:
        extra = f" ({'; '.join(diag)})" if diag else ""
        raise IngestionError(
            "Zerodha tradebook header row not found (expected columns: symbol, "
            f"trade_date/order_execution_time, trade_type, quantity, price).{extra}"
        )

    if detected_client_id is None:
        detected_client_id = _extract_client_id_from_filename(filename)

    external_id = broker_external_id(
        detected_client_id, prefix="ZERODHA", fallback="ZERODHA-PRIMARY"
    )
    acc_key = account_key("demat", "Zerodha", external_id)

    instruments: dict[str, ParsedInstrument] = {}
    staged_events: list[tuple[date, str, int, int, dict[str, Any]]] = []
    warnings: list[str] = []
    min_d: date | None = None
    max_d: date | None = None

    skipped_segments: dict[str, int] = defaultdict(int)
    seen_trade_keys: set[tuple[str, str, str, date, str]] = set()
    intra_dups = 0
    malformed_rows = 0
    zero_price_rows = 0
    missing_isin_symbols: set[str] = set()

    for idx, row in enumerate(rows, start=1):
        raw_symbol = str(row.get("symbol") or "").strip().upper()
        if not raw_symbol:
            continue
        symbol = _normalize_symbol(raw_symbol)

        segment = str(row.get("segment") or "").strip().upper()
        if segment not in ALLOWED_SEGMENTS:
            skipped_segments[segment] += 1
            continue

        trade_type = str(row.get("trade_type") or row.get("type") or "").strip().lower()
        if trade_type in ("buy", "b"):
            event_type = "BUY"
        elif trade_type in ("sell", "s"):
            event_type = "SELL"
        else:
            malformed_rows += 1
            warnings.append(f"Row {idx} ({symbol}): skipped unsupported trade_type {trade_type!r}.")
            continue

        qty_dec = _clean_decimal(row.get("quantity"))
        price_dec = _clean_decimal(row.get("price"))
        if qty_dec is None or price_dec is None or qty_dec <= Decimal("0") or price_dec < Decimal("0"):
            malformed_rows += 1
            warnings.append(f"Row {idx} ({symbol}): skipped malformed quantity/price.")
            continue
        qty = abs(qty_dec)
        price = abs(price_dec)
        if price == Decimal("0"):
            zero_price_rows += 1

        try:
            t_date = _parse_date(row.get("trade_date") or row.get("order_execution_time"))
        except ValueError as exc:
            if "before 1900" in str(exc):
                raise IngestionError(
                    f"Zerodha tradebook row {idx} ({symbol}): trade_date must be on or after "
                    "1900-01-01."
                ) from exc
            malformed_rows += 1
            warnings.append(f"Row {idx} ({symbol}): skipped invalid trade_date.")
            continue

        isin = str(row.get("isin") or "").strip().upper() or None
        if isin is None:
            missing_isin_symbols.add(symbol)

        exchange = str(row.get("exchange") or "NSE").strip().upper() or "NSE"
        series = str(row.get("series") or "").strip().upper()
        trade_id = _clean_ref_id(row.get("trade_id"))
        order_id = _clean_ref_id(row.get("order_id"))
        exec_time = str(row.get("order_execution_time") or "").strip()
        amount = (qty * price).quantize(Decimal("0.01"))

        inst_key = isin or f"{exchange}:{symbol}"
        if trade_id:
            tkey = (exchange, event_type, inst_key, t_date, trade_id)
            if tkey in seen_trade_keys:
                intra_dups += 1
                continue
            seen_trade_keys.add(tkey)

        min_d = t_date if min_d is None or t_date < min_d else min_d
        max_d = t_date if max_d is None or t_date > max_d else max_d

        if inst_key not in instruments:
            kind, _reason = instrument_kind_for_row(
                isin=isin,
                name=symbol,
                ticker=symbol,
                segment=segment,
            )
            inst_exch = "AMFI" if segment == "MF" else exchange
            instruments[inst_key] = ParsedInstrument(
                instrument_key=inst_key,
                kind=kind,
                isin=isin,
                amfi_code=None,
                ticker=symbol,
                exchange=inst_exch,
                name=symbol,
            )

        dkey = compute_dedup_key(
            event_type=event_type,
            instrument_key=inst_key,
            trade_date=t_date,
            quantity=qty,
            amount=amount,
            external_ref=trade_id or None,
        )
        detail: dict[str, Any] = {
            "trade_id": trade_id,
            "order_id": order_id,
            "exchange": exchange,
            "_row_index": idx,
        }
        if segment:
            detail["segment"] = segment
        if series:
            detail["series"] = series
        if exec_time:
            detail["order_execution_time"] = exec_time

        staged_events.append(
            (
                t_date,
                exec_time,
                0 if event_type == "BUY" else 1,
                idx,
                {
                    "inst_key": inst_key,
                    "event_type": event_type,
                    "trade_date": t_date,
                    "quantity": qty,
                    "price": price,
                    "amount": amount,
                    "dedup_key": dkey,
                    "detail": detail,
                    "description": f"Zerodha {event_type} {symbol}",
                },
            )
        )

    # Sort chronologically (and BUY before SELL for same timestamp) before assigning occurrence_index
    staged_events.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    seen_occ: dict[str, int] = defaultdict(int)
    events: list[ParsedEvent] = []
    for _, _, _, _, payload in staged_events:
        dkey = payload["dedup_key"]
        occ = seen_occ[dkey]
        seen_occ[dkey] += 1
        events.append(
            ParsedEvent(
                account_key=acc_key,
                instrument_key=payload["inst_key"],
                event_type=payload["event_type"],
                trade_date=payload["trade_date"],
                settle_date=None,
                quantity=payload["quantity"],
                price=payload["price"],
                amount=payload["amount"],
                dedup_key=dkey,
                occurrence_index=occ,
                detail=payload["detail"],
                description=payload["description"],
            )
        )

    if skipped_segments:
        seg_txt = ", ".join(f"{k}:{v}" for k, v in sorted(skipped_segments.items()))
        total_skip = sum(skipped_segments.values())
        warnings.append(
            f"Skipped {total_skip} non-delivery segment row(s) ({seg_txt}); only EQ/MF/delivery rows are imported."
        )
    if intra_dups:
        warnings.append(f"Skipped {intra_dups} duplicate row(s) sharing an identical trade_id inside the file.")
    if malformed_rows:
        warnings.append(f"Total malformed rows skipped: {malformed_rows}.")
    if zero_price_rows:
        warnings.append(f"{zero_price_rows} row(s) had zero execution price; verify cost basis.")
    if missing_isin_symbols:
        warnings.append(
            f"Missing ISIN for symbol(s): {', '.join(sorted(missing_isin_symbols))}; matched by exchange ticker."
        )

    accounts = [
        ParsedAccount(
            account_key=acc_key,
            kind="demat",
            institution="Zerodha",
            external_id=external_id,
            detected_pan=None,
            coverage_start=min_d,
            coverage_end=max_d,
        )
    ]
    return ParsedStatement(
        source_kind="zerodha_tradebook",
        parser_version=PARSER_VERSION,
        accounts=accounts,
        instruments=instruments,
        events=events,
        snapshots=[],
        warnings=warnings,
    )


NAME = "zerodha"


def _is_tradebook_csv_head(head: str) -> bool:
    return (
        ("symbol" in head or "trading symbol" in head or "scrip" in head)
        and (
            "trade_date" in head
            or "trade date" in head
            or "trade-date" in head
            or "order_execution_time" in head
            or "execution time" in head
        )
        and (
            "trade_type" in head
            or "trade type" in head
            or "buy/sell" in head
        )
        and ("quantity" in head or "qty" in head)
        and "price" in head
    )


def detect(data: bytes, filename: str, source_kind: str | None = None) -> Detection | None:
    lower = filename.lower()
    if source_kind is not None:
        if source_kind in ("zerodha_xlsx", "zerodha_tradebook"):
            return Detection(NAME, f"source_kind is '{source_kind}'", 1.0)
        return None
    if lower.endswith(".xlsx"):
        return Detection(NAME, "filename ends with .xlsx", 0.8)
    if lower.endswith(".xls"):
        return Detection(NAME, "filename ends with .xls", 0.8)
    if lower.endswith(".csv") or lower.endswith(".txt"):
        head = data[:32768].decode("utf-8-sig", errors="replace").lower()
        if _is_tradebook_csv_head(head):
            return Detection(NAME, "tradebook CSV header found", 0.6)
    return None


def parse(
    data: bytes,
    filename: str | None = None,
    password: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement:
    lower_name = (filename or "").lower()
    kind = source_kind.strip().lower() if source_kind and source_kind.strip() else None
    if kind == "zerodha_xlsx":
        return parse_zerodha_tradebook(data, is_xlsx=True, filename=filename)
    if kind == "zerodha_tradebook":
        is_xlsx = lower_name.endswith(".xlsx") or data[:4] == b"PK\x03\x04"
        return parse_zerodha_tradebook(data, is_xlsx=is_xlsx, filename=filename)
    if lower_name.endswith(".xlsx"):
        return parse_zerodha_tradebook(data, is_xlsx=True, filename=filename)
    if lower_name.endswith(".xls"):
        if data[:4] == b"PK\x03\x04":
            return parse_zerodha_tradebook(data, is_xlsx=True, filename=filename)
        raise IngestionError(
            "Legacy .xls format is not supported directly. Please download/save as .xlsx or .csv from Zerodha Console."
        )
    return parse_zerodha_tradebook(data, is_xlsx=False, filename=filename)


PARSER = Parser(NAME, detect, parse)
