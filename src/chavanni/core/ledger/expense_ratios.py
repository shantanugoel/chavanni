"""Matching the ledger's mutual funds to their published rows, and their expense ratios."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from datetime import date
from decimal import Decimal

from chavanni.core.ledger.models import FundExpenseRatio, Instrument

EXPENSE_RATIO_SOURCE = "TigZig, from AMFI filings"
# The source's own page, which names no scheme.
EXPENSE_RATIO_SOURCE_URL = "https://www.tigzig.com/apis/mf-nav"

# Only rows for funds the ledger names, in a fixed order, so the report cache can hash the result.
# `fetched_at` is left out: downloading the same figures again changes no report. An INF ISIN or
# an AMFI code is a fund's, even where the ledger holds it as a share or ETF.
LEDGER_FUND_ROWS_SQL = """
    WITH funds AS (
        SELECT upper(trim(isin)) AS isin, trim(amfi_code) AS code
        FROM instruments
        WHERE kind = 'mutual_fund' OR upper(trim(isin)) LIKE 'INF%' OR amfi_code IS NOT NULL
    )
    SELECT scheme_code, isin, isin2, ter_regular, ter_direct, ter_date,
           is_active, exit_load, exit_load_withheld, document_date
    FROM fund_expense_ratios
    WHERE isin IN (SELECT isin FROM funds)
       OR isin2 IN (SELECT isin FROM funds)
       OR scheme_code IN (SELECT code FROM funds WHERE coalesce(isin, '') = '')
    ORDER BY scheme_code
"""


def matched_fund_rows(
    conn: sqlite3.Connection, instruments: Iterable[Instrument]
) -> Iterator[tuple[Instrument, list[sqlite3.Row]]]:
    """Each instrument with the published rows that could be its own: by ISIN, or by AMFI code
    only when it has no ISIN."""
    by_isin: dict[str, list[sqlite3.Row]] = {}
    by_code: dict[str, sqlite3.Row] = {}
    for row in conn.execute(LEDGER_FUND_ROWS_SQL):
        by_code[row["scheme_code"]] = row
        for isin in {row["isin"], row["isin2"]} - {None}:
            by_isin.setdefault(isin, []).append(row)

    for inst in instruments:
        isin = (inst.isin or "").strip().upper()
        if isin:
            yield inst, by_isin.get(isin, [])
        else:
            row = by_code.get((inst.amfi_code or "").strip())
            yield inst, [row] if row is not None else []


def load_fund_expense_ratios(
    conn: sqlite3.Connection, instruments: Iterable[Instrument]
) -> dict[int, FundExpenseRatio]:
    """Published ratios by instrument id. A fund with none published has no entry."""
    out: dict[int, FundExpenseRatio] = {}
    for inst, candidates in matched_fund_rows(conn, instruments):
        if inst.kind != "mutual_fund":
            continue
        published = {
            (
                Decimal(r["ter_regular"]) if r["ter_regular"] else None,
                Decimal(r["ter_direct"]) if r["ter_direct"] else None,
                date.fromisoformat(r["ter_date"]) if r["ter_date"] else None,
            )
            for r in candidates
            if r["ter_regular"] or r["ter_direct"]
        }
        if len(published) == 1:
            regular, direct, on = published.pop()
            out[inst.id] = FundExpenseRatio(regular=regular, direct=direct, ter_date=on)
        elif published:
            out[inst.id] = FundExpenseRatio(regular=None, direct=None, ter_date=None, disagree=True)
    return out
