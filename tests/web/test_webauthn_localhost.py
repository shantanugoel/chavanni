"""WebAuthn RP ID must never be an IP address (issue #97).

The README quickstart used to open http://127.0.0.1:8765. WebAuthn does not allow an IP address
as an RP ID, so passkey registration failed in the browser. IP-address Hosts are now refused with
a message to open http://localhost:<port>, and no IP-address Host ever yields an IP RP ID.
"""

from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from chavanni.cli import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.web.app import create_app
from chavanni.web.auth import _effective_rp_id, issue_bootstrap_token


def _request(host: str) -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [(b"host", host.encode("latin-1"))],
            "client": ("127.0.0.1", 12345),
            "server": ("localhost", 8765),
        }
    )


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    config = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    config.ensure_dirs()
    migrate(config.db_path)
    return config


@pytest.mark.parametrize(
    ("host", "expected_url"),
    [
        ("127.0.0.1", "http://localhost"),
        ("127.0.0.1:8765", "http://localhost:8765"),
        ("192.0.2.20", "http://localhost"),
        ("192.0.2.20:8765", "http://localhost:8765"),
        ("::1", "http://localhost"),
        ("[::1]", "http://localhost"),
        ("[::1]:8765", "http://localhost:8765"),
        ("[2001:db8::1]:443", "http://localhost:443"),
    ],
)
def test_ip_address_hosts_never_get_an_ip_rp_id(
    cfg: Config, host: str, expected_url: str
) -> None:
    with pytest.raises(HTTPException) as exc:
        _effective_rp_id(_request(host), cfg)
    assert exc.value.status_code == 400
    assert expected_url in exc.value.detail
    assert "IP address" in exc.value.detail


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("localhost", "localhost"),
        ("localhost:8765", "localhost"),
        ("LOCALHOST:8765", "localhost"),
    ],
)
def test_localhost_still_works_as_rp_id(cfg: Config, host: str, expected: str) -> None:
    assert _effective_rp_id(_request(host), cfg) == expected


@pytest.mark.parametrize("host", ["chavanni.home.example.com", "chavanni.home.example.com:443"])
def test_a_real_domain_still_works_as_rp_id(cfg: Config, host: str) -> None:
    domain_cfg = replace(cfg, rp_id="chavanni.home.example.com")
    assert _effective_rp_id(_request(host), domain_cfg) == "chavanni.home.example.com"


def test_configured_ip_rp_id_is_refused(cfg: Config) -> None:
    bad_cfg = replace(cfg, rp_id="127.0.0.1")
    with pytest.raises(HTTPException) as exc:
        _effective_rp_id(_request("chavanni.home.example.com"), bad_cfg)
    assert exc.value.status_code == 400
    assert "RP" in exc.value.detail and "IP address" in exc.value.detail


def test_passkey_ceremonies_refuse_ip_hosts_and_status_explains_why(cfg: Config) -> None:
    conn = connect_rw(cfg.db_path)
    token = issue_bootstrap_token(conn)
    try:
        app = create_app(cfg)
        client = TestClient(app, base_url="http://localhost:8765")
        local_origin = {"Origin": "http://localhost:8765"}
        ip_host_headers = {
            "Host": "127.0.0.1:8765",
            "Origin": "http://127.0.0.1:8765",
        }

        # The auth screen is told the host blocks passkeys and what to open instead.
        status = client.get("/api/auth/status", headers={"Host": "127.0.0.1:8765"})
        assert status.status_code == 200
        body = status.json()
        assert body["rp_id"] is None or "127.0.0.1" not in body["rp_id"]
        assert "http://localhost:8765" in body["webauthn_error"]

        localhost_status = client.get("/api/auth/status")
        assert localhost_status.json()["rp_id"] == "localhost"
        assert localhost_status.json()["webauthn_error"] is None

        # Registering the first passkey is refused before any token check or options generation.
        refused_reg_no_token = client.post(
            "/api/auth/register/options",
            json={"label": "Primary Passkey"},
            headers=ip_host_headers,
        )
        assert refused_reg_no_token.status_code == 400
        assert "http://localhost:8765" in refused_reg_no_token.json()["detail"]
        refused_reg = client.post(
            "/api/auth/register/options",
            json={"bootstrap_token": token, "label": "Primary Passkey"},
            headers=ip_host_headers,
        )
        assert refused_reg.status_code == 400
        assert "http://localhost:8765" in refused_reg.json()["detail"]
        assert conn.execute("SELECT consumed_at FROM bootstrap_tokens").fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0

        # A valid localhost registration challenge is still refused when completed on an IP Host.
        options = client.post(
            "/api/auth/register/options",
            json={"bootstrap_token": token, "label": "Primary Passkey"},
            headers=local_origin,
        )
        assert options.status_code == 200, options.text
        assert options.json()["options"]["rp"]["id"] == "localhost"
        refused_verify = client.post(
            "/api/auth/register/verify",
            json={
                "challenge_id": options.json()["challenge_id"],
                "bootstrap_token": token,
                "credential": {"id": "passkey", "rawId": "cGFzc2tleQ"},
            },
            headers=ip_host_headers,
        )
        assert refused_verify.status_code == 400
        assert "http://localhost:8765" in refused_verify.json()["detail"]
        assert conn.execute("SELECT count(*) FROM webauthn_credentials").fetchone()[0] == 0

        # Add a credential so login ceremonies get past the no-passkeys check.
        with write_tx(conn):
            conn.execute(
                "INSERT INTO webauthn_credentials (credential_id, public_key, label, created_at) "
                "VALUES (?, ?, ?, ?)",
                (b"cred", b"public-key", "Test", "2026-01-01T00:00:00+00:00"),
            )

        refused_login = client.post("/api/auth/login/options", headers=ip_host_headers)
        assert refused_login.status_code == 400
        assert "http://localhost:8765" in refused_login.json()["detail"]

        login_options = client.post("/api/auth/login/options", headers=local_origin)
        assert login_options.status_code == 200, login_options.text
        assert login_options.json()["options"]["rpId"] == "localhost"
        raw_id = base64.urlsafe_b64encode(b"cred").rstrip(b"=").decode("ascii")
        refused_login_verify = client.post(
            "/api/auth/login/verify",
            json={
                "challenge_id": login_options.json()["challenge_id"],
                "credential": {"id": raw_id, "rawId": raw_id},
            },
            headers=ip_host_headers,
        )
        assert refused_login_verify.status_code == 400
        assert "http://localhost:8765" in refused_login_verify.json()["detail"]
    finally:
        conn.close()


def test_web_startup_prints_the_localhost_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "config"))
    seen: dict = {}

    def fake_run(_app, **kwargs):  # noqa: ANN001
        seen.update(kwargs)

    monkeypatch.setattr(cli_main.uvicorn, "run", fake_run)
    monkeypatch.setattr("chavanni.cli.start.port_answers", lambda *_a: False)

    cli_main.main(["web", "--host", "127.0.0.1", "--port", "8799"])

    out = capsys.readouterr().out
    assert "http://localhost:8799" in out
    assert "127.0.0.1" not in out
    assert "chavanni_localhost_startup" in seen["log_config"]["filters"]


def test_uvicorn_startup_filter_shows_localhost_instead_of_loopback() -> None:
    import logging

    from chavanni.core.log_redaction import _LocalhostStartupFilter

    record = logging.LogRecord(
        "uvicorn.error",
        logging.INFO,
        __file__,
        0,
        "Uvicorn running on %s://%s:%d (Press CTRL+C to quit)",
        ("http", "127.0.0.1", 8765),
        None,
    )
    assert _LocalhostStartupFilter().filter(record) is True
    assert record.args == ("http", "localhost", 8765)


def test_uvicorn_startup_filter_drops_ipv6_brackets_for_localhost() -> None:
    import logging

    from chavanni.core.log_redaction import _LocalhostStartupFilter

    fmt = "Uvicorn running on %s://[%s]:%d (Press CTRL+C to quit)"
    record = logging.LogRecord(
        "uvicorn.error", logging.INFO, __file__, 0, fmt, ("http", "::1", 8765), None
    )
    record.color_message = "Uvicorn running on \x1b[1m%s://[%s]:%d\x1b[0m (Press CTRL+C to quit)"
    assert _LocalhostStartupFilter().filter(record) is True
    assert record.getMessage() == "Uvicorn running on http://localhost:8765 (Press CTRL+C to quit)"
    assert "[localhost]" not in record.color_message % record.args


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1:999999999999999999",
        "127.0.0.1:" + "1" * 4300,
        "127.0.0.1:0",
        "127.0.0.1:0000008765",
        "127.0.0.1:\u00b9\u00b2",
        "[::1]:70000",
    ],
)
def test_ip_host_error_never_repeats_an_invalid_port(cfg: Config, host: str) -> None:
    with pytest.raises(HTTPException) as exc:
        _effective_rp_id(_request(host), cfg)
    assert exc.value.status_code == 400
    assert "Open http://localhost instead." in exc.value.detail
    assert "0000" not in exc.value.detail


def test_host_port_with_many_digits_or_leading_zero_never_500s(cfg: Config) -> None:
    app = create_app(cfg)
    client = TestClient(app, base_url="http://localhost:8765")
    for host in ("127.0.0.1:" + "9" * 5000, "127.0.0.1:0000008765"):
        res = client.get("/api/auth/status", headers={"Host": host})
        assert res.status_code == 200, (host[:40], res.status_code, res.text)
        body = res.json()
        assert body["rp_id"] is None
        assert "Open http://localhost instead." in body["webauthn_error"]


@pytest.mark.parametrize("rp_id", ["127.0.0.1:8765", "[::1]:8765", "[::1]", "example.com:443"])
def test_configured_rp_id_with_a_port_or_ip_is_refused(cfg: Config, rp_id: str) -> None:
    bad_cfg = replace(cfg, rp_id=rp_id)
    with pytest.raises(HTTPException) as exc:
        _effective_rp_id(_request("chavanni.home.example.com"), bad_cfg)
    assert exc.value.status_code == 400
    assert "CHAVANNI_RP_ID" in exc.value.detail


def test_ip_host_error_names_the_configured_domain(cfg: Config) -> None:
    domain_cfg = replace(cfg, rp_id="chavanni.home.example.com")
    with pytest.raises(HTTPException) as exc:
        _effective_rp_id(_request("192.0.2.20:8765"), domain_cfg)
    assert "chavanni.home.example.com" in exc.value.detail


def test_recovery_login_is_refused_on_an_ip_host(cfg: Config) -> None:
    app = create_app(cfg)
    client = TestClient(app, base_url="http://localhost:8765")
    res = client.post(
        "/api/auth/recovery/login",
        json={"recovery_key": "0" * 32},
        headers={"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765"},
    )
    assert res.status_code == 400
    assert "http://localhost:8765" in res.json()["detail"]
    assert "set-cookie" not in res.headers
