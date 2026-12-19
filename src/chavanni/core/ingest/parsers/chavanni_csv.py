"""Universal Chavanni CSV parser for Indian stocks, MFs, SGB, EPF, PPF, and opening lots."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from decimal import Decimal, DecimalException, localcontext

from chavanni.core.export_format import (
    LEDGER_CSV_SPREADSHEET_MESSAGE,
    looks_like_exported_ledger_csv,
)
from chavanni.core.ingest.accounts import (
    PAN_RE,
    account_key,
    manual_account_identity,
)
from chavanni.core.ingest.models import (
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedStatement,
    compute_dedup_key,
)
from chavanni.core.ingest.parsers.interface import Detection, Parser
from chavanni.core.ledger.mutations import (
    QUANTITY_REQUIRED_EVENT_TYPES,
    check_event_decimal_bounds,
    parse_event_date,
    parse_event_decimal,
    validate_epf_amounts,
    validate_epf_opening_balance,
    validate_event_values,
)

PARSER_VERSION = "chavanni-csv-v5"

ALLOWED_KINDS = frozenset({"equity", "etf", "mutual_fund", "sgb", "epf", "ppf", "custom"})
ALLOWED_EVENT_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SELL",
        "DIVIDEND",
        "DIVIDEND_REINVEST",
        "SWITCH_IN",
        "SWITCH_IN_MERGER",
        "SWITCH_OUT",
        "SWITCH_OUT_MERGER",
        "SEGREGATION",
        "REDEMPTION",
        "SGB_ISSUE",
        "CONTRIBUTION",
        "WITHDRAWAL",
        "INTEREST",
        "VALUATION",
        "TRANSFER_IN",
        "TRANSFER_OUT",
        "RSU_VEST",
    }
)


def parse_chavanni_csv(data: bytes) -> ParsedStatement:
    """Parse universal Chavanni CSV (account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees)."""
    if looks_like_exported_ledger_csv(data):
        raise IngestionError(LEDGER_CSV_SPREADSHEET_MESSAGE)
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise IngestionError("Chavanni CSV is not valid UTF-8 text.") from exc
    # Accept CR-only and CRLF line endings as normal rows.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        try:
            raw_header = next(reader)
        except StopIteration as exc:
            raise IngestionError("Chavanni CSV is empty or missing a header row.") from exc
    except csv.Error as exc:
        raise IngestionError(f"Chavanni CSV could not be read: {exc}") from exc

    raw_header = [str(h) for h in raw_header]
    if not raw_header or not any(h.strip() for h in raw_header):
        raise IngestionError("Chavanni CSV is empty or missing a header row.")
    fieldnames = [h.strip().lower() for h in raw_header]
    headers = {h for h in fieldnames if h}
    if "format_version" in headers:
        raise IngestionError(LEDGER_CSV_SPREADSHEET_MESSAGE)
    if "trade_date" not in headers:
        raise IngestionError("Chavanni CSV missing required 'trade_date' column.")
    if not (headers & {"name", "ticker", "isin"}):
        raise IngestionError("Chavanni CSV must contain at least one of 'name', 'ticker', or 'isin'.")

    accounts_map: dict[str, ParsedAccount] = {}
    instruments: dict[str, ParsedInstrument] = {}
    events: list[ParsedEvent] = []
    warnings: list[str] = []
    seen_occ: dict[tuple[str, str], int] = defaultdict(int)

    try:
        rows = list(enumerate(reader, start=2))
    except csv.Error as exc:
        raise IngestionError(f"Chavanni CSV could not be read: {exc}") from exc

    for row_num, cells in rows:
        if not cells or not any(str(cell).strip() for cell in cells):
            continue
        if len(cells) < len(fieldnames):
            raise IngestionError(
                f"Chavanni CSV row {row_num}: has fewer columns than the header."
            )
        if len(cells) > len(fieldnames):
            raise IngestionError(
                f"Chavanni CSV row {row_num}: has more columns than the header."
            )
        row = {
            fieldnames[idx]: str(cell or "").strip()
            for idx, cell in enumerate(cells)
            if fieldnames[idx]
        }
        if not any(row.values()):
            continue

        ev_type = (row.get("event_type") or "BUY").upper()
        if ev_type not in ALLOWED_EVENT_TYPES:
            raise IngestionError(f"Chavanni CSV row {row_num}: unsupported event_type '{ev_type}'.")

        inst_kind = (row.get("kind") or "equity").lower()
        if inst_kind not in ALLOWED_KINDS:
            raise IngestionError(f"Chavanni CSV row {row_num}: unsupported asset kind '{inst_kind}'.")

        isin = row.get("isin", "").upper() or None
        ticker = row.get("ticker", "").upper() or None
        name = row.get("name") or ticker or isin or ""
        if not name:
            raise IngestionError(f"Chavanni CSV row {row_num}: missing instrument name, ticker, and isin.")

        pan = row.get("pan", "").upper() or None
        if pan is not None and not PAN_RE.match(pan):
            raise IngestionError(f"Chavanni CSV row {row_num}: invalid PAN format '{pan}'.")

        acc_kind, institution, ext_acc = manual_account_identity(
            pan=pan,
            account=row.get("account") or "",
            inst_kind=inst_kind,
            institution=row.get("institution") or "",
        )
        acc_key = account_key(acc_kind, institution, ext_acc)

        if acc_key not in accounts_map:
            accounts_map[acc_key] = ParsedAccount(
                account_key=acc_key,
                kind=acc_kind,
                institution=institution,
                external_id=ext_acc,
                detected_pan=pan,
            )

        inst_key = isin or f"{inst_kind.upper()}:{ticker or name.upper()}"
        if inst_key not in instruments:
            instruments[inst_key] = ParsedInstrument(
                instrument_key=inst_key,
                kind=inst_kind,
                isin=isin,
                amfi_code=row.get("amfi_code") or None,
                ticker=ticker,
                exchange=row.get("exchange") or ("NSE" if inst_kind in ("equity", "etf") else None),
                name=name,
            )

        try:
            t_date = parse_event_date(row.get("trade_date", ""))
            qty_raw = row.get("quantity", "").strip()
            if not qty_raw and ev_type in QUANTITY_REQUIRED_EVENT_TYPES:
                raise ValueError("Fill in the quantity: it is missing or blank.")
            qty = parse_event_decimal("quantity", qty_raw or "0")
            price = parse_event_decimal("price", row.get("price", "").strip() or "0")
            amount_raw = row.get("amount", "").strip()
            amount_derived = not amount_raw
            if amount_raw:
                amount = parse_event_decimal("amount", amount_raw)
            else:
                try:
                    with localcontext() as ctx:
                        ctx.prec = 60
                        amount = (qty * price).quantize(Decimal("0.01"))
                except DecimalException as exc:
                    raise ValueError(
                        "Could not calculate the amount from quantity × price. Check the numbers."
                    ) from exc
                amount = check_event_decimal_bounds("amount", amount)
            fees = parse_event_decimal("fees", row.get("fees", "").strip() or "0")
            validate_event_values(
                ev_type,
                qty,
                price,
                amount,
                amount_derived=amount_derived,
            )
            epf_detail = validate_epf_amounts(
                event_type=ev_type,
                instrument_kind=inst_kind,
                total=amount,
                employee_amount=row.get("employee_amount") or None,
                employer_amount=row.get("employer_amount") or None,
            )
            epf_detail.update(
                validate_epf_opening_balance(
                    event_type=ev_type,
                    instrument_kind=inst_kind,
                    total=amount,
                    trade_date=t_date,
                    taxable_corpus=row.get("taxable_corpus") or None,
                )
            )
        except ValueError as exc:
            raise IngestionError(f"Chavanni CSV row {row_num}: {exc}") from exc

        dkey = compute_dedup_key(
            event_type=ev_type,
            instrument_key=inst_key,
            trade_date=t_date,
            quantity=qty,
            amount=amount,
        )
        occ = seen_occ[(acc_key, dkey)]
        seen_occ[(acc_key, dkey)] += 1
        events.append(
            ParsedEvent(
                account_key=acc_key,
                instrument_key=inst_key,
                event_type=ev_type,
                trade_date=t_date,
                settle_date=None,
                quantity=qty,
                price=price,
                amount=amount,
                fees=fees,
                dedup_key=dkey,
                occurrence_index=occ,
                detail=epf_detail,
                description=f"CSV {ev_type} {name}",
            )
        )

    if not events:
        warnings.append("Chavanni CSV contained no transaction rows.")

    return ParsedStatement(
        source_kind="chavanni_csv",
        parser_version=PARSER_VERSION,
        accounts=list(accounts_map.values()),
        instruments=instruments,
        events=events,
        snapshots=[],
        warnings=warnings,
    )


NAME = "chavanni_csv"


def detect(data: bytes, filename: str, source_kind: str | None = None) -> Detection | None:
    if source_kind is not None:
        if source_kind == NAME:
            return Detection(NAME, f"source_kind is '{source_kind}'", 1.0)
        return None
    lower = filename.lower()
    if lower.endswith(".csv") or lower.endswith(".txt"):
        return Detection(NAME, "CSV/text file fallback", 0.2)
    return None


def parse(
    data: bytes,
    filename: str | None = None,
    password: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement:
    return parse_chavanni_csv(data)


PARSER = Parser(NAME, detect, parse)
