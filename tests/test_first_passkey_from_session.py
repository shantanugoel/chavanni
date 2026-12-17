"""First-passkey registration through a CLI session and through bootstrap."""

from __future__ import annotations

import base64
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

import chavanni.web.auth as web_auth
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.web.app import create_app
from chavanni.web.auth import (
    create_session,
    issue_bootstrap_token,
    recovery_key_status,
    regenerate_recovery_key,
    revoke_session,
    session_cookie_name,
    verify_recovery_key,
)
from chavanni.web.rate_limit import AuthRateLimits

ORIGIN = {"Origin": "https://127.0.0.1"}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Config, sqlite3.Connection, FastAPI]]:
    def verify(*, credential: dict[str, Any], **_expected: Any) -> SimpleNamespace:
        return SimpleNamespace(
            credential_id=credential["id"].encode(),
            credential_public_key=b"test-public-key",
            sign_count=0,
        )

    monkeypatch.setattr(web_auth, "verify_registration_response", verify)
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        yield cfg, conn, create_app(cfg)
    finally:
        conn.close()


def _client(app: FastAPI, cfg: Config, sid: str | None = None) -> TestClient:
    client = TestClient(app, base_url=ORIGIN["Origin"])
    if sid is not None:
        client.cookies.set(session_cookie_name(cfg), sid, domain="127.0.0.1", path="/")
    return client


def _options(client: TestClient, token: str | None = None) -> Response:
    body = {"label": "Workstation Passkey"}
    if token is not None:
        body["bootstrap_token"] = token
    return client.post(
        "/api/auth/register/options",
        json=body,
        headers=ORIGIN,
    )


def _verify(
    client: TestClient,
    challenge_id: str,
    token: str | None = None,
    *,
    headers: dict[str, str] | None = ORIGIN,
    credential_id: str = "workstation-passkey",
) -> Response:
    body: dict[str, Any] = {
        "challenge_id": challenge_id,
        "credential": {"id": credential_id},
        "label": "Workstation Passkey",
    }
    if token is not None:
        body["bootstrap_token"] = token
    return client.post("/api/auth/register/verify", json=body, headers=headers)


@pytest.mark.parametrize("send_token", [False, True])
def test_full_session_registers_first_passkey_without_consuming_bootstrap_token(env, send_token: bool) -> None:
    cfg, conn, app = env
    token = issue_bootstrap_token(conn)
    app.state.auth_limits.set_clock(lambda: 10.0)
    anonymous = _client(app, cfg)
    for _ in range(5):
        assert _options(anonymous, "invalid").status_code == 403

    session = create_session(conn, device="Command line")
    client = _client(app, cfg, session.session_id)
    assert client.get("/api/settings/passkeys").json() == []

    options = _options(client, token if send_token else None)
    assert options.status_code == 200, options.text
    result = _verify(client, options.json()["challenge_id"], token if send_token else None)
    assert result.status_code == 200, result.text
    assert result.json()["authenticated"] is True
    assert verify_recovery_key(conn, result.json()["recovery_key"])
    assert conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()[0] is None
    assert _options(anonymous, token).status_code == 401  # Now requires a session.
    assert app.state.auth_limits.retry_after(AuthRateLimits.BOOTSTRAP, "testclient") > 0
    assert [key["label"] for key in client.get("/api/settings/passkeys").json()] == [
        "Workstation Passkey"
    ]


def test_first_passkey_keeps_an_active_recovery_key(env) -> None:
    cfg, conn, app = env
    existing_key, _ = regenerate_recovery_key(conn)
    client = _client(app, cfg, create_session(conn).session_id)

    options = _options(client)
    assert options.status_code == 200, options.text
    result = _verify(client, options.json()["challenge_id"])
    assert result.status_code == 200, result.text
    assert result.json()["recovery_key"] is None
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 1
    assert verify_recovery_key(conn, existing_key)


def test_initial_bootstrap_requires_a_valid_rate_limited_token_in_both_steps(env) -> None:
    cfg, conn, app = env
    client = _client(app, cfg)
    token = issue_bootstrap_token(conn)
    now = [10.0]
    app.state.auth_limits.set_clock(lambda: now[0])

    assert _options(client).status_code == 400
    options = _options(client, token)
    assert options.status_code == 200, options.text
    assert _verify(client, options.json()["challenge_id"]).status_code == 403
    options = _options(client, token)
    assert options.status_code == 200, options.text
    assert _verify(client, options.json()["challenge_id"], "invalid").status_code == 403

    options = _options(client, token)
    assert options.status_code == 200, options.text
    for _ in range(5):
        assert _options(client, "invalid").status_code == 403
    assert _options(client, token).status_code == 429
    limited = _verify(client, options.json()["challenge_id"], token)
    assert limited.status_code == 429
    assert conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()[0] is None
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0

    now[0] += int(limited.headers["retry-after"]) + 1
    result = _verify(client, options.json()["challenge_id"], token)
    assert result.status_code == 200, result.text
    assert verify_recovery_key(conn, result.json()["recovery_key"])
    assert conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()[0] is not None


@pytest.mark.parametrize("already_registered", [False, True])
def test_recovery_session_can_replace_a_passkey_and_needs_bootstrap_for_the_first(env, already_registered: bool) -> None:
    cfg, conn, app = env
    token = None
    if already_registered:
        with write_tx(conn):
            conn.execute(
                "INSERT INTO webauthn_credentials (credential_id, public_key, label, created_at) "
                "VALUES (?, ?, ?, ?)",
                (b"existing-credential", b"test-public-key", "Existing", "2026-01-01T00:00:00+00:00"),
            )
    session = create_session(conn, scope="passkey_recovery_only")
    client = _client(app, cfg, session.session_id)
    assert client.get("/api/settings/passkeys").status_code == 403
    if not already_registered:
        assert _options(client).status_code == 400
        token = issue_bootstrap_token(conn)
        options = _options(client, token)
        assert options.status_code == 200, options.text
        assert _verify(client, options.json()["challenge_id"]).status_code == 403

    options = _options(client, token)
    assert options.status_code == 200, options.text
    result = _verify(client, options.json()["challenge_id"], token)
    assert result.status_code == 200, result.text
    assert client.get("/api/auth/status").json()["scope"] == "full"
    assert conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session.row_id,)).fetchone() is None
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 1 + already_registered


@pytest.mark.parametrize("expire", [False, True], ids=["revoked", "expired"])
def test_invalidated_session_cannot_start_or_complete_first_registration(env, expire: bool) -> None:
    cfg, conn, app = env
    session = create_session(conn)
    client = _client(app, cfg, session.session_id)
    options = _options(client)
    assert options.status_code == 200, options.text

    if expire:
        with write_tx(conn):
            conn.execute(
                "UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                (session.row_id,),
            )
    else:
        assert revoke_session(conn, session.row_id)

    assert _options(client).status_code == 400
    assert _verify(client, options.json()["challenge_id"]).status_code == 403
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0


def test_revocation_during_credential_verification_prevents_registration(env, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, conn, app = env
    session = create_session(conn)
    client = _client(app, cfg, session.session_id)
    options = _options(client)
    assert options.status_code == 200, options.text

    verify = web_auth.verify_registration_response

    def revoke_then_verify(**kwargs: Any) -> Any:
        other_conn = connect_rw(cfg.db_path)
        try:
            assert revoke_session(other_conn, session.row_id)
        finally:
            other_conn.close()
        return verify(**kwargs)

    monkeypatch.setattr(web_auth, "verify_registration_response", revoke_then_verify)
    assert _verify(client, options.json()["challenge_id"]).status_code == 401
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0


@pytest.mark.parametrize("headers", [None, {"Origin": "https://other.example"}], ids=["missing", "foreign"])
def test_first_passkey_registration_enforces_origin_checks(env, headers: dict[str, str] | None) -> None:
    cfg, conn, app = env
    client = _client(app, cfg, create_session(conn).session_id)
    assert client.post("/api/auth/register/options", json={"label": "Test"}, headers=headers).status_code == 403

    options = _options(client)
    assert options.status_code == 200, options.text
    challenge_id = options.json()["challenge_id"]
    assert _verify(client, challenge_id, headers=headers).status_code == 403
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert _verify(client, challenge_id).status_code == 200


def test_bootstrap_first_passkey_keeps_an_active_recovery_key(env) -> None:
    cfg, conn, app = env
    existing_key, _ = regenerate_recovery_key(conn)
    token = issue_bootstrap_token(conn)
    client = _client(app, cfg)

    options = _options(client, token)
    assert options.status_code == 200, options.text
    result = _verify(client, options.json()["challenge_id"], token)
    assert result.status_code == 200, result.text
    assert result.json()["recovery_key"] is None
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM recovery_keys WHERE used_at IS NULL").fetchone()[0] == 1
    status = recovery_key_status(conn)
    assert status["active"] is True
    assert status["used_at"] is None
    assert verify_recovery_key(conn, existing_key) is True


@pytest.mark.parametrize("bootstrap", [False, True], ids=["full-session", "bootstrap"])
def test_first_registration_without_a_recovery_key_creates_one_and_returns_it_once(
    env, bootstrap: bool
) -> None:
    cfg, conn, app = env
    token = issue_bootstrap_token(conn) if bootstrap else None
    client = _client(app, cfg, None if bootstrap else create_session(conn).session_id)

    options = _options(client, token)
    assert options.status_code == 200, options.text
    result = _verify(client, options.json()["challenge_id"], token)
    assert result.status_code == 200, result.text
    key = result.json()["recovery_key"]
    assert key
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM recovery_keys WHERE used_at IS NULL").fetchone()[0] == 1
    status = recovery_key_status(conn)
    assert status["active"] is True
    assert status["used_at"] is None
    assert status["created_at"] == conn.execute("SELECT created_at FROM recovery_keys").fetchone()[0]

    # Adding another passkey does not issue the recovery key again.
    second_options = _options(client, token)
    assert second_options.status_code == 200, second_options.text
    second = _verify(
        client,
        second_options.json()["challenge_id"],
        token,
        credential_id="second-passkey",
    )
    assert second.status_code == 200, second.text
    assert second.json()["recovery_key"] is None
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM recovery_keys WHERE used_at IS NULL").fetchone()[0] == 1

    assert verify_recovery_key(conn, key) is True
    assert conn.execute("SELECT count(*) FROM recovery_keys WHERE used_at IS NULL").fetchone()[0] == 0
    status = recovery_key_status(conn)
    assert status["active"] is False
    assert status["used_at"] is not None


def test_registration_challenge_belongs_to_the_session_that_requested_it(env) -> None:
    cfg, conn, app = env
    first = create_session(conn)
    second = create_session(conn)
    first_client = _client(app, cfg, first.session_id)
    second_client = _client(app, cfg, second.session_id)

    options = _options(first_client)
    assert options.status_code == 200, options.text
    challenge_id = options.json()["challenge_id"]

    refused = _verify(second_client, challenge_id)
    assert refused.status_code == 403
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0
    assert _verify(first_client, challenge_id).status_code == 200


def test_revoked_session_challenge_is_refused_by_any_caller(env) -> None:
    cfg, conn, app = env
    first = create_session(conn)
    second = create_session(conn)
    first_client = _client(app, cfg, first.session_id)
    second_client = _client(app, cfg, second.session_id)
    options = _options(first_client)
    assert options.status_code == 200, options.text
    challenge_id = options.json()["challenge_id"]
    assert revoke_session(conn, first.row_id)

    assert _verify(first_client, challenge_id).status_code == 403
    assert _verify(second_client, challenge_id).status_code == 403
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0


def test_bootstrap_challenge_is_refused_for_a_full_session(env) -> None:
    cfg, conn, app = env
    token = issue_bootstrap_token(conn)
    anonymous = _client(app, cfg)
    full = _client(app, cfg, create_session(conn).session_id)
    options = _options(anonymous, token)
    assert options.status_code == 200, options.text
    challenge_id = options.json()["challenge_id"]

    assert _verify(full, challenge_id).status_code == 403
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0
    assert conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()[0] is None
    assert _verify(anonymous, challenge_id, token).status_code == 200


def test_full_session_challenge_is_refused_for_a_bootstrap_caller(env) -> None:
    cfg, conn, app = env
    token = issue_bootstrap_token(conn)
    anonymous = _client(app, cfg)
    full = _client(app, cfg, create_session(conn).session_id)
    options = _options(full)
    assert options.status_code == 200, options.text
    challenge_id = options.json()["challenge_id"]

    assert _verify(anonymous, challenge_id, token).status_code == 403
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0
    assert conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()[0] is None
    assert _verify(full, challenge_id).status_code == 200


@pytest.mark.parametrize("caller", ["anonymous", "recovery"], ids=["anonymous", "recovery-session"])
def test_unauthorised_caller_cannot_consume_another_sessions_challenge(env, caller: str) -> None:
    cfg, conn, app = env
    owner = create_session(conn)
    owner_client = _client(app, cfg, owner.session_id)
    options = _options(owner_client)
    assert options.status_code == 200, options.text
    challenge_id = options.json()["challenge_id"]

    if caller == "anonymous":
        other = _client(app, cfg)
    else:
        other = _client(app, cfg, create_session(conn, scope="passkey_recovery_only").session_id)
    assert _verify(other, challenge_id).status_code == 403
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    assert _verify(owner_client, challenge_id).status_code == 200


@pytest.mark.parametrize("existing_passkey", [False, True], ids=["first-passkey", "additional-passkey"])
def test_registration_from_a_full_session_keeps_using_that_session(
    env, existing_passkey: bool
) -> None:
    cfg, conn, app = env
    if existing_passkey:
        with write_tx(conn):
            conn.execute(
                "INSERT INTO webauthn_credentials (credential_id, public_key, label, created_at) "
                "VALUES (?, ?, ?, ?)",
                (b"existing-credential", b"test-public-key", "Existing", "2026-01-01T00:00:00+00:00"),
            )
    session = create_session(conn, device="Command line")
    client = _client(app, cfg, session.session_id)

    options = _options(client)
    assert options.status_code == 200, options.text
    result = _verify(client, options.json()["challenge_id"])
    assert result.status_code == 200, result.text
    assert "set-cookie" not in result.headers
    rows = conn.execute("SELECT id FROM sessions").fetchall()
    assert [int(r["id"]) for r in rows] == [session.row_id]
    status = client.get("/api/auth/status")
    assert status.status_code == 200
    assert status.json()["authenticated"] is True
    assert status.json()["scope"] == "full"


def test_session_scope_change_during_verification_prevents_registration(env, monkeypatch) -> None:
    cfg, conn, app = env
    session = create_session(conn, scope="full")
    client = _client(app, cfg, session.session_id)
    options = _options(client)
    assert options.status_code == 200, options.text

    verify = web_auth.verify_registration_response

    def change_scope_then_verify(**kwargs: Any) -> Any:
        other_conn = connect_rw(cfg.db_path)
        try:
            with write_tx(other_conn):
                other_conn.execute(
                    "UPDATE sessions SET scope = 'passkey_recovery_only' WHERE id = ?",
                    (session.row_id,),
                )
        finally:
            other_conn.close()
        return verify(**kwargs)

    monkeypatch.setattr(web_auth, "verify_registration_response", change_scope_then_verify)
    assert _verify(client, options.json()["challenge_id"]).status_code == 401
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0


def test_session_expiring_at_revalidation_is_refused(env, monkeypatch) -> None:
    cfg, conn, app = env
    fixed = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return fixed

    monkeypatch.setattr(web_auth, "datetime", FrozenDateTime)
    session = create_session(conn)
    client = _client(app, cfg, session.session_id)
    options = _options(client)
    assert options.status_code == 200, options.text

    verify = web_auth.verify_registration_response

    def expire_then_verify(**kwargs: Any) -> Any:
        other_conn = connect_rw(cfg.db_path)
        try:
            with write_tx(other_conn):
                other_conn.execute(
                    "UPDATE sessions SET expires_at = ? WHERE id = ?",
                    (fixed.isoformat(), session.row_id),
                )
        finally:
            other_conn.close()
        return verify(**kwargs)

    monkeypatch.setattr(web_auth, "verify_registration_response", expire_then_verify)
    assert _verify(client, options.json()["challenge_id"]).status_code == 401
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0


def test_challenge_sent_to_the_wrong_endpoint_is_not_consumed(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, conn, app = env
    client = _client(app, cfg, create_session(conn).session_id)

    # A registration challenge refused by login/verify must still work on register/verify.
    reg_options = _options(client)
    assert reg_options.status_code == 200, reg_options.text
    reg_challenge = reg_options.json()["challenge_id"]
    refused = client.post(
        "/api/auth/login/verify",
        json={"challenge_id": reg_challenge, "credential": {"id": "workstation-passkey"}},
        headers=ORIGIN,
    )
    assert refused.status_code == 400
    assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0
    registered = _verify(client, reg_challenge)
    assert registered.status_code == 200, registered.text
    assert registered.json()["authenticated"] is True

    # An authentication challenge refused by register/verify must still work on login/verify.
    def verify_authentication(**_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(new_sign_count=1)

    monkeypatch.setattr(web_auth, "verify_authentication_response", verify_authentication)
    auth_options = client.post("/api/auth/login/options", headers=ORIGIN)
    assert auth_options.status_code == 200, auth_options.text
    auth_challenge = auth_options.json()["challenge_id"]
    refused = _verify(client, auth_challenge)
    assert refused.status_code == 400
    raw_id = base64.urlsafe_b64encode(b"workstation-passkey").rstrip(b"=").decode("ascii")
    logged_in = client.post(
        "/api/auth/login/verify",
        json={"challenge_id": auth_challenge, "credential": {"id": raw_id, "rawId": raw_id}},
        headers=ORIGIN,
    )
    assert logged_in.status_code == 200, logged_in.text
    assert logged_in.json()["authenticated"] is True
