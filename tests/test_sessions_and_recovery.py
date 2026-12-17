"""Hashed sessions, session management and recovery-key regeneration (issue #31)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import chavanni.web.auth as web_auth
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import MIGRATIONS_DIR, migrate
from chavanni.core.seed_demo import seed_demo_data
from chavanni.web.app import create_app
from chavanni.web.auth import (
    _generate_recovery_key,
    create_session,
    list_sessions,
    recovery_key_status,
    session_cookie_name,
    verify_recovery_key,
)

HDRS = {"Origin": "https://localhost"}
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"
SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)


@pytest.fixture
def env(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    app = create_app(cfg)
    try:
        yield cfg, conn, app
    finally:
        conn.close()


def _client(app, cfg: Config, sid: str | None, ua: str | None = None) -> TestClient:
    c = TestClient(app, base_url="https://localhost")
    if sid:
        c.cookies.set(session_cookie_name(cfg), sid)
    if ua:
        c.headers["user-agent"] = ua
    return c


def _all_cells(conn: sqlite3.Connection, table: str) -> list[str]:
    cells: list[str] = []
    for row in conn.execute(f"SELECT * FROM {table}").fetchall():  # noqa: S608
        for value in tuple(row):
            if value is not None:
                cells.append(value.hex() if isinstance(value, bytes) else str(value))
    return cells


def test_session_ids_are_stored_only_as_hashes(env) -> None:
    cfg, conn, _app = env
    sess = create_session(conn, scope="full")
    cells = _all_cells(conn, "sessions")
    assert cells
    assert all(sess.session_id not in c for c in cells)


def test_a_copy_of_the_sessions_table_cannot_sign_in(env) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    assert _client(app, cfg, sess.session_id).get("/api/overview").status_code == 200

    stolen = _all_cells(conn, "sessions")
    assert stolen
    for value in stolen:
        r = _client(app, cfg, value).get("/api/overview")
        assert r.status_code == 401, f"cookie value {value!r} from the table signed in"


def test_logout_removes_the_session(env) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    c = _client(app, cfg, sess.session_id)
    assert c.post("/api/auth/logout", headers=HDRS).status_code == 200
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    assert _client(app, cfg, sess.session_id).get("/api/overview").status_code == 401


def test_expired_session_is_refused(env) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    with write_tx(conn):
        conn.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
    assert _client(app, cfg, sess.session_id).get("/api/overview").status_code == 401


def _make_v3_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode = WAL")
    for name in ("001_initial.sql", "002_settings_and_mcp_tokens.sql", "003_pan_ids.sql"):
        conn.executescript((MIGRATIONS_DIR / name).read_text(encoding="utf-8"))
    conn.execute("PRAGMA user_version = 3")
    conn.close()


def test_upgrade_from_v3_signs_everyone_out_and_keeps_other_data(tmp_path: Path) -> None:
    db = tmp_path / "data" / "chavanni.db"
    _make_v3_db(db)
    old_sid = "plain-old-session-id-0123456789"
    raw = sqlite3.connect(str(db), isolation_level=None)
    raw.execute(
        "INSERT INTO sessions (id, scope, created_at, expires_at, last_seen_at) "
        "VALUES (?, 'full', '2026-12-01T00:00:00+00:00', '2099-01-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')",
        (old_sid,),
    )
    raw.execute(
        "INSERT INTO mcp_tokens (label, token_prefix, token_hash, created_at) "
        "VALUES ('Old agent', 'chv_abcdefgh', 'deadbeef', '2026-01-01T00:00:00+00:00')"
    )
    raw.execute("INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'A', 1, '2026-01-01')")
    raw.close()

    assert migrate(db) == 5

    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        # The session table now holds no row from before the upgrade, and no plaintext id.
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
        assert "id" not in cols or old_sid not in _all_cells(conn, "sessions")
        # Other data is untouched; existing tokens stay valid: no expiry, no PAN limit.
        assert conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 1
        tok = conn.execute("SELECT * FROM mcp_tokens").fetchone()
        assert tok["token_hash"] == "deadbeef"
        assert tok["expires_at"] is None
        assert tok["allowed_pan_ids"] is None
    finally:
        conn.close()

    cfg = Config.load(data_dir=db.parent, config_dir=tmp_path / "cfg")
    app = create_app(cfg)
    r = _client(app, cfg, old_sid).get("/api/overview")
    assert r.status_code == 401


def test_session_list_marks_the_current_one_and_summarises_the_browser(env) -> None:
    cfg, conn, app = env
    mine = create_session(conn, scope="full", user_agent=FIREFOX)
    other = create_session(conn, scope="full", user_agent=SAFARI_IPHONE)
    c = _client(app, cfg, mine.session_id, FIREFOX)

    rows = c.get("/api/settings/sessions").json()
    assert len(rows) == 2
    current = [r for r in rows if r["current"]]
    assert len(current) == 1
    by_ua = {r["user_agent"]: r for r in rows}
    assert "Firefox" in " ".join(by_ua) and "Linux" in " ".join(by_ua)
    assert any("Safari" in ua and "iPhone" in ua for ua in by_ua)
    assert current[0]["user_agent"].startswith("Firefox")
    for r in rows:
        assert r["created_at"] and r["last_seen_at"] and r["expires_at"]
        assert r["scope"] == "full"
        # Nothing that could be used as a cookie, and the raw browser string is not returned.
        assert mine.session_id not in str(r) and other.session_id not in str(r)
        assert "Mozilla" not in r["user_agent"]


def test_last_seen_is_updated_when_a_session_is_used(env) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    with write_tx(conn):
        conn.execute("UPDATE sessions SET last_seen_at = '2026-01-01T00:00:00+00:00'")
    c = _client(app, cfg, sess.session_id)
    assert c.get("/api/overview").status_code == 200
    row = c.get("/api/settings/sessions").json()[0]
    assert row["last_seen_at"] > "2026-12-01"


def test_sign_out_one_other_session(env) -> None:
    cfg, conn, app = env
    mine = create_session(conn, scope="full")
    other = create_session(conn, scope="full")
    c = _client(app, cfg, mine.session_id)
    rows = c.get("/api/settings/sessions").json()
    other_id = next(r["id"] for r in rows if not r["current"])
    my_id = next(r["id"] for r in rows if r["current"])

    # The current session is signed out with "Sign out", not from this list.
    assert c.delete(f"/api/settings/sessions/{my_id}", headers=HDRS).status_code == 400
    assert c.delete("/api/settings/sessions/999999", headers=HDRS).status_code == 404
    assert c.delete(f"/api/settings/sessions/{other_id}", headers=HDRS).status_code == 200

    assert _client(app, cfg, other.session_id).get("/api/overview").status_code == 401
    assert c.get("/api/overview").status_code == 200


def test_sign_out_all_other_sessions(env) -> None:
    cfg, conn, app = env
    mine = create_session(conn, scope="full")
    others = [create_session(conn, scope="full") for _ in range(3)]
    c = _client(app, cfg, mine.session_id)
    r = c.post("/api/settings/sessions/sign-out-others", headers=HDRS)
    assert r.status_code == 200
    assert r.json()["signed_out"] == 3
    for o in others:
        assert _client(app, cfg, o.session_id).get("/api/overview").status_code == 401
    assert c.get("/api/overview").status_code == 200
    assert len(c.get("/api/settings/sessions").json()) == 1


def test_session_management_needs_a_full_session_and_a_same_origin_request(env) -> None:
    cfg, conn, app = env
    assert _client(app, cfg, None).get("/api/settings/sessions").status_code == 401
    rec = create_session(conn, scope="passkey_recovery_only")
    rc = _client(app, cfg, rec.session_id)
    assert rc.get("/api/settings/sessions").status_code == 403
    assert rc.post("/api/settings/sessions/sign-out-others", headers=HDRS).status_code == 403
    assert rc.post("/api/settings/recovery-key", headers=HDRS).status_code == 403

    full = create_session(conn, scope="full")
    fc = _client(app, cfg, full.session_id)
    assert fc.post("/api/settings/sessions/sign-out-others").status_code == 403  # no Origin/Referer
    assert fc.post("/api/settings/recovery-key").status_code == 403


def test_new_recovery_key_replaces_the_old_one(env) -> None:
    cfg, conn, app = env
    with write_tx(conn):
        old_key = _generate_recovery_key(conn)
    sess = create_session(conn, scope="full")
    c = _client(app, cfg, sess.session_id)

    status = c.get("/api/settings/recovery-key").json()
    assert status["active"] is True

    r = c.post("/api/settings/recovery-key", headers=HDRS)
    assert r.status_code == 200
    new_key = r.json()["recovery_key"]
    assert new_key and new_key != old_key
    assert "no-store" in r.headers["cache-control"]

    assert verify_recovery_key(conn, old_key) is False
    assert verify_recovery_key(conn, new_key) is True
    unused = conn.execute("SELECT count(*) FROM recovery_keys WHERE used_at IS NULL").fetchone()[0]
    assert unused == 0  # the new key was just used


def test_recovery_key_can_be_regenerated_after_it_was_used(env) -> None:
    cfg, conn, app = env
    with write_tx(conn):
        key = _generate_recovery_key(conn)
    assert verify_recovery_key(conn, key) is True  # signing in with it uses it up
    sess = create_session(conn, scope="full")
    c = _client(app, cfg, sess.session_id)

    assert c.get("/api/settings/recovery-key").json()["active"] is False
    new_key = c.post("/api/settings/recovery-key", headers=HDRS).json()["recovery_key"]
    assert c.get("/api/settings/recovery-key").json()["active"] is True
    # Exactly one unused key, and it is the new one.
    assert conn.execute("SELECT count(*) FROM recovery_keys WHERE used_at IS NULL").fetchone()[0] == 1
    assert verify_recovery_key(conn, key) is False
    assert verify_recovery_key(conn, new_key) is True


def test_recovery_key_is_stored_hashed(env) -> None:
    cfg, conn, app = env
    sess = create_session(conn, scope="full")
    c = _client(app, cfg, sess.session_id)
    key = c.post("/api/settings/recovery-key", headers=HDRS).json()["recovery_key"]
    compact = key.replace("-", "")
    assert all(compact not in cell and key not in cell for cell in _all_cells(conn, "recovery_keys"))


def test_recovery_key_status_never_contradicts_itself(env) -> None:
    cfg, conn, _app = env
    with write_tx(conn):
        older_key = _generate_recovery_key(conn)
        newer_key = _generate_recovery_key(conn)
    assert verify_recovery_key(conn, newer_key) is True
    status = recovery_key_status(conn)
    assert status["active"] is True
    assert status["used_at"] is None
    assert status["created_at"] is not None
    assert verify_recovery_key(conn, older_key) is True
    status = recovery_key_status(conn)
    assert status["active"] is False
    assert status["used_at"] is not None


def test_session_expiry_boundary_is_consistent(env, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, conn, app = env
    fixed = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return fixed

    monkeypatch.setattr(web_auth, "datetime", FrozenDateTime)
    session = create_session(conn, scope="full")
    with write_tx(conn):
        conn.execute(
            "UPDATE sessions SET expires_at = ? WHERE id = ?",
            (fixed.isoformat(), session.row_id),
        )
    assert list_sessions(conn, session.row_id) == []
    assert _client(app, cfg, session.session_id).get("/api/overview").status_code == 401
