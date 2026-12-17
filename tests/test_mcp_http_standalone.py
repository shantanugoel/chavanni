"""Standalone `chavanni mcp --http` ASGI app: startup, auth and enable flag (#48)."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.settings import create_mcp_token, set_app_settings
from chavanni.mcp.server import build_standalone_http_app, create_mcp_server

_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}


@pytest.fixture
def setup(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    _, _, token = create_mcp_token(conn, "test")
    conn.close()
    return cfg, token


def test_standalone_http_app_auth_and_tools(setup) -> None:
    cfg, token = setup
    app = build_standalone_http_app(cfg, create_mcp_server(cfg))
    with TestClient(app) as client:  # runs lifespan: startup must not crash
        for path in ("/mcp", "/mcp/"):
            ok = client.post(
                path, json=_INIT, headers={**_HEADERS, "authorization": f"Bearer {token}"},
                follow_redirects=False,
            )
            assert ok.status_code == 200, (path, ok.text)
            assert ok.json()["result"]["serverInfo"]
        tools = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers={**_HEADERS, "authorization": f"Bearer {token}"},
        )
        assert tools.status_code == 200
        names = {t["name"] for t in tools.json()["result"]["tools"]}
        assert "get_overview" in names

        assert client.post("/mcp", json=_INIT, headers=_HEADERS).status_code == 401
        bad = client.post("/mcp", json=_INIT, headers={**_HEADERS, "authorization": "Bearer chv_nope"})
        assert bad.status_code == 401


def test_standalone_http_app_rejects_when_disabled(setup) -> None:
    cfg, token = setup
    conn = connect_rw(cfg.db_path)
    set_app_settings(conn, {"mcp_http_enabled": "false"})
    conn.close()
    app = build_standalone_http_app(cfg, create_mcp_server(cfg))
    with TestClient(app) as client:
        r = client.post("/mcp", json=_INIT, headers={**_HEADERS, "authorization": f"Bearer {token}"})
        assert r.status_code == 503
