"""Safe CSV reading and guards for damaged quotation marks."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.status_columns import unicode_words

_CSV_FIX_HELP = (
    "Open the file in Excel or LibreOffice, check that line, and save it as CSV or XLSX."
)
_EXCEL_TEXT_RE = re.compile(r'^="((?:[^"]|"")*)"$', re.DOTALL)


@dataclass(frozen=True, slots=True)
class CsvRecord:
    line: int
    cells: list[str]


def _unwrap_excel_text(cell: str) -> str | None:
    """Excel's text cell form such as ="1001"; None when it is not a closed text formula."""
    match = _EXCEL_TEXT_RE.fullmatch(cell.strip())
    if match is None:
        return None
    return match.group(1).replace('""', '"')


def _parse_csv(text: str, delimiter: str, label: str) -> list[CsvRecord]:
    """Read CSV with narrow leniency: literal mid-cell quotes and spaces after a closing quote.

    A quote at the start of a cell opens a quoted cell. Text after its closing quote (apart from
    spaces before the next separator or line end), an unclosed quote at the end of a cell, and an
    extra quote at the start of a cell are refused with the file line and what to do.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    size = len(normalized)
    index = 0
    line = 1
    records: list[CsvRecord] = []

    def stray(cell_line: int) -> IngestionError:
        return IngestionError(
            f"{label} line {cell_line}: a stray quotation mark in a cell. {_CSV_FIX_HELP}"
        )

    while index < size:
        record_line = line
        cells: list[str] = []
        while True:
            cell_line = line
            if index < size and normalized[index] == '"':
                quote_line = line
                index += 1
                buf: list[str] = []
                closed = False
                while index < size:
                    ch = normalized[index]
                    if ch == '"':
                        if index + 1 < size and normalized[index + 1] == '"':
                            buf.append('"')
                            index += 2
                            continue
                        look = index + 1
                        while look < size and normalized[look] in (" ", "\t"):
                            look += 1
                        if look >= size or normalized[look] in (delimiter, "\n"):
                            index = look
                            closed = True
                            break
                        raise IngestionError(
                            f"{label} line {line}: text after a closing quotation mark. "
                            f"{_CSV_FIX_HELP}"
                        )
                    if ch == "\n":
                        buf.append("\n")
                        line += 1
                        index += 1
                        continue
                    buf.append(ch)
                    index += 1
                if not closed:
                    raise IngestionError(
                        f"{label} line {quote_line}: the quotation mark is not closed. "
                        f"{_CSV_FIX_HELP}"
                    )
                cell = "".join(buf)
                unwrapped = _unwrap_excel_text(cell)
                if unwrapped is not None:
                    cell = unwrapped
                cells.append(cell)
            else:
                excel_cell = normalized.startswith('="', index)
                buf = []
                while index < size and normalized[index] not in (delimiter, "\n"):
                    ch = normalized[index]
                    if ch == '"':
                        before = "".join(buf)
                        if not before.strip():
                            raise stray(line)
                        if not excel_cell:
                            look = index + 1
                            while look < size and normalized[look] in (" ", "\t"):
                                look += 1
                            if look >= size or normalized[look] in (delimiter, "\n"):
                                # A quote at the end of an unquoted cell is an opening or closing
                                # quote mistake, never certain literal text.
                                raise stray(line)
                        buf.append('"')
                        index += 1
                        continue
                    buf.append(ch)
                    index += 1
                cell = "".join(buf)
                if excel_cell:
                    unwrapped = _unwrap_excel_text(cell)
                    if unwrapped is None:
                        raise IngestionError(
                            f"{label} line {cell_line}: the quotation mark is not closed. "
                            f"{_CSV_FIX_HELP}"
                        )
                    cell = unwrapped
                cells.append(cell)

            if index < size and normalized[index] == delimiter:
                index += 1
                continue
            if index < size and normalized[index] == "\n":
                index += 1
                line += 1
            break
        records.append(CsvRecord(record_line, cells))
    return records


def read_csv_strict(text: str, delimiter: str, label: str) -> list[CsvRecord]:
    """Read CSV safely, reporting a quotation-mark error with its file line."""
    return _parse_csv(text, delimiter, label)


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
_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{10}$")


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


def _row_like_line_offsets(
    cell: object, heading_cells: Sequence[object], delimiter: str = ","
) -> list[int]:
    """Offsets of lines inside a quoted cell shaped like a data row of this table."""
    if not isinstance(cell, str) or ("\n" not in cell and "\r" not in cell):
        return []
    header = [str(h) if h is not None else "" for h in heading_cells]
    if len(header) < 2:
        return []
    kinds = [_heading_kind(h) for h in header]
    if not any(kinds):
        return []
    text = cell.replace("\r\n", "\n").replace("\r", "\n")
    offsets: list[int] = []
    for offset, text_line in enumerate(text.split("\n")):
        if not text_line.strip():
            continue
        parts = [part.strip() for part in text_line.split(delimiter)]
        if len(parts) < 2 or sum(1 for part in parts if part) < 2:
            continue
        matched = False
        for part, kind in zip(parts, kinds, strict=False):
            if not part:
                continue
            if (
                _PAN_RE.match(part)
                or _ISIN_RE.match(part)
                or (kind == "date" and _looks_like_date(part))
                or (kind == "number" and _looks_like_number(part))
                or _looks_like_date(part)
            ):
                matched = True
                break
        if matched:
            offsets.append(offset)
    return offsets


def cell_has_row_like_lines(
    cell: object, heading_cells: Sequence[object], delimiter: str = ","
) -> bool:
    """True when a quoted cell holds a line shaped like a data row with a date or a number."""
    return bool(_row_like_line_offsets(cell, heading_cells, delimiter))


def validate_csv_rows(
    heading_cells: Sequence[object],
    rows: Iterable[tuple[int, Sequence[object]]],
    *,
    label: str,
    delimiter: str = ",",
    heading_line: int | None = None,
) -> None:
    width = len(heading_cells)
    if heading_line is not None:
        heading_texts = ["" if cell is None else str(cell) for cell in heading_cells]
        for cell in heading_texts:
            if '"' in cell:
                raise IngestionError(
                    f"{label} line {heading_line}: a stray quotation mark in a cell. "
                    f"{_CSV_FIX_HELP}"
                )
            if "\n" in cell or "\r" in cell:
                # A heading cell that runs across a line end swallowed the next row.
                normalized = cell.replace("\r\n", "\n").replace("\r", "\n")
                found_line = heading_line + normalized.split("\n", 1)[0].count("\n") + 1
                raise IngestionError(
                    f"{label} line {found_line}: a quoted cell spans lines and looks like it "
                    f"contains more rows of this table. {_CSV_FIX_HELP}"
                )
            offsets = _row_like_line_offsets(cell, heading_cells, delimiter)
            if offsets:
                found_line = heading_line + offsets[0]
                raise IngestionError(
                    f"{label} line {found_line}: a quoted cell spans lines and looks like it "
                    f"contains more rows of this table. {_CSV_FIX_HELP}"
                )
    for line, cells in rows:
        texts = ["" if cell is None else str(cell) for cell in cells]
        if width > 0 and any(cell.strip() for cell in texts[width:]):
            raise IngestionError(
                f"{label} line {line}: this row has more filled cells than the heading row. "
                f"{_CSV_FIX_HELP}"
            )
        if (
            width > 0
            and len(texts) < width
            and any(delimiter in cell or "\n" in cell for cell in texts)
        ):
            # Quotes wrapped around more than one field merge cells and make the row shorter.
            raise IngestionError(
                f"{label} line {line}: this row has fewer cells than the heading row. "
                f"{_CSV_FIX_HELP}"
            )
        for cell in texts:
            offsets = _row_like_line_offsets(cell, heading_cells, delimiter)
            if offsets:
                found_line = line + offsets[0]
                raise IngestionError(
                    f"{label} line {found_line}: a quoted cell spans lines and looks like it "
                    f"contains more rows of this table. {_CSV_FIX_HELP}"
                )


__all__ = [
    "CsvRecord",
    "cell_has_row_like_lines",
    "read_csv_strict",
    "validate_csv_rows",
]
