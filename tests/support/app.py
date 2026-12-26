"""A fresh database in a temporary folder, and signed-in clients for the web app and MCP."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name


def fresh_config(path: Path) -> Config:
    cfg = Config.load(data_dir=path / "data", config_dir=path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg


def fresh_db(path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=path / "data", config_dir=path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def client_for(cfg: Config, conn: sqlite3.Connection) -> TestClient:
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def client_with_own_connection(cfg: Config) -> TestClient:
    conn = connect_rw(cfg.db_path)
    try:
        sess = create_session(conn, scope="full")
    finally:
        conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def mcp_call(cfg: Config, tool: str, args: dict[str, Any]) -> Any:
    res = asyncio.run(create_mcp_server(cfg).call_tool(tool, args))
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict)
    return sc.get("result", sc)
