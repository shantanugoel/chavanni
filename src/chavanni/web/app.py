"""FastAPI application factory for the Chavanni Ledger Workbench."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Annotated

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from starlette.routing import Match, get_route_path
from starlette.types import Scope

from chavanni.core.analytics.data_health import build_data_health, second_backup_status
from chavanni.core.analytics.income import compute_income, export_income_csv
from chavanni.core.analytics.lookthrough import compute_look_through, lookthrough_payload
from chavanni.core.analytics.returns import (
    INFLOW_TYPES,
    OUTFLOW_TYPES,
    day_change_summary,
    portfolio_totals,
    returns_left_out,
    twr_and_series,
)
from chavanni.core.analytics.risk_notes import compute_risk_notes
from chavanni.core.backup_folders import (
    SecondBackupConfirmRequired,
    SecondBackupError,
    configure_second_backup_folder,
    list_backup_files,
)
from chavanni.core.clock import current_fy_label, today_ist
from chavanni.core.config import Config
from chavanni.core.db.backup import BackupError
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw, write_tx
from chavanni.core.db.full_backup import (
    FULL_BACKUP_EXTENSION,
    PassphraseError,
    create_full_backup_bytes,
)
from chavanni.core.feeds import immediate as import_prices
from chavanni.core.ingest.models import ImportPreview
from chavanni.core.ingest.pipeline import (
    IngestionError,
    commit_import,
    preview_import_with_auto_unlock,
    reverse_import,
)
from chavanni.core.jobs import JOBS, latest_feed_check, latest_feed_data_date, run_job
from chavanni.core.ledger import corporate_actions as corp_actions
from chavanni.core.ledger.cache import LedgerCache
from chavanni.core.ledger.engine import (
    ACQUISITION_EVENTS,
    CASH_LEDGER_KINDS,
    automatic_fund_class,
    compute_holdings,
    compute_reconcile,
    compute_unmatched_sales,
    event_facts,
    fy_bounds,
    has_scope_events,
    held_instrument_ids,
    indian_fy,
    load_ledger,
    open_lot_tax_context,
    replay_lots,
    scheme_class_on,
)
from chavanni.core.ledger.fmv_2018 import USER_SOURCE as FMV_USER_SOURCE
from chavanni.core.ledger.fmv_2018 import (
    clear_user_fmv_2018,
    fmv_2018_source_label,
    fmv_2018_value_allowed,
    format_fmv_value,
    set_user_fmv_2018,
)
from chavanni.core.ledger.models import (
    HUNDRED,
    ZERO,
    BonusEffect,
    HoldingSummary,
    Ledger,
    LedgerEvent,
    OpenLot,
    UnmatchedSale,
    classify_asset_label,
    is_etf_instrument,
)
from chavanni.core.ledger.mutations import (
    ShortfallRequiredError,
    check_new_shortfalls,
    delete_events,
    edit_event,
    format_event_decimal,
    insert_manual_event,
    list_ignored_instruments,
    parse_event_date,
    parse_event_decimal,
    remove_ignored_instrument,
    remove_instrument_events,
    unmatched_units_by_key,
    validate_epf_amounts,
    validate_epf_opening_balance,
    validate_event_values,
)
from chavanni.core.ledger.quality import (
    ACQUIRED_ON_KEY,
    COST_UNKNOWN,
    PURCHASE_DATE_UNKNOWN,
    RETURN_LEFT_OUT_LABELS,
    TWR_LEFT_OUT_REASONS,
    UNITS_MISMATCH,
    UNMATCHED_SALE_NOTE,
    event_quality,
    figure_quality,
    fmv_2018_split_label,
    gains_report_quality,
    harvest_suggestion_quality,
    holding_quality,
    incomplete_row_quality,
    instrument_fmv_2018_applicable,
    lot_quality,
    mismatch_reasons,
    plain_units,
    provenance_dates,
    quality_payload,
    realized_row_quality,
    reasons_except,
    reconcile_row_quality,
    returns_quality,
    statement_balance_note,
    statement_display_amount,
)
from chavanni.core.ledger.settlement import find_possible_double_counts
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.ledger_export import export_ledger_csv as build_ledger_csv
from chavanni.core.log_redaction import redact_pans
from chavanni.core.pans import pan_for_id, pan_ids
from chavanni.core.permissions import (
    ensure_private_dir,
    harden_permissions,
    open_private_lock_file,
)
from chavanni.core.scheduler import get_job_schedules, update_job_schedule
from chavanni.core.secrets import SecretKeyError, list_secret_names, mask_pan, set_secret
from chavanni.core.settings import (
    create_mcp_token,
    get_app_settings,
    list_mcp_tokens,
    revoke_mcp_token,
    set_app_settings,
)
from chavanni.core.sgb import (
    clean_sgb_exchange_prices,
    effective_sgb_details,
    tranche_for_isin,
)
from chavanni.core.tax.bonus_stripping import (
    statement_bonus_credit_prefills,
    statement_bonus_difference_notes,
)
from chavanni.core.tax.class_override import (
    ClassOverrideError,
    check_overridable,
    clear_user_override,
    preview_override,
    set_user_override,
    user_override,
)
from chavanni.core.tax.fund_class import BASES
from chavanni.core.tax.gains import (
    LOSS_SET_OFF_RULE_REF,
    LOSS_SET_OFF_RULE_STATUS,
    SPECULATIVE_NOTE,
    SPECULATIVE_RULE_REF,
    SPECULATIVE_RULE_STATUS,
    export_schedule_112a_csv,
    harvest_decimal_text,
    loss_set_off_note,
    realized_gains,
    tax_harvesting,
)
from chavanni.core.tax.rules import (
    RULES_DISCLAIMER,
    fy_tax_labels,
    rules_payload,
)
from chavanni.mcp.server import create_http_mcp_asgi, create_mcp_server
from chavanni.web.auth import (
    begin_authentication,
    begin_registration,
    check_origin,
    clear_session_cookie,
    complete_authentication,
    complete_registration,
    create_session,
    current_session,
    list_sessions,
    recovery_key_status,
    regenerate_recovery_key,
    require_full_session,
    revoke_other_sessions,
    revoke_session,
    set_session_cookie,
    verify_recovery_key,
    webauthn_status,
)
from chavanni.web.rate_limit import AuthRateLimits, auth_limits, client_address, reserve_attempt
from chavanni.web.schemas import (
    AccountDto,
    AllocationRowDto,
    AuthStatusResponse,
    BackupFileDto,
    BonusCreditPrefillDto,
    BreakdownSliceDto,
    BulkDeleteEventsRequest,
    BulkDeleteEventsResponse,
    ChangedSaleDto,
    ChangedYearDto,
    ClassPreviewResponse,
    CommitImportRequest,
    CorporateActionDto,
    CorporateActionEffectDto,
    CorporateActionPreviewAccountDto,
    CorporateActionPreviewRequest,
    CorporateActionPreviewResponse,
    CorporateActionRequest,
    CorporateActionSavedResponse,
    CorporateActionUpdateRequest,
    DataHealthResponse,
    DeleteEventRequest,
    DepositoryGroupDto,
    DiffEventDto,
    EventUpdateRequest,
    Fmv2018Request,
    Fmv2018Response,
    FreshnessChipDto,
    GainsResponse,
    HarvestLeftOutDto,
    HarvestReasonDto,
    HarvestSuggestionDto,
    HarvestWarningDto,
    HealthResponse,
    HoldingDetailResponse,
    HoldingDto,
    HoldingsSummaryResponse,
    IgnoredInstrumentDto,
    ImportCommitResponse,
    ImportFileDto,
    ImportPreviewResponse,
    IncomeEventDto,
    IncomeResponse,
    IncomeRuleNoteDto,
    IncompleteGainRowDto,
    InstrumentClassificationResponse,
    InstrumentIncomeDto,
    InstrumentSearchDto,
    JobRunDto,
    LoginVerifyRequest,
    LookThroughResponse,
    LotDto,
    ManualEventRequest,
    McpTokenCreatedResponse,
    McpTokenCreateRequest,
    McpTokenDto,
    McpTokenPanDto,
    MetaResponse,
    MonthlyCashflowDto,
    MonthlyIncomePointDto,
    NoteActionRequest,
    OverviewHoldingDto,
    OverviewResponse,
    PanDto,
    PanRenameRequest,
    PanUpsertRequest,
    PasskeyDto,
    PendingBonusDto,
    PossibleDoubleCountDto,
    PreferencesUpdateRequest,
    PreferencesUpdateResponse,
    PricePointDto,
    QualityDto,
    RealizedGainRowDto,
    ReassignPanRequest,
    RecentEventDto,
    ReconcileAccountPartDto,
    ReconcileRowDto,
    RecoveryKeyCreatedResponse,
    RecoveryKeyStatusDto,
    RecoveryLoginRequest,
    RegisterOptionsRequest,
    RegisterVerifyRequest,
    RemoveInstrumentRequest,
    RemoveInstrumentResponse,
    ReturnsLeftOutDto,
    ReverseImportDto,
    RiskNoteDto,
    ScheduledJobDto,
    ScheduleUpdateRequest,
    SecondBackupFolderDto,
    SecretSetRequest,
    SessionDto,
    SettingsSummaryResponse,
    SettledDepositoryRowDto,
    SgbDetailsDto,
    SgbDetailsUpdateRequest,
    SignOutOthersResponse,
    SpeculativeGainRowDto,
    SqliteId,
    TaxClassChoiceRequest,
    TaxClassPeriodDto,
    TaxHarvestResponse,
    TaxLabelsResponse,
    TaxRuleDto,
    TwrPointDto,
    UnconfirmedAccountDto,
    UndoDecisionDto,
    UnmatchedSaleDto,
)
from chavanni.web.security_headers import (
    RejectPanQueryMiddleware,
    SecurityHeadersMiddleware,
    internal_error_response,
)

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class _ImmutableStaticFiles(StaticFiles):
    """Hashed Vite build assets: safe to cache forever because a new build changes the name."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code < 400:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response

_PREVIEW_CACHE: dict[str, tuple[ImportPreview, bytes, datetime]] = {}
_PREVIEW_LOCK = Lock()
_MAX_PREVIEW_CACHE = 128
_MAX_IMPORT_BYTES = 50 * 1024 * 1024
_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
PAN_SHAPED_RE = re.compile(r"[A-Za-z]{5}[0-9]{4}[A-Za-z]")
_SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_ALLOWED_MANUAL_KINDS = frozenset({"equity", "etf", "mutual_fund", "sgb", "epf", "ppf", "custom"})
_ALLOWED_MANUAL_EVENTS = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "SELL",
        "SWITCH_IN",
        "SWITCH_OUT",
        "REDEMPTION",
        "DIVIDEND",
        "DIVIDEND_REINVEST",
        "INTEREST",
        "CONTRIBUTION",
        "WITHDRAWAL",
        "TRANSFER_IN",
        "TRANSFER_OUT",
        "SGB_ISSUE",
        "RSU_VEST",
    }
)
_MAX_CHART_POINTS = 400


def _units_text(value: Decimal) -> str:
    """Units with up to 4 decimal places and no trailing zeros, safe for any Decimal."""
    return corp_actions.units_text(value)


def _corporate_action_dtos(
    conn: sqlite3.Connection,
    ledger: Ledger,
    instrument_id: int,
    pan: str | None,
    *,
    include_history: bool,
    effects: Sequence[BonusEffect],
) -> list[CorporateActionDto]:
    """The instrument's saved actions with what each bonus did per account (only `pan`'s, if given)."""
    whole = corp_actions.is_whole_unit_kind(ledger.instruments[instrument_id].effective_kind)
    by_action: dict[int, list[CorporateActionEffectDto]] = defaultdict(list)
    for effect in effects:
        if effect.instrument_id != instrument_id:
            continue
        acc = ledger.accounts.get(effect.account_id)
        if acc is None or (pan is not None and acc.owner_pan != pan):
            continue
        by_action[effect.action_id].append(
            CorporateActionEffectDto(
                account_label=f"{acc.institution} · {acc.external_id}",
                units_held=_units_text(effect.units_held),
                exact_units=_units_text(effect.exact_units),
                credited_units=_units_text(effect.credited_units),
                dropped_units=corp_actions.fraction_text(effect.dropped_units),
                credited_on=effect.credited_on.isoformat(),
                credited_on_is_allotment_date=effect.credited_on_is_allotment_date,
                note=corp_actions.bonus_effect_note(effect, whole_units=whole),
            )
        )
    out: list[CorporateActionDto] = []
    for row in corp_actions.stored_actions(conn, instrument_id, include_history=include_history):
        draft = corp_actions.draft_of_row(row)
        is_bonus = draft.action_kind == "BONUS"
        retired = row["retired_at"] is not None
        out.append(
            CorporateActionDto(
                id=row["id"],
                instrument_id=instrument_id,
                action_kind=draft.action_kind,
                description=corp_actions.describe(
                    draft.action_kind, draft.ratio_num, draft.ratio_den, draft.retained_cost_pct
                ),
                ex_date=draft.ex_date.isoformat(),
                record_date=draft.record_date.isoformat() if draft.record_date else None,
                record_date_note=(
                    corp_actions.record_date_note(draft.ex_date, draft.record_date)
                    if is_bonus
                    else None
                ),
                allotment_date=draft.allotment_date.isoformat() if draft.allotment_date else None,
                ratio_num=corp_actions.plain(draft.ratio_num),
                ratio_den=corp_actions.plain(draft.ratio_den),
                retained_cost_pct=(
                    corp_actions.plain(draft.retained_cost_pct)
                    if draft.retained_cost_pct is not None
                    else None
                ),
                source=row["source"],
                source_label=corp_actions.SOURCE_LABELS.get(
                    row["source"], f"Imported from {row['source']}"
                ),
                created_at=row["created_at"],
                status=row["retired_reason"] if retired else "live",
                retired_at=row["retired_at"],
                replaces_id=row["replaces_id"],
                date_used=(
                    ("allotment_date" if draft.allotment_date else "ex_date") if is_bonus else None
                ),
                date_used_note=(
                    corp_actions.bonus_date_note(draft.ex_date, draft.allotment_date) if is_bonus else None
                ),
                effects=[] if retired else by_action.get(row["id"], []),
            )
        )
    return out


def _preview_dto(preview: corp_actions.ActionPreview) -> CorporateActionPreviewResponse:
    accounts: list[CorporateActionPreviewAccountDto] = []
    for acc in preview.accounts:
        bonus = acc.bonus
        accounts.append(
            CorporateActionPreviewAccountDto(
                account_label=acc.account_label,
                units_before=_units_text(acc.before.units),
                units_after=_units_text(acc.after.units),
                avg_cost_before=_s(acc.before.avg_cost),
                avg_cost_after=_s(acc.after.avg_cost),
                bonus_credited=_units_text(bonus.credited_units) if bonus else None,
                fraction_dropped=(
                    corp_actions.fraction_text(bonus.dropped_units)
                    if bonus and bonus.dropped_units > ZERO
                    else None
                ),
                fraction_note=(
                    corp_actions.bonus_effect_note(bonus, whole_units=True) if bonus and bonus.dropped_units > ZERO else None
                ),
            )
        )
    multiple = (
        f"{preview.units_after / preview.units_before:.2f}" if preview.units_before > ZERO else None
    )
    return CorporateActionPreviewResponse(
        description=preview.description,
        units_before=_units_text(preview.units_before),
        units_after=_units_text(preview.units_after),
        multiple=multiple,
        accounts=accounts,
        warnings=preview.warnings,
        date_used=preview.date_used,
        date_used_note=preview.date_used_note,
        record_date=preview.record_date.isoformat() if preview.record_date else None,
        record_date_note=preview.record_date_note,
    )


def _validate_fy_param(fy: str) -> str:
    clean = fy.strip()
    try:
        fy_bounds(clean)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return clean


def _safe_filename_part(val: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]", "", val)
    return clean or "export"


def _scope_pan(
    conn: sqlite3.Connection, pan_id: str | None, *, required: bool = False
) -> str | None:
    """Resolve the opaque `pan_id` from `/api/meta` after checking the session."""
    if pan_id:
        pan = pan_for_id(conn, pan_id)
        if pan is None:
            raise HTTPException(status_code=404, detail="Unknown PAN id.")
        return pan
    if required:
        raise HTTPException(status_code=422, detail="pan_id is required.")
    return None


_PAN_HEADROOM_KEY = re.compile(r"^tax:headroom:[A-Za-z]{5}[0-9]{4}[A-Za-z]:")


def _validate_note_key(conn: sqlite3.Connection, note_key: str) -> None:
    """Refuse a raw PAN in a headroom key or any known PAN in another key."""
    upper = note_key.upper()
    if _PAN_HEADROOM_KEY.match(note_key) or any(pan in upper for pan in pan_ids(conn)):
        raise HTTPException(status_code=400, detail="Note keys must not contain a PAN.")


def _pan_file_part(conn: sqlite3.Connection, pan: str | None) -> str:
    """A download file-name part for a PAN scope: its label, never the PAN itself."""
    if pan is None:
        return "family"
    row = conn.execute("SELECT label, pan_id FROM pans WHERE pan = ?", (pan,)).fetchone()
    if row is None:
        return "pan"
    label = _safe_filename_part(str(row["label"]).replace(" ", "_"))
    if label == "export" or PAN_SHAPED_RE.search(label):
        return _safe_filename_part(str(row["pan_id"]))
    return label


def _join_notes(*notes: str | None) -> str | None:
    kept = [n for n in notes if n]
    return " ".join(kept) if kept else None


def _s(v: Decimal | None, places: int = 2) -> str | None:
    if v is None:
        return None
    if places == 4:
        return f"{v:.4f}"
    if places == 1:
        return f"{v:.1f}"
    return f"{v:.2f}"


def _pan_id_for(ledger: Ledger, pan: str | None) -> str | None:
    if not pan:
        return None
    info = ledger.pans.get(pan)
    return info.pan_id if info and info.pan_id else None


def _owner_pan_id(ledger: Ledger, owner_pans) -> str | None:
    pans = [p for p in (owner_pans or ()) if p]
    if len(pans) != 1:
        return None
    return _pan_id_for(ledger, pans[0])


def _quality_dto(q, *, pan_id: str | None = None, instrument_id: int | None = None) -> QualityDto:
    return QualityDto(**quality_payload(q, pan_id=pan_id, instrument_id=instrument_id))


def _staleness_limits(conn, cfg: Config) -> dict[str, int]:
    """The live Settings limits, in calendar days, the way the freshness chips read them."""
    prefs = get_app_settings(conn)
    return {
        "amfi_nav": int(prefs.get("staleness_nav_days", cfg.staleness_days.get("amfi_nav", 3))),
        "nse_bhavcopy": int(
            prefs.get("staleness_bhavcopy_days", cfg.staleness_days.get("nse_bhavcopy", 4))
        ),
        "mf_portfolios": int(cfg.staleness_days.get("mf_portfolios", 40)),
    }


def _event_amount_detail(ev: LedgerEvent, key: str) -> str | None:
    detail = ev.detail if isinstance(ev.detail, dict) else {}
    raw = detail.get(key)
    if raw is None:
        return None
    try:
        return format_event_decimal(Decimal(str(raw)), 2)
    except (ValueError, ArithmeticError):
        return str(raw)


def _event_quality(ledger: Ledger, ev: LedgerEvent) -> dict[str, object]:
    """Cost/purchase-date knowledge and data-quality state of RecentEventDto."""
    facts = event_facts(ledger, ev)
    acq_on = (
        ev.detail.get(ACQUIRED_ON_KEY)
        if ev.event_type in ("OPENING_LOT", "TRANSFER_IN") and facts.acquired_known
        else None
    )
    acc = ledger.accounts.get(ev.account_id)
    inst = ledger.instruments.get(ev.instrument_id)
    pan_id = _pan_id_for(ledger, acc.owner_pan if acc else None)
    return {
        "instrument_kind": inst.kind if inst is not None else None,
        "employee_amount": _event_amount_detail(ev, "employee_amount"),
        "employer_amount": _event_amount_detail(ev, "employer_amount"),
        "taxable_corpus": _event_amount_detail(ev, "taxable_corpus"),
        "cost_known": facts.cost_known,
        "acquired_known": facts.acquired_known,
        "acquired_on": str(acq_on) if acq_on else None,
        "quality_reasons": list(facts.reasons),
        "quality_note": facts.note,
        "quality": quality_payload(event_quality(ledger, ev, pan_id=pan_id)),
    }


def _statement_fields(ev: LedgerEvent) -> dict[str, object]:
    su = ev.statement_units
    se = ev.statement_explained
    note = statement_balance_note(su, se) if su is not None and se is not None else None
    return {
        "statement_units": plain_units(su) if su is not None else None,
        "statement_explained": plain_units(se) if se is not None else None,
        "statement_note": note,
    }


def _display_event_amount(ev: LedgerEvent) -> Decimal:
    """Amount shown for an event: a statement balance shows the amount for its added units."""
    if ev.event_type == "OPENING_LOT" and ev.statement_units is not None:
        detail = ev.detail if isinstance(ev.detail, dict) else {}
        if detail.get("entered_for_units") is not None or ev.source_kind == "manual_edit":
            return ev.amount
        return statement_display_amount(ev.statement_units, abs(ev.quantity), ev.amount)
    return ev.amount


def _event_dto(ledger: Ledger, ev: LedgerEvent) -> RecentEventDto:
    acc = ledger.accounts[ev.account_id]
    inst = ledger.instruments[ev.instrument_id]
    return RecentEventDto(
        id=ev.id,
        trade_date=ev.trade_date.isoformat(),
        event_type=ev.event_type,
        instrument_id=inst.id,
        instrument_name=inst.name,
        account_label=f"{acc.institution} · {acc.external_id}",
        owner_pan=acc.owner_pan,
        quantity=format_event_decimal(ev.quantity, 4),
        price=format_event_decimal(ev.price, 2),
        amount=format_event_decimal(_display_event_amount(ev), 2),
        fees=format_event_decimal(ev.fees, 2),
        source_kind=ev.source_kind,
        **_event_quality(ledger, ev),
        **_statement_fields(ev),
    )


def _lot_figures(
    ledger: Ledger,
    lot: OpenLot,
    scheme_basis: str,
    price: Decimal | None,
    *,
    price_date=None,
    kind: str | None = None,
    price_source: str | None = None,
    staleness_days=None,
) -> dict[str, object]:
    """LotDto fields that depend on whether the lot's cost and purchase date are known.

    An unknown cost shows no cost or gain, an unknown date no purchase date or term: never a guess.
    """
    mv = (lot.remaining_units * price) if price is not None else None
    decision, rule_note, cls = open_lot_tax_context(
        ledger, lot, price=price, scheme_basis=scheme_basis
    )
    known = lot.cost_known
    return {
        "acq_date": lot.acq_date.isoformat() if lot.acquired_known else None,
        "unit_cost": (_s(lot.unit_cost) or "0.00") if known else None,
        "remaining_cost": (_s(lot.remaining_cost) or "0.00") if known else None,
        "remaining_fees": (_s(lot.remaining_fees) or "0.00") if known else None,
        "paid_remaining_cost": (_s(lot.paid_remaining_cost) or "0.00") if known else None,
        "paid_unit_cost": (_s(lot.paid_unit_cost) or "0.00") if known else None,
        "bonus_stripping_adjustment": _s(lot.bonus_stripping_adjustment) or "0.00",
        "bonus_stripping_note": lot.bonus_stripping_note,
        "paid_unrealized_gain": _s(lot.paid_unrealized_gain(mv)),
        "holding_days": decision.holding_days if decision else None,
        "holding_from": decision.holding_from.isoformat() if decision else None,
        "term_status": decision.term if decision else None,
        "rule_note": _join_notes(rule_note, lot.bonus_stripping_note),
        "market_value": _s(mv),
        "unrealized_gain": _s(lot.unrealized_gain(mv)),
        "recorded_on": lot.recorded_on.isoformat() if lot.recorded_on else None,
        "event_id": lot.lot_id if lot.lot_id > 0 else None,
        "cost_known": lot.cost_known,
        "acquired_known": lot.acquired_known,
        "quality_reasons": list(lot.quality_reasons),
        "quality_note": lot.quality_note,
        "quality": quality_payload(
            lot_quality(
                ledger,
                lot,
                price=price,
                price_date=price_date,
                kind=kind,
                price_source=price_source,
                scheme_basis=scheme_basis,
                pan_id=_pan_id_for(ledger, lot.owner_pan),
                classification_guessed=cls.guessed,
                rule_note=rule_note,
                staleness_days=staleness_days,
            ),
            pan_id=_pan_id_for(ledger, lot.owner_pan),
            instrument_id=lot.instrument_id,
        ),
    }


def _holding_quality(
    ledger: Ledger,
    h,
    *,
    replay=None,
    reconcile_rows=(),
    pan: str | None = None,
    bucket: str | None = None,
    staleness_days=None,
) -> dict[str, object]:
    pan_id = _pan_id_for(ledger, pan) or _owner_pan_id(ledger, h.owner_pans)
    return {
        "cost_known": h.cost_known,
        "acquired_known": h.acquired_known,
        "cost_unknown_units": f"{h.cost_unknown_units:.4f}",
        "quality_reasons": list(h.quality_reasons),
        "quality_note": h.quality_note,
        "quality": quality_payload(
            holding_quality(
                ledger,
                h,
                replay=replay,
                reconcile_rows=reconcile_rows,
                pan=pan,
                bucket=bucket,
                pan_id=pan_id,
                staleness_days=staleness_days,
            ),
            pan_id=pan_id,
            instrument_id=h.instrument_id,
        ),
        "unmatched_sales": [_unmatched_sale_dto(s) for s in h.unmatched_sales],
    }


def _unmatched_sale_dto(s: UnmatchedSale) -> UnmatchedSaleDto:
    return UnmatchedSaleDto(
        event_id=s.event_id,
        instrument_id=s.instrument_id,
        instrument_name=s.instrument_name,
        isin=s.instrument_isin,
        kind=s.instrument_kind,
        account_id=s.account_id,
        account_label=s.account_label,
        sell_date=s.sell_date.isoformat(),
        units=f"{s.units:.4f}",
        event_type=s.event_type,
        cause=s.cause,
        still_held=s.still_held,
    )


def _sgb_details_dto(isin: str | None, metadata: dict[str, object]) -> SgbDetailsDto:
    details = effective_sgb_details(isin, metadata)
    return SgbDetailsDto(
        isin=details.isin,
        nse_symbol=details.nse_symbol,
        series_name=details.series_name,
        issue_date=details.issue_date.isoformat() if details.issue_date else None,
        maturity_date=details.maturity_date.isoformat() if details.maturity_date else None,
        face_value=_s(details.face_value),
        coupon_pct=_s(details.coupon_pct),
        source_issue=details.source_issue,
        source_isin=details.source_isin,
        from_builtin_table=details.from_builtin_table,
        can_edit=not details.from_builtin_table,
        has_user_details=details.has_user_details,
    )


def _sgb_details_for_instrument(inst) -> SgbDetailsDto | None:
    if inst is None or inst.kind != "sgb":
        return None
    return _sgb_details_dto(inst.isin, inst.metadata if isinstance(inst.metadata, dict) else {})


def _holding_dto(
    ledger: Ledger,
    h: HoldingSummary,
    *,
    replay=None,
    reconcile_rows=(),
    pan: str | None = None,
    bucket: str | None = None,
    staleness_days=None,
) -> HoldingDto:
    inst = ledger.instruments.get(h.instrument_id)
    return HoldingDto(
        instrument_id=h.instrument_id,
        isin=h.isin,
        amfi_code=h.amfi_code,
        ticker=h.ticker,
        name=h.name,
        kind=h.kind,
        bucket=h.bucket,
        amc=h.amc,
        category=h.category,
        sub_category=h.sub_category,
        plan_type=h.plan_type,
        sector=h.sector,
        market_cap=h.market_cap,
        ter=_s(h.ter),
        units=f"{h.units:.4f}",
        avg_cost=_s(h.avg_cost),
        cost_basis=_s(h.cost_basis),
        latest_price=_s(h.latest_price),
        price_date=h.price_date.isoformat() if h.price_date else None,
        price_source=h.price_source,
        market_value=_s(h.market_value),
        day_change=_s(h.day_change),
        day_change_pct=_s(h.day_change_pct, 1),
        unrealized_gain=_s(h.unrealized_gain),
        unrealized_gain_pct=_s(h.unrealized_gain_pct, 1),
        xirr_pct=_s(h.xirr_pct, 1),
        xirr_annualised=h.xirr_annualised,
        xirr_left_out_reasons=list(h.xirr_left_out_reasons),
        xirr_note=h.xirr_note,
        owner_pans=list(h.owner_pans),
        scheme_basis=h.scheme_basis,
        scheme_basis_source=h.scheme_basis_source,
        **_holding_quality(
            ledger,
            h,
            replay=replay,
            reconcile_rows=reconcile_rows,
            pan=pan,
            bucket=bucket,
            staleness_days=staleness_days,
        ),
        pending_bonus_units=_units_text(h.pending_bonus_units),
        pending_bonus_due_on=(
            h.pending_bonus_due_on.isoformat() if h.pending_bonus_due_on else None
        ),
        pending_bonus_note=h.pending_bonus_note,
        sgb_details=_sgb_details_for_instrument(inst),
        bonus_stripping_adjustment=_s(h.bonus_stripping_adjustment) or "0.00",
        tax_cost_basis=_s(h.tax_cost_basis),
        paid_avg_cost=_s(h.paid_avg_cost),
        paid_unrealized_gain=_s(h.paid_unrealized_gain),
        paid_unrealized_gain_pct=_s(h.paid_unrealized_gain_pct, 1),
        bonus_stripping_note=h.bonus_stripping_note,
    )


def _sold_out_holding(
    ledger: Ledger,
    instrument_id: int,
    sales: list[UnmatchedSale],
    *,
    pan: str | None = None,
    quality_note: str | None = UNMATCHED_SALE_NOTE,
    left_out_reasons: tuple[str, ...] = (),
) -> HoldingSummary:
    """Summary for the detail panel of an instrument that is fully sold out (no open units)."""
    inst = ledger.instruments[instrument_id]
    sold_out_class = scheme_class_on(ledger, instrument_id, ledger.as_of)
    if sales:
        account_ids = sorted({sale.account_id for sale in sales})
    else:
        account_ids = sorted(
            {
                ev.account_id
                for ev in ledger.events
                if ev.instrument_id == instrument_id
                and (pan is None or ledger.accounts[ev.account_id].owner_pan == pan)
            }
        )
    owner_pans = tuple(
        sorted(
            {
                ledger.accounts[a].owner_pan
                for a in account_ids
                if a in ledger.accounts and ledger.accounts[a].owner_pan
            }
        )
    )
    return HoldingSummary(
        instrument_id=inst.id,
        isin=inst.isin,
        amfi_code=inst.amfi_code,
        ticker=inst.ticker,
        name=inst.name,
        kind=inst.effective_kind,
        bucket=inst.bucket,
        amc=inst.amc,
        category=inst.category,
        sub_category=inst.sub_category,
        plan_type=inst.plan_type,
        sector=inst.sector,
        market_cap=inst.market_cap,
        ter=inst.ter,
        units=ZERO,
        avg_cost=None,
        cost_basis=None,
        latest_price=None,
        price_date=None,
        price_source=None,
        prev_close=None,
        market_value=None,
        day_change=None,
        day_change_pct=None,
        unrealized_gain=None,
        unrealized_gain_pct=None,
        xirr_pct=None,
        xirr_annualised=True,
        account_ids=tuple(account_ids),
        owner_pans=owner_pans,
        scheme_basis=sold_out_class.basis,
        scheme_basis_source=sold_out_class.source,
        cost_known=True,
        acquired_known=True,
        cost_unknown_units=ZERO,
        quality_note=quality_note,
        unmatched_sales=tuple(sales),
        xirr_left_out_reasons=left_out_reasons,
    )


def _bucket_label(bucket: str) -> str:
    return {
        "mutual_funds": "Mutual Funds",
        "stocks": "Stocks",
        "etfs": "ETFs",
        "equity": "Stocks & ETFs",
        "fixed_gold": "Fixed & Gold",
    }.get(bucket, bucket.replace("_", " ").title())


def _period_start(period: str, today: date) -> date:
    if period == "1M":
        return today - timedelta(days=30)
    if period == "6M":
        return today - timedelta(days=182)
    if period == "1Y":
        return today - timedelta(days=365)
    if period == "FY":
        yr = today.year if today.month >= 4 else today.year - 1
        return date(yr, 4, 1)
    if period == "CY":
        return date(today.year, 1, 1)
    return date(2000, 1, 1)


def _fmt_inr_lead(val: Decimal) -> str:
    abs_v = abs(val)
    sign = "−" if val < ZERO else ""
    if abs_v >= Decimal("10000000"):
        return f"{sign}₹{(abs_v / Decimal('10000000')):.2f} Cr"
    if abs_v >= Decimal("100000"):
        return f"{sign}₹{(abs_v / Decimal('100000')):.2f} L"
    return f"{sign}₹{abs_v:,.0f}"


def get_db(request: Request):
    cfg: Config = request.app.state.config
    conn = connect_rw(cfg.db_path)
    try:
        yield conn
    finally:
        conn.close()


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


WEB_LOCK_FILENAME = "web.lock"


class _SPACatchAllRoute(APIRoute):
    """Match SPA paths with embedded newlines and leave API errors to the router."""

    def __init__(self, *args, **kwargs):  # noqa: ANN002, ANN003
        super().__init__(*args, **kwargs)
        self.path_regex = re.compile(self.path_regex.pattern, re.DOTALL)

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        path = get_route_path(scope)
        if path == "/api" or path.startswith("/api/"):
            return Match.NONE, {}
        return super().matches(scope)


@contextlib.contextmanager
def _single_web_process_lock(cfg: Config):
    """Refuse a second web server on the same data folder (the rate limits are in memory)."""
    ensure_private_dir(cfg.locks_dir)
    fh = open_private_lock_file(cfg.locks_dir / WEB_LOCK_FILENAME, "a")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                "Another Chavanni web server is already using this data folder. Run only one web "
                "server process per data folder: the recovery-key and bootstrap-token rate limits "
                "are kept in memory, so separate workers would not share them."
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def _tighten_data_permissions(cfg: Config) -> None:
    try:
        cfg.ensure_dirs()  # logs one warning per path it could not change
    except OSError as exc:
        log.warning(
            "Could not make Chavanni's data folder (%s) or config folder (%s) private (%s). Other "
            "users on this machine may be able to read them; fix the folder permissions (chmod 700).",
            cfg.data_dir,
            cfg.config_dir,
            exc.strerror or exc,
        )


_MAX_ERROR_VALUE_DEPTH = 12


def _json_safe_error_value(value: object, *, depth: int = 0) -> object:
    """Make FastAPI validation details JSON-safe even for non-finite or deeply nested JSON input."""
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, dict):
        if depth >= _MAX_ERROR_VALUE_DEPTH:
            return "[nested value truncated]"
        return {str(k): _json_safe_error_value(v, depth=depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        if depth >= _MAX_ERROR_VALUE_DEPTH:
            return "[nested value truncated]"
        return [_json_safe_error_value(v, depth=depth + 1) for v in value]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


_GROUP_KEY_SECRET = secrets.token_bytes(32)


def _public_depository_group_keys(groups: list) -> tuple[dict[str, str], dict[str, str]]:
    """Map internal (PAN, instrument) group keys to opaque keys safe for the browser.

    Keyed with a per-process secret: a plain hash could be reversed by trying every possible PAN.
    The same group keeps its key when a file is previewed again, so given answers stay with it.
    """
    public_by_internal: dict[str, str] = {}
    internal_by_public: dict[str, str] = {}
    for g in groups:
        public = hmac.new(_GROUP_KEY_SECRET, g.group_key.encode(), hashlib.sha256).hexdigest()[:32]
        public_by_internal[g.group_key] = public
        internal_by_public[public] = g.group_key
    return public_by_internal, internal_by_public


def create_app(config: Config | None = None, *, tighten_permissions: bool = True) -> FastAPI:
    """Build the web app.

    Unless `tighten_permissions` is False (used to export the OpenAPI schema, which must not touch
    anyone's data folders), the data and config folders are created private and any group/other
    access on Chavanni's own files is removed, so this holds also when the app is served by
    something other than `chavanni web`. A failure only logs a warning (issue #73).
    """
    if config is None:
        cfg = Config.load_paths() if tighten_permissions else Config.load()
    else:
        cfg = config
    if tighten_permissions:
        from chavanni.core.db.atomic_restore import recover_restore_journal

        recovered = recover_restore_journal(cfg)
        if recovered or config is None:
            cfg = Config.load(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
        _tighten_data_permissions(cfg)
    ledger_cache = LedgerCache(cfg.db_path)
    mcp_server = create_mcp_server(cfg, ledger_cache=ledger_cache)
    mcp_asgi = create_http_mcp_asgi(cfg, mcp_server)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        with _single_web_process_lock(cfg):
            async with mcp_server.session_manager.run():
                yield
            _app.state.ledger_cache.close()

    # No interactive API docs and no public schema: Swagger UI and ReDoc load scripts from a CDN,
    # which the Content-Security-Policy (and a private household app) rightly refuses. The OpenAPI
    # schema for the frontend types comes from `chavanni export-openapi`, not from the server.
    app = FastAPI(
        title="Chavanni API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.add_exception_handler(Exception, internal_error_response)
    @app.exception_handler(RequestValidationError)
    async def _request_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": _json_safe_error_value(exc.errors())},
        )

    app.state.config = cfg
    app.state.auth_limits = AuthRateLimits()
    app.state.ledger_cache = ledger_cache

    def _schedule_price_refresh_if_needed(conn: sqlite3.Connection) -> None:
        if import_prices.instruments_needing_prices(conn):
            import_prices.schedule_price_refresh(cfg)

    @app.middleware("http")
    async def _mcp_exact_path(request: Request, call_next):
        if request.scope.get("path") == "/mcp":
            request.scope["path"] = "/mcp/"
        return await call_next(request)

    app.add_middleware(RejectPanQueryMiddleware)
    # Added last so it is outermost: every response gets the headers, including the static files
    # and the mounted /mcp app.
    app.add_middleware(SecurityHeadersMiddleware, config=cfg)

    # --- Liveness (unauthenticated, minimal disclosure) ---
    @app.get("/api/health", response_model=HealthResponse, tags=["health"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    # --- Auth routes ---
    @app.get("/api/auth/status", response_model=AuthStatusResponse, tags=["auth"])
    def auth_status(request: Request, conn: DbDep) -> AuthStatusResponse:
        sess = current_session(request, conn, cfg)
        cnt = int(conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0])
        rp_id, webauthn_error = webauthn_status(request, cfg)
        return AuthStatusResponse(
            authenticated=sess is not None,
            scope=sess.scope if sess else None,
            has_passkeys=cnt > 0,
            rp_id=rp_id,
            passkey_count=cnt,
            webauthn_error=webauthn_error,
        )

    @app.post("/api/auth/register/options", tags=["auth"])
    def auth_register_options(
        body: RegisterOptionsRequest, request: Request, conn: DbDep
    ) -> dict:
        check_origin(request, cfg)
        return begin_registration(
            request,
            conn,
            cfg,
            bootstrap_token=body.bootstrap_token,
            label=body.label,
        )

    @app.post("/api/auth/register/verify", tags=["auth"])
    def auth_register_verify(
        body: RegisterVerifyRequest, request: Request, response: Response, conn: DbDep
    ) -> dict:
        check_origin(request, cfg)
        return complete_registration(
            request,
            response,
            conn,
            cfg,
            challenge_id=body.challenge_id,
            credential=body.credential,
            bootstrap_token=body.bootstrap_token,
            label=body.label,
        )

    @app.post("/api/auth/login/options", tags=["auth"])
    def auth_login_options(request: Request, conn: DbDep) -> dict:
        check_origin(request, cfg)
        return begin_authentication(request, conn, cfg)

    @app.post("/api/auth/login/verify", tags=["auth"])
    def auth_login_verify(
        body: LoginVerifyRequest, request: Request, response: Response, conn: DbDep
    ) -> dict:
        check_origin(request, cfg)
        return complete_authentication(
            request,
            response,
            conn,
            cfg,
            challenge_id=body.challenge_id,
            credential=body.credential,
        )

    @app.post("/api/auth/recovery/login", tags=["auth"])
    def auth_recovery_login(
        body: RecoveryLoginRequest, request: Request, response: Response, conn: DbDep
    ) -> dict:
        check_origin(request, cfg)
        # A recovery session must register a replacement passkey, which an IP host can't do.
        _, webauthn_error = webauthn_status(request, cfg)
        if webauthn_error is not None:
            raise HTTPException(status_code=400, detail=webauthn_error)
        # Count the attempt before the slow scrypt check, so parallel guesses cannot all pass the
        # limit while the first one is being verified.
        reserve_attempt(request, AuthRateLimits.RECOVERY)
        if not verify_recovery_key(conn, body.recovery_key):
            raise HTTPException(status_code=401, detail="Invalid recovery key.")
        auth_limits(request).succeeded(AuthRateLimits.RECOVERY, client_address(request))
        sess = create_session(
            conn, scope="passkey_recovery_only", user_agent=request.headers.get("user-agent")
        )
        set_session_cookie(response, cfg, sess)
        return {
            "authenticated": True,
            "scope": "passkey_recovery_only",
            "message": "Recovery key accepted. Register a new passkey now.",
        }

    @app.post("/api/auth/logout", tags=["auth"])
    def auth_logout(request: Request, response: Response, conn: DbDep) -> dict:
        check_origin(request, cfg)
        sess = current_session(request, conn, cfg)
        if sess is not None:
            with write_tx(conn):
                conn.execute("DELETE FROM sessions WHERE id = ?", (sess.row_id,))
        clear_session_cookie(response, cfg)
        return {"authenticated": False}

    # --- Protected Portfolio API ---
    @app.get("/api/meta", response_model=MetaResponse, tags=["portfolio"])
    def get_meta(request: Request, conn: DbDep) -> MetaResponse:
        require_full_session(request, conn, cfg)
        pans = [
            PanDto(
                pan=r["pan"],
                pan_id=r["pan_id"],
                label=redact_pans(str(r["label"])),
                is_primary=bool(r["is_primary"]),
            )
            for r in conn.execute("SELECT * FROM pans ORDER BY is_primary DESC, label ASC")
        ]
        accounts = [
            AccountDto(
                id=r["id"],
                kind=r["kind"],
                institution=r["institution"],
                external_id=r["external_id"],
                owner_pan=r["owner_pan"],
                status=r["status"],
            )
            for r in conn.execute("SELECT * FROM accounts WHERE status = 'active' ORDER BY institution, external_id")
        ]
        today = today_ist()
        cur_fy = indian_fy(today)
        cur_yr = int(cur_fy.split("-")[0])
        # Every year back to the first recorded transaction, and at least the last five.
        first = conn.execute(
            """
            SELECT MIN(le.trade_date) AS d FROM ledger_events le
            JOIN accounts a ON a.id = le.account_id
            WHERE le.event_type != 'REVERSAL' AND a.status != 'superseded'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """
        ).fetchone()["d"]
        first_yr = cur_yr - 4
        if first:
            first_yr = min(first_yr, int(indian_fy(date.fromisoformat(first)).split("-")[0]))
        fys = [f"{y}-{(y + 1) % 100:02d}" for y in range(cur_yr, first_yr - 1, -1)]
        return MetaResponse(
            pans=pans,
            accounts=accounts,
            available_fys=fys,
            current_fy=cur_fy,
            as_of=today.isoformat(),
            corporate_action_allotment_lead_days=corp_actions.MAX_ALLOTMENT_LEAD_DAYS,
        )

    @app.get("/api/overview", response_model=OverviewResponse, tags=["portfolio"])
    def get_overview(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
        period: str = Query(default="ALL"),
    ) -> OverviewResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        today = today_ist()
        ledger = ledger_cache.get(today)
        rep = replay_lots(ledger)
        holdings_list = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)

        # Invested, gain and XIRR leave out holdings whose cost or purchase date is unknown
        # (core/ledger/quality.py); net worth still includes their market value.
        totals = portfolio_totals(ledger, holdings_list, pan=pan or None, bucket=bucket, replay=rep)
        net_worth_opt = totals.net_worth
        total_gain = totals.gain
        total_gain_pct = totals.gain_pct
        day_summary = day_change_summary(holdings_list)
        day_change = day_summary.change
        day_chg_pct = day_summary.change_pct

        start_d = _period_start(period.upper(), today)
        twr_res = twr_and_series(
            ledger,
            start_d,
            today,
            pan=pan or None,
            bucket=bucket,
            max_points=_MAX_CHART_POINTS,
            replay=rep,
        )
        xirr_res = totals.xirr

        staleness = _staleness_limits(conn, cfg)
        reconcile_rows_ov = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
        hq_by_inst = {
            h.instrument_id: holding_quality(
                ledger,
                h,
                replay=rep,
                reconcile_rows=reconcile_rows_ov,
                pan=pan or None,
                bucket=bucket,
                pan_id=_pan_id_for(ledger, pan) or _owner_pan_id(ledger, h.owner_pans),
                staleness_days=staleness,
            )
            for h in holdings_list
        }
        ov_pid = _pan_id_for(ledger, pan)
        has_events_ov = has_scope_events(ledger, pan=pan or None, bucket=bucket)
        scope_mismatches = mismatch_reasons(ledger, reconcile_rows_ov, pan=pan or None)
        is_empty_ov = not holdings_list and not has_events_ov and not scope_mismatches
        total_parts = reasons_except(hq_by_inst.values(), {UNITS_MISMATCH}) + scope_mismatches
        net_quality = figure_quality(
            "net_worth",
            total_parts,
            figure_known=net_worth_opt is not None,
            empty=is_empty_ov,
            pan_id=ov_pid,
        )
        day_quality = figure_quality(
            "day_change",
            total_parts,
            figure_known=day_change is not None,
            empty=is_empty_ov,
            pan_id=ov_pid,
        )
        invested_quality = figure_quality(
            "invested",
            hq_by_inst.values(),
            figure_known=totals.invested is not None,
            empty=is_empty_ov,
            pan_id=ov_pid,
        )
        gain_quality = figure_quality(
            "unrealized_gain",
            total_parts,
            figure_known=total_gain is not None,
            empty=is_empty_ov,
            pan_id=ov_pid,
        )
        ov_left_out = returns_left_out(ledger, rep, pan=pan or None, bucket=bucket)
        xirr_quality = returns_quality(
            ov_left_out,
            holdings_list,
            hq_by_inst,
            ledger=ledger,
            reconcile_rows=reconcile_rows_ov,
            pan=pan or None,
            mode="xirr",
            figure_known=xirr_res.rate_pct is not None,
            empty=is_empty_ov,
            pan_id=ov_pid,
            has_events=has_events_ov,
        )
        twr_quality = returns_quality(
            ov_left_out,
            holdings_list,
            hq_by_inst,
            ledger=ledger,
            reconcile_rows=reconcile_rows_ov,
            pan=pan or None,
            mode="twr",
            figure_known=twr_res.twr_pct is not None,
            empty=is_empty_ov,
            pan_id=ov_pid,
            has_events=has_events_ov,
        )
        provenance = provenance_dates(ledger, holdings_list, pan=pan or None)

        scope_label = (
            f"PAN {redact_pans(ledger.pans[pan].label)}" if pan and pan in ledger.pans else "Family"
        )
        if bucket != "all":
            scope_label = f"{scope_label} · {_bucket_label(bucket)}"

        if is_empty_ov:
            lead = f"{scope_label} has no holdings yet."
        elif net_worth_opt is None:
            lead = f"{scope_label} has no priced holdings yet. Sync AMFI NAVs or NSE Bhavcopy to value positions."
        else:
            twr_txt = f"{twr_res.twr_pct:.1f}%{' p.a.' if twr_res.annualised else ''}" if twr_res.twr_pct is not None else "—"
            xirr_txt = f"{xirr_res.rate_pct:.1f}%{' p.a.' if xirr_res.annualised else ''}" if xirr_res.rate_pct is not None else "—"
            if total_gain_pct is not None:
                gain_word = "up" if total_gain_pct >= ZERO else "down"
                cost_txt = f"{gain_word} {abs(total_gain_pct):.1f}% on cost"
            else:
                cost_txt = "gain unknown until costs are entered"
            lead = (
                f"{scope_label} net worth is {_fmt_inr_lead(net_worth_opt)}, {cost_txt}. "
                f"TWR · portfolio is {twr_txt}; XIRR · your money is {xirr_txt}"
            )
            if not lead.endswith("."):
                lead += "."
        if totals.cost_unknown_count:
            n_unknown = totals.cost_unknown_count
            lead += (
                f" {n_unknown} holding{'s' if n_unknown != 1 else ''} with an unknown cost "
                f"{'are' if n_unknown != 1 else 'is'} left out of invested, gain and XIRR."
            )
        if totals.unpriced_count:
            n_unpriced = totals.unpriced_count
            lead += (
                f" {n_unpriced} holding{'s' if n_unpriced != 1 else ''} with no price "
                f"{'are' if n_unpriced != 1 else 'is'} left out of invested and gain."
            )
        # Holdings whose open lots have a known cost but whose history does not (issue #84 review).
        n_date_only = sum(
            1
            for h in holdings_list
            if h.cost_basis is not None and PURCHASE_DATE_UNKNOWN in h.xirr_left_out_reasons
        )
        n_sold_cost = sum(
            1
            for h in holdings_list
            if h.cost_basis is not None
            and COST_UNKNOWN in h.xirr_left_out_reasons
            and PURCHASE_DATE_UNKNOWN not in h.xirr_left_out_reasons
        )
        if n_date_only > 0:
            lead += (
                f" XIRR also leaves out {n_date_only} holding{'s' if n_date_only != 1 else ''} "
                "with an unknown purchase date."
            )
        if n_sold_cost > 0:
            lead += (
                f" XIRR also leaves out {n_sold_cost} holding{'s' if n_sold_cost != 1 else ''} "
                "with an unknown cost for units already sold."
            )
        n_price_missing = sum(n for code, n in totals.left_out_counts if code == "price_missing")
        n_sales = max(0, totals.twr_excluded_count - n_price_missing)
        if n_sales > 0:
            lead += (
                f" XIRR and TWR leave out {n_sales} instrument{'s' if n_sales != 1 else ''} "
                "with a sale or transfer out whose price, value or earlier purchase is unknown."
            )
        if n_price_missing > 0:
            lead += (
                f" XIRR and TWR also leave out {n_price_missing} instrument"
                f"{'s' if n_price_missing != 1 else ''} with no price."
            )

        # Freshness chips (honoring live app_settings staleness overrides)
        prefs = get_app_settings(conn)
        cas_thresh = int(prefs.get("staleness_cas_days", cfg.staleness_days.get("cas_cams", 35)))
        brk_thresh = int(prefs.get("staleness_broker_days", cfg.staleness_days.get("zerodha_tradebook", 35)))
        nav_thresh = int(prefs.get("staleness_nav_days", cfg.staleness_days.get("amfi_nav", 3)))
        bhav_thresh = int(prefs.get("staleness_bhavcopy_days", cfg.staleness_days.get("nse_bhavcopy", 4)))

        chips: list[FreshnessChipDto] = []
        cas_last = max(
            (
                d
                for d in (
                    ledger.import_latest_dates.get(k)
                    for k in ("cas_cams", "cas_kfintech", "cas_nsdl", "cas_cdsl")
                )
                if d is not None
            ),
            default=None,
        )
        if cas_last is not None:
            cas_age = (today - cas_last).days
            chips.append(
                FreshnessChipDto(
                    source_kind="cas_cams",
                    label="CAMS/KFintech CAS",
                    last_date=cas_last.isoformat(),
                    age_days=cas_age,
                    stale=(cas_age > cas_thresh),
                )
            )
        for sk, label, thresh in [
            ("zerodha_tradebook", "Zerodha", brk_thresh),
            ("cdsl_dpc9", "CDSL DPC9", brk_thresh),
        ]:
            last_d = ledger.import_latest_dates.get(sk)
            if last_d is not None:
                age = (today - last_d).days
                chips.append(
                    FreshnessChipDto(
                        source_kind=sk,
                        label=label,
                        last_date=last_d.isoformat(),
                        age_days=age,
                        stale=(age > thresh),
                    )
                )
        # Feed freshness chips: age is the date of the data fetched, not when the job last ran, so a
        # job that succeeds but only finds old prices still shows as old.
        for jname, label, thresh in [
            ("sync-nav", "AMFI NAV", nav_thresh),
            ("sync-bhavcopy", "NSE Bhavcopy", bhav_thresh),
        ]:
            check = latest_feed_check(conn, jname)
            ld = latest_feed_data_date(conn, jname)
            age = (today - ld).days if ld else None
            chips.append(
                FreshnessChipDto(
                    source_kind=jname,
                    label=label,
                    last_date=ld.isoformat() if ld else None,
                    age_days=age,
                    stale=(age is None or age > thresh),
                    last_checked_at=check.last_checked_at,
                )
            )
        bld = latest_feed_data_date(conn, "sync-benchmark")
        bage = (today - bld).days if bld else None
        chips.append(
            FreshnessChipDto(
                source_kind="sync-benchmark",
                label="Nifty 50 TRI",
                last_date=bld.isoformat() if bld else None,
                age_days=bage,
                stale=(bage is None or bage > max(nav_thresh, 5)),
                last_checked_at=latest_feed_check(conn, "sync-benchmark").last_checked_at,
            )
        )

        # Allocation table and look-through coverage
        lt = compute_look_through(
            ledger,
            pan=pan or None,
            bucket=bucket,
            holdings_list=holdings_list,
            staleness_days=staleness,
            replay=rep,
        )
        scope_mismatches_by_label: dict[str, list] = {}
        for r in reconcile_rows_ov:
            if r.status != "mismatch":
                continue
            hm = next((h for h in holdings_list if h.instrument_id == r.instrument_id), None)
            if hm is not None:
                lbl = classify_asset_label(
                    hm.kind,
                    hm.scheme_basis,
                    name=hm.name,
                    category=hm.category,
                    sub_category=hm.sub_category,
                    ticker=hm.ticker,
                )
            else:
                inst = ledger.instruments.get(r.instrument_id)
                if inst is None:
                    continue
                lbl = classify_asset_label(
                    inst.kind,
                    scheme_class_on(ledger, inst.id, ledger.as_of).basis,
                    name=inst.name,
                    category=inst.category,
                    sub_category=inst.sub_category,
                    ticker=inst.ticker,
                )
            scope_mismatches_by_label.setdefault(lbl, []).extend(
                mismatch_reasons(ledger, [r], pan=pan or None)
            )
        alloc_map: dict[str, dict[str, Decimal]] = {}
        alloc_holdings: dict[str, list] = {}
        for h in holdings_list:
            lbl = classify_asset_label(
                h.kind,
                h.scheme_basis,
                name=h.name,
                category=h.category,
                sub_category=h.sub_category,
                ticker=h.ticker,
                guessed=h.scheme_basis_source == "guess",
            )
            alloc_holdings.setdefault(lbl, []).append(h)
            entry = alloc_map.setdefault(
                lbl,
                {
                    "cost": ZERO,
                    "adj": ZERO,
                    "known_val": ZERO,
                    "val": ZERO,
                    "day": ZERO,
                    "known": ZERO,
                    "unknown": ZERO,
                    "unknown_val": ZERO,
                    "unpriced": ZERO,
                    "priced": ZERO,
                    "day_has": ZERO,
                },
            )
            if h.market_value is None:
                # A holding with no price counts only as unpriced, whatever its cost.
                entry["unpriced"] += Decimal("1")
            else:
                entry["priced"] += Decimal("1")
                entry["val"] += h.market_value
                if h.cost_basis is None:
                    entry["unknown"] += Decimal("1")
                    entry["unknown_val"] += h.market_value
                else:
                    entry["known"] += Decimal("1")
                    entry["cost"] += h.cost_basis
                    entry["adj"] += h.bonus_stripping_adjustment
                    entry["known_val"] += h.market_value
            if h.market_value is not None and h.day_change is not None:
                entry["day_has"] += Decimal("1")
                entry["day"] += h.day_change

        # Cost and gain per row cover only priced holdings whose cost is known, as the headline
        # invested does, so the rows add up to it; the rest is reported per row as
        # cost_unknown_* (priced) and unpriced_count (no price).
        alloc_rows: list[AllocationRowDto] = []
        tot_v = sum((v["val"] for v in alloc_map.values()), ZERO)
        for lbl, d in sorted(alloc_map.items(), key=lambda x: x[1]["val"], reverse=True):
            any_known = d["known"] > ZERO
            tax_cost = d["cost"] + d["adj"]
            ug = (d["known_val"] - tax_cost) if any_known else None
            ug_pct = (ug / tax_cost * HUNDRED) if ug is not None and tax_cost > ZERO else None
            pct = (
                (d["val"] / tot_v * HUNDRED)
                if d["priced"] > ZERO and tot_v > ZERO
                else None
            )
            alloc_rows.append(
                AllocationRowDto(
                    label=lbl,
                    cost_basis=(_s(d["cost"]) or "0.00") if any_known else None,
                    market_value=_s(d["val"]) if d["priced"] > ZERO else None,
                    pct=f"{pct:.1f}" if pct is not None else None,
                    day_change=_s(d["day"]) if d["day_has"] > ZERO else None,
                    unrealized_gain=_s(ug),
                    unrealized_gain_pct=_s(ug_pct, 1),
                    bonus_stripping_adjustment=_s(d["adj"]) or "0.00",
                    cost_unknown_count=int(d["unknown"]),
                    cost_unknown_value=_s(d["unknown_val"]) if d["unknown"] > ZERO else None,
                    unpriced_count=int(d["unpriced"]),
                    quality=_quality_dto(
                        figure_quality(
                            "allocation",
                            reasons_except(
                                (hq_by_inst[h.instrument_id] for h in alloc_holdings.get(lbl, ())),
                                {UNITS_MISMATCH},
                            )
                            + scope_mismatches_by_label.get(lbl, []),
                            figure_known=bool(alloc_holdings.get(lbl))
                            and any(h.market_value is not None for h in alloc_holdings.get(lbl, ())),
                            pan_id=ov_pid,
                        ),
                        pan_id=ov_pid,
                    ),
                )
            )

        # Recent events (top 12)
        recent: list[RecentEventDto] = []
        for ev in reversed(ledger.events):
            ev = ledger.settlement_remainders.get(ev.id, ev)
            acc = ledger.accounts[ev.account_id]
            inst = ledger.instruments[ev.instrument_id]
            if pan and acc.owner_pan != pan:
                continue
            if not inst.matches_bucket(bucket):
                continue
            recent.append(
                RecentEventDto(
                    id=ev.id,
                    trade_date=ev.trade_date.isoformat(),
                    event_type=ev.event_type,
                    instrument_id=inst.id,
                    instrument_name=inst.name,
                    account_label=f"{acc.institution} · {acc.external_id}",
                    owner_pan=acc.owner_pan,
                    quantity=format_event_decimal(ev.quantity, 4),
                    price=format_event_decimal(ev.price, 2),
                    amount=format_event_decimal(_display_event_amount(ev), 2),
                    fees=format_event_decimal(ev.fees, 2),
                    source_kind=ev.source_kind,
                    **_event_quality(ledger, ev),
                    **_statement_fields(ev),
                )
            )
            if len(recent) >= 12:
                break

        dismissed = {
            r["note_key"]: (r["action"], r["until_date"])
            for r in conn.execute("SELECT * FROM dismissed_notes")
        }
        notes = compute_risk_notes(
            ledger,
            cfg,
            dismissed=dismissed,
            pan_ids=pan_ids(conn),
            pan=pan or None,
            holdings_list=holdings_list,
            lookthrough=lt,
            replay=rep,
        )

        # Visual dashboard slices: top holdings, gainers, losers, 12M cashflow pace
        priced_h = [h for h in holdings_list if h.market_value is not None and h.market_value > ZERO]
        tot_mv_h = sum((h.market_value for h in priced_h if h.market_value is not None), ZERO)

        def _map_ov_h(h) -> OverviewHoldingDto:
            mv = h.market_value or ZERO
            wt = (mv / tot_mv_h * HUNDRED) if tot_mv_h > ZERO else ZERO
            return OverviewHoldingDto(
                instrument_id=h.instrument_id,
                name=h.name,
                kind=h.kind,
                market_value=_s(mv) or "0.00",
                cost_basis=_s(h.cost_basis),
                weight_pct=f"{wt:.1f}",
                unrealized_gain=_s(h.unrealized_gain),
                unrealized_gain_pct=_s(h.unrealized_gain_pct, 1),
                day_change=_s(h.day_change),
                day_change_pct=_s(h.day_change_pct, 1),
                pending_bonus_note=h.pending_bonus_note,
            )

        top_holdings = [_map_ov_h(h) for h in priced_h[:8]]
        gainers = sorted(
            [h for h in priced_h if h.unrealized_gain_pct is not None and h.unrealized_gain_pct > ZERO],
            key=lambda h: h.unrealized_gain_pct or ZERO,
            reverse=True,
        )[:5]
        losers = sorted(
            [h for h in priced_h if h.unrealized_gain_pct is not None and h.unrealized_gain_pct < ZERO],
            key=lambda h: h.unrealized_gain_pct or ZERO,
        )[:5]

        # Last 12 calendar months external inflows vs outflows
        month_keys: list[tuple[int, int, str, str]] = []
        y0, m0 = today.year, today.month
        for offset in range(11, -1, -1):
            total_m = (y0 * 12 + (m0 - 1)) - offset
            yy, mm0 = divmod(total_m, 12)
            mm = mm0 + 1
            m_date = date(yy, mm, 1)
            month_keys.append((yy, mm, m_date.strftime("%Y-%m"), m_date.strftime("%b %y")))
        cf_map: dict[str, dict[str, Decimal]] = {
            mk: {"in": ZERO, "out": ZERO} for _, _, mk, _ in month_keys
        }
        first_month_start = date(month_keys[0][0], month_keys[0][1], 1)
        for ev in ledger.events:
            if ev.trade_date < first_month_start or ev.trade_date > today:
                continue
            acc = ledger.accounts.get(ev.account_id)
            if acc is None or acc.status == "superseded":
                continue
            if pan and acc.owner_pan != pan:
                continue
            inst = ledger.instruments[ev.instrument_id]
            if not inst.matches_bucket(bucket):
                continue
            mk = f"{ev.trade_date.year:04d}-{ev.trade_date.month:02d}"
            if mk not in cf_map:
                continue
            if ev.event_type in INFLOW_TYPES:
                # Units with an unknown cost (opening balances, transfers) are not money put in.
                if event_facts(ledger, ev).cost_known:
                    cf_map[mk]["in"] += ev.amount + ev.fees
            elif ev.event_type in OUTFLOW_TYPES:
                cf_map[mk]["out"] += max(ZERO, ev.amount - ev.fees)
            elif ev.event_type == "INTEREST" and inst.kind not in CASH_LEDGER_KINDS and ev.amount > ZERO:
                cf_map[mk]["out"] += max(ZERO, ev.amount - ev.fees)

        monthly_cfs = [
            MonthlyCashflowDto(
                month_key=mk,
                label=lbl,
                inflow=_s(cf_map[mk]["in"]) or "0.00",
                outflow=_s(cf_map[mk]["out"]) or "0.00",
                net=_s(cf_map[mk]["in"] - cf_map[mk]["out"]) or "0.00",
            )
            for _, _, mk, lbl in month_keys
        ]

        asset_mix_slices = [
            BreakdownSliceDto(label=s.label, value=_s(s.value) or "0.00", pct=f"{s.pct:.1f}")
            for s in lt.asset_allocation
        ]
        if not asset_mix_slices and alloc_rows:
            asset_mix_slices = [
                BreakdownSliceDto(
                    label=r.label,
                    value=r.market_value,
                    pct=r.pct,
                )
                for r in alloc_rows
                if r.market_value is not None and r.pct is not None
            ]

        return OverviewResponse(
            as_of=today.isoformat(),
            scope_label=scope_label,
            net_worth=_s(net_worth_opt),
            total_invested=_s(totals.invested),
            total_gain=_s(total_gain),
            total_gain_pct=_s(total_gain_pct, 1),
            bonus_stripping_adjustment=_s(totals.bonus_stripping_adjustment) or "0.00",
            day_change=_s(day_change),
            day_change_pct=_s(day_chg_pct, 1),
            day_change_holdings_count=day_summary.holdings_count,
            day_change_dates=[d.isoformat() for d in day_summary.dates],
            twr_pct=_s(twr_res.twr_pct, 1),
            twr_annualised=twr_res.annualised,
            benchmark_twr_pct=_s(twr_res.benchmark_twr_pct, 1),
            xirr_pct=_s(xirr_res.rate_pct, 1),
            xirr_annualised=xirr_res.annualised,
            xirr_multi_root_warning=xirr_res.multi_root_warning,
            lead_sentence=lead,
            freshness_chips=chips,
            allocation_rows=alloc_rows,
            twr_series=[
                TwrPointDto(
                    as_of=p.as_of.isoformat(),
                    portfolio_value=_s(p.portfolio_value) or "0.00",
                    invested=_s(p.invested) or "0.00",
                    twr_pct=_s(p.twr_pct, 1),
                    benchmark_pct=_s(p.benchmark_pct, 1),
                )
                for p in twr_res.points
            ],
            recent_events=recent,
            risk_notes=[
                RiskNoteDto(
                    note_key=n.note_key,
                    severity=n.severity,
                    title=n.title,
                    body=n.body,
                    link_path=n.link_path,
                    link_label=n.link_label,
                )
                for n in notes
            ],
            holdings_count=len(holdings_list),
            asset_mix=asset_mix_slices,
            market_cap_mix=[
                BreakdownSliceDto(label=s.label, value=_s(s.value) or "0.00", pct=f"{s.pct:.1f}")
                for s in lt.market_cap_allocation
            ],
            sector_mix=[
                BreakdownSliceDto(label=s.label, value=_s(s.value) or "0.00", pct=f"{s.pct:.1f}")
                for s in lt.sector_allocation[:8]
            ],
            top_holdings=top_holdings,
            top_gainers=[_map_ov_h(h) for h in gainers],
            top_losers=[_map_ov_h(h) for h in losers],
            monthly_cashflows=monthly_cfs,
            cost_unknown_count=totals.cost_unknown_count,
            cost_unknown_value=_s(totals.cost_unknown_value) if totals.cost_unknown_count else None,
            unpriced_count=totals.unpriced_count,
            xirr_excluded_count=totals.xirr_excluded_count,
            pending_bonus_note=(
                " ".join(h.pending_bonus_note for h in holdings_list if h.pending_bonus_note)
                or None
            ),
            twr_excluded_count=totals.twr_excluded_count,
            returns_left_out=[
                ReturnsLeftOutDto(
                    code=code,
                    label=RETURN_LEFT_OUT_LABELS[code],
                    count=n,
                    twr=code in TWR_LEFT_OUT_REASONS,
                )
                for code, n in totals.left_out_counts
            ],
            net_worth_quality=_quality_dto(net_quality, pan_id=ov_pid),
            day_change_quality=_quality_dto(day_quality, pan_id=ov_pid),
            invested_quality=_quality_dto(invested_quality, pan_id=ov_pid),
            gain_quality=_quality_dto(gain_quality, pan_id=ov_pid),
            xirr_quality=_quality_dto(xirr_quality, pan_id=ov_pid),
            twr_quality=_quality_dto(twr_quality, pan_id=ov_pid),
            price_dates=list(provenance["price_dates"]),
            statement_dates=dict(provenance["statement_dates"]),
            import_dates=dict(provenance["import_dates"]),
            look_through_dates=list(provenance["look_through_dates"]),
        )

    @app.get("/api/data-health", response_model=DataHealthResponse, tags=["portfolio"])
    def get_data_health(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> DataHealthResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        payload = build_data_health(
            ledger,
            conn,
            cfg,
            pan=pan,
            pan_id=_pan_id_for(ledger, pan),
            bucket=bucket,
            family_scope="Family",
        )
        return DataHealthResponse(**payload)

    @app.get("/api/holdings", response_model=list[HoldingDto], tags=["portfolio"])
    def get_holdings(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> list[HoldingDto]:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        rep = replay_lots(ledger)
        rows = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)
        rec_rows = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
        staleness = _staleness_limits(conn, cfg)
        return [
            _holding_dto(
                ledger,
                h,
                replay=rep,
                reconcile_rows=rec_rows,
                pan=pan or None,
                bucket=bucket,
                staleness_days=staleness,
            )
            for h in rows
        ]

    @app.get("/api/holdings/summary", response_model=HoldingsSummaryResponse, tags=["portfolio"])
    def get_holdings_summary(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> HoldingsSummaryResponse:
        """Quality of the Holdings ribbon totals, from the same model/table as Overview."""
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        rep = replay_lots(ledger)
        rows = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)
        rec_rows = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
        staleness = _staleness_limits(conn, cfg)
        hq = {
            h.instrument_id: holding_quality(
                ledger,
                h,
                replay=rep,
                reconcile_rows=rec_rows,
                pan=pan or None,
                bucket=bucket,
                staleness_days=staleness,
            )
            for h in rows
        }
        tot = portfolio_totals(ledger, rows, pan=pan or None, bucket=bucket, replay=rep)
        mismatches = mismatch_reasons(ledger, rec_rows, pan=pan or None)
        has_events = has_scope_events(ledger, pan=pan or None, bucket=bucket)
        is_empty = not rows and not has_events and not mismatches
        parts = reasons_except(hq.values(), {UNITS_MISMATCH}) + mismatches
        pid = _pan_id_for(ledger, pan)
        return HoldingsSummaryResponse(
            invested_quality=_quality_dto(
                figure_quality(
                    "invested",
                    hq.values(),
                    figure_known=tot.invested is not None,
                    empty=is_empty,
                    pan_id=pid,
                ),
                pan_id=pid,
            ),
            market_value_quality=_quality_dto(
                figure_quality(
                    "net_worth",
                    parts,
                    figure_known=tot.net_worth is not None,
                    empty=is_empty,
                    pan_id=pid,
                ),
                pan_id=pid,
            ),
            gain_quality=_quality_dto(
                figure_quality(
                    "unrealized_gain",
                    parts,
                    figure_known=tot.gain is not None,
                    empty=is_empty,
                    pan_id=pid,
                ),
                pan_id=pid,
            ),
        )

    @app.get("/api/unmatched-sales", response_model=list[UnmatchedSaleDto], tags=["portfolio"])
    def get_unmatched_sales(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> list[UnmatchedSaleDto]:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        return [
            _unmatched_sale_dto(s)
            for s in compute_unmatched_sales(ledger, pan=pan or None, bucket=bucket)
        ]

    @app.get("/api/holdings/{instrument_id}", response_model=HoldingDetailResponse, tags=["portfolio"])
    def get_holding_detail(
        instrument_id: SqliteId,
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
    ) -> HoldingDetailResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        if instrument_id not in ledger.instruments:
            raise HTTPException(status_code=404, detail="Instrument not found.")
        rep = replay_lots(ledger)
        rec_rows = compute_reconcile(ledger, pan=pan or None)
        staleness = _staleness_limits(conn, cfg)
        hs = [h for h in compute_holdings(ledger, rep, pan=pan or None) if h.instrument_id == instrument_id]
        if hs:
            h = hs[0]
        else:
            sales = [
                s
                for s in compute_unmatched_sales(ledger, rep, pan=pan or None)
                if s.instrument_id == instrument_id
            ]
            left_out = returns_left_out(ledger, rep, pan=pan or None).reasons.get(instrument_id, ())
            if sales:
                h = _sold_out_holding(
                    ledger, instrument_id, sales, pan=pan, left_out_reasons=left_out
                )
            elif any(
                m.instrument_id == instrument_id
                and (pan is None or m.owner_pan == pan)
                for m in rep.closed_matches
            ) or any(
                ev.instrument_id == instrument_id
                and (
                    pan is None
                    or (
                        (acc := ledger.accounts.get(ev.account_id)) is not None
                        and acc.owner_pan == pan
                    )
                )
                for ev in ledger.events
            ):
                # Fully sold out with matched sales, or an emptied cash-ledger fund (EPF/PPF with
                # a full withdrawal): reachable so its events and tax class can still be opened.
                h = _sold_out_holding(
                    ledger,
                    instrument_id,
                    [],
                    pan=pan,
                    quality_note=None,
                    left_out_reasons=left_out,
                )
            else:
                raise HTTPException(
                    status_code=404,
                    detail="No active holding for this instrument in current scope.",
                )
        cur_px = h.latest_price
        held_ids = held_instrument_ids(rep, pan=pan or None)
        lots_out: list[LotDto] = []
        for lot in rep.open_lots:
            if lot.instrument_id != instrument_id or instrument_id not in held_ids:
                continue
            if lot.remaining_units <= ZERO:
                continue
            if pan and lot.owner_pan != pan:
                continue
            acc = ledger.accounts[lot.account_id]
            lots_out.append(
                LotDto(
                    lot_id=lot.lot_id,
                    account_id=lot.account_id,
                    account_label=f"{acc.institution} · {acc.external_id}",
                    owner_pan=lot.owner_pan,
                    instrument_id=instrument_id,
                    instrument_name=h.name,
                    isin=h.isin,
                    kind=h.kind,
                    event_type=lot.event_type,
                    original_units=f"{lot.original_units:.4f}",
                    remaining_units=f"{lot.remaining_units:.4f}",
                    **_lot_figures(
                        ledger,
                        lot,
                        h.scheme_basis,
                        cur_px,
                        price_date=h.price_date,
                        kind=h.kind,
                        price_source=h.price_source,
                        staleness_days=staleness,
                    ),
                )
            )

        evs_out: list[RecentEventDto] = []
        for ev in reversed(ledger.events):
            if ev.instrument_id != instrument_id:
                continue
            ev = ledger.settlement_remainders.get(ev.id, ev)
            acc = ledger.accounts[ev.account_id]
            if pan and acc.owner_pan != pan:
                continue
            evs_out.append(
                RecentEventDto(
                    id=ev.id,
                    trade_date=ev.trade_date.isoformat(),
                    event_type=ev.event_type,
                    instrument_id=instrument_id,
                    instrument_name=h.name,
                    account_label=f"{acc.institution} · {acc.external_id}",
                    owner_pan=acc.owner_pan,
                    quantity=format_event_decimal(ev.quantity, 4),
                    price=format_event_decimal(ev.price, 2),
                    amount=format_event_decimal(_display_event_amount(ev), 2),
                    fees=format_event_decimal(ev.fees, 2),
                    source_kind=ev.source_kind,
                    **_event_quality(ledger, ev),
                    **_statement_fields(ev),
                )
            )

        px_hist = [
            PricePointDto(
                as_of=p.as_of.isoformat(),
                price=_s(p.price) or "0.00",
                source=p.source,
                sgb_price_estimated=p.sgb_price_estimated,
            )
            for p in ledger.prices_by_inst.get(instrument_id, [])[-120:]
        ]
        cas = _corporate_action_dtos(
            conn,
            ledger,
            instrument_id,
            pan or None,
            include_history=False,
            effects=rep.corporate_action_effects,
        )
        pending: list[PendingBonusDto] = []
        whole = corp_actions.is_whole_unit_kind(ledger.instruments[instrument_id].effective_kind)
        for due in rep.pending_bonus_credits:
            acc = ledger.accounts.get(due.account_id)
            if due.instrument_id != instrument_id or acc is None:
                continue
            if pan and acc.owner_pan != pan:
                continue
            pending.append(
                PendingBonusDto(
                    account_label=f"{acc.institution} · {acc.external_id}",
                    action_id=due.action_id,
                    units=_units_text(due.credited_units),
                    due_on=due.credited_on.isoformat(),
                    note=corp_actions.pending_bonus_note(due, whole_units=whole),
                    bonus_stripping_adjustment=_s(due.bonus_stripping_adjustment) or "0.00",
                    bonus_stripping_note=due.bonus_stripping_note,
                )
            )
        fmv18 = ledger.nav_2018.get(instrument_id)
        prefill_dtos: list[BonusCreditPrefillDto] = []
        for prefill in statement_bonus_credit_prefills(
            ledger, rep, instrument_id=instrument_id, pan=pan or None
        ):
            prefill_dtos.append(
                BonusCreditPrefillDto(
                    credit_date=prefill.credit_date.isoformat(),
                    ex_date=prefill.ex_date.isoformat() if prefill.ex_date else "",
                    record_date=(
                        prefill.record_date.isoformat() if prefill.record_date else None
                    ),
                    allotment_date=prefill.allotment_date.isoformat(),
                    ratio_num=prefill.ratio_num,
                    ratio_den=prefill.ratio_den,
                    units=_units_text(prefill.units),
                    account_labels=[
                        f"{ledger.accounts[aid].institution} · {ledger.accounts[aid].external_id}"
                        for aid in prefill.account_ids
                        if aid in ledger.accounts
                    ],
                )
            )
        fmv18_source = ledger.nav_2018_source.get(instrument_id) if fmv18 is not None else None
        bonus_notes = statement_bonus_difference_notes(
            ledger, rep, pan=pan or None
        )

        return HoldingDetailResponse(
            holding=_holding_dto(
                ledger,
                h,
                replay=rep,
                reconcile_rows=rec_rows,
                pan=pan or None,
                staleness_days=staleness,
            ),
            lots=lots_out,
            events=evs_out,
            price_history=px_hist,
            corporate_actions=cas,
            pending_bonus=pending,
            bonus_credit_prefills=prefill_dtos,
            bonus_credit_notes=bonus_notes,
            fmv_2018_01_31=format_fmv_value(fmv18) if fmv18 is not None else None,
            fmv_2018_source=fmv18_source,
            fmv_2018_source_label=fmv_2018_source_label(fmv18_source),
            fmv_2018_entered_by_user=fmv18_source == FMV_USER_SOURCE,
            fmv_2018_applicable=instrument_fmv_2018_applicable(ledger, rep, instrument_id),
            fmv_2018_split=fmv_2018_split_label(ledger, instrument_id),
        )

    @app.patch(
        "/api/instruments/{instrument_id}/sgb-details",
        response_model=SgbDetailsDto,
        tags=["portfolio"],
    )
    def patch_sgb_details(
        instrument_id: SqliteId,
        body: SgbDetailsUpdateRequest,
        request: Request,
        conn: DbDep,
    ) -> SgbDetailsDto:
        require_full_session(request, conn, cfg)
        row = conn.execute(
            "SELECT id, kind, isin, metadata FROM instruments WHERE id = ?", (instrument_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Instrument not found.")
        if str(row["kind"]) != "sgb":
            raise HTTPException(
                status_code=400, detail="SGB issue details apply only to Sovereign Gold Bonds."
            )
        isin = str(row["isin"]).strip().upper() if row["isin"] else None
        if tranche_for_isin(isin) is not None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "This ISIN's issue details come from the built-in SGB table and can't be "
                    "changed. The table has the issue date, maturity date, nominal issue price "
                    "and coupon."
                ),
            )
        try:
            metadata = json.loads(row["metadata"] or "{}")
        except (TypeError, ValueError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        try:
            date_re = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
            for field, label in (
                ("issue_date", "issue date"),
                ("maturity_date", "maturity date"),
            ):
                value = getattr(body, field)
                if value is None:
                    continue
                text = str(value).strip()
                if not text:
                    metadata.pop(field, None)
                    continue
                if not date_re.match(text):
                    raise ValueError(f"The {label} must be YYYY-MM-DD.")
                try:
                    parsed_date = date.fromisoformat(text)
                except ValueError as exc:
                    raise ValueError(f"The {label} must be a valid date in YYYY-MM-DD.") from exc
                metadata[field] = parsed_date.isoformat()
            for field, label in (("face_value", "face value"), ("coupon_pct", "coupon percent")):
                value = getattr(body, field)
                if value is None:
                    continue
                text = str(value).strip()
                if not text:
                    metadata.pop(field, None)
                    continue
                parsed_dec = parse_event_decimal(label, text)
                if parsed_dec < ZERO:
                    raise ValueError(f"The {label} can't be negative.")
                if field == "face_value" and parsed_dec == ZERO:
                    raise ValueError("The face value must be more than 0.")
                if field == "coupon_pct" and parsed_dec > Decimal("20"):
                    raise ValueError("The coupon percent can't be more than 20.")
                metadata[field] = format(parsed_dec, "f")
            issue_s = metadata.get("issue_date")
            maturity_s = metadata.get("maturity_date")
            if issue_s and maturity_s:
                if date.fromisoformat(str(issue_s)) >= date.fromisoformat(str(maturity_s)):
                    raise ValueError("The issue date must be before the maturity date.")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with write_tx(conn):
            conn.execute(
                "UPDATE instruments SET metadata = ? WHERE id = ?",
                (json.dumps(metadata, sort_keys=True), instrument_id),
            )
        return _sgb_details_dto(isin, metadata)

    @app.get("/api/lots", response_model=list[LotDto], tags=["portfolio"])
    def get_lots(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> list[LotDto]:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        rep = replay_lots(ledger)
        holdings_map = {h.instrument_id: h for h in compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)}
        staleness = _staleness_limits(conn, cfg)
        out: list[LotDto] = []
        for lot in rep.open_lots:
            if pan and lot.owner_pan != pan:
                continue
            if lot.remaining_units <= ZERO:
                continue
            h = holdings_map.get(lot.instrument_id)
            if h is None:
                continue
            acc = ledger.accounts[lot.account_id]
            out.append(
                LotDto(
                    lot_id=lot.lot_id,
                    account_id=lot.account_id,
                    account_label=f"{acc.institution} · {acc.external_id}",
                    owner_pan=lot.owner_pan,
                    instrument_id=lot.instrument_id,
                    instrument_name=h.name,
                    isin=h.isin,
                    kind=h.kind,
                    event_type=lot.event_type,
                    original_units=f"{lot.original_units:.4f}",
                    remaining_units=f"{lot.remaining_units:.4f}",
                    **_lot_figures(
                        ledger,
                        lot,
                        h.scheme_basis,
                        h.latest_price,
                        price_date=h.price_date,
                        kind=h.kind,
                        price_source=h.price_source,
                        staleness_days=staleness,
                    ),
                )
            )
        # Lots with an unknown purchase date sort by the date they were recorded.
        out.sort(key=lambda r: (r.acq_date or r.recorded_on or "", r.instrument_name))
        return out

    @app.get("/api/events", response_model=list[RecentEventDto], tags=["portfolio"])
    def get_events(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
        limit: int = Query(default=1000, ge=1, le=5000),
    ) -> list[RecentEventDto]:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        out: list[RecentEventDto] = []
        for ev in reversed(ledger.events):
            ev = ledger.settlement_remainders.get(ev.id, ev)
            acc = ledger.accounts[ev.account_id]
            inst = ledger.instruments[ev.instrument_id]
            if pan and acc.owner_pan != pan:
                continue
            if not inst.matches_bucket(bucket):
                continue
            out.append(
                RecentEventDto(
                    id=ev.id,
                    trade_date=ev.trade_date.isoformat(),
                    event_type=ev.event_type,
                    instrument_id=inst.id,
                    instrument_name=inst.name,
                    account_label=f"{acc.institution} · {acc.external_id}",
                    owner_pan=acc.owner_pan,
                    quantity=format_event_decimal(ev.quantity, 4),
                    price=format_event_decimal(ev.price, 2),
                    amount=format_event_decimal(_display_event_amount(ev), 2),
                    fees=format_event_decimal(ev.fees, 2),
                    source_kind=ev.source_kind,
                    **_event_quality(ledger, ev),
                    **_statement_fields(ev),
                )
            )
            if len(out) >= limit:
                break
        return out

    @app.patch("/api/events/{event_id}", response_model=RecentEventDto, tags=["portfolio"])
    def patch_event(
        event_id: int,
        body: EventUpdateRequest,
        request: Request,
        conn: DbDep,
    ) -> RecentEventDto:
        require_full_session(request, conn, cfg)
        ledger = load_ledger(conn)
        shown = next((ev for ev in ledger.events if ev.id == event_id), None)
        patch_quantity = body.quantity
        patch_amount = body.amount
        display_units = None
        if (
            shown is not None
            and shown.event_type == "OPENING_LOT"
            and shown.statement_units is not None
        ):
            shown_units = abs(shown.quantity)
            display_units = shown_units
            if patch_amount is not None and body.cost_known is not True:
                # The screen shows the amount for the units this balance adds. Sending that amount
                # back unchanged is a no-op, not a change to the stored full statement amount.
                try:
                    sent_amt = parse_event_decimal("amount", patch_amount)
                except ValueError:
                    sent_amt = None
                shown_amt = statement_display_amount(
                    shown.statement_units, shown_units, shown.amount
                )
                if sent_amt is not None and sent_amt == shown_amt:
                    patch_amount = None
            if (
                patch_quantity is not None
                and (body.event_type is None or body.event_type.strip().upper() == "OPENING_LOT")
            ):
                # The screen shows the units this statement balance adds. Sending that number back
                # means "unchanged": keep the stored statement balance Q so the replay still explains
                # the same units. A different added number is saved as Q = added + already explained.
                try:
                    sent_qty = parse_event_decimal("quantity", patch_quantity)
                except ValueError:
                    sent_qty = None
                if sent_qty is not None:
                    display_units = sent_qty
                    if sent_qty == shown_units:
                        patch_quantity = None
                    else:
                        explained = shown.statement_explained or ZERO
                        patch_quantity = str(sent_qty + explained)
        try:
            updated = edit_event(
                conn,
                event_id,
                event_type=body.event_type,
                trade_date=body.trade_date,
                quantity=patch_quantity,
                price=body.price,
                amount=patch_amount,
                fees=body.fees,
                cost_known=body.cost_known,
                acquired_on=body.acquired_on,
                display_units=display_units,
                employee_amount=body.employee_amount,
                employer_amount=body.employer_amount,
                taxable_corpus=body.taxable_corpus,
                confirm_shortfall=body.confirm_shortfall,
            )
        except KeyError as exc:
            detail = str(exc.args[0]) if exc.args else str(exc)
            raise HTTPException(status_code=404, detail=detail) from exc
        except ShortfallRequiredError as exc:
            raise HTTPException(status_code=409, detail=exc.detail()) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _schedule_price_refresh_if_needed(conn)
        updated = dict(updated)
        after = load_ledger(conn)
        updated_id = int(updated["id"])
        fresh = next((ev for ev in after.events if ev.id == updated_id), None)
        source_event = after.memo.get("_source_events", {}).get(updated_id)
        ev = fresh or source_event
        if fresh is not None:
            return _event_dto(after, fresh)
        if ev is not None:
            acc = after.accounts.get(ev.account_id)
            updated["quality"] = quality_payload(
                event_quality(after, ev, pan_id=_pan_id_for(after, acc.owner_pan if acc else None)),
                pan_id=_pan_id_for(after, acc.owner_pan if acc else None),
                instrument_id=ev.instrument_id,
            )
        return RecentEventDto(**updated)

    @app.delete("/api/events/{event_id}", response_model=BulkDeleteEventsResponse, tags=["portfolio"])
    def remove_single_event(
        event_id: int,
        request: Request,
        conn: DbDep,
        confirm_shortfall: bool = Query(default=False),
        body: DeleteEventRequest | None = None,
    ) -> BulkDeleteEventsResponse:
        require_full_session(request, conn, cfg)
        confirm = bool(
            (body.confirm_shortfall if body is not None else False) or confirm_shortfall
        )
        try:
            cnt = delete_events(conn, [event_id], confirm_shortfall=confirm)
        except ShortfallRequiredError as exc:
            raise HTTPException(status_code=409, detail=exc.detail()) from exc
        if cnt == 0:
            raise HTTPException(status_code=404, detail=f"Active event #{event_id} not found.")
        return BulkDeleteEventsResponse(reversed_events=cnt)

    @app.post("/api/events/bulk-delete", response_model=BulkDeleteEventsResponse, tags=["portfolio"])
    def bulk_remove_events(
        body: BulkDeleteEventsRequest,
        request: Request,
        conn: DbDep,
    ) -> BulkDeleteEventsResponse:
        require_full_session(request, conn, cfg)
        try:
            cnt = delete_events(
                conn,
                body.event_ids,
                reason=body.reason,
                confirm_shortfall=body.confirm_shortfall,
            )
        except ShortfallRequiredError as exc:
            raise HTTPException(status_code=409, detail=exc.detail()) from exc
        return BulkDeleteEventsResponse(reversed_events=cnt)

    @app.post(
        "/api/instruments/{instrument_id}/remove",
        response_model=RemoveInstrumentResponse,
        tags=["portfolio"],
    )
    def remove_instrument(
        instrument_id: SqliteId,
        body: RemoveInstrumentRequest,
        request: Request,
        conn: DbDep,
    ) -> RemoveInstrumentResponse:
        require_full_session(request, conn, cfg)
        try:
            res = remove_instrument_events(
                conn,
                instrument_id,
                pan=body.pan,
                ignore_future_imports=body.ignore_future_imports,
                clear_snapshots=body.clear_snapshots,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return RemoveInstrumentResponse(**res)

    def _classification_response(ledger: Ledger, instrument_id: int) -> InstrumentClassificationResponse:
        inst = ledger.instruments[instrument_id]
        auto = automatic_fund_class(ledger, instrument_id)
        chosen = user_override(ledger, instrument_id)
        effective = chosen or (auto.before, auto.from_fy2025)
        return InstrumentClassificationResponse(
            instrument_id=instrument_id,
            can_override=inst.effective_kind in ("mutual_fund", "etf"),
            automatic=TaxClassPeriodDto(before_fy2025_26=auto.before, from_fy2025_26=auto.from_fy2025),
            automatic_sources=TaxClassPeriodDto(
                before_fy2025_26=auto.before_source,
                from_fy2025_26=auto.from_fy2025_source,
            ),
            automatic_note=auto.note,
            user_override=(
                TaxClassPeriodDto(before_fy2025_26=chosen[0], from_fy2025_26=chosen[1]) if chosen else None
            ),
            effective=TaxClassPeriodDto(before_fy2025_26=effective[0], from_fy2025_26=effective[1]),
            effective_sources=TaxClassPeriodDto(
                before_fy2025_26="user" if chosen else auto.before_source,
                from_fy2025_26="user" if chosen else auto.from_fy2025_source,
            ),
            classes=list(BASES),
        )

    def _classification_ledger(conn: sqlite3.Connection, instrument_id: int) -> Ledger:
        ledger = ledger_cache.get()
        if instrument_id not in ledger.instruments:
            exists = conn.execute(
                "SELECT 1 FROM instruments WHERE id = ?", (instrument_id,)
            ).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail="Instrument not found.")
            # #29 keeps only instruments that matter out of the cached ledger; a class can still be
            # read or set for an unheld instrument the catalogue knows.
            return load_ledger(conn, as_of=ledger.as_of, instrument_ids=[instrument_id])
        return ledger

    @app.get(
        "/api/instruments/{instrument_id}/classification",
        response_model=InstrumentClassificationResponse,
        tags=["tax"],
    )
    def get_instrument_classification(
        instrument_id: SqliteId, request: Request, conn: DbDep
    ) -> InstrumentClassificationResponse:
        require_full_session(request, conn, cfg)
        return _classification_response(_classification_ledger(conn, instrument_id), instrument_id)

    @app.post(
        "/api/instruments/{instrument_id}/classification/preview",
        response_model=ClassPreviewResponse,
        tags=["tax"],
    )
    def preview_instrument_classification(
        instrument_id: SqliteId,
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        body: TaxClassChoiceRequest | None = None,
    ) -> ClassPreviewResponse:
        """Which sales change, and by how much, if this choice were saved (no body: back to automatic)."""
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = _classification_ledger(conn, instrument_id)
        try:
            preview = preview_override(
                ledger,
                instrument_id,
                (body.before_fy2025_26, body.from_fy2025_26) if body else None,
                pan=pan,
            )
        except ClassOverrideError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ids = pan_ids(conn)
        return ClassPreviewResponse(
            instrument_id=instrument_id,
            unchanged_sales=preview.unchanged_sales,
            other_changed_sales=preview.other_changed_sales,
            sales=[
                ChangedSaleDto(
                    pan_id=ids.get(c.pan, ""),
                    fy=c.fy,
                    sell_event_id=c.sell_event_id,
                    lot_id=c.lot_id,
                    sell_date=c.sell_date.isoformat(),
                    acq_date=c.acq_date.isoformat(),
                    units=f"{c.units:.4f}",
                    gain=_s(c.gain) or "0.00",
                    after_gain=_s(c.after_gain) or "0.00",
                    before_class=c.before_class,
                    after_class=c.after_class,
                    before_term=c.before_term,
                    after_term=c.after_term,
                    before_section=c.before_section,
                    after_section=c.after_section,
                    before_tax_rate_pct=_s(c.before_rate_pct, 1),
                    after_tax_rate_pct=_s(c.after_rate_pct, 1),
                )
                for c in preview.sales
            ],
            years=[
                ChangedYearDto(
                    pan_id=ids.get(y.pan, ""),
                    fy=y.fy,
                    changed_sales=y.changed_sales,
                    estimated_tax_before=_s(y.estimated_tax_before) or "0.00",
                    estimated_tax_after=_s(y.estimated_tax_after) or "0.00",
                    slab_gain_before=_s(y.slab_gain_before) or "0.00",
                    slab_gain_after=_s(y.slab_gain_after) or "0.00",
                )
                for y in preview.years
            ],
        )

    @app.put(
        "/api/instruments/{instrument_id}/classification",
        response_model=InstrumentClassificationResponse,
        tags=["tax"],
    )
    def put_instrument_classification(
        instrument_id: SqliteId, body: TaxClassChoiceRequest, request: Request, conn: DbDep
    ) -> InstrumentClassificationResponse:
        """Set your own tax class for a fund. It wins over the automatic class and every price sync."""
        require_full_session(request, conn, cfg)
        ledger = _classification_ledger(conn, instrument_id)
        try:
            check_overridable(ledger, instrument_id)
            set_user_override(conn, instrument_id, body.before_fy2025_26, body.from_fy2025_26)
        except ClassOverrideError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _classification_response(_classification_ledger(conn, instrument_id), instrument_id)

    @app.delete(
        "/api/instruments/{instrument_id}/classification",
        response_model=InstrumentClassificationResponse,
        tags=["tax"],
    )
    def delete_instrument_classification(
        instrument_id: SqliteId, request: Request, conn: DbDep
    ) -> InstrumentClassificationResponse:
        """Go back to the automatic class."""
        require_full_session(request, conn, cfg)
        ledger = _classification_ledger(conn, instrument_id)
        try:
            check_overridable(ledger, instrument_id)
        except ClassOverrideError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        clear_user_override(conn, instrument_id)
        return _classification_response(_classification_ledger(conn, instrument_id), instrument_id)

    def _fmv_response(ledger: Ledger, instrument_id: int) -> Fmv2018Response:
        fmv = ledger.nav_2018.get(instrument_id)
        source = ledger.nav_2018_source.get(instrument_id) if fmv is not None else None
        return Fmv2018Response(
            instrument_id=instrument_id,
            fmv=format_fmv_value(fmv) if fmv is not None else None,
            source=source,
            source_label=fmv_2018_source_label(source),
            entered_by_user=source == FMV_USER_SOURCE,
        )

    @app.get(
        "/api/instruments/{instrument_id}/fmv-2018",
        response_model=Fmv2018Response,
        tags=["tax"],
    )
    def get_instrument_fmv_2018(
        instrument_id: SqliteId, request: Request, conn: DbDep
    ) -> Fmv2018Response:
        require_full_session(request, conn, cfg)
        ledger = _classification_ledger(conn, instrument_id)
        return _fmv_response(ledger, instrument_id)

    @app.put(
        "/api/instruments/{instrument_id}/fmv-2018",
        response_model=Fmv2018Response,
        tags=["tax"],
    )
    def put_instrument_fmv_2018(
        instrument_id: SqliteId,
        body: Fmv2018Request,
        request: Request,
        conn: DbDep,
    ) -> Fmv2018Response:
        """Enter or change your own 31-Jan-2018 value; it survives price syncs and imports."""
        require_full_session(request, conn, cfg)
        ledger = _classification_ledger(conn, instrument_id)
        allowed, reason = fmv_2018_value_allowed(ledger, instrument_id)
        if not allowed:
            raise HTTPException(status_code=400, detail=reason)
        try:
            value = parse_event_decimal("31-Jan-2018 value", body.fmv)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if value < Decimal("0.01"):
            raise HTTPException(
                status_code=400,
                detail="The 31-Jan-2018 value must be at least 0.01 (it cannot round to ₹0.00).",
            )
        set_user_fmv_2018(conn, instrument_id, value)
        return _fmv_response(_classification_ledger(conn, instrument_id), instrument_id)

    @app.delete(
        "/api/instruments/{instrument_id}/fmv-2018",
        response_model=Fmv2018Response,
        tags=["tax"],
    )
    def delete_instrument_fmv_2018(
        instrument_id: SqliteId, request: Request, conn: DbDep
    ) -> Fmv2018Response:
        """Remove the value you entered, falling back to any stored or official value."""
        require_full_session(request, conn, cfg)
        _classification_ledger(conn, instrument_id)
        clear_user_fmv_2018(conn, instrument_id)
        return _fmv_response(_classification_ledger(conn, instrument_id), instrument_id)

    @app.get("/api/reconcile", response_model=list[ReconcileRowDto], tags=["reconcile"])
    def get_reconcile(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> list[ReconcileRowDto]:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        rows = compute_reconcile(ledger, pan=pan or None, bucket=bucket)
        return [
            ReconcileRowDto(
                quality=_quality_dto(
                    reconcile_row_quality(
                        r, ledger=ledger, pan_id=_pan_id_for(ledger, r.owner_pan)
                    ),
                    pan_id=_pan_id_for(ledger, r.owner_pan),
                ),
                account_id=r.account_id,
                account_label=r.account_label,
                owner_pan=r.owner_pan,
                instrument_id=r.instrument_id,
                instrument_name=r.instrument_name,
                isin=r.isin,
                as_of=r.as_of.isoformat(),
                source_kind=r.source_kind,
                reported_units=f"{r.reported_units:.4f}",
                computed_units=f"{r.computed_units:.4f}",
                diff_units=f"{r.diff_units:.4f}",
                reported_value=_s(r.reported_value),
                status=r.status,
                scope=r.scope,
                breakdown=[
                    ReconcileAccountPartDto(
                        account_label=pt.account_label,
                        computed_units=f"{pt.computed_units:.4f}",
                        reported_units=(
                            f"{pt.reported_units:.4f}" if pt.reported_units is not None else None
                        ),
                        as_of=pt.as_of.isoformat() if pt.as_of is not None else None,
                    )
                    for pt in r.breakdown
                ],
                note=r.note,
            )
            for r in rows
        ]

    @app.get(
        "/api/reconcile/possible-double-counts",
        response_model=list[PossibleDoubleCountDto],
        tags=["reconcile"],
    )
    def get_possible_double_counts(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
    ) -> list[PossibleDoubleCountDto]:
        """Shares counted twice: broker trades plus a depository row that the trades already explain.

        Report only; nothing is changed.
        """
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        found = find_possible_double_counts(ledger_cache.get())
        return [
            PossibleDoubleCountDto(
                instrument_id=f.instrument_id,
                instrument_name=f.instrument_name,
                isin=f.isin,
                units=f"{f.units:.4f}",
                depository_event_ids=list(f.depository_event_ids),
                depository_import_ids=list(f.depository_import_ids),
                broker_event_ids=list(f.broker_event_ids),
                depository_accounts=list(f.depository_accounts),
                broker_accounts=list(f.broker_accounts),
            )
            for f in found
            if not pan or f.pan == pan
        ]

    @app.get("/api/tax-labels", response_model=TaxLabelsResponse, tags=["tax"])
    def get_tax_labels(
        request: Request,
        conn: DbDep,
        fy: str = Query(default_factory=current_fy_label),
    ) -> TaxLabelsResponse:
        require_full_session(request, conn, cfg)
        clean_fy = _validate_fy_param(fy)
        labels = fy_tax_labels(clean_fy)
        return TaxLabelsResponse(
            fy=labels.fy,
            rule_version=labels.rule_version,
            status=labels.status,
            rule_ref=labels.rule_ref,
            rules_disclaimer=RULES_DISCLAIMER,
            stcg_111a_label=labels.stcg_111a_label,
            stcg_111a_rate_label=labels.stcg_111a_rate_label,
            stcg_111a_note=labels.stcg_111a_note,
            ltcg_112a_label=labels.ltcg_112a_label,
            ltcg_112a_rate_label=labels.ltcg_112a_rate_label,
            ltcg_112a_exemption_label=labels.ltcg_112a_exemption_label,
            ltcg_112a_note=labels.ltcg_112a_note,
            ltcg_112_label=labels.ltcg_112_label,
            ltcg_112_rate_label=labels.ltcg_112_rate_label,
            ltcg_112_note=labels.ltcg_112_note,
            debt_50aa_label=labels.debt_50aa_label,
            debt_50aa_note=labels.debt_50aa_note,
        )

    @app.get("/api/gains", response_model=GainsResponse, tags=["tax"])
    def get_gains(
        request: Request,
        conn: DbDep,
        fy: str = Query(default_factory=current_fy_label),
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> GainsResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id, required=True)
        clean_fy = _validate_fy_param(fy)
        ledger = ledger_cache.get()
        rep = realized_gains(ledger, clean_fy, pan, bucket=bucket)
        full_rep = rep if rep.rows_filter == "all" else realized_gains(ledger, clean_fy, pan)
        g_pan_id = _pan_id_for(ledger, pan)
        lot_events = (
            {
                ev.id: ledger.settlement_remainders.get(ev.id, ev)
                for ev in ledger.events
                if ev.event_type in ACQUISITION_EVENTS
            }
            if rep.incomplete_rows
            else {}
        )
        return GainsResponse(
            fy=rep.fy,
            pan=rep.pan,
            rows=[
                RealizedGainRowDto(
                    sell_event_id=r.sell_event_id,
                    lot_id=r.lot_id,
                    account_label=r.account_label,
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    scheme_basis=r.scheme_basis,
                    scheme_basis_source=r.basis_source,
                    acq_date=r.acq_date.isoformat(),
                    sell_date=r.sell_date.isoformat(),
                    holding_days=r.holding_days,
                    holding_from=r.holding_from.isoformat(),
                    units=f"{r.units:.4f}",
                    actual_cost=_s(r.actual_cost) or "0.00",
                    fmv_2018_total=_s(r.fmv_2018_total),
                    grandfathered=r.grandfathered,
                    cost_of_acquisition=_s(r.cost_of_acquisition) or "0.00",
                    sale_consideration=_s(r.sale_consideration) or "0.00",
                    transfer_expenses=_s(r.transfer_expenses) or "0.00",
                    stt=_s(r.stt) or "0.00",
                    gain=_s(r.gain) or "0.00",
                    term=r.term,
                    section=r.section,
                    tax_rate_pct=_s(r.tax_rate_pct, 1),
                    rule_version=r.rule_version,
                    rule_ids=list(r.rule_ids),
                    section_label=r.section_label or r.section,
                    rules=[TaxRuleDto(**item) for item in rules_payload(r.rule_ids, rep.fy)],
                    cost_source=r.cost_source,
                    assumptions=list(r.assumptions),
                    rule_evidence=r.rule_evidence,
                    unsupported=r.unsupported,
                    upper_limit=r.upper_limit,
                    unsupported_note=r.unsupported_note,
                    loss_not_set_off=r.loss_not_set_off,
                    rule_note=r.rule_note,
                    fmv_2018_source=r.fmv_2018_source,
                    bonus_stripping_loss_ignored=_s(r.bonus_stripping_loss_ignored) or "0.00",
                    bonus_stripping_cost_adjustment=_s(r.bonus_stripping_cost_adjustment) or "0.00",
                    bonus_stripping_unallocated_loss=(
                        _s(r.bonus_stripping_unallocated_loss) or "0.00"
                    ),
                    bonus_stripping_note=r.bonus_stripping_note,
                    quality=_quality_dto(
                        realized_row_quality(ledger, r, pan_id=g_pan_id),
                        pan_id=g_pan_id,
                        instrument_id=r.instrument_id,
                    ),
                )
                for r in rep.rows
            ],
            incomplete_rows=[
                IncompleteGainRowDto(
                    sell_event_id=r.sell_event_id,
                    lot_id=r.lot_id,
                    event_id=r.lot_id if r.lot_id is not None and r.lot_id > 0 else None,
                    account_label=r.account_label,
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    scheme_basis=r.scheme_basis,
                    scheme_basis_source=r.basis_source,
                    acq_date=r.acq_date.isoformat() if r.acq_date else None,
                    sell_date=r.sell_date.isoformat(),
                    holding_days=r.holding_days,
                    units=f"{r.units:.4f}",
                    actual_cost=_s(r.actual_cost),
                    sale_consideration=_s(r.sale_consideration),
                    transfer_expenses=_s(r.transfer_expenses) or "0.00",
                    stt=_s(r.stt) or "0.00",
                    term=r.term,
                    section=r.section,
                    status=r.status,
                    quality_reasons=list(r.reasons),
                    quality_note=r.note,
                    rule_ids=list(r.rule_ids),
                    section_label=r.section_label,
                    rules=[TaxRuleDto(**item) for item in rules_payload(r.rule_ids, rep.fy)],
                    cost_source=r.cost_source,
                    assumptions=list(r.assumptions),
                    rule_evidence=r.rule_evidence,
                    unsupported=r.unsupported,
                    upper_limit=r.upper_limit,
                    unsupported_note=r.unsupported_note,
                    lot_event=(
                        _event_dto(ledger, lot_events[r.lot_id])
                        if r.lot_id is not None and r.lot_id in lot_events
                        else None
                    ),
                    quality=_quality_dto(
                        incomplete_row_quality(r, pan_id=g_pan_id),
                        pan_id=g_pan_id,
                        instrument_id=r.instrument_id,
                    ),
                )
                for r in rep.incomplete_rows
            ],
            speculative_rows=[
                SpeculativeGainRowDto(
                    buy_event_id=r.buy_event_id,
                    sell_event_id=r.sell_event_id,
                    account_label=r.account_label,
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    scheme_basis=r.scheme_basis,
                    scheme_basis_source=r.basis_source,
                    buy_date=r.buy_date.isoformat(),
                    sell_date=r.sell_date.isoformat(),
                    units=f"{r.units:.4f}",
                    buy_amount=_s(r.buy_amount) or "0.00",
                    buy_fees=_s(r.buy_fees) or "0.00",
                    buy_stt=_s(r.buy_stt) or "0.00",
                    sale_amount=_s(r.sale_amount) or "0.00",
                    sale_fees=_s(r.sale_fees) or "0.00",
                    sale_stt=_s(r.sale_stt) or "0.00",
                    gain=_s(r.gain) or "0.00",
                    rule_ids=list(r.rule_ids),
                    section_label=r.section_label,
                    rules=[TaxRuleDto(**item) for item in rules_payload(r.rule_ids, rep.fy)],
                    cost_source=r.cost_source,
                    assumptions=list(r.assumptions),
                    rule_evidence=r.rule_evidence,
                )
                for r in rep.speculative_rows
            ],
            speculative_gain=_s(rep.speculative_gain) or "0.00",
            speculative_rows_count=rep.speculative_rows_count,
            speculative_rule_status=SPECULATIVE_RULE_STATUS,
            speculative_rule_ref=SPECULATIVE_RULE_REF,
            speculative_note=SPECULATIVE_NOTE,
            loss_set_off_rule_status=LOSS_SET_OFF_RULE_STATUS,
            loss_set_off_rule_ref=LOSS_SET_OFF_RULE_REF,
            loss_set_off_note=loss_set_off_note(rep.fy),
            excluded_sales_count=rep.excluded_sales_count,
            totals_complete=rep.totals_complete,
            guessed_class_count=rep.guessed_class_count,
            stcg_111a_gain=_s(rep.stcg_111a_gain) or "0.00",
            stcg_slab_gain=_s(rep.stcg_slab_gain) or "0.00",
            ltcg_112a_gain=_s(rep.ltcg_112a_gain) or "0.00",
            ltcg_112_gain=_s(rep.ltcg_112_gain) or "0.00",
            exempt_gain=_s(rep.exempt_gain) or "0.00",
            ltcg_112a_exemption_limit=_s(rep.ltcg_112a_exemption_limit) or "125000.00",
            ltcg_112a_exemption_used=_s(rep.ltcg_112a_exemption_used) or "0.00",
            ltcg_112a_taxable=_s(rep.ltcg_112a_taxable) or "0.00",
            ltcg_112a_headroom=(_s(rep.ltcg_112a_headroom) or "0.00") if rep.totals_complete else None,
            estimate_note=rep.estimate_note,
            estimate_leaves_out=list(rep.estimate_leaves_out),
            rules_disclaimer=RULES_DISCLAIMER,
            estimated_stcg_111a_tax=_s(rep.estimated_stcg_111a_tax) or "0.00",
            estimated_ltcg_112a_tax=_s(rep.estimated_ltcg_112a_tax) or "0.00",
            estimated_ltcg_112_tax=_s(rep.estimated_ltcg_112_tax) or "0.00",
            rows_filter=rep.rows_filter,
            gains_quality=_quality_dto(
                gains_report_quality(ledger, full_rep, pan_id=g_pan_id, tax=False),
                pan_id=g_pan_id,
            ),
            tax_quality=_quality_dto(
                gains_report_quality(ledger, full_rep, pan_id=g_pan_id, tax=True),
                pan_id=g_pan_id,
            ),
        )

    @app.get("/api/gains/schedule-112a.csv", tags=["tax"])
    def get_schedule_112a_csv(
        request: Request,
        conn: DbDep,
        fy: str = Query(default_factory=current_fy_label),
        pan_id: str | None = Query(default=None),
    ) -> PlainTextResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id, required=True)
        clean_fy = _validate_fy_param(fy)
        ledger = ledger_cache.get()
        rep = realized_gains(ledger, clean_fy, pan)
        csv_text = export_schedule_112a_csv(rep)
        safe_pan = _pan_file_part(conn, pan)
        safe_fy = _safe_filename_part(clean_fy)
        return PlainTextResponse(
            content=csv_text,
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="schedule_112a_{safe_pan}_{safe_fy}.csv"',
                # Sales left out of the totals because a cost or purchase date is unknown.
                "X-Chavanni-Excluded-Sales": str(rep.excluded_sales_count),
            },
        )

    @app.get("/api/gains/harvest", response_model=TaxHarvestResponse, tags=["tax"])
    def get_tax_harvest(
        request: Request,
        conn: DbDep,
        fy: str = Query(default_factory=current_fy_label),
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> TaxHarvestResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id, required=True)
        clean_fy = _validate_fy_param(fy)
        ledger = ledger_cache.get()
        res = tax_harvesting(ledger, clean_fy, pan, bucket=bucket)
        h_pan_id = _pan_id_for(ledger, pan)
        h_gains = realized_gains(ledger, clean_fy, pan)
        staleness = _staleness_limits(conn, cfg)

        def _map_suggestion(c) -> HarvestSuggestionDto:
            return HarvestSuggestionDto(
                account_id=c.account_id,
                account_label=c.account_label,
                instrument_id=c.instrument_id,
                instrument_name=c.instrument_name,
                isin=c.isin,
                kind=c.kind,
                scheme_basis=c.scheme_basis,
                scheme_basis_source=c.scheme_basis_source,
                sale_date=c.sale_date.isoformat(),
                price=harvest_decimal_text(c.price, 2),
                price_date=c.price_date.isoformat(),
                sale_amount=f"{c.sale_amount:.2f}",
                units=harvest_decimal_text(c.units, 4),
                short_term_gain=f"{c.short_term_gain:.2f}",
                long_term_gain=f"{c.long_term_gain:.2f}",
                total_gain=f"{c.total_gain:.2f}",
                bonus_stripping_adjustment=f"{c.bonus_stripping_adjustment:.2f}",
                bonus_stripping_note=c.bonus_stripping_note,
                warnings=[
                    HarvestWarningDto(code=w.code, message=w.message) for w in c.warnings
                ],
                rule_notes=list(c.rule_notes),
                rule_ids=list(c.rule_ids),
                rules=[TaxRuleDto(**item) for item in rules_payload(c.rule_ids, res.fy)],
                rule_evidence=c.rule_evidence,
                assumptions=list(c.assumptions),
                section_labels=list(c.section_labels),
                quality=_quality_dto(
                    harvest_suggestion_quality(
                        ledger, c, pan_id=h_pan_id, staleness_days=staleness
                    ),
                    pan_id=h_pan_id,
                    instrument_id=c.instrument_id,
                ),
            )

        def _map_left_out(e) -> HarvestLeftOutDto:
            return HarvestLeftOutDto(
                account_id=e.account_id,
                account_label=e.account_label,
                instrument_id=e.instrument_id,
                instrument_name=e.instrument_name,
                isin=e.isin,
                kind=e.kind,
                units=harvest_decimal_text(e.units, 4),
                reasons=[
                    HarvestReasonDto(code=r.code, message=r.message) for r in e.reasons
                ],
                locked_units=harvest_decimal_text(e.locked_units, 4),
                unlocks_on=e.unlocks_on.isoformat() if e.unlocks_on else None,
                unlocks_last_on=(
                    e.unlocks_last_on.isoformat() if e.unlocks_last_on else None
                ),
            )

        return TaxHarvestResponse(
            fy=res.fy,
            pan=res.pan,
            ltcg_112a_realized=_s(res.ltcg_112a_realized) or "0.00",
            ltcg_112a_limit=_s(res.ltcg_112a_limit) or "125000.00",
            ltcg_112a_headroom=(_s(res.ltcg_112a_headroom) or "0.00") if res.totals_complete else None,
            estimate_note=res.estimate_note,
            estimate_leaves_out=list(res.estimate_leaves_out),
            rules_disclaimer=RULES_DISCLAIMER,
            stcg_realized=_s(res.stcg_realized) or "0.00",
            excluded_sales_count=res.excluded_sales_count,
            totals_complete=res.totals_complete,
            headroom_note=res.headroom_note,
            gain_suggestions=[_map_suggestion(c) for c in res.gain_suggestions],
            loss_suggestions=[_map_suggestion(c) for c in res.loss_suggestions],
            left_out=[_map_left_out(e) for e in res.left_out],
            loss_offset_note=res.loss_offset_note,
            option_note=res.option_note,
            separate_lists_note=res.separate_lists_note,
            year_note=res.year_note,
            rows_filter=res.rows_filter,
            quality=_quality_dto(
                gains_report_quality(
                    ledger, h_gains, pan_id=h_pan_id, tax=True, figure="harvesting"
                ),
                pan_id=h_pan_id,
            ),
        )

    @app.get("/api/analytics/look-through", response_model=LookThroughResponse, tags=["analytics"])
    def get_look_through(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
        as_of: str | None = Query(default=None),
    ) -> LookThroughResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        if as_of is not None:
            try:
                eff_date = date.fromisoformat(as_of.strip()[:10])
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail="Invalid as_of date; expected YYYY-MM-DD."
                ) from exc
            ledger = ledger_cache.get(eff_date)
        else:
            ledger = ledger_cache.get()
        rep = replay_lots(ledger)
        holdings_list = compute_holdings(ledger, rep, pan=pan or None, bucket=bucket)
        staleness = _staleness_limits(conn, cfg)
        lt = compute_look_through(
            ledger,
            pan=pan or None,
            bucket=bucket,
            holdings_list=holdings_list,
            staleness_days=staleness,
            replay=rep,
        )
        return LookThroughResponse(
            **lookthrough_payload(lt, pan_id=_pan_id_for(ledger, pan or None))
        )

    # --- Inbox / Ingestion ---
    @app.post("/api/imports/preview", response_model=ImportPreviewResponse, tags=["imports"])
    def api_import_preview(
        request: Request,
        conn: DbDep,
        file: Annotated[UploadFile, File()],
        password: Annotated[str | None, Form()] = None,
        source_kind: Annotated[str | None, Form()] = None,
        force_reparse: Annotated[bool, Form()] = False,
        pan_confirmations: Annotated[str | None, Form()] = None,
    ) -> ImportPreviewResponse:
        require_full_session(request, conn, cfg)
        parsed_confirmations: dict[str, str] = {}
        if pan_confirmations:
            try:
                raw_confs = json.loads(pan_confirmations)
            except json.JSONDecodeError as exc:
                raise HTTPException(
                    status_code=400, detail="pan_confirmations must be a JSON object."
                ) from exc
            if not isinstance(raw_confs, dict):
                raise HTTPException(
                    status_code=400, detail="pan_confirmations must be a JSON object."
                )
            parsed_confirmations = {str(k): str(v) for k, v in raw_confs.items()}
        raw = file.file.read(_MAX_IMPORT_BYTES + 1)
        if len(raw) > _MAX_IMPORT_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Uploaded statement exceeds 50 MB size limit.",
            )
        fname = file.filename or "upload.dat"
        try:
            prev = preview_import_with_auto_unlock(
                conn,
                cfg,
                raw,
                fname,
                password=password,
                source_kind=source_kind or None,
                force_reparse=force_reparse,
                pan_confirmations=parsed_confirmations,
            )
        except (IngestionError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=redact_pans(str(exc))) from exc

        public_by_internal, _internal_by_public = _public_depository_group_keys(prev.depository_groups)
        token = secrets.token_urlsafe(18)
        with _PREVIEW_LOCK:
            now = datetime.now(UTC)
            expired = [k for k, (_, _, ts) in _PREVIEW_CACHE.items() if now - ts > timedelta(minutes=30)]
            for k in expired:
                _PREVIEW_CACHE.pop(k, None)
            while len(_PREVIEW_CACHE) >= _MAX_PREVIEW_CACHE:
                oldest_tok = min(_PREVIEW_CACHE, key=lambda k: _PREVIEW_CACHE[k][2])
                _PREVIEW_CACHE.pop(oldest_tok, None)
            _PREVIEW_CACHE[token] = (prev, raw, now)

        return ImportPreviewResponse(
            preview_token=token,
            file_sha256=prev.file_sha256,
            filename=prev.filename,
            source_kind=prev.source_kind,
            parser_version=prev.parser_version,
            already_imported=prev.already_imported,
            existing_import_id=prev.existing_import_id,
            new_count=prev.new_count,
            duplicate_count=prev.duplicate_count,
            conflict_count=prev.conflict_count,
            settles_count=prev.settles_count,
            question_count=prev.question_count,
            snapshot_count=len(prev.snapshots),
            unconfirmed_accounts=[
                UnconfirmedAccountDto(
                    account_key=u.account_key,
                    institution=u.institution,
                    external_id=u.external_id,
                    kind=u.kind,
                    detected_pan=u.detected_pan,
                    existing_pan=u.existing_pan,
                    holding_pattern=u.holding_pattern,
                    needs_confirmation=u.needs_confirmation,
                    is_secondary_joint_copy=u.is_secondary_joint_copy,
                )
                for u in prev.unconfirmed_accounts
            ],
            diff_events=[
                DiffEventDto(
                    row_index=d.row_index,
                    conflicting_event_id=d.conflicting_event_id,
                    default_resolution=d.default_resolution,
                    status=d.status,
                    reason=d.reason,
                    account_key=d.account_key,
                    account_label=d.account_label,
                    instrument_key=d.instrument_key,
                    instrument_name=d.instrument_name,
                    isin=d.isin,
                    event_type=d.event_type,
                    trade_date=d.trade_date.isoformat(),
                    quantity=f"{d.quantity:.4f}",
                    price=_s(d.price) or "0.00",
                    amount=_s(d.amount) or "0.00",
                    fees=_s(d.fees) or "0.00",
                    settled_quantity=f"{d.settled_quantity:.4f}",
                    question_kind=d.question_kind,
                    group_key=(
                        public_by_internal.get(d.group_key, redact_pans(d.group_key))
                        if d.group_key
                        else None
                    ),
                    statement_units=(
                        plain_units(d.statement_units) if d.statement_units is not None else None
                    ),
                    statement_explained=(
                        plain_units(d.statement_explained) if d.statement_explained is not None else None
                    ),
                )
                for d in prev.diff_events
            ],
            depository_groups=[
                DepositoryGroupDto(
                    group_key=public_by_internal[g.group_key],
                    pan=mask_pan(g.pan) if g.pan else None,
                    instrument_key=g.instrument_key,
                    instrument_name=g.instrument_name,
                    isin=g.isin,
                    row_indices=list(g.row_indices),
                    add_units=f"{g.add_units:.4f}",
                    skip_units=f"{g.skip_units:.4f}",
                    question_kind=g.question_kind,
                    needs_answer=g.needs_answer,
                    reason=g.reason,
                    has_broker_trades=g.has_broker_trades,
                )
                for g in prev.depository_groups
            ],
            settled_depository=[
                SettledDepositoryRowDto(
                    event_id=r.event_id,
                    account_label=r.account_label,
                    event_type=r.event_type,
                    trade_date=r.trade_date.isoformat(),
                    quantity=f"{r.quantity:.4f}",
                    settled_quantity=f"{r.settled_quantity:.4f}",
                    remainder=f"{r.remainder:.4f}",
                    reason=r.reason,
                )
                for r in prev.settled_depository
            ],
            warnings=prev.warnings,
        )

    @app.post("/api/imports/commit", response_model=ImportCommitResponse, tags=["imports"])
    def api_import_commit(
        body: CommitImportRequest, request: Request, conn: DbDep
    ) -> ImportCommitResponse:
        require_full_session(request, conn, cfg)
        with _PREVIEW_LOCK:
            entry = _PREVIEW_CACHE.get(body.preview_token)
        if entry is None:
            raise HTTPException(status_code=400, detail="Import preview expired. Please upload the file again.")
        prev, raw, _ = entry
        _public_by_internal, internal_by_public = _public_depository_group_keys(
            prev.depository_groups
        )
        if not body.depository_answers.keys() <= internal_by_public.keys():
            raise HTTPException(
                status_code=400,
                detail="An answer does not match this preview. Please preview the file again.",
            )
        depository_answers = {
            internal_by_public[k]: v for k, v in body.depository_answers.items()
        }
        try:
            res = commit_import(
                conn,
                cfg,
                prev,
                raw,
                pan_confirmations=body.pan_confirmations,
                include_conflicts=body.include_conflicts,
                conflict_resolutions=body.conflict_resolutions,
                depository_answers=depository_answers,
                account_overrides=body.account_overrides,
            )
        except IngestionError as exc:
            raise HTTPException(status_code=400, detail=redact_pans(str(exc))) from exc
        # The raw statement was saved under the server's umask; make it private to this user.
        harden_permissions(cfg.imports_dir)
        # Fetch prices/history for any holding that now matters without a stored price; never blocks
        # or fails the commit when the network is slow or down.
        _schedule_price_refresh_if_needed(conn)
        with _PREVIEW_LOCK:
            _PREVIEW_CACHE.pop(body.preview_token, None)
        return ImportCommitResponse(
            import_file_id=res.import_file_id,
            file_sha256=res.file_sha256,
            already_imported=res.already_imported,
            inserted_events=res.inserted_events,
            skipped_duplicates=res.skipped_duplicates,
            inserted_snapshots=res.inserted_snapshots,
            settled_events=res.settled_events,
            settled_stored_rows=res.settled_stored_rows,
            warnings=res.warnings,
        )

    @app.get("/api/imports", response_model=list[ImportFileDto], tags=["imports"])
    def list_imports(request: Request, conn: DbDep) -> list[ImportFileDto]:
        require_full_session(request, conn, cfg)
        rows = conn.execute(
            """
            SELECT f.id, f.filename, f.source_kind, f.parser_version, f.imported_at, f.status,
                   (SELECT count(*) FROM ledger_events le WHERE le.import_file_id = f.id AND le.event_type != 'REVERSAL'
                    AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)) AS cnt
            FROM import_files f
            ORDER BY f.id DESC
            """
        ).fetchall()
        return [
            ImportFileDto(
                id=r["id"],
                filename=r["filename"],
                source_kind=r["source_kind"],
                parser_version=r["parser_version"],
                imported_at=r["imported_at"],
                status=r["status"],
                event_count=int(r["cnt"]),
            )
            for r in rows
        ]

    @app.post(
        "/api/imports/{import_file_id}/reverse", response_model=ReverseImportDto, tags=["imports"]
    )
    def api_reverse_import(
        import_file_id: int, request: Request, conn: DbDep
    ) -> ReverseImportDto:
        require_full_session(request, conn, cfg)
        try:
            res = reverse_import(conn, import_file_id)
        except IngestionError as exc:
            raise HTTPException(status_code=400, detail=redact_pans(str(exc))) from exc
        _schedule_price_refresh_if_needed(conn)
        return ReverseImportDto(
            import_file_id=import_file_id,
            reversed_events=res.reversed_events,
            restored_events=res.restored_events,
            decisions=[
                UndoDecisionDto(
                    import_file_id=d.import_file_id,
                    filename=d.filename,
                    instrument=d.instrument,
                    kind=d.kind,
                    what_was_done=d.what_was_done,
                    if_wrong=d.if_wrong,
                )
                for d in res.decisions
            ],
        )

    @app.post("/api/manual-events", tags=["portfolio"])
    def add_manual_event(body: ManualEventRequest, request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        now = datetime.now(UTC).isoformat()
        pan = body.pan.strip().upper()
        if not _PAN_RE.match(pan):
            raise HTTPException(status_code=400, detail="PAN must match format ABCDE1234F.")
        kind = body.kind.strip().lower()
        if kind not in _ALLOWED_MANUAL_KINDS:
            raise HTTPException(status_code=400, detail=f"Unsupported instrument kind '{body.kind}'.")
        ev_type = body.event_type.strip().upper()
        if ev_type not in _ALLOWED_MANUAL_EVENTS:
            raise HTTPException(status_code=400, detail=f"Unsupported event_type '{body.event_type}'.")
        inst_name = body.name.strip()
        if not inst_name:
            raise HTTPException(status_code=400, detail="Instrument name is required.")
        try:
            trade_d = parse_event_date(body.trade_date)
            qty_d = parse_event_decimal("quantity", body.quantity)
            px_d = parse_event_decimal("price", body.price)
            amt_d = parse_event_decimal("amount", body.amount)
            fees_d = parse_event_decimal("fees", body.fees.strip() or "0")
            validate_event_values(ev_type, qty_d, px_d, amt_d)
            epf_detail = validate_epf_amounts(
                event_type=ev_type,
                instrument_kind=kind,
                total=amt_d,
                employee_amount=body.employee_amount,
                employer_amount=body.employer_amount,
            )
            epf_detail.update(
                validate_epf_opening_balance(
                    event_type=ev_type,
                    instrument_kind=kind,
                    total=amt_d,
                    trade_date=trade_d,
                    taxable_corpus=body.taxable_corpus,
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        ext_id = body.account_external_id or f"MANUAL-{pan[-4:]}"
        acc_kind = "fixed_income" if kind in ("epf", "ppf", "custom") else "demat"

        try:
            with write_tx(conn):
                if conn.execute("SELECT 1 FROM pans WHERE pan = ?", (pan,)).fetchone() is None:
                    is_first = conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 0
                    conn.execute(
                        "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
                        (pan, f"Member {pan[-4:]}", 1 if is_first else 0, now),
                    )
                acc = conn.execute(
                    "SELECT id FROM accounts WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'",
                    (acc_kind, body.account_institution, ext_id),
                ).fetchone()
                if acc is None:
                    acc_id = int(
                        conn.execute(
                            """
                            INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, owner_confirmed_at, status, created_at)
                            VALUES (?, ?, ?, ?, 'single', ?, 'active', ?)
                            """,
                            (acc_kind, body.account_institution, ext_id, pan, now, now),
                        ).lastrowid
                    )
                else:
                    acc_id = int(acc["id"])

                inst = None
                if body.isin:
                    inst = conn.execute("SELECT id FROM instruments WHERE isin = ?", (body.isin.upper(),)).fetchone()
                if inst is None and body.ticker:
                    inst = conn.execute(
                        "SELECT id FROM instruments WHERE ticker = ? AND kind = ?",
                        (body.ticker.upper(), kind),
                    ).fetchone()
                if inst is None and not body.isin and not body.ticker:
                    # Manual EPF/PPF/custom entries have no ISIN or ticker; reuse the same
                    # unnamed-identifier instrument by kind and name so later contributions and
                    # interest land on the same fund.
                    inst = conn.execute(
                        "SELECT id FROM instruments WHERE kind = ? AND lower(name) = lower(?) "
                        "AND isin IS NULL AND ticker IS NULL",
                        (kind, inst_name),
                    ).fetchone()
                if inst is None:
                    inst_id = int(
                        conn.execute(
                            """
                            INSERT INTO instruments (kind, isin, ticker, exchange, name, currency)
                            VALUES (?, ?, ?, ?, ?, 'INR')
                            """,
                            (
                                kind,
                                body.isin.upper() if body.isin else None,
                                body.ticker.upper() if body.ticker else None,
                                "NSE" if kind in ("equity", "etf", "sgb") else None,
                                inst_name,
                            ),
                        ).lastrowid
                    )
                else:
                    inst_id = int(inst["id"])

                before_unmatched: dict[tuple[int, int, date], Decimal] | None = (
                    None if body.confirm_shortfall else unmatched_units_by_key(conn, [inst_id])
                )
                ev_id = insert_manual_event(
                    conn,
                    account_id=acc_id,
                    instrument_id=inst_id,
                    event_type=ev_type,
                    trade_date=trade_d,
                    quantity=qty_d,
                    price=px_d,
                    amount=amt_d,
                    fees=fees_d,
                    now=now,
                    detail=epf_detail,
                )
                if before_unmatched is not None:
                    check_new_shortfalls(conn, [inst_id], before_unmatched)
        except ShortfallRequiredError as exc:
            raise HTTPException(status_code=409, detail=exc.detail()) from exc
        _schedule_price_refresh_if_needed(conn)
        return {"event_id": ev_id, "instrument_id": inst_id, "account_id": acc_id}

    def _draft_from(body: CorporateActionRequest) -> corp_actions.ActionDraft:
        try:
            return corp_actions.parse_draft(
                instrument_id=body.instrument_id,
                action_kind=body.action_kind,
                ex_date=body.ex_date,
                record_date=body.record_date,
                allotment_date=body.allotment_date,
                ratio_num=body.ratio_num,
                ratio_den=body.ratio_den,
                retained_cost_pct=body.retained_cost_pct,
            )
        except corp_actions.CorporateActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/corporate-actions", response_model=list[CorporateActionDto], tags=["portfolio"])
    def list_corporate_actions(
        request: Request,
        conn: DbDep,
        instrument_id: SqliteId,
        include_history: bool = Query(default=False),
        pan_id: str | None = Query(default=None),
    ) -> list[CorporateActionDto]:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        ledger = ledger_cache.get()
        if instrument_id not in ledger.instruments:
            raise HTTPException(status_code=404, detail="Instrument not found.")
        return _corporate_action_dtos(
            conn,
            ledger,
            instrument_id,
            pan or None,
            include_history=include_history,
            effects=corp_actions.effects_for_instrument(ledger, instrument_id),
        )

    @app.post("/api/corporate-actions", response_model=CorporateActionSavedResponse, tags=["portfolio"])
    def add_corporate_action(
        body: CorporateActionRequest, request: Request, conn: DbDep
    ) -> CorporateActionSavedResponse:
        require_full_session(request, conn, cfg)
        draft = _draft_from(body)
        try:
            new_id = corp_actions.create_action(conn, draft)
        except corp_actions.CorporateActionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except corp_actions.CorporateActionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except corp_actions.CorporateActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return CorporateActionSavedResponse(id=new_id, status="saved")

    @app.put(
        "/api/corporate-actions/{action_id}",
        response_model=CorporateActionSavedResponse,
        tags=["portfolio"],
    )
    def update_corporate_action(
        action_id: SqliteId, body: CorporateActionUpdateRequest, request: Request, conn: DbDep
    ) -> CorporateActionSavedResponse:
        require_full_session(request, conn, cfg)
        row = conn.execute("SELECT * FROM corporate_actions WHERE id = ?", (action_id,)).fetchone()
        if row is None or row["retired_at"] is not None:
            raise HTTPException(status_code=404, detail=f"Corporate action #{action_id} not found.")
        draft = _draft_from(
            CorporateActionRequest(
                instrument_id=row["instrument_id"],
                action_kind=row["action_kind"],
                **body.model_dump(),
            )
        )
        try:
            new_id = corp_actions.edit_action(conn, action_id, draft)
        except corp_actions.CorporateActionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except corp_actions.CorporateActionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except corp_actions.CorporateActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return CorporateActionSavedResponse(id=new_id, status="saved")

    @app.delete(
        "/api/corporate-actions/{action_id}",
        response_model=CorporateActionSavedResponse,
        tags=["portfolio"],
    )
    def remove_corporate_action(
        action_id: SqliteId, request: Request, conn: DbDep
    ) -> CorporateActionSavedResponse:
        require_full_session(request, conn, cfg)
        try:
            corp_actions.delete_action(conn, action_id)
        except corp_actions.CorporateActionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except corp_actions.CorporateActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return CorporateActionSavedResponse(id=action_id, status="deleted")

    @app.post(
        "/api/corporate-actions/preview",
        response_model=CorporateActionPreviewResponse,
        tags=["portfolio"],
    )
    def preview_corporate_action(
        body: CorporateActionPreviewRequest,
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
    ) -> CorporateActionPreviewResponse:
        """Units and average cost per account before and after, by the same replay that saving uses."""
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        draft = _draft_from(body)
        try:
            corp_actions.require_events(conn, draft.instrument_id)
            if body.replaces_id is not None:
                old = conn.execute(
                    "SELECT instrument_id, action_kind FROM corporate_actions "
                    "WHERE id = ? AND retired_at IS NULL",
                    (body.replaces_id,),
                ).fetchone()
                if old is None:
                    raise corp_actions.CorporateActionNotFound(f"Corporate action #{body.replaces_id} not found.")
                if (old["instrument_id"], old["action_kind"]) != (draft.instrument_id, draft.action_kind):
                    raise corp_actions.CorporateActionError("An action's kind and instrument cannot be changed.")
            corp_actions.check_no_clash(conn, draft, ignoring_id=body.replaces_id)
            result = corp_actions.preview_action(
                ledger_cache.get(),
                instrument_id=draft.instrument_id,
                draft=draft,
                replacing_id=body.replaces_id,
                pan=pan or None,
            )
        except corp_actions.CorporateActionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except corp_actions.CorporateActionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except corp_actions.CorporateActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _preview_dto(result)

    @app.get(
        "/api/corporate-actions/{action_id}/delete-preview",
        response_model=CorporateActionPreviewResponse,
        tags=["portfolio"],
    )
    def preview_corporate_action_delete(
        action_id: SqliteId,
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
    ) -> CorporateActionPreviewResponse:
        """What the holdings look like before and after deleting the action. Writes nothing."""
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        row = conn.execute(
            "SELECT instrument_id FROM corporate_actions WHERE id = ? AND retired_at IS NULL",
            (action_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"Corporate action #{action_id} not found.")
        try:
            result = corp_actions.preview_action(
                ledger_cache.get(),
                instrument_id=int(row["instrument_id"]),
                draft=None,
                replacing_id=action_id,
                pan=pan or None,
            )
        except corp_actions.CorporateActionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except corp_actions.CorporateActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _preview_dto(result)

    @app.get("/api/jobs", response_model=list[JobRunDto], tags=["jobs"])
    def list_jobs(request: Request, conn: DbDep) -> list[JobRunDto]:
        require_full_session(request, conn, cfg)
        rows = conn.execute("SELECT * FROM job_runs ORDER BY id DESC LIMIT 40").fetchall()
        return [
            JobRunDto(
                id=r["id"],
                job_name=r["job_name"],
                status=r["status"],
                started_at=r["started_at"],
                finished_at=r["finished_at"],
                summary=r["summary"] or "{}",
                error=r["error"],
            )
            for r in rows
        ]

    @app.post("/api/jobs/{job_name}/run", tags=["jobs"])
    def trigger_job(job_name: str, request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        if job_name not in JOBS:
            raise HTTPException(status_code=404, detail=f"Unknown job '{job_name}'.")
        try:
            res = run_job(cfg, job_name)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"job_name": res.job_name, "status": res.status, "summary": res.summary}

    @app.post("/api/notes/{note_key:path}/dismiss", tags=["portfolio"])
    def dismiss_note(note_key: str, body: NoteActionRequest, request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        _validate_note_key(conn, note_key)
        if body.action not in ("dismiss", "snooze"):
            raise HTTPException(status_code=400, detail="action must be 'dismiss' or 'snooze'.")
        if body.action == "snooze" and (body.snooze_days < 1 or body.snooze_days > 3650):
            raise HTTPException(status_code=400, detail="snooze_days must be between 1 and 3650.")
        now = datetime.now(UTC).isoformat()
        until = (
            (today_ist() + timedelta(days=body.snooze_days)).isoformat()
            if body.action == "snooze"
            else None
        )
        with write_tx(conn):
            conn.execute(
                """
                INSERT INTO dismissed_notes (note_key, action, until_date, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(note_key) DO UPDATE SET
                    action = excluded.action,
                    until_date = excluded.until_date,
                    updated_at = excluded.updated_at
                """,
                (note_key, body.action, until, now),
            )
        return {"note_key": note_key, "action": body.action, "until_date": until}

    @app.get("/api/income", response_model=IncomeResponse, tags=["tax"])
    def get_income(
        request: Request,
        conn: DbDep,
        fy: str = Query(default_factory=current_fy_label),
        pan_id: str | None = Query(default=None),
        bucket: str = Query(default="all"),
    ) -> IncomeResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        clean_fy = _validate_fy_param(fy)
        ledger = ledger_cache.get()
        rep = compute_income(ledger, clean_fy, pan=pan or None, bucket=bucket)
        return IncomeResponse(
            fy=rep.fy,
            pan=rep.pan,
            total_income=_s(rep.total_income) or "0.00",
            taxable_dividend=_s(rep.taxable_dividend) or "0.00",
            exempt_dividend=_s(rep.exempt_dividend) or "0.00",
            taxable_interest=_s(rep.taxable_interest),
            exempt_interest=_s(rep.exempt_interest),
            not_verified=rep.not_verified,
            dividend_115bbda_taxable=_s(rep.dividend_115bbda_taxable) or "0.00",
            rule_notes=[
                IncomeRuleNoteDto(
                    section=n.section,
                    status=n.status,
                    note=n.note,
                    rule_ids=list(n.rule_ids),
                    rules=[TaxRuleDto(**item) for item in rules_payload(n.rule_ids, rep.fy)],
                )
                for n in rep.rule_notes
            ],
            monthly_series=[
                MonthlyIncomePointDto(
                    month_key=m.month_key,
                    label=m.label,
                    taxable_dividend=_s(m.taxable_dividend) or "0.00",
                    exempt_dividend=_s(m.exempt_dividend) or "0.00",
                    taxable_interest=_s(m.taxable_interest),
                    exempt_interest=_s(m.exempt_interest),
                    total=_s(m.total) or "0.00",
                    unknown_interest=_s(m.unknown_interest) or "0.00",
                )
                for m in rep.monthly_series
            ],
            by_instrument=[
                InstrumentIncomeDto(
                    instrument_id=r.instrument_id,
                    instrument_name=r.instrument_name,
                    isin=r.isin,
                    kind=r.kind,
                    events_count=r.events_count,
                    total_amount=_s(r.total_amount) or "0.00",
                    taxable_amount=_s(r.taxable_amount),
                    exempt_amount=_s(r.exempt_amount),
                    quality=_quality_dto(r.quality, pan_id=_pan_id_for(ledger, pan) if pan else None),
                    unknown_interest=_s(r.unknown_interest) or "0.00",
                )
                for r in rep.by_instrument
            ],
            events=[
                IncomeEventDto(
                    event_id=e.event_id,
                    trade_date=e.trade_date.isoformat(),
                    event_type=e.event_type,
                    instrument_id=e.instrument_id,
                    instrument_name=e.instrument_name,
                    isin=e.isin,
                    kind=e.kind,
                    account_label=e.account_label,
                    owner_pan=e.owner_pan,
                    amount=_s(e.amount) or "0.00",
                    taxable_amount=_s(e.taxable_amount),
                    exempt_amount=_s(e.exempt_amount),
                    tax_bucket=e.tax_bucket,
                    rule_section=e.rule_section,
                    rule_status=e.rule_status,
                    rule_ids=list(e.rule_ids),
                    rule_evidence=e.rule_evidence,
                    rules=[TaxRuleDto(**item) for item in rules_payload(e.rule_ids, rep.fy)],
                    assumptions=list(e.assumptions),
                    quality=_quality_dto(e.quality, pan_id=_pan_id_for(ledger, pan) if pan else None),
                )
                for e in rep.events
            ],
            quality=_quality_dto(rep.quality, pan_id=_pan_id_for(ledger, pan) if pan else None),
            unknown_interest=_s(rep.unknown_interest) or "0.00",
            rules_disclaimer=RULES_DISCLAIMER,
        )

    @app.get("/api/income.csv", tags=["tax"])
    def get_income_csv(
        request: Request,
        conn: DbDep,
        fy: str = Query(default_factory=current_fy_label),
        pan_id: str | None = Query(default=None),
    ) -> PlainTextResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        clean_fy = _validate_fy_param(fy)
        ledger = ledger_cache.get()
        rep = compute_income(ledger, clean_fy, pan=pan or None)
        safe_pan = _pan_file_part(conn, pan or None)
        safe_fy = _safe_filename_part(clean_fy)
        return PlainTextResponse(
            content=export_income_csv(rep),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="income_{safe_pan}_{safe_fy}.csv"'
            },
        )

    @app.get("/api/instruments/search", response_model=list[InstrumentSearchDto], tags=["portfolio"])
    def search_instruments(
        request: Request,
        conn: DbDep,
        q: str = Query(default="", max_length=100),
    ) -> list[InstrumentSearchDto]:
        require_full_session(request, conn, cfg)

        def _search_price(r: sqlite3.Row) -> str | None:
            if r["latest_price"] is None:
                return None
            price = Decimal(r["latest_price"])
            if r["kind"] == "sgb":
                # The same clean price the holding shows, without the accrued coupon (#22).
                cleaned, _estimated = clean_sgb_exchange_prices(
                    r["isin"],
                    json.loads(r["metadata"] or "{}"),
                    [(date.fromisoformat(r["price_as_of"]), r["price_source"], price, None)],
                )
                price = cleaned[0][0]
            return str(price)

        like = f"%{q.strip()}%"
        rows = conn.execute(
            """
            SELECT i.id, i.kind, i.isin, i.amfi_code, i.ticker, i.exchange, i.name, i.plan_type,
                   i.category, i.sub_category, i.metadata,
                   p.price AS latest_price, p.as_of AS price_as_of, p.source AS price_source
            FROM instruments i
            LEFT JOIN prices p ON p.rowid = (
                SELECT q.rowid FROM prices q
                WHERE q.instrument_id = i.id
                ORDER BY q.as_of DESC LIMIT 1
            )
            WHERE i.kind != 'benchmark'
              AND (? = '%%' OR i.name LIKE ? OR i.isin LIKE ? OR i.ticker LIKE ? OR i.amfi_code LIKE ?)
            ORDER BY (CASE WHEN latest_price IS NOT NULL THEN 0 ELSE 1 END), i.name ASC
            LIMIT 25
            """,
            (like, like, like, like, like),
        ).fetchall()
        return [
            InstrumentSearchDto(
                id=int(r["id"]),
                kind=(
                    "etf"
                    if is_etf_instrument(
                        kind=r["kind"],
                        name=r["name"],
                        ticker=r["ticker"],
                        category=r["category"],
                        sub_category=r["sub_category"],
                        isin=r["isin"],
                    )
                    else r["kind"]
                ),
                isin=r["isin"],
                amfi_code=r["amfi_code"],
                ticker=r["ticker"],
                exchange=r["exchange"],
                name=r["name"],
                plan_type=r["plan_type"],
                latest_price=_search_price(r),
            )
            for r in rows
        ]

    # --- Settings, MCP Tokens, Passkeys & Secrets ---
    @app.get("/api/settings/summary", response_model=SettingsSummaryResponse, tags=["settings"])
    def get_settings_summary(request: Request, conn: DbDep) -> SettingsSummaryResponse:
        require_full_session(request, conn, cfg)
        prefs = get_app_settings(conn)
        jmode = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
        dismissed_cnt = int(conn.execute("SELECT count(*) FROM dismissed_notes").fetchone()[0])
        db_size = cfg.db_path.stat().st_size if cfg.db_path.exists() else 0

        backups = [BackupFileDto(**b) for b in list_backup_files(cfg)]
        raw_files: list[Path] = []
        if cfg.imports_dir.is_dir():
            try:
                raw_files = [p for p in cfg.imports_dir.iterdir() if p.is_file() and not p.is_symlink()]
            except OSError:
                raw_files = []
        raw_size = 0
        for raw_file in raw_files:
            try:
                raw_size += raw_file.stat().st_size
            except OSError:
                pass
        second = second_backup_status(conn, cfg)

        scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
        host = request.headers.get("host") or f"{cfg.hostname}:8765"
        mcp_url = f"{scheme}://{host}/mcp"
        repo_root = Path(__file__).resolve().parents[3]
        stdio_cmd = f"uv run --directory {repo_root} chavanni mcp"

        return SettingsSummaryResponse(
            db_path=str(cfg.db_path),
            schema_version=SCHEMA_VERSION,
            db_size_bytes=db_size,
            journal_mode=jmode,
            mcp_http_enabled=(prefs.get("mcp_http_enabled", "true") == "true"),
            mcp_http_url=mcp_url,
            mcp_stdio_command=stdio_cmd,
            preferences=prefs,
            dismissed_notes_count=dismissed_cnt,
            backups=backups,
            scheduled_jobs=[ScheduledJobDto(**j) for j in get_job_schedules(conn)],
            ignored_instruments=[IgnoredInstrumentDto(**it) for it in list_ignored_instruments(conn)],
            imports_path=str(cfg.imports_dir),
            raw_statements_count=len(raw_files),
            raw_statements_size_bytes=raw_size,
            second_backup=SecondBackupFolderDto(**second),
        )

    @app.delete("/api/settings/ignored-instruments/{instrument_id}", tags=["settings"])
    def restore_ignored_instrument(instrument_id: int, request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        removed = remove_ignored_instrument(conn, instrument_id)
        if not removed:
            raise HTTPException(status_code=404, detail="Ignored instrument not found.")
        return {"restored": True, "instrument_id": instrument_id}

    @app.put("/api/settings/schedules/{job_name}", response_model=ScheduledJobDto, tags=["settings"])
    def put_job_schedule(
        job_name: str,
        body: ScheduleUpdateRequest,
        request: Request,
        conn: DbDep,
    ) -> ScheduledJobDto:
        require_full_session(request, conn, cfg)
        try:
            updated = update_job_schedule(conn, job_name, enabled=body.enabled, cron=body.cron)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ScheduledJobDto(**updated)

    @app.patch("/api/settings/preferences", response_model=PreferencesUpdateResponse, tags=["settings"])
    def update_preferences(
        body: PreferencesUpdateRequest, request: Request, conn: DbDep
    ) -> PreferencesUpdateResponse:
        require_full_session(request, conn, cfg)
        prefs = dict(body.preferences)
        warning: str | None = None
        if "backup_second_dir" in prefs:
            try:
                normalized, warning = configure_second_backup_folder(
                    cfg, prefs["backup_second_dir"], confirm=body.confirm_backup_second_dir
                )
            except SecondBackupConfirmRequired as exc:
                raise HTTPException(
                    status_code=409,
                    detail={"message": str(exc), "requires_confirmation": True},
                ) from exc
            except SecondBackupError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            prefs["backup_second_dir"] = normalized
        try:
            updated = set_app_settings(conn, prefs, config=cfg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        second = second_backup_status(conn, cfg)
        return PreferencesUpdateResponse(
            preferences=updated,
            warning=warning,
            second_backup=SecondBackupFolderDto(**second),
        )

    @app.post("/api/settings/pans", response_model=PanDto, tags=["settings"])
    def upsert_pan(body: PanUpsertRequest, request: Request, conn: DbDep) -> PanDto:
        require_full_session(request, conn, cfg)
        pan = body.pan.strip().upper()
        if not _PAN_RE.match(pan):
            raise HTTPException(status_code=400, detail="PAN must match format ABCDE1234F.")
        now = datetime.now(UTC).isoformat()
        # A blank label must not fall back to the PAN: labels are shown unmasked in pickers.
        label = body.label.strip() or f"Member {pan[-4:]}"
        with write_tx(conn):
            if body.is_primary:
                conn.execute("UPDATE pans SET is_primary = 0")
            conn.execute(
                """
                INSERT INTO pans (pan, label, is_primary, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(pan) DO UPDATE SET
                    label = excluded.label,
                    is_primary = excluded.is_primary
                """,
                (pan, label, 1 if body.is_primary else 0, now),
            )
            row = conn.execute("SELECT pan_id FROM pans WHERE pan = ?", (pan,)).fetchone()
        return PanDto(
            pan=pan, pan_id=row["pan_id"], label=redact_pans(label), is_primary=body.is_primary
        )

    @app.patch("/api/settings/pans/{pan_id}", response_model=PanDto, tags=["settings"])
    def rename_pan(
        pan_id: str, body: PanRenameRequest, request: Request, conn: DbDep
    ) -> PanDto:
        """Rename a PAN using its opaque `pan_id`."""
        require_full_session(request, conn, cfg)
        clean_pan = pan_for_id(conn, pan_id)
        if clean_pan is None:
            raise HTTPException(status_code=404, detail="PAN not found.")
        row = conn.execute("SELECT * FROM pans WHERE pan = ?", (clean_pan,)).fetchone()
        is_prim = bool(body.is_primary) if body.is_primary is not None else bool(row["is_primary"])
        label = body.label.strip() or f"Member {clean_pan[-4:]}"
        with write_tx(conn):
            if body.is_primary:
                conn.execute("UPDATE pans SET is_primary = 0")
            conn.execute(
                "UPDATE pans SET label = ?, is_primary = ? WHERE pan = ?",
                (label, 1 if is_prim else 0, clean_pan),
            )
        return PanDto(pan=clean_pan, pan_id=row["pan_id"], label=redact_pans(label), is_primary=is_prim)

    @app.post("/api/settings/accounts/{account_id}/reassign-pan", tags=["settings"])
    def reassign_account_pan(
        account_id: int, body: ReassignPanRequest, request: Request, conn: DbDep
    ) -> dict:
        require_full_session(request, conn, cfg)
        new_pan = body.owner_pan.strip().upper()
        if not _PAN_RE.match(new_pan):
            raise HTTPException(status_code=400, detail="PAN must match format ABCDE1234F.")
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Account not found.")
        now = datetime.now(UTC).isoformat()
        with write_tx(conn):
            if conn.execute("SELECT 1 FROM pans WHERE pan = ?", (new_pan,)).fetchone() is None:
                conn.execute(
                    "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, 0, ?)",
                    (new_pan, f"Member {new_pan[-4:]}", now),
                )
            conn.execute(
                "UPDATE accounts SET owner_pan = ?, owner_confirmed_at = ? WHERE id = ?",
                (new_pan, now, account_id),
            )
        return {"account_id": account_id, "owner_pan": new_pan}

    def _token_pans(conn: sqlite3.Connection, pan_id_list: list[str] | None) -> list[McpTokenPanDto] | None:
        if pan_id_list is None:
            return None
        labels = {str(r["pan_id"]): str(r["label"]) for r in conn.execute("SELECT pan_id, label FROM pans")}
        return [
            McpTokenPanDto(pan_id=pid, label=redact_pans(labels.get(pid, "Removed PAN")))
            for pid in pan_id_list
        ]

    @app.get("/api/settings/mcp-tokens", response_model=list[McpTokenDto], tags=["settings"])
    def get_mcp_tokens(request: Request, conn: DbDep) -> list[McpTokenDto]:
        require_full_session(request, conn, cfg)
        now = datetime.now(UTC).isoformat()
        out = []
        for r in list_mcp_tokens(conn):
            allowed = r.pop("allowed_pan_ids")
            out.append(
                McpTokenDto(
                    **r,
                    expired=r["expires_at"] is not None and r["expires_at"] <= now,
                    allowed_pans=_token_pans(conn, allowed),
                )
            )
        return out

    @app.post("/api/settings/mcp-tokens", response_model=McpTokenCreatedResponse, tags=["settings"])
    def post_mcp_token(
        body: McpTokenCreateRequest, request: Request, conn: DbDep
    ) -> McpTokenCreatedResponse:
        require_full_session(request, conn, cfg)
        expires_at = (
            datetime.now(UTC) + timedelta(days=body.expires_in_days)
            if body.expires_in_days is not None
            else None
        )
        try:
            tid, prefix, raw = create_mcp_token(
                conn, body.label, expires_at=expires_at, allowed_pan_ids=body.pan_ids
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return McpTokenCreatedResponse(
            id=tid,
            label=body.label.strip() or "Remote AI Agent",
            token_prefix=prefix,
            token=raw,
            expires_at=expires_at.isoformat() if expires_at is not None else None,
            allowed_pans=_token_pans(conn, body.pan_ids),
        )

    @app.delete("/api/settings/mcp-tokens/{token_id}", tags=["settings"])
    def delete_mcp_token(token_id: int, request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        revoked = revoke_mcp_token(conn, token_id)
        if not revoked:
            raise HTTPException(status_code=404, detail="Active token not found.")
        return {"revoked": True, "id": token_id}

    @app.get("/api/settings/sessions", response_model=list[SessionDto], tags=["settings"])
    def get_sessions(request: Request, conn: DbDep) -> list[SessionDto]:
        sess = require_full_session(request, conn, cfg)
        return [SessionDto(**r) for r in list_sessions(conn, sess.row_id)]

    @app.post(
        "/api/settings/sessions/sign-out-others",
        response_model=SignOutOthersResponse,
        tags=["settings"],
    )
    def sign_out_other_sessions(request: Request, conn: DbDep) -> SignOutOthersResponse:
        sess = require_full_session(request, conn, cfg)
        return SignOutOthersResponse(signed_out=revoke_other_sessions(conn, sess.row_id))

    @app.delete("/api/settings/sessions/{session_id}", tags=["settings"])
    def sign_out_session(session_id: int, request: Request, conn: DbDep) -> dict:
        sess = require_full_session(request, conn, cfg)
        if session_id == sess.row_id:
            raise HTTPException(
                status_code=400,
                detail="This is the session you are using. Use Sign out to end it.",
            )
        if not revoke_session(conn, session_id):
            raise HTTPException(status_code=404, detail="Session not found.")
        return {"signed_out": True, "id": session_id}

    @app.get("/api/settings/recovery-key", response_model=RecoveryKeyStatusDto, tags=["settings"])
    def get_recovery_key_status(request: Request, conn: DbDep) -> RecoveryKeyStatusDto:
        require_full_session(request, conn, cfg)
        return RecoveryKeyStatusDto(**recovery_key_status(conn))

    @app.post("/api/settings/recovery-key", response_model=RecoveryKeyCreatedResponse, tags=["settings"])
    def post_recovery_key(request: Request, conn: DbDep) -> RecoveryKeyCreatedResponse:
        """Make a new recovery key; any unused earlier one stops working. Shown once."""
        require_full_session(request, conn, cfg)
        key, created = regenerate_recovery_key(conn)
        return RecoveryKeyCreatedResponse(recovery_key=key, created_at=created)

    @app.get("/api/settings/passkeys", response_model=list[PasskeyDto], tags=["settings"])
    def get_passkeys(request: Request, conn: DbDep) -> list[PasskeyDto]:
        require_full_session(request, conn, cfg)
        rows = conn.execute(
            "SELECT id, label, created_at, last_used_at FROM webauthn_credentials ORDER BY id DESC"
        ).fetchall()
        return [
            PasskeyDto(
                id=int(r["id"]),
                label=r["label"],
                created_at=r["created_at"],
                last_used_at=r["last_used_at"],
            )
            for r in rows
        ]

    @app.delete("/api/settings/passkeys/{cred_id}", tags=["settings"])
    def delete_passkey(cred_id: int, request: Request, conn: DbDep) -> dict:
        sess = require_full_session(request, conn, cfg)
        cnt = int(conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0])
        if cnt <= 1:
            raise HTTPException(
                status_code=400,
                detail="Cannot delete your only passkey. Register a replacement passkey first.",
            )
        with write_tx(conn):
            cur = conn.execute("DELETE FROM webauthn_credentials WHERE id = ?", (cred_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Passkey not found.")
            # Sessions do not record which passkey made them, and the passkey may have been removed
            # because the device holding it was lost: end every other session, keep this one.
            signed_out = conn.execute("DELETE FROM sessions WHERE id != ?", (sess.row_id,)).rowcount
        return {"deleted": True, "id": cred_id, "signed_out": signed_out}

    @app.get("/api/settings/secrets", response_model=list[str], tags=["settings"])
    def get_secrets_names(request: Request, conn: DbDep) -> list[str]:
        require_full_session(request, conn, cfg)
        return list_secret_names(conn)

    @app.post("/api/settings/secrets", tags=["settings"])
    def save_secret(body: SecretSetRequest, request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        name = body.name.strip()
        if not name or not body.value:
            raise HTTPException(status_code=400, detail="Secret name and value are required.")
        if not _SECRET_NAME_RE.match(name):
            raise HTTPException(
                status_code=400,
                detail="Secret name may only contain letters, digits, '.', '_', and '-' (max 128 chars).",
            )
        try:
            set_secret(conn, cfg, name, body.value)
        except SecretKeyError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"saved": True, "name": name}

    @app.delete("/api/settings/secrets/{name}", tags=["settings"])
    def delete_secret(name: str, request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        clean_name = name.strip()
        if not _SECRET_NAME_RE.match(clean_name):
            raise HTTPException(status_code=400, detail="Invalid secret name.")
        with write_tx(conn):
            cur = conn.execute("DELETE FROM secrets WHERE name = ?", (clean_name,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Secret not found.")
        return {"deleted": True, "name": clean_name}

    @app.post("/api/settings/notes/reset", tags=["settings"])
    def reset_dismissed_notes(request: Request, conn: DbDep) -> dict:
        require_full_session(request, conn, cfg)
        with write_tx(conn):
            cur = conn.execute("DELETE FROM dismissed_notes")
        return {"cleared": cur.rowcount}

    @app.post("/api/backup/full", tags=["settings"])
    async def create_full_backup_api(request: Request, conn: DbDep) -> Response:
        require_full_session(request, conn, cfg)
        try:
            body = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400, detail="Send a JSON object with a text passphrase."
            ) from exc
        if not isinstance(body, dict) or not isinstance(body.get("passphrase"), str):
            raise HTTPException(
                status_code=400, detail="Send a JSON object with a text passphrase."
            )
        passphrase = body["passphrase"]
        try:
            content = create_full_backup_bytes(cfg, conn, passphrase)
        except (PassphraseError, BackupError, UnicodeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Could not create the backup: {exc.strerror or exc}",
            ) from exc
        filename = f"chavanni-full-{today_ist().isoformat()}{FULL_BACKUP_EXTENSION}"
        return Response(
            content=content,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/export/ledger.csv", tags=["portfolio"])
    def export_ledger_csv(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
    ) -> PlainTextResponse:
        require_full_session(request, conn, cfg)
        pan = _scope_pan(conn, pan_id)
        return PlainTextResponse(
            content=build_ledger_csv(conn, pan),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="chavanni_ledger.csv"'},
        )

    @app.get("/api/export/ledger.zip", tags=["portfolio"])
    def export_ledger_zip(
        request: Request,
        conn: DbDep,
        pan_id: str | None = Query(default=None),
    ) -> Response:
        require_full_session(request, conn, cfg)
        if pan_id is not None:
            raise HTTPException(
                status_code=400,
                detail="A complete ledger archive covers the whole household; clear the person filter to export it.",
            )
        return Response(
            content=export_ledger_archive(conn),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="chavanni_ledger.zip"'},
        )

    # --- Network Streamable HTTP MCP (/mcp, Bearer-token protected) ---
    app.mount("/mcp", mcp_asgi)

    # --- Static SPA & fallback ---
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", _ImmutableStaticFiles(directory=assets_dir), name="spa-assets")

    def spa_fallback(full_path: str, request: Request) -> Response:
        if full_path == "mcp" or full_path.startswith("mcp/"):
            raise HTTPException(status_code=404, detail="Not found")
        # A missing asset or script is a 404, never the HTML shell (an old tab after an update must
        # see that its chunk is gone instead of trying to run index.html as JavaScript).
        if full_path == "assets" or full_path.startswith("assets/") or Path(full_path).suffix:
            raise HTTPException(status_code=404, detail="Not found")
        index = STATIC_DIR / "index.html"
        if request.method == "HEAD":
            if index.is_file():
                return Response(
                    status_code=200, media_type="text/html", headers={"Cache-Control": "no-cache"}
                )
            return Response(status_code=200)
        if index.is_file():
            # The shell names the current hashed assets, so it must be revalidated on every load.
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return PlainTextResponse("Chavanni frontend not built yet. Run pnpm --dir frontend build.", status_code=200)

    app.router.add_api_route(
        "/{full_path:path}",
        spa_fallback,
        methods=["GET", "HEAD"],
        include_in_schema=False,
        route_class_override=_SPACatchAllRoute,
    )

    return app
