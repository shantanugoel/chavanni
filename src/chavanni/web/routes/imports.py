"""Import preview, commit, listing and undo routes."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Annotated

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)

from chavanni.core.ingest.models import ImportPreview, IngestionError
from chavanni.core.ingest.pipeline import (
    commit_import,
    preview_import_with_auto_unlock,
    reverse_import,
)
from chavanni.core.ledger.quality import (
    plain_units,
)
from chavanni.core.log_redaction import redact_text
from chavanni.core.permissions import (
    harden_permissions,
)
from chavanni.core.secrets import mask_pan, mask_pran
from chavanni.web.auth import (
    require_full_session,
)
from chavanni.web.presenters import (
    _s,
)
from chavanni.web.routes.common import (
    DbDep,
    get_config,
    schedule_price_refresh_if_needed,
)
from chavanni.web.schemas import (
    CommitImportRequest,
    DepositoryGroupDto,
    DiffEventDto,
    ImportCommitResponse,
    ImportFileDto,
    ImportPreviewResponse,
    ReverseImportDto,
    SettledDepositoryRowDto,
    UnconfirmedAccountDto,
    UndoDecisionDto,
)

log = logging.getLogger(__name__)


router = APIRouter()

_PREVIEW_CACHE: dict[str, tuple[ImportPreview, bytes, datetime, str, int]] = {}
_PREVIEW_LOCK = Lock()
_MAX_PREVIEW_CACHE = 128
_MAX_IMPORT_BYTES = 50 * 1024 * 1024
_GROUP_KEY_SECRET = secrets.token_bytes(32)
_ACCOUNT_KEY_SECRET = secrets.token_bytes(32)
_ACCOUNT_KEY_INTERNALS: dict[str, str] = {}


def _public_account_key(internal: str) -> str:
    public = "acct_" + hmac.new(
        _ACCOUNT_KEY_SECRET, internal.encode(), hashlib.sha256
    ).hexdigest()[:32]
    _ACCOUNT_KEY_INTERNALS[public] = internal
    return public


def _public_account_keys(accounts: list) -> tuple[dict[str, str], dict[str, str]]:
    """Map parser account keys (which can contain a PRAN) to opaque keys for the browser.

    The same account keeps its key across previews in this process, so files can still be
    merged, while a PRAN never travels in an account_key.
    """
    public_by_internal: dict[str, str] = {}
    internal_by_public: dict[str, str] = {}
    for acc in accounts:
        key = acc.account_key
        if key in public_by_internal:
            continue
        public = _public_account_key(key) if key.startswith("nps:") else key
        public_by_internal[key] = public
        internal_by_public[public] = key
    return public_by_internal, internal_by_public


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


@router.post("/api/imports/preview", response_model=ImportPreviewResponse, tags=["imports"])
def api_import_preview(
    request: Request,
    conn: DbDep,
    file: Annotated[UploadFile, File()],
    password: Annotated[str | None, Form()] = None,
    source_kind: Annotated[str | None, Form()] = None,
    force_reparse: Annotated[bool, Form()] = False,
    pan_confirmations: Annotated[str | None, Form()] = None,
) -> ImportPreviewResponse:
    cfg = get_config(request)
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
        parsed_confirmations = {
            _ACCOUNT_KEY_INTERNALS.get(str(k), str(k)): str(v)
            for k, v in raw_confs.items()
        }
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
        raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc

    public_by_internal, _internal_by_public = _public_depository_group_keys(prev.depository_groups)
    public_accounts, _internal_accounts = _public_account_keys(list(prev.accounts))
    account_keys = set(public_accounts)
    account_keys.update(u.account_key for u in prev.unconfirmed_accounts)
    account_keys.update(d.account_key for d in prev.diff_events)
    for key in account_keys - set(public_accounts):
        public_accounts[key] = _public_account_key(key) if key.startswith("nps:") else key
    token = secrets.token_urlsafe(18)
    data_ctx = getattr(request.state, "data_context", None)
    preview_mode = data_ctx.mode if data_ctx is not None else "real"
    preview_generation = data_ctx.generation if data_ctx is not None else 0
    with _PREVIEW_LOCK:
        now = datetime.now(UTC)
        expired = [
            k for k, (_, _, ts, _, _) in _PREVIEW_CACHE.items() if now - ts > timedelta(minutes=30)
        ]
        for k in expired:
            _PREVIEW_CACHE.pop(k, None)
        while len(_PREVIEW_CACHE) >= _MAX_PREVIEW_CACHE:
            oldest_tok = min(_PREVIEW_CACHE, key=lambda k: _PREVIEW_CACHE[k][2])
            _PREVIEW_CACHE.pop(oldest_tok, None)
        _PREVIEW_CACHE[token] = (
            prev,
            raw,
            now,
            preview_mode,
            preview_generation,
        )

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
                account_key=public_accounts[u.account_key],
                institution=u.institution,
                external_id=(
                    mask_pran(u.external_id) if u.kind == "nps" else u.external_id
                ),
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
                status=d.status,
                reason=redact_text(d.reason),
                account_key=public_accounts[d.account_key],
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
                    public_by_internal.get(d.group_key, redact_text(d.group_key))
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
                reason=redact_text(g.reason),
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
        warnings=[redact_text(w) for w in prev.warnings],
    )


@router.post("/api/imports/commit", response_model=ImportCommitResponse, tags=["imports"])
def api_import_commit(
    body: CommitImportRequest, request: Request, conn: DbDep
) -> ImportCommitResponse:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    with _PREVIEW_LOCK:
        entry = _PREVIEW_CACHE.get(body.preview_token)
    if entry is None:
        raise HTTPException(status_code=400, detail="Import preview expired. Please upload the file again.")
    prev, raw, _ts, preview_mode, preview_generation = entry
    data_ctx = getattr(request.state, "data_context", None)
    current_mode = data_ctx.mode if data_ctx is not None else "real"
    current_generation = data_ctx.generation if data_ctx is not None else 0
    if preview_mode != current_mode or preview_generation != current_generation:
        raise HTTPException(
            status_code=400,
            detail="The data changed since this preview was made. Please upload the file again.",
        )
    _public_by_internal, internal_by_public = _public_depository_group_keys(
        prev.depository_groups
    )
    public_accounts, internal_accounts = _public_account_keys(list(prev.accounts))
    account_keys = set(public_accounts)
    account_keys.update(u.account_key for u in prev.unconfirmed_accounts)
    account_keys.update(d.account_key for d in prev.diff_events)
    for key in account_keys - set(public_accounts):
        public_accounts[key] = _public_account_key(key) if key.startswith("nps:") else key
    internal_accounts = {v: k for k, v in public_accounts.items()}
    if not body.pan_confirmations.keys() <= internal_accounts.keys():
        raise HTTPException(
            status_code=400,
            detail="A PAN confirmation does not match this preview. Please preview the file again.",
        )
    if not body.account_overrides.keys() <= internal_accounts.keys():
        raise HTTPException(
            status_code=400,
            detail="An account link does not match this preview. Please preview the file again.",
        )
    pan_confirmations = {
        internal_accounts[k]: v for k, v in body.pan_confirmations.items()
    }
    account_overrides = {
        internal_accounts[k]: v for k, v in body.account_overrides.items()
    }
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
            pan_confirmations=pan_confirmations,
            include_conflicts=body.include_conflicts,
            conflict_resolutions=body.conflict_resolutions,
            depository_answers=depository_answers,
            account_overrides=account_overrides,
        )
    except IngestionError as exc:
        raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
    # The raw statement was saved under the server's umask; make it private to this user.
    harden_permissions(cfg.imports_dir)
    # Fetch prices/history for any holding that now matters without a stored price; never blocks
    # or fails the commit when the network is slow or down.
    schedule_price_refresh_if_needed(cfg, conn)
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


@router.get("/api/imports", response_model=list[ImportFileDto], tags=["imports"])
def list_imports(request: Request, conn: DbDep) -> list[ImportFileDto]:
    cfg = get_config(request)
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


@router.post(
    "/api/imports/{import_file_id}/reverse", response_model=ReverseImportDto, tags=["imports"]
)
def api_reverse_import(
    import_file_id: int, request: Request, conn: DbDep
) -> ReverseImportDto:
    cfg = get_config(request)
    require_full_session(request, conn, cfg)
    try:
        res = reverse_import(conn, import_file_id)
    except IngestionError as exc:
        raise HTTPException(status_code=400, detail=redact_text(str(exc))) from exc
    schedule_price_refresh_if_needed(cfg, conn)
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
