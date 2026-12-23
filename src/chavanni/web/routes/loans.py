"""Loans (liabilities) management and bank-statement recurring EMI detection routes."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.accounts import manual_account_identity, normalize_account_name
from chavanni.core.ingest.loan_emi_detector import detect_loan_emis_from_bank_statement
from chavanni.core.ingest.models import IngestionError, compute_dedup_key
from chavanni.core.ingest.pipeline.common import MAX_UPLOAD_BYTES
from chavanni.core.ledger.loans import (
    LOAN_KIND,
    compute_loans,
    create_loan,
    detect_pledge_loan_hints,
    earliest_loan_date,
    estimate_monthly_split,
    extract_loan_terms,
    loan_dedup_key,
    loan_for_account,
    loan_terms,
    masked_loan_reference,
    set_loan_terms,
    validate_loan_end_date,
    validate_loan_event,
)
from chavanni.core.ledger.mutations import (
    check_event_decimal_bounds,
    parse_event_date,
    parse_event_decimal,
)
from chavanni.core.ledger.save_keys import (
    SaveKeyConflict,
    SaveKeyGone,
    clean_save_key,
    find_event_rows,
    fingerprint_request_body,
    require_event_rows_active,
    with_save_meta,
)
from chavanni.core.ledger.user_actions import added_origin, record_added_row
from chavanni.core.rounding import to_paisa
from chavanni.web.auth import require_full_session
from chavanni.web.presenters import _event_dto, _scope_pan
from chavanni.web.routes.common import DbDep, get_config, get_ledger_cache
from chavanni.web.schemas import (
    BankEmiCandidateDto,
    BankEmiPaymentDto,
    BankStatementDetectResponse,
    ConfirmDetectedLoansRequest,
    ConfirmDetectedLoansResponse,
    LoanChangeResponse,
    LoanCreateRequest,
    LoanCreateResponse,
    LoanDto,
    LoanEventRequest,
    LoanEventResponse,
    LoanSummaryResponse,
    LoanUpdateRequest,
    PledgeLoanHintDto,
)

router = APIRouter()

_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
ZERO = Decimal("0")


def _clean_pan(value: str) -> str:
    pan = str(value or "").strip().upper()
    if not _PAN_RE.match(pan):
        raise HTTPException(status_code=400, detail="PAN must match format ABCDE1234F.")
    return pan


def _ensure_pan(conn, pan: str, now: str) -> None:
    if conn.execute("SELECT 1 FROM pans WHERE pan = ?", (pan,)).fetchone() is None:
        is_first = conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 0
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
            (pan, f"Member {pan[-4:]}", 1 if is_first else 0, now),
        )


def _resolve_or_create_loan_account(
    conn,
    *,
    pan: str,
    account_id: int | None,
    lender: str | None,
    account_external_id: str | None,
    now: str,
) -> int:
    if account_id is not None:
        row = conn.execute(
            "SELECT * FROM accounts WHERE id = ? AND status = 'active'",
            (int(account_id),),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Account not found.")
        if row["owner_pan"] and str(row["owner_pan"]).upper() != pan:
            raise HTTPException(status_code=400, detail="That account belongs to another PAN.")
        if str(row["kind"]) != "fixed_income":
            raise HTTPException(
                status_code=400,
                detail="Loans must be recorded under a fixed-income or manual loan account.",
            )
        return int(row["id"])

    ext_name = (
        normalize_account_name(account_external_id, field="Account name")
        if account_external_id and account_external_id.strip()
        else ""
    )
    inst_name = " ".join((lender or "").split())[:100] or "Loans"
    acc_kind, institution, ext_acc = manual_account_identity(
        pan=pan,
        account=ext_name or f"LOANS-{pan[-4:]}",
        inst_kind=LOAN_KIND,
        institution=inst_name,
    )
    existing = conn.execute(
        """
        SELECT id, owner_pan FROM accounts
        WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'
        """,
        (acc_kind, institution, ext_acc),
    ).fetchone()
    if existing is not None:
        if existing["owner_pan"] and str(existing["owner_pan"]).upper() != pan:
            ext_acc = f"{ext_acc}-{pan[-4:]}"
            existing = conn.execute(
                """
                SELECT id, owner_pan FROM accounts
                WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'
                """,
                (acc_kind, institution, ext_acc),
            ).fetchone()
        if existing is not None:
            return int(existing["id"])
    cur = conn.execute(
        """
        INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, owner_confirmed_at, status, created_at)
        VALUES (?, ?, ?, ?, 'single', ?, 'active', ?)
        """,
        (acc_kind, institution, ext_acc, pan, now, now),
    )
    return int(cur.lastrowid)


def _loan_dto(ln: Any) -> LoanDto:
    suggested_p = None
    suggested_i = None
    if (
        ln.is_open
        and ln.outstanding_principal is not None
        and ln.outstanding_principal > ZERO
        and ln.rate_pct is not None
        and ln.emi_amount is not None
    ):
        est = estimate_monthly_split(ln.outstanding_principal, Decimal(ln.rate_pct), ln.emi_amount)
        if est is not None:
            suggested_p = f"{est[0]:.2f}"
            suggested_i = f"{est[1]:.2f}"
    return LoanDto(
        instrument_id=ln.instrument_id,
        account_id=ln.account_id,
        account_label=ln.account_label,
        owner_pan=ln.owner_pan,
        name=ln.name,
        lender=ln.lender,
        loan_type=ln.loan_type,
        loan_type_label=ln.loan_type_label,
        reference_masked=ln.reference_masked,
        rate_pct=ln.rate_pct,
        rate_type=ln.rate_type,
        emi_amount=f"{to_paisa(ln.emi_amount):.2f}" if ln.emi_amount is not None else None,
        emi_day=ln.emi_day,
        tenure_months=ln.tenure_months,
        start_date=ln.start_date,
        end_date=ln.end_date,
        sanctioned_amount=(
            f"{to_paisa(ln.sanctioned_amount):.2f}" if ln.sanctioned_amount is not None else None
        ),
        total_disbursed=f"{to_paisa(ln.total_disbursed):.2f}",
        total_principal_paid=f"{to_paisa(ln.total_principal_paid):.2f}",
        total_interest_paid=f"{to_paisa(ln.total_interest_paid):.2f}",
        total_interest_charged=f"{to_paisa(ln.total_interest_charged):.2f}",
        total_fees_paid=f"{to_paisa(ln.total_fees_paid):.2f}",
        total_payments=f"{to_paisa(ln.total_payments):.2f}",
        outstanding_principal=(
            f"{to_paisa(ln.outstanding_principal):.2f}"
            if ln.outstanding_principal is not None
            else None
        ),
        is_open=ln.is_open,
        unsplit_payment_count=ln.unsplit_payment_count,
        last_payment_date=ln.last_payment_date.isoformat() if ln.last_payment_date else None,
        last_valuation_date=ln.last_valuation_date.isoformat() if ln.last_valuation_date else None,
        fy_interest_paid={fy: f"{to_paisa(v):.2f}" for fy, v in ln.fy_interest_paid.items()},
        suggested_next_principal=suggested_p,
        suggested_next_interest=suggested_i,
        quality_code=ln.quality_code,
        quality_note=ln.quality_note,
    )


def _insert_loan_event(
    conn,
    *,
    account_id: int,
    instrument_id: int,
    inst_name: str,
    dedup_basis: str,
    event_type: str,
    trade_date_iso: str,
    amount: Decimal,
    fees: Decimal,
    detail: dict[str, Any],
    source_kind: str,
    now: str,
) -> tuple[int, bool]:
    """Insert an append-only loan event; returns `(event_id, created)` with dedup."""
    dkey = compute_dedup_key(
        event_type=event_type,
        instrument_key=dedup_basis,
        trade_date=parse_event_date(trade_date_iso),
        quantity=Decimal("1"),
        amount=amount,
    )
    if source_kind == "bank_statement_detected":
        existing = conn.execute(
            """
            SELECT le.id FROM ledger_events le
            WHERE le.account_id = ? AND le.instrument_id = ? AND le.event_type = ?
              AND le.trade_date = ? AND le.amount = ?
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events r
                  WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
              )
            LIMIT 1
            """,
            (account_id, instrument_id, event_type, trade_date_iso, f"{to_paisa(amount):.2f}"),
        ).fetchone()
        if existing is not None:
            return int(existing["id"]), False

    occ_row = conn.execute(
        """
        SELECT COALESCE(MAX(occurrence_index), -1) + 1
        FROM ledger_events
        WHERE source_kind = ? AND account_id = ? AND dedup_key = ?
        """,
        (source_kind, account_id, dkey),
    ).fetchone()
    occ = int(occ_row[0]) if occ_row else 0
    origin = added_origin(conn)
    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, related_event_id,
            source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at, origin
        ) VALUES (?, ?, ?, ?, NULL, '1', '1', ?, ?, 'INR', NULL, ?, NULL, ?, ?, ?, ?, ?)
        """,
        (
            event_type,
            account_id,
            instrument_id,
            trade_date_iso,
            f"{to_paisa(amount):.2f}",
            f"{to_paisa(fees):.2f}",
            source_kind,
            dkey,
            occ,
            json.dumps(detail),
            now,
            origin,
        ),
    )
    ev_id = int(cur.lastrowid)
    ev_row = conn.execute("SELECT * FROM ledger_events WHERE id = ?", (ev_id,)).fetchone()
    if ev_row is not None:
        record_added_row(conn, ev_row)
    _ = inst_name
    return ev_id, True


@router.get("/api/loans/summary", response_model=LoanSummaryResponse, tags=["loans"])
def get_loans_summary(
    request: Request,
    conn: DbDep,
    pan_id: str | None = Query(default=None),
    include_closed: bool = Query(default=True),
) -> LoanSummaryResponse:
    cfg = get_config(request)
    ledger_cache = get_ledger_cache(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id)
    ledger = ledger_cache.get()
    rep = ledger_cache.replay(ledger)
    loans = compute_loans(ledger, rep, pan=pan or None, include_closed=include_closed)
    open_loans = [ln for ln in loans if ln.is_open]
    total_outstanding = sum(
        (ln.outstanding_principal for ln in open_loans if ln.outstanding_principal is not None),
        ZERO,
    )
    total_disbursed = sum((ln.total_disbursed for ln in loans), ZERO)
    total_principal_paid = sum((ln.total_principal_paid for ln in loans), ZERO)
    total_interest_paid = sum((ln.total_interest_paid for ln in loans), ZERO)
    total_monthly_emi = sum((ln.emi_amount for ln in open_loans if ln.emi_amount is not None), ZERO)
    unknown_principal_count = sum(1 for ln in open_loans if ln.outstanding_principal is None)

    fy_interest: dict[str, Decimal] = {}
    for ln in loans:
        for fy, val in ln.fy_interest_paid.items():
            fy_interest[fy] = fy_interest.get(fy, ZERO) + val

    loan_inst_ids = {ln.instrument_id for ln in loans}
    loan_events = [
        ev
        for ev in ledger.events
        if ev.instrument_id in loan_inst_ids
        and (not pan or (ledger.accounts.get(ev.account_id) and ledger.accounts[ev.account_id].owner_pan == pan))
    ]
    loan_events.sort(key=lambda e: (e.trade_date, e.id), reverse=True)

    has_las = any(ln.loan_type == "las" for ln in open_loans)
    pledge_hints = [] if has_las else detect_pledge_loan_hints(ledger, pan=pan or None)

    return LoanSummaryResponse(
        loans=[_loan_dto(ln) for ln in loans],
        events=[_event_dto(ledger, ev) for ev in loan_events[:100]],
        open_loans_count=len(open_loans),
        total_outstanding=f"{to_paisa(total_outstanding):.2f}",
        total_disbursed=f"{to_paisa(total_disbursed):.2f}",
        total_principal_paid=f"{to_paisa(total_principal_paid):.2f}",
        total_interest_paid=f"{to_paisa(total_interest_paid):.2f}",
        total_monthly_emi=f"{to_paisa(total_monthly_emi):.2f}",
        unknown_principal_count=unknown_principal_count,
        fy_interest_paid={fy: f"{to_paisa(v):.2f}" for fy, v in sorted(fy_interest.items())},
        pledge_hints=[
            PledgeLoanHintDto(
                instrument_id=h.instrument_id,
                instrument_name=h.instrument_name,
                account_label=h.account_label,
                trade_date=h.trade_date,
                snippet=h.snippet,
            )
            for h in pledge_hints[:10]
        ],
    )


@router.post("/api/loans", response_model=LoanCreateResponse, tags=["loans"])
def create_loan_endpoint(
    request: Request,
    body: LoanCreateRequest,
    conn: DbDep,
) -> LoanCreateResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    pan = _clean_pan(body.pan)
    name = " ".join((body.name or "").split())[:140]
    if not name:
        raise HTTPException(status_code=400, detail="Enter a name for the loan.")

    try:
        save_key = clean_save_key(body.save_key)
        terms = loan_terms(
            reference=body.reference,
            loan_type=body.loan_type,
            lender=body.lender,
            rate_pct=body.rate_pct,
            rate_type=body.rate_type,
            emi_amount=body.emi_amount,
            emi_day=body.emi_day,
            tenure_months=body.tenure_months,
            start_date=body.start_date,
            end_date=body.end_date,
            sanctioned_amount=body.sanctioned_amount,
        )
        t_date = parse_event_date(body.opening_date or today_ist().isoformat())
        opening_amt = parse_event_decimal("opening_principal", body.opening_principal)
        check_event_decimal_bounds("opening_principal", opening_amt)
        opening_type = (body.opening_event_type or "LOAN_DISBURSAL").strip().upper()
        if opening_type not in ("LOAN_DISBURSAL", "OPENING_LOT"):
            raise ValueError("opening_event_type must be LOAN_DISBURSAL or OPENING_LOT.")
        validate_loan_event(
            opening_type,
            amount=opening_amt,
            fees=ZERO,
            quantity=Decimal("1"),
            price=Decimal("1"),
        )
        validate_loan_end_date(terms.get("end_date"), t_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    body_fp = fingerprint_request_body(body)
    now = datetime.now(UTC).isoformat()

    try:
        with write_tx(conn):
            if save_key is not None:
                prior = find_event_rows(conn, save_key, body_fp)
                if prior:
                    require_event_rows_active(conn, prior)
                    row = prior[0]
                    return LoanCreateResponse(
                        instrument_id=int(row["instrument_id"]),
                        account_id=int(row["account_id"]),
                        event_id=int(row["id"]),
                        name=name,
                        reference_masked=masked_loan_reference(terms.get("reference")),
                    )
            _ensure_pan(conn, pan, now)
            acc_id = _resolve_or_create_loan_account(
                conn,
                pan=pan,
                account_id=body.account_id,
                lender=terms.get("lender"),
                account_external_id=body.account_external_id,
                now=now,
            )
            inst_id = create_loan(conn, name, terms)
            inst_row = conn.execute("SELECT metadata FROM instruments WHERE id = ?", (inst_id,)).fetchone()
            basis = str(extract_loan_terms(inst_row["metadata"]).get("dedup_basis") or loan_dedup_key(name, ""))
            detail: dict[str, Any] = {"manual_loan_create": True}
            if save_key is not None:
                detail = with_save_meta(detail, save_key, body_fp)
            ev_id, _ = _insert_loan_event(
                conn,
                account_id=acc_id,
                instrument_id=inst_id,
                inst_name=name,
                dedup_basis=basis,
                event_type=opening_type,
                trade_date_iso=t_date.isoformat(),
                amount=opening_amt,
                fees=ZERO,
                detail=detail,
                source_kind="manual",
                now=now,
            )
    except SaveKeyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SaveKeyGone as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return LoanCreateResponse(
        instrument_id=inst_id,
        account_id=acc_id,
        event_id=ev_id,
        name=name,
        reference_masked=masked_loan_reference(terms.get("reference")),
    )


@router.patch("/api/loans/{instrument_id}", response_model=LoanChangeResponse, tags=["loans"])
def update_loan_endpoint(
    request: Request,
    instrument_id: int,
    body: LoanUpdateRequest,
    conn: DbDep,
) -> LoanChangeResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        with write_tx(conn):
            inst = loan_for_account(conn, int(body.account_id), int(instrument_id))
            prev = extract_loan_terms(inst["metadata"])
            next_ref = (
                prev.get("reference", "")
                if "reference" not in body.model_fields_set
                else (body.reference or "")
            )
            terms = loan_terms(
                reference=next_ref,
                loan_type=(
                    body.loan_type if "loan_type" in body.model_fields_set else prev.get("loan_type")
                ),
                lender=body.lender if "lender" in body.model_fields_set else prev.get("lender"),
                rate_pct=(
                    body.rate_pct if "rate_pct" in body.model_fields_set else prev.get("rate_pct")
                ),
                rate_type=(
                    body.rate_type if "rate_type" in body.model_fields_set else prev.get("rate_type")
                ),
                emi_amount=(
                    body.emi_amount
                    if "emi_amount" in body.model_fields_set
                    else prev.get("emi_amount")
                ),
                emi_day=body.emi_day if "emi_day" in body.model_fields_set else prev.get("emi_day"),
                tenure_months=(
                    body.tenure_months
                    if "tenure_months" in body.model_fields_set
                    else prev.get("tenure_months")
                ),
                start_date=(
                    body.start_date
                    if "start_date" in body.model_fields_set
                    else prev.get("start_date")
                ),
                end_date=(
                    body.end_date if "end_date" in body.model_fields_set else prev.get("end_date")
                ),
                sanctioned_amount=(
                    body.sanctioned_amount
                    if "sanctioned_amount" in body.model_fields_set
                    else prev.get("sanctioned_amount")
                ),
            )
            validate_loan_end_date(
                terms.get("end_date"),
                earliest_loan_date(conn, int(body.account_id), int(instrument_id)),
            )
            next_name = " ".join((body.name or "").split())[:140] if body.name is not None else None
            set_loan_terms(conn, inst, terms, name=next_name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return LoanChangeResponse(
        instrument_id=int(instrument_id),
        reference_masked=masked_loan_reference(terms.get("reference")),
    )


@router.post("/api/loans/{instrument_id}/events", response_model=LoanEventResponse, tags=["loans"])
def add_loan_event_endpoint(
    request: Request,
    instrument_id: int,
    body: LoanEventRequest,
    conn: DbDep,
) -> LoanEventResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    ev_type = body.event_type.strip().upper()
    try:
        save_key = clean_save_key(body.save_key)
        t_date = parse_event_date(body.trade_date)
        amt = parse_event_decimal("amount", body.amount)
        fees = parse_event_decimal("fees", body.fees or "0")
        p_part = (
            parse_event_decimal("principal_part", body.principal_part)
            if body.principal_part and body.principal_part.strip()
            else None
        )
        i_part = (
            parse_event_decimal("interest_part", body.interest_part)
            if body.interest_part and body.interest_part.strip()
            else None
        )
        check_event_decimal_bounds("amount", amt)
        check_event_decimal_bounds("fees", fees)
        p_part, i_part = validate_loan_event(
            ev_type,
            amount=amt,
            fees=fees,
            quantity=Decimal("1"),
            price=Decimal("1"),
            principal_part=p_part,
            interest_part=i_part,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    body_fp = f"{instrument_id}:{fingerprint_request_body(body)}"
    now = datetime.now(UTC).isoformat()

    try:
        with write_tx(conn):
            if save_key is not None:
                prior = find_event_rows(conn, save_key, body_fp)
                if prior:
                    require_event_rows_active(conn, prior)
                    row = prior[0]
                    return LoanEventResponse(
                        event_id=int(row["id"]),
                        instrument_id=int(row["instrument_id"]),
                        account_id=int(row["account_id"]),
                    )
            inst = loan_for_account(conn, int(body.account_id), int(instrument_id))
            terms = extract_loan_terms(inst["metadata"])
            basis = str(terms.get("dedup_basis") or loan_dedup_key(str(inst["name"]), ""))
            detail: dict[str, Any] = {}
            if p_part is not None:
                detail["principal_part"] = f"{to_paisa(p_part):.2f}"
            if i_part is not None:
                detail["interest_part"] = f"{to_paisa(i_part):.2f}"
            if body.note and body.note.strip():
                detail["note"] = " ".join(body.note.split())[:200]
            if save_key is not None:
                detail = with_save_meta(detail, save_key, body_fp)
            ev_id, _ = _insert_loan_event(
                conn,
                account_id=int(body.account_id),
                instrument_id=int(instrument_id),
                inst_name=str(inst["name"]),
                dedup_basis=basis,
                event_type=ev_type,
                trade_date_iso=t_date.isoformat(),
                amount=amt,
                fees=fees,
                detail=detail,
                source_kind="manual",
                now=now,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (SaveKeyConflict, SaveKeyGone) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return LoanEventResponse(
        event_id=ev_id,
        instrument_id=int(instrument_id),
        account_id=int(body.account_id),
    )


@router.post(
    "/api/loans/detect-bank-statement",
    response_model=BankStatementDetectResponse,
    tags=["loans"],
)
async def detect_bank_statement_emis(
    request: Request,
    conn: DbDep,
    file: Annotated[UploadFile, File(...)],
    pan_id: Annotated[str | None, Form()] = None,
) -> BankStatementDetectResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    pan = _scope_pan(conn, pan_id) if pan_id else None
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Statement file exceeds the 50 MB upload limit.")
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded statement file is empty.")

    try:
        res = detect_loan_emis_from_bank_statement(
            raw,
            file.filename or "statement.csv",
            conn=conn,
            pan=pan or None,
        )
    except IngestionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return BankStatementDetectResponse(
        rows_scanned=res.rows_scanned,
        debit_rows_scanned=res.debit_rows_scanned,
        suppressed_non_loan_rows=res.suppressed_non_loan_rows,
        warnings=list(res.warnings),
        candidates=[
            BankEmiCandidateDto(
                candidate_id=c.candidate_id,
                suggested_name=c.suggested_name,
                lender=c.lender,
                loan_type=c.loan_type,
                loan_type_label=c.loan_type_label,
                typical_amount=f"{to_paisa(c.typical_amount):.2f}",
                min_amount=f"{to_paisa(c.min_amount):.2f}",
                max_amount=f"{to_paisa(c.max_amount):.2f}",
                typical_day=c.typical_day,
                occurrences_count=c.occurrences_count,
                distinct_months=c.distinct_months,
                confidence=c.confidence,
                reasons=list(c.reasons),
                sample_narration=c.sample_narration,
                matched_loan_id=c.matched_loan_id,
                matched_loan_name=c.matched_loan_name,
                payments=[
                    BankEmiPaymentDto(
                        trade_date=p.trade_date.isoformat(),
                        amount=f"{to_paisa(p.amount):.2f}",
                        narration=p.narration,
                        already_recorded=p.already_recorded,
                    )
                    for p in c.payments
                ],
            )
            for c in res.candidates
        ],
    )


@router.post(
    "/api/loans/confirm-detected",
    response_model=ConfirmDetectedLoansResponse,
    tags=["loans"],
)
def confirm_detected_loans(
    request: Request,
    body: ConfirmDetectedLoansRequest,
    conn: DbDep,
) -> ConfirmDetectedLoansResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    pan = _clean_pan(body.pan)
    if not body.items:
        raise HTTPException(status_code=400, detail="Select at least one detected loan to add.")

    now = datetime.now(UTC).isoformat()
    created_loans = 0
    payments_added = 0
    payments_skipped = 0
    loan_ids: list[int] = []

    try:
        with write_tx(conn):
            _ensure_pan(conn, pan, now)
            for item in body.items:
                if item.existing_loan_id is not None:
                    row = conn.execute(
                        """
                        SELECT i.id, i.name, i.metadata, le.account_id
                        FROM instruments i
                        JOIN ledger_events le ON le.instrument_id = i.id
                        JOIN accounts a ON a.id = le.account_id AND a.status = 'active'
                        WHERE i.id = ? AND i.kind = ? AND a.owner_pan = ?
                        ORDER BY le.id DESC LIMIT 1
                        """,
                        (int(item.existing_loan_id), LOAN_KIND, pan),
                    ).fetchone()
                    if row is None:
                        raise ValueError("Selected existing loan was not found for this PAN.")
                    inst_id = int(row["id"])
                    acc_id = int(row["account_id"])
                    inst_name = str(row["name"])
                    basis = str(
                        extract_loan_terms(row["metadata"]).get("dedup_basis")
                        or loan_dedup_key(inst_name, "")
                    )
                else:
                    inst_name = " ".join((item.name or "").split())[:140]
                    if not inst_name:
                        raise ValueError("Enter a name for each detected loan.")
                    terms = loan_terms(
                        reference=item.reference,
                        loan_type=item.loan_type,
                        lender=item.lender,
                        rate_pct=item.rate_pct,
                        rate_type=item.rate_type,
                        emi_amount=item.emi_amount,
                        emi_day=item.emi_day,
                    )
                    acc_id = _resolve_or_create_loan_account(
                        conn,
                        pan=pan,
                        account_id=item.account_id,
                        lender=terms.get("lender"),
                        account_external_id=None,
                        now=now,
                    )
                    inst_id = create_loan(conn, inst_name, terms)
                    created_loans += 1
                    inst_row = conn.execute(
                        "SELECT metadata FROM instruments WHERE id = ?", (inst_id,)
                    ).fetchone()
                    basis = str(
                        extract_loan_terms(inst_row["metadata"]).get("dedup_basis")
                        or loan_dedup_key(inst_name, "")
                    )
                    if item.opening_principal and item.opening_principal.strip():
                        open_amt = parse_event_decimal("opening_principal", item.opening_principal)
                        check_event_decimal_bounds("opening_principal", open_amt)
                        open_date = parse_event_date(
                            item.opening_date
                            or (
                                min(p.trade_date for p in item.payments)
                                if item.payments
                                else today_ist().isoformat()
                            )
                        )
                        validate_loan_event(
                            "OPENING_LOT",
                            amount=open_amt,
                            fees=ZERO,
                            quantity=Decimal("1"),
                            price=Decimal("1"),
                        )
                        _insert_loan_event(
                            conn,
                            account_id=acc_id,
                            instrument_id=inst_id,
                            inst_name=inst_name,
                            dedup_basis=basis,
                            event_type="OPENING_LOT",
                            trade_date_iso=open_date.isoformat(),
                            amount=open_amt,
                            fees=ZERO,
                            detail={"detected_from_bank_statement": True},
                            source_kind="manual",
                            now=now,
                        )
                loan_ids.append(inst_id)
                for pay in item.payments:
                    p_date = parse_event_date(pay.trade_date)
                    p_amt = parse_event_decimal("amount", pay.amount)
                    check_event_decimal_bounds("amount", p_amt)
                    validate_loan_event(
                        "LOAN_PAYMENT",
                        amount=p_amt,
                        fees=ZERO,
                        quantity=Decimal("1"),
                        price=Decimal("1"),
                    )
                    pay_detail: dict[str, Any] = {"detected_from_bank_statement": True}
                    if pay.narration:
                        pay_detail["narration"] = " ".join(pay.narration.split())[:140]
                    _ev_id, inserted = _insert_loan_event(
                        conn,
                        account_id=acc_id,
                        instrument_id=inst_id,
                        inst_name=inst_name,
                        dedup_basis=basis,
                        event_type="LOAN_PAYMENT",
                        trade_date_iso=p_date.isoformat(),
                        amount=p_amt,
                        fees=ZERO,
                        detail=pay_detail,
                        source_kind="bank_statement_detected",
                        now=now,
                    )
                    if inserted:
                        payments_added += 1
                    else:
                        payments_skipped += 1
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return ConfirmDetectedLoansResponse(
        loans_created=created_loans,
        payments_added=payments_added,
        payments_skipped=payments_skipped,
        loan_ids=loan_ids,
    )
