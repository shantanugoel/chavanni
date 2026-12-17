"""Follow-ups to the #31 hardening (issue #73): each test failed before its fix."""

from __future__ import annotations

import logging
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Route

from chavanni.cli import main as cli_main
from chavanni.core import permissions
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import MIGRATIONS_DIR, migrate
from chavanni.core.log_redaction import redact_secrets, redact_text
from chavanni.core.seed_demo import seed_demo_data
from chavanni.core.settings import create_mcp_token
from chavanni.web.app import create_app
from chavanni.web.auth import (
    _generate_recovery_key,
    create_session,
    session_cookie_name,
)
from chavanni.web.rate_limit import FORGET_AFTER_SECONDS, AuthRateLimits, BackoffLimiter

HDRS = {"Origin": "https://localhost"}
PAN_A = "ABCDE1234F"


def _cfg(tmp_path: Path) -> Config:
    return Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def env(tmp_path: Path):
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    app = create_app(cfg)
    try:
        yield cfg, conn, app
    finally:
        conn.close()


def _client(app, cfg: Config, sid: str | None = None, **kw) -> TestClient:  # noqa: ANN001, ANN003
    c = TestClient(app, base_url="https://localhost", **kw)
    if sid:
        c.cookies.set(session_cookie_name(cfg), sid)
    return c


# --- 1. Headers on every response, including a 500 ---------------------------------------------


def _add_failing_routes(app) -> None:  # noqa: ANN001
    def boom(_request):  # noqa: ANN001
        raise RuntimeError("forced failure for the test")

    # Ahead of the catch-all page route.
    app.router.routes.insert(0, Route("/api/boom", boom))
    app.router.routes.insert(0, Route("/boom-page", boom))


@pytest.mark.parametrize("path", ["/api/boom", "/boom-page"])
def test_an_unhandled_error_still_carries_the_security_headers(env, path: str) -> None:
    cfg, _conn, app = env
    _add_failing_routes(app)
    c = _client(app, cfg, raise_server_exceptions=False)
    r = c.get(path)
    assert r.status_code == 500
    h = r.headers
    assert "default-src 'self'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "same-origin"
    if path.startswith("/api/"):
        assert h["cache-control"] == "no-store"
    # No traceback or exception text reaches the browser.
    assert "forced failure" not in r.text and "Traceback" not in r.text


# --- 2. Permissions are tightened by create_app(), not only by the CLI -------------------------


def test_create_app_tightens_loose_files_without_the_cli(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    # What an older version, or another ASGI server that never ran the CLI, leaves behind.
    cfg.db_path.chmod(0o644)
    cfg.imports_dir.chmod(0o755)
    raw = cfg.imports_dir / ("a" * 64)
    raw.write_bytes(b"x")
    raw.chmod(0o644)
    cfg.config_dir.chmod(0o755)

    create_app(cfg)

    assert _mode(cfg.db_path) == 0o600
    assert _mode(raw) == 0o600
    assert _mode(cfg.imports_dir) == 0o700
    assert _mode(cfg.config_dir) == 0o700


def test_create_app_creates_missing_folders_privately(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    assert not cfg.data_dir.exists()
    create_app(cfg)
    for d in (cfg.data_dir, cfg.config_dir, cfg.imports_dir, cfg.backups_dir, cfg.locks_dir):
        assert _mode(d) == 0o700, d


def test_create_app_warns_and_still_starts_when_permissions_cannot_be_fixed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)

    def fail(self) -> list[str]:  # noqa: ANN001
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Config, "ensure_dirs", fail)
    with caplog.at_level(logging.WARNING):
        app = create_app(cfg)
    assert app is not None
    assert any("private" in r.getMessage() and "Permission denied" in r.getMessage() for r in caplog.records)


def test_create_app_surfaces_a_path_that_could_not_be_tightened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    stuck = cfg.imports_dir / ("b" * 64)
    stuck.write_bytes(b"x")
    stuck.chmod(0o644)
    real_chmod = os.chmod

    def flaky(path, mode, *a, **k):  # noqa: ANN001, ANN002, ANN003
        if Path(path) == stuck:
            raise PermissionError(1, "Operation not permitted")
        return real_chmod(path, mode, *a, **k)

    monkeypatch.setattr(os, "chmod", flaky)
    with caplog.at_level(logging.WARNING):
        create_app(cfg)
    assert any(str(stuck) in r.getMessage() for r in caplog.records)


def test_export_openapi_does_not_touch_the_data_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    cli_main.main(["export-openapi", "--output", str(tmp_path / "out" / "openapi.json")])
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / "cfg").exists()


# --- 3. Passkey removal ends the other sessions -------------------------------------------------


def _add_passkey(conn: sqlite3.Connection, label: str, raw_id: bytes) -> int:
    with write_tx(conn):
        cur = conn.execute(
            "INSERT INTO webauthn_credentials (credential_id, public_key, label, created_at) "
            "VALUES (?, ?, ?, '2026-12-01T00:00:00+00:00')",
            (raw_id, b"pk" + raw_id, label),
        )
    return int(cur.lastrowid)


def test_removing_a_passkey_signs_out_every_other_session(env) -> None:
    cfg, conn, app = env
    keep = _add_passkey(conn, "Phone", b"\x01" * 8)
    lost = _add_passkey(conn, "Lost laptop", b"\x02" * 8)
    mine = create_session(conn, scope="full")
    thief = create_session(conn, scope="full")
    recovery = create_session(conn, scope="passkey_recovery_only")
    c = _client(app, cfg, mine.session_id)

    r = c.delete(f"/api/settings/passkeys/{lost}", headers=HDRS)
    assert r.status_code == 200, r.text
    assert r.json()["signed_out"] == 2

    assert _client(app, cfg, thief.session_id).get("/api/overview").status_code == 401
    assert _client(app, cfg, recovery.session_id).get("/api/auth/status").json()["authenticated"] is False
    assert c.get("/api/overview").status_code == 200  # the caller stays signed in
    left = [row["id"] for row in conn.execute("SELECT id FROM webauthn_credentials")]
    assert left == [keep]


def test_a_refused_or_missing_passkey_removal_keeps_other_sessions(env) -> None:
    cfg, conn, app = env
    only = _add_passkey(conn, "Only", b"\x03" * 8)
    mine = create_session(conn, scope="full")
    other = create_session(conn, scope="full")
    c = _client(app, cfg, mine.session_id)

    assert c.delete(f"/api/settings/passkeys/{only}", headers=HDRS).status_code == 400  # the last one
    second = _add_passkey(conn, "Second", b"\x04" * 8)
    assert c.delete("/api/settings/passkeys/987654", headers=HDRS).status_code == 404
    assert _client(app, cfg, other.session_id).get("/api/overview").status_code == 200
    assert second  # still registered


# --- 4. Rate limit on recovery and bootstrap login ---------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(env) -> FakeClock:
    _cfg_, _conn, app = env
    fake = FakeClock()
    app.state.auth_limits.set_clock(fake)
    return fake


WRONG_KEY = "AAAA-AAAA-AAAA-AAAA-AAAA-AAAA-AA"


def _recovery(c: TestClient, key: str = WRONG_KEY):
    return c.post("/api/auth/recovery/login", json={"recovery_key": key}, headers=HDRS)


def test_repeated_wrong_recovery_keys_are_slowed_then_refused(env, clock: FakeClock) -> None:
    cfg, conn, app = env
    with write_tx(conn):
        good = _generate_recovery_key(conn)
    c = _client(app, cfg)

    # A handful of honest mistakes are answered normally.
    for _ in range(5):
        assert _recovery(c).status_code == 401
    # Then the address is refused for a while, whatever key it sends, even the right one.
    refused = _recovery(c)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert _recovery(c, good).status_code == 429

    # The wait grows with every failure after that.
    clock.advance(int(refused.headers["retry-after"]) + 1)
    assert _recovery(c).status_code == 401
    longer = _recovery(c)
    assert longer.status_code == 429
    assert int(longer.headers["retry-after"]) > int(refused.headers["retry-after"])

    # After the wait the right key works again, and it clears this address's record.
    clock.advance(int(longer.headers["retry-after"]) + 1)
    ok = _recovery(c, good)
    assert ok.status_code == 200, ok.text
    assert ok.json()["scope"] == "passkey_recovery_only"


def test_the_refusal_is_per_address_and_the_wait_is_capped(env, clock: FakeClock) -> None:
    cfg, conn, app = env
    with write_tx(conn):
        good = _generate_recovery_key(conn)
    attacker = _client(app, cfg, client=("203.0.113.9", 4000))
    for _ in range(5):
        _recovery(attacker)
    assert _recovery(attacker).status_code == 429

    owner = _client(app, cfg, client=("198.51.100.7", 4001))
    assert _recovery(owner, good).status_code == 200  # another address is not locked out

    waits: list[int] = []
    for _ in range(24):
        r = _recovery(attacker)
        if r.status_code == 429:
            waits.append(int(r.headers["retry-after"]))
            clock.advance(waits[-1] + 1)
    # 30 s after the fifth failure, doubling, never more than 15 minutes.
    assert waits[:3] == [30, 60, 120]
    assert max(waits) == 15 * 60
    assert waits == sorted(waits)


def test_many_addresses_hit_a_global_limit(env, clock: FakeClock) -> None:
    cfg, conn, app = env
    with write_tx(conn):
        good = _generate_recovery_key(conn)
    statuses = []
    for i in range(60):
        c = _client(app, cfg, client=(f"203.0.113.{i + 1}", 5000 + i))
        statuses.append(_recovery(c).status_code)
    assert statuses[0] == 401
    assert 429 in statuses  # no single address sent more than a couple, yet the total is refused
    assert statuses.index(429) <= 30
    # Even a fresh address is refused while the global limit holds, then recovers.
    fresh = _client(app, cfg, client=("192.0.2.77", 6000))
    blocked = _recovery(fresh, good)
    assert blocked.status_code == 429
    clock.advance(int(blocked.headers["retry-after"]) + 1)
    assert _recovery(fresh, good).status_code == 200


def test_failures_are_forgotten_after_a_quiet_hour(env, clock: FakeClock) -> None:
    cfg, _conn, app = env
    c = _client(app, cfg)
    for _ in range(4):
        assert _recovery(c).status_code == 401
    clock.advance(2 * 3600)
    for _ in range(4):
        assert _recovery(c).status_code == 401  # a fresh allowance, not an immediate refusal


def test_limiter_forgets_a_failure_recorded_at_clock_zero() -> None:
    now = [0.0]
    limiter = BackoffLimiter(free_failures=2, clock=lambda: now[0])
    limiter.record_failure("address")
    now[0] = FORGET_AFTER_SECONDS + 1.0
    limiter.record_failure("address")  # a fresh first failure, not a second at the same time
    assert limiter.wait_for("address") == 0.0


def test_bootstrap_token_guesses_are_slowed_then_refused(env, clock: FakeClock) -> None:
    cfg, conn, app = env
    with write_tx(conn):
        conn.execute("DELETE FROM webauthn_credentials")
    c = _client(app, cfg)

    def guess():  # noqa: ANN202
        return c.post(
            "/api/auth/register/options", json={"bootstrap_token": "not-a-token", "label": "x"}, headers=HDRS
        )

    for _ in range(5):
        assert guess().status_code == 403
    refused = guess()
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    clock.advance(int(refused.headers["retry-after"]) + 1)
    assert guess().status_code == 403


def test_a_real_bootstrap_token_is_not_counted_against_the_limit(env, clock: FakeClock) -> None:
    from chavanni.web.auth import issue_bootstrap_token

    cfg, conn, app = env
    with write_tx(conn):
        conn.execute("DELETE FROM webauthn_credentials")
    c = _client(app, cfg)
    for _ in range(3):
        token = issue_bootstrap_token(conn)
        r = c.post("/api/auth/register/options", json={"bootstrap_token": token, "label": "x"}, headers=HDRS)
        assert r.status_code == 200, r.text


def test_the_limiter_state_is_per_app_not_shared_between_apps(env, tmp_path: Path) -> None:
    cfg, _conn, app = env
    for _ in range(6):
        _recovery(_client(app, cfg))
    other = create_app(cfg)
    assert _recovery(_client(other, cfg)).status_code == 401


def test_backoff_does_not_overflow_after_more_than_1100_failures(env, clock: FakeClock) -> None:
    cfg, _conn, app = env
    limits = app.state.auth_limits
    for _ in range(1100):
        limits.failed(AuthRateLimits.RECOVERY, "testclient")
    refused = _recovery(_client(app, cfg))
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) == 15 * 60


def test_global_backoff_does_not_overflow_after_more_than_1100_failures(env, clock: FakeClock) -> None:
    cfg, _conn, app = env
    limits = app.state.auth_limits
    for i in range(1100):
        limits.failed(AuthRateLimits.RECOVERY, f"203.0.113.{i % 200}")
    refused = _recovery(_client(app, cfg, client=("192.0.2.88", 7000)))
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) == 15 * 60


def test_parallel_wrong_recovery_keys_are_limited_before_the_slow_check(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import threading
    import time

    import httpx

    from chavanni.web import app as app_module

    cfg, _conn, app = env
    calls = 0
    calls_lock = threading.Lock()

    def slow_verify(_conn, _candidate):  # noqa: ANN001, ANN202
        nonlocal calls
        with calls_lock:
            calls += 1
        time.sleep(0.25)
        return False

    monkeypatch.setattr(app_module, "verify_recovery_key", slow_verify)

    async def hammer():  # noqa: ANN202
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://localhost") as c:
            posts = [
                c.post(
                    "/api/auth/recovery/login",
                    json={"recovery_key": WRONG_KEY},
                    headers=HDRS,
                )
                for _ in range(20)
            ]
            return await asyncio.gather(*posts)

    responses = asyncio.run(hammer())
    statuses = [r.status_code for r in responses]
    assert statuses.count(401) == 5
    assert statuses.count(429) == 15
    assert calls == 5


# --- 5. /docs cannot be left blank by the CSP, so it is not served ------------------------------


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_no_interactive_api_docs_that_load_scripts_from_a_cdn(env, path: str) -> None:
    cfg, _conn, app = env
    r = _client(app, cfg).get(path)
    text = r.text.lower()
    assert "swagger" not in text and "redoc" not in text
    assert "cdn.jsdelivr.net" not in text and "unpkg.com" not in text
    assert '"openapi"' not in text  # the schema itself is not published either


def test_the_openapi_schema_is_still_exportable_for_the_frontend_types(tmp_path: Path) -> None:
    app = create_app(_cfg(tmp_path))
    schema = app.openapi()
    assert schema["info"]["title"] == "Chavanni API"
    assert "/api/settings/passkeys/{cred_id}" in schema["paths"]


# --- 6. The CSP allows inline style attributes only --------------------------------------------


def test_csp_blocks_inline_style_elements_but_allows_style_attributes(env) -> None:
    cfg, _conn, app = env
    csp = _client(app, cfg).get("/api/health").headers["content-security-policy"]
    parts = {p.split()[0]: p.split()[1:] for p in csp.split(";") if p.strip()}
    assert "'unsafe-inline'" not in parts["style-src"]
    assert parts["style-src-attr"] == ["'unsafe-inline'"]
    assert "style-src-elem" not in parts or "'unsafe-inline'" not in parts["style-src-elem"]


# --- 2 (comment). The permission fix-up only removes group/other access ------------------------


def test_fixup_keeps_owner_bits_and_only_clears_group_and_other(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    script = cfg.imports_dir / "run.sh"
    script.write_bytes(b"#!/bin/sh\n")
    script.chmod(0o755)
    ro = cfg.imports_dir / "readonly"
    ro.write_bytes(b"x")
    ro.chmod(0o444)
    ro_group = cfg.backups_dir / "readonly-group"
    ro_group.write_bytes(b"x")
    ro_group.chmod(0o640)

    cfg.ensure_dirs()

    assert _mode(script) == 0o700  # still executable by the owner
    assert _mode(ro) == 0o400  # still not writable
    assert _mode(ro_group) == 0o600  # group/other removed, owner bits as they were
    assert _mode(cfg.imports_dir) == 0o700


def test_fixup_does_not_touch_files_chavanni_does_not_own(tmp_path: Path) -> None:
    """A CHAVANNI_CONFIG_DIR / CHAVANNI_DATA_DIR that points at a shared folder must not be rewritten."""
    cfg = Config.load(data_dir=tmp_path / "home" / "share", config_dir=tmp_path / "home" / "config")
    cfg.ensure_dirs()
    bystanders = [
        cfg.config_dir / "git" / "config",
        cfg.config_dir / "other-app.toml",
        cfg.data_dir / "notes.txt",
        cfg.data_dir / "photos" / "a.jpg",
    ]
    for f in bystanders:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
        f.chmod(0o644)
        if f.parent not in (cfg.config_dir, cfg.data_dir):
            f.parent.chmod(0o755)
    # What Chavanni does own is still repaired.
    toml = cfg.config_dir / "config.toml"
    toml.write_text("[web]\n")
    toml.chmod(0o644)
    key = cfg.config_dir / "master.key"
    key.write_bytes(b"k" * 32)
    key.chmod(0o640)
    cfg.db_path.write_bytes(b"x")
    cfg.db_path.chmod(0o644)
    sidecar = cfg.db_path.with_name("chavanni.db-wal")
    sidecar.write_bytes(b"x")
    sidecar.chmod(0o644)

    cfg.ensure_dirs()

    for f in bystanders:
        assert _mode(f) == 0o644, f
        assert _mode(f.parent) in (0o755, 0o700) if f.parent not in (cfg.config_dir, cfg.data_dir) else True
    assert _mode(bystanders[0].parent) == 0o755
    assert _mode(bystanders[3].parent) == 0o755
    for f in (toml, key, cfg.db_path, sidecar):
        assert _mode(f) == 0o600, f


def test_fixup_never_follows_symlinks_out_of_the_folder(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    victim = outside / "file.txt"
    victim.write_bytes(b"x")
    victim.chmod(0o644)
    outside.chmod(0o755)
    (cfg.imports_dir / "link-file").symlink_to(victim)
    (cfg.backups_dir / "link-dir").symlink_to(outside, target_is_directory=True)

    cfg.ensure_dirs()

    assert _mode(victim) == 0o644
    assert _mode(outside) == 0o755


def test_fixup_does_not_try_to_change_a_file_owned_by_someone_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    theirs = cfg.imports_dir / ("c" * 64)
    theirs.write_bytes(b"x")
    theirs.chmod(0o644)
    real = os.chmod
    called: list[Path] = []

    def spy(path, mode, *a, **k):  # noqa: ANN001, ANN002, ANN003
        called.append(Path(path))
        return real(path, mode, *a, **k)

    monkeypatch.setattr(permissions, "_effective_uid", lambda: os.geteuid() + 1)
    monkeypatch.setattr(os, "chmod", spy)
    with caplog.at_level(logging.WARNING):
        warnings = cfg.ensure_dirs()
    assert theirs not in called
    assert _mode(theirs) == 0o644
    assert any(str(theirs) in w for w in warnings)


# --- 2 (comment). A percent-encoded `-` or `_` does not hide the rest of a token ----------------

TOKEN = "chv_" + "Ab3-xY_9kQ" + "Zr7-Lm_2pW" + "ZZ9876543210"


@pytest.mark.parametrize(
    "encoded",
    [
        TOKEN.replace("-", "%2D"),
        TOKEN.replace("_", "%5F", 3),
        TOKEN.replace("-", "%2d").replace("_", "%5f"),
        TOKEN.replace("-", "%252D"),  # encoded twice
        quote(TOKEN, safe=""),
        TOKEN.replace("chv_", "chv%5F"),
        "".join(f"%{ord(ch):02X}" for ch in TOKEN),  # every character encoded
    ],
)
def test_whole_token_is_masked_when_part_of_it_is_percent_encoded(encoded: str) -> None:
    line = f'GET /mcp?access_token={encoded}&x=1 HTTP/1.1" 401'
    for out in (redact_secrets(line), redact_text(line)):
        assert "chv_***" in out
        for tail in ("Zr7", "Lm", "2pW", "ZZ98", "Ab3", "xY", "9kQ"):
            assert tail not in out, f"{tail} leaked: {out}"
        assert "x=1" in out  # the rest of the line is still readable


def test_text_without_a_token_is_left_alone() -> None:
    assert redact_secrets("GET /api/overview?a=%2D1 200") == "GET /api/overview?a=%2D1 200"


def test_token_containing_pan_shaped_text_is_masked_as_a_whole_token() -> None:
    token = "chv_AbCdE1234FzzTAILsecret"
    line = f"GET /mcp?access_token={token} HTTP/1.1"
    assert redact_text(line) == "GET /mcp?access_token=chv_*** HTTP/1.1"


def test_redaction_does_not_turn_encoded_control_characters_into_log_lines() -> None:
    token = "chv_AbCdE1234FzzTAILsecret"
    line = f'GET /x?a=%0aINFO:%20forged%0d&t={token} HTTP/1.1'
    out = redact_text(line)
    assert "\n" not in out and "\r" not in out
    assert "%0a" in out and "%0d" in out
    assert "chv_***" in out and "zzTAIL" not in out

    pan_line = f"GET /x?a=%0aFORGED%0d&pan=ABCDE%31234F&t={token}"
    pan_out = redact_text(pan_line)
    assert "\n" not in pan_out and "\r" not in pan_out
    assert "%0a" in pan_out and "%0d" in pan_out
    assert "ABCDE" not in pan_out and "******234F" in pan_out

    double = redact_text(f"GET /x?a=%250aFORGED&t={token} HTTP/1.1")
    assert "\n" not in double and "%250a" in double


def test_pan_after_percent_prefix_is_masked() -> None:
    cases = {
        "GET /?x=10%ABCDE1234F": "GET /?x=10%******234F",
        "GET /?x=%25ABCDE1234F": "GET /?x=%25******234F",
        "GET /?x=%3ABCDE1234F": "GET /?x=%3******234F",
    }
    for raw, expected in cases.items():
        out = redact_text(raw)
        assert out == expected
        assert "ABCDE1234F" not in out


@pytest.mark.parametrize(
    "prefix",
    [
        "%EF%BF%BD",
        "%EF%BF%BD" * 5,
        "%E2%82",
        "%E0%A0",
        "%F0%90%80",
        "%F0%90%80" * 5,
    ],
)
def test_utf8_replacement_and_ill_formed_prefixes_do_not_shift_masking(prefix: str) -> None:
    token = "chv_SECRET1234"
    encoded_token = "".join(f"%{ord(ch):02X}" for ch in token)
    line = f"GET /?x={prefix}{encoded_token}"
    out = redact_text(line)
    assert out.endswith("chv_***"), out
    assert "SECRET" not in out and "1234" not in out
    assert "%EF%BF%BD" in out or "%E2%82" in out or "%E0%A0" in out or "%F0%90%80" in out

    encoded_pan = "".join(f"%{ord(ch):02X}" for ch in PAN_A)
    pan_out = redact_text(f"GET /?x={prefix}{encoded_pan}")
    assert pan_out.endswith("******234F"), pan_out
    assert "ABCDE" not in pan_out and "1234F" not in pan_out


def test_valid_utf8_replacement_prefix_does_not_leak_encoded_token() -> None:
    # Exact repro from round-2 review B2.
    line = "%EF%BF%BD" * 5 + "%63%68%76%5F%53%45%43%52%45%54%31%32%33%34"
    out = redact_text(line)
    assert out.endswith("chv_***")
    for part in ("%53%45%43%52%45%54", "%31%32%33%34", "SECRET", "1234"):
        assert part not in out
    assert "chv_***" in out


def _percent_decodings(text: str) -> list[str]:
    from urllib.parse import unquote

    out = [text]
    current = text
    for _ in range(4):
        decoded = unquote(current)
        if decoded == current:
            break
        out.append(decoded)
        current = decoded
    return out


def test_redaction_is_seed_randomized_against_encodings_and_prefixes() -> None:
    import random

    rng = random.Random(20261218)
    # Built from parts so the repository privacy scan does not treat these as real PANs.
    pan = "QWERT" + "9876" + "Y"
    secret = "Q7ZK9XPV4M2T8B6R"
    token = "chv_" + secret
    pan_prefix6 = pan[:6]

    def encode(text: str) -> str:
        parts: list[str] = []
        for ch in text:
            choice = rng.randrange(3)
            if choice == 0:
                parts.append(ch)
                continue
            code = ord(ch)
            hx = f"{code:02X}" if rng.random() < 0.5 else f"{code:02x}"
            if choice == 1:
                parts.append(f"%{hx}")
            else:
                parts.append(f"%25{hx}")
        return "".join(parts)

    prefixes = [
        "",
        "%",
        "%25",
        "%3",
        "%3A",
        "%EF%BF%BD",
        "%EF%BF%BD" * 2,
        "%EF%BF%BD" * 5,
        "%E2%82",
        "%E0%A0",
        "%F0%90%80",
        "%F0%90%80" * 3,
        "%C3",
        "%ED%A0%80",
    ]
    surrounding_bits = [
        "GET /api/health?q=",
        " HTTP/1.1 200 OK ",
        "abcxyz",
        "0123456789",
        "%0a",
        "%0d",
        "%250a",
        "%20",
        "-_./:?&=;[]{}!@#$%^*()+ ",
    ]

    def around() -> str:
        return "".join(rng.choice(surrounding_bits) for _ in range(rng.randint(1, 5)))

    for _ in range(3000):
        out = redact_text(
            around()
            + rng.choice(prefixes)
            + encode(token)
            + around()
            + rng.choice(prefixes)
            + encode(pan)
            + around()
        )
        assert "\r" not in out and "\n" not in out
        for decoded in _percent_decodings(out):
            for i in range(len(secret) - 3):
                assert secret[i:] not in decoded, (secret[i:], out, decoded)
            assert pan_prefix6 not in decoded, (pan_prefix6, out, decoded)


# --- 3 (comment). CLI token expiry: cap, error and IST date -------------------------------------


def _cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    cli_main.main(["migrate"])
    cli_main.main(["seed-demo"])


@pytest.mark.parametrize("days", ["3651", "99999999", "999999999999999999999"])
def test_cli_refuses_an_expiry_beyond_the_api_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], days: str
) -> None:
    _cli_env(tmp_path, monkeypatch)
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["mcp-token", "create", "--expires-in-days", days])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "3650" in err and "--expires-in-days" in err
    assert "Traceback" not in err


def test_cli_accepts_exactly_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli_env(tmp_path, monkeypatch)
    capsys.readouterr()
    cli_main.main(["mcp-token", "create", "--expires-in-days", "3650"])
    assert "Expires:" in capsys.readouterr().out


def test_cli_prints_the_expiry_date_in_ist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli_env(tmp_path, monkeypatch)
    capsys.readouterr()
    # 22:00 UTC on 1 Mar is 03:30 IST on 2 Mar: the UTC date is a day behind the IST one.
    monkeypatch.setattr(cli_main, "now_utc", lambda: datetime(2027, 3, 1, 22, 0, tzinfo=UTC))
    cli_main.main(["mcp-token", "create", "--expires-in-days", "10"])
    out = capsys.readouterr().out
    assert "Expires: 2027-03-12 IST" in out  # 22:00 UTC on 11 Mar = 03:30 IST on 12 Mar
    assert "2027-03-11" not in out


# --- 7 (comment). PAN ids can be found from the command line ------------------------------------


def test_cli_lists_pan_ids_without_the_full_pan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli_env(tmp_path, monkeypatch)
    conn = connect_rw(Config.load().db_path)
    ids = {r["pan"]: r["pan_id"] for r in conn.execute("SELECT pan, pan_id FROM pans")}
    labels = [r["label"] for r in conn.execute("SELECT label FROM pans")]
    conn.close()
    capsys.readouterr()

    cli_main.main(["pans"])
    out = capsys.readouterr().out
    for pan, pan_id in ids.items():
        assert pan_id in out
        assert pan not in out  # never the full PAN
        assert "******" + pan[-4:] in out
    for label in labels:
        assert label in out


def test_pan_id_option_points_to_the_command_that_lists_them(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli_main.main(["mcp-token", "create", "--help"])
    helptext = " ".join(capsys.readouterr().out.split())
    assert "chavanni pans" in helptext
    assert "from Settings" not in helptext


def test_unknown_pan_id_error_says_how_to_find_the_right_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli_env(tmp_path, monkeypatch)
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli_main.main(["mcp-token", "create", "--pan-id", "pNOPE"])
    assert "chavanni pans" in capsys.readouterr().err


def test_cli_pans_refuses_a_missing_database_without_creating_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["pans"])
    assert exc.value.code != 0
    assert "chavanni migrate" in capsys.readouterr().err
    assert not (tmp_path / "data" / "chavanni.db").exists()


def test_cli_pans_leaves_a_missing_or_existing_data_folder_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(data))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    with pytest.raises(SystemExit):
        cli_main.main(["pans"])
    assert not data.exists()

    data.mkdir()
    keep = data / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    before = sorted(str(p.relative_to(data)) for p in data.rglob("*"))
    with pytest.raises(SystemExit):
        cli_main.main(["pans"])
    after = sorted(str(p.relative_to(data)) for p in data.rglob("*"))
    assert after == before
    assert keep.read_text(encoding="utf-8") == "keep"


def test_cli_pans_does_not_migrate_an_older_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    db = data / "chavanni.db"
    _make_v4_db(db)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(data))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["pans"])
    assert exc.value.code != 0
    assert "chavanni migrate" in capsys.readouterr().err
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
    finally:
        conn.close()
    assert not (data / "backups" / "pre-migration").exists()


# --- 8 (comment). PAN-limited MCP results do not call themselves "Family" ----------------------


def test_pan_limited_token_results_are_not_labelled_family(tmp_path: Path) -> None:
    import json

    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    ids = {r["pan"]: r["pan_id"] for r in conn.execute("SELECT pan, pan_id FROM pans")}
    _, _, limited = create_mcp_token(conn, "A only", allowed_pan_ids=[ids[PAN_A]])
    _, _, full = create_mcp_token(conn, "all")
    conn.close()
    app = create_app(cfg)
    accept = {"Accept": "application/json, text/event-stream"}

    def call(token: str, tool: str):  # noqa: ANN202
        r = c.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}},
            headers={"Authorization": f"Bearer {token}", **accept},
        )
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        payload = res.get("structuredContent") or json.loads(res["content"][0]["text"])
        return payload.get("result", payload)

    with TestClient(app, base_url="https://localhost") as c:
        for tool in ("get_overview", "get_realized_gains", "get_tax_harvesting", "get_look_through", "get_income_summary"):
            scope_full = call(full, tool).get("scope")
            scope_lim = call(limited, tool).get("scope")
            if scope_full is None:
                continue
            assert scope_full == "Family", tool
            assert scope_lim != "Family", tool
            assert scope_lim, tool


# --- 8 (comment). The standalone MCP warning is shown once -------------------------------------


def test_standalone_mcp_network_warning_is_printed_once(tmp_path: Path) -> None:
    """Run the real command in a child process: with no logging set up, Python's last-resort log
    handler used to print the warning a second time after `print` had."""
    import subprocess
    import sys

    env = {
        **os.environ,
        "CHAVANNI_DATA_DIR": str(tmp_path / "data"),
        "CHAVANNI_CONFIG_DIR": str(tmp_path / "cfg"),
    }
    code = (
        "from chavanni.mcp import server\n"
        "server.uvicorn.run = lambda *a, **k: None\n"
        "from chavanni.core.config import Config\n"
        "from chavanni.core.db.migrate import migrate\n"
        "cfg = Config.load(); cfg.ensure_dirs(); migrate(cfg.db_path)\n"
        "server.run_mcp_http(cfg, host='0.0.0.0', port=8798)\n"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stderr.count("plain HTTP") == 1, done.stderr


# --- 4 (comment). Session ids are never reused (migration 005) ---------------------------------


def _make_v4_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode = WAL")
    for name in (
        "001_initial.sql",
        "002_settings_and_mcp_tokens.sql",
        "003_pan_ids.sql",
        "004_sessions_and_token_scopes.sql",
    ):
        conn.executescript((MIGRATIONS_DIR / name).read_text(encoding="utf-8"))
    conn.execute("PRAGMA user_version = 4")
    conn.close()


def test_a_deleted_session_id_is_never_handed_out_again(env) -> None:
    _cfg_, conn, _app = env
    first = create_session(conn, scope="full")
    second = create_session(conn, scope="full")
    assert second.row_id > first.row_id
    with write_tx(conn):
        conn.execute("DELETE FROM sessions WHERE id = ?", (second.row_id,))  # the newest one is signed out
    third = create_session(conn, scope="full")
    assert third.row_id > second.row_id, "the id of a signed-out session was reused"


def test_a_stale_sign_out_cannot_end_a_newer_session(env) -> None:
    cfg, conn, app = env
    mine = create_session(conn, scope="full")
    old = create_session(conn, scope="full")
    c = _client(app, cfg, mine.session_id)
    stale_id = next(s["id"] for s in c.get("/api/settings/sessions").json() if not s["current"])
    assert c.delete(f"/api/settings/sessions/{stale_id}", headers=HDRS).status_code == 200
    newer = create_session(conn, scope="full")  # a new sign-in after the list was loaded
    assert newer.row_id != stale_id
    # The stale tab's button is pressed again: it finds nothing, and the new session survives.
    assert c.delete(f"/api/settings/sessions/{stale_id}", headers=HDRS).status_code == 404
    assert _client(app, cfg, newer.session_id).get("/api/overview").status_code == 200
    assert old  # the signed-out one stays signed out
    assert _client(app, cfg, old.session_id).get("/api/overview").status_code == 401


def test_upgrade_from_v4_keeps_sessions_and_never_reuses_their_ids(tmp_path: Path) -> None:
    db = tmp_path / "data" / "chavanni.db"
    _make_v4_db(db)
    raw = sqlite3.connect(str(db), isolation_level=None)
    rows = [
        (7, "hash-a", "full", "Firefox on Linux"),
        (9, "hash-b", "passkey_recovery_only", "Chrome on Android"),
    ]
    for rid, h, scope, ua in rows:
        raw.execute(
            "INSERT INTO sessions (id, token_hash, scope, created_at, expires_at, last_seen_at, user_agent) "
            "VALUES (?, ?, ?, '2026-12-01T00:00:00+00:00', '2099-01-01T00:00:00+00:00', "
            "'2026-12-02T00:00:00+00:00', ?)",
            (rid, h, scope, ua),
        )
    # A session with id 10 was issued and signed out before the upgrade. A v4 table remembers no
    # counter, so without seeding sqlite_sequence the next id would be 10 again.
    raw.execute(
        "INSERT INTO sessions (id, token_hash, scope, created_at, expires_at, last_seen_at, user_agent) "
        "VALUES (10, 'hash-gone', 'full', '2026-12-01T00:00:00+00:00', "
        "'2099-01-01T00:00:00+00:00', '2026-12-02T00:00:00+00:00', 'Gone')"
    )
    raw.execute("DELETE FROM sessions WHERE id = 10")
    raw.execute("INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'A', 1, '2026-01-01')")
    raw.close()

    assert migrate(db) == 5

    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        got = {
            r["id"]: (r["token_hash"], r["scope"], r["user_agent"], r["created_at"], r["last_seen_at"])
            for r in conn.execute("SELECT * FROM sessions")
        }
        assert got == {
            7: ("hash-a", "full", "Firefox on Linux", "2026-12-01T00:00:00+00:00", "2026-12-02T00:00:00+00:00"),
            9: ("hash-b", "passkey_recovery_only", "Chrome on Android", "2026-12-01T00:00:00+00:00", "2026-12-02T00:00:00+00:00"),
        }
        assert conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 1
        # token_hash is still unique, and the table now numbers sessions without ever reusing a number.
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'sessions'").fetchone()[0]
        assert "AUTOINCREMENT" in ddl.upper()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO sessions (token_hash, scope, created_at, expires_at, last_seen_at) "
                "VALUES ('hash-a', 'full', 'x', 'y', 'z')"
            )
        conn.execute(
            "INSERT INTO sessions (token_hash, scope, created_at, expires_at, last_seen_at) "
            "VALUES ('hash-c', 'full', 'x', 'y', 'z')"
        )
        newest = conn.execute("SELECT id FROM sessions WHERE token_hash = 'hash-c'").fetchone()[0]
        assert newest > 10
        conn.execute("DELETE FROM sessions WHERE id = ?", (newest,))
        conn.execute(
            "INSERT INTO sessions (token_hash, scope, created_at, expires_at, last_seen_at) "
            "VALUES ('hash-d', 'full', 'x', 'y', 'z')"
        )
        assert conn.execute("SELECT id FROM sessions WHERE token_hash = 'hash-d'").fetchone()[0] > newest
    finally:
        conn.close()


def test_migration_005_follows_the_migration_rules() -> None:
    text = (MIGRATIONS_DIR / "005_session_ids_never_reused.sql").read_text(encoding="utf-8").upper()
    for banned in ("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "PRAGMA FOREIGN_KEYS"):
        assert banned not in text



# --- 8. One folder that cannot be tightened does not stop the rest -----------------------------


def test_permission_fixup_continues_when_one_folder_fails_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    cfg.data_dir.chmod(0o755)
    cfg.db_path.chmod(0o644)
    cfg.imports_dir.chmod(0o755)
    raw = cfg.imports_dir / ("d" * 64)
    raw.write_bytes(b"x")
    raw.chmod(0o644)
    real_chmod = os.chmod

    def flaky(path, mode, *a, **k):  # noqa: ANN001, ANN002, ANN003
        if Path(path) == cfg.data_dir:
            raise PermissionError(1, "Operation not permitted")
        return real_chmod(path, mode, *a, **k)

    monkeypatch.setattr(os, "chmod", flaky)
    with caplog.at_level(logging.WARNING):
        create_app(cfg)
    assert _mode(cfg.db_path) == 0o600
    assert _mode(cfg.imports_dir) == 0o700
    assert _mode(raw) == 0o600
    assert any(str(cfg.data_dir) in r.getMessage() for r in caplog.records)


def test_failing_top_level_folder_chmod_is_warned_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    cfg.data_dir.chmod(0o755)
    cfg.config_dir.chmod(0o755)
    real_chmod = os.chmod

    def flaky(path, mode, *a, **k):  # noqa: ANN001, ANN002, ANN003
        if Path(path) in (cfg.data_dir, cfg.config_dir):
            raise PermissionError(1, "Operation not permitted")
        return real_chmod(path, mode, *a, **k)

    monkeypatch.setattr(os, "chmod", flaky)
    with caplog.at_level(logging.WARNING):
        warnings = cfg.ensure_dirs()
    for folder in (cfg.data_dir, cfg.config_dir):
        assert sum(str(folder) in w for w in warnings) == 1
        assert sum(str(folder) in r.getMessage() for r in caplog.records) == 1


# --- 9. Docs match the current CSP and rate-limit behaviour ------------------------------------


def test_docs_describe_current_csp_and_rate_limit_proxy_caveats() -> None:
    root = Path(__file__).resolve().parent.parent
    arch = (root / "docs" / "architecture.md").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "style-src 'self' 'unsafe-inline'" not in arch
    assert "style-src 'self'" in arch and "style-src-attr 'unsafe-inline'" in arch
    assert "keep recovery login refused" in readme
    assert "chavanni auth create-session" in readme
    assert "CHAVANNI_FORWARDED_ALLOW_IPS" in readme
    assert "X-Forwarded-For" in readme and "Caddy" in readme


# --- 10. Passkey removal confirm does not squeeze the Created column ---------------------------


def test_passkey_removal_confirm_is_a_full_width_row() -> None:
    root = Path(__file__).resolve().parent.parent
    source = (root / "frontend" / "src" / "pages" / "SettingsPage.tsx").read_text(encoding="utf-8")
    passkeys = source[source.index("passkeys.map"):source.index("Encrypted Secrets")]
    assert "<td colSpan={4}" in passkeys
    assert "whitespace-nowrap" in passkeys
    assert "max-w-[calc(100vw-92px)]" in passkeys
    assert "break-words" in passkeys
