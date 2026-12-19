"""Structured guidance when no parser fits a file (issue #37).

The inspection result (`FileInspection`) is deliberately parser-independent so later column
mapping (#40) can reuse the same kind, header row, delimiter and column names. Guidance never
returns row contents and masks personal numbers in anything it does show.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from typing import Any

from chavanni.core.ingest.models import IngestionError
from chavanni.core.log_redaction import redact_pans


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
    """What an unrecognised file looks like, without any row contents."""

    kind: str  # csv | excel | pdf | locked_pdf | other
    kind_label: str
    columns: tuple[str, ...] = ()
    sheet_names: tuple[str, ...] = ()
    brand: str | None = None
    header_row_index: int | None = None
    delimiter: str | None = None
    # Raw names for a later column-mapping feature; never returned to the browser.
    raw_columns: tuple[str, ...] = ()
    raw_sheet_names: tuple[str, ...] = ()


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
    def sheet_names(self) -> tuple[str, ...]:
        return self.inspection.sheet_names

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
_LONG_DIGITS = re.compile(r"\d{6,}")
_ARTICLE = {"csv": "a", "excel": "an", "pdf": "a", "locked_pdf": "a", "other": "an"}


def mask_column_name(name: object) -> str:
    """Mask PANs and personal numbers in a header/sheet name; never called on row values."""
    text = " ".join(str(name or "").split())
    text = redact_pans(text)
    return _LONG_DIGITS.sub(lambda m: "******" + m.group(0)[-4:], text)


def _brand_in(texts: list[str]) -> str | None:
    joined = " ".join(t for t in texts if t).lower()
    for brand in _KNOWN_BRANDS:
        if brand.lower() in joined:
            return brand
    return None


def _pdf_inspect(raw_bytes: bytes, filename: str) -> FileInspection:
    locked = False
    text = ""
    try:
        import pypdfium2 as pdfium

        try:
            doc = pdfium.PdfDocument(io.BytesIO(raw_bytes), password="")
        except Exception as exc:  # noqa: BLE001 - pdfium raises PdfiumError with message
            if "PASSWORD" in str(exc).upper():
                locked = True
            doc = None
        if doc is not None:
            try:
                pages: list[str] = []
                for index in range(min(2, len(doc))):
                    page = doc[index]
                    try:
                        text_page = page.get_textpage()
                        try:
                            pages.append(text_page.get_text_range())
                        finally:
                            text_page.close()
                    finally:
                        page.close()
                text = " ".join(pages)
            finally:
                doc.close()
    except Exception:  # noqa: BLE001 - a damaged PDF is still a PDF for guidance
        pass
    kind = "locked_pdf" if locked else "pdf"
    label = "Locked PDF document" if locked else "PDF document"
    brand = _brand_in([filename, text]) if text else _brand_in([filename])
    return FileInspection(kind=kind, kind_label=label, brand=brand)


def _csv_inspect(raw_bytes: bytes, filename: str) -> FileInspection:
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            text = raw_bytes[:131072].decode(encoding, errors="strict")
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        text = raw_bytes[:131072].decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    sample_lines = [line for line in text.split("\n") if line.strip()][:20]
    delimiter = ","
    best = 0
    for cand in (",", "\t", ";", "|"):
        count = max((line.count(cand) for line in sample_lines[:10]), default=0)
        if count > best:
            best = count
            delimiter = cand
    raw_columns: list[str] = []
    header_row_index: int | None = None
    best_cells: list[str] = []
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        for row_index, row in enumerate(reader, start=1):
            if row_index > 20:
                break
            cells = [str(cell).strip() for cell in row if str(cell).strip()]
            if len(cells) >= 2 and len(cells) > len(best_cells):
                best_cells = cells
                header_row_index = row_index
            elif len(best_cells) == 0 and cells:
                best_cells = cells
                header_row_index = row_index
        raw_columns = best_cells[:80]
    except csv.Error:
        first_line = sample_lines[0] if sample_lines else ""
        raw_columns = [p.strip().strip('"') for p in first_line.split(delimiter) if p.strip()]
    columns = tuple(mask_column_name(c) for c in raw_columns)
    brand = _brand_in([filename, *raw_columns])
    return FileInspection(
        kind="csv",
        kind_label="CSV file",
        columns=columns,
        brand=brand,
        header_row_index=header_row_index,
        delimiter=delimiter,
        raw_columns=tuple(raw_columns),
    )


def _excel_inspect(raw_bytes: bytes, filename: str) -> FileInspection:
    raw_sheets: list[str] = []
    raw_columns: list[str] = []
    header_row_index: int | None = None
    brand_texts: list[str] = [filename]
    try:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        try:
            raw_sheets = [str(name) for name in wb.sheetnames]
            brand_texts.extend(raw_sheets)
            best_cells: list[str] = []
            best_row: int | None = None
            for ws in wb.worksheets[:10]:
                if hasattr(ws, "reset_dimensions"):
                    ws.reset_dimensions()
                candidates: list[tuple[int, list[str]]] = []
                titles: list[str] = []
                for row_index, row in enumerate(ws.iter_rows(values_only=True), start=1):
                    if row_index > 40:
                        break
                    cells = [
                        str(value).strip()
                        for value in row
                        if value is not None and str(value).strip() != ""
                    ]
                    if not cells:
                        continue
                    if len(cells) == 1:
                        titles.append(cells[0])
                    elif len(cells) <= 100:
                        candidates.append((row_index, cells))
                if not candidates:
                    brand_texts.extend(titles[:3])
                    continue
                row_index, cells = max(candidates, key=lambda item: (len(item[1]), -item[0]))
                brand_texts.extend(tent for tent in titles if len(tent) <= 120)
                brand_texts.extend(cells[:20])
                if len(cells) > len(best_cells):
                    best_cells = cells
                    best_row = row_index
            raw_columns = best_cells[:80]
            header_row_index = best_row
        finally:
            wb.close()
    except Exception:  # noqa: BLE001 - a damaged workbook still gets Excel guidance
        pass
    columns = tuple(mask_column_name(c) for c in raw_columns)
    sheets = tuple(mask_column_name(s) for s in raw_sheets[:20])
    brand = _brand_in(brand_texts)
    return FileInspection(
        kind="excel",
        kind_label="Excel workbook",
        columns=columns,
        sheet_names=sheets,
        brand=brand,
        header_row_index=header_row_index,
        raw_columns=tuple(raw_columns),
        raw_sheet_names=tuple(raw_sheets),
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
    # A text table without a known extension is still a CSV-like file; binary is something else.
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
    cols = {c.strip().lower() for c in inspection.raw_columns}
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
        parts.append(f"Unrecognized file format for '{filename}'.")
    if inspection.brand:
        parts.append(
            f"This looks like a {inspection.brand} export ({inspection.kind_label})."
        )
    else:
        parts.append(
            f"This looks like {_ARTICLE.get(inspection.kind, 'a')} {inspection.kind_label.lower()}."
        )
    note = _looks_like_note(inspection)
    if note:
        parts.append(note)
    if inspection.columns:
        parts.append("Columns found: " + ", ".join(inspection.columns) + ".")
    elif inspection.kind in ("csv", "excel"):
        parts.append("No column header row was found.")
    elif inspection.kind == "locked_pdf":
        parts.append("It is locked with a password.")
    elif inspection.kind == "pdf":
        parts.append("It does not look like a CAMS/KFintech or NSDL/CDSL CAS statement.")
    if inspection.sheet_names:
        parts.append("Sheets: " + ", ".join(inspection.sheet_names) + ".")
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
            "message": redact_pans(str(self)),
            "file_kind": info.kind,
            "file_kind_label": info.kind_label,
            "brand": info.brand,
            "columns": list(info.columns),
            "sheet_names": list(info.sheet_names),
            "supported_formats": [f.as_dict() for f in info.supported],
            "recommended_downloads": [f.as_dict() for f in info.recommended],
        }


def unknown_file_error(raw_bytes: bytes, filename: str) -> UnknownFileError:
    return UnknownFileError(build_unknown_file_info(raw_bytes, filename))


def is_unknown_file_error(exc: BaseException) -> bool:
    return isinstance(exc, UnknownFileError)


__all__ = [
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
