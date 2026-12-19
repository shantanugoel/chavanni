"""Structured guidance when no parser fits a file (issue #37).

Only column headings made of fixed words are ever shown; all other cells, other rows and sheet
names stay private. At most the first 50 rows are read for this message.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as ET

from chavanni.core.ingest.models import IngestionError
from chavanni.core.log_redaction import redact_text

MAX_GUIDANCE_ROWS = 50


@dataclass(frozen=True, slots=True)
class SupportedFormat:
    """One format Chavanni can read, with where the user downloads it."""

    name: str
    format: str
    download: str

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "format": self.format, "download": self.download}


@dataclass(frozen=True, slots=True)
class FileInspection:
    """What an unrecognised file looks like, without row contents or sheet names."""

    kind: str  # csv | excel | pdf | locked_pdf | other
    kind_label: str
    columns: tuple[str, ...] = ()
    other_columns: int = 0
    brand: str | None = None
    header_row_index: int | None = None
    delimiter: str | None = None
    # The qualifying header cells only, reusable by #40 without exposing anything else.
    raw_columns: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UnknownFileInfo:
    """The structured answer for a file no parser fits."""

    inspection: FileInspection
    supported: tuple[SupportedFormat, ...]
    recommended: tuple[SupportedFormat, ...]
    message: str

    @property
    def kind(self) -> str:
        return self.inspection.kind

    @property
    def kind_label(self) -> str:
        return self.inspection.kind_label

    @property
    def columns(self) -> tuple[str, ...]:
        return self.inspection.columns

    @property
    def other_columns(self) -> int:
        return self.inspection.other_columns

    @property
    def brand(self) -> str | None:
        return self.inspection.brand


SUPPORTED_FORMATS: tuple[SupportedFormat, ...] = (
    SupportedFormat(
        "Chavanni CSV",
        "CSV",
        "Download the Chavanni CSV template on Inbox & Sync → Download CSV template and fill in "
        "one row per transaction (works for EPF, PPF and any broker).",
    ),
    SupportedFormat(
        "Zerodha Console tradebook",
        "CSV or XLSX",
        "Zerodha Console → Reports → Tradebook, choose Segment: Equity, and export CSV or XLSX.",
    ),
    SupportedFormat(
        "CAMS / KFintech mutual fund CAS",
        "Password-protected PDF",
        "Request a Detailed CAS PDF from CAMS, KFintech or MFCentral (not Summary), and save its "
        "password in Settings → Security & Secrets.",
    ),
    SupportedFormat(
        "NSDL / CDSL demat CAS",
        "Password-protected PDF",
        "Download the monthly consolidated demat CAS PDF from NSDL or CDSL.",
    ),
    SupportedFormat(
        "CDSL Easi DPC9 / CSV",
        "DPC9 or CSV",
        "CDSL Easi → Transaction-cum-Holding CSV, or download the DPC9 transaction file.",
    ),
)

_BY_NAME = {f.name: f for f in SUPPORTED_FORMATS}
_KNOWN_BRANDS = (
    "Groww",
    "Zerodha",
    "Upstox",
    "ICICI Direct",
    "HDFC Securities",
    "Kotak Securities",
    "Angel One",
    "5paisa",
    "Paytm Money",
    "INDmoney",
    "Motilal Oswal",
    "Axis Direct",
    "SBI Securities",
    "CAMS",
    "KFintech",
    "NSDL",
    "CDSL",
)
_ARTICLE = {"csv": "a", "excel": "an", "pdf": "a", "locked_pdf": "a", "other": "an"}

# Every word of a cell must be one of these for the cell to be shown as a column heading.
COLUMN_WORDS = frozenset(
    """
    account accounts address amount amounts asset avg average balance bo boid buy cap category
    client code counter credit current date dates datetime day debit description detail details
    dt earmarked entry exch exchange execution executed folio folios free from fund funds
    holding holdings id ids in instrument isin locked market name names narration nav no number
    numbers order orders out pan particular particulars party pledged price prices qty quantity
    quantities rate rates remarks sale script scrip security segment sell series settlement
    share shares side status stock stocks sub symbol symbols time timestamp to total trade trading
    txn type types unit units value values
    """.split()
)
# Letters and digits of every script, so that a word that isn't in the list is never skipped.
_WORD_RE = re.compile(r"[^\W_]+")
_LONG_DIGITS = re.compile(r"\d{6,}")


def mask_column_name(name: object) -> str:
    """Mask PANs and personal numbers in a header/sheet name; never called on row values."""
    text = " ".join(str(name or "").split())
    text = redact_text(text)
    return _LONG_DIGITS.sub(lambda m: "******" + m.group(0)[-4:], text)


def _brand_in(texts: list[str]) -> str | None:
    joined = " ".join(t for t in texts if t).lower()
    for brand in _KNOWN_BRANDS:
        if brand.lower() in joined:
            return brand
    return None


def _is_column_cell(cell: str) -> bool:
    words = _WORD_RE.findall(str(cell).strip().lower())
    return bool(words) and all(word in COLUMN_WORDS for word in words)


def _header_from_rows(rows: list[list[str]]) -> tuple[tuple[str, ...], int, int | None]:
    """The row with the most column-word cells (at least two); never other row text."""
    best: tuple[int, int, tuple[str, ...], int] | None = None
    for row_index, row in enumerate(rows, start=1):
        cells = [str(c).strip() for c in row if str(c).strip()]
        qualifying = [c for c in cells if _is_column_cell(c)]
        if len(qualifying) < 2:
            continue
        columns = tuple(mask_column_name(c) for c in qualifying)
        candidate = (len(columns), -row_index, columns, len(cells) - len(qualifying))
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    if best is None:
        return (), 0, None
    _, negative_row, columns, other = best
    return columns, other, -negative_row


def _pdf_inspect(raw_bytes: bytes, filename: str) -> FileInspection:
    locked = False
    try:
        import pypdfium2 as pdfium

        try:
            doc = pdfium.PdfDocument(io.BytesIO(raw_bytes), password="")
        except Exception as exc:  # noqa: BLE001 - pdfium raises PdfiumError with message
            if "PASSWORD" in str(exc).upper():
                locked = True
            doc = None
        if doc is not None:
            doc.close()
    except Exception:  # noqa: BLE001 - a damaged PDF is still a PDF for guidance
        pass
    kind = "locked_pdf" if locked else "pdf"
    label = "locked PDF document" if locked else "PDF document"
    return FileInspection(kind=kind, kind_label=label, brand=_brand_in([filename]))


def _decode_csv_head(raw_bytes: bytes) -> str:
    head = raw_bytes[:2 * 1024 * 1024]
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return head.decode("utf-16", errors="strict")
        except UnicodeDecodeError:
            pass
    try:
        return head.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        pass
    if b"\x00" in head[:400]:
        even = head[0:400:2].count(0)
        odd = head[1:400:2].count(0)
        for encoding in ("utf-16-le", "utf-16-be") if even >= odd else ("utf-16-be", "utf-16-le"):
            try:
                return head.decode(encoding, errors="strict")
            except UnicodeDecodeError:
                continue
    return head.decode("latin-1", errors="replace")


def _csv_rows_for(text: str, delimiter: str) -> list[list[str]]:
    rows: list[list[str]] = []
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        for row in reader:
            if not any(str(cell).strip() for cell in row):
                continue
            rows.append([str(cell).strip() for cell in row])
            if len(rows) >= MAX_GUIDANCE_ROWS:
                break
    except csv.Error:
        pass
    return rows


def _csv_inspect(raw_bytes: bytes, filename: str) -> FileInspection:
    text = _decode_csv_head(raw_bytes)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    best: tuple[int, int, int, str, tuple[str, ...], int] | None = None
    # (header_row, qualifying_count, -max_cells, delimiter, columns, other)
    fallback: tuple[int, str] | None = None
    for delimiter in (",", "\t", ";", "|"):
        rows = _csv_rows_for(text, delimiter)
        columns, other, header_row = _header_from_rows(rows)
        max_cells = max((sum(1 for c in row if c.strip()) for row in rows), default=0)
        if header_row is not None:
            score = (header_row, -len(columns), -max_cells, delimiter, columns, other)
            if best is None or (len(columns), -header_row, max_cells) > (
                len(best[4]), -best[0], -best[2]
            ):
                best = score
        elif fallback is None or max_cells > fallback[0]:
            fallback = (max_cells, delimiter)
    if best is not None:
        _, _, _, delimiter, columns, other = best
        return FileInspection(
            kind="csv",
            kind_label="CSV file",
            columns=columns,
            other_columns=other,
            brand=_brand_in([filename]),
            header_row_index=best[0],
            delimiter=delimiter,
            raw_columns=columns,
        )
    return FileInspection(
        kind="csv",
        kind_label="CSV file",
        brand=_brand_in([filename]),
        delimiter=(fallback[1] if fallback else ","),
    )


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xlsx_rows(raw_bytes: bytes, limit: int = MAX_GUIDANCE_ROWS) -> list[list[str]]:
    """Read at most `limit` non-empty rows from the first sheet(s) without openpyxl's full parse."""
    rows: list[list[tuple[str, object]]] = []
    needed_shared: set[int] = set()
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        names = set(zf.namelist())
        sheet_paths: list[str] = []
        rels_path = "xl/_rels/workbook.xml.rels"
        if "xl/workbook.xml" in names and rels_path in names:
            rel_map: dict[str, str] = {}
            with zf.open(rels_path) as f:
                for _, elem in ET.iterparse(f, events=("end",)):
                    if _local(elem.tag) == "Relationship":
                        rid = elem.attrib.get("Id")
                        target = elem.attrib.get("Target")
                        if rid and target:
                            if target.startswith("/"):
                                rel_map[rid] = target.lstrip("/")
                            else:
                                rel_map[rid] = "xl/" + target.lstrip("./")
                    elem.clear()
            with zf.open("xl/workbook.xml") as f:
                for _, elem in ET.iterparse(f, events=("end",)):
                    if _local(elem.tag) == "sheet":
                        rid = next((v for k, v in elem.attrib.items() if k.endswith("}id") or k == "r:id"), None)
                        target = rel_map.get(rid or "")
                        if target in names and target not in sheet_paths:
                            sheet_paths.append(target)
                    elem.clear()
        if not sheet_paths:
            sheet_paths = sorted(
                n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml")
            )
        for path in sheet_paths:
            if len(rows) >= limit:
                break
            with zf.open(path) as f:
                for _, elem in ET.iterparse(f, events=("end",)):
                    if _local(elem.tag) != "row":
                        continue
                    cells: list[tuple[int, tuple[str, object]]] = []
                    for c in elem:
                        if _local(c.tag) != "c":
                            continue
                        ref = c.attrib.get("r", "")
                        letters = "".join(ch for ch in ref if ch.isalpha()).upper()
                        col = 0
                        for ch in letters:
                            col = col * 26 + (ord(ch) - 64)
                        if col <= 0:
                            col = len(cells) + 1
                        cell_type = c.attrib.get("t", "")
                        value: object = ""
                        if cell_type == "inlineStr":
                            value = "".join(t.text or "" for t in c.iter() if _local(t.tag) == "t")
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
                    row_cells = [val for _, val in cells if val != ""]
                    if row_cells:
                        rows.append(row_cells)
                        if len(rows) >= limit:
                            elem.clear()
                            break
                    elem.clear()
        shared: dict[int, str] = {}
        if needed_shared and "xl/sharedStrings.xml" in names:
            max_needed = max(needed_shared)
            with zf.open("xl/sharedStrings.xml") as f:
                index = 0
                for _, elem in ET.iterparse(f, events=("end",)):
                    if _local(elem.tag) != "si":
                        continue
                    if index in needed_shared:
                        shared[index] = "".join(
                            t.text or "" for t in elem.iter() if _local(t.tag) == "t"
                        )
                    index += 1
                    elem.clear()
                    if index > max_needed:
                        break
    out: list[list[str]] = []
    for row in rows:
        out_row: list[str] = []
        for value in row:
            if isinstance(value, tuple):
                out_row.append(shared.get(int(value[1]), "") if value[0] == "shared" else "")
            else:
                out_row.append(str(value))
        out.append(out_row)
    return out


def _excel_inspect(raw_bytes: bytes, filename: str) -> FileInspection:
    rows: list[list[str]] = []
    try:
        rows = _xlsx_rows(raw_bytes)
    except Exception:  # noqa: BLE001 - damaged or unusual workbook still gets guidance
        rows = []
    columns, other, header_row = _header_from_rows(rows)
    return FileInspection(
        kind="excel",
        kind_label="Excel workbook",
        columns=columns,
        other_columns=other,
        brand=_brand_in([filename]),
        header_row_index=header_row,
        raw_columns=columns,
    )


def inspect_file(raw_bytes: bytes, filename: str) -> FileInspection:
    """What the bytes and name look like, using magic/content rather than the extension alone."""
    name = filename or ""
    lower = name.lower()
    head = raw_bytes[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"%PDF-") or lower.endswith(".pdf"):
        return _pdf_inspect(raw_bytes, name)
    if head.startswith(b"PK\x03\x04") or lower.endswith(".xlsx"):
        return _excel_inspect(raw_bytes, name)
    if head.startswith(b"\xd0\xcf\x11\xe0") or lower.endswith(".xls"):
        return FileInspection(kind="excel", kind_label="Excel workbook")
    if lower.endswith((".csv", ".txt")):
        return _csv_inspect(raw_bytes, name)
    sample = raw_bytes[:4096]
    if sample and b"\x00" not in sample and any(sep in sample for sep in (b",", b"\t", b";")):
        return _csv_inspect(raw_bytes, name)
    return FileInspection(kind="other", kind_label="file")


def _recommended_for(inspection: FileInspection) -> tuple[SupportedFormat, ...]:
    cols = " ".join(inspection.raw_columns).lower()
    if inspection.kind in ("pdf", "locked_pdf"):
        return (
            _BY_NAME["CAMS / KFintech mutual fund CAS"],
            _BY_NAME["NSDL / CDSL demat CAS"],
            _BY_NAME["Chavanni CSV"],
        )
    if inspection.kind in ("csv", "excel"):
        if any(word in cols for word in ("folio", "scheme", "nav", "amfi")):
            return (
                _BY_NAME["CAMS / KFintech mutual fund CAS"],
                _BY_NAME["Chavanni CSV"],
            )
        return (
            _BY_NAME["Chavanni CSV"],
            _BY_NAME["Zerodha Console tradebook"],
        )
    return SUPPORTED_FORMATS


def _looks_like_note(inspection: FileInspection) -> str | None:
    cols = {c.strip().lower() for c in inspection.columns}
    if {"quantity available", "average price", "unrealized p&l"} <= cols or {
        "present value",
        "unrealized p&l pct",
    } <= cols:
        return "Its columns look like a holdings snapshot, not a tradebook."
    if {"entry date", "exit date"} <= cols or {"buy value", "sell value"} <= cols:
        return "Its columns look like a tax P&L report, not a tradebook."
    return None


def build_unknown_file_info(raw_bytes: bytes, filename: str) -> UnknownFileInfo:
    inspection = inspect_file(raw_bytes, filename)
    supported = SUPPORTED_FORMATS
    recommended = _recommended_for(inspection)
    parts: list[str] = []
    if str(filename).lower().endswith(".xls"):
        parts.append(
            "Legacy .xls format is not supported directly. Please download/save as .xlsx or .csv."
        )
    if inspection.kind == "other" and not parts:
        parts.append("Unrecognized file format.")
    if inspection.brand:
        parts.append(f"This looks like a {inspection.brand} export ({inspection.kind_label}).")
    else:
        label = inspection.kind_label
        parts.append(f"This looks like {_ARTICLE.get(inspection.kind, 'a')} {label}.")
    note = _looks_like_note(inspection)
    if note:
        parts.append(note)
    if inspection.columns:
        others = (
            f" (and {inspection.other_columns} other"
            f"{'s' if inspection.other_columns != 1 else ''})"
            if inspection.other_columns
            else ""
        )
        parts.append("Columns found: " + ", ".join(inspection.columns) + others + ".")
    elif inspection.kind in ("csv", "excel"):
        parts.append("No column headings were found.")
    elif inspection.kind == "locked_pdf":
        parts.append("It is locked with a password.")
    elif inspection.kind == "pdf":
        parts.append("It does not look like a CAMS/KFintech or NSDL/CDSL CAS statement.")
    if inspection.kind in ("csv", "excel"):
        parts.append('You can import this file in the Inbox with "Match the columns yourself".')
    parts.append(
        "Supported formats: "
        + "; ".join(f"{f.name} ({f.format}) — {f.download}" for f in supported)
    )
    parts.append(
        "To import this data instead, download: "
        + "; ".join(f"{f.name}: {f.download}" for f in recommended)
    )
    message = " ".join(parts)
    return UnknownFileInfo(
        inspection=inspection,
        supported=supported,
        recommended=recommended,
        message=message,
    )


class UnknownFileError(IngestionError):
    """No parser fits; carries the structured guidance as well as a plain message."""

    def __init__(self, info: UnknownFileInfo) -> None:
        self.info = info
        super().__init__(info.message)

    def detail(self) -> dict[str, Any]:
        info = self.info
        return {
            "code": "unknown_file",
            "message": redact_text(str(self)),
            "file_kind": info.kind,
            "file_kind_label": info.kind_label,
            "brand": info.brand,
            "columns": list(info.columns),
            "other_columns": info.other_columns,
            "can_match_columns": info.kind in ("csv", "excel"),
            "supported_formats": [f.as_dict() for f in info.supported],
            "recommended_downloads": [f.as_dict() for f in info.recommended],
        }


def unknown_file_error(raw_bytes: bytes, filename: str) -> UnknownFileError:
    return UnknownFileError(build_unknown_file_info(raw_bytes, filename))


def is_unknown_file_error(exc: BaseException) -> bool:
    return isinstance(exc, UnknownFileError)


__all__ = [
    "COLUMN_WORDS",
    "MAX_GUIDANCE_ROWS",
    "SUPPORTED_FORMATS",
    "FileInspection",
    "SupportedFormat",
    "UnknownFileError",
    "UnknownFileInfo",
    "build_unknown_file_info",
    "inspect_file",
    "is_unknown_file_error",
    "mask_column_name",
    "unknown_file_error",
]
