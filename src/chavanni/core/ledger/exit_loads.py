"""Published exit-load terms of the ledger's mutual funds: which to show, and why not.

The text is shown word for word and never read for a figure: a load can depend on when each unit
was bought, and many funds let some units be sold free of it.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from chavanni.core.clock import add_months
from chavanni.core.ledger.expense_ratios import EXPENSE_RATIO_SOURCE_URL, matched_fund_rows
from chavanni.core.ledger.models import FundExitLoad, Instrument

EXIT_LOAD_SOURCE = "TigZig, from scheme documents"

TERMS_DOWNLOADED_SQL = (
    "SELECT EXISTS(SELECT 1 FROM fund_expense_ratios WHERE exit_load_withheld IS NOT NULL)"
)

# Filed values that name no terms, compared without punctuation. "Nil" is a term and isn't here.
_STATES_NOTHING = frozenset({"", "na", "notapplicable", "yes", "no", "null"})

_WHY_NOT = {
    "not_downloaded": (
        "Exit-load terms haven't been downloaded yet. Run Fund expense ratios in "
        "Settings → Sync & Backups."
    ),
    "not_published": "The downloaded file has no exit-load text for this fund.",
    "withheld": "The source leaves out this fund's exit-load text because it looked wrong.",
    "unclear": (
        "The schemes listed under this fund's ISIN file different exit-load terms, so none are shown."
    ),
    "states_nothing": "The filed text doesn't state the terms.",
    "undated": "The filed terms have no scheme document date, so they aren't shown.",
}


@dataclass(frozen=True, slots=True)
class ExitLoadTerms:
    """What a report says about one fund's exit load."""

    # published, or the reason there are no terms: a key of `_WHY_NOT`, later or old.
    status: str
    note: str
    text: str | None = None
    document_date: date | None = None


def _day(on: date) -> str:
    return f"{on.day} {on:%b %Y}"


def exit_load_terms(filed: FundExitLoad | None, report_date: date) -> ExitLoadTerms:
    """The terms to show in a report dated `report_date`."""
    if filed is None:
        return ExitLoadTerms("not_downloaded", _WHY_NOT["not_downloaded"])
    if filed.problem or filed.text is None:
        status = filed.problem or "not_published"
        return ExitLoadTerms(status, _WHY_NOT[status])
    if re.sub(r"[\W_]+", "", filed.text).casefold() in _STATES_NOTHING:
        return ExitLoadTerms("states_nothing", _WHY_NOT["states_nothing"])
    dated = filed.document_date
    if dated is None:
        return ExitLoadTerms("undated", _WHY_NOT["undated"])
    if dated > report_date:
        return ExitLoadTerms(
            "later",
            f"The scheme document is dated {_day(dated)}, after this report's date.",
            document_date=dated,
        )
    if dated < add_months(report_date, -12):
        return ExitLoadTerms(
            "old",
            f"The scheme document is dated {_day(dated)}, more than a year ago, so its terms "
            "aren't shown.",
            document_date=dated,
        )
    return ExitLoadTerms(
        "published",
        f"Published terms, from the scheme document dated {_day(dated)}. Units bought earlier "
        "may have different terms.",
        text=filed.text,
        document_date=dated,
    )


def exit_load_payload(terms: ExitLoadTerms) -> dict[str, str | None]:
    """The one shape of the terms that REST and MCP send."""
    return {
        "status": terms.status,
        "note": terms.note,
        "text": terms.text,
        "document_date": terms.document_date.isoformat() if terms.document_date else None,
        "source": EXIT_LOAD_SOURCE,
        # The same file as the expense ratios, so the same page at the source.
        "source_url": EXPENSE_RATIO_SOURCE_URL,
    }


def _filed(rows: list[sqlite3.Row]) -> FundExitLoad:
    # Several schemes can share an ISIN: the active one speaks for the fund when there is one.
    pool = [r for r in rows if r["is_active"]] or rows
    filed = {(r["exit_load"], bool(r["exit_load_withheld"])) for r in pool}
    if len(filed) != 1:
        return FundExitLoad(None, None, "unclear" if filed else "not_published")
    text, withheld = filed.pop()
    if withheld:
        return FundExitLoad(None, None, "withheld")
    if text is None:
        return FundExitLoad(None, None, "not_published")
    dates = [date.fromisoformat(r["document_date"]) for r in pool if r["document_date"]]
    return FundExitLoad(text, max(dates, default=None))


def load_fund_exit_loads(
    conn: sqlite3.Connection, instruments: Iterable[Instrument]
) -> dict[int, FundExitLoad]:
    """Filed terms of the mutual funds, by instrument id. Empty until terms are downloaded."""
    # The table is replaced whole, so its rows all carry terms or none do.
    if not conn.execute(TERMS_DOWNLOADED_SQL).fetchone()[0]:
        return {}
    return {
        inst.id: _filed(rows)
        for inst, rows in matched_fund_rows(conn, instruments)
        if inst.effective_kind == "mutual_fund"
    }
