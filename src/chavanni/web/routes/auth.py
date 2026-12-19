"""Authentication routes."""

from __future__ import annotations

import logging

from fastapi import (
    APIRouter,
    HTTPException,
    Request,
    Response,
)

from chavanni.core.db.connect import write_tx
from chavanni.web.auth import (
    begin_authentication,
    begin_registration,
    check_origin,
    clear_session_cookie,
    complete_authentication,
    complete_registration,
    create_session,
    current_session,
    set_session_cookie,
    verify_recovery_key,
    webauthn_status,
)
from chavanni.web.rate_limit import AuthRateLimits, auth_limits, client_address, reserve_attempt
from chavanni.web.routes.common import (
    RealDbDep,
    get_real_config,
)
from chavanni.web.schemas import (
    AuthStatusResponse,
    LoginVerifyRequest,
    RecoveryLoginRequest,
    RegisterOptionsRequest,
    RegisterVerifyRequest,
)

log = logging.getLogger(__name__)


router = APIRouter()


@router.get("/api/auth/status", response_model=AuthStatusResponse, tags=["auth"])
def auth_status(request: Request, conn: RealDbDep) -> AuthStatusResponse:
    cfg = get_real_config(request)
    controller = request.app.state.data_mode
    sess = current_session(
        request, conn, cfg, touch=controller.current_mode() != "sample"
    )
    cnt = int(conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0])
    rp_id, webauthn_error = webauthn_status(request, cfg)
    return AuthStatusResponse(
        authenticated=sess is not None,
        scope=sess.scope if sess else None,
        data_mode=controller.current_mode(),
        has_passkeys=cnt > 0,
        rp_id=rp_id,
        passkey_count=cnt,
        webauthn_error=webauthn_error,
    )


@router.post("/api/auth/register/options", tags=["auth"])
def auth_register_options(
    body: RegisterOptionsRequest, request: Request, conn: RealDbDep
) -> dict:
    cfg = get_real_config(request)
    check_origin(request, cfg)
    return begin_registration(
        request,
        conn,
        cfg,
        bootstrap_token=body.bootstrap_token,
        label=body.label,
    )


@router.post("/api/auth/register/verify", tags=["auth"])
def auth_register_verify(
    body: RegisterVerifyRequest, request: Request, response: Response, conn: RealDbDep
) -> dict:
    cfg = get_real_config(request)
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


@router.post("/api/auth/login/options", tags=["auth"])
def auth_login_options(request: Request, conn: RealDbDep) -> dict:
    cfg = get_real_config(request)
    check_origin(request, cfg)
    return begin_authentication(request, conn, cfg)


@router.post("/api/auth/login/verify", tags=["auth"])
def auth_login_verify(
    body: LoginVerifyRequest, request: Request, response: Response, conn: RealDbDep
) -> dict:
    cfg = get_real_config(request)
    check_origin(request, cfg)
    return complete_authentication(
        request,
        response,
        conn,
        cfg,
        challenge_id=body.challenge_id,
        credential=body.credential,
    )


@router.post("/api/auth/recovery/login", tags=["auth"])
def auth_recovery_login(
    body: RecoveryLoginRequest, request: Request, response: Response, conn: RealDbDep
) -> dict:
    cfg = get_real_config(request)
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


@router.post("/api/auth/logout", tags=["auth"])
def auth_logout(request: Request, response: Response, conn: RealDbDep) -> dict:
    cfg = get_real_config(request)
    check_origin(request, cfg)
    sess = current_session(request, conn, cfg)
    if sess is not None:
        with write_tx(conn):
            conn.execute("DELETE FROM sessions WHERE id = ?", (sess.row_id,))
    clear_session_cookie(response, cfg)
    return {"authenticated": False}
