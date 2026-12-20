"""Refuse CSV cells that were meant to be rows but ended up inside one quoted cell."""

from __future__ import annotations

from collections.abc import Iterable

from chavanni.core.ingest.models import IngestionError


def cell_has_row_like_lines(cell: object, separator_count: int, delimiter: str = ",") -> bool:
    """True when a quoted cell holds a line with the same separators as the heading row."""
    if not isinstance(cell, str) or separator_count <= 0:
        return False
    if "\n" not in cell and "\r" not in cell:
        return False
    text = cell.replace("\r\n", "\n").replace("\r", "\n")
    return any(line.count(delimiter) == separator_count for line in text.split("\n"))


def check_csv_multiline_rows(
    cells: Iterable[object],
    separator_count: int,
    row_label: str,
    delimiter: str = ",",
) -> None:
    for cell in cells:
        if cell_has_row_like_lines(cell, separator_count, delimiter):
            raise IngestionError(
                f"{row_label}: a quoted cell spans lines and looks like it contains more rows "
                "of this table. Fix the quotation marks and try again."
            )


__all__ = ["cell_has_row_like_lines", "check_csv_multiline_rows"]
