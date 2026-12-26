"""Schwab CSV parser: brokerage history and Equity Awards Center transactions.

Every row ends as imported, skipped by name, held out by name, or a named problem. The files can't
give vests, transfers or split ratios, so those rows are held out for the person to enter. A row is
only guessed at when its own numbers prove the reading.
"""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from itertools import product
from typing import Any

from chavanni.core.clock import today_ist
from chavanni.core.ingest.accounts import (
    SCHWAB_AWARDS_ACCOUNT,
    SCHWAB_BROKERAGE_PREFIX,
    SCHWAB_INSTITUTION,
    account_key,
)
from chavanni.core.ingest.file_guidance import (
    XLSX_MAX_UNPACKED_BYTES,
    peek_sheet_rows,
    schwab_other_file_error,
    xlsx_sheet_info,
    xlsx_unpacked_size,
)
from chavanni.core.ingest.models import (
    MAX_FIELD_CHARS,
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedStatement,
    compute_dedup_key,
)
from chavanni.core.ingest.parsers.csv_guard import (
    decode_head_text,
    decode_statement_text,
    read_csv_strict,
)
from chavanni.core.ingest.parsers.interface import Detection, Parser
from chavanni.core.ingest.parsers.us_shares import norm_heading, us_share
from chavanni.core.number_format import normalized_decimal
from chavanni.core.rsu import (
    SCHWAB_AWARDS_KIND,
    SCHWAB_BROKERAGE_KIND,
    SOLD_AWARD_LOTS_KEY,
    add_vests_request,
    check_vests_note,
    sold_award_lots,
)

NAME = "schwab"
PARSER_VERSION = "schwab-v1"
AWARDS = SCHWAB_AWARDS_KIND
BROKERAGE = SCHWAB_BROKERAGE_KIND
SCHWAB_SOURCE_KINDS = frozenset({AWARDS, BROKERAGE})

# Four years of ordinary activity is far smaller. Each row takes much more memory than its bytes, so
# the general upload limit is too high for a CSV.
_MAX_BYTES = 5 * 1024 * 1024
_ROWS_SHOWN = 20
_VESTS_SHOWN = 10
_CENT = Decimal("0.01")
_ZERO = Decimal("0")
_MAX_QUANTITY = Decimal("1e9")
_MAX_PRICE = Decimal("1e7")
_MAX_MONEY = Decimal("1e12")
# Above this a "Tax Withholding" row next to a dividend may be salary tax. 30% is the highest US
# rate on dividends.
_MAX_DIVIDEND_TAX = Decimal("0.30")

_NUMBER_RE = re.compile(r"-?\$?((?:\d+|\d{1,3}(?:,\d{3})+)(?:\.(\d{1,6}))?)")
_DATE_RE = re.compile(r"(\d\d/\d\d/\d{4})(?: as of (\d\d/\d\d/\d{4}))?")
_SYMBOL_RE = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[./][A-Z]{1,2})?")
_AWARD_RE = re.compile(r"[A-Za-z0-9-]{1,30}")
_PLAIN_TEXT_RE = re.compile(r"[A-Za-z0-9 .,&'()/+-]{1,60}")
_ACCOUNT_DIGITS_RE = re.compile(r"(?<![A-Za-z0-9])XXX([0-9]{3})(?![^\W_])")

_AWARDS_FIELDS = (
    "date", "action", "symbol", "description", "quantity", "feesandcommissions", "amount",
)
_SALE_FIELDS = (
    "type", "shares", "saleprice", "grantid", "vestdate", "vestfairmarketvalue", "grossproceeds",
)
_BROKERAGE_FIELDS = (
    "date", "action", "symbol", "description", "quantity", "price", "fees & comm", "amount",
)
_PARENT_FIELDS = frozenset({*_AWARDS_FIELDS, "disbursementelection"})
# Headings Schwab is known to add for some rows, so finding them isn't worth a note.
_UNUSED_FIELDS = frozenset(
    {
        "subscriptiondate", "subscriptionfairmarketvalue", "purchasedate", "purchaseprice",
        "purchasefairmarketvalue", "dispositiontype", "awarddate", "sharessoldwithheldfortaxes",
        "netsharesdeposited", "shareswithheld", "sharessold", "taxwithholdingmethod",
        "fairmarketvalueprice", "taxes", "totalcostbasis", "realizedgainloss", "holdingperiod",
        "cashrefund", "carryforward",
    }
)

_BROKERAGE_DIVIDENDS = frozenset(
    {
        "reinvest dividend", "qual div reinvest", "cash dividend", "qualified dividend",
        "non-qualified div",
    }
)
_CASH_ACTIONS = ("wire", "atm", "visa", "schwab atm")
_DEFAULT_ADVICE = "Check it, and enter it by hand if it changed your shares or income."
_TRANSFER_ADVICE = (
    "Enter a Transfer Out from the old account and a Transfer In to the new one, with the same "
    "units, no more than 3 days apart."
)
_BROKERAGE_ADVICE = {
    "cash in lieu": "Enter a sale of the fraction of a share it paid for.",
    "journal": _TRANSFER_ADVICE,
    "security transfer": _TRANSFER_ADVICE,
    "journaled shares": _TRANSFER_ADVICE,
}
_AWARDS_ADVICE = {
    "tax reversal": "Correct the tax on the dividend it belongs to.",
    "adjustment": "Enter the correction by hand.",
    "gift": "Enter a Transfer Out.",
    "quick sale": "Enter the sale.",
    "forced quick sell": "Enter the sale.",
    "dividend reinvested": "Enter a Buy for the shares it bought.",
}


class _BadRow(Exception):
    """Why a row can't be used, in words that never repeat what the cell says."""


@dataclass(slots=True)
class _Row:
    line: int
    cells: dict[str, str]
    details: list[_Row] = field(default_factory=list)

    def get(self, heading: str) -> str:
        return self.cells.get(heading, "")

    @property
    def action(self) -> str:
        return norm_heading(self.get("action"))

    @property
    def symbol(self) -> str:
        return self.get("symbol").upper()

    @property
    def label(self) -> str:
        """Date, action, symbol and quantity: all that is shown of a row that isn't added."""
        action, symbol = self.get("action"), self.symbol
        if not _PLAIN_TEXT_RE.fullmatch(action) or (symbol and not _PLAIN_TEXT_RE.fullmatch(symbol)):
            return f"An unreadable action on line {self.line}"
        try:
            when = _dates(self.get("date"))[0].isoformat()
        except _BadRow:
            when = f"Line {self.line}"
        label = f"{when} {action}"
        if symbol:
            label += f" {symbol}"
        try:
            return f"{label}, {normalized_decimal(_number(self, 'quantity', _MAX_QUANTITY)[0])} shares"
        except _BadRow:
            return label


def _dates(text: str) -> tuple[date, date | None]:
    """The effective date, and the day it was posted when that differs."""
    match = _DATE_RE.fullmatch(text)
    if match is None:
        raise _BadRow("its date can't be read")
    try:
        first, second = (
            datetime.strptime(part, "%m/%d/%Y").date() if part else None for part in match.groups()
        )
    except ValueError as exc:
        raise _BadRow("its date can't be read") from exc
    assert first is not None
    if max(first, second or first) > today_ist():
        raise _BadRow("its date is in the future")
    return (first, None) if second is None else (second, first)


def _number(row: _Row, heading: str, limit: Decimal) -> tuple[Decimal, int]:
    """A cell's number and how many decimals it was printed with."""
    text = row.get(heading)
    match = _NUMBER_RE.fullmatch(text)
    if match is None:
        raise _BadRow(f"its {_WORDS[heading]} " + ("can't be read" if text else "is missing"))
    value = Decimal(match.group(1).replace(",", ""))
    if value > limit:
        raise _BadRow(f"its {_WORDS[heading]} is too large")
    return (-value if text.startswith("-") else value), len(match.group(2) or "")


_WORDS = {
    "quantity": "quantity",
    "price": "price",
    "fees & comm": "fee",
    "feesandcommissions": "fee",
    "amount": "amount",
    "shares": "number of shares",
    "saleprice": "sale price",
    "vestfairmarketvalue": "vest price",
    "grossproceeds": "gross proceeds",
}


def _above_zero(row: _Row, heading: str, limit: Decimal) -> tuple[Decimal, int]:
    value, places = _number(row, heading, limit)
    if value <= _ZERO:
        raise _BadRow(f"its {_WORDS[heading]} must be more than zero")
    return value, places


def _fees(row: _Row, heading: str) -> Decimal:
    if not row.get(heading):
        return _ZERO
    value, _ = _number(row, heading, _MAX_MONEY)
    if value < _ZERO:
        raise _BadRow("its fee is negative")
    return value


def _money(row: _Row, *, negative: bool = False) -> Decimal:
    value, _ = _number(row, "amount", _MAX_MONEY)
    if value == _ZERO or (value < _ZERO) != negative:
        raise _BadRow(f"its amount should be {'negative' if negative else 'more than zero'}")
    return abs(value)


def _symbol(row: _Row) -> str:
    if not _SYMBOL_RE.fullmatch(row.symbol):
        raise _BadRow("its symbol isn't a share or ETF symbol")
    return row.symbol


def _no_quantity(row: _Row) -> None:
    if row.get("quantity"):
        raise _BadRow("it has a quantity, which this kind of row shouldn't")


def _check_trade(quantity: tuple[Decimal, int], price: tuple[Decimal, int], gross: Decimal) -> None:
    """Quantity times price must be the gross amount, as closely as the printed decimals allow."""
    (units, unit_places), (each, price_places) = quantity, price
    slack = _CENT + units * Decimal(5).scaleb(-price_places - 1)
    if unit_places:
        slack += each * Decimal(5).scaleb(-unit_places - 1)
    if abs(units * each - gross) > slack:
        raise _BadRow("its quantity, price, fee and amount don't agree")


@dataclass(slots=True)
class _Import:
    """What a file turns into."""

    kind: str
    account: ParsedAccount
    events: list[ParsedEvent] = field(default_factory=list)
    instruments: dict[str, ParsedInstrument] = field(default_factory=dict)
    not_added: list[str] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)
    info_notes: list[str] = field(default_factory=list)
    interest: Decimal = _ZERO
    tax_without_symbol: Decimal = _ZERO

    def hold(self, row: _Row, advice: str) -> None:
        self.not_added.append(f"{row.label} was not added. {advice}")

    def problem(self, row: _Row, why: _BadRow, advice: str = "Enter it by hand.") -> None:
        self.not_added.append(f"{row.label} was not added, because {why}. {advice}")

    def add(
        self,
        row: _Row,
        event_type: str,
        *,
        quantity: Decimal = _ZERO,
        price: Decimal = _ZERO,
        amount: Decimal,
        fees: Decimal = _ZERO,
        same_row: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """`same_row` is what, besides the usual facts, tells two rows apart."""
        symbol = _symbol(row)
        day, posted = _dates(row.get("date"))
        instrument = us_share(symbol)
        detail = dict(detail or {})
        if posted is not None:
            detail["posted_date"] = posted.isoformat()
        self.events.append(
            ParsedEvent(
                account_key=self.account.account_key,
                instrument_key=instrument.instrument_key,
                event_type=event_type,
                trade_date=day,
                settle_date=None,
                quantity=quantity,
                price=price,
                amount=amount,
                fees=fees,
                currency="USD",
                dedup_key=compute_dedup_key(
                    event_type=event_type,
                    instrument_key=instrument.instrument_key,
                    trade_date=day,
                    quantity=quantity,
                    amount=amount,
                    external_ref=same_row,
                    currency="USD",
                ),
                detail=detail,
                description=f"Schwab {event_type} {symbol}",
            )
        )
        self.instruments[instrument.instrument_key] = instrument

    def add_each(self, rows: Iterable[_Row], add: Callable[[_Import, _Row], None]) -> None:
        for row in rows:
            try:
                add(self, row)
            except _BadRow as why:
                self.problem(row, why)

    def statement(self, unused_headings: int) -> ParsedStatement:
        if unused_headings:
            self.info_notes.append(
                f"This file has {unused_headings} column{'s' if unused_headings > 1 else ''} that "
                "Chavanni doesn't use."
            )
        warnings = self.not_added[:_ROWS_SHOWN]
        if len(self.not_added) > _ROWS_SHOWN:
            warnings.append(
                f"And {len(self.not_added) - _ROWS_SHOWN} more rows were not added. After you "
                "commit, Inbox → History lists them all."
            )
        notes = [
            f"Skipped {count} {action} row{'s' if count > 1 else ''}: cash that doesn't change "
            "your shares."
            for action, count in self.skipped.items()
        ] + self.info_notes
        listed = list(self.not_added)
        if self.interest or self.tax_without_symbol:
            amounts = []
            if self.interest:
                amounts.append(f"Credit Interest of ${self.interest:,.2f} in total")
            if self.tax_without_symbol:
                amounts.append(
                    f"US tax of ${self.tax_without_symbol:,.2f} in total (NRA Tax Adj rows without a "
                    "share symbol, usually tax on interest)"
                )
            note = (
                f"{' and '.join(amounts)} {'were' if len(amounts) > 1 else 'was'} not added. "
                "Interest is foreign income, so add it and any tax on it to your return by hand."
            )
            notes.append(note)
            listed.append(note)
        if not self.events and not warnings:
            warnings.append("This Schwab file has no trades or dividends to add.")
        return ParsedStatement(
            source_kind=self.kind,
            parser_version=PARSER_VERSION,
            accounts=[self.account],
            instruments=self.instruments,
            events=self.events,
            snapshots=[],
            warnings=[*warnings, *notes],
            info_notes=notes,
            source_facts={"rows_not_added": listed} if listed else {},
        )


# --- Which file it is ------------------------------------------------------------------------------


def _other_report(headings: set[str]) -> str | None:
    if {"award id", "share type", "available to sell"} <= headings:
        return "equity_details"
    if "symbol" in headings and {"mkt val (market value)", "qty (quantity)"} & headings:
        return "positions"
    if {"closed date", "opened date", "proceeds per share"} <= headings:
        return "realized"
    return None


def _file_kind(data: bytes) -> str | None:
    """A source kind this parser reads, the name of another Schwab report, or None."""
    if data.startswith(b"PK\x03\x04"):
        if xlsx_unpacked_size(data) > XLSX_MAX_UNPACKED_BYTES:
            return None
        try:
            for sheet in xlsx_sheet_info(data)[:5]:
                for row in peek_sheet_rows(data, str(sheet.get("path") or ""), limit=12):
                    if other := _other_report({norm_heading(cell) for cell in row}):
                        return other
        except Exception:  # noqa: BLE001 - a damaged workbook is refused by the general path
            return None
        return None
    head = decode_head_text(data).lstrip("\ufeff \t\r\n")
    if head.startswith("{"):
        named = '"BrokerageTransactions"' in head or (
            '"Transactions"' in head and '"FromDate"' in head
        )
        return "json" if named else None
    if head.startswith("<"):
        return "xml" if "BrokerageTransactions" in head or "schwab" in head.casefold() else None
    title = head.partition("\n")[0].lstrip('" ').casefold()
    if re.match(r"transactions\s+for account", title):
        return "old_layout"
    if title.startswith("realized gain/loss"):
        return "realized"
    lines = [line for line in head.splitlines()[:15] if line.strip()]
    for number, cells in enumerate(csv.reader(lines)):
        headings = {norm_heading(cell) for cell in cells}
        if number == 0 and {"action", "feesandcommissions"} <= headings:
            return AWARDS
        if number == 0 and {"action", "fees & comm"} <= headings:
            return BROKERAGE
        if other := _other_report(headings):
            return other
    return None


def detect_schwab(data: bytes, filename: str, source_kind: str | None = None) -> Detection | None:
    if source_kind is not None:
        if source_kind in SCHWAB_SOURCE_KINDS:
            return Detection(NAME, f"source_kind is '{source_kind}'", 1.0)
        return None
    kind = _file_kind(data)
    return None if kind is None else Detection(NAME, f"Schwab file ({kind})", 0.92)


# --- Reading rows ----------------------------------------------------------------------------------


def _read_rows(data: bytes, required: tuple[str, ...], bound: frozenset[str]) -> tuple[list[_Row], int]:
    """The rows by heading, and how many headings aren't used."""
    records = read_csv_strict(
        decode_statement_text(data, "This Schwab file"), ",", "This Schwab file"
    )
    records = [r for r in records if any(cell.strip() for cell in r.cells)]
    if not records:
        raise IngestionError("This Schwab file is empty.")
    headings = [norm_heading(cell) for cell in records[0].cells]
    while headings and not headings[-1]:
        headings.pop()
    counts = Counter(headings)
    for heading in required:
        if not counts[heading]:
            raise IngestionError(
                f"This Schwab file has no “{heading}” column. Download it again and leave its "
                "columns as they are."
            )
    for heading in (*required, *bound):
        if counts[heading] > 1:
            raise IngestionError(
                f"This Schwab file has more than one “{heading}” column. Download it again and "
                "leave its columns as they are."
            )
    rows = []
    for record in records[1:]:
        cells = [" ".join(cell.split()) for cell in record.cells]
        if any(len(cell) > MAX_FIELD_CHARS for cell in cells):
            raise IngestionError(
                f"This Schwab file has a cell with more than {MAX_FIELD_CHARS} characters on line "
                f"{record.line}, so it was refused."
            )
        if any(cells[len(headings) :]):
            raise IngestionError(
                f"Line {record.line} of this Schwab file has more cells than there are headings. "
                "Download it again and import it as downloaded."
            )
        rows.append(_Row(record.line, dict(zip(headings, cells, strict=False))))
    known = {*required, *bound, *_UNUSED_FIELDS}
    return rows, sum(1 for heading in headings if heading not in known)


def _oldest_first(rows: list[_Row]) -> list[_Row]:
    """Schwab lists the newest first, but the order inside a day decides which shares a sale uses."""
    days = []
    for row in rows:
        try:
            days.append(_dates(row.get("date"))[0])
        except _BadRow:
            continue
    return rows if days and days[0] < days[-1] else rows[::-1]


# --- Rows both files have --------------------------------------------------------------------------


def _add_dividends(
    out: _Import, rows: list[_Row], taxes: list[_Row], *, tax_limit: Decimal = Decimal("1")
) -> None:
    """Put each day's tax on its dividend. Only one reading may fit, or the day is held out."""
    days: dict[tuple[str, date], tuple[list[_Row], list[_Row]]] = defaultdict(lambda: ([], []))
    # A day with a row that can't be used has no figure to trust: that row may be part of its tax.
    # None stands for a symbol or date that can't be read, so the row may belong to any of them.
    unusable: set[tuple[str | None, date | None]] = set()
    for is_tax, group in ((False, rows), (True, taxes)):
        for row in group:
            symbol = day = None
            try:
                day = _dates(row.get("date"))[0]
            except _BadRow as why:
                unread = why
            try:
                symbol = _symbol(row)
            except _BadRow as why:
                unread = why
            if symbol is None or day is None:
                out.problem(row, unread)
                unusable.add((symbol, day))
                continue
            key = (symbol, day)
            if row.action == "tax reversal":
                out.hold(row, _AWARDS_ADVICE[row.action])
                unusable.add(key)
                continue
            try:
                _no_quantity(row)
                _money(row, negative=is_tax)
            except _BadRow as why:
                out.problem(row, why)
                unusable.add(key)
            else:
                days[key][is_tax].append(row)

    def add(row: _Row, tax: Decimal) -> None:
        day = _dates(row.get("date"))[0]
        detail = (
            {
                "foreign_tax_withheld": normalized_decimal(tax),
                "dividend_tax_date": day.isoformat(),
                "dividend_tax_country": "US",
            }
            if tax
            else {}
        )
        # A later file that has the tax an earlier one lacked is asked about, not dropped.
        out.add(row, "DIVIDEND", amount=_money(row), same_row=f"TAX:{normalized_decimal(tax)}", detail=detail)

    for key, (dividends, withheld) in days.items():
        if not unusable.isdisjoint(product((key[0], None), (key[1], None))):
            for row in (*dividends, *withheld):
                out.hold(
                    row,
                    "Another dividend or tax row that may belong with it can't be used, so neither "
                    "was added. Enter the dividend by hand with all its tax.",
                )
            continue
        tax = sum((_money(row, negative=True) for row in withheld), _ZERO)
        gross = sum((_money(row) for row in dividends), _ZERO)
        payouts = [row for row in dividends if out.kind == AWARDS or row.action in _BROKERAGE_DIVIDENDS]
        if not dividends:
            for row in withheld:
                out.problem(
                    row, _BadRow("no dividend of that share and date is in this file"),
                    "Add the tax to its dividend by hand.",
                )
        elif len(payouts) < len(dividends) and (withheld or not payouts):
            # A special or prior-year dividend, whose tax can't be told from an ordinary one's.
            for row in dividends:
                out.hold(
                    row,
                    "Enter the dividend by hand with its date"
                    + (" and the tax taken from it that day." if withheld else "."),
                )
            for row in withheld:
                out.hold(row, "It is tax on a dividend that was not added. Enter it with that dividend.")
        elif not withheld:
            for row in dividends:
                if row in payouts:
                    add(row, _ZERO)
                else:
                    out.hold(row, "Enter the dividend by hand with its date.")
        elif len(dividends) == 1:
            if tax > gross * tax_limit + (_CENT if tax_limit < 1 else _ZERO):
                for row in withheld:
                    out.hold(
                        row,
                        "It is too much to be tax on that day's dividend, which was added without "
                        "it. Check what the tax was for, and add it to the dividend if it belongs "
                        "there.",
                    )
                add(dividends[0], _ZERO)
            else:
                add(dividends[0], tax)
        else:
            pairs = list(
                zip(
                    sorted(dividends, key=_money),
                    sorted(withheld, key=lambda row: _money(row, negative=True)),
                    strict=False,
                )
            )
            if (
                len(dividends) == len(withheld)
                and tax <= gross * tax_limit
                and all(
                    abs(_money(t, negative=True) - _money(d) * tax / gross) <= _CENT for d, t in pairs
                )
            ):
                for row, taken in pairs:
                    add(row, _money(taken, negative=True))
            else:
                for row in (*dividends, *withheld):
                    out.hold(
                        row,
                        "That day has several dividends of this share, and the file doesn't say "
                        "which the tax was for. Enter them by hand.",
                    )


# --- Brokerage history -----------------------------------------------------------------------------


def _add_trade(out: _Import, row: _Row) -> None:
    sell = row.action == "sell"
    quantity = _above_zero(row, "quantity", _MAX_QUANTITY)
    price = _above_zero(row, "price", _MAX_PRICE)
    fees = _fees(row, "fees & comm")
    amount = _money(row, negative=not sell)
    gross = amount + fees if sell else amount - fees
    if gross <= _ZERO:
        raise _BadRow("its fee is more than its amount")
    _check_trade(quantity, price, gross)
    out.add(
        row, "SELL" if sell else "BUY", quantity=quantity[0], price=price[0], amount=gross,
        fees=fees, same_row=f"FEES:{normalized_decimal(fees)}",
    )


def _is_other_dividend(action: str) -> bool:
    words = set(re.findall(r"[a-z]+", action))
    return bool({"div", "dividend", "distribution"} & words) or "cap gain" in action


def _held_brokerage_row(out: _Import, row: _Row) -> None:
    symbol = row.symbol if _SYMBOL_RE.fullmatch(row.symbol) else "the share"
    try:
        units = normalized_decimal(_above_zero(row, "quantity", _MAX_QUANTITY)[0])
    except _BadRow:
        units = None
    if row.action == "stock split" and units and not row.get("amount"):
        out.hold(
            row,
            f"Schwab added {units} shares for a split. Record the split for {symbol} with the ratio "
            "from the company's announcement; this file doesn't give it. If the file has a Cash In "
            "Lieu row for the split, also enter a sale of the fraction of a share it paid for.",
        )
    elif row.action == "stock plan activity" and units:
        out.hold(
            row,
            f"These shares arrived from your stock plan. Add an RSU vest of exactly {units} shares "
            "in this account, with the vest date and price from Schwab. Don't subtract shares sold "
            "for tax: those sales are in this file. If this vest is already in Equity Awards, enter "
            "a Transfer Out there and a Transfer In here instead.",
        )
    else:
        out.hold(row, _BROKERAGE_ADVICE.get(row.action, _DEFAULT_ADVICE))


def _parse_brokerage(data: bytes, filename: str) -> ParsedStatement:
    digits = _ACCOUNT_DIGITS_RE.search(filename)
    if digits is None:
        raise IngestionError(
            "This Schwab file's name doesn't show which account it is from. Rename it so that it "
            "has the last 3 digits of the account the way Schwab writes them, for example "
            "Individual_XXX123_Transactions.csv, then import it again."
        )
    out = _Import(BROKERAGE, _account(f"{SCHWAB_BROKERAGE_PREFIX}{digits.group(1)}"))
    rows, extra = _read_rows(data, _BROKERAGE_FIELDS, frozenset())
    dividends: list[_Row] = []
    taxes: list[_Row] = []
    trades: list[_Row] = []
    for row in _oldest_first(rows):
        cash_only = not row.symbol and not row.get("quantity")
        if row.action in ("buy", "sell", "reinvest shares"):
            trades.append(row)
        elif row.action in _BROKERAGE_DIVIDENDS or _is_other_dividend(row.action):
            dividends.append(row)
        elif row.action == "nra tax adj" and not cash_only:
            taxes.append(row)
        elif row.action in ("credit interest", "nra tax adj") and cash_only:
            try:
                _dates(row.get("date"))
                if row.action == "credit interest":
                    out.interest += _money(row)
                else:
                    out.tax_without_symbol += _money(row, negative=True)
            except _BadRow as why:
                out.problem(row, why)
        elif (row.action == "journal" and not row.get("quantity")) or (
            cash_only and row.action.startswith(_CASH_ACTIONS)
        ):
            readable = _PLAIN_TEXT_RE.fullmatch(row.get("action"))
            out.skipped[row.get("action") if readable else "cash"] += 1
        else:
            _held_brokerage_row(out, row)
    out.add_each(trades, _add_trade)
    _add_dividends(out, dividends, taxes)
    return out.statement(extra)


# --- Equity Awards transactions --------------------------------------------------------------------


def _add_award_sale(out: _Import, row: _Row) -> None:
    quantity = _above_zero(row, "quantity", _MAX_QUANTITY)[0]
    fees = _fees(row, "feesandcommissions")
    gross = _money(row) + fees
    day = _dates(row.get("date"))[0]
    if any(row.get(heading) for heading in _SALE_FIELDS):
        raise _BadRow("its details aren't on their own lines")
    if not row.details:
        raise _BadRow("the file doesn't say which vests were sold")
    lots = []
    prices = set()
    units = proceeds = _ZERO
    for detail in row.details:
        if detail.get("type").upper() != "RS":
            raise _BadRow("it isn't only restricted stock")
        shares = _above_zero(detail, "shares", _MAX_QUANTITY)
        price = _above_zero(detail, "saleprice", _MAX_PRICE)
        vest_price = _above_zero(detail, "vestfairmarketvalue", _MAX_PRICE)[0]
        got = _above_zero(detail, "grossproceeds", _MAX_MONEY)[0]
        _check_trade(shares, price, got)
        grant = detail.get("grantid")
        if not _AWARD_RE.fullmatch(grant):
            raise _BadRow("an award number can't be read")
        vested = _dates(detail.get("vestdate"))[0]
        if vested > day:
            raise _BadRow("a vest date is after the sale")
        units += shares[0]
        proceeds += got
        prices.add(price[0])
        lots.append(
            {
                "grant": grant,
                "vest_date": vested.isoformat(),
                "vest_price": normalized_decimal(vest_price),
                "shares": normalized_decimal(shares[0]),
                "proceeds": normalized_decimal(got),
            }
        )
    if units != quantity:
        raise _BadRow("the shares of its vests don't add up to its quantity")
    if abs(proceeds - gross) > _CENT:
        raise _BadRow("the proceeds of its vests don't add up to its amount and fee")
    parts = sorted(f"{lot['grant']}/{lot['vest_date']}/{lot['shares']}" for lot in lots)
    out.add(
        row, "SELL", quantity=quantity,
        price=prices.pop() if len(prices) == 1 else gross / quantity, amount=gross, fees=fees,
        same_row=f"FEES:{normalized_decimal(fees)};{';'.join(parts)}", detail={SOLD_AWARD_LOTS_KEY: lots},
    )


def _vest_of(row: _Row) -> tuple[str, date] | None:
    """The award and vest date of a Deposit or Lapse. One vest can have both rows."""
    for detail in row.details:
        award = detail.get("awardid")
        if _AWARD_RE.fullmatch(award):
            try:
                return award, _dates(detail.get("vestdate") or row.get("date"))[0]
            except _BadRow:
                return None
    return None


def _hold_vests(out: _Import, rows: list[_Row]) -> None:
    advice = (
        "Add it as an RSU vest, with the shares you received after tax withholding. If the shares "
        "went straight to your brokerage account, add the vest there instead, once. The brokerage "
        "file shows how many arrived."
    )
    vests: dict[tuple[str, str, date], list[_Row]] = defaultdict(list)
    for row in rows:
        vest = _vest_of(row)
        if vest is None or not _SYMBOL_RE.fullmatch(row.symbol):
            out.hold(row, advice)
        else:
            vests[(row.symbol, *vest)].append(row)
    for (symbol, award, vested), same in vests.items():
        text = f"The {symbol} vest of {vested.isoformat()} (award {award}) was not added. "
        if len(same) > 1:
            text += f"The file has {len(same)} rows for it: {'; '.join(row.label for row in same)}. "
            if len({row.action for row in same}) < len(same):
                text += "Check whether they are one vest or more. "
        out.not_added.append(text + advice)


def _parse_awards(data: bytes) -> ParsedStatement:
    out = _Import(AWARDS, _account(SCHWAB_AWARDS_ACCOUNT))
    rows, extra = _read_rows(data, _AWARDS_FIELDS, frozenset({*_SALE_FIELDS, *_PARENT_FIELDS, "awardid"}))
    parents: list[_Row] = []
    for row in rows:
        if any(row.get(heading) for heading in _PARENT_FIELDS):
            parents.append(row)
        elif parents:
            parents[-1].details.append(row)
        else:
            out.not_added.append(
                f"Line {row.line} was not added, because it has the details of a sale that isn't in "
                "this file. Enter the sale by hand."
            )
    sales = [row for row in parents if row.action == "sale"]
    if sales:
        absent = [heading for heading in _SALE_FIELDS if heading not in rows[0].cells]
        if absent:
            raise IngestionError(
                f"This Schwab file has sales but no “{absent[0]}” column. Download it again and "
                "leave its columns as they are."
            )
    dividends: list[_Row] = []
    taxes: list[_Row] = []
    vests: list[_Row] = []
    for row in _oldest_first(parents):
        what = norm_heading(row.get("description"))
        plain = False
        if row.action == "sale":
            out.add_each([row], _add_award_sale)
        elif row.action == "dividend":
            dividends.append(row)
            plain = True
        elif row.action in ("tax withholding", "tax reversal"):
            taxes.append(row)
            plain = True
        elif row.action in ("journal", "wire transfer") and not row.get("quantity"):
            out.skipped[row.get("action")] += 1
            plain = True
        elif row.action == "deposit" and what in ("espp", "div reinv"):
            out.hold(
                row,
                "Enter a Buy at the market value on the purchase date."
                if what == "espp"
                else "Enter a Buy for the shares it bought.",
            )
        elif row.action in ("deposit", "lapse"):
            vests.append(row)
        else:
            out.hold(row, _AWARDS_ADVICE.get(row.action, _DEFAULT_ADVICE))
        if plain:
            for detail in row.details:
                out.not_added.append(
                    f"Line {detail.line} was not added, because it has the details of a sale but "
                    "isn't below one. Check the sale and enter it by hand."
                )
    _hold_vests(out, vests)
    _add_dividends(out, dividends, taxes, tax_limit=_MAX_DIVIDEND_TAX)
    _ask_for_vests(out)
    if symbols := {row.symbol for row in parents if _SYMBOL_RE.fullmatch(row.symbol)}:
        out.info_notes.append(check_vests_note(symbols))
    return out.statement(extra)


def _ask_for_vests(out: _Import) -> None:
    sold: dict[str, list[dict[str, str]]] = defaultdict(list)
    for ev in out.events:
        sold[ev.instrument_key].extend(ev.detail.get(SOLD_AWARD_LOTS_KEY, ()))
    for key, rows in sold.items():
        lots = sorted(sold_award_lots({SOLD_AWARD_LOTS_KEY: rows}), key=lambda lot: lot.vested)
        if not lots:
            continue
        symbol = out.instruments[key].name
        note = add_vests_request(symbol, lots[:_VESTS_SHOWN], known_missing=False)
        if len(lots) > _VESTS_SHOWN:
            note += (
                f" The file names {len(lots) - _VESTS_SHOWN} more vests of {symbol}. Each sale shows "
                "its own until they are entered."
            )
        out.info_notes.append(note)
        out.info_notes.append(
            f"Chavanni sells the oldest {symbol} shares first, so a sale can use other shares than "
            "the ones Schwab names."
        )


# --- The whole file --------------------------------------------------------------------------------


def _account(external_id: str) -> ParsedAccount:
    return ParsedAccount(
        account_key=account_key("broker", SCHWAB_INSTITUTION, external_id),
        kind="broker",
        institution=SCHWAB_INSTITUTION,
        external_id=external_id,
        detected_pan=None,
    )


def parse_schwab(
    data: bytes,
    filename: str | None = None,
    password: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement:
    if len(data) > _MAX_BYTES and not data.startswith(b"PK\x03\x04"):
        raise IngestionError(
            f"This Schwab file is larger than {_MAX_BYTES // (1024 * 1024)} MB. Export a shorter "
            "date range and import each file."
        )
    kind = _file_kind(data)
    if kind == AWARDS and source_kind != BROKERAGE:
        return _parse_awards(data)
    if kind == BROKERAGE and source_kind != AWARDS:
        return _parse_brokerage(data, filename or "")
    if kind is None or kind in SCHWAB_SOURCE_KINDS:
        raise IngestionError(
            "This file doesn't have the columns of that Schwab report. Leave the format on "
            "Auto-detect and upload the CSV as downloaded."
        )
    raise schwab_other_file_error(kind)


PARSER = Parser(NAME, detect_schwab, parse_schwab)
