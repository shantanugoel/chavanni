"""Universal Chavanni CSV parser for Indian stocks, MFs, SGB, EPF, PPF, and opening lots."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, DecimalException, localcontext
from typing import Any

from chavanni.core.export_format import (
    EVENT_COLUMNS,
    EXPORT_FORMAT_VERSION_TEXT,
    unescape_csv_cell,
)
from chavanni.core.ingest.models import (
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedStatement,
    compute_dedup_key,
)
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

PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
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
    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise IngestionError("Chavanni CSV is empty or missing a header row.")

    headers = {str(h).strip().lower() for h in reader.fieldnames if h}
    is_export_csv = "format_version" in headers
    if is_export_csv:
        missing = [c for c in EVENT_COLUMNS if c not in headers]
        if missing:
            raise IngestionError(
                "Chavanni export CSV is missing column(s): " + ", ".join(missing) + "."
            )
    if "trade_date" not in headers:
        raise IngestionError("Chavanni CSV missing required 'trade_date' column.")
    if not (headers & {"name", "ticker", "isin"}):
        raise IngestionError("Chavanni CSV must contain at least one of 'name', 'ticker', or 'isin'.")

    accounts_map: dict[str, ParsedAccount] = {}
    instruments: dict[str, ParsedInstrument] = {}
    events: list[ParsedEvent] = []
    warnings: list[str] = []
    seen_occ: dict[tuple[str, str], int] = defaultdict(int)

    def _detail_bool(value: str, field: str) -> bool | None:
        text = (value or "").strip().lower()
        if text == "":
            return None
        if text in ("true", "1", "yes"):
            return True
        if text in ("false", "0", "no"):
            return False
        raise ValueError(f"{field} must be true or false.")

    for row_num, raw in enumerate(reader, start=2):
        if is_export_csv:
            row = {
                str(k).strip().lower(): unescape_csv_cell(str(v or ""))
                for k, v in raw.items()
                if k
            }
        else:
            row = {str(k).strip().lower(): str(v or "").strip() for k, v in raw.items() if k}
        if not any(value.strip() for value in row.values()):
            continue
        if is_export_csv and row.get("format_version") != EXPORT_FORMAT_VERSION_TEXT:
            raise IngestionError(
                f"Chavanni CSV row {row_num}: unknown format version "
                f"'{row.get('format_version', '')}'. This version reads format version "
                f"{EXPORT_FORMAT_VERSION_TEXT}."
            )

        ev_type = (row.get("event_type") or "BUY").strip().upper()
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

        ext_acc = row.get("account") or ("MANUAL" if not pan else f"MANUAL-{pan[-4:]}")
        institution = row.get("institution") or ("Manual" if inst_kind in ("epf", "ppf", "custom") else "Broker")
        acc_kind = "fixed_income" if inst_kind in ("epf", "ppf", "custom") else "demat"
        acc_key = f"{acc_kind}:{institution}:{ext_acc}"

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
            t_date = parse_event_date(row.get("trade_date", "").strip())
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
            detail: dict[str, Any] = {}
            detail_raw = (row.get("detail_json") or row.get("detail") or "").strip()
            if detail_raw:
                try:
                    parsed_detail = json.loads(detail_raw)
                except json.JSONDecodeError as exc:
                    raise ValueError("detail_json is not valid JSON.") from exc
                if not isinstance(parsed_detail, dict):
                    raise ValueError("detail_json must be a JSON object.")
                detail.update(parsed_detail)
            employee_amount = (row.get("employee_amount") or "").strip() or (
                str(detail["employee_amount"]) if detail.get("employee_amount") is not None else None
            )
            employer_amount = (row.get("employer_amount") or "").strip() or (
                str(detail["employer_amount"]) if detail.get("employer_amount") is not None else None
            )
            taxable_corpus = (row.get("taxable_corpus") or "").strip() or (
                str(detail["taxable_corpus"]) if detail.get("taxable_corpus") is not None else None
            )
            epf_detail = validate_epf_amounts(
                event_type=ev_type,
                instrument_kind=inst_kind,
                total=amount,
                employee_amount=employee_amount,
                employer_amount=employer_amount,
            )
            opening_detail = validate_epf_opening_balance(
                event_type=ev_type,
                instrument_kind=inst_kind,
                total=amount,
                trade_date=t_date,
                taxable_corpus=taxable_corpus,
            )
            if not is_export_csv:
                detail.update(epf_detail)
                detail.update(opening_detail)
            settle_raw = (row.get("settle_date") or "").strip()
            settle_date: date | None = None
            if settle_raw:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", settle_raw):
                    raise ValueError("settle_date must be a date written YYYY-MM-DD.")
                settle_date = date.fromisoformat(settle_raw)
            for flag in ("cost_known", "acquired_known"):
                flag_value = _detail_bool(row.get(flag, ""), flag)
                if flag_value is not None:
                    if is_export_csv and isinstance(detail.get(flag), bool):
                        pass
                    else:
                        detail[flag] = flag_value
            acquired_raw = (row.get("original_acq_date") or "").strip() or (
                str(detail["original_acq_date"])
                if detail.get("original_acq_date") is not None
                else ""
            )
            if acquired_raw:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", acquired_raw):
                    raise ValueError("original_acq_date must be a date written YYYY-MM-DD.")
                date.fromisoformat(acquired_raw)
                if not is_export_csv or "original_acq_date" not in detail:
                    detail["original_acq_date"] = acquired_raw
            stt_raw = (row.get("stt") or "").strip() or (
                str(detail["stt"]) if detail.get("stt") is not None else ""
            )
            if stt_raw:
                if not is_export_csv or "stt" not in detail:
                    detail["stt"] = stt_raw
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
                settle_date=settle_date,
                quantity=qty,
                price=price,
                amount=amount,
                fees=fees,
                currency=(row.get("currency") or "INR").strip() or "INR",
                dedup_key=dkey,
                occurrence_index=occ,
                detail=detail,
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
