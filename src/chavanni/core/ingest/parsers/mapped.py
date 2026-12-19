"""Column-mapped import for unknown CSV and XLSX files (issue #40).

One more parser: a table plus a saved or chosen column mapping becomes the same ParsedStatement
as the Chavanni CSV parser. Accounts, preview, duplicates, conflicts, commit, undo, re-read and
the ledger archive are the ordinary pipeline. Nothing here guesses: dates, numbers, words and
instrument names are asked about when unclear.
"""

from __future__ import annotations

import csv
import difflib
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Any, Mapping
from xml.etree import ElementTree as ET

import openpyxl

from chavanni.core.clock import today_ist
from chavanni.core.ingest.accounts import account_key, normalize_reported_account
from chavanni.core.ingest.file_guidance import mask_column_name
from chavanni.core.ingest.models import (
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedStatement,
    compute_dedup_key,
)
from chavanni.core.ingest.parsers.interface import Detection, Parser
from chavanni.core.ledger.models import is_etf_instrument
from chavanni.core.ledger.mutations import (
    check_event_decimal_bounds,
    parse_event_date,
    validate_event_values,
)
from chavanni.core.log_redaction import redact_text

PARSER_VERSION = "column-mapping-v1"
NAME = "column_mapping"
SOURCE_KIND = "column_mapping"
MAX_REPORTED_ERRORS = 20

FIELDS = (
    "date",
    "type",
    "name",
    "isin",
    "ticker",
    "quantity",
    "buy_quantity",
    "sell_quantity",
    "price",
    "amount",
    "fees",
    "stt",
    "transaction_id",
    "account",
)
SINGLE_FIELDS = frozenset(FIELDS) - {"fees"}
ALLOWED_MEANINGS = frozenset({"buy", "sell", "leave_out"})
TYPE_SOURCES = frozenset({"column", "quantity_sign", "buy_sell_columns", "all_purchases"})
MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

COLUMN_HINTS: dict[str, tuple[str, ...]] = {
    "date": ("date", "dt", "day"),
    "type": ("type", "side", "action", "buysell", "transactiontype", "ordertype"),
    "name": (
        "name",
        "stock",
        "scheme",
        "fund",
        "scrip",
        "security",
        "instrument",
        "company",
        "description",
    ),
    "isin": ("isin", "isincode"),
    "ticker": ("ticker", "symbol", "tradingsymbol", "scripcode", "script"),
    "quantity": ("quantity", "qty", "units", "unit", "shares", "share"),
    "price": ("price", "rate", "nav", "avgprice", "averageprice", "tradeprice", "cost"),
    "amount": (
        "amount",
        "amt",
        "value",
        "total",
        "consideration",
        "proceeds",
        "netamount",
        "grossamount",
    ),
    "fees": (
        "fee",
        "fees",
        "brokerage",
        "commission",
        "charges",
        "charge",
        "gst",
        "stamp",
        "stampduty",
        "sebi",
        "turnover",
        "dp",
        "cgst",
        "sgst",
        "igst",
        "cess",
        "expense",
        "expenses",
    ),
    "stt": ("stt", "securitiestransactiontax"),
    "account": ("folio", "account", "accountno", "demat", "clientid", "pan"),
}
_QTY_WORDS = frozenset({"qty", "quantity", "units", "unit", "shares", "share"})
_ID_WORDS = frozenset({"id", "no", "number", "ref", "reference", "code"})

BUY_WORDS = frozenset({"buy", "b", "purchase", "sip", "subscription", "allotment"})
SELL_WORDS = frozenset({"sell", "s", "redemption", "redeem", "sale"})
RESTRICTED_WORD_PARTS = ("switch", "dividend", "bonus", "split")


@dataclass(frozen=True, slots=True)
class MappingParseContext:
    """Context passed by the import pipeline to the mapping parser."""

    conn: sqlite3.Connection | None = None
    mapping: Mapping[str, Any] | None = None
    saved_mapping: bool = False


class MappingQuestionsError(IngestionError):
    """A saved or supplied mapping still has questions or errors to answer."""

    def __init__(
        self,
        missing: list[str],
        *,
        errors: list[str] | None = None,
        error_count: int = 0,
        from_saved: bool = False,
    ) -> None:
        self.missing = list(missing)
        self.errors = list(errors or [])
        self.error_count = int(error_count or len(self.errors))
        self.from_saved = from_saved
        parts: list[str] = []
        if self.errors:
            parts.extend(self.errors)
            rest = self.error_count - len(self.errors)
            if rest > 0:
                parts.append(f"... and {rest} more error{'' if rest == 1 else 's'}.")
        if self.missing:
            parts.append("Column mapping needs answers:")
            parts.extend(f"  - {m}" for m in self.missing)
        super().__init__("\n".join(parts) or "Column mapping needs answers.")


@dataclass(slots=True)
class RawRow:
    row_number: int
    cells: list[str]


@dataclass(slots=True)
class LoadedTable:
    kind: str  # csv | excel
    kind_label: str
    columns: list[str] = field(default_factory=list)
    rows: list[RawRow] = field(default_factory=list)
    header_row: int | None = None
    sheets: list[dict[str, Any]] = field(default_factory=list)
    selected_sheet: str | None = None
    sheet_question: bool = False
    hidden_sheet: bool = False
    formula_notice: str | None = None


class _Errors:
    """Keep the first 20 errors and count the rest (issue #40)."""

    def __init__(self) -> None:
        self.items: list[str] = []
        self.total = 0

    def add(self, message: str) -> None:
        self.total += 1
        if len(self.items) < MAX_REPORTED_ERRORS:
            self.items.append(redact_text(message))

    def extend(self, messages: list[str]) -> None:
        for message in messages:
            self.add(message)


# --------------------------------------------------------------------------------------
# Safe short values and formatting
# --------------------------------------------------------------------------------------


def _short(value: object, limit: int = 40) -> str:
    text = " ".join(str(value if value is not None else "").split())
    text = redact_text(text)
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def _quoted(value: object) -> str:
    return f"'{_short(value)}'"


def _percent_like(value: str) -> bool:
    return bool(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)%", value.strip()))


def _format_date_sample(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def _plain_dec(value: Decimal) -> str:
    if value == 0:
        value = Decimal("0")
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _money_text(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


# --------------------------------------------------------------------------------------
# File reading (CSV encoding/delimiter and XLSX sheets/formulas)
# --------------------------------------------------------------------------------------


def _decode_csv(raw_bytes: bytes) -> str:
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw_bytes.decode("utf-16", errors="strict")
        except UnicodeDecodeError:
            pass
    try:
        return raw_bytes.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        pass
    head = raw_bytes[:400]
    if b"\x00" in head:
        even = head[0:400:2].count(0)
        odd = head[1:400:2].count(0)
        order = ("utf-16-le", "utf-16-be") if even >= odd else ("utf-16-be", "utf-16-le")
        for encoding in order:
            try:
                return raw_bytes.decode(encoding, errors="strict")
            except UnicodeDecodeError:
                continue
    return raw_bytes.decode("latin-1", errors="replace")


def _detect_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:40])
    best: tuple[tuple[int, int, int, int], str] | None = None
    for index, delimiter in enumerate((",", ";", "\t", "|")):
        try:
            rows = list(csv.reader(io.StringIO(sample, newline=""), delimiter=delimiter))
        except csv.Error:
            continue
        widths = [sum(1 for c in r if str(c).strip()) for r in rows if any(str(c).strip() for c in r)]
        if not widths:
            continue
        wide = max(widths)
        common = Counter(widths).most_common(1)[0][1]
        score = (wide, common, sum(1 for w in widths if w >= 2), -index)
        if best is None or score > best[0]:
            best = (score, delimiter)
    return best[1] if best else ","


def _read_csv(raw_bytes: bytes) -> LoadedTable:
    text = _decode_csv(raw_bytes).replace("\r\n", "\n").replace("\r", "\n")
    delimiter = _detect_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    raw_rows: list[RawRow] = []
    previous_line = 0
    try:
        for cells in reader:
            start_line = previous_line + 1
            previous_line = reader.line_num
            raw_rows.append(
                RawRow(
                    row_number=start_line,
                    cells=[str(cell).strip() for cell in cells],
                )
            )
    except csv.Error as exc:
        raise IngestionError(f"Could not read the CSV file: {exc}") from exc
    return _table_from_raw_rows("csv", "CSV file", raw_rows)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xlsx_sheet_info(raw_bytes: bytes) -> list[dict[str, Any]]:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        names = set(zf.namelist())
        rel_map: dict[str, str] = {}
        rels_path = "xl/_rels/workbook.xml.rels"
        if rels_path in names:
            with zf.open(rels_path) as fh:
                for _, elem in ET.iterparse(fh, events=("end",)):
                    if _local(elem.tag) == "Relationship":
                        rid = elem.attrib.get("Id")
                        target = elem.attrib.get("Target")
                        if rid and target:
                            if target.startswith("/"):
                                rel_map[rid] = target.lstrip("/")
                            else:
                                rel_map[rid] = "xl/" + target.lstrip("./")
                    elem.clear()
        sheets: list[dict[str, Any]] = []
        if "xl/workbook.xml" in names:
            with zf.open("xl/workbook.xml") as fh:
                for _, elem in ET.iterparse(fh, events=("end",)):
                    if _local(elem.tag) == "sheet":
                        rid = next(
                            (v for k, v in elem.attrib.items() if k.endswith("}id") or k == "r:id"),
                            None,
                        )
                        name = elem.attrib.get("name", "")
                        state = elem.attrib.get("state", "visible")
                        path = rel_map.get(rid or "", "")
                        if path and path not in names:
                            path = ""
                        sheets.append(
                            {
                                "name": name,
                                "hidden": state in ("hidden", "veryHidden"),
                                "path": path,
                            }
                        )
                    elem.clear()
        if not sheets:
            paths = sorted(
                n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml")
            )
            sheets = [
                {"name": f"Sheet {i + 1}", "hidden": False, "path": path}
                for i, path in enumerate(paths)
            ]
        return sheets


def _formula_without_value(raw_bytes: bytes, sheet_path: str) -> int:
    if not sheet_path:
        return 0
    count = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf, zf.open(sheet_path) as fh:
            for _, elem in ET.iterparse(fh, events=("end",)):
                if _local(elem.tag) != "c":
                    continue
                has_formula = any(_local(ch.tag) == "f" for ch in elem)
                if has_formula:
                    value_cells = [ch for ch in elem if _local(ch.tag) == "v"]
                    has_value = any((ch.text or "").strip() for ch in value_cells)
                    if not has_value:
                        count += 1
                elem.clear()
    except (zipfile.BadZipFile, KeyError, OSError, ET.ParseError):
        return 0
    return count


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.time().isoformat() == "00:00:00":
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value).strip()


def _read_xlsx(raw_bytes: bytes, sheet: str | None) -> LoadedTable:
    try:
        sheet_info = _xlsx_sheet_info(raw_bytes)
    except (zipfile.BadZipFile, KeyError, OSError, ET.ParseError) as exc:
        raise IngestionError(f"Could not read the Excel file: {exc}") from exc
    public_sheets = [{"name": s["name"], "hidden": bool(s["hidden"])} for s in sheet_info]
    if len(sheet_info) > 1 and not sheet:
        return LoadedTable(
            kind="excel",
            kind_label="Excel workbook",
            sheets=public_sheets,
            sheet_question=True,
        )
    chosen = sheet or (sheet_info[0]["name"] if sheet_info else "")
    found = next((s for s in sheet_info if s["name"] == chosen), None)
    if found is None:
        raise IngestionError(f"The sheet {_quoted(chosen)} was not found in this workbook.")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - damaged workbook gets a plain refusal
        raise IngestionError(f"Could not read the Excel file: {exc}") from exc
    try:
        if chosen not in wb.sheetnames:
            raise IngestionError(f"The sheet {_quoted(chosen)} was not found in this workbook.")
        ws = wb[chosen]
        if hasattr(ws, "reset_dimensions"):
            ws.reset_dimensions()
        raw_rows: list[RawRow] = []
        last_nonempty = 0
        for row_number, values in enumerate(ws.iter_rows(values_only=True), start=1):
            cells = [_cell_text(v) for v in values]
            if any(c.strip() for c in cells):
                last_nonempty = row_number
            raw_rows.append(RawRow(row_number=row_number, cells=cells))
        # Keep trailing blank rows the sheet actually holds (they are shown as left out), but
        # don't let styled empty rows beyond the used range grow forever.
        trailing = len(raw_rows) - last_nonempty
        raw_rows = raw_rows[: last_nonempty] if trailing > 100 else raw_rows
    finally:
        wb.close()
    table = _table_from_raw_rows("excel", "Excel workbook", raw_rows)
    table.sheets = public_sheets
    table.selected_sheet = chosen
    table.hidden_sheet = bool(found["hidden"])
    formula_count = _formula_without_value(raw_bytes, str(found.get("path") or ""))
    if formula_count:
        table.formula_notice = (
            f"This sheet has {formula_count} formula cell"
            f"{'' if formula_count == 1 else 's'} without a saved value; "
            "those cells were read as blank."
        )
    return table


def _looks_like_date_cell(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:$|[T ])", stripped):
        return True
    if re.match(r"^\d{1,2}[./-]\d{1,2}[./-]\d{2,4}$", stripped):
        return True
    return bool(
        re.match(
            r"^\d{1,2}[- /][A-Za-z]{3,9}[- /]\d{2,4}$|^[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{2,4}$",
            stripped,
        )
    )


def _looks_numeric_cell(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    cleaned = re.sub(r"^[₹$]\s*", "", stripped).replace(",", "")
    if re.fullmatch(r"\(?[+-]?\d+(?:\.\d+)?\)?", cleaned):
        return True
    return _percent_like(stripped)


def _header_score(row: RawRow) -> int | None:
    nonempty = [c.strip() for c in row.cells if c.strip()]
    if len(nonempty) < 2:
        return None
    text_cells = 0
    keyword_cells = 0
    numeric = 0
    for cell in nonempty:
        if not any(ch.isalpha() for ch in cell):
            numeric += 1
            continue
        if _looks_like_date_cell(cell) or _looks_numeric_cell(cell):
            numeric += 1
            continue
        text_cells += 1
        low = cell.casefold()
        tokens = re.findall(r"[a-z0-9]+", low)
        joined = "".join(tokens)
        keywords = {
            "date",
            "type",
            "name",
            "isin",
            "ticker",
            "symbol",
            "quantity",
            "qty",
            "units",
            "price",
            "rate",
            "nav",
            "amount",
            "value",
            "fees",
            "fee",
            "brokerage",
            "charges",
            "stt",
            "folio",
            "account",
            "scheme",
            "fund",
            "stock",
            "trade",
            "transaction",
            "order",
            "id",
            "total",
            "gst",
            "stamp",
        }
        if set(tokens) & keywords or joined in ("buysell", "transactiontype", "ordertype"):
            keyword_cells += 1
    if text_cells == 0:
        return None
    score = keyword_cells * 5 + text_cells * 2 - numeric * 3
    return score if score > 0 else None


def _unique_columns(header: RawRow, width: int) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for index in range(width):
        raw = header.cells[index] if index < len(header.cells) else ""
        base = mask_column_name(raw) if raw.strip() else f"Column {index + 1}"
        if len(base) > 120:
            base = base[:117] + "..."
        candidate = base or f"Column {index + 1}"
        if candidate.casefold() in seen:
            n = 2
            while f"{candidate} ({n})".casefold() in seen:
                n += 1
            candidate = f"{candidate} ({n})"
        seen.add(candidate.casefold())
        names.append(candidate)
    return names


def _table_from_raw_rows(kind: str, label: str, raw_rows: list[RawRow]) -> LoadedTable:
    best_index: int | None = None
    best_score: int | None = None
    for idx, row in enumerate(raw_rows[:100]):
        score = _header_score(row)
        if score is None:
            continue
        if best_score is None or score > best_score:
            best_score = score
            best_index = idx
    if best_index is None:
        return LoadedTable(kind=kind, kind_label=label)
    header = raw_rows[best_index]
    data_rows = raw_rows[best_index + 1 :]
    width = max(
        len(header.cells),
        max((len(r.cells) for r in data_rows), default=0),
    )
    if width <= 0:
        return LoadedTable(kind=kind, kind_label=label)
    columns = _unique_columns(header, width)
    padded_rows: list[RawRow] = []
    for row in data_rows:
        cells = list(row.cells) + [""] * max(0, width - len(row.cells))
        if len(cells) > width:
            cells = cells[:width]
        padded_rows.append(RawRow(row_number=row.row_number, cells=cells))
    return LoadedTable(
        kind=kind,
        kind_label=label,
        columns=columns,
        rows=padded_rows,
        header_row=header.row_number,
    )


def load_table(raw_bytes: bytes, filename: str, sheet: str | None = None) -> LoadedTable:
    lower = (filename or "").lower()
    head = raw_bytes[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"%PDF-") or lower.endswith(".pdf"):
        raise IngestionError("Only CSV and Excel files can be matched by columns.")
    if head.startswith(b"\xd0\xcf\x11\xe0") or lower.endswith(".xls"):
        raise IngestionError(
            "Legacy .xls format is not supported directly. Please download/save as .xlsx or .csv."
        )
    if head.startswith(b"PK\x03\x04") or lower.endswith(".xlsx"):
        return _read_xlsx(raw_bytes, sheet)
    if lower.endswith((".csv", ".txt")) or any(
        sep in raw_bytes[:4096] for sep in (b",", b"\t", b";")
    ):
        return _read_csv(raw_bytes)
    raise IngestionError("Only CSV and Excel files can be matched by columns.")


# --------------------------------------------------------------------------------------
# Number and date parsing
# --------------------------------------------------------------------------------------


class InvalidNumber(ValueError):
    pass


class AmbiguousNumber(ValueError):
    pass


_GROUPING_WESTERN = re.compile(r"^[0-9]{1,3}(?:,[0-9]{3})+$")
_GROUPING_INDIAN = re.compile(r"^[0-9]{1,3}(?:,[0-9]{2})*,[0-9]{3}$")


def _valid_comma_grouping(text: str) -> bool:
    return bool(_GROUPING_WESTERN.fullmatch(text) or _GROUPING_INDIAN.fullmatch(text))


def parse_mapped_number(raw: object) -> Decimal:
    """Parse one cell's number: Indian/western grouping, ₹, brackets or minus; refuse ambiguity."""
    text = str(raw if raw is not None else "").strip()
    text = text.replace("\u00a0", " ").replace("\u2212", "-")
    if not text:
        raise InvalidNumber("blank")
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    # Rupee sign or Rs./INR before or after the number (also around a sign).
    text = re.sub(r"^(?:₹|rs\.?|inr)\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*(?:₹|rs\.?|inr)$", "", text, flags=re.IGNORECASE)
    text = text.strip()
    if text.startswith("+"):
        text = text[1:].strip()
    elif text.startswith("-"):
        if negative:
            raise InvalidNumber("bad sign")
        negative = True
        text = text[1:].strip()
    text = re.sub(r"^(?:₹|rs\.?|inr)\s*", "", text, flags=re.IGNORECASE)
    text = text.strip()
    if not text or " " in text or any(ch.isspace() for ch in text):
        raise InvalidNumber("not a number")
    if not re.fullmatch(r"[0-9.,]+", text):
        raise InvalidNumber("not a number")
    if not any(ch.isdigit() for ch in text):
        raise InvalidNumber("not a number")
    commas = text.count(",")
    dots = text.count(".")
    if dots > 1:
        raise AmbiguousNumber("can be read in two ways")
    if commas and dots:
        comma_pos = [i for i, ch in enumerate(text) if ch == ","]
        dot_pos = text.index(".")
        if any(pos > dot_pos for pos in comma_pos):
            # 1.234,56 is a European decimal/comma form, not Indian or western.
            raise AmbiguousNumber("can be read in two ways")
        int_part, frac_part = text.split(".", 1)
        if not frac_part.isdigit() or not int_part:
            raise InvalidNumber("not a number")
        if not _valid_comma_grouping(int_part):
            raise AmbiguousNumber("can be read in two ways")
        digits = int_part.replace(",", "") + "." + frac_part
    elif commas:
        if not _valid_comma_grouping(text):
            # 1,23 looks like a decimal comma or malformed grouping: cannot be read safely.
            raise AmbiguousNumber("can be read in two ways")
        digits = text.replace(",", "")
    elif dots:
        if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
            raise InvalidNumber("not a number")
        digits = text
    else:
        if not text.isdigit():
            raise InvalidNumber("not a number")
        digits = text
    try:
        value = Decimal(digits)
    except InvalidOperation as exc:
        raise InvalidNumber("not a number") from exc
    if not value.is_finite():
        raise InvalidNumber("not a number")
    if negative and value != 0:
        value = -value
    return value


@dataclass(frozen=True, slots=True)
class _DateCell:
    raw: str
    kind: str  # fixed | numeric | invalid
    dmy: date | None = None
    mdy: date | None = None
    error: str | None = None


def _expand_two_digit_year(year_text: str) -> int:
    year = int(year_text)
    if len(year_text) == 2:
        return 1900 + year if year >= 70 else 2000 + year
    return year


def _classify_date(raw: object) -> _DateCell:
    text = str(raw if raw is not None else "").strip()
    if not text:
        return _DateCell("", "empty")
    # Strip a time part from a timestamp but keep date evidence.
    candidate = text
    if re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}[T ]", candidate):
        candidate = candidate[:10] if candidate[4] in "-/" else candidate.split("T", 1)[0]
    elif re.match(r"^\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\s+\d{1,2}:\d{2}", candidate):
        candidate = candidate.split()[0]
    iso = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", candidate)
    if iso:
        try:
            day = date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return _DateCell(text, "invalid", error="isn't a date we can read")
        return _DateCell(text, "fixed", dmy=day, mdy=day)
    numeric = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{2}|\d{4})$", candidate)
    if numeric:
        a, b = int(numeric.group(1)), int(numeric.group(2))
        year = _expand_two_digit_year(numeric.group(3))
        dmy_date: date | None = None
        mdy_date: date | None = None
        try:
            dmy_date = date(year, b, a)
        except ValueError:
            pass
        try:
            mdy_date = date(year, a, b)
        except ValueError:
            pass
        if dmy_date is None and mdy_date is None:
            return _DateCell(text, "invalid", error="isn't a date we can read")
        return _DateCell(text, "numeric", dmy=dmy_date, mdy=mdy_date)
    # Month names: 10 Apr 2026, 10-Apr-26, Apr 10, 2026, 10 April 2026.
    cleaned = re.sub(r"\s+", " ", text.replace(",", " ")).strip()
    formats = (
        "%d %b %Y",
        "%d %b %y",
        "%d %B %Y",
        "%d %B %y",
        "%d-%b-%Y",
        "%d-%b-%y",
        "%d-%B-%Y",
        "%d-%B-%y",
        "%d/%b/%Y",
        "%d/%b/%y",
        "%b %d %Y",
        "%b %d %y",
        "%B %d %Y",
        "%B %d %y",
        "%d %b",
        "%d %B",
    )
    for fmt in formats:
        try:
            parsed = datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
        if "%Y" not in fmt and "%y" not in fmt:
            # A date with no year is ambiguous: ask/refuse rather than invent one.
            return _DateCell(text, "invalid", error="has no year")
        d = parsed.date()
        return _DateCell(text, "fixed", dmy=d, mdy=d)
    return _DateCell(text, "invalid", error="isn't a date we can read")


def _date_for_order(cell: _DateCell, order: str | None) -> date | None:
    if cell.kind == "fixed":
        return cell.dmy
    if cell.kind != "numeric":
        return None
    if order == "dmy":
        return cell.dmy
    if order == "mdy":
        return cell.mdy
    return None


# --------------------------------------------------------------------------------------
# Field suggestions and mapping normalization
# --------------------------------------------------------------------------------------


def _suggest_field(name: str) -> str:
    words = re.findall(r"[a-z0-9]+", name.casefold())
    tokens = [w for w in words if w]
    joined = "".join(tokens)
    token_set = set(tokens)
    if not tokens:
        return "ignore"
    if (
        "pran" in token_set
        or "nps" in token_set
        or any(t in token_set for t in ("pension", "asset_class", "nps_tier", "voluntary_amount", "nps_charge", "nps_scheme_change"))
        or joined in ("schemecode", "changeid", "npschangeid", "npscharge", "npsschemechange", "voluntaryamount")
    ):
        return "ignore"
    if "isin" in tokens or joined.startswith("isin"):
        return "isin"
    if (
        ("stt" in tokens or "securitiestransactiontax" in joined)
    ):
        return "stt"
    if any(t in _ID_WORDS for t in tokens) and any(
        t in ("trade", "txn", "transaction", "order", "ref", "reference") for t in tokens
    ):
        return "transaction_id"
    if ("buy" in token_set or "purchase" in token_set) and token_set & _QTY_WORDS:
        return "buy_quantity"
    if ("sell" in token_set or "sale" in token_set or "redemption" in token_set) and (
        token_set & _QTY_WORDS
    ):
        return "sell_quantity"
    if token_set & _QTY_WORDS:
        return "quantity"
    if any(t in token_set for t in COLUMN_HINTS["fees"]):
        return "fees"
    if any(t in token_set for t in ("amount", "amt", "value", "total", "consideration", "proceeds")):
        return "amount"
    if any(t in token_set for t in ("price", "rate", "nav", "avgprice", "averageprice", "tradeprice")):
        return "price"
    if any(t in token_set for t in ("date", "dt", "day")):
        return "date"
    if any(t in token_set for t in COLUMN_HINTS["type"]) or joined in (
        "buysell",
        "transactiontype",
        "ordertype",
    ):
        return "type"
    if any(t in token_set for t in COLUMN_HINTS["ticker"]):
        return "ticker"
    if any(t in token_set for t in COLUMN_HINTS["account"]):
        return "account"
    if any(t in token_set for t in COLUMN_HINTS["name"]):
        return "name"
    if any(t in token_set for t in ("cost", "average")):
        return "price"
    return "ignore"


def _suggest_fields(columns: list[str]) -> list[str]:
    fields: list[str] = []
    used: set[str] = set()
    for name in columns:
        field_name = _suggest_field(name)
        if field_name == "fees":
            fields.append(field_name)
            continue
        if field_name in SINGLE_FIELDS and field_name in used:
            fields.append("ignore")
            continue
        if field_name != "ignore":
            used.add(field_name)
        fields.append(field_name)
    return fields


def _mapping_signature(file_kind: str, columns: list[str]) -> str:
    normalized = [" ".join(str(c).split()).casefold() for c in columns]
    payload = file_kind + "\n" + "\x1f".join(normalized)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _saved_payload(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    try:
        payload = json.loads(str(row["mapping_json"]))
    except (json.JSONDecodeError, TypeError, KeyError):
        return None
    return payload if isinstance(payload, dict) else None


def find_saved_mapping(
    conn: sqlite3.Connection, file_kind: str, columns: list[str]
) -> sqlite3.Row | None:
    signature = _mapping_signature(file_kind, columns)
    try:
        return conn.execute(
            """
            SELECT cm.*, f.filename
            FROM column_mappings cm
            JOIN import_files f ON f.id = cm.import_file_id
            WHERE cm.signature = ? AND f.status = 'committed'
            ORDER BY cm.id DESC LIMIT 1
            """,
            (signature,),
        ).fetchone()
    except sqlite3.Error:
        return None


def list_saved_mappings(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            """
            SELECT cm.id, cm.import_file_id, cm.file_kind, cm.signature, cm.mapping_json,
                   cm.created_at
            FROM column_mappings cm
            JOIN import_files f ON f.id = cm.import_file_id
            WHERE f.status = 'committed'
            ORDER BY cm.id DESC
            """
        ).fetchall()
    except sqlite3.Error:
        return []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        sig = str(row["signature"])
        if sig in seen:
            continue
        seen.add(sig)
        payload = _saved_payload(row) or {}
        out.append(
            {
                "id": int(row["id"]),
                "file_kind": str(row["file_kind"]),
                "columns": list(payload.get("columns") or []),
                "kind": payload.get("kind"),
                "created_at": str(row["created_at"]),
            }
        )
    return out


def save_mapping(
    conn: sqlite3.Connection,
    import_file_id: int,
    column_mapping: Mapping[str, Any],
) -> int:
    columns = [str(c) for c in column_mapping.get("columns") or []]
    file_kind = str(column_mapping.get("file_kind") or "csv")
    payload = {
        key: value
        for key, value in column_mapping.items()
        if not str(key).startswith("_") and key != "used_saved_mapping"
    }
    payload["file_kind"] = file_kind
    payload["columns"] = columns
    signature = _mapping_signature(file_kind, columns)
    cur = conn.execute(
        """
        INSERT INTO column_mappings (import_file_id, file_kind, signature, mapping_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            int(import_file_id),
            file_kind,
            signature,
            json.dumps(payload, sort_keys=True),
            datetime.now().astimezone().isoformat(),
        ),
    )
    return int(cur.lastrowid)


def delete_saved_mapping(conn: sqlite3.Connection, mapping_id: int) -> int:
    row = conn.execute(
        "SELECT signature FROM column_mappings WHERE id = ?", (int(mapping_id),)
    ).fetchone()
    if row is None:
        return 0
    cur = conn.execute(
        "DELETE FROM column_mappings WHERE signature = ?", (str(row["signature"]),)
    )
    return int(cur.rowcount or 0)


def _default_mapping(table: LoadedTable) -> dict[str, Any]:
    fields = _suggest_fields(table.columns)
    return {
        "file_kind": table.kind,
        "columns": list(table.columns),
        "fields": fields,
        "sheet": table.selected_sheet,
        "kind": None,
        "account_name": "",
        "date_order": None,
        "type_source": None,
        "words": {},
        "instruments": {},
        "amount_includes_fees": False,
    }


def _merge_mapping(
    table: LoadedTable,
    saved: dict[str, Any] | None,
    supplied: Mapping[str, Any] | None,
    *,
    from_saved: bool = False,
) -> dict[str, Any]:
    base = _default_mapping(table)
    if saved is not None:
        saved_fields = saved.get("fields")
        if (
            isinstance(saved_fields, list)
            and len(saved_fields) == len(table.columns)
            and all(isinstance(f, str) for f in saved_fields)
        ):
            base["fields"] = list(saved_fields)
        for key in (
            "kind",
            "account_name",
            "date_order",
            "type_source",
            "words",
            "instruments",
            "amount_includes_fees",
        ):
            if key in saved:
                value = saved.get(key)
                if isinstance(value, dict):
                    base[key] = dict(value)
                else:
                    base[key] = value
        base["_date_order_from_saved"] = bool(saved.get("date_order")) and from_saved
    else:
        base["_date_order_from_saved"] = False
    if supplied is not None:
        if "fields" in supplied and isinstance(supplied["fields"], list):
            base["fields"] = list(supplied["fields"])
        for key in (
            "kind",
            "account_name",
            "date_order",
            "type_source",
            "words",
            "instruments",
            "amount_includes_fees",
        ):
            if key in supplied:
                value = supplied.get(key)
                if key in ("words", "instruments"):
                    base[key] = dict(value) if isinstance(value, Mapping) else {}
                else:
                    base[key] = value
        base["_date_order_from_saved"] = False
    base["_saved_payload"] = saved
    return base


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _norm_key(text: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text if text is not None else "").casefold())


def _type_word_restricted(word: str) -> bool:
    low = word.casefold().strip()
    return any(part in low for part in RESTRICTED_WORD_PARTS)


def _suggest_word(word: str) -> str | None:
    low = " ".join(word.casefold().split())
    compact = re.sub(r"[^a-z0-9]+", "", low)
    if _type_word_restricted(word):
        return "leave_out"
    if low in BUY_WORDS or compact in BUY_WORDS:
        return "buy"
    if low in SELL_WORDS or compact in SELL_WORDS:
        return "sell"
    return None


# --------------------------------------------------------------------------------------
# Catalogue and instrument choices
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _CatalogueEntry:
    kind: str
    isin: str | None
    amfi_code: str | None
    ticker: str | None
    exchange: str | None
    name: str
    amc: str | None = None
    category: str | None = None
    sub_category: str | None = None
    plan_type: str | None = None
    option_type: str | None = None
    currency: str = "INR"


def _catalogue(conn: sqlite3.Connection | None, file_kind: str | None) -> list[_CatalogueEntry]:
    if conn is None:
        return []
    if file_kind == "mutual_fund":
        kinds = ("mutual_fund",)
    elif file_kind == "shares_etf":
        kinds = ("equity", "etf")
    else:
        kinds = ("equity", "etf", "mutual_fund")
    marks = ",".join("?" for _ in kinds)
    try:
        rows = conn.execute(
            f"""
            SELECT kind, isin, amfi_code, ticker, exchange, name, amc, category,
                   sub_category, plan_type, option_type, currency
            FROM instruments WHERE kind IN ({marks}) ORDER BY id
            """,
            kinds,
        ).fetchall()
    except sqlite3.Error:
        return []
    return [
        _CatalogueEntry(
            kind=str(r["kind"]),
            isin=(str(r["isin"]).upper() if r["isin"] else None),
            amfi_code=(str(r["amfi_code"]) if r["amfi_code"] else None),
            ticker=(str(r["ticker"]).upper() if r["ticker"] else None),
            exchange=(str(r["exchange"]) if r["exchange"] else None),
            name=str(r["name"]),
            amc=(str(r["amc"]) if r["amc"] else None),
            category=(str(r["category"]) if r["category"] else None),
            sub_category=(str(r["sub_category"]) if r["sub_category"] else None),
            plan_type=(str(r["plan_type"]) if r["plan_type"] else None),
            option_type=(str(r["option_type"]) if r["option_type"] else None),
            currency=str(r["currency"] or "INR"),
        )
        for r in rows
    ]


def _entry_dict(entry: _CatalogueEntry) -> dict[str, Any]:
    return {
        "isin": entry.isin,
        "ticker": entry.ticker,
        "name": entry.name,
        "kind": entry.kind,
        "existing": True,
    }


def _candidates_for(
    key_text: str, catalogue: list[_CatalogueEntry], exact: list[_CatalogueEntry]
) -> list[dict[str, Any]]:
    if exact:
        return [_entry_dict(e) for e in exact[:20]]
    key_norm = _norm_key(key_text)
    key_tokens = set(re.findall(r"[a-z0-9]+", key_text.casefold()))
    if not key_norm:
        return []
    scored: list[tuple[float, _CatalogueEntry]] = []
    for entry in catalogue:
        name_norm = _norm_key(entry.name)
        ticker_norm = _norm_key(entry.ticker or "")
        score = 0.0
        if key_norm and (key_norm in name_norm or name_norm in key_norm):
            score += 0.8
        if key_norm and ticker_norm and (key_norm in ticker_norm or ticker_norm in key_norm):
            score += 0.9
        entry_tokens = set(re.findall(r"[a-z0-9]+", entry.name.casefold()))
        if key_tokens and entry_tokens:
            overlap = len(key_tokens & entry_tokens) / max(len(key_tokens), 1)
            score += overlap * 0.7
        ratio = difflib.SequenceMatcher(None, key_norm, name_norm).ratio()
        score += ratio * 0.4
        if score >= 0.45:
            scored.append((score, entry))
    scored.sort(key=lambda item: (-item[0], item[1].name, item[1].isin or ""))
    return [_entry_dict(e) for _, e in scored[:10]]


def _isin_valid(isin: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin))


def _isin_kind_error(isin: str, file_kind: str) -> str | None:
    if not _isin_valid(isin):
        return "isn't a valid ISIN"
    is_fund_isin = isin.startswith("INF")
    if file_kind == "mutual_fund" and not is_fund_isin:
        return "is not a mutual fund ISIN, but this file is marked as mutual funds"
    if file_kind == "shares_etf" and is_fund_isin:
        return "is a mutual fund ISIN, but this file is marked as shares or ETFs"
    return None


# --------------------------------------------------------------------------------------
# Evaluation (plan + parse)
# --------------------------------------------------------------------------------------


def _nps_notice_for(columns: list[str]) -> str | None:
    hits: list[str] = []
    for name in columns:
        tokens = re.findall(r"[a-z0-9]+", name.casefold())
        joined = "".join(tokens)
        if (
            {"pran", "nps", "pension"} & set(tokens)
            or joined
            in (
                "schemecode",
                "nps_tier",
                "npstier",
                "assetclass",
                "voluntaryamount",
                "npscharge",
                "npsschemechange",
                "changeid",
                "npschangeid",
            )
        ):
            hits.append(name)
    if not hits:
        return None
    return (
        "This file has NPS columns ("
        + ", ".join(hits[:5])
        + (" and others" if len(hits) > 5 else "")
        + "). Column mapping imports shares/ETFs and mutual funds only; it does not offer NPS "
        "contributions or scheme changes. Add those from Holdings → NPS, or use the Chavanni "
        "CSV NPS columns."
    )


def _col_index(fields: list[str], field_name: str) -> list[int]:
    return [i for i, f in enumerate(fields) if f == field_name]


def _cell(row: RawRow, index: int | None) -> str:
    if index is None or index < 0 or index >= len(row.cells):
        return ""
    return row.cells[index].strip()


def _is_total_row(row: RawRow, date_col: int | None) -> str | None:
    nonempty = [c.strip() for c in row.cells if c.strip()]
    if not nonempty:
        return None
    date_text = _cell(row, date_col)
    date_looks_real = bool(date_text) and _classify_date(date_text).kind != "invalid"
    first = nonempty[0].casefold()
    joined = " ".join(nonempty).casefold()
    if date_looks_real:
        return None
    if re.match(r"^(grand\s+)?sub\s*[- ]?total\b", first) or re.match(
        r"^(grand\s+)?sub\s*[- ]?total\b", joined
    ):
        return "Subtotal row"
    if re.match(r"^(grand\s+)?total\b", first) or re.match(r"^(grand\s+)?total\b", joined):
        return "Total row"
    return None


def _resolve_date_order(
    table: LoadedTable,
    rows: list[RawRow],
    date_col: int | None,
    date_heading: str,
    requested: str | None,
    from_saved: bool,
    errors: _Errors,
    date_cache: Mapping[int, _DateCell] | None = None,
) -> tuple[str | None, dict[str, Any], list[str]]:
    missing: list[str] = []
    question: dict[str, Any] = {
        "needed": False,
        "value": None,
        "reason": None,
    }
    if date_col is None:
        return None, question, missing
    evidence: dict[str, list[tuple[RawRow, _DateCell]]] = {"dmy": [], "mdy": []}
    ambiguous_rows: list[tuple[RawRow, _DateCell]] = []
    fixed_rows: list[tuple[RawRow, _DateCell]] = []
    for row in rows:
        raw = _cell(row, date_col)
        if not raw:
            continue
        cell = (
            date_cache.get(row.row_number)
            if date_cache is not None
            else None
        ) or _classify_date(raw)
        if cell.kind == "empty":
            continue
        if cell.kind == "invalid":
            errors.add(
                f"Row {row.row_number}, {date_heading}: {_quoted(raw)} {cell.error or 'isn\'t a date we can read'}."
            )
            continue
        if cell.kind == "fixed":
            fixed_rows.append((row, cell))
        elif cell.dmy is not None and cell.mdy is None:
            evidence["dmy"].append((row, cell))
        elif cell.mdy is not None and cell.dmy is None:
            evidence["mdy"].append((row, cell))
        else:
            ambiguous_rows.append((row, cell))
    if evidence["dmy"] and evidence["mdy"]:
        d_row, d_cell = evidence["dmy"][0]
        m_row, m_cell = evidence["mdy"][0]
        errors.add(
            f"Row {d_row.row_number}, {date_heading}: {_quoted(d_cell.raw)} is day/month/year, "
            f"but Row {m_row.row_number}, {date_heading}: {_quoted(m_cell.raw)} is "
            "month/day/year. Check the date order."
        )
        return None, question, missing
    evidence_order: str | None = None
    evidence_row: tuple[RawRow, _DateCell] | None = None
    if evidence["dmy"]:
        evidence_order = "dmy"
        evidence_row = evidence["dmy"][0]
    elif evidence["mdy"]:
        evidence_order = "mdy"
        evidence_row = evidence["mdy"][0]
    requested_order = requested if requested in ("dmy", "mdy") else None
    if evidence_order is not None:
        if requested_order is not None and requested_order != evidence_order:
            if from_saved:
                question = {
                    "needed": True,
                    "value": None,
                    "reason": (
                        "The saved date order is contradicted by this file; choose the order again."
                    ),
                }
                missing.append(
                    f"Choose the date order for the {date_heading} column: day/month/year or "
                    "month/day/year (the saved order contradicts this file)."
                )
                return None, question, missing
            row0, cell0 = evidence_row or (ambiguous_rows[0] if ambiguous_rows else fixed_rows[0])
            errors.add(
                f"Row {row0.row_number}, {date_heading}: {_quoted(cell0.raw)} doesn't fit the "
                f"chosen {'month/day/year' if requested_order == 'mdy' else 'day/month/year'} "
                "date order."
            )
            return requested_order, question, missing
        # An unambiguous date settles the column, even if the saved order was empty.
        return evidence_order, question, missing
    if requested_order is not None:
        # Validate every numeric date under the chosen order. Keep the question on screen while
        # the file has dates that can be read both ways, so the choice stays changeable.
        if ambiguous_rows:
            question = {"needed": True, "value": requested_order, "reason": None}
        for row, cell in ambiguous_rows:
            if cell.dmy is None and requested_order == "dmy":
                errors.add(
                    f"Row {row.row_number}, {date_heading}: {_quoted(cell.raw)} isn't a valid "
                    "date in day/month/year order."
                )
            elif cell.mdy is None and requested_order == "mdy":
                errors.add(
                    f"Row {row.row_number}, {date_heading}: {_quoted(cell.raw)} isn't a valid "
                    "date in month/day/year order."
                )
        return requested_order, question, missing
    if ambiguous_rows:
        reason = None
        if from_saved:
            reason = "The saved date order is contradicted by this file; choose the order again."
        question = {"needed": True, "value": None, "reason": reason}
        missing.append(
            f"Choose the date order for the {date_heading} column: day/month/year or month/day/year."
        )
        if reason:
            missing[-1] = (
                f"Choose the date order for the {date_heading} column: day/month/year or "
                "month/day/year (the saved order contradicts this file)."
            )
        return None, question, missing
    return None, question, missing


def _instrument_parsed(
    spec: Mapping[str, Any],
    *,
    file_kind: str,
    catalogue_by_isin: Mapping[str, _CatalogueEntry],
    fallback_name: str,
    fallback_ticker: str,
) -> tuple[ParsedInstrument | None, str | None]:
    isin = str(spec.get("isin") or "").strip().upper()
    if not isin:
        # An instrument already in the catalogue may have no ISIN (for example a ticker-only
        # Chavanni CSV row). A new instrument entered by hand still needs its ISIN.
        if not spec.get("existing"):
            return None, "has no ISIN"
        ticker = str(spec.get("ticker") or fallback_ticker or "").strip().upper() or None
        name = str(spec.get("name") or fallback_name or ticker or "").strip()
        if not name and not ticker:
            return None, "has no ISIN"
        if file_kind == "mutual_fund":
            kind = "mutual_fund"
            exchange = None
        else:
            kind = (
                "etf"
                if is_etf_instrument(kind="equity", name=name, ticker=ticker, isin=None)
                else "equity"
            )
            exchange = "NSE"
        return (
            ParsedInstrument(
                instrument_key=f"{kind.upper()}:{ticker or name.upper()}",
                kind=kind,
                isin=None,
                amfi_code=None,
                ticker=ticker,
                exchange=exchange,
                name=name or ticker or "Instrument",
            ),
            None,
        )
    kind_error = _isin_kind_error(isin, file_kind)
    if kind_error:
        return None, f"{isin!r} {kind_error}"
    existing = catalogue_by_isin.get(isin)
    if existing is not None:
        return (
            ParsedInstrument(
                instrument_key=isin,
                kind=existing.kind,
                isin=existing.isin,
                amfi_code=existing.amfi_code,
                ticker=existing.ticker,
                exchange=existing.exchange,
                name=existing.name,
                amc=existing.amc,
                category=existing.category,
                sub_category=existing.sub_category,
                plan_type=existing.plan_type,
                option_type=existing.option_type,
                currency=existing.currency,
            ),
            None,
        )
    ticker = str(spec.get("ticker") or fallback_ticker or "").strip().upper() or None
    name = str(spec.get("name") or fallback_name or ticker or isin).strip()
    if file_kind == "mutual_fund":
        kind = "mutual_fund"
        exchange = None
    else:
        kind = (
            "etf"
            if is_etf_instrument(kind="equity", name=name, ticker=ticker, isin=isin)
            else "equity"
        )
        exchange = "NSE"
    return (
        ParsedInstrument(
            instrument_key=isin,
            kind=kind,
            isin=isin,
            amfi_code=None,
            ticker=ticker,
            exchange=exchange,
            name=name,
        ),
        None,
    )


def _evaluate(
    conn: sqlite3.Connection | None,
    table: LoadedTable,
    mapping: dict[str, Any],
    *,
    from_saved: bool = False,
    saved_fit: bool = False,
    for_preview: bool = False,
) -> tuple[dict[str, Any], ParsedStatement | None]:
    """Work out questions, errors, sample rows, and (when complete) the ParsedStatement."""
    errors = _Errors()
    missing: list[str] = []
    columns = list(table.columns)
    declared_columns = mapping.get("columns")
    if isinstance(declared_columns, list) and declared_columns and [
        str(c) for c in declared_columns
    ] != columns:
        errors.add(
            "This column mapping was made for different columns. Match the columns again."
        )
    fields_raw = mapping.get("fields")
    fields: list[str] = []
    if not isinstance(fields_raw, list) or len(fields_raw) != len(columns):
        errors.add("The column mapping does not cover every column in this file.")
        fields = ["ignore"] * len(columns)
    else:
        for idx, raw_field in enumerate(fields_raw):
            value = str(raw_field or "").strip().lower()
            if value in ("", "none", "not used", "ignore"):
                value = "ignore"
            if value not in FIELDS and value != "ignore":
                errors.add(f"Column {_quoted(columns[idx])}: unknown meaning.")
                value = "ignore"
            fields.append(value)
    counts = Counter(f for f in fields if f != "ignore")
    for field_name, count in counts.items():
        if field_name in SINGLE_FIELDS and count > 1:
            errors.add(
                f"The {field_name.replace('_', ' ').title()} meaning is given to more than one column."
            )
    col = {name: _col_index(fields, name)[0] if _col_index(fields, name) else None for name in FIELDS}
    fee_cols = _col_index(fields, "fees")
    date_col = col["date"]
    date_heading = columns[date_col] if date_col is not None else "Date"
    type_col = col["type"]
    name_col = col["name"]
    isin_col = col["isin"]
    ticker_col = col["ticker"]
    quantity_col = col["quantity"]
    buy_qty_col = col["buy_quantity"]
    sell_qty_col = col["sell_quantity"]
    price_col = col["price"]
    amount_col = col["amount"]
    stt_col = col["stt"]
    txn_col = col["transaction_id"]
    account_col = col["account"]
    row_total_cache: dict[int, str | None] = {}
    date_cell_cache: dict[int, _DateCell] = {}
    for row in table.rows:
        if not any(str(c).strip() for c in row.cells):
            continue
        row_total_cache[row.row_number] = _is_total_row(row, date_col)
        if date_col is not None:
            raw_date_cache = _cell(row, date_col)
            if raw_date_cache:
                date_cell_cache[row.row_number] = _classify_date(raw_date_cache)

    # Required mappings.
    if date_col is None:
        missing.append("Choose the Date column.")
    if name_col is None and isin_col is None and ticker_col is None:
        missing.append("Choose a Name, ISIN or Ticker column.")
    if price_col is None and amount_col is None:
        missing.append("Choose a Price or Amount column.")
    if not str(mapping.get("account_name") or "").strip():
        missing.append("Enter an account name.")
    requested_kind = str(mapping.get("kind") or "").strip().lower() or None
    if requested_kind not in ("shares_etf", "mutual_fund"):
        missing.append("Choose the kind of holdings in this file: shares or ETFs, or mutual funds.")
        requested_kind = None

    # Type source and quantity columns.
    requested_type_source = str(mapping.get("type_source") or "").strip().lower() or None
    type_source: str | None
    if type_col is not None:
        type_source = "column"
    elif requested_type_source in ("quantity_sign", "buy_sell_columns", "all_purchases"):
        type_source = requested_type_source
    else:
        type_source = None
        missing.append(
            "Choose how to tell a buy from a sell: the sign of the Quantity column, separate "
            "Buy and Sell quantity columns, or that all rows are purchases."
        )
    if type_source == "buy_sell_columns":
        if buy_qty_col is None or sell_qty_col is None:
            missing.append("Choose both a Buy quantity and a Sell quantity column.")
    elif quantity_col is None:
        missing.append("Choose the Quantity column.")

    # Word questions from the type column (before totals/empty rows).
    word_rows: list[tuple[RawRow, str]] = []
    word_counts: Counter[str] = Counter()
    word_display: dict[str, str] = {}
    for row in table.rows:
        if row.row_number not in row_total_cache:
            continue
        if row_total_cache.get(row.row_number) is not None:
            continue
        if type_col is not None:
            raw_word = _cell(row, type_col)
            if raw_word:
                key = " ".join(raw_word.split()).casefold()
                word_counts[key] += 1
                word_display.setdefault(key, " ".join(raw_word.split()))
                word_rows.append((row, key))
    supplied_words_raw = mapping.get("words") if isinstance(mapping.get("words"), Mapping) else {}
    supplied_words: dict[str, tuple[str, Any]] = {}
    for k, v in supplied_words_raw.items():
        nk = " ".join(str(k).split()).casefold()
        supplied_words[nk] = (str(k), v)
    effective_words: dict[str, str] = {}
    word_questions: list[dict[str, Any]] = []
    restricted_present = False
    if type_col is not None:
        for key, count in word_counts.items():
            display = word_display.get(key, key)
            restricted = _type_word_restricted(display)
            suggested = _suggest_word(display)
            if key in supplied_words:
                value = supplied_words[key][1]
                value = str(value).strip().lower() if value is not None else None
                if value not in ALLOWED_MEANINGS:
                    value = None
            else:
                value = suggested
            if restricted:
                restricted_present = True
                if value is not None and value != "leave_out":
                    errors.add(
                        f"Type word {_quoted(display)} can only be left out; add it by hand under "
                        "Holdings → Add transaction or as a corporate action."
                    )
                    value = None
                elif value is None and key not in supplied_words and suggested == "leave_out":
                    value = "leave_out"
            if value is None:
                missing.append(
                    f"Choose what the type word {_quoted(display)} means: Buy, Sell, or leave "
                    "these rows out."
                )
            else:
                effective_words[display] = value
            note = None
            if restricted:
                note = (
                    "Switches, dividends, bonuses and splits can only be left out. Add switches "
                    "and dividends by hand under Holdings → Add transaction, and bonuses or "
                    "splits as corporate actions."
                )
            word_questions.append(
                {
                    "word": display,
                    "count": count,
                    "value": value,
                    "suggested": suggested,
                    "restricted": restricted,
                    "allowed": ["leave_out"] if restricted else ["buy", "sell", "leave_out"],
                    "note": note,
                }
            )
    # Preserve explicit saved assignments for words not present anymore? Only keep present words
    # in the effective mapping that gets saved.
    word_meaning_by_key = {
        key: effective_words.get(word_display.get(key, key))
        for key in word_counts
    }
    # If type column mapped, check effective words for all supplied keys that are present.
    # (Already done above.)

    # Row categories and early left-out counts.
    data_rows = list(table.rows)
    total_counts: dict[str, int] = {}

    def _bump(reason: str, count: int = 1) -> None:
        if count:
            total_counts[reason] = total_counts.get(reason, 0) + count

    active_rows: list[tuple[RawRow, str | None, int | None, int | None]] = []
    # (row, forced_type, quantity_override, buy/sell side quantity)
    for row in data_rows:
        if row.row_number not in row_total_cache:
            _bump("Empty row")
            continue
        total_kind = row_total_cache.get(row.row_number)
        if total_kind is not None:
            _bump(total_kind)
            continue
        if type_col is not None:
            raw_word = _cell(row, type_col)
            if not raw_word:
                errors.add(
                    f"Row {row.row_number}, {columns[type_col]}: the type is blank."
                )
                continue
            key = " ".join(raw_word.split()).casefold()
            meaning = word_meaning_by_key.get(key)
            if meaning is None:
                # Row waits for its word's meaning; no number errors until then.
                continue
            if meaning == "leave_out":
                display = word_display.get(key, raw_word)
                _bump(display)
                continue
            active_rows.append((row, "BUY" if meaning == "buy" else "SELL", None, None))
        else:
            # No type column: type source needed before rows can be read as transactions.
            if type_source is None:
                continue
            active_rows.append((row, None, None, None))

    # Date order resolution uses rows that are not already left out.
    date_rows: list[RawRow] = []
    for row in data_rows:
        if row.row_number not in row_total_cache:
            continue
        if row_total_cache.get(row.row_number) is not None:
            continue
        if type_col is not None:
            raw_word = _cell(row, type_col)
            key = " ".join(raw_word.split()).casefold() if raw_word else ""
            if key and word_meaning_by_key.get(key) == "leave_out":
                continue
        date_rows.append(row)
    requested_order = mapping.get("date_order")
    requested_order = str(requested_order).lower() if requested_order else None
    date_order, date_question, date_missing = _resolve_date_order(
        table,
        date_rows,
        date_col,
        date_heading,
        requested_order,
        bool(mapping.get("_date_order_from_saved")),
        errors,
        date_cell_cache,
    )
    missing.extend(date_missing)
    if not date_question.get("needed"):
        date_question["value"] = date_order

    # Catalogue for instruments.
    catalogue = _catalogue(conn, requested_kind)
    catalogue_by_isin = {e.isin: e for e in catalogue if e.isin}
    by_ticker: dict[str, list[_CatalogueEntry]] = defaultdict(list)
    by_name: dict[str, list[_CatalogueEntry]] = defaultdict(list)
    for entry in catalogue:
        if entry.ticker:
            by_ticker[_norm_key(entry.ticker)].append(entry)
        by_name[_norm_key(entry.name)].append(entry)

    supplied_instruments_raw = (
        mapping.get("instruments") if isinstance(mapping.get("instruments"), Mapping) else {}
    )
    effective_instruments: dict[str, dict[str, Any]] = {}
    for k, v in supplied_instruments_raw.items():
        if isinstance(v, Mapping):
            effective_instruments[str(k)] = dict(v)

    instrument_questions: dict[str, dict[str, Any]] = {}
    parsed_rows: list[dict[str, Any]] = []
    events: list[ParsedEvent] = []
    instruments: dict[str, ParsedInstrument] = {}
    accounts: dict[str, ParsedAccount] = {}
    seen_occ: dict[tuple[str, str], int] = defaultdict(int)
    account_name = str(mapping.get("account_name") or "").strip()
    amount_includes_fees = _as_bool(mapping.get("amount_includes_fees"))

    def _add_instrument_question(
        key: str, source: str, label: str, catalogue_exact: list[_CatalogueEntry]
    ) -> None:
        q = instrument_questions.get(key)
        if q is None:
            q = {
                "key": key,
                "label": label,
                "source": source,
                "count": 0,
                "candidates": _candidates_for(label, catalogue, catalogue_exact),
                "value": None,
            }
            instrument_questions[key] = q
        q["count"] += 1
        value = effective_instruments.get(key)
        if isinstance(value, Mapping) and (value.get("isin") or value.get("existing")):
            q["value"] = dict(value)

    for row, forced_type, _q, _b in active_rows:
        row_number = row.row_number
        # Type from quantity sign or separate columns.
        event_type = forced_type
        qty: Decimal | None = None
        qty_heading = columns[quantity_col] if quantity_col is not None else "Quantity"
        if event_type is None:
            if type_source == "quantity_sign":
                raw_qty = _cell(row, quantity_col)
                if not raw_qty:
                    errors.add(f"Row {row_number}, {qty_heading}: the quantity is blank.")
                    continue
                try:
                    signed_qty = parse_mapped_number(raw_qty)
                except (InvalidNumber, AmbiguousNumber) as exc:
                    msg = (
                        "can be read in two ways"
                        if isinstance(exc, AmbiguousNumber)
                        else "isn't a number"
                    )
                    errors.add(
                        f"Row {row_number}, {qty_heading}: {_quoted(raw_qty)} {msg}."
                    )
                    continue
                if signed_qty == 0:
                    errors.add(
                        f"Row {row_number}, {qty_heading}: the quantity must not be zero."
                    )
                    continue
                event_type = "SELL" if signed_qty < 0 else "BUY"
                qty = abs(signed_qty)
            elif type_source == "buy_sell_columns":
                buy_heading = columns[buy_qty_col] if buy_qty_col is not None else "Buy quantity"
                sell_heading = columns[sell_qty_col] if sell_qty_col is not None else "Sell quantity"
                buy_raw = _cell(row, buy_qty_col)
                sell_raw = _cell(row, sell_qty_col)
                buy_val = Decimal("0")
                sell_val = Decimal("0")
                bad = False
                for raw_val, heading in ((buy_raw, buy_heading), (sell_raw, sell_heading)):
                    if not raw_val:
                        continue
                    try:
                        parsed_val = abs(parse_mapped_number(raw_val))
                    except (InvalidNumber, AmbiguousNumber) as exc:
                        msg = (
                            "can be read in two ways"
                            if isinstance(exc, AmbiguousNumber)
                            else "isn't a number"
                        )
                        errors.add(
                            f"Row {row_number}, {heading}: {_quoted(raw_val)} {msg}."
                        )
                        bad = True
                        continue
                    if heading == buy_heading:
                        buy_val = parsed_val
                    else:
                        sell_val = parsed_val
                if bad:
                    continue
                if buy_val > 0 and sell_val > 0:
                    errors.add(
                        f"Row {row_number}, {buy_heading} and {sell_heading}: fill in the buy "
                        "quantity or the sell quantity, not both."
                    )
                    continue
                if buy_val <= 0 and sell_val <= 0:
                    errors.add(
                        f"Row {row_number}, {buy_heading} and {sell_heading}: both quantities "
                        "are blank."
                    )
                    continue
                if buy_val > 0:
                    event_type = "BUY"
                    qty = buy_val
                else:
                    event_type = "SELL"
                    qty = sell_val
            elif type_source == "all_purchases":
                event_type = "BUY"
            else:
                continue
        if qty is None:
            raw_qty = _cell(row, quantity_col)
            if not raw_qty:
                errors.add(f"Row {row_number}, {qty_heading}: the quantity is blank.")
                continue
            try:
                qty_val = parse_mapped_number(raw_qty)
            except (InvalidNumber, AmbiguousNumber) as exc:
                msg = (
                    "can be read in two ways"
                    if isinstance(exc, AmbiguousNumber)
                    else "isn't a number"
                )
                errors.add(f"Row {row_number}, {qty_heading}: {_quoted(raw_qty)} {msg}.")
                continue
            if qty_val <= 0:
                extra = (
                    " Use the sign of Quantity for sells, or separate Buy and Sell columns."
                    if type_source != "quantity_sign"
                    else ""
                )
                errors.add(
                    f"Row {row_number}, {qty_heading}: the quantity must be greater than zero.{extra}"
                )
                continue
            qty = qty_val

        # Date for this row.
        raw_date = _cell(row, date_col)
        if not raw_date:
            errors.add(f"Row {row_number}, {date_heading}: the date is blank.")
            continue
        date_cell = date_cell_cache.get(row_number) or _classify_date(raw_date)
        trade_date: date | None = None
        if date_cell.kind == "invalid":
            # Already reported when the date column was checked; don't count it twice.
            continue
        if date_cell.kind == "numeric" and date_order is None:
            # Date order still being asked about; don't invent a date.
            continue
        trade_date = _date_for_order(date_cell, date_order)
        if trade_date is None:
            errors.add(
                f"Row {row_number}, {date_heading}: {_quoted(raw_date)} doesn't fit the date order."
            )
            continue
        try:
            trade_date = parse_event_date(trade_date.isoformat(), field_name="trade_date")
        except ValueError as exc:
            errors.add(f"Row {row_number}, {date_heading}: {exc}")
            continue


        # Fees and STT (sum several fee columns).
        fees_total = Decimal("0")
        row_bad = False
        for fee_col in fee_cols:
            raw_fee = _cell(row, fee_col)
            if not raw_fee:
                continue
            try:
                fee_value = abs(parse_mapped_number(raw_fee))
            except (InvalidNumber, AmbiguousNumber) as exc:
                msg = (
                    "can be read in two ways"
                    if isinstance(exc, AmbiguousNumber)
                    else "isn't a number"
                )
                errors.add(
                    f"Row {row_number}, {columns[fee_col]}: {_quoted(raw_fee)} {msg}."
                )
                row_bad = True
                continue
            fees_total += fee_value
        stt_value = Decimal("0")
        if stt_col is not None:
            raw_stt = _cell(row, stt_col)
            if raw_stt:
                try:
                    stt_value = abs(parse_mapped_number(raw_stt))
                except (InvalidNumber, AmbiguousNumber) as exc:
                    msg = (
                        "can be read in two ways"
                        if isinstance(exc, AmbiguousNumber)
                        else "isn't a number"
                    )
                    errors.add(
                        f"Row {row_number}, {columns[stt_col]}: {_quoted(raw_stt)} {msg}."
                    )
                    row_bad = True
        if row_bad:
            continue

        # Price and amount.
        price_heading = columns[price_col] if price_col is not None else "Price"
        amount_heading = columns[amount_col] if amount_col is not None else "Amount"
        price: Decimal | None = None
        amount_value: Decimal | None = None
        if price_col is not None:
            raw_price = _cell(row, price_col)
            if raw_price:
                try:
                    price = abs(parse_mapped_number(raw_price))
                except (InvalidNumber, AmbiguousNumber) as exc:
                    msg = (
                        "can be read in two ways"
                        if isinstance(exc, AmbiguousNumber)
                        else "isn't a number"
                    )
                    errors.add(
                        f"Row {row_number}, {price_heading}: {_quoted(raw_price)} {msg}."
                    )
                    continue
        if amount_col is not None:
            raw_amount = _cell(row, amount_col)
            if raw_amount:
                try:
                    amount_value = abs(parse_mapped_number(raw_amount))
                except (InvalidNumber, AmbiguousNumber) as exc:
                    msg = (
                        "can be read in two ways"
                        if isinstance(exc, AmbiguousNumber)
                        else "isn't a number"
                    )
                    errors.add(
                        f"Row {row_number}, {amount_heading}: {_quoted(raw_amount)} {msg}."
                    )
                    continue
        if price is None and amount_value is None:
            errors.add(
                f"Row {row_number}, {amount_heading}: enter a price or an amount."
            )
            continue
        net_amount: Decimal | None = None
        if amount_value is not None:
            net_amount = amount_value
            if amount_includes_fees and amount_col is not None:
                net_amount = amount_value - fees_total
                if net_amount < 0:
                    errors.add(
                        f"Row {row_number}, {amount_heading}: {_quoted(row.cells[amount_col])} "
                        "is less than the Fees columns."
                    )
                    continue
                net_amount = net_amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if price is not None and net_amount is not None:
            expected = qty * price
            tolerance = qty * Decimal("0.00005") + price * Decimal("0.0005") + Decimal("0.01")
            if abs(expected - net_amount) > tolerance:
                comparison_amount = amount_value if amount_value is not None else net_amount
                fee_note = " after fees" if amount_includes_fees else ""
                errors.add(
                    f"Row {row_number}, {amount_heading}: {_quoted(row.cells[amount_col] if amount_col is not None else comparison_amount)} "
                    f"doesn't match the {qty_heading} column times the {price_heading} column "
                    f"({_plain_dec(qty)} × {_plain_dec(price)} = {_money_text(expected)}){fee_note}."
                )
                continue
            amount_final = net_amount
            price_final = price
        elif price is not None:
            try:
                with localcontext() as ctx:
                    ctx.prec = 60
                    amount_final = check_event_decimal_bounds(
                        "amount", (qty * price).quantize(Decimal("0.01"))
                    )
            except (DecimalException, ValueError) as exc:
                errors.add(f"Row {row_number}, {price_heading}: {exc}")
                continue
            price_final = price
        else:
            assert net_amount is not None
            if qty == 0:
                errors.add(f"Row {row_number}, {qty_heading}: the quantity must be greater than zero.")
                continue
            try:
                with localcontext() as ctx:
                    ctx.prec = 60
                    price_final = check_event_decimal_bounds(
                        "price",
                        (net_amount / qty).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP),
                    )
            except (DecimalException, ValueError) as exc:
                errors.add(f"Row {row_number}, {amount_heading}: {exc}")
                continue
            if price_final == 0 and net_amount > 0:
                errors.add(
                    f"Row {row_number}, {amount_heading}: the price would round to zero; check "
                    "the quantity and amount."
                )
                continue
            amount_final = net_amount
        try:
            validate_event_values(
                event_type or "BUY", qty, price_final, amount_final
            )
        except ValueError as exc:
            errors.add(f"Row {row_number}, {qty_heading}: {exc}")
            continue

        # Instrument resolution.
        instrument: ParsedInstrument | None = None
        row_isin = _cell(row, isin_col).upper() if isin_col is not None else ""
        row_name = _cell(row, name_col) if name_col is not None else ""
        row_ticker = _cell(row, ticker_col).upper() if ticker_col is not None else ""
        if row_isin:
            isin_heading = columns[isin_col] if isin_col is not None else "ISIN"
            kind_error = _isin_kind_error(row_isin, requested_kind or "shares_etf")
            if kind_error:
                errors.add(
                    f"Row {row_number}, {isin_heading}: {_quoted(row_isin)} {kind_error}."
                )
                continue
            existing = catalogue_by_isin.get(row_isin)
            if existing is not None:
                instrument = ParsedInstrument(
                    instrument_key=row_isin,
                    kind=existing.kind,
                    isin=existing.isin,
                    amfi_code=existing.amfi_code,
                    ticker=row_ticker or existing.ticker,
                    exchange=existing.exchange,
                    name=existing.name,
                    amc=existing.amc,
                    category=existing.category,
                    sub_category=existing.sub_category,
                    plan_type=existing.plan_type,
                    option_type=existing.option_type,
                    currency=existing.currency,
                )
            else:
                instrument, err = _instrument_parsed(
                    {"isin": row_isin, "name": row_name, "ticker": row_ticker},
                    file_kind=requested_kind or "shares_etf",
                    catalogue_by_isin=catalogue_by_isin,
                    fallback_name=row_name or row_ticker or row_isin,
                    fallback_ticker=row_ticker,
                )
                if err:
                    errors.add(
                        f"Row {row_number}, {isin_heading}: {_quoted(row_isin)} {err}."
                    )
                    continue
        else:
            # No ISIN in this row: use saved/chosen instruments or exact catalogue matches.
            ticker_key = f"ticker:{_norm_key(row_ticker)}" if row_ticker else None
            name_key = f"name:{_norm_key(row_name)}" if row_name else None
            spec: Mapping[str, Any] | None = None
            matched_key: str | None = None
            for candidate_key in (ticker_key, name_key):
                if candidate_key and candidate_key in effective_instruments:
                    cand_spec = effective_instruments[candidate_key]
                    if isinstance(cand_spec, Mapping) and (
                        cand_spec.get("isin") or cand_spec.get("existing")
                    ):
                        spec = cand_spec
                        matched_key = candidate_key
                        break
            catalogue_exact: list[_CatalogueEntry] = []
            used_source: str | None = None
            used_key: str | None = None
            used_label: str | None = None
            used_exact: list[_CatalogueEntry] = []
            if spec is None:
                # Try exact catalogue matches: ticker first, then name. Before the user picks
                # the file's kind, only offer candidates; never guess the kind from a name.
                if requested_kind is None or saved_fit:
                    # Before a kind is chosen, or for a name the saved mapping does not hold yet,
                    # only offer candidates. A new name is asked, never taken silently.
                    ticker_matches = []
                    name_matches = []
                else:
                    ticker_matches = by_ticker.get(_norm_key(row_ticker), []) if row_ticker else []
                    name_matches = by_name.get(_norm_key(row_name), []) if row_name else []
                chosen_exact: list[_CatalogueEntry] = []
                if len(ticker_matches) >= 1:
                    chosen_exact = ticker_matches
                    used_source = "ticker"
                    used_label = row_ticker
                    used_key = ticker_key
                elif len(name_matches) >= 1:
                    chosen_exact = name_matches
                    used_source = "name"
                    used_label = row_name
                    used_key = name_key
                if len(chosen_exact) == 1:
                    entry = chosen_exact[0]
                    spec = _entry_dict(entry)
                    matched_key = used_key or (ticker_key or name_key)
                    catalogue_exact = chosen_exact
                else:
                    # Ask with candidates (or all exact matches when more than one).
                    if not row_ticker and not row_name:
                        heading = (
                            columns[ticker_col]
                            if ticker_col is not None
                            else (columns[name_col] if name_col is not None else "Name")
                        )
                        errors.add(
                            f"Row {row_number}, {heading}: enter a ticker, name or ISIN."
                        )
                        continue
                    if row_ticker:
                        source, key, label = "ticker", ticker_key or "", row_ticker
                        exact = by_ticker.get(_norm_key(row_ticker), [])
                    else:
                        source, key, label = "name", name_key or "", row_name
                        exact = by_name.get(_norm_key(row_name), [])
                    _add_instrument_question(key, source, label, exact)
                    question = instrument_questions.get(key)
                    if question is not None:
                        qval = question.get("value")
                        if not isinstance(qval, Mapping) or not (
                            qval.get("isin") or qval.get("existing")
                        ):
                            continue
                        spec = qval
                        matched_key = key
                    else:
                        continue
            if spec is None:
                continue
            if matched_key is None:
                matched_key = ticker_key or name_key
            heading = columns[name_col] if name_col is not None else "Name"
            if not row_name and not row_ticker and not spec.get("name"):
                errors.add(
                    f"Row {row_number}, {heading}: enter a name, ticker or ISIN."
                )
                continue
            # Validate chosen spec once per row, with its row number.
            instrument, err = _instrument_parsed(
                spec,
                file_kind=requested_kind or "shares_etf",
                catalogue_by_isin=catalogue_by_isin,
                fallback_name=row_name or str(spec.get("name") or ""),
                fallback_ticker=row_ticker or str(spec.get("ticker") or ""),
            )
            if err:
                errors.add(
                    f"Row {row_number}, {'ISIN' if row_isin or spec.get('isin') else heading}: "
                    f"{err}."
                )
                continue
            if matched_key is not None:
                effective_instruments[matched_key] = {
                    "isin": instrument.isin,
                    "ticker": instrument.ticker,
                    "name": instrument.name,
                    "kind": instrument.kind,
                    **({"existing": True} if instrument.isin is None else {}),
                }
        assert instrument is not None
        # Account for this row.
        row_account = _cell(row, account_col) if account_col is not None else ""
        if requested_kind == "mutual_fund":
            acc_kind = "mf_folio"
            ext_id = row_account or account_name
            institution = account_name or "Mutual Fund"
        else:
            acc_kind = "demat"
            ext_id = row_account or account_name
            institution = account_name or "Broker"
        ext_id = normalize_reported_account(acc_kind, ext_id)
        acc_key = account_key(acc_kind, institution, ext_id)
        if acc_key not in accounts:
            accounts[acc_key] = ParsedAccount(
                account_key=acc_key,
                kind=acc_kind,
                institution=institution,
                external_id=ext_id,
                detected_pan=None,
            )
        if instrument.instrument_key not in instruments:
            instruments[instrument.instrument_key] = instrument
        txn_id = _cell(row, txn_col) if txn_col is not None else ""
        detail: dict[str, Any] = {}
        if stt_value > 0:
            detail["stt"] = str(stt_value)
        if txn_id:
            detail["transaction_id"] = txn_id
        dedup = compute_dedup_key(
            event_type=event_type or "BUY",
            instrument_key=instrument.instrument_key,
            trade_date=trade_date,
            quantity=qty,
            amount=amount_final,
            external_ref=txn_id or None,
        )
        occ = seen_occ[(acc_key, dedup)]
        seen_occ[(acc_key, dedup)] += 1
        event = ParsedEvent(
            account_key=acc_key,
            instrument_key=instrument.instrument_key,
            event_type=event_type or "BUY",
            trade_date=trade_date,
            settle_date=None,
            quantity=qty,
            price=price_final,
            amount=amount_final,
            fees=fees_total,
            dedup_key=dedup,
            occurrence_index=occ,
            detail=detail,
            description=f"Mapped {event_type or 'BUY'} {instrument.name}",
        )
        events.append(event)
        parsed_rows.append(
            {
                "date": _format_date_sample(trade_date),
                "event_type": "Buy" if event.event_type == "BUY" else "Sell",
                "name": instrument.name,
                "quantity": _plain_dec(qty),
                "price": _plain_dec(price_final),
                "amount": _money_text(amount_final),
                "fees": _money_text(fees_total),
                "stt": _money_text(stt_value) if stt_value > 0 else None,
            }
        )

    # Any instrument questions still open (including rows we skipped above with unresolved key).
    # Rows with unresolved keys were counted in _add_instrument_question; add any maps keys not
    # present in current rows? No, only active file rows matter.
    instrument_questions_list: list[dict[str, Any]] = []
    for key, q in instrument_questions.items():
        value = effective_instruments.get(key)
        if isinstance(value, Mapping) and (value.get("isin") or value.get("existing")):
            q["value"] = dict(value)
        else:
            q["value"] = None
            missing.append(
                f"Choose the instrument for {_quoted(q['label'])} or enter its ISIN."
            )
        instrument_questions_list.append(q)
    # Also validate user-supplied instrument answers that were not asked because catalogue matched?
    # They may have overridden an exact match: effective_instruments keys were checked in row loop.
    # Ensure instruments dict includes only those actually used plus those answered? Effective
    # mapping output keeps keys resolved; keep only keys that are relevant to this file's rows or
    # were already there; avoid storing old row-specific junk from a changed column layout.
    relevant_keys = set(instrument_questions.keys())
    # Include resolved catalogue/saved keys used by rows: gather from mapping used per row.
    # We added every resolved matched key to effective_instruments in the row loop.
    # Keep all entries that look like canonical keys from file rows; easiest: prune keys not in
    # effective_instruments values used? We track used_keys below.
    # Build left_out summaries in insertion order.
    left_out: list[dict[str, Any]] = [
        {"reason": reason, "count": count}
        for reason, count in total_counts.items()
        if count
    ]
    total_left = sum(total_counts.values())
    warnings: list[str] = []
    if total_left:
        bits = []
        for reason, count in total_counts.items():
            if not count:
                continue
            bits.append(f"{reason} ({count} row{'' if count == 1 else 's'})")
        warnings.append(
            f"Left out {total_left} row{'' if total_left == 1 else 's'}: {', '.join(bits)}."
        )
    if restricted_present:
        warnings.append(
            "Switches, dividends, bonuses and splits are not imported as transactions. Add "
            "switches and dividends by hand under Holdings → Add transaction, and bonuses or "
            "splits as corporate actions."
        )
    if table.hidden_sheet and table.selected_sheet:
        warnings.append(
            f"The sheet {_quoted(table.selected_sheet)} is hidden in this workbook; it was read "
            "because you chose it."
        )
    if table.formula_notice:
        warnings.append(table.formula_notice)
    nps_notice = _nps_notice_for(columns)
    if nps_notice:
        warnings.append(nps_notice)
    if from_saved:
        warnings.append("Used the saved column mapping for these columns.")

    # Contract effective mapping output.
    output_words: dict[str, str] = {}
    for key in word_counts:
        display = word_display.get(key, key)
        meaning = word_meaning_by_key.get(key)
        if meaning:
            output_words[display] = meaning
    # Keep words for questions only (current file). Remove internal keys.
    output_mapping: dict[str, Any] = {
        "file_kind": table.kind,
        "columns": columns,
        "fields": fields,
        "sheet": table.selected_sheet,
        "kind": requested_kind,
        "account_name": account_name,
        "date_order": date_order,
        "type_source": type_source,
        "words": output_words,
        "instruments": dict(effective_instruments),
        "amount_includes_fees": amount_includes_fees,
    }

    # Add sheet/formula notices and missing kind/other questions.
    plan: dict[str, Any] = {
        "file_kind": table.kind,
        "file_kind_label": table.kind_label,
        "columns": [
            {
                "index": index,
                "name": name,
                "field": fields[index],
                "suggested_field": _suggest_fields(columns)[index],
            }
            for index, name in enumerate(columns)
        ],
        "sheets": table.sheets,
        "selected_sheet": table.selected_sheet,
        "sheet_question": table.sheet_question,
        "hidden_sheet_notice": (
            f"The sheet {_quoted(table.selected_sheet)} is hidden in this workbook; it was read "
            "because you chose it."
            if table.hidden_sheet and table.selected_sheet
            else None
        ),
        "formula_notice": table.formula_notice,
        "nps_notice": nps_notice,
        "mapping": output_mapping,
        "questions": {
            "kind": {
                "needed": requested_kind is None,
                "value": requested_kind,
            },
            "date_order": date_question,
            "type_source": {
                "needed": type_source is None,
                "value": type_source if type_source in TYPE_SOURCES else None,
                "options": ["quantity_sign", "buy_sell_columns", "all_purchases"],
            },
            "words": word_questions,
            "instruments": instrument_questions_list,
        },
        "sample_rows": parsed_rows[:5],
        "left_out": left_out,
        "errors": list(errors.items),
        "error_count": errors.total,
        "missing": list(dict.fromkeys(missing)),
    }
    plan["can_preview"] = (
        not plan["errors"]
        and not plan["missing"]
        and not table.sheet_question
    )

    statement: ParsedStatement | None = None
    if plan["can_preview"]:
        statement = ParsedStatement(
            source_kind=SOURCE_KIND,
            parser_version=PARSER_VERSION,
            accounts=list(accounts.values()),
            instruments=instruments,
            events=events,
            snapshots=[],
            warnings=warnings,
            column_mapping={
                **output_mapping,
                "used_saved_mapping": bool(from_saved),
            },
        )
    plan["warnings"] = warnings
    return plan, statement


def analyze_mapping(
    conn: sqlite3.Connection | None,
    raw_bytes: bytes,
    filename: str,
    *,
    sheet: str | None = None,
    mapping: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect a CSV/XLSX table and return the mapping panel's columns, questions and samples."""
    if not raw_bytes:
        raise IngestionError("Uploaded file is empty.")
    table = load_table(raw_bytes, filename, sheet)
    if table.sheet_question:
        plan = {
            "file_kind": table.kind,
            "file_kind_label": table.kind_label,
            "columns": [],
            "sheets": table.sheets,
            "selected_sheet": None,
            "sheet_question": True,
            "hidden_sheet_notice": None,
            "formula_notice": None,
            "nps_notice": None,
            "mapping": {
                **_default_mapping(table),
                "fields": [],
                "columns": [],
            },
            "questions": {
                "kind": {"needed": True, "value": None},
                "date_order": {"needed": False, "value": None, "reason": None},
                "type_source": {
                    "needed": False,
                    "value": None,
                    "options": ["quantity_sign", "buy_sell_columns", "all_purchases"],
                },
                "words": [],
                "instruments": [],
            },
            "sample_rows": [],
            "left_out": [],
            "errors": [],
            "error_count": 0,
            "missing": ["Choose the sheet to read from this workbook."],
            "can_preview": False,
            "warnings": [],
        }
        return plan
    if not table.columns:
        raise IngestionError(
            "No column headings were found in this file. Add a row of column headings and try again."
        )
    saved_row = find_saved_mapping(conn, table.kind, table.columns) if conn else None
    saved_payload = _saved_payload(saved_row)
    from_saved = mapping is None and saved_payload is not None
    effective = _merge_mapping(
        table,
        saved_payload if mapping is None else None,
        mapping,
        from_saved=from_saved,
    )
    plan, _ = _evaluate(
        conn,
        table,
        effective,
        from_saved=from_saved,
        saved_fit=saved_row is not None,
    )
    if saved_row is not None:
        plan["saved_mapping"] = {
            "id": int(saved_row["id"]),
            "created_at": str(saved_row["created_at"]),
            "file_kind": str(saved_row["file_kind"]),
            "columns": list(table.columns),
            "kind": saved_payload.get("kind") if saved_payload else None,
        }
    else:
        plan["saved_mapping"] = None
    return plan


def parse_mapped(
    conn: sqlite3.Connection | None,
    raw_bytes: bytes,
    filename: str,
    mapping: Mapping[str, Any],
    *,
    from_saved: bool = False,
) -> ParsedStatement:
    """Parse with a complete mapping or refuse with the same missing list the panel shows."""
    if not raw_bytes:
        raise IngestionError("Uploaded file is empty.")
    table = load_table(raw_bytes, filename, str(mapping.get("sheet") or "") or None)
    if table.sheet_question:
        raise MappingQuestionsError(
            ["Choose the sheet to read from this workbook."],
            from_saved=from_saved,
        )
    if not table.columns:
        raise IngestionError(
            "No column headings were found in this file. Add a row of column headings and try again."
        )
    effective = _merge_mapping(table, None, mapping, from_saved=from_saved)
    plan, statement = _evaluate(
        conn,
        table,
        effective,
        from_saved=from_saved,
        saved_fit=False,
        for_preview=True,
    )
    if plan["errors"] or plan["missing"] or not plan["can_preview"] or statement is None:
        raise MappingQuestionsError(
            plan["missing"],
            errors=plan["errors"],
            error_count=plan["error_count"],
            from_saved=from_saved,
        )
    return statement


def parse_with_saved_mapping(
    conn: sqlite3.Connection,
    raw_bytes: bytes,
    filename: str,
) -> ParsedStatement | None:
    """Use the newest saved mapping whose column signature fits this CSV/XLSX file."""
    try:
        table = load_table(raw_bytes, filename)
    except IngestionError:
        return None
    if table.sheet_question or not table.columns:
        return None
    row = find_saved_mapping(conn, table.kind, table.columns)
    if row is None:
        return None
    payload = _saved_payload(row)
    if payload is None:
        return None
    effective = _merge_mapping(table, payload, None, from_saved=True)
    plan, statement = _evaluate(
        conn,
        table,
        effective,
        from_saved=True,
        saved_fit=True,
        for_preview=True,
    )
    if plan["errors"] or plan["missing"] or not plan["can_preview"] or statement is None:
        raise MappingQuestionsError(
            plan["missing"],
            errors=plan["errors"],
            error_count=plan["error_count"],
            from_saved=True,
        )
    return statement


def parse(
    data: bytes,
    filename: str | None = None,
    password: str | None = None,
    source_kind: str | None = None,
    *,
    context: MappingParseContext | None = None,
) -> ParsedStatement:
    if context is None or context.mapping is None:
        raise IngestionError(
            "A column mapping is needed to read this file. In the Inbox, choose "
            '"Match the columns yourself".'
        )
    return parse_mapped(
        context.conn,
        data,
        filename or "upload.csv",
        context.mapping,
        from_saved=bool(context.saved_mapping),
    )


def detect(
    data: bytes, filename: str, source_kind: str | None = None
) -> Detection | None:
    if source_kind == NAME or source_kind == SOURCE_KIND:
        return Detection(NAME, f"source_kind is '{source_kind}'", 1.0)
    return None


PARSER = Parser(NAME, detect, parse)


__all__ = [
    "FIELDS",
    "NAME",
    "PARSER",
    "PARSER_VERSION",
    "SOURCE_KIND",
    "MappingParseContext",
    "MappingQuestionsError",
    "analyze_mapping",
    "delete_saved_mapping",
    "find_saved_mapping",
    "list_saved_mappings",
    "load_table",
    "parse_mapped",
    "parse_with_saved_mapping",
    "save_mapping",
]
