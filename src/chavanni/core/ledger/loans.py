"""Identity, terms, append-only replay, and freshness rules for loans (liabilities)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from chavanni.core.rounding import to_paisa

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
TWELVE = Decimal("12")

LOAN_KIND = "loan"
LIABILITY_KINDS = frozenset({LOAN_KIND})

LOAN_TYPES = ("home", "car", "education", "personal", "gold", "las", "other")
LOAN_TYPE_LABELS: dict[str, str] = {
    "home": "Home loan",
    "car": "Car / auto loan",
    "education": "Education loan",
    "personal": "Personal loan",
    "gold": "Gold loan",
    "las": "Loan against securities",
    "other": "Other loan",
}
LOAN_RATE_TYPES = ("floating", "fixed")
LOAN_EVENT_TYPES = frozenset(
    {
        "OPENING_LOT",
        "LOAN_DISBURSAL",
        "LOAN_PAYMENT",
        "LOAN_PREPAYMENT",
        "LOAN_INTEREST",
        "LOAN_CHARGE",
        "VALUATION",
    }
)

# 45 days gives a 15-day buffer past a monthly EMI cycle before flagging a stale open loan.
LOAN_STALE_PAYMENT_DAYS = 45

_EVENT_PHASE: dict[str, int] = {
    "OPENING_LOT": 0,
    "LOAN_DISBURSAL": 1,
    "LOAN_INTEREST": 2,
    "LOAN_CHARGE": 3,
    "LOAN_PAYMENT": 4,
    "LOAN_PREPAYMENT": 5,
    "VALUATION": 6,
}

_ACTIVE_EVENT_EXISTS = """
    EXISTS (
        SELECT 1 FROM ledger_events le
        WHERE le.instrument_id = i.id
          AND le.account_id = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
    )
"""

_PLEDGE_RE = re.compile(
    r"\b(?:pledge(?:d|s)?|lien\s*mark(?:ed)?|earmark(?:ed)?|margin\s+pledge|lamf|loan\s+against)\b",
    re.IGNORECASE,
)


def _indian_fy(d: date) -> str:
    start_year = d.year if d.month >= 4 else d.year - 1
    return f"{start_year}-{str(start_year + 1)[-2:]}"


def normalize_loan_reference(text: str | None) -> str:
    value = "".join((text or "").split()).upper()
    if value and not re.fullmatch(r"(?=.{1,64}$)(?=.*[A-Z0-9])[A-Z0-9/.-]+", value):
        raise ValueError(
            "Enter a loan account reference using up to 64 letters, digits, dots, slashes or hyphens."
        )
    return value


def masked_loan_reference(value: str | None) -> str | None:
    clean = (value or "").strip()
    if not clean:
        return None
    if len(clean) <= 4:
        return "••••"
    visible = min(4, len(clean) - 3)
    return "••••" + clean[-visible:]


def _parse_optional_decimal(
    raw: str | None, *, label: str, min_value: Decimal = ZERO, max_value: Decimal | None = None
) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,6})?", text):
        raise ValueError(f"Enter a valid {label}.")
    val = Decimal(text)
    if val < min_value or (max_value is not None and val > max_value):
        raise ValueError(f"Enter a valid {label}.")
    return format(val.normalize(), "f")


def _parse_optional_iso_date(raw: str | None, *, label: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Enter the {label} in YYYY-MM-DD format.") from exc
    if parsed.isoformat() != text:
        raise ValueError(f"Enter the {label} in YYYY-MM-DD format.")
    return text


def loan_terms(
    *,
    reference: str | None = None,
    loan_type: str | None = None,
    lender: str | None = None,
    rate_pct: str | None = None,
    rate_type: str | None = None,
    emi_amount: str | None = None,
    emi_day: int | str | None = None,
    tenure_months: int | str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    sanctioned_amount: str | None = None,
) -> dict[str, Any]:
    """Validate and normalize loan metadata stored under `instruments.metadata['loan']`."""
    result: dict[str, Any] = {"reference": normalize_loan_reference(reference)}

    lt = (loan_type or "other").strip().lower()
    if lt not in LOAN_TYPES:
        raise ValueError(f"Loan type must be one of: {', '.join(LOAN_TYPES)}.")
    result["loan_type"] = lt

    lender_clean = " ".join((lender or "").split())[:100]
    if lender_clean:
        result["lender"] = lender_clean

    rate_val = _parse_optional_decimal(
        rate_pct, label="annual interest rate (0 to 100%)", min_value=ZERO, max_value=HUNDRED
    )
    if rate_val is not None:
        result["rate_pct"] = rate_val

    rt = (rate_type or "").strip().lower()
    if rt:
        if rt not in LOAN_RATE_TYPES:
            raise ValueError("Rate type must be 'floating' or 'fixed'.")
        result["rate_type"] = rt

    emi_val = _parse_optional_decimal(emi_amount, label="EMI amount", min_value=Decimal("0.01"))
    if emi_val is not None:
        result["emi_amount"] = emi_val

    if emi_day is not None and str(emi_day).strip() != "":
        try:
            day_int = int(str(emi_day).strip())
        except ValueError as exc:
            raise ValueError("EMI day of month must be an integer from 1 to 31.") from exc
        if day_int < 1 or day_int > 31:
            raise ValueError("EMI day of month must be between 1 and 31.")
        result["emi_day"] = day_int

    if tenure_months is not None and str(tenure_months).strip() != "":
        try:
            tenure_int = int(str(tenure_months).strip())
        except ValueError as exc:
            raise ValueError("Tenure in months must be an integer from 1 to 600.") from exc
        if tenure_int < 1 or tenure_int > 600:
            raise ValueError("Tenure in months must be between 1 and 600.")
        result["tenure_months"] = tenure_int

    start_val = _parse_optional_iso_date(start_date, label="loan start date")
    if start_val is not None:
        result["start_date"] = start_val

    end_val = _parse_optional_iso_date(end_date, label="loan end date")
    if end_val is not None:
        if start_val is not None and end_val < start_val:
            raise ValueError(
                f"Loan end date ({end_val}) cannot be earlier than start date ({start_val})."
            )
        result["end_date"] = end_val

    sanctioned_val = _parse_optional_decimal(
        sanctioned_amount, label="sanctioned amount", min_value=Decimal("0.01")
    )
    if sanctioned_val is not None:
        result["sanctioned_amount"] = sanctioned_val

    return result


def extract_loan_terms(metadata: Mapping[str, Any] | str) -> dict[str, Any]:
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except json.JSONDecodeError:
            return {}
    if not isinstance(metadata, Mapping):
        return {}
    value = metadata.get("loan")
    return dict(value) if isinstance(value, Mapping) else {}


def validate_loan_end_date(end_date: str | None, earliest_date: date | None) -> None:
    if not end_date or earliest_date is None:
        return
    parsed = date.fromisoformat(end_date)
    if parsed < earliest_date:
        raise ValueError(
            f"Loan end date ({end_date}) cannot be earlier than the first loan event ({earliest_date.isoformat()})."
        )


def validate_loan_event(
    event_type: str,
    *,
    amount: Decimal,
    fees: Decimal,
    quantity: Decimal,
    price: Decimal,
    principal_part: Decimal | None = None,
    interest_part: Decimal | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    """Validate a loan ledger event and return normalized (principal_part, interest_part)."""
    if event_type not in LOAN_EVENT_TYPES:
        raise ValueError(
            "Loans support OPENING_LOT, LOAN_DISBURSAL, LOAN_PAYMENT, LOAN_PREPAYMENT, "
            "LOAN_INTEREST, LOAN_CHARGE, and VALUATION."
        )
    if quantity != ONE or price != ONE:
        raise ValueError("Loan events use quantity 1 and price 1 with the INR amount.")
    if fees < ZERO:
        raise ValueError("Loan fees cannot be negative.")
    if event_type == "VALUATION":
        if amount < ZERO:
            raise ValueError("Loan statement balance cannot be negative.")
        if fees != ZERO:
            raise ValueError("Loan statement balance (VALUATION) cannot carry fees.")
    else:
        if amount <= ZERO:
            raise ValueError("Enter a loan amount greater than zero.")

    if event_type != "LOAN_PAYMENT":
        if principal_part is not None or interest_part is not None:
            raise ValueError("Principal and interest split applies only to LOAN_PAYMENT events.")
        return None, None

    if principal_part is not None and principal_part < ZERO:
        raise ValueError("Principal part cannot be negative.")
    if interest_part is not None and interest_part < ZERO:
        raise ValueError("Interest part cannot be negative.")

    if principal_part is not None and interest_part is not None:
        if to_paisa(principal_part + interest_part) != to_paisa(amount):
            raise ValueError(
                "Principal part plus interest part must equal the payment amount."
            )
        return principal_part, interest_part
    if principal_part is not None:
        if principal_part > amount:
            raise ValueError("Principal part cannot exceed the payment amount.")
        return principal_part, amount - principal_part
    if interest_part is not None:
        if interest_part > amount:
            raise ValueError("Interest part cannot exceed the payment amount.")
        return amount - interest_part, interest_part
    return None, None


def loan_dedup_key(name: str, reference: str) -> str:
    if reference:
        return "LOAN:REF:" + hashlib.sha256(reference.encode()).hexdigest()
    return f"LOAN:{name.strip().upper()}"


def new_loan_basis() -> str:
    return f"LOAN:ID:{uuid.uuid4().hex}"


def earliest_loan_date(
    conn: sqlite3.Connection, account_id: int, instrument_id: int
) -> date | None:
    row = conn.execute(
        """
        SELECT MIN(le.trade_date) AS first_date
        FROM ledger_events le
        WHERE le.instrument_id = ? AND le.account_id = ? AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        """,
        (instrument_id, account_id),
    ).fetchone()
    if row is None or not row["first_date"]:
        return None
    return date.fromisoformat(str(row["first_date"]))


def find_loan(
    conn: sqlite3.Connection,
    account_id: int | None,
    name: str,
    reference: str,
) -> sqlite3.Row | None:
    if account_id is None:
        return None
    found = conn.execute(
        f"""
        SELECT i.* FROM instruments i
        WHERE i.kind = ? AND (
          (? != '' AND json_extract(i.metadata, '$.loan.reference') = ?)
          OR (? = '' AND lower(i.name) = lower(?)
              AND COALESCE(json_extract(i.metadata, '$.loan.reference'), '') = '')
        )
          AND {_ACTIVE_EVENT_EXISTS}
        ORDER BY i.id LIMIT 2
        """,
        (LOAN_KIND, reference, reference, reference, name, account_id),
    ).fetchall()
    if len(found) > 1:
        raise ValueError(
            "More than one loan matches. Select the loan or enter its unique loan reference."
        )
    return found[0] if found else None


def create_loan(
    conn: sqlite3.Connection,
    name: str,
    terms: Mapping[str, Any],
    *,
    dedup_basis: str | None = None,
) -> int:
    details = {
        **terms,
        "dedup_basis": dedup_basis or terms.get("dedup_basis") or new_loan_basis(),
    }
    return int(
        conn.execute(
            "INSERT INTO instruments (kind, name, metadata) VALUES (?, ?, ?)",
            (LOAN_KIND, name.strip(), json.dumps({"loan": details})),
        ).lastrowid
    )


def set_loan_terms(
    conn: sqlite3.Connection,
    instrument: sqlite3.Row,
    terms: Mapping[str, Any],
    *,
    name: str | None = None,
) -> None:
    metadata = json.loads(instrument["metadata"]) if instrument["metadata"] else {}
    previous = extract_loan_terms(metadata)
    metadata["loan"] = {
        **terms,
        "dedup_basis": previous.get("dedup_basis") or loan_dedup_key(instrument["name"], ""),
    }
    if name is not None and name.strip():
        conn.execute(
            "UPDATE instruments SET name = ?, metadata = ? WHERE id = ?",
            (name.strip(), json.dumps(metadata), instrument["id"]),
        )
    else:
        conn.execute(
            "UPDATE instruments SET metadata = ? WHERE id = ?",
            (json.dumps(metadata), instrument["id"]),
        )


def loan_for_account(
    conn: sqlite3.Connection, account_id: int, instrument_id: int
) -> sqlite3.Row:
    row = conn.execute(
        f"""
        SELECT i.* FROM instruments i
        JOIN accounts a ON a.id = ? AND a.status = 'active'
        WHERE i.id = ? AND i.kind = ?
          AND {_ACTIVE_EVENT_EXISTS}
        """,
        (account_id, instrument_id, LOAN_KIND, account_id),
    ).fetchone()
    if row is None:
        raise LookupError("Loan not found in this account.")
    return row


def _detail_decimal(detail: Mapping[str, Any], key: str) -> Decimal | None:
    raw = detail.get(key)
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return Decimal(str(raw).strip())
    except InvalidOperation:
        return None


@dataclass(slots=True)
class LoanBalanceState:
    """Replayed state of one loan in one account."""

    account_id: int
    instrument_id: int
    owner_pan: str | None
    total_disbursed: Decimal = ZERO
    total_principal_paid: Decimal = ZERO
    total_interest_paid: Decimal = ZERO
    total_interest_charged: Decimal = ZERO
    total_fees_paid: Decimal = ZERO
    total_payments: Decimal = ZERO
    outstanding_principal: Decimal = ZERO
    has_principal_basis: bool = False
    unsplit_payment_count: int = 0
    unsplit_payments_total: Decimal = ZERO
    first_event_date: date | None = None
    last_payment_date: date | None = None
    last_valuation_date: date | None = None
    fy_interest_paid: dict[str, Decimal] = field(default_factory=dict)

    @property
    def is_open(self) -> bool:
        if self.has_principal_basis:
            return self.outstanding_principal > ZERO
        # EMI-only loan created before opening principal is entered is still active until closed.
        return self.total_payments > ZERO


def replay_loan_events(
    events: list[Any],
    *,
    account_id: int,
    instrument_id: int,
    owner_pan: str | None,
) -> LoanBalanceState:
    """Deterministically replay append-only loan events for one (account, instrument)."""
    state = LoanBalanceState(
        account_id=account_id,
        instrument_id=instrument_id,
        owner_pan=owner_pan,
    )
    ordered = sorted(
        events,
        key=lambda ev: (ev.trade_date, _EVENT_PHASE.get(ev.event_type, 9), ev.id),
    )
    for ev in ordered:
        if state.first_event_date is None or ev.trade_date < state.first_event_date:
            state.first_event_date = ev.trade_date
        detail = ev.detail if isinstance(ev.detail, Mapping) else {}
        ev_type = ev.event_type
        if ev_type in ("OPENING_LOT", "LOAN_DISBURSAL"):
            state.total_disbursed += ev.amount
            state.outstanding_principal += ev.amount
            state.total_fees_paid += ev.fees
            state.has_principal_basis = True
        elif ev_type == "LOAN_INTEREST":
            state.total_interest_charged += ev.amount
            state.outstanding_principal += ev.amount
            state.has_principal_basis = True
        elif ev_type == "LOAN_CHARGE":
            state.total_fees_paid += ev.amount + ev.fees
        elif ev_type == "LOAN_PREPAYMENT":
            state.total_payments += ev.amount
            state.total_principal_paid += ev.amount
            state.total_fees_paid += ev.fees
            state.last_payment_date = ev.trade_date
            if state.has_principal_basis:
                state.outstanding_principal = max(ZERO, state.outstanding_principal - ev.amount)
        elif ev_type == "LOAN_PAYMENT":
            state.total_payments += ev.amount
            state.total_fees_paid += ev.fees
            state.last_payment_date = ev.trade_date
            p_part = _detail_decimal(detail, "principal_part")
            i_part = _detail_decimal(detail, "interest_part")
            if p_part is not None or i_part is not None:
                if p_part is None and i_part is not None:
                    p_part = max(ZERO, ev.amount - i_part)
                elif i_part is None and p_part is not None:
                    i_part = max(ZERO, ev.amount - p_part)
                assert p_part is not None and i_part is not None
                state.total_principal_paid += p_part
                state.total_interest_paid += i_part
                if state.has_principal_basis:
                    state.outstanding_principal = max(ZERO, state.outstanding_principal - p_part)
                fy = _indian_fy(ev.trade_date)
                state.fy_interest_paid[fy] = state.fy_interest_paid.get(fy, ZERO) + i_part
            else:
                # Never silently guess principal vs interest on unsplit EMI rows.
                state.unsplit_payment_count += 1
                state.unsplit_payments_total += ev.amount
        elif ev_type == "VALUATION":
            state.outstanding_principal = max(ZERO, ev.amount)
            state.has_principal_basis = True
            state.last_valuation_date = ev.trade_date
            # Authoritative statement balance supersedes earlier unsplit EMI uncertainty.
            state.unsplit_payment_count = 0
            state.unsplit_payments_total = ZERO
    return state


def loan_quality_issue(
    state: LoanBalanceState,
    terms: Mapping[str, Any],
    *,
    as_of: date,
) -> tuple[str | None, str | None]:
    """Return `(reason_code, plain_message)` when an open loan balance looks stale or incomplete."""
    if not state.is_open:
        return None, None

    if not state.has_principal_basis:
        return (
            "LOAN_PRINCIPAL_UNKNOWN",
            "EMI payments are recorded, but the outstanding principal is not entered yet. "
            "Record the latest statement balance or original disbursal to include it in net worth.",
        )

    end_str = terms.get("end_date")
    if isinstance(end_str, str) and end_str:
        try:
            end_d = date.fromisoformat(end_str)
        except ValueError:
            end_d = None
        if end_d is not None and end_d < as_of and state.outstanding_principal > ZERO:
            return (
                "LOAN_PAST_END_DATE",
                f"Loan end date ({end_str}) has passed, but this loan still shows an open balance. "
                "Record final payment or a ₹0 statement balance, or update the end date.",
            )

    if state.unsplit_payment_count > 0:
        plural = "s" if state.unsplit_payment_count != 1 else ""
        return (
            "LOAN_UNSPLIT_PAYMENTS",
            f"{state.unsplit_payment_count} EMI payment{plural} recorded without a principal/interest "
            "split since the last balance update. Enter your latest statement balance or add splits.",
        )

    latest_activity = state.last_payment_date or state.last_valuation_date or state.first_event_date
    if latest_activity is not None and (as_of - latest_activity).days >= LOAN_STALE_PAYMENT_DAYS:
        return (
            "LOAN_STALE_PAYMENT",
            f"No payment or balance update has been recorded since {latest_activity.isoformat()}, "
            "so the outstanding balance may be overstated.",
        )

    return None, None


def estimate_monthly_split(
    outstanding: Decimal, annual_rate_pct: Decimal, emi_amount: Decimal
) -> tuple[Decimal, Decimal] | None:
    """Return suggested (principal_part, interest_part) for one monthly EMI at reducing balance.

    Clearly advisory: actual bank interest depends on day-count conventions and reset dates.
    """
    if outstanding <= ZERO or annual_rate_pct < ZERO or emi_amount <= ZERO:
        return None
    with localcontext() as ctx:
        ctx.prec = 28
        interest = to_paisa(outstanding * annual_rate_pct / (HUNDRED * TWELVE))
        if interest > emi_amount:
            interest = to_paisa(emi_amount)
        principal = to_paisa(emi_amount - interest)
        return principal, interest


@dataclass(slots=True)
class LoanSummary:
    """Aggregated view of one loan instrument across active accounts in scope."""

    instrument_id: int
    account_id: int
    account_label: str
    owner_pan: str | None
    name: str
    lender: str | None
    loan_type: str
    loan_type_label: str
    reference_masked: str | None
    rate_pct: str | None
    rate_type: str | None
    emi_amount: Decimal | None
    emi_day: int | None
    tenure_months: int | None
    start_date: str | None
    end_date: str | None
    sanctioned_amount: Decimal | None
    total_disbursed: Decimal
    total_principal_paid: Decimal
    total_interest_paid: Decimal
    total_interest_charged: Decimal
    total_fees_paid: Decimal
    total_payments: Decimal
    outstanding_principal: Decimal | None  # None when principal basis is unknown
    is_open: bool
    unsplit_payment_count: int
    last_payment_date: date | None
    last_valuation_date: date | None
    fy_interest_paid: dict[str, Decimal]
    quality_code: str | None
    quality_note: str | None


@dataclass(frozen=True, slots=True)
class PledgeLoanHint:
    """Portfolio-native hint when CAS/CDSL records show pledged/lien securities."""

    instrument_id: int
    instrument_name: str
    account_label: str
    trade_date: str
    snippet: str


def compute_loans(
    ledger: Any,
    replay: Any,
    *,
    pan: str | None = None,
    include_closed: bool = True,
) -> list[LoanSummary]:
    """Compute loan summaries for the requested PAN scope (or family when `pan=None`)."""
    out: list[LoanSummary] = []
    loan_balances: Mapping[tuple[int, int], LoanBalanceState] = getattr(replay, "loan_balances", {})
    for (account_id, instrument_id), state in loan_balances.items():
        acc = ledger.accounts.get(account_id)
        inst = ledger.instruments.get(instrument_id)
        if acc is None or inst is None or inst.kind != LOAN_KIND:
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        if not include_closed and not state.is_open:
            continue
        terms = extract_loan_terms(inst.metadata)
        lt = str(terms.get("loan_type") or "other")
        if lt not in LOAN_TYPE_LABELS:
            lt = "other"
        emi_raw = terms.get("emi_amount")
        sanctioned_raw = terms.get("sanctioned_amount")
        q_code, q_note = loan_quality_issue(state, terms, as_of=ledger.as_of)
        out.append(
            LoanSummary(
                instrument_id=instrument_id,
                account_id=account_id,
                account_label=acc.display_label,
                owner_pan=acc.owner_pan,
                name=inst.name,
                lender=terms.get("lender") or None,
                loan_type=lt,
                loan_type_label=LOAN_TYPE_LABELS[lt],
                reference_masked=masked_loan_reference(terms.get("reference")),
                rate_pct=str(terms["rate_pct"]) if terms.get("rate_pct") else None,
                rate_type=str(terms["rate_type"]) if terms.get("rate_type") else None,
                emi_amount=Decimal(str(emi_raw)) if emi_raw else None,
                emi_day=int(terms["emi_day"]) if terms.get("emi_day") is not None else None,
                tenure_months=(
                    int(terms["tenure_months"]) if terms.get("tenure_months") is not None else None
                ),
                start_date=str(terms["start_date"]) if terms.get("start_date") else None,
                end_date=str(terms["end_date"]) if terms.get("end_date") else None,
                sanctioned_amount=Decimal(str(sanctioned_raw)) if sanctioned_raw else None,
                total_disbursed=state.total_disbursed,
                total_principal_paid=state.total_principal_paid,
                total_interest_paid=state.total_interest_paid,
                total_interest_charged=state.total_interest_charged,
                total_fees_paid=state.total_fees_paid,
                total_payments=state.total_payments,
                outstanding_principal=(
                    state.outstanding_principal if state.has_principal_basis else None
                ),
                is_open=state.is_open,
                unsplit_payment_count=state.unsplit_payment_count,
                last_payment_date=state.last_payment_date,
                last_valuation_date=state.last_valuation_date,
                fy_interest_paid=dict(sorted(state.fy_interest_paid.items())),
                quality_code=q_code,
                quality_note=q_note,
            )
        )
    out.sort(
        key=lambda item: (
            0 if item.is_open else 1,
            -(item.outstanding_principal if item.outstanding_principal is not None else Decimal("-1")),
            item.name.casefold(),
            item.instrument_id,
        )
    )
    return out


def detect_pledge_loan_hints(ledger: Any, *, pan: str | None = None) -> list[PledgeLoanHint]:
    """Surface a hint when CAS/CDSL ledger events contain pledge/lien markers for holdings."""
    hints: list[PledgeLoanHint] = []
    seen_instruments: set[int] = set()
    for ev in ledger.events:
        inst = ledger.instruments.get(ev.instrument_id)
        acc = ledger.accounts.get(ev.account_id)
        if inst is None or acc is None or inst.kind == LOAN_KIND:
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        if ev.instrument_id in seen_instruments:
            continue
        detail = ev.detail if isinstance(ev.detail, Mapping) else {}
        text = " ".join(
            str(detail.get(k, ""))
            for k in ("narration", "description", "remarks", "raw_type", "cdsl_code")
            if detail.get(k)
        )
        if text and _PLEDGE_RE.search(text):
            seen_instruments.add(ev.instrument_id)
            snippet = " ".join(text.split())[:120]
            hints.append(
                PledgeLoanHint(
                    instrument_id=ev.instrument_id,
                    instrument_name=inst.name,
                    account_label=acc.display_label,
                    trade_date=ev.trade_date.isoformat(),
                    snippet=snippet,
                )
            )
    return hints
