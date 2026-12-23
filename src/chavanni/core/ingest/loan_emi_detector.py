"""Deterministic, local-only bank statement CSV/XLSX recurring EMI and loan detector.

Never writes to the ledger directly: returns reviewable candidates with confidence, reasons,
and matched payment dates for the user to confirm or ignore.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import sqlite3
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from statistics import median
from typing import Any

from chavanni.core.ingest.file_guidance import (
    XLSX_MAX_COLUMNS,
    XLSX_MAX_ROWS,
    XLSX_MAX_UNPACKED_BYTES,
)
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ledger.loans import LOAN_KIND, LOAN_TYPE_LABELS, extract_loan_terms
from chavanni.core.log_redaction import redact_text
from chavanni.core.rounding import to_paisa

ZERO = Decimal("0")
MAX_SCAN_HEADER_ROWS = 60
MAX_STATEMENT_ROWS = 50_000
AMOUNT_TOLERANCE_RATIO = Decimal("0.08")
DAY_OF_MONTH_SPREAD_MAX = 6

# Column header aliases across major Indian bank CSV/XLSX exports.
_DATE_HEADERS = frozenset(
    {
        "date",
        "txn date",
        "transaction date",
        "tran date",
        "posting date",
        "value date",
        "val dt",
        "date of transaction",
        "txndate",
    }
)
_NARRATION_HEADERS = frozenset(
    {
        "narration",
        "description",
        "particulars",
        "transaction remarks",
        "remarks",
        "details",
        "transaction particulars",
        "transaction details",
        "description / narration",
    }
)
_DEBIT_HEADERS = frozenset(
    {
        "withdrawal amt",
        "withdrawal amt.",
        "withdrawal",
        "withdrawal amount",
        "debit",
        "debit amt",
        "debit amt.",
        "debit amount",
        "dr",
        "dr amt",
        "dr amount",
        "amount debited",
        "paid out",
    }
)
_AMOUNT_HEADERS = frozenset({"amount", "txn amount", "transaction amount", "amount (inr)", "inr"})
_DRCR_HEADERS = frozenset({"dr/cr", "cr/dr", "type", "txn type", "transaction type", "indicator"})

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d/%m/%y",
    "%d-%m-%Y",
    "%d-%m-%y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d %b %y",
    "%d %B %Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
)

# Non-loan recurring debits explicitly suppressed to keep precision high.
_SUPPRESS_RE = re.compile(
    r"(?:"
    r"\b(?:sip|mutual\s*fund|amc|iccl|bse\s*star|nse\s*mf|mfu|camspay|kfintech|"
    r"groww|zerodha|kuvera|coin\s*by|paytm\s*money|indmoney|ppf|epf|nps|recurring\s*deposit)\b"
    r"|\b(?:lic\s+of\s+india|hdfc\s*life|icici\s*pru|sbi\s*life|max\s*life|tata\s*aia|"
    r"bajaj\s*allianz|star\s*health|niva\s*bupa|acko|insurance|policy\s*premium)\b"
    r"|\b(?:netflix|spotify|amazon\s*prime|youtube|apple\s*services|google\s*play|"
    r"airtel|jio|vodafone|act\s*fiber|bescom|tata\s*power|adani\s*elec|broadband|"
    r"house\s*rent|monthly\s*rent|society\s*maint|maintenance\s*fee)\b"
    r"|\b(?:credit\s*card|cc\s*bill|card\s*bill|card\s*payment|cred\s*club)\b"
    r")",
    re.IGNORECASE,
)

# Explicit loan / EMI / auto-debit mandate signals.
_LOAN_KEYWORD_RE = re.compile(
    r"\b(?:emi|loan|housing\s*fin|home\s*loan|car\s*loan|auto\s*loan|personal\s*loan|"
    r"edu(?:cation)?\s*loan|gold\s*loan|installment|instalment|emirec|ln[-/]|hl[-/]|al[-/]|pl[-/])\b",
    re.IGNORECASE,
)
_MANDATE_RE = re.compile(
    r"\b(?:nach|ecs|ach[\s/-]*dr|si[\s/-]*dr|autopay|auto[\s-]*debit|mandate)\b",
    re.IGNORECASE,
)

# Canonical Indian lender recognition: (pattern, canonical_lender, inferred_loan_type).
_LENDER_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\b(?:hdfc\s*ltd|hdfc\s*home|hdfc\s*hl|hdfchl)\b", re.I), "HDFC Home Loan", "home"),
    (re.compile(r"\b(?:hdfc\s*auto|hdfc\s*car|hdfc\s*al|hdfcal)\b", re.I), "HDFC Auto Loan", "car"),
    (re.compile(r"\b(?:hdfc\s*credila|credila)\b", re.I), "HDFC Credila", "education"),
    (re.compile(r"\b(?:sbi\s*home|sbihl|sbi\s*hl|sbi\s*housing)\b", re.I), "SBI Home Loan", "home"),
    (re.compile(r"\b(?:sbi\s*car|sbi\s*auto|sbial|sbi\s*al)\b", re.I), "SBI Car Loan", "car"),
    (re.compile(r"\b(?:sbi\s*edu|vidya\s*lakshmi)\b", re.I), "SBI Education Loan", "education"),
    (re.compile(r"\b(?:sbiloan|sbi\s*loan)\b", re.I), "SBI Loan", "other"),
    (re.compile(r"\b(?:icici\s*hfc|icicihfc|icici\s*home|icici\s*hl)\b", re.I), "ICICI Home Finance", "home"),
    (re.compile(r"\b(?:icici\s*auto|icici\s*car)\b", re.I), "ICICI Auto Loan", "car"),
    (re.compile(r"\b(?:icici\s*loan|iciciloan)\b", re.I), "ICICI Bank Loan", "other"),
    (re.compile(r"\b(?:lic\s*hfl|lichfl|lic\s*housing)\b", re.I), "LIC Housing Finance", "home"),
    (re.compile(r"\b(?:pnb\s*hfl|pnbhfl|pnb\s*housing)\b", re.I), "PNB Housing Finance", "home"),
    (re.compile(r"\b(?:can\s*fin|canfin)\b", re.I), "Can Fin Homes", "home"),
    (re.compile(r"\b(?:bajaj\s*housing|bhfl)\b", re.I), "Bajaj Housing Finance", "home"),
    (re.compile(r"\b(?:godrej\s*housing)\b", re.I), "Godrej Housing Finance", "home"),
    (re.compile(r"\b(?:aadhar\s*housing)\b", re.I), "Aadhar Housing Finance", "home"),
    (re.compile(r"\b(?:sammaan|indiabulls\s*housing)\b", re.I), "Sammaan Capital", "home"),
    (re.compile(r"\b(?:kotak\s*prime|kmpl|kotak\s*mahindra\s*prime)\b", re.I), "Kotak Mahindra Prime", "car"),
    (re.compile(r"\b(?:chola(?:mandalam)?)\b", re.I), "Cholamandalam Finance", "car"),
    (re.compile(r"\b(?:mahindra\s*fin|mmfsl)\b", re.I), "Mahindra Finance", "car"),
    (re.compile(r"\b(?:sundaram\s*fin)\b", re.I), "Sundaram Finance", "car"),
    (re.compile(r"\b(?:toyota\s*fin|tfsin)\b", re.I), "Toyota Financial Services", "car"),
    (re.compile(r"\b(?:avanse)\b", re.I), "Avanse Financial", "education"),
    (re.compile(r"\b(?:auxilo)\b", re.I), "Auxilo Finserve", "education"),
    (re.compile(r"\b(?:incred)\b", re.I), "InCred Finance", "education"),
    (re.compile(r"\b(?:prodigy\s*fin)\b", re.I), "Prodigy Finance", "education"),
    (re.compile(r"\b(?:bajaj\s*fin(?:serv|ance)?|bajajfin|\bbfl\b)\b", re.I), "Bajaj Finance", "personal"),
    (re.compile(r"\b(?:tata\s*cap(?:ital)?|tatacap)\b", re.I), "Tata Capital", "personal"),
    (re.compile(r"\b(?:hdb\s*fin|hdbfs)\b", re.I), "HDB Financial Services", "personal"),
    (re.compile(r"\b(?:l\s*&\s*t\s*fin|ltfs?)\b", re.I), "L&T Finance", "personal"),
    (re.compile(r"\b(?:aditya\s*birla\s*fin|abfl)\b", re.I), "Aditya Birla Finance", "personal"),
    (re.compile(r"\b(?:smfg|fullerton)\b", re.I), "SMFG India Credit", "personal"),
    (re.compile(r"\b(?:piramal\s*(?:cap|fin|housing))\b", re.I), "Piramal Finance", "personal"),
    (re.compile(r"\b(?:poonawalla)\b", re.I), "Poonawalla Fincorp", "personal"),
    (re.compile(r"\b(?:hero\s*fincorp)\b", re.I), "Hero FinCorp", "personal"),
    (re.compile(r"\b(?:cred\s*cash|cred\s*loan)\b", re.I), "CRED Cash", "personal"),
    (re.compile(r"\b(?:navi\s*fin)\b", re.I), "Navi Finserv", "personal"),
    (re.compile(r"\b(?:idfc\s*first.*(?:loan|emi)|idfcloan)\b", re.I), "IDFC First Loan", "personal"),
    (re.compile(r"\b(?:axis\s*bank.*(?:home|hl))\b", re.I), "Axis Bank Home Loan", "home"),
    (re.compile(r"\b(?:axis\s*bank.*(?:auto|car|al))\b", re.I), "Axis Bank Auto Loan", "car"),
    (re.compile(r"\b(?:axis\s*(?:bank\s*)?loan|axisloan)\b", re.I), "Axis Bank Loan", "personal"),
    (re.compile(r"\b(?:hdfc\s*bank.*(?:loan|emi))\b", re.I), "HDFC Bank Loan", "personal"),
    (re.compile(r"\b(?:muthoot)\b", re.I), "Muthoot Finance", "gold"),
    (re.compile(r"\b(?:manappuram)\b", re.I), "Manappuram Finance", "gold"),
    (re.compile(r"\b(?:volt\s*money|mirae\s*las|bajaj\s*las|lamf)\b", re.I), "Loan Against Securities", "las"),
)

_TYPE_HINT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:home\s*loan|housing|mortgage|hl[-/])\b", re.I), "home"),
    (re.compile(r"\b(?:car\s*loan|auto\s*loan|vehicle|al[-/])\b", re.I), "car"),
    (re.compile(r"\b(?:edu(?:cation)?\s*loan|student\s*loan)\b", re.I), "education"),
    (re.compile(r"\b(?:gold\s*loan)\b", re.I), "gold"),
    (re.compile(r"\b(?:loan\s*against|las[-/]|lamf)\b", re.I), "las"),
    (re.compile(r"\b(?:personal\s*loan|pl[-/]|consumer\s*durable)\b", re.I), "personal"),
)

_STRIP_NOISE_RE = re.compile(
    r"\b(?:nach|ecs|ach|dr|cr|si|emi|neft|imps|rtgs|upi|autopay|auto|debit|mandate|ref|utr|txn|id|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedBankDebit:
    row_number: int
    trade_date: date
    amount: Decimal
    narration: str


@dataclass(frozen=True, slots=True)
class DetectedEmiPayment:
    trade_date: date
    amount: Decimal
    narration: str
    already_recorded: bool = False


@dataclass(frozen=True, slots=True)
class DetectedLoanCandidate:
    candidate_id: str
    suggested_name: str
    lender: str
    loan_type: str
    loan_type_label: str
    typical_amount: Decimal
    min_amount: Decimal
    max_amount: Decimal
    typical_day: int
    occurrences_count: int
    distinct_months: int
    confidence: str  # high | medium | low
    reasons: tuple[str, ...]
    sample_narration: str
    matched_loan_id: int | None
    matched_loan_name: str | None
    payments: tuple[DetectedEmiPayment, ...]


@dataclass(frozen=True, slots=True)
class BankStatementDetectionResult:
    rows_scanned: int
    debit_rows_scanned: int
    suppressed_non_loan_rows: int
    candidates: tuple[DetectedLoanCandidate, ...]
    warnings: tuple[str, ...] = ()


def _clean_header(cell: Any) -> str:
    return " ".join(str(cell or "").strip().lower().replace("_", " ").split())


def _parse_date_cell(raw: Any) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = " ".join(str(raw or "").strip().split())
    if not text:
        return None
    # Strip trailing time portion if present (e.g. "05/01/2026 10:20:00").
    if " " in text and re.match(r"^\d{2,4}[-/.]\d{2}[-/.]\d{2,4}\s+\d{1,2}:\d{2}", text):
        text = text.split(" ", 1)[0]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_amount_cell(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, (int, float)):
        if raw != raw:  # NaN
            return None
        return Decimal(str(raw))
    text = str(raw).strip()
    if not text or text in ("-", "--", "—", "NA", "N/A", "nil", "NIL"):
        return None
    cleaned = (
        text.replace("₹", "")
        .replace("INR", "")
        .replace("Rs.", "")
        .replace("Rs", "")
        .replace(",", "")
        .strip()
    )
    # Strip trailing Dr/Cr markers when embedded in the amount cell.
    cleaned = re.sub(r"\s*(?:dr|cr)\.?$", "", cleaned, flags=re.IGNORECASE).strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1].strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _read_csv_rows(raw_bytes: bytes) -> list[list[Any]]:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw_bytes.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise IngestionError("Bank statement CSV is not readable text.") from exc
    sample = "\n".join(text.splitlines()[:40])
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[list[Any]] = []
    for idx, row in enumerate(reader, start=1):
        if idx > MAX_STATEMENT_ROWS:
            raise IngestionError(
                f"Bank statement exceeds the {MAX_STATEMENT_ROWS:,}-row detection limit."
            )
        rows.append(row)
    return rows


def _read_xlsx_rows(raw_bytes: bytes) -> list[list[Any]]:
    buf = io.BytesIO(raw_bytes)
    if not zipfile.is_zipfile(buf):
        raise IngestionError("This Excel file is not a valid .xlsx workbook.")
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf:
        total_unpacked = sum(info.file_size for info in zf.infolist())
        if total_unpacked > XLSX_MAX_UNPACKED_BYTES:
            raise IngestionError("Workbook is too large when unpacked (limit 100 MB).")
    import openpyxl

    buf.seek(0)
    wb = openpyxl.load_workbook(buf, read_only=True, data_only=True)
    try:
        sheet = wb.active
        if sheet is None:
            raise IngestionError("Workbook has no active sheet.")
        if (sheet.max_row or 0) > XLSX_MAX_ROWS or (sheet.max_column or 0) > XLSX_MAX_COLUMNS:
            raise IngestionError("Workbook exceeds safe row/column limits.")
        rows: list[list[Any]] = []
        for idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if idx > MAX_STATEMENT_ROWS:
                raise IngestionError(
                    f"Bank statement exceeds the {MAX_STATEMENT_ROWS:,}-row detection limit."
                )
            rows.append(list(row))
        return rows
    finally:
        wb.close()


def _find_table_columns(
    rows: list[list[Any]],
) -> tuple[int, int, int, int | None, int | None, int | None]:
    """Locate (header_row_idx, date_col, narration_col, debit_col, amount_col, drcr_col)."""
    scan_limit = min(len(rows), MAX_SCAN_HEADER_ROWS)
    for row_idx in range(scan_limit):
        headers = [_clean_header(c) for c in rows[row_idx]]
        date_col = next((i for i, h in enumerate(headers) if h in _DATE_HEADERS), None)
        narr_col = next((i for i, h in enumerate(headers) if h in _NARRATION_HEADERS), None)
        debit_col = next((i for i, h in enumerate(headers) if h in _DEBIT_HEADERS), None)
        amt_col = next((i for i, h in enumerate(headers) if h in _AMOUNT_HEADERS), None)
        drcr_col = next((i for i, h in enumerate(headers) if h in _DRCR_HEADERS), None)
        if date_col is not None and narr_col is not None and (debit_col is not None or amt_col is not None):
            return row_idx, date_col, narr_col, debit_col, amt_col, drcr_col
    raise IngestionError(
        "Could not find bank statement columns (expected Date, Narration/Description, and "
        "Withdrawal/Debit or Amount). Export your account statement as CSV or XLSX."
    )


def _extract_debits(rows: list[list[Any]]) -> tuple[int, list[ParsedBankDebit]]:
    header_idx, date_col, narr_col, debit_col, amt_col, drcr_col = _find_table_columns(rows)
    debits: list[ParsedBankDebit] = []
    scanned = 0
    for offset, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        if not row or all(c is None or str(c).strip() == "" for c in row):
            continue
        if date_col >= len(row) or narr_col >= len(row):
            continue
        dt = _parse_date_cell(row[date_col])
        if dt is None:
            continue
        scanned += 1
        narration = redact_text(" ".join(str(row[narr_col] or "").split()))
        if not narration:
            continue
        amount: Decimal | None = None
        if debit_col is not None and debit_col < len(row):
            val = _parse_amount_cell(row[debit_col])
            if val is not None and val > ZERO:
                amount = to_paisa(val)
        elif amt_col is not None and amt_col < len(row):
            raw_amt_cell = row[amt_col]
            val = _parse_amount_cell(raw_amt_cell)
            if val is not None and val != ZERO:
                if drcr_col is not None and drcr_col < len(row):
                    flag = str(row[drcr_col] or "").strip().lower()
                    if flag in ("dr", "debit", "d", "withdrawal", "out"):
                        amount = to_paisa(abs(val))
                elif re.search(r"\bdr\.?$", str(raw_amt_cell or "").strip(), re.I):
                    amount = to_paisa(abs(val))
                elif val < ZERO:
                    amount = to_paisa(abs(val))
        if amount is not None and amount > ZERO:
            debits.append(ParsedBankDebit(row_number=offset, trade_date=dt, amount=amount, narration=narration))
    return scanned, debits


def _identify_lender(narration: str) -> tuple[str | None, str]:
    for pat, lender, loan_type in _LENDER_RULES:
        if pat.search(narration):
            return lender, loan_type
    for pat, loan_type in _TYPE_HINT_RULES:
        if pat.search(narration):
            return None, loan_type
    return None, "other"


def _normalized_payee_token(narration: str) -> str:
    # Strip digits, dates, punctuation, and generic transfer/mandate prefixes to isolate payee.
    cleaned = re.sub(r"[^A-Za-z\s]", " ", narration)
    cleaned = _STRIP_NOISE_RE.sub(" ", cleaned)
    words = [w for w in cleaned.split() if len(w) >= 2]
    return " ".join(words[:4]).upper()


def _day_circular_spread(days: list[int]) -> int:
    if len(days) <= 1:
        return 0
    s = sorted(days)
    # Find the largest gap around the 31-day circle; spread is 31 - largest_gap.
    gaps = [s[i + 1] - s[i] for i in range(len(s) - 1)]
    gaps.append((31 - s[-1]) + s[0])
    return 31 - max(gaps)


def _cluster_by_amount(rows: list[ParsedBankDebit]) -> list[list[ParsedBankDebit]]:
    """Split rows with the same payee into amount-consistent clusters (±8% tolerance)."""
    ordered = sorted(rows, key=lambda r: (r.amount, r.trade_date))
    clusters: list[list[ParsedBankDebit]] = []
    for row in ordered:
        placed = False
        for cluster in clusters:
            anchor = cluster[0].amount
            if anchor > ZERO and abs(row.amount - anchor) / anchor <= AMOUNT_TOLERANCE_RATIO:
                cluster.append(row)
                placed = True
                break
        if not placed:
            clusters.append([row])
    return clusters


def _existing_loans_for_matching(
    conn: sqlite3.Connection | None, pan: str | None
) -> tuple[list[dict[str, Any]], dict[int, set[tuple[str, str]]]]:
    if conn is None:
        return [], {}
    params: list[Any] = [LOAN_KIND]
    pan_clause = ""
    if pan:
        pan_clause = " AND a.owner_pan = ?"
        params.append(pan)
    rows = conn.execute(
        f"""
        SELECT DISTINCT i.id, i.name, i.metadata
        FROM instruments i
        JOIN ledger_events le ON le.instrument_id = i.id
        JOIN accounts a ON a.id = le.account_id AND a.status = 'active'
        WHERE i.kind = ?{pan_clause}
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        ORDER BY i.id
        """,
        params,
    ).fetchall()
    loans: list[dict[str, Any]] = []
    existing_payments: dict[int, set[tuple[str, str]]] = defaultdict(set)
    for r in rows:
        terms = extract_loan_terms(r["metadata"])
        inst_id = int(r["id"])
        loans.append(
            {
                "id": inst_id,
                "name": str(r["name"]),
                "lender": str(terms.get("lender") or ""),
                "loan_type": str(terms.get("loan_type") or "other"),
                "emi_amount": Decimal(str(terms["emi_amount"])) if terms.get("emi_amount") else None,
            }
        )
        ev_rows = conn.execute(
            """
            SELECT le.trade_date, le.amount
            FROM ledger_events le
            WHERE le.instrument_id = ?
              AND le.event_type IN ('LOAN_PAYMENT', 'LOAN_PREPAYMENT')
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events r
                  WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
              )
            """,
            (inst_id,),
        ).fetchall()
        for ev in ev_rows:
            existing_payments[inst_id].add(
                (str(ev["trade_date"]), f"{to_paisa(Decimal(str(ev['amount']))):.2f}")
            )
    return loans, existing_payments


def _match_existing_loan(
    existing_loans: list[dict[str, Any]],
    *,
    lender: str,
    loan_type: str,
    typical_amount: Decimal,
) -> dict[str, Any] | None:
    lender_low = lender.casefold()
    best: tuple[int, dict[str, Any]] | None = None
    for ln in existing_loans:
        score = 0
        ln_lender = ln["lender"].casefold()
        ln_name = ln["name"].casefold()
        if ln_lender and (ln_lender in lender_low or lender_low in ln_lender):
            score += 3
        elif lender_low and any(tok for tok in lender_low.split() if len(tok) >= 4 and tok in ln_name):
            score += 2
        if ln["emi_amount"] is not None and ln["emi_amount"] > ZERO:
            if abs(ln["emi_amount"] - typical_amount) / ln["emi_amount"] <= AMOUNT_TOLERANCE_RATIO:
                score += 3
        if loan_type != "other" and ln["loan_type"] == loan_type:
            score += 1
        if score >= 3 and (best is None or score > best[0]):
            best = (score, ln)
    return best[1] if best is not None else None


def detect_loan_emis_from_bank_statement(
    raw_bytes: bytes,
    filename: str,
    *,
    conn: sqlite3.Connection | None = None,
    pan: str | None = None,
) -> BankStatementDetectionResult:
    """Detect recurring loan EMI debits in an uploaded bank statement CSV or XLSX."""
    lower_name = (filename or "").lower()
    if lower_name.endswith(".xlsx") or raw_bytes[:4] == b"PK\x03\x04":
        rows = _read_xlsx_rows(raw_bytes)
    else:
        rows = _read_csv_rows(raw_bytes)

    scanned, debits = _extract_debits(rows)
    if not debits:
        return BankStatementDetectionResult(
            rows_scanned=scanned,
            debit_rows_scanned=0,
            suppressed_non_loan_rows=0,
            candidates=(),
            warnings=("No debit transactions were found in this statement.",),
        )

    suppressed = 0
    grouped: dict[tuple[str, str], list[ParsedBankDebit]] = defaultdict(list)
    lender_meta: dict[tuple[str, str], tuple[str, str, bool]] = {}

    for debit in debits:
        if _SUPPRESS_RE.search(debit.narration):
            suppressed += 1
            continue
        lender, loan_type = _identify_lender(debit.narration)
        has_loan_kw = bool(_LOAN_KEYWORD_RE.search(debit.narration))
        has_mandate = bool(_MANDATE_RE.search(debit.narration))
        if lender is None and not has_loan_kw and not has_mandate:
            continue
        payee_key = lender.upper() if lender else _normalized_payee_token(debit.narration)
        if not payee_key:
            continue
        gkey = (payee_key, loan_type)
        grouped[gkey].append(debit)
        display_lender = lender or payee_key.title()
        lender_meta[gkey] = (display_lender, loan_type, lender is not None)

    existing_loans, existing_payments = _existing_loans_for_matching(conn, pan)
    candidates: list[DetectedLoanCandidate] = []

    for gkey, group_rows in grouped.items():
        display_lender, loan_type, known_lender = lender_meta[gkey]
        for cluster in _cluster_by_amount(group_rows):
            cluster.sort(key=lambda r: (r.trade_date, r.row_number))
            months = {(r.trade_date.year, r.trade_date.month) for r in cluster}
            distinct_months = len(months)
            has_loan_kw = any(_LOAN_KEYWORD_RE.search(r.narration) for r in cluster)
            has_mandate = any(_MANDATE_RE.search(r.narration) for r in cluster)
            spread = _day_circular_spread([r.trade_date.day for r in cluster])
            monthly_cadence = distinct_months >= 2 and spread <= DAY_OF_MONTH_SPREAD_MAX

            confidence: str | None = None
            reasons: list[str] = []
            if distinct_months >= 3 and monthly_cadence and (known_lender or has_loan_kw):
                confidence = "high"
            elif distinct_months >= 2 and monthly_cadence and (known_lender or has_loan_kw):
                confidence = "medium"
            elif distinct_months >= 3 and monthly_cadence and has_mandate:
                # Strict amount stability (±5%) for mandate-only recurrence without a known lender.
                min_a = min(r.amount for r in cluster)
                max_a = max(r.amount for r in cluster)
                if min_a > ZERO and (max_a - min_a) / min_a <= Decimal("0.05"):
                    confidence = "medium"
            elif known_lender and has_loan_kw:
                confidence = "low"

            if confidence is None:
                continue

            if known_lender:
                reasons.append(f"Matched known lender ({display_lender})")
            if has_loan_kw:
                reasons.append("Narration includes EMI/loan marker")
            elif has_mandate:
                reasons.append("Recurring NACH/ECS/auto-debit mandate")
            if distinct_months >= 2:
                reasons.append(
                    f"Repeats across {distinct_months} months around day {int(round(median(r.trade_date.day for r in cluster)))}"
                )

            amounts = [r.amount for r in cluster]
            typical_amt = to_paisa(Decimal(str(median(amounts))))
            typical_day = int(round(median(r.trade_date.day for r in cluster)))
            matched = _match_existing_loan(
                existing_loans,
                lender=display_lender,
                loan_type=loan_type,
                typical_amount=typical_amt,
            )
            matched_id = int(matched["id"]) if matched is not None else None
            matched_name = str(matched["name"]) if matched is not None else None
            recorded_set = existing_payments.get(matched_id, set()) if matched_id is not None else set()

            payments = tuple(
                DetectedEmiPayment(
                    trade_date=r.trade_date,
                    amount=r.amount,
                    narration=r.narration[:140],
                    already_recorded=(r.trade_date.isoformat(), f"{r.amount:.2f}") in recorded_set,
                )
                for r in cluster
            )
            type_label = LOAN_TYPE_LABELS.get(loan_type, "Loan")
            suggested_name = (
                display_lender
                if "loan" in display_lender.lower()
                else f"{display_lender} {type_label}"
            )
            cid = hashlib.sha256(
                f"{gkey[0]}|{loan_type}|{typical_amt:.2f}|{typical_day}".encode()
            ).hexdigest()[:16]
            candidates.append(
                DetectedLoanCandidate(
                    candidate_id=cid,
                    suggested_name=suggested_name,
                    lender=display_lender,
                    loan_type=loan_type,
                    loan_type_label=type_label,
                    typical_amount=typical_amt,
                    min_amount=min(amounts),
                    max_amount=max(amounts),
                    typical_day=typical_day,
                    occurrences_count=len(cluster),
                    distinct_months=distinct_months,
                    confidence=confidence,
                    reasons=tuple(reasons),
                    sample_narration=cluster[-1].narration[:140],
                    matched_loan_id=matched_id,
                    matched_loan_name=matched_name,
                    payments=payments,
                )
            )

    conf_rank = {"high": 0, "medium": 1, "low": 2}
    candidates.sort(
        key=lambda c: (conf_rank.get(c.confidence, 9), -c.distinct_months, -c.typical_amount, c.lender)
    )
    return BankStatementDetectionResult(
        rows_scanned=scanned,
        debit_rows_scanned=len(debits),
        suppressed_non_loan_rows=suppressed,
        candidates=tuple(candidates),
    )
