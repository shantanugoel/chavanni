"""Universal Chavanni CSV parser for Indian stocks, MFs, SGB, EPF, PPF, and opening lots."""

from __future__ import annotations

import re
from datetime import date

from chavanni.core.export_format import (
    LEDGER_CSV_SPREADSHEET_MESSAGE,
    looks_like_exported_ledger_csv,
)
from chavanni.core.ingest.file_guidance import decode_csv_text, decode_marked_utf8
from chavanni.core.ingest.models import (
    MAX_FIELD_CHARS,
    IngestionError,
    ParsedStatement,
)
from chavanni.core.ingest.parsers.csv_guard import (
    normalize_heading_cells,
    read_csv_strict,
    validate_csv_rows,
)
from chavanni.core.ingest.parsers.interface import Detection, Parser
from chavanni.core.ingest.statement_schema import (
    ALLOWED_EVENT_KEYS,
    ALLOWED_EVENT_TYPES,
    ALLOWED_KINDS,
    DECIMAL_EVENT_FIELDS,
    build_parsed_statement,
)

PARSER_VERSION = "chavanni-csv-v7"

_DECIMAL_COMMA_RE = re.compile(r"^-?\d+,(?:\d{1,2}|\d{4,})$")
# How a spreadsheet shortens a long number: 1208160012345678 becomes 1.20816E+15.
_SHORTENED_NUMBER_RE = re.compile(r"^\d(?:\.\d+)?E\+\d+$", re.IGNORECASE)


def _decode(data: bytes) -> tuple[str, str]:
    """The text and its encoding: UTF-8, or what Excel's other "Save as" choices write."""
    if (marked := decode_marked_utf8(data)) is not None:
        return marked, "utf-8"
    try:
        return data.decode("utf-8-sig", errors="strict"), "utf-8"
    except UnicodeDecodeError:
        pass
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data[:400]:
        return decode_csv_text(data), "utf-16"
    try:
        return data.decode("cp1252", errors="strict"), "cp1252"
    except UnicodeDecodeError as exc:
        raise IngestionError("Chavanni CSV is not valid UTF-8 text.") from exc


def _heading_delimiter(text: str) -> str:
    heading = next((line for line in text.splitlines() if line.strip()), "")
    for delimiter in (";", "\t"):
        if "trade_date" in {cell.strip(' "').lower() for cell in heading.split(delimiter)}:
            return delimiter
    return ","


def _check_spreadsheet_changes(row: dict[str, str], row_num: int) -> None:
    """Refuse the values a spreadsheet changes on its own, and say how to keep them."""
    for field_name in ("trade_date", "original_acq_date", "dividend_tax_date", "vest_date"):
        value = row.get(field_name) or ""
        if not value:
            continue
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise IngestionError(
                f"Chavanni CSV line {row_num}: {field_name} is \"{value[:40]}\", but dates must "
                "look like 2024-06-15 (year-month-day). Spreadsheets change dates when they open "
                "a CSV: format the column as Text, correct the dates and save again."
            ) from exc
    for field_name in DECIMAL_EVENT_FIELDS:
        value = row.get(field_name) or ""
        if _DECIMAL_COMMA_RE.match(value):
            raise IngestionError(
                f"Chavanni CSV line {row_num}: {field_name} is \"{value[:40]}\". Use a dot for "
                f"decimals: {value[:40].replace(',', '.')}"
            )
    for field_name in ("account", "pran", "fd_reference"):
        value = row.get(field_name) or ""
        if _SHORTENED_NUMBER_RE.match(value):
            raise IngestionError(
                f"Chavanni CSV line {row_num}: {field_name} is \"{value[:40]}\". A spreadsheet "
                "shortened the number. Format the column as Text, enter the full number and save "
                "again."
            )


def parse_chavanni_csv(data: bytes) -> ParsedStatement:
    """Parse universal Chavanni CSV (account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees)."""
    if looks_like_exported_ledger_csv(data):
        raise IngestionError(LEDGER_CSV_SPREADSHEET_MESSAGE)
    text, encoding = _decode(data)
    if "\n" not in text:
        text = text.replace("\r", "\n")
    delimiter = _heading_delimiter(text)
    records = read_csv_strict(text, delimiter, "Chavanni CSV")
    if not records:
        raise IngestionError("Chavanni CSV is empty or missing a header row.")
    raw_header_original = [str(h) for h in records[0].cells]
    if not raw_header_original or not any(h.strip() for h in raw_header_original):
        raise IngestionError("Chavanni CSV is empty or missing a header row.")
    raw_header = normalize_heading_cells(raw_header_original)
    data_records = records[1:]
    fieldnames = [h.strip().lower() for h in raw_header]
    headers = {h for h in fieldnames if h}
    if "format_version" in headers:
        raise IngestionError(LEDGER_CSV_SPREADSHEET_MESSAGE)
    if "trade_date" not in headers:
        raise IngestionError("Chavanni CSV missing required 'trade_date' column.")
    if not (headers & {"name", "ticker", "isin"}):
        raise IngestionError("Chavanni CSV must contain at least one of 'name', 'ticker', or 'isin'.")
    if (encoding != "utf-8" or delimiter != ",") and "event_type" not in headers:
        # Without the usual form only the full template heading tells it from a broker's file.
        raise IngestionError("Chavanni CSV missing the 'event_type' column.")
    strict_columns = {
        idx for idx, name in enumerate(fieldnames) if name in ALLOWED_EVENT_KEYS and name != "name"
    }
    validate_csv_rows(
        raw_header_original,
        data_records,
        label="Chavanni CSV",
        delimiter=delimiter,
        heading_line=records[0].line,
        heading_quote_cells=records[0].unquoted_quotes,
        strict_columns=strict_columns,
    )

    name_columns = {idx for idx, name in enumerate(fieldnames) if name == "name"}
    quoted_name_rows = {
        record.line for record in data_records if name_columns.intersection(record.unquoted_quotes)
    }
    parsed_rows: list[dict[str, str]] = []
    row_numbers: list[int] = []
    for record in data_records:
        row_num = record.line
        cells = record.cells
        if not cells or not any(str(cell).strip() for cell in cells):
            continue
        if len(cells) < len(fieldnames):
            raise IngestionError(
                f"Chavanni CSV line {row_num}: has fewer columns than the header."
            )
        if len(cells) > len(fieldnames):
            raise IngestionError(
                f"Chavanni CSV line {row_num}: has more columns than the header."
            )
        row = {
            fieldnames[idx]: str(cell or "").strip()
            for idx, cell in enumerate(cells)
            if fieldnames[idx]
        }
        if not any(row.values()):
            continue
        for field_name in ("name", "ticker", "account", "institution", "pran"):
            if len(row.get(field_name) or "") > MAX_FIELD_CHARS:
                raise IngestionError(
                    f"Chavanni CSV line {row_num}: {field_name} has more than "
                    f"{MAX_FIELD_CHARS} characters. Correct it and try again."
                )
        _check_spreadsheet_changes(row, row_num)
        parsed_rows.append(row)
        row_numbers.append(row_num)

    statement = build_parsed_statement(
        parsed_rows,
        source_kind="chavanni_csv",
        parser_version=PARSER_VERSION,
        strict_decimal_strings=False,
        row_numbers=row_numbers,
        quoted_name_rows=quoted_name_rows,
        error_prefix=lambda idx, _field: f"Chavanni CSV line {row_numbers[idx]}",
        empty_warning="Chavanni CSV contained no transaction rows.",
        description_prefix="CSV",
    )
    if encoding == "cp1252":
        statement.warnings.append(
            "This file isn't saved as UTF-8, so letters outside English may be wrong. Check the "
            "names, or save it as \"CSV UTF-8 (comma delimited)\" and choose it again."
        )
    return statement


NAME = "chavanni_csv"


def detect(data: bytes, filename: str, source_kind: str | None = None) -> Detection | None:
    if source_kind is not None:
        if source_kind == NAME:
            return Detection(NAME, f"source_kind is '{source_kind}'", 1.0)
        return None
    lower = filename.lower()
    if lower.endswith(".csv") or lower.endswith(".txt"):
        return Detection(NAME, "CSV/text file fallback", 0.2)
    return None


def parse(
    data: bytes,
    filename: str | None = None,
    password: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement:
    return parse_chavanni_csv(data)


PARSER = Parser(NAME, detect, parse)

__all__ = [
    "ALLOWED_EVENT_TYPES",
    "ALLOWED_KINDS",
    "NAME",
    "PARSER",
    "PARSER_VERSION",
    "detect",
    "parse",
    "parse_chavanni_csv",
]
