"""Registering the first passkey from a full CLI session (issue #87)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import chavanni.web.auth as web_auth
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.web.app import create_app
from chavanni.web.auth import (
    create_session,
    issue_bootstrap_token,
    recovery_key_status,
    session_cookie_name,
    verify_recovery_key,
)

HDRS = {"Origin": "https://localhost"}


@pytest.fixture
def env(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    app = create_app(cfg)
    try:
        yield cfg, conn, app
    finally:
        conn.close()


@pytest.fixture
def fake_webauthn(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_verify(*, credential, expected_challenge, expected_rp_id, expected_origin):  # noqa: ANN001, ANN202, ARG001
        cred_id = str(credential.get("id", "credential")).encode("utf-8")
        return SimpleNamespace(
            credential_id=cred_id,
            credential_public_key=b"fake-public-key",
            sign_count=0,
        )

    monkeypatch.setattr(web_auth, "verify_registration_response", fake_verify)


def _client(app, cfg: Config, sid: str | None = None) -> TestClient:  # noqa: ANN001
    c = TestClient(app, base_url="https://localhost")
    if sid:
        c.cookies.set(session_cookie_name(cfg), sid)
    return c


def _options(c: TestClient, *, bootstrap_token: str | None = None, label: str = "Workstation Passkey"):
    body = {"label": label}
    if bootstrap_token is not None:
        body["bootstrap_token"] = bootstrap_token
    return c.post("/api/auth/register/options", json=body, headers=HDRS)


def _verify(
    c: TestClient,
    challenge_id: str,
    *,
    bootstrap_token: str | None = None,
    credential_id: str = "first-passkey",
    label: str = "Workstation Passkey",
    headers: dict[str, str] | None = HDRS,
):
    body = {
        "challenge_id": challenge_id,
        "label": label,
        "credential": {
            "id": credential_id,
            "rawId": credential_id,
            "type": "public-key",
            "response": {
                "attestationObject": "AA",
                "clientDataJSON": "AA",
                "transports": ["internal"],
            },
        },
    }
    if bootstrap_token is not None:
        body["bootstrap_token"] = bootstrap_token
    return c.post("/api/auth/register/verify", json=body, headers=headers)


def _credential_count(conn) -> int:  # noqa: ANN001
    return int(conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0])


def _unused_recovery_key_count(conn) -> int:  # noqa: ANN001
    return int(conn.execute("SELECT count(*) FROM recovery_keys WHERE used_at IS NULL").fetchone()[0])


def test_full_session_registers_first_passkey_without_bootstrap_token(env, fake_webauthn) -> None:
    cfg, conn, app = env
    assert _credential_count(conn) == 0
    assert conn.execute("SELECT count(*) FROM bootstrap_tokens").fetchone()[0] == 0
    sess = create_session(conn, scope="full", device="Command line")
    c = _client(app, cfg, sess.session_id)

    opt = _options(c)
    assert opt.status_code == 200, opt.text
    ver = _verify(c, opt.json()["challenge_id"])
    assert ver.status_code == 200, ver.text
    assert ver.json()["authenticated"] is True
    assert ver.json()["recovery_key"]
    assert _credential_count(conn) == 1
    assert _unused_recovery_key_count(conn) == 1
    assert conn.execute("SELECT count(*) FROM bootstrap_tokens").fetchone()[0] == 0


def test_full_session_first_registration_does_not_consume_a_bootstrap_token(env, fake_webauthn) -> None:
    cfg, conn, app = env
    token = issue_bootstrap_token(conn)
    sess = create_session(conn, scope="full", device="Command line")
    c = _client(app, cfg, sess.session_id)

    opt = _options(c, bootstrap_token=token)
    assert opt.status_code == 200, opt.text
    ver = _verify(c, opt.json()["challenge_id"], bootstrap_token=token)
    assert ver.status_code == 200, ver.text
    row = conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()
    assert row is not None and row["consumed_at"] is None
    assert _credential_count(conn) == 1
    assert _unused_recovery_key_count(conn) == 1


def test_full_session_first_registration_returns_an_initial_recovery_key(env, fake_webauthn) -> None:
    cfg, conn, app = env
    assert recovery_key_status(conn)["active"] is False
    sess = create_session(conn, scope="full", device="Command line")
    c = _client(app, cfg, sess.session_id)

    opt = _options(c)
    assert opt.status_code == 200, opt.text
    ver = _verify(c, opt.json()["challenge_id"])
    assert ver.status_code == 200, ver.text
    key = ver.json()["recovery_key"]
    assert key
    assert recovery_key_status(conn)["active"] is True
    assert verify_recovery_key(conn, key) is True
    assert _credential_count(conn) == 1


def test_unauthenticated_first_registration_still_requires_a_bootstrap_token(env, fake_webauthn) -> None:
    cfg, conn, app = env
    c = _client(app, cfg)

    missing = _options(c)
    assert missing.status_code == 400
    assert "Bootstrap token" in missing.json()["detail"]

    for _ in range(5):
        assert _options(c, bootstrap_token="not-a-token").status_code == 403
    refused = _options(c, bootstrap_token="not-a-token")
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert _credential_count(conn) == 0


def test_unauthenticated_first_registration_with_valid_bootstrap_token_still_works(env, fake_webauthn) -> None:
    cfg, conn, app = env
    token = issue_bootstrap_token(conn)
    c = _client(app, cfg)

    opt = _options(c, bootstrap_token=token)
    assert opt.status_code == 200, opt.text
    ver = _verify(c, opt.json()["challenge_id"], bootstrap_token=token)
    assert ver.status_code == 200, ver.text
    assert ver.json()["recovery_key"]
    consumed = conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()["consumed_at"]
    assert consumed is not None
    assert _credential_count(conn) == 1


def test_recovery_only_session_can_still_register_with_an_existing_passkey(env, fake_webauthn) -> None:
    cfg, conn, app = env
    with write_tx(conn):
        conn.execute(
            "INSERT INTO webauthn_credentials (credential_id, public_key, label, created_at) "
            "VALUES (?, ?, ?, ?)",
            (b"existing-cred", b"existing-pk", "Existing", "2026-01-01T00:00:00+00:00"),
        )
    rec = create_session(conn, scope="passkey_recovery_only")
    c = _client(app, cfg, rec.session_id)

    opt = _options(c)
    assert opt.status_code == 200, opt.text
    ver = _verify(c, opt.json()["challenge_id"], credential_id="replacement")
    assert ver.status_code == 200, ver.text
    assert _credential_count(conn) == 2
    assert conn.execute("SELECT count(*) FROM sessions WHERE id = ?", (rec.row_id,)).fetchone()[0] == 0


def test_recovery_only_session_with_no_passkeys_still_requires_bootstrap_token(env, fake_webauthn) -> None:
    cfg, conn, app = env
    rec = create_session(conn, scope="passkey_recovery_only")
    c = _client(app, cfg, rec.session_id)

    refused = _options(c)
    assert refused.status_code == 400
    assert "Bootstrap token" in refused.json()["detail"]
    assert _credential_count(conn) == 0

    token = issue_bootstrap_token(conn)
    opt = _options(c, bootstrap_token=token)
    assert opt.status_code == 200, opt.text
    ver = _verify(c, opt.json()["challenge_id"], bootstrap_token=token, credential_id="recovery-first")
    assert ver.status_code == 200, ver.text
    assert _credential_count(conn) == 1
    consumed = conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()["consumed_at"]
    assert consumed is not None


def test_expired_full_session_cannot_register_first_passkey(env, fake_webauthn) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    c = _client(app, cfg, sess.session_id)
    opt = _options(c)
    assert opt.status_code == 200, opt.text
    with write_tx(conn):
        conn.execute(
            "UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
            (sess.row_id,),
        )

    ver = _verify(c, opt.json()["challenge_id"])
    assert ver.status_code in (400, 401, 403)
    assert _credential_count(conn) == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0
    assert _options(c).status_code in (400, 401, 403)
    assert _credential_count(conn) == 0


def test_revoked_full_session_cannot_register_first_passkey(env, fake_webauthn) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    c = _client(app, cfg, sess.session_id)
    opt = _options(c)
    assert opt.status_code == 200, opt.text
    with write_tx(conn):
        conn.execute("DELETE FROM sessions WHERE id = ?", (sess.row_id,))

    ver = _verify(c, opt.json()["challenge_id"])
    assert ver.status_code in (400, 401, 403)
    assert _credential_count(conn) == 0
    assert conn.execute("SELECT count(*) FROM recovery_keys").fetchone()[0] == 0
    assert _options(c).status_code in (400, 401, 403)
    assert _credential_count(conn) == 0


def test_csrf_origin_checks_still_apply_to_session_registration(env, fake_webauthn) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    c = _client(app, cfg, sess.session_id)

    no_origin = c.post("/api/auth/register/options", json={"label": "Workstation Passkey"})
    assert no_origin.status_code == 403
    bad_origin = c.post(
        "/api/auth/register/options",
        json={"label": "Workstation Passkey"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert bad_origin.status_code == 403

    opt = _options(c)
    assert opt.status_code == 200, opt.text
    challenge_id = opt.json()["challenge_id"]
    bad_verify = _verify(
        c,
        challenge_id,
        headers={"Origin": "https://evil.example.com"},
    )
    assert bad_verify.status_code == 403
    missing_origin = c.post(
        "/api/auth/register/verify",
        json={
            "challenge_id": challenge_id,
            "label": "Workstation Passkey",
            "credential": {
                "id": "first-passkey",
                "rawId": "first-passkey",
                "type": "public-key",
                "response": {"attestationObject": "AA", "clientDataJSON": "AA"},
            },
        },
    )
    assert missing_origin.status_code == 403
    assert _credential_count(conn) == 0
