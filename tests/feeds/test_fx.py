"""Exchange-rate feed: maths, privacy of requests, fallback, sanity checks and visibility."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from chavanni.core import jobs
from chavanni.core.alert_rules import evaluate_alert_rules
from chavanni.core.analytics.data_health import _feed_facts
from chavanni.core.clock import IST
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds import fx
from chavanni.core.feeds.immediate import instruments_needing_prices, refresh_instruments
from chavanni.core.fx import ECB_CURRENCIES, FOREIGN_CURRENCIES, GULF_CURRENCIES
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.scope import instruments_that_matter
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

TODAY = date(2026, 12, 23)


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fx, "today_ist", lambda: TODAY)


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    config = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    config.ensure_dirs()
    migrate(config.db_path)
    return config


@pytest.fixture
def conn(cfg: Config) -> Iterator:
    connection = connect_rw(cfg.db_path)
    yield connection
    connection.close()


def _add_deposit(conn, currency: str = "USD") -> int:
    with write_tx(conn):
        account = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, created_at) "
            "VALUES ('bank', 'Test Bank', ?, '2026-01-01')",
            (f"FX-{currency}",),
        ).lastrowid
        instrument = conn.execute(
            "INSERT INTO instruments (kind, name, currency) VALUES ('fixed_deposit', ?, ?)",
            (f"{currency} deposit", currency),
        ).lastrowid
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
            "price, amount, currency, source_kind, dedup_key, created_at) "
            "VALUES ('CONTRIBUTION', ?, ?, '2026-01-05', '1', '1', '1000', ?, 'manual', ?, '2026-01-05')",
            (account, instrument, currency, f"fx-{currency}"),
        )
    return int(instrument)


class Feeds:
    """Mock Frankfurter and Yahoo. Rates are per date; `down` names the failing services."""

    def __init__(self, days: tuple[str, ...] = ("2026-12-21", "2026-12-22")) -> None:
        self.ecb = {
            d: {"INR": 99, "USD": 1.1, "GBP": 0.9, "JPY": 165, "AUD": 1.65, "CAD": 1.5,
                "SGD": 1.4, "CHF": 0.93}
            for d in days
        }
        self.gulf = {
            d: {"INR": 90, "AED": 3.6, "SAR": 3.75, "QAR": 3.64, "KWD": 0.3, "OMR": 0.384,
                "BHD": 0.376}
            for d in days
        }
        self.yahoo: dict[str, dict[str, float | None]] = {}
        self.down: set[str] = set()
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.urls.append(url)
        if "/v1/" in url:
            if "ecb" in self.down:
                return httpx.Response(503)
            return httpx.Response(200, text=json.dumps({"base": "EUR", "rates": self.ecb}))
        if "/v2/rates" in url:
            if "gulf" in self.down:
                return httpx.Response(503)
            rows = [
                {"date": d, "base": "USD", "quote": q, "rate": r}
                for d, rates in self.gulf.items()
                for q, r in rates.items()
            ]
            return httpx.Response(200, text=json.dumps(rows))
        currency = request.url.path.rsplit("/", 1)[-1][:3]
        series = self.yahoo.get(currency)
        if "yahoo" in self.down or not series:
            return httpx.Response(429)
        stamps = [int(datetime.fromisoformat(d).replace(hour=12, tzinfo=IST).timestamp()) for d in series]
        result = {"timestamp": stamps, "indicators": {"quote": [{"close": list(series.values())}]}}
        return httpx.Response(200, text=json.dumps({"chart": {"result": [result]}}))

    def sync(self, conn) -> dict:
        with httpx.Client(transport=httpx.MockTransport(self)) as http:
            return fx.sync_fx_rates(conn, http=http)


def _rates(conn, currency: str) -> dict[str, tuple[Decimal, str]]:
    rows = conn.execute(
        "SELECT p.as_of, p.price, p.source FROM prices p JOIN instruments i ON i.id = p.instrument_id "
        "WHERE i.kind = 'fx_rate' AND i.ticker = ? ORDER BY p.as_of",
        (f"{currency}INR",),
    ).fetchall()
    assert len({r["as_of"] for r in rows}) == len(rows)
    return {r["as_of"]: (Decimal(r["price"]), r["source"]) for r in rows}


def test_cross_rates_for_both_groups(conn) -> None:
    _add_deposit(conn)
    res = Feeds().sync(conn)
    assert res["data_date"] == "2026-12-22"
    assert res["prices_upserted"] == 2 * len(FOREIGN_CURRENCIES)
    assert _rates(conn, "USD")["2026-12-22"] == (Decimal("90.000000"), "frankfurter_ecb")
    assert _rates(conn, "EUR")["2026-12-22"][0] == Decimal("99")
    assert _rates(conn, "JPY")["2026-12-22"][0] == Decimal("0.6")
    assert _rates(conn, "AED")["2026-12-22"] == (Decimal("25.000000"), "frankfurter_blended")
    assert _rates(conn, "KWD")["2026-12-22"][0] == Decimal("300")


def test_only_held_currencies_are_loaded(conn) -> None:
    _add_deposit(conn, "KWD")
    Feeds().sync(conn)
    loaded = instruments_that_matter(conn).priced
    tickers = {r["ticker"] for r in conn.execute("SELECT id, ticker FROM instruments WHERE kind = 'fx_rate'")
               if r["id"] in loaded}
    assert tickers == {"KWDINR"}


def test_no_foreign_deposit_means_no_request_and_no_warning(conn, cfg: Config) -> None:
    _add_deposit(conn, "INR")
    feeds = Feeds()
    res = feeds.sync(conn)
    assert res["skipped"] is True and feeds.urls == []
    facts, _ = _feed_facts(conn, limits={"amfi_nav": 3, "nse_bhavcopy": 4}, today=TODAY, pan_id=None)
    assert "sync-fx" not in {f["job_name"] for f in facts}
    evaluate_alert_rules(conn, cfg)
    assert not conn.execute("SELECT 1 FROM alerts WHERE dedup_key LIKE '%sync-fx%'").fetchone()


def test_stale_rates_are_reported_and_alerted_for_a_foreign_deposit(conn, cfg: Config) -> None:
    _add_deposit(conn)
    Feeds(days=("2026-11-02",)).sync(conn)
    facts, _ = _feed_facts(conn, limits={"amfi_nav": 3, "nse_bhavcopy": 4}, today=TODAY, pan_id=None)
    feed = next(f for f in facts if f["job_name"] == "sync-fx")
    assert (feed["data_date"], feed["stale"]) == ("2026-11-02", True)
    evaluate_alert_rules(conn, cfg)
    assert conn.execute("SELECT 1 FROM alerts WHERE dedup_key LIKE '%sync-fx%'").fetchone()


def test_requests_do_not_vary_with_the_held_currency(tmp_path: Path) -> None:
    seen = []
    for currency in ("USD", "OMR"):
        path = tmp_path / f"{currency}.db"
        migrate(path)
        db = connect_rw(path)
        _add_deposit(db, currency)
        feeds = Feeds()
        feeds.down = {"gulf"}
        feeds.sync(db)
        db.close()
        seen.append(feeds.urls)
    assert seen[0] == seen[1]
    assert sum("finance.yahoo" in u for u in seen[0]) == len(GULF_CURRENCIES)


def test_backfill_then_incremental_fetch_from_an_overlap(conn) -> None:
    _add_deposit(conn)
    feeds = Feeds()
    feeds.sync(conn)
    assert all("2010-01-01" in u for u in feeds.urls)
    feeds.urls.clear()
    feeds.sync(conn)
    assert len(feeds.urls) == 2
    assert "/v1/2026-12-12.." in feeds.urls[0] and "from=2026-12-12" in feeds.urls[1]


def test_spikes_and_bad_values_dropped_but_persistent_move_kept(conn) -> None:
    _add_deposit(conn)
    days = ("2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22")
    feeds = Feeds(days=days)
    feeds.gulf["2026-12-17"]["INR"] = 16830  # spike
    feeds.gulf["2026-12-22"]["INR"] = 200  # unconfirmed last observation
    for day in days[2:]:
        feeds.ecb[day]["INR"] = 140  # a real move that stays
    feeds.ecb["2026-12-30"] = dict(feeds.ecb["2026-12-22"])  # future
    res = feeds.sync(conn)
    assert list(_rates(conn, "AED")) == ["2026-12-16", "2026-12-18", "2026-12-21"]
    assert list(_rates(conn, "EUR")) == list(days)
    assert res["rejected"] == 2 * len(GULF_CURRENCIES) + len(ECB_CURRENCIES)


def test_yahoo_fills_a_failed_group_until_the_primary_returns(conn) -> None:
    _add_deposit(conn)
    feeds = Feeds()
    feeds.down = {"gulf"}
    feeds.yahoo = {c: {"2026-12-18": None, "2026-12-21": 25.0, "2026-12-22": 25.1} for c in GULF_CURRENCIES}
    res = feeds.sync(conn)
    assert "frankfurter_blended" in res["errors"]
    assert _rates(conn, "USD")["2026-12-22"][1] == "frankfurter_ecb"
    assert {s for _, s in _rates(conn, "AED").values()} == {"yahoo_fx"}
    assert list(_rates(conn, "AED")) == ["2026-12-21", "2026-12-22"]

    feeds.down = set()
    feeds.sync(conn)
    assert {s for _, s in _rates(conn, "AED").values()} == {"frankfurter_blended"}


def test_stale_primary_is_extended_but_never_shadowed_by_yahoo(conn) -> None:
    _add_deposit(conn)
    feeds = Feeds(days=("2026-12-15",))
    feeds.yahoo = {"USD": {"2026-12-15": 80.0, "2026-12-16": 90.5, "2026-12-17": 110.0, "2026-12-18": 91.0}}
    res = feeds.sync(conn)
    assert _rates(conn, "USD") == {
        "2026-12-15": (Decimal("90.000000"), "frankfurter_ecb"),
        "2026-12-16": (Decimal("90.500000"), "yahoo_fx"),
        "2026-12-18": (Decimal("91.000000"), "yahoo_fx"),
    }
    assert res["rejected"] == 1


def test_total_failure_raises_and_keeps_stored_rates(conn) -> None:
    _add_deposit(conn)
    feeds = Feeds()
    feeds.sync(conn)
    feeds.down = {"ecb", "gulf", "yahoo"}
    with pytest.raises(httpx.HTTPStatusError):
        feeds.sync(conn)
    assert len(_rates(conn, "USD")) == 2


def test_job_is_registered_and_immediate_refresh_fetches_once(conn, cfg: Config) -> None:
    deposit = _add_deposit(conn)
    assert "sync-fx" in jobs.JOBS and instruments_needing_prices(conn) == [deposit]
    feeds = Feeds()
    with httpx.Client(transport=httpx.MockTransport(feeds)) as http:
        refresh_instruments(conn, cfg, [deposit], http=http)
    assert jobs.latest_feed_data_date(conn, "sync-fx") == TODAY - timedelta(days=1)
    assert jobs.latest_feed_check(conn, "sync-fx").last_checked_at
    assert instruments_needing_prices(conn) == []


def test_rates_are_archived_and_hidden_from_search(
    conn, cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A hand-inserted deposit has no FD terms for the archive check, so sync without one.
    monkeypatch.setattr(fx, "has_foreign_deposit", lambda _conn: True)
    Feeds().sync(conn)
    ids = {r[0] for r in conn.execute("SELECT id FROM instruments WHERE kind = 'fx_rate'")}
    assert len(ids) == len(FOREIGN_CURRENCIES) and not ids & instruments_that_matter(conn).priced

    session = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), session.session_id)
    hits = client.get("/api/instruments/search?q=INR")
    assert hits.status_code == 200 and hits.json() == []

    archive = export_ledger_archive(conn)
    path = tmp_path / "restored.db"
    migrate(path)
    restored = connect_rw(path)
    commit_import(restored, cfg, preview_import(restored, archive, "ledger.zip"), archive)
    assert _rates(restored, "USD") == _rates(conn, "USD")
    restored.close()
