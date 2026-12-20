"""The one checked way every reader opens an Excel workbook (#168).

The compressed file size says nothing about the memory openpyxl needs: a few KB of zip can declare
gigabytes of XML. Every reader that opens a workbook goes through `open_xlsx_checked`, which checks
the unpacked size, the sheet count and each sheet's highest row/column reference before openpyxl
allocates anything.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import openpyxl

from chavanni.core.ingest.file_guidance import (
    XLSX_MAX_COLUMNS,
    XLSX_MAX_ROWS,
    XLSX_MAX_UNPACKED_BYTES,
    XLSX_MAX_USED_COLUMNS,
    xlsx_sheet_info,
    xlsx_sheet_scan,
    xlsx_unpacked_size,
)
from chavanni.core.ingest.limited_child import XLSX_REFUSAL
from chavanni.core.ingest.models import IngestionError


@dataclass(slots=True)
class CheckedWorkbook:
    workbook: openpyxl.Workbook | None
    sheets: list[dict[str, object]]
    selected: str | None
    found: dict[str, object] | None
    formula_count: int
    used_columns: dict[str, int] | None = None
    used_rows: dict[str, int] | None = None
    needs_sheet_choice: bool = False


def _check_sheet(raw_bytes: bytes, path: str) -> tuple[int, int, int, int]:
    try:
        max_row, max_col, used_col, formula_count = xlsx_sheet_scan(raw_bytes, path)
    except IngestionError:
        raise
    except MemoryError as exc:
        raise IngestionError(XLSX_REFUSAL) from exc
    except Exception as exc:  # noqa: BLE001
        raise IngestionError(
            "Could not read the Excel file: the sheet is damaged or not valid XML."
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
    return max_row, max_col, used_col, formula_count


def open_xlsx_checked(
    raw_bytes: bytes,
    *,
    sheet: str | None = None,
    all_sheets: bool = False,
    read_only: bool = True,
) -> CheckedWorkbook:
    """Check the workbook's limits and open it once, with openpyxl's read-only mode by default.

    Returns `needs_sheet_choice=True` (with no workbook open) when a multi-sheet workbook is opened
    by the mapped reader without naming a sheet. `all_sheets=True` checks every sheet before
    opening the workbook (the Zerodha reader scans all of them). Every refusal is one plain
    `IngestionError` before openpyxl parses any cell.
    """
    unpacked = xlsx_unpacked_size(raw_bytes)
    if unpacked > XLSX_MAX_UNPACKED_BYTES:
        raise IngestionError(
            f"This Excel file unpacks to {unpacked / (1024 * 1024):.0f} MB; files over "
            "100 MB are refused before reading."
        )
    try:
        sheet_info = xlsx_sheet_info(raw_bytes)
    except Exception as exc:  # noqa: BLE001 - damaged workbook gets a plain refusal
        raise IngestionError(f"Could not read the Excel file: {exc}") from exc
    if len(sheet_info) > 1 and not sheet and not all_sheets:
        return CheckedWorkbook(
            workbook=None,
            sheets=sheet_info,
            selected=None,
            found=None,
            formula_count=0,
            needs_sheet_choice=True,
        )
    if all_sheets:
        targets = sheet_info
    else:
        chosen = sheet or (str(sheet_info[0]["name"]) if sheet_info else "")
        found = next((s for s in sheet_info if s["name"] == chosen), None)
        if found is None:
            raise IngestionError(f'The sheet "{chosen}" was not found in this workbook.')
        targets = [found]
    total_formulas = 0
    used_columns: dict[str, int] = {}
    used_rows: dict[str, int] = {}
    for info in targets:
        path = str(info.get("path") or "")
        sheet_name = str(info.get("name") or "")
        if path:
            max_row, _max_col, used_col, formulas = _check_sheet(raw_bytes, path)
            total_formulas += formulas
            used_columns[sheet_name] = used_col
            used_rows[sheet_name] = max_row
        else:
            used_columns[sheet_name] = 0
            used_rows[sheet_name] = 0
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=read_only, data_only=True)
    except MemoryError as exc:
        raise IngestionError(XLSX_REFUSAL) from exc
    except Exception as exc:  # noqa: BLE001 - damaged workbook gets a plain refusal
        raise IngestionError(f"Could not read the Excel file: {exc}") from exc
    chosen_found = None
    chosen_name = None
    if not all_sheets:
        chosen_name = sheet or (str(sheet_info[0]["name"]) if sheet_info else "")
        chosen_found = next((s for s in sheet_info if s["name"] == chosen_name), None)
    return CheckedWorkbook(
        workbook=wb,
        sheets=sheet_info,
        selected=chosen_name,
        found=chosen_found,
        formula_count=total_formulas,
        used_columns=used_columns,
        used_rows=used_rows,
    )


__all__ = ["CheckedWorkbook", "open_xlsx_checked"]
