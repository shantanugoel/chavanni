"""Strict CSV reading and guards for damaged quotation marks."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.status_columns import unicode_words


@dataclass(frozen=True, slots=True)
class CsvRecord:
    line: int
    cells: list[str]


def _check_csv_quotes(text: str, delimiter: str, label: str) -> None:
    """Reject a stray quotation mark inside a field or text after a closing quote."""
    field_start = True
    in_quotes = False
    only_space = True
    line = 1
    quote_line = 1
    index = 0
    size = len(text)
    while index < size:
        ch = text[index]
        if in_quotes:
            if ch == '"':
                if index + 1 < size and text[index + 1] == '"':
                    index += 2
                    continue
                if index + 1 >= size or text[index + 1] in (delimiter, "\n"):
                    in_quotes = False
                    field_start = False
                    index += 1
                    continue
                raise IngestionError(
                    f"{label} line {line}: text after a closing quotation mark. "
                    "Check the quotation marks and try again."
                )
            if ch == "\n":
                line += 1
            index += 1
            continue
        if field_start:
            if ch == '"':
                in_quotes = True
                quote_line = line
                field_start = False
                only_space = False
                index += 1
                continue
            field_start = False
            only_space = ch.isspace()
            if ch == delimiter or ch == "\n":
                if ch == "\n":
                    line += 1
                field_start = True
                only_space = True
            index += 1
            continue
        if ch == delimiter or ch == "\n":
            if ch == "\n":
                line += 1
            field_start = True
            only_space = True
            index += 1
            continue
        if ch == '"':
            if not only_space:
                raise IngestionError(
                    f"{label} line {line}: a stray quotation mark in a cell. "
                    "Check the quotation marks and try again."
                )
            only_space = False
            index += 1
            continue
        if not ch.isspace():
            only_space = False
        index += 1
    if in_quotes:
        raise IngestionError(
            f"{label} line {quote_line}: the quotation mark is not closed. "
            "Check the quotation marks and try again."
        )


def read_csv_strict(text: str, delimiter: str, label: str) -> list[CsvRecord]:
    """Read CSV strictly, reporting a quotation-mark error with its file line."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    _check_csv_quotes(normalized, delimiter, label)
    reader = csv.reader(io.StringIO(normalized, newline=""), delimiter=delimiter, strict=True)
    records: list[CsvRecord] = []
    previous_line = 0
    try:
        for cells in reader:
            start_line = previous_line + 1
            previous_line = reader.line_num
            records.append(CsvRecord(start_line, [str(cell) for cell in cells]))
    except csv.Error as exc:
        line = reader.line_num or previous_line + 1
        raise IngestionError(
            f"{label} line {line}: could not read the CSV ({exc}). "
            "Check the quotation marks and try again."
        ) from exc
    return records


_DATE_HEADING_TOKENS = frozenset({"date", "time", "timestamp", "datetime", "day"})
_NUMBER_HEADING_TOKENS = frozenset(
    {
        "qty", "quantity", "units", "unit", "shares", "share", "price", "rate", "nav",
        "amount", "value", "total", "fees", "fee", "brokerage", "commission", "charges",
        "charge", "stt", "gst", "stamp", "sebi", "dp", "cgst", "sgst", "igst", "cess",
        "id", "no", "number", "ref", "reference", "code",
    }
)
_DATE_RE = re.compile(
    r"^(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:$|[T ])|"
    r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}$|"
    r"\d{1,2}[- /][A-Za-z]{3,9}[- /]\d{2,4}$|"
    r"[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{2,4}$)"
)


def _looks_like_date(text: str) -> bool:
    stripped = text.strip()
    return bool(stripped) and bool(_DATE_RE.match(stripped))


def _looks_like_number(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    cleaned = re.sub(r"^[₹$]\s*", "", stripped).replace(",", "")
    if re.fullmatch(r"\(?[+-]?\d+(?:\.\d+)?\)?", cleaned):
        return True
    return bool(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)%", stripped))


def _heading_kind(heading: object) -> str | None:
    tokens = unicode_words(heading)
    token_set = set(tokens)
    if token_set & _DATE_HEADING_TOKENS:
        return "date"
    if token_set & _NUMBER_HEADING_TOKENS:
        return "number"
    return None


def cell_has_row_like_lines(
    cell: object, heading_cells: Sequence[object], delimiter: str = ","
) -> bool:
    """True when a quoted cell holds a line shaped like a data row with a date or a number."""
    if not isinstance(cell, str) or "\n" not in cell and "\r" not in cell:
        return False
    header = [str(h) if h is not None else "" for h in heading_cells]
    separator_count = len(header) - 1
    if separator_count <= 0:
        return False
    kinds = [_heading_kind(h) for h in header]
    if not any(kinds):
        return False
    text = cell.replace("\r\n", "\n").replace("\r", "\n")
    for line in text.split("\n"):
        if line.count(delimiter) != separator_count:
            continue
        parts = [part.strip() for part in line.split(delimiter)]
        if len(parts) != len(header):
            continue
        for part, kind in zip(parts, kinds, strict=False):
            if not part:
                continue
            if kind == "date" and _looks_like_date(part):
                return True
            if kind == "number" and _looks_like_number(part):
                return True
    return False


def validate_csv_rows(
    heading_cells: Sequence[object],
    rows: Iterable[tuple[int, Sequence[object]]],
    *,
    label: str,
    delimiter: str = ",",
) -> None:
    width = len(heading_cells)
    for line, cells in rows:
        texts = ["" if cell is None else str(cell) for cell in cells]
        if width > 0 and any(cell.strip() for cell in texts[width:]):
            raise IngestionError(
                f"{label} line {line}: this row has more filled cells than the heading row. "
                "Fix the quotation marks or the columns and try again."
            )
        for cell in texts:
            if cell_has_row_like_lines(cell, heading_cells, delimiter):
                raise IngestionError(
                    f"{label} line {line}: a quoted cell spans lines and looks like it "
                    "contains more rows of this table. Fix the quotation marks and try again."
                )


__all__ = [
    "CsvRecord",
    "cell_has_row_like_lines",
    "read_csv_strict",
    "validate_csv_rows",
]
