"""Shared request helpers and dependencies for the web routers."""

from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import Depends, Request

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.feeds import immediate as import_prices
from chavanni.core.ledger.cache import LedgerCache


def get_db(request: Request):
    cfg: Config = request.app.state.config
    conn = connect_rw(cfg.db_path)
    try:
        yield conn
    finally:
        conn.close()


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


def get_config(request: Request) -> Config:
    return request.app.state.config


ConfigDep = Annotated[Config, Depends(get_config)]


def get_ledger_cache(request: Request) -> LedgerCache:
    return request.app.state.ledger_cache


LedgerCacheDep = Annotated[LedgerCache, Depends(get_ledger_cache)]


def schedule_price_refresh_if_needed(cfg: Config, conn: sqlite3.Connection) -> None:
    if import_prices.instruments_needing_prices(conn):
        import_prices.schedule_price_refresh(cfg)
