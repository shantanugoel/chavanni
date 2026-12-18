"""Immediate refresh follow-ups: ISIN-only holdings, identifiers filled by feeds, and daily attempts."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from chavanni.core import clock
from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds import immediate


def _cfg(tmp_path: Path) -> Config:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg


def _seed(conn, kind: str, *, isin: str | None, ticker: str | None = None, amfi_code: str | None = None) -> tuple[int, int]:
    now = "2026-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Me', 1, ?)",
        (now,),
    )
    acc = conn.execute(
        "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
        "VALUES ('demat', 'Broker', 'D1', 'ABCDE1234F', ?)",
        (now,),
    ).lastrowid
    inst = conn.execute(
        "INSERT INTO instruments (kind, isin, ticker, amfi_code, exchange, name) "
        "VALUES (?, ?, ?, ?, 'NSE', 'Test Instrument')",
        (kind, isin, ticker, amfi_code),
    ).lastrowid
    conn.execute(
        "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
        "price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
        "VALUES ('BUY', ?, ?, '2026-04-10', '10', '100', '1000', '0', 'manual', 'k1', 0, ?)",
        (acc, inst, now),
    )
    return acc, inst


def _bhav_zip(today: date, rows: list[tuple[str, str, str]]) -> bytes:
    lines = ["TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,ClsPric,PrvsClsgPric"]
    for isin, symbol, price in rows:
        lines.append(
            f"{today.isoformat()},{today.isoformat()},CM,NSE,STK,1,{isin},{symbol},EQ,{price},99.00"
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("bhav.csv", chr(10).join(lines) + chr(10))
    return buf.getvalue()


def test_isin_only_share_runs_bhavcopy_fills_ticker_then_fetches_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pin a weekday so the bhavcopy lookback always requests the date the mock answers.
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 18, 6, 0, tzinfo=UTC))
    cfg = _cfg(tmp_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        _, inst = _seed(conn, "equity", isin="INEISIN00001", ticker=None)
    today = today_ist()
    ymd = today.strftime("%Y%m%d")
    zip_bytes = _bhav_zip(today, [("INEISIN00001", "SOLO", "101.00")])
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if "nsearchives.nseindia.com" in url and ymd in url:
            return httpx.Response(200, content=zip_bytes)
        if "finance.yahoo.com" in url and "SOLO.NS" in url:
            return httpx.Response(
                200,
                json={"chart": {"result": [{"timestamp": [1767600000], "indicators": {"quote": [{"close": [102.0]}]}}]}},
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        res = immediate.refresh_missing_prices(conn, cfg, http=http)
    assert res["errors"] == {}
    assert conn.execute("SELECT ticker FROM instruments WHERE id = ?", (inst,)).fetchone()["ticker"] == "SOLO"
    sources = {r["source"] for r in conn.execute("SELECT source FROM prices WHERE instrument_id = ?", (inst,))}
    assert {"nse_bhavcopy", "yahoo_historical"}.issubset(sources)
    assert any("SOLO.NS" in u for u in requested)
    conn.close()


def test_fund_without_amfi_code_runs_amfi_then_fetches_history_with_new_code(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        _, inst = _seed(conn, "mutual_fund", isin="INFNEW00001", ticker=None, amfi_code=None)
    today = today_ist()
    older = today - timedelta(days=1)
    requested: list[str] = []
    amfi_text = (
        "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)" + chr(10)
        + "AMC" + chr(10)
        + f"555555;INFNEW00001;-;New Fund;12.5000;{today.strftime('%d-%b-%Y')}" + chr(10)
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if "portal.amfiindia.com" in url:
            return httpx.Response(200, text=amfi_text)
        if "api.mfapi.in/mf/555555" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"date": today.strftime("%d-%m-%Y"), "nav": "12.5000"},
                        {"date": older.strftime("%d-%m-%Y"), "nav": "11.0000"},
                    ]
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        res = immediate.refresh_missing_prices(conn, cfg, http=http)
    assert res["errors"] == {}
    assert conn.execute("SELECT amfi_code FROM instruments WHERE id = ?", (inst,)).fetchone()["amfi_code"] == "555555"
    sources = {r["source"] for r in conn.execute("SELECT source FROM prices WHERE instrument_id = ?", (inst,))}
    assert {"amfi_nav", "mfapi_historical"}.issubset(sources)
    assert any("api.mfapi.in/mf/555555" in u for u in requested)
    conn.close()


def test_unlisted_share_is_remembered_for_today_and_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        _, inst = _seed(conn, "equity", isin="INEUNLIST001", ticker="UNLST")
    today = today_ist()
    zipless = _bhav_zip(today, [("INEOTHER0001", "OTHER", "50.00")])
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        urls.append(url)
        if "nsearchives.nseindia.com" in url:
            return httpx.Response(200, content=zipless)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        res = immediate.refresh_missing_prices(conn, cfg, http=http)
    assert res["errors"] == {}
    assert conn.execute("SELECT count(*) FROM prices WHERE instrument_id = ?", (inst,)).fetchone()[0] == 0
    assert immediate.instruments_needing_prices(conn) == []
    # A second action today does not ask again (no HTTP requests at all).
    before = len(urls)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        res2 = immediate.refresh_missing_prices(conn, cfg, http=http)
    assert res2["instruments"] == []
    assert len(urls) == before
    assert immediate.schedule_price_refresh(cfg) is None

    # Tomorrow it is asked again.
    monkeypatch.setattr(immediate, "today_ist", lambda: today + timedelta(days=1))
    assert immediate.instruments_needing_prices(conn) == [inst]
    conn.close()


def test_failed_instrument_is_not_remembered_and_is_retried(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        _, inst = _seed(conn, "equity", isin="INEERR000001", ticker="ERRCO")
    today = today_ist()
    err_zip = _bhav_zip(today, [("INEOTHER0001", "OTHER", "50.00")])

    def failing(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "nsearchives.nseindia.com" in url:
            return httpx.Response(200, content=err_zip)
        if "finance.yahoo.com" in url:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(failing)) as http:
        res = immediate.refresh_missing_prices(conn, cfg, http=http)
    assert res["errors"]
    assert immediate.instruments_needing_prices(conn) == [inst]

    def working(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "nsearchives.nseindia.com" in url:
            return httpx.Response(200, content=err_zip)
        if "finance.yahoo.com" in url and "ERRCO.NS" in url:
            return httpx.Response(
                200,
                json={"chart": {"result": [{"timestamp": [1767600000], "indicators": {"quote": [{"close": [210.0]}]}}]}},
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(working)) as http:
        res2 = immediate.refresh_missing_prices(conn, cfg, http=http)
    assert res2["errors"] == {}
    assert conn.execute(
        "SELECT count(*) FROM prices WHERE instrument_id = ? AND source = 'yahoo_historical'", (inst,)
    ).fetchone()[0] == 1
    assert immediate.instruments_needing_prices(conn) == []
    conn.close()
