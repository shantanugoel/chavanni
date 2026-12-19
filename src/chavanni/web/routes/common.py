"""Shared request helpers and dependencies for the web routers."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request

from chavanni.core.config import Config
from chavanni.core.data_mode import (
    DATA_MODE_HEADER,
    DataContext,
    DataModeConflict,
    DataModeController,
    read_active_mode,
)
from chavanni.core.db.connect import connect_rw
from chavanni.core.feeds import immediate as import_prices
from chavanni.core.ledger.cache import LedgerCache


def get_data_context(request: Request) -> Iterator[DataContext]:
    """Pin the request to its data set and check the tab's declared mode under the same lock."""
    from fastapi import HTTPException

    controller: DataModeController = request.app.state.data_mode
    is_write = request.method.upper() not in ("GET", "HEAD", "OPTIONS")
    try:
        ctx = controller.pin(
            request.headers.get(DATA_MODE_HEADER),
            is_write=is_write,
        )
    except DataModeConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    request.state.data_context = ctx
    try:
        yield ctx
    finally:
        controller.unpin(ctx)
        if getattr(request.state, "data_context", None) is ctx:
            request.state.data_context = None


DataContextDep = Annotated[DataContext, Depends(get_data_context)]


def get_db(request: Request, ctx: DataContextDep):
    conn = connect_rw(ctx.config.db_path)
    try:
        yield conn
    finally:
        conn.close()


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


def get_real_db(request: Request):
    """A connection to the real installation database (auth, passkeys, sessions, MCP tokens)."""
    cfg = get_real_config(request)
    conn = connect_rw(cfg.db_path)
    try:
        yield conn
    finally:
        conn.close()


RealDbDep = Annotated[sqlite3.Connection, Depends(get_real_db)]


def get_config(request: Request) -> Config:
    ctx = getattr(request.state, "data_context", None)
    if ctx is not None:
        return ctx.config
    controller: DataModeController = request.app.state.data_mode
    return controller.current_config()


def get_real_config(request: Request) -> Config:
    controller: DataModeController | None = getattr(request.app.state, "data_mode", None)
    if controller is not None:
        return controller.real_config
    return request.app.state.config


ConfigDep = Annotated[Config, Depends(get_config)]


def get_ledger_cache(request: Request) -> LedgerCache:
    ctx = getattr(request.state, "data_context", None)
    if ctx is not None:
        return ctx.ledger_cache
    controller: DataModeController = request.app.state.data_mode
    return controller.current_cache()


LedgerCacheDep = Annotated[LedgerCache, Depends(get_ledger_cache)]


def schedule_price_refresh_if_needed(cfg: Config, conn: sqlite3.Connection) -> None:
    # Sample mode never downloads prices or makes any network request.
    if cfg.sample_mode or read_active_mode(cfg) == "sample":
        return
    if import_prices.instruments_needing_prices(conn):
        import_prices.schedule_price_refresh(cfg)
