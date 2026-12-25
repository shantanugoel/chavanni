"""With per-holding lookups off, no outbound request names a held fund or ticker (issue #30).

A fake HTTP client records every request. All PANs, funds and tickers are made up.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pytest
import zstandard as zstd

from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.historical_equity import sync_historical_equity_prices
from chavanni.core.feeds.historical_mf import sync_historical_mf_navs
from chavanni.core.settings import get_app_settings, set_app_settings

HELD_SCHEME = "987654"
HELD_ISIN = "INF000TEST01"
HELD_TICKER = "TESTCORP"


def _historical_db_zst() -> bytes:
    """A tiny stand-in for the captn3m0/historical-mf-data bulk archive."""
    raw = sqlite3.connect(":memory:")
    raw.execute("CREATE TABLE nav (scheme_code TEXT, date TEXT, nav REAL)")
    raw.execute("INSERT INTO nav VALUES (?, '2026-01-05', 12.5)", (HELD_SCHEME,))
    raw.execute("INSERT INTO nav VALUES ('111111', '2026-01-05', 99.0)")
    raw.commit()
    data = raw.serialize()
    raw.close()
    return zstd.ZstdCompressor().compress(bytes(data))


class Recorder:
    def __init__(self) -> None:
        self.urls: list[str] = []
        self._zst = _historical_db_zst()

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.urls.append(url)
        if "api.github.com" in url:
            return httpx.Response(
                200,
                json={"assets": [{"name": "funds.db.zst", "browser_download_url": "https://example.test/funds.db.zst"}]},
            )
        if url.endswith("funds.db.zst"):
            return httpx.Response(200, content=self._zst)
        if "mfapi.in" in url:
            return httpx.Response(200, json={"data": [{"date": "05-01-2026", "nav": "12.5"}]})
        if "finance.yahoo.com" in url:
            return httpx.Response(
                200,
                json={
                    "chart": {
                        "result": [
                            {"timestamp": [1767600000], "indicators": {"quote": [{"close": [101.5]}]}}
                        ]
                    }
                },
            )
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def _db(tmp_path: Path) -> sqlite3.Connection:
    db = tmp_path / "t.db"
    migrate(db)
    conn = connect_rw(db)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('AAAAA1111A', 'Test', 1, '2026-01-01')"
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
            " VALUES ('demat', 'TestBroker', 'TB1', 'AAAAA1111A', '2026-01-01')"
        ).lastrowid
        mf = conn.execute(
            "INSERT INTO instruments (kind, name, isin, amfi_code) VALUES ('mutual_fund', 'Test Fund', ?, ?)",
            (HELD_ISIN, HELD_SCHEME),
        ).lastrowid
        eq = conn.execute(
            "INSERT INTO instruments (kind, name, ticker, exchange, metadata) "
            "VALUES ('equity', 'Test Corp', ?, 'NSE', '{\"indian_listed\": true}')",
            (HELD_TICKER,),
        ).lastrowid
        for i, inst in enumerate((mf, eq)):
            conn.execute(
                """
                INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity,
                    price, amount, fees, source_kind, dedup_key, created_at)
                VALUES ('BUY', ?, ?, '2025-06-02', '10', '10', '100', '0', 'manual', ?, '2026-01-01')
                """,
                (acc, inst, f"k{i}"),
            )
    return conn


def _names_a_holding(url: str) -> bool:
    return any(s in url for s in (HELD_SCHEME, HELD_ISIN, HELD_TICKER))


def test_setting_defaults_on_and_is_boolean(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    assert get_app_settings(conn)["per_holding_lookups_enabled"] == "true"
    assert set_app_settings(conn, {"per_holding_lookups_enabled": "off"})["per_holding_lookups_enabled"] == "false"
    with pytest.raises(ValueError):
        set_app_settings(conn, {"per_holding_lookups_enabled": "maybe"})


def test_lookups_on_do_name_holdings(tmp_path: Path) -> None:
    """Control: with the setting on, the fake client does see per-holding requests."""
    conn = _db(tmp_path)
    rec = Recorder()
    with rec.client() as http:
        sync_historical_mf_navs(conn, http)
        sync_historical_equity_prices(conn, http)
    assert any(_names_a_holding(u) for u in rec.urls), rec.urls


def test_lookups_off_never_name_a_held_fund_or_ticker(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    set_app_settings(conn, {"per_holding_lookups_enabled": "false"})
    rec = Recorder()
    with rec.client() as http:
        mf = sync_historical_mf_navs(conn, http)
        eq = sync_historical_equity_prices(conn, http)
    assert rec.urls, "the bulk archive should still be fetched"
    assert not any(_names_a_holding(u) for u in rec.urls), rec.urls
    assert not any("mfapi.in" in u or "yahoo" in u for u in rec.urls), rec.urls
    # Fund NAVs still come from the bulk archive; equity history is skipped and says why.
    assert mf["prices_upserted"] >= 1
    assert eq["synced_instruments"] == 0
    assert "per_holding_lookups_enabled" in str(eq.get("skipped", ""))
    price_sources = {r[0] for r in conn.execute("SELECT DISTINCT source FROM prices")}
    assert price_sources == {"historical_mf_db"}


def test_sync_all_with_lookups_off_sends_nothing_naming_a_holding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduled `sync-all` job goes through the same feed functions with their default clients."""
    from chavanni.core import jobs
    from chavanni.core.config import Config

    conn = _db(tmp_path)
    set_app_settings(conn, {"per_holding_lookups_enabled": "false"})
    rec = Recorder()
    real_client = httpx.Client

    def fake_client(*args, **kwargs):  # noqa: ANN002, ANN003
        kwargs.pop("transport", None)
        return real_client(*args, transport=httpx.MockTransport(rec.handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)
    # The daily bulk feeds (AMFI NAVAll, NSE bhavcopy) need real files; they never name a holding.
    monkeypatch.setattr(jobs, "sync_amfi_nav", lambda _conn: {})
    monkeypatch.setattr(jobs, "sync_nse_bhavcopy", lambda _conn: {})
    jobs._sync_all(conn, Config.load(data_dir=tmp_path / "d", config_dir=tmp_path / "c"))
    assert rec.urls
    assert not any(_names_a_holding(u) for u in rec.urls), rec.urls
