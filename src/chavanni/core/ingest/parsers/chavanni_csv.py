"""Universal Chavanni CSV parser for Indian stocks, MFs, SGB, EPF, PPF, and opening lots."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date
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

PARSER_VERSION = "chavanni-csv-v6"

ALLOWED_KINDS = frozenset({"equity", "etf", "mutual_fund", "sgb", "epf", "ppf", "custom", "nps"})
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
        name = row.get("name") or ticker or isin or row.get("scheme_code", "").upper() or ""
        if not name:
            raise IngestionError(f"Chavanni CSV row {row_num}: missing instrument name, ticker, and isin.")

        pan = row.get("pan", "").upper() or None
        if pan is not None and not PAN_RE.match(pan):
            raise IngestionError(f"Chavanni CSV row {row_num}: invalid PAN format '{pan}'.")

        nps_details: dict[str, str] = {}
        nps_tier: str | None = None
        if inst_kind == "nps":
            from chavanni.core.nps import (
                parse_nps_metadata,
                validate_nps_contribution_amounts,
            )

            try:
                parsed_nps = parse_nps_metadata(
                    scheme_code=row.get("scheme_code") or row.get("ticker") or "",
                    pension_fund_manager=row.get("pension_fund_manager") or "",
                    asset_class=row.get("asset_class") or "",
                    tier=row.get("nps_tier") or row.get("tier") or "",
                )
                nps_tier = parsed_nps.tier
                nps_details = parsed_nps.as_metadata()
            except ValueError as exc:
                raise IngestionError(f"Chavanni CSV row {row_num}: {exc}") from exc
            if not name or name in (ticker or "", isin or "", (row.get("scheme_code") or "").upper()):
                name = (
                    f"{nps_details['pension_fund_manager']} NPS "
                    f"{('Scheme ' + nps_details['asset_class'] + ' ') if nps_details.get('asset_class') else ''}"
                    f"Tier {nps_details['tier']}"
                )
            ticker = ticker or nps_details["scheme_code"]
            if row.get("pran"):
                if row.get("account") and row.get("account") != row.get("pran"):
                    raise IngestionError(
                        f"Chavanni CSV row {row_num}: give the PRAN in either 'account' or 'pran', not two different values."
                    )
                account_value = row.get("pran") or ""
            else:
                account_value = row.get("account") or ""
            acc_kind, institution, ext_acc = manual_account_identity(
                pan=pan,
                account=account_value,
                inst_kind=inst_kind,
                institution="",
                nps_tier=nps_tier,
            )
        else:
            if row.get("scheme_code") or row.get("pension_fund_manager") or row.get("nps_tier") or row.get("asset_class"):
                raise IngestionError(
                    f"Chavanni CSV row {row_num}: NPS scheme columns apply only to kind 'nps'."
                )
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

        inst_key = (
            f"NPS:{nps_details['scheme_code']}:{nps_details['tier']}"
            if inst_kind == "nps" and nps_details
            else (isin or f"{inst_kind.upper()}:{ticker or name.upper()}")
        )
        if inst_key not in instruments:
            instruments[inst_key] = ParsedInstrument(
                instrument_key=inst_key,
                kind=inst_kind,
                isin=isin,
                amfi_code=row.get("amfi_code") or None,
                ticker=ticker,
                exchange=row.get("exchange") or ("NSE" if inst_kind in ("equity", "etf") else None),
                name=name,
                amc=nps_details.get("pension_fund_manager") if nps_details else None,
                category="NPS" if inst_kind == "nps" else None,
                sub_category=f"Tier {nps_details['tier']}" if nps_details else None,
                metadata=dict(nps_details),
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
            if inst_kind == "nps":
                detail = validate_nps_contribution_amounts(
                    event_type=ev_type,
                    total=amount,
                    employee_amount=row.get("employee_amount") or None,
                    employer_amount=row.get("employer_amount") or None,
                    voluntary_amount=row.get("voluntary_amount") or None,
                )
                if row.get("nps_charge") and row.get("nps_charge").strip().lower() in ("1", "true", "yes"):
                    if ev_type != "TRANSFER_OUT":
                        raise ValueError("nps_charge applies only to a TRANSFER_OUT row.")
                    detail["nps_charge"] = True
                if row.get("nps_scheme_change") and row.get("nps_scheme_change").strip().lower() in ("1", "true", "yes"):
                    if ev_type not in ("TRANSFER_OUT", "TRANSFER_IN"):
                        raise ValueError("nps_scheme_change applies only to TRANSFER_OUT or TRANSFER_IN.")
                    detail["nps_scheme_change"] = True
                if ev_type in ("TRANSFER_IN", "TRANSFER_OUT") and not detail.get("nps_charge"):
                    # NPS transfers are moves inside NPS (cost carried), never taxable sales.
                    detail["nps_scheme_change"] = True
                for optional_key in ("original_acq_date", "cost_known", "acquired_known"):
                    if row.get(optional_key):
                        detail[optional_key] = row[optional_key].strip()
                    if optional_key == "original_acq_date" and optional_key in detail:
                        try:
                            date.fromisoformat(detail[optional_key])
                        except ValueError as exc:
                            raise ValueError("original_acq_date must be YYYY-MM-DD.") from exc
                    if optional_key in ("cost_known", "acquired_known") and optional_key in detail:
                        low = str(detail[optional_key]).strip().lower()
                        if low not in ("true", "false"):
                            raise ValueError(f"{optional_key} must be true or false.")
                        detail[optional_key] = low == "true"
            else:
                detail = validate_epf_amounts(
                    event_type=ev_type,
                    instrument_kind=inst_kind,
                    total=amount,
                    employee_amount=row.get("employee_amount") or None,
                    employer_amount=row.get("employer_amount") or None,
                )
                detail.update(
                    validate_epf_opening_balance(
                        event_type=ev_type,
                        instrument_kind=inst_kind,
                        total=amount,
                        trade_date=t_date,
                        taxable_corpus=row.get("taxable_corpus") or None,
                    )
                )
                if row.get("voluntary_amount") or row.get("nps_charge") or row.get("nps_scheme_change"):
                    raise ValueError("NPS columns apply only to kind 'nps'.")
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
