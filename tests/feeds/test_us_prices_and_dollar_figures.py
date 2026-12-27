"""Tests for US Yahoo prices, manual price entry, dollar holding figures, and gain split (#332)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from tests.support.app import client_for as _client

from chavanni.core import clock
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.overview import compute_overview
from chavanni.core.analytics.returns import (
    day_change_summary,
    portfolio_totals,
    returns_left_out,
    twr_and_series,
)
from chavanni.core.config import Config
from chavanni.core.data_mode import ensure_sample_database
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.extensions.views import build_plugin_views
from chavanni.core.feeds.historical_equity import (
    US_PRICE_SOURCE,
    HistoryUnavailableError,
    _parse_yahoo_us_chart,
    sync_us_equity_prices,
    yahoo_us_symbol,
)
from chavanni.core.feeds.immediate import refresh_missing_prices
from chavanni.core.jobs import AllSyncsFailed, _sync_all
from chavanni.core.ledger.corporate_actions import (
    create_action,
    delete_action,
    edit_action,
    parse_draft,
)
from chavanni.core.ledger.engine import (
    compute_holdings,
    foreign_holding_breakdowns,
    load_ledger,
    price_on_status,
    replay_lots,
)
from chavanni.core.ledger.quality import (
    COST_UNKNOWN,
    FX_RATE_MISSING,
    PRICE_MISSING,
    PRICE_STALE,
    UNRECORDED_US_SPLIT,
    holding_quality,
    returns_quality,
)
from chavanni.core.seed_demo import refresh_sample_us_data
from chavanni.core.settings import set_app_settings
from chavanni.core.tax.foreign_assets import foreign_assets_worksheet
from chavanni.core.tax.residency import set_tax_residency
from chavanni.core.us_market_days import is_us_trading_day
from chavanni.mcp.server import TokenScope, create_ext_read_service

PAN_A = "ABCDE1234F"
PAN_B = "FGHIJ5678K"
ET = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")


def _make_env(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Me', 1, '2026-01-01')",
            (PAN_A,),
        )
    return cfg, conn


def _add_fx(conn, as_of: str, rate: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO fx_rates (base, quote, as_of, source, rate) "
        "VALUES ('USD', 'INR', ?, 'manual', ?)",
        (as_of, rate),
    )


def _add_us_holding(
    conn,
    *,
    ticker: str = "AAPL",
    isin: str = "US0378331005",
    name: str = "Apple Inc",
    trades: list[tuple[str, str, str, str, str]] = (
        ("BUY", "2026-01-15", "10", "180.00", "1800.00"),
    ),
) -> tuple[int, int]:
    acc_id = int(
        conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
            "VALUES ('broker', 'IBKR', ?, ?, 'active', '2026-01-01')",
            (f"IB-{ticker}", PAN_A),
        ).lastrowid
    )
    inst_id = int(
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES ('equity', ?, ?, 'NASDAQ', ?, 'USD', '{}')",
            (isin, ticker, name),
        ).lastrowid
    )
    for i, (etype, d, qty, px, amt) in enumerate(trades, start=1):
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '0', 'USD', 'manual', ?, 0, '{}', '2026-01-01')
            """,
            (etype, acc_id, inst_id, d, d, qty, px, amt, f"t-{ticker}-{i}"),
        )
    return acc_id, inst_id


def _yahoo_payload(
    bars: list[tuple[datetime, float | None]],
    *,
    currency: str = "USD",
    tz_name: str = "America/New_York",
    regular_start: datetime | None = None,
    regular_end: datetime | None = None,
    splits: dict[str, dict] | None = None,
) -> dict:
    meta: dict = {
        "currency": currency,
        "exchangeTimezoneName": tz_name,
    }
    if regular_start is not None and regular_end is not None:
        meta["currentTradingPeriod"] = {
            "regular": {
                "start": int(regular_start.timestamp()),
                "end": int(regular_end.timestamp()),
            }
        }
    entry: dict = {
        "meta": meta,
        "timestamp": [int(dt.timestamp()) for dt, _ in bars],
        "indicators": {"quote": [{"close": [px for _, px in bars]}]},
    }
    if splits:
        entry["events"] = {"splits": splits}
    return {"chart": {"result": [entry]}}


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_yahoo_us_session_close_half_day_timezone_dedup_and_currency() -> None:
    """21:00 IST skips open US session; half-day respects regular.end; currency mismatch refused."""
    assert yahoo_us_symbol("BRK.B") == "BRK-B"
    assert yahoo_us_symbol("BRK B") == "BRK-B"
    assert yahoo_us_symbol("BRK/B") == "BRK-B"
    assert yahoo_us_symbol("AAPL") == "AAPL"
    assert yahoo_us_symbol("../bad") is None

    # 2026-06-16 21:00 IST = 2026-06-16 11:30 EDT (US session open from 09:30 to 16:00 EDT).
    # Note 16:00 EDT on 2026-06-15 is 01:30 IST on 2026-06-16 — must still be dated 2026-06-15!
    now_21_ist = datetime(2026, 6, 16, 21, 0, tzinfo=IST).astimezone(UTC)
    payload = _yahoo_payload(
        [
            (datetime(2026, 6, 12, 16, 0, tzinfo=ET), 200.00),
            (datetime(2026, 6, 15, 16, 0, tzinfo=ET), 205.00),
            # Duplicate timestamp on the same date must not set prev_close to itself.
            (datetime(2026, 6, 15, 16, 0, 5, tzinfo=ET), 205.50),
            # Intraday bar on open session 2026-06-16 must be skipped!
            (datetime(2026, 6, 16, 11, 25, tzinfo=ET), 210.00),
        ],
        regular_start=datetime(2026, 6, 16, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 6, 16, 16, 0, tzinfo=ET),
    )
    rows, splits, err = _parse_yahoo_us_chart(payload, {}, now_utc=now_21_ist)
    assert err is None
    assert splits == {}
    assert [d for d, _, _ in rows] == [date(2026, 6, 12), date(2026, 6, 15)]
    assert rows[-1] == (date(2026, 6, 15), Decimal("205.50"), Decimal("200.00"))

    # Half day (24 Dec 2026 closes at 13:00 EST): skipped at 12:30 EST, kept at 13:05 EST.
    half_payload = _yahoo_payload(
        [
            (datetime(2026, 12, 23, 16, 0, tzinfo=ET), 220.00),
            (datetime(2026, 12, 24, 13, 0, tzinfo=ET), 222.00),
        ],
        regular_start=datetime(2026, 12, 24, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 12, 24, 13, 0, tzinfo=ET),
    )
    before_close = datetime(2026, 12, 24, 12, 30, tzinfo=ET).astimezone(UTC)
    after_close = datetime(2026, 12, 24, 13, 5, tzinfo=ET).astimezone(UTC)
    rows_before, _, _ = _parse_yahoo_us_chart(half_payload, {}, now_utc=before_close)
    rows_after, _, _ = _parse_yahoo_us_chart(half_payload, {}, now_utc=after_close)
    assert [d for d, _, _ in rows_before] == [date(2026, 12, 23)]
    assert [d for d, _, _ in rows_after] == [date(2026, 12, 23), date(2026, 12, 24)]

    # Null bar between two closes leaves prev_close=None on the next bar.
    gap_payload = _yahoo_payload(
        [
            (datetime(2026, 6, 12, 16, 0, tzinfo=ET), 200.00),
            (datetime(2026, 6, 15, 16, 0, tzinfo=ET), None),
            (datetime(2026, 6, 16, 16, 0, tzinfo=ET), 208.00),
        ],
        regular_start=datetime(2026, 6, 16, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 6, 16, 16, 0, tzinfo=ET),
    )
    rows_gap, _, _ = _parse_yahoo_us_chart(
        gap_payload, {}, now_utc=datetime(2026, 6, 17, 1, 0, tzinfo=UTC)
    )
    assert rows_gap == [
        (date(2026, 6, 12), Decimal("200.00"), None),
        (date(2026, 6, 16), Decimal("208.00"), None),
    ]

    # Currency mismatch refuses all bars.
    bad_ccy_payload = _yahoo_payload(
        [(datetime(2026, 6, 15, 16, 0, tzinfo=ET), 1500.00)],
        currency="INR",
        regular_start=datetime(2026, 6, 15, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 6, 15, 16, 0, tzinfo=ET),
    )
    rows_bad, _, err_bad = _parse_yahoo_us_chart(
        bad_ccy_payload, {}, now_utc=datetime(2026, 6, 16, 1, 0, tzinfo=UTC)
    )
    assert rows_bad == []
    assert err_bad is not None and "INR" in err_bad


def test_unrecorded_us_split_withheld_then_recorded_and_spinoff_demerger_explained(
    tmp_path: Path,
) -> None:
    """Unrecorded 10:1 US split withholds post-split prices and warns; recording split/demerger fixes it."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2026-01-15", "85.00")
        _add_fx(conn, "2026-06-15", "86.00")
        _, inst_id = _add_us_holding(
            conn,
            ticker="NVDA",
            isin="US67066G1040",
            name="NVIDIA Corp",
            trades=[("BUY", "2026-01-15", "10", "1200.00", "12000.00")],
        )

    split_ts = int(datetime(2026, 6, 10, 9, 30, tzinfo=ET).timestamp())
    # Yahoo returns split-adjusted pre-split closes (120.00) and post-split close (121.00).
    payload = _yahoo_payload(
        [
            (datetime(2026, 1, 15, 16, 0, tzinfo=ET), 120.00),
            (datetime(2026, 6, 9, 16, 0, tzinfo=ET), 120.50),
            (datetime(2026, 6, 10, 16, 0, tzinfo=ET), 121.00),
        ],
        regular_start=datetime(2026, 6, 10, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 6, 10, 16, 0, tzinfo=ET),
        splits={"s1": {"date": split_ts, "numerator": 10, "denominator": 1}},
    )
    now_after = datetime(2026, 6, 11, 2, 0, tzinfo=UTC)

    with _mock_client(lambda req: httpx.Response(200, json=payload)) as http:
        res1 = sync_us_equity_prices(conn, http=http, as_of=date(2026, 6, 15), now_utc=now_after)
    assert res1["synced_instruments"] == 1
    stored_dates = [
        r[0]
        for r in conn.execute(
            "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
            (inst_id, US_PRICE_SOURCE),
        )
    ]
    # Post-split price on 2026-06-10 is withheld while split is unrecorded!
    assert stored_dates == ["2026-01-15", "2026-06-09"]

    ledger1 = load_ledger(conn, as_of=date(2026, 6, 15))
    h1 = compute_holdings(ledger1)[0]
    q1 = holding_quality(ledger1, h1)
    assert any(r.code == UNRECORDED_US_SPLIT and "2026-06-10" in (r.detail or "") for r in q1.reasons)

    # Record the 10:1 split and re-sync -> 2026-06-10 is now saved and warning clears!
    with write_tx(conn):
        create_action(
            conn,
            parse_draft(
                instrument_id=inst_id,
                action_kind="SPLIT",
                ex_date="2026-06-10",
                ratio_num="10",
                ratio_den="1",
            ),
        )
    with _mock_client(lambda req: httpx.Response(200, json=payload)) as http:
        sync_us_equity_prices(conn, http=http, as_of=date(2026, 6, 15), now_utc=now_after)
    stored_dates2 = [
        r[0]
        for r in conn.execute(
            "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
            (inst_id, US_PRICE_SOURCE),
        )
    ]
    assert stored_dates2 == ["2026-01-15", "2026-06-09", "2026-06-10"]
    ledger2 = load_ledger(conn, as_of=date(2026, 6, 15))
    h2 = compute_holdings(ledger2)[0]
    q2 = holding_quality(ledger2, h2)
    assert not any(r.code == UNRECORDED_US_SPLIT for r in q2.reasons)

    # Spin-off with a recorded DEMERGER on Yahoo's split date is also accepted (not withheld).
    with write_tx(conn):
        _, ge_id = _add_us_holding(
            conn,
            ticker="GE",
            isin="US3696043013",
            name="GE Aerospace",
            trades=[("BUY", "2026-01-15", "10", "160.00", "1600.00")],
        )
        create_action(
            conn,
            parse_draft(
                instrument_id=ge_id,
                action_kind="DEMERGER",
                ex_date="2026-04-02",
                ratio_num="1",
                ratio_den="4",
                new_isin="US36828A1016",
                new_name="GE Vernova",
                retained_cost_pct="80",
                new_cost_pct="20",
            ),
        )
    spinoff_ts = int(datetime(2026, 4, 2, 9, 30, tzinfo=ET).timestamp())
    ge_payload = _yahoo_payload(
        [
            (datetime(2026, 1, 15, 16, 0, tzinfo=ET), 127.69),
            (datetime(2026, 4, 2, 16, 0, tzinfo=ET), 140.00),
        ],
        regular_start=datetime(2026, 4, 2, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 4, 2, 16, 0, tzinfo=ET),
        splits={"sp": {"date": spinoff_ts, "numerator": 1253, "denominator": 1000}},
    )
    with _mock_client(lambda req: httpx.Response(200, json=ge_payload)) as http:
        sync_us_equity_prices(
            conn, http=http, as_of=date(2026, 6, 15), now_utc=now_after, instrument_ids=[ge_id]
        )
    ge_dates = [
        r[0]
        for r in conn.execute(
            "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
            (ge_id, US_PRICE_SOURCE),
        )
    ]
    assert "2026-04-02" in ge_dates
    conn.close()


def test_lookups_off_makes_zero_requests_and_sold_out_us_share_not_polled_daily(
    tmp_path: Path,
) -> None:
    """With lookups off, zero requests are made; sold-out shares aren't polled daily."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _, aapl_id = _add_us_holding(conn)
    set_app_settings(
        conn,
        {"per_holding_lookups_enabled": "false", "sched_sync_fx_rates_enabled": "false"},
    )

    calls: list[str] = []

    def _boom(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        raise AssertionError(f"Unexpected network request: {req.url}")

    with _mock_client(_boom) as http:
        res = sync_us_equity_prices(conn, http=http)
        assert res.get("skipped") is True
        imm = refresh_missing_prices(conn, cfg, http=http)
        assert "sync_us_prices" not in imm["results"]
    assert calls == []

    # Quality for missing US price when lookups are off links directly to fix=price.
    ledger = load_ledger(conn, as_of=date(2026, 6, 15))
    hq = holding_quality(ledger, compute_holdings(ledger)[0])
    miss = next(r for r in hq.reasons if r.code == PRICE_MISSING)
    assert miss.link_path == f"/holdings?instrument={aapl_id}&fix=price"

    # With lookups on, an all-500 response raises HistoryUnavailableError so scheduler retries.
    set_app_settings(conn, {"per_holding_lookups_enabled": "true"})
    with _mock_client(lambda req: httpx.Response(500)) as http:
        with pytest.raises(HistoryUnavailableError):
            sync_us_equity_prices(conn, http=http, as_of=date(2026, 6, 15))

    # Offline _sync_all with lookups off omits sync_us_prices and still raises AllSyncsFailed.
    set_app_settings(
        conn,
        {"per_holding_lookups_enabled": "false", "sched_sync_fx_rates_enabled": "false"},
    )
    with pytest.raises(AllSyncsFailed) as exc_info:
        _sync_all(conn, cfg)
    assert "sync_us_prices" not in exc_info.value.partial_summary

    # Sold-out US share with prices up to sale date is never queried again on daily sync.
    set_app_settings(conn, {"per_holding_lookups_enabled": "true"})
    with write_tx(conn):
        acc_id = int(conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()[0])
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('SELL', ?, ?, '2026-01-20', '2026-01-20', '10', '190', '1900', '0',
                      'USD', 'manual', 'sell-aapl-1', 0, '{}', '2026-01-20')
            """,
            (acc_id, aapl_id),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
            "VALUES (?, '2026-01-15', 'yahoo_us', '180', NULL, 'USD'), "
            "(?, '2026-01-20', 'yahoo_us', '190', '180', 'USD')",
            (aapl_id, aapl_id),
        )
    with _mock_client(_boom) as http:
        res_sold = sync_us_equity_prices(conn, http=http, as_of=date(2026, 6, 15))
    assert res_sold.get("skipped") is True
    assert calls == []
    conn.close()


def test_foreign_day_change_gain_split_manual_price_mcp_parity_and_plugin_views(
    tmp_path: Path,
) -> None:
    """Session-matched day change, share+FX gain split, manual price PUT/DELETE, MCP parity, plugin INR."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        # Two buys at different FX rates: 10 @ $100 (fx 80 -> ₹80,000) + 10 @ $120 (fx 85 -> ₹1,02,000).
        # Total USD cost = $2,200; total INR cost = ₹1,82,000.
        _add_fx(conn, "2025-01-10", "80.00")
        _add_fx(conn, "2025-06-10", "85.00")
        _add_fx(conn, "2026-06-12", "86.00")
        _add_fx(conn, "2026-06-15", "88.00")
        _add_fx(conn, "2026-06-16", "90.00")
        _, aapl_id = _add_us_holding(
            conn,
            trades=[
                ("BUY", "2025-01-10", "10", "100.00", "1000.00"),
                ("BUY", "2025-06-10", "10", "120.00", "1200.00"),
            ],
        )
        # Yahoo US closes: Fri 2026-06-12 ($140) and Mon 2026-06-15 ($150, prev_close=$140).
        # Also insert a weekend manual price on Sat 2026-06-13? No, test normal Monday first,
        # then test manual price override on 2026-06-15!
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) VALUES "
            "(?, '2026-06-12', 'yahoo_us', '140.00', '138.00', 'USD'), "
            "(?, '2026-06-15', 'yahoo_us', '150.00', '140.00', 'USD')",
            (aapl_id, aapl_id),
        )

    # Evaluate on 2026-06-16 (fx=90.00) while latest US close is 2026-06-15 ($150, fx=88.00; prev $140, fx=86.00):
    # - Valuation uses today's rate (90): market_value = 20 * 150 * 90 = ₹2,70,000.
    # - Total INR gain = 2,70,000 - 1,82,000 = ₹88,000.
    # - Share-price gain = (3,000 - 2,200) * 90 = ₹72,000.
    # - FX gain = 2,200 * 90 - 1,82,000 = ₹16,000 (72,000 + 16,000 == 88,000!).
    # - Session day change uses session FX: (150 * 88 - 140 * 86) * 20 = (13200 - 12040) * 20 = ₹23,200!
    book = load_ledger(conn, as_of=date(2026, 6, 16), basis="book")
    native = load_ledger(conn, as_of=date(2026, 6, 16), basis="native")
    book_hs = compute_holdings(book)
    bds = foreign_holding_breakdowns(book, native, book_hs)
    h = book_hs[0]
    bd = bds[aapl_id]

    assert h.market_value == Decimal("270000.00")
    assert h.cost_basis == Decimal("182000.00")
    assert h.unrealized_gain == Decimal("88000.00")
    assert bd.native_market_value == Decimal("3000.00")
    assert bd.native_cost_basis == Decimal("2200.00")
    assert bd.native_unrealized_gain == Decimal("800.00")
    assert bd.share_gain_inr == Decimal("72000.00")
    assert bd.fx_gain_inr == Decimal("16000.00")
    assert bd.share_gain_inr + bd.fx_gain_inr == Decimal("88000.00")
    assert h.day_change == Decimal("23200.00")
    assert bd.native_day_change == Decimal("200.00")

    # day_change_summary aggregates book-basis USD holdings without tripping the native guard.
    dc = day_change_summary(book_hs)
    assert dc.change == Decimal("23200.00")
    assert dc.holdings_count == 1

    # Plugin views promise INR (never raw USD).
    pviews = build_plugin_views(conn, ("holdings", "overview"), as_of=date(2026, 6, 16))
    assert pviews["holdings"]["currency"] == "INR"
    assert Decimal(pviews["holdings"]["items"][0]["market_value"]) == Decimal("270000.00")

    # Web API and MCP return identical split figures & native USD amounts.
    svc = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    mcp_row = svc.get_holdings(as_of="2026-06-16")["rows"][0]
    assert mcp_row["currency"] == "USD"
    assert mcp_row["native_market_value"] == "3000.00"
    assert mcp_row["share_gain_inr"] == "72000.00"
    assert mcp_row["fx_gain_inr"] == "16000.00"
    assert mcp_row["day_change"] == "23200.00"

    with _client(cfg, conn) as client:
        # Search returns USD currency and USD price (never INR).
        sr = client.get("/api/instruments/search?q=AAPL")
        assert sr.status_code == 200
        aapl_sr = next(item for item in sr.json() if item["id"] == aapl_id)
        assert aapl_sr["currency"] == "USD"
        assert Decimal(aapl_sr["latest_price"]) == Decimal("150.00")

        # Manual price PUT overrides yahoo_us on the same date (rank 4), clearing day_change.
        r_put = client.put(
            f"/api/instruments/{aapl_id}/price",
            json={"as_of": "2026-06-15", "price": "155.25"},
            headers={"Origin": "https://localhost"},
        )
        assert r_put.status_code == 200
        assert r_put.json()["currency"] == "USD"
        assert r_put.json()["source"] == "manual"

        book_after = load_ledger(conn, as_of=date(2026, 6, 16), basis="book")
        h_manual = compute_holdings(book_after)[0]
        assert h_manual.price_source == "manual"
        assert h_manual.latest_price == Decimal("155.25") * Decimal("90.00")
        assert h_manual.day_change is None  # manual price has no prev_close

        # DELETE manual price restores yahoo_us.
        r_del = client.delete(
            f"/api/instruments/{aapl_id}/price?as_of=2026-06-15",
            headers={"Origin": "https://localhost"},
        )
        assert r_del.status_code == 200 and r_del.json()["deleted"] is True
        book_restored = load_ledger(conn, as_of=date(2026, 6, 16), basis="book")
        assert compute_holdings(book_restored)[0].price_source == "yahoo_us"

        # Stale price with lookups off links to fix=price.
        set_app_settings(
        conn,
        {"per_holding_lookups_enabled": "false", "sched_sync_fx_rates_enabled": "false"},
    )
        stale_ledger = load_ledger(conn, as_of=date(2026, 6, 30), basis="book")
        stale_q = holding_quality(stale_ledger, compute_holdings(stale_ledger)[0])
        stale_r = next(r for r in stale_q.reasons if r.code == PRICE_STALE)
        assert stale_r.link_path == f"/holdings?instrument={aapl_id}&fix=price"
    conn.close()


def test_token_limited_to_one_person_gets_only_their_dollar_figures(tmp_path: Path) -> None:
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2026-01-15", "90.00")
        _add_fx(conn, "2026-01-16", "90.00")
        _, aapl_id = _add_us_holding(conn)
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, '2026-01-16', 'yahoo_us', '200', 'USD')",
            (aapl_id,),
        )
        # Another person in the family owns 500 of the same share.
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES ('FGHIJ5678K', 'Parent', 0, '2026-01-01')"
        )
        acc_b = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
            "VALUES ('broker', 'IBKR', 'IB-B', 'FGHIJ5678K', 'active', '2026-01-01')"
        ).lastrowid
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
            "price, amount, fees, currency, source_kind, dedup_key, created_at) VALUES ('BUY', ?, ?, "
            "'2026-01-15', '500', '180', '90000', '0', 'USD', 'manual', 't-b', '2026-01-01')",
            (acc_b, aapl_id),
        )
    pan_id = conn.execute("SELECT pan_id FROM pans WHERE pan = ?", (PAN_A,)).fetchone()["pan_id"]
    conn.close()

    svc = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=(pan_id,)))
    row = svc.get_holdings(as_of="2026-01-16")["rows"][0]
    assert row["units"] == "10.0000"
    assert row["native_cost_basis"] == "1800.00"
    assert row["native_market_value"] == "2000.00"
    assert row["native_unrealized_gain"] == "200.00"
    assert (row["share_gain_inr"], row["fx_gain_inr"]) == ("18000.00", "0.00")


def test_sample_mode_includes_us_share_and_reopen_tops_up_rates(tmp_path: Path) -> None:
    """Sample Data includes a USD share with prices & rates, clean Data Health, and tops up later."""
    real_cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    sample_cfg = ensure_sample_database(real_cfg, fresh=True)
    conn = connect_rw(sample_cfg.db_path)
    try:
        ledger = load_ledger(conn)
        hs = compute_holdings(ledger)
        usd_hs = [
            h
            for h in hs
            if (inst := ledger.instruments.get(h.instrument_id)) is not None
            and inst.currency == "USD"
        ]
        assert len(usd_hs) == 3
        assert {h.ticker for h in usd_hs} == {"AAPL", "MSFT", "CSCO"}
        for h in usd_hs:
            assert h.market_value is not None and h.market_value > Decimal("0")
            assert h.day_change is not None
        h = next(item for item in usd_hs if item.ticker == "AAPL")
        health = build_data_health(ledger, conn, sample_cfg)
        us_feed = next(f for f in health["feeds"] if f["job_name"] == "sync-us-prices")
        assert us_feed["stale"] is False

        # Reopening 30 days in the future tops up sample US prices and FX rates without drifting cost.
        orig_cost = h.cost_basis
        future_day = date(2027, 2, 15)
        refresh_sample_us_data(conn, today=future_day)
        future_ledger = load_ledger(conn, as_of=future_day)
        for sample_h in usd_hs:
            future_usd = next(
                fh
                for fh in compute_holdings(future_ledger)
                if fh.instrument_id == sample_h.instrument_id
            )
            assert future_usd.market_value is not None and future_usd.fx_missing_date is None
            if sample_h.instrument_id == h.instrument_id:
                assert future_usd.cost_basis == orig_cost
    finally:
        conn.close()


def test_unrecorded_split_before_later_trade_and_immediate_clear_on_record(tmp_path: Path) -> None:
    """Must-fix 1 & Should-fix 4: unrecorded split before a later buy is still caught and clears on record."""
    _cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _add_fx(conn, "2026-01-15", "85.00")
        _add_fx(conn, "2026-06-12", "86.00")
        _, inst_id = _add_us_holding(
            conn,
            ticker="NVDA",
            isin="US67066G1040",
            name="NVIDIA Corp",
            trades=[
                ("BUY", "2026-01-15", "10", "1200.00", "12000.00"),
                ("BUY", "2026-06-12", "1", "121.00", "121.00"),
            ],
        )

    split_ts = int(datetime(2026, 6, 10, 9, 30, tzinfo=ET).timestamp())
    payload = _yahoo_payload(
        [
            (datetime(2026, 1, 15, 16, 0, tzinfo=ET), 120.00),
            (datetime(2026, 6, 9, 16, 0, tzinfo=ET), 120.50),
            (datetime(2026, 6, 10, 16, 0, tzinfo=ET), 121.00),
            (datetime(2026, 6, 12, 16, 0, tzinfo=ET), 122.00),
        ],
        regular_start=datetime(2026, 6, 12, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 6, 12, 16, 0, tzinfo=ET),
        splits={"s1": {"date": split_ts, "numerator": 10, "denominator": 1}},
    )
    now_after = datetime(2026, 6, 15, 2, 0, tzinfo=UTC)
    with _mock_client(lambda req: httpx.Response(200, json=payload)) as http:
        sync_us_equity_prices(conn, http=http, as_of=date(2026, 6, 15), now_utc=now_after)

    stored = [
        r[0]
        for r in conn.execute(
            "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
            (inst_id, US_PRICE_SOURCE),
        )
    ]
    # Post-split closes (2026-06-10 and 2026-06-12) must be withheld even though a trade came later!
    assert stored == ["2026-01-15", "2026-06-09"]
    ledger_before = load_ledger(conn, as_of=date(2026, 6, 15))
    q_before = holding_quality(ledger_before, compute_holdings(ledger_before)[0])
    assert any(r.code == UNRECORDED_US_SPLIT for r in q_before.reasons)

    # Recording the split clears the warning immediately WITHOUT needing another sync (even with lookups off).
    set_app_settings(conn, {"per_holding_lookups_enabled": "false"})
    with write_tx(conn):
        create_action(
            conn,
            parse_draft(
                instrument_id=inst_id,
                action_kind="SPLIT",
                ex_date="2026-06-10",
                ratio_num="10",
                ratio_den="1",
            ),
        )
    ledger_after = load_ledger(conn, as_of=date(2026, 6, 15))
    q_after = holding_quality(ledger_after, compute_holdings(ledger_after)[0])
    assert not any(r.code == UNRECORDED_US_SPLIT for r in q_after.reasons)
    conn.close()


def test_sold_out_later_split_unadjusted_daily_never_polls_sold_out_and_spinoff_priced(
    tmp_path: Path,
) -> None:
    """Must-fix 2 & 3, Should-fix 5, 6, 9: sold-out split window, zero daily polls, prev_close kept, LSE skipped, demerger child priced."""
    _cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        # 1. Sold-out NVDA (Jan 2024) with weekend dividend after sale + a later Jun 2024 10:1 split.
        acc_id, nvda_id = _add_us_holding(
            conn,
            ticker="NVDA",
            isin="US67066G1040",
            name="NVIDIA Corp",
            trades=[
                ("BUY", "2024-01-10", "5", "540.00", "2700.00"),
                ("SELL", "2024-01-18", "5", "560.00", "2800.00"),
                ("DIVIDEND", "2024-01-20", "1", "1.00", "1.00"),  # Saturday dividend
            ],
        )
        # 2. Sold-out delisted 404 ticker.
        _add_us_holding(
            conn,
            ticker="DELIST",
            isin="US0000009999",
            name="Delisted Co",
            trades=[
                ("BUY", "2024-01-10", "2", "10.00", "20.00"),
                ("SELL", "2024-01-12", "2", "11.00", "22.00"),
            ],
        )
        # 3. LSE USD ETF (non-US exchange) + manual USD NATO (blank exchange) at $38.95.
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES ('etf', 'IE0000000001', 'NATO', 'LSE', 'LSE NATO ETF', 'USD', '{}')"
        )
        lse_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('BUY', ?, ?, '2026-01-15', '2026-01-15', '10', '38.95', '389.50', '0',
                      'USD', 'manual', 'lse-nato', 0, '{}', '2026-01-15')
            """,
            (acc_id, lse_id),
        )
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES ('etf', 'IE0000000002', 'NATO', '', 'Manual LSE NATO', 'USD', '{}')"
        )
        manual_nato_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('BUY', ?, ?, '2026-01-15', '2026-01-15', '10', '38.95', '389.50', '0',
                      'USD', 'manual', 'man-nato', 0, '{}', '2026-01-15')
            """,
            (acc_id, manual_nato_id),
        )
        # 4. Open GE with a demerger child GEV (zero direct ledger events!).
        _, ge_id = _add_us_holding(
            conn,
            ticker="GE",
            isin="US3696043013",
            name="GE Aerospace",
            trades=[("BUY", "2026-01-15", "10", "160.00", "1600.00")],
        )
        create_action(
            conn,
            parse_draft(
                instrument_id=ge_id,
                action_kind="DEMERGER",
                ex_date="2026-04-02",
                ratio_num="1",
                ratio_den="4",
                new_isin="US36828A1016",
                new_name="GE Vernova",
                retained_cost_pct="80",
                new_cost_pct="20",
            ),
        )
        gev_id = int(
            conn.execute("SELECT id FROM instruments WHERE isin = 'US36828A1016'").fetchone()[0]
        )
        conn.execute("UPDATE instruments SET ticker = 'GEV', exchange = 'NYSE' WHERE id = ?", (gev_id,))

    seen_urls: list[str] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        if "/NATO?" in str(req.url):
            return httpx.Response(
                200,
                json=_yahoo_payload(
                    [(datetime(2026, 1, 15, 16, 0, tzinfo=ET), 22.83)],
                    regular_start=datetime(2026, 1, 15, 9, 30, tzinfo=ET),
                    regular_end=datetime(2026, 1, 15, 16, 0, tzinfo=ET),
                ),
            )
        if "/GEV?" in str(req.url):
            return httpx.Response(
                200,
                json=_yahoo_payload(
                    [
                        (datetime(2026, 4, 2, 16, 0, tzinfo=ET), 130.00),
                        (datetime(2026, 6, 12, 16, 0, tzinfo=ET), 170.00),
                        (datetime(2026, 6, 15, 16, 0, tzinfo=ET), 175.00),
                    ],
                    regular_start=datetime(2026, 6, 15, 9, 30, tzinfo=ET),
                    regular_end=datetime(2026, 6, 15, 16, 0, tzinfo=ET),
                ),
            )
        if "/GE?" in str(req.url):
            return httpx.Response(
                200,
                json=_yahoo_payload(
                    [
                        (datetime(2026, 1, 15, 16, 0, tzinfo=ET), 160.00),
                        (datetime(2026, 6, 12, 16, 0, tzinfo=ET), 165.00),
                        (datetime(2026, 6, 15, 16, 0, tzinfo=ET), 168.00),
                    ],
                    regular_start=datetime(2026, 6, 15, 9, 30, tzinfo=ET),
                    regular_end=datetime(2026, 6, 15, 16, 0, tzinfo=ET),
                ),
            )
        if "/NVDA?" in str(req.url):
            split_ts = int(datetime(2024, 6, 10, 9, 30, tzinfo=ET).timestamp())
            return httpx.Response(
                200,
                json=_yahoo_payload(
                    [
                        (datetime(2024, 1, 10, 16, 0, tzinfo=ET), 54.35),
                        (datetime(2024, 1, 18, 16, 0, tzinfo=ET), 57.10),
                        (datetime(2024, 6, 10, 16, 0, tzinfo=ET), 121.00),
                    ],
                    regular_start=datetime(2026, 6, 15, 9, 30, tzinfo=ET),
                    regular_end=datetime(2026, 6, 15, 16, 0, tzinfo=ET),
                    splits={"s1": {"date": split_ts, "numerator": 10, "denominator": 1}},
                ),
            )
        return httpx.Response(404)

    now_after = datetime(2026, 6, 16, 2, 0, tzinfo=UTC)
    with _mock_client(_handler) as http:
        sync_us_equity_prices(conn, http=http, as_of=date(2026, 6, 15), now_utc=now_after)

    # Daily sync NEVER queries sold-out NVDA or DELIST, and skips LSE NATO!
    assert not any("/NVDA?" in u for u in seen_urls)
    assert not any("/DELIST?" in u for u in seen_urls)
    assert sum("/NATO?" in u for u in seen_urls) == 1  # only manual blank-exchange NATO tried
    # Manual blank-exchange NATO ($38.95) rejected US NATO ($22.83) so zero NATO prices saved!
    assert (
        conn.execute(
            "SELECT count(*) FROM prices WHERE instrument_id IN (?, ?)",
            (lse_id, manual_nato_id),
        ).fetchone()[0]
        == 0
    )
    # Demerger child GEV (zero direct events!) WAS priced!
    gev_prices = conn.execute(
        "SELECT as_of, price, prev_close FROM prices WHERE instrument_id = ? ORDER BY as_of",
        (gev_id,),
    ).fetchall()
    assert [(r["as_of"], r["price"], r["prev_close"]) for r in gev_prices] == [
        ("2026-04-02", "130.00", None),
        ("2026-06-12", "170.00", "130.00"),
        ("2026-06-15", "175.00", "170.00"),
    ]

    # Should-fix 5: incremental fetch starting at 2026-06-12 must NOT erase 2026-06-12's prev_close!
    with write_tx(conn):
        # Fill history gap on GEV so next sync runs incrementally.
        for d_iso in ("2026-04-15", "2026-04-28", "2026-05-10", "2026-05-22", "2026-06-03"):
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
                "VALUES (?, ?, 'yahoo_us', '150.00', '149.00', 'USD')",
                (gev_id, d_iso),
            )
    inc_payload = _yahoo_payload(
        [
            (datetime(2026, 6, 12, 16, 0, tzinfo=ET), 170.00),
            (datetime(2026, 6, 15, 16, 0, tzinfo=ET), 175.00),
            (datetime(2026, 6, 16, 16, 0, tzinfo=ET), 178.00),
        ],
        regular_start=datetime(2026, 6, 16, 9, 30, tzinfo=ET),
        regular_end=datetime(2026, 6, 16, 16, 0, tzinfo=ET),
    )
    with _mock_client(lambda req: httpx.Response(200, json=inc_payload)) as http:
        sync_us_equity_prices(
            conn,
            http=http,
            as_of=date(2026, 6, 16),
            now_utc=datetime(2026, 6, 17, 2, 0, tzinfo=UTC),
            instrument_ids=[gev_id],
        )
    row_12 = conn.execute(
        "SELECT prev_close FROM prices WHERE instrument_id = ? AND as_of = '2026-06-12'",
        (gev_id,),
    ).fetchone()
    assert row_12["prev_close"] == "130.00"  # preserved, NOT overwritten with NULL!

    # Must-fix 2: targeted backfill of sold-out NVDA fetches through today (capturing Jun 2024 split),
    # unadjusts Jan 2024 closes to $543.50 / $571.00, and discards bars after the Jan 18 sale!
    with _mock_client(_handler) as http:
        sync_us_equity_prices(
            conn,
            http=http,
            as_of=date(2026, 6, 15),
            now_utc=now_after,
            instrument_ids=[nvda_id],
        )
    nvda_prices = conn.execute(
        "SELECT as_of, price FROM prices WHERE instrument_id = ? ORDER BY as_of",
        (nvda_id,),
    ).fetchall()
    assert [(r["as_of"], r["price"]) for r in nvda_prices] == [
        ("2024-01-10", "543.50"),
        ("2024-01-18", "571.00"),
    ]
    conn.close()


def test_split_sale_rebuy_rsu_transfer_opening_espp_exchanges_and_isin_change(
    tmp_path: Path,
) -> None:
    """Regression probes 1-5 from code re-review."""
    _cfg, conn = _make_env(tmp_path)
    split_ts = int(datetime(2024, 6, 10, 9, 30, tzinfo=ET).timestamp())
    nvda_payload = _yahoo_payload(
        [
            (datetime(2024, 1, 10, 16, 0, tzinfo=ET), 54.35),
            (datetime(2024, 5, 10, 16, 0, tzinfo=ET), 90.00),
            (datetime(2024, 6, 7, 16, 0, tzinfo=ET), 120.89),
            (datetime(2024, 6, 10, 16, 0, tzinfo=ET), 121.00),
            (datetime(2024, 7, 10, 16, 0, tzinfo=ET), 128.44),
        ],
        regular_start=datetime(2024, 7, 10, 9, 30, tzinfo=ET),
        regular_end=datetime(2024, 7, 10, 16, 0, tzinfo=ET),
        splits={"s1": {"date": split_ts, "numerator": 10, "denominator": 1}},
    )
    now_after = datetime(2024, 7, 11, 2, 0, tzinfo=UTC)

    # Probe 1: Buy 5 Jan, sell all 5 May, unrecorded 10:1 split Jun 10, rebuy 10 Jul -> NOT blocked!
    with write_tx(conn):
        _add_fx(conn, "2024-01-10", "83.00")
        _add_fx(conn, "2024-05-10", "83.00")
        _add_fx(conn, "2024-07-10", "83.00")
        acc1, rebuy_id = _add_us_holding(
            conn,
            ticker="NVDA",
            isin="US67066G1040",
            name="NVIDIA Rebuy",
            trades=[
                ("BUY", "2024-01-10", "5", "543.50", "2717.50"),
                ("SELL", "2024-05-10", "5", "900.00", "4500.00"),
                ("BUY", "2024-07-10", "10", "124.00", "1240.00"),
            ],
        )
    with _mock_client(lambda req: httpx.Response(200, json=nvda_payload)) as http:
        sync_us_equity_prices(
            conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[rebuy_id]
        )
    l1 = load_ledger(conn, as_of=date(2024, 7, 10))
    h1 = next(h for h in compute_holdings(l1) if h.instrument_id == rebuy_id)
    assert h1.market_value == Decimal("10") * Decimal("128.44") * Decimal("83.00")
    assert not any(r.code == UNRECORDED_US_SPLIT for r in holding_quality(l1, h1).reasons)

    # Probe 2: RSU_VEST, TRANSFER_IN, and low-cost OPENING_LOT held across unrecorded split ARE blocked!
    for label, evs in (
        ("RSU", [("RSU_VEST", "2024-01-10", "5", "543.50", "2717.50")]),
        ("TRF", [("TRANSFER_IN", "2024-01-10", "5", "543.50", "2717.50")]),
        (
            "RSUBUY",
            [
                ("RSU_VEST", "2024-01-10", "5", "543.50", "2717.50"),
                ("BUY", "2024-07-10", "1", "124.00", "124.00"),
            ],
        ),
        (
            "OPENBUY",
            [
                ("OPENING_LOT", "2024-01-10", "5", "150.00", "750.00"),
                ("BUY", "2024-07-10", "1", "124.00", "124.00"),
            ],
        ),
    ):
        with write_tx(conn):
            _, iid = _add_us_holding(
                conn,
                ticker=f"NV{label}",
                isin=f"US00000{label[:5]:<5}".replace(" ", "0"),
                name=f"NV {label}",
                trades=evs,
            )
        with _mock_client(lambda req: httpx.Response(200, json=nvda_payload)) as http:
            sync_us_equity_prices(
                conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[iid]
            )
        dates = [
            r[0]
            for r in conn.execute(
                "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
                (iid, US_PRICE_SOURCE),
            )
        ]
        assert all(d < "2024-06-10" for d in dates), f"{label} leaked post-split price: {dates}"
        lg = load_ledger(conn, as_of=date(2024, 7, 10))
        hg = next(h for h in compute_holdings(lg) if h.instrument_id == iid)
        assert any(r.code == UNRECORDED_US_SPLIT for r in holding_quality(lg, hg).reasons), label

    # Probe 3 & 4: US ISIN / US exchanges (NasdaqGS, XNAS, NYSE ARCA) with ESPP discount ($70 vs $124)
    # or low-cost OPENING_LOT ($15) are NOT rejected by wrong-exchange guard!
    espp_payload = _yahoo_payload(
        [(datetime(2024, 7, 10, 16, 0, tzinfo=ET), 124.00)],
        regular_start=datetime(2024, 7, 10, 9, 30, tzinfo=ET),
        regular_end=datetime(2024, 7, 10, 16, 0, tzinfo=ET),
    )
    for idx, (exch, etype, px) in enumerate(
        (
            ("NasdaqGS", "BUY", "70.00"),
            ("XNAS", "OPENING_LOT", "15.00"),
            ("NYSE ARCA", "BUY", "70.00"),
        ),
        start=1,
    ):
        with write_tx(conn):
            iid = int(
                conn.execute(
                    "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                    "VALUES ('equity', ?, ?, ?, ?, 'USD', '{}')",
                    (f"US000000100{idx}", f"ESPP{idx}", exch, f"ESPP {idx}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind, dedup_key,
                    occurrence_index, detail, created_at
                ) VALUES (?, ?, ?, '2024-07-10', '2024-07-10', '5', ?, ?, '0',
                          'USD', 'manual', ?, 0, '{}', '2024-07-10')
                """,
                (etype, acc1, iid, px, str(Decimal(px) * 5), f"espp-{idx}"),
            )
        with _mock_client(lambda req: httpx.Response(200, json=espp_payload)) as http:
            sync_us_equity_prices(
                conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[iid]
            )
        saved = conn.execute(
            "SELECT price FROM prices WHERE instrument_id = ? AND source = ?",
            (iid, US_PRICE_SOURCE),
        ).fetchone()
        assert saved is not None and saved["price"] == "124.00", exch

    # Probe 5: ISIN_CHANGE on a manual USD share (blank exchange) does NOT default successor to NSE!
    with write_tx(conn):
        old_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'US0000002001', 'NEWUS', NULL, 'Old US Co', 'USD', '{}')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('BUY', ?, ?, '2024-01-10', '2024-01-10', '5', '100', '500', '0',
                      'USD', 'manual', 'old-us-1', 0, '{}', '2024-01-10')
            """,
            (acc1, old_id),
        )
        create_action(
            conn,
            parse_draft(
                instrument_id=old_id,
                action_kind="ISIN_CHANGE",
                ex_date="2024-06-01",
                new_isin="US0000002002",
            ),
        )
    new_row = conn.execute(
        "SELECT id, exchange FROM instruments WHERE isin = 'US0000002002'"
    ).fetchone()
    assert new_row is not None
    assert new_row["exchange"] != "NSE"
    with _mock_client(lambda req: httpx.Response(200, json=espp_payload)) as http:
        res_new = sync_us_equity_prices(
            conn,
            http=http,
            as_of=date(2024, 7, 10),
            now_utc=now_after,
            instrument_ids=[int(new_row["id"])],
        )
    assert res_new["synced_instruments"] == 1
    conn.close()


def test_split_ratio_guard_espp_two_splits_reverse_split_and_non_us_exchanges(
    tmp_path: Path,
) -> None:
    """Ratio-aware split guard catches ESPP/partial-split cases, allows reverse splits, and checks non-US venues."""
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        for d in ("2021-01-10", "2024-01-10", "2024-06-07", "2024-07-10"):
            _add_fx(conn, d, "83.00")
    now_after = datetime(2024, 7, 11, 1, 0, tzinfo=UTC)

    # 1. Discounted ESPP buy ($300 vs $543.50 close) + later buy (with and without RSU vest)
    # must NOT disable the unrecorded 10:1 split guard.
    split_2024_ts = int(datetime(2024, 6, 10, 9, 30, tzinfo=ET).timestamp())
    nvda_payload = _yahoo_payload(
        [
            (datetime(2024, 1, 10, 16, 0, tzinfo=ET), 54.35),
            (datetime(2024, 6, 7, 16, 0, tzinfo=ET), 120.89),
            (datetime(2024, 7, 10, 16, 0, tzinfo=ET), 128.44),
        ],
        splits={str(split_2024_ts): {"date": split_2024_ts, "numerator": 10, "denominator": 1}},
        regular_start=datetime(2024, 7, 10, 9, 30, tzinfo=ET),
        regular_end=datetime(2024, 7, 10, 16, 0, tzinfo=ET),
    )
    for tag, trades in (
        (
            "ESPPBUY",
            [
                ("BUY", "2024-01-10", "5", "300.00", "1500.00"),
                ("BUY", "2024-07-10", "1", "105.00", "105.00"),
            ],
        ),
        (
            "ESPPRSU",
            [
                ("BUY", "2024-01-10", "5", "300.00", "1500.00"),
                ("RSU_VEST", "2024-01-10", "5", "543.50", "2717.50"),
                ("BUY", "2024-07-10", "1", "105.00", "105.00"),
            ],
        ),
    ):
        with write_tx(conn):
            acc, iid = _add_us_holding(
                conn,
                ticker=tag,
                isin=f"US0000{tag[:6]:<6}".replace(" ", "0"),
                name=tag,
                trades=trades,
            )
        with _mock_client(lambda req: httpx.Response(200, json=nvda_payload)) as http:
            sync_us_equity_prices(
                conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[iid]
            )
        saved_dates = [
            r[0]
            for r in conn.execute(
                "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
                (iid, US_PRICE_SOURCE),
            )
        ]
        assert all(d < "2024-06-10" for d in saved_dates), f"{tag}: {saved_dates}"
        lg = load_ledger(conn, as_of=date(2024, 7, 10))
        hg = next(h for h in compute_holdings(lg) if h.instrument_id == iid)
        assert any(r.code == UNRECORDED_US_SPLIT for r in holding_quality(lg, hg).reasons), tag

    # 2. Two splits (4:1 on 2021-07-20, 10:1 on 2024-06-10): trade adjusted only for the 4:1
    # ($100 vs $400 unadjusted) must still withhold & flag the 10:1 split!
    split_2021_ts = int(datetime(2021, 7, 20, 9, 30, tzinfo=ET).timestamp())
    two_split_payload = _yahoo_payload(
        [
            (datetime(2021, 1, 10, 16, 0, tzinfo=ET), 10.00),  # unadj: 10 * 4 * 10 = 400
            (datetime(2024, 1, 10, 16, 0, tzinfo=ET), 50.00),  # unadj: 50 * 10 = 500
            (datetime(2024, 7, 10, 16, 0, tzinfo=ET), 128.44),
        ],
        splits={
            str(split_2021_ts): {"date": split_2021_ts, "numerator": 4, "denominator": 1},
            str(split_2024_ts): {"date": split_2024_ts, "numerator": 10, "denominator": 1},
        },
        regular_start=datetime(2024, 7, 10, 9, 30, tzinfo=ET),
        regular_end=datetime(2024, 7, 10, 16, 0, tzinfo=ET),
    )
    with write_tx(conn):
        _, two_id = _add_us_holding(
            conn,
            ticker="TWOSPL",
            isin="US0000003001",
            name="Two Split Co",
            trades=[
                ("BUY", "2021-01-10", "20", "100.00", "2000.00"),
                ("BUY", "2024-07-10", "1", "124.00", "124.00"),
            ],
        )
    with _mock_client(lambda req: httpx.Response(200, json=two_split_payload)) as http:
        sync_us_equity_prices(
            conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[two_id]
        )
    two_dates = [
        r[0]
        for r in conn.execute(
            "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
            (two_id, US_PRICE_SOURCE),
        )
    ]
    assert "2024-07-10" not in two_dates
    lg2 = load_ledger(conn, as_of=date(2024, 7, 10))
    hg2 = next(h for h in compute_holdings(lg2) if h.instrument_id == two_id)
    split_reasons = [r for r in holding_quality(lg2, hg2).reasons if r.code == UNRECORDED_US_SPLIT]
    assert split_reasons and "2024-06-10" in split_reasons[0].detail
    # The 2021 split is already in the trade, so the close from before it is per old share.
    assert two_dates == ["2024-01-10"]
    assert "2021-07-20" not in split_reasons[0].detail

    with write_tx(conn):
        _record_split(conn, two_id, "2024-06-10")
    with _mock_client(lambda req: httpx.Response(200, json=two_split_payload)) as http:
        sync_us_equity_prices(
            conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[two_id]
        )
    assert [
        r[0]
        for r in conn.execute(
            "SELECT as_of FROM prices WHERE instrument_id = ? AND source = ? ORDER BY as_of",
            (two_id, US_PRICE_SOURCE),
        )
    ] == ["2024-01-10", "2024-07-10"]
    lg3 = load_ledger(conn, as_of=date(2024, 7, 10))
    hg3 = next(h for h in compute_holdings(lg3) if h.instrument_id == two_id)
    assert not any(r.code == UNRECORDED_US_SPLIT for r in holding_quality(lg3, hg3).reasons)

    # 3. 1:8 reverse split with lots already in post-split units ($40 vs $5 pre-split close)
    # plus a later buy ($42) must price cleanly with no split warning.
    rev_payload = _yahoo_payload(
        [
            (datetime(2024, 1, 10, 16, 0, tzinfo=ET), 40.00),  # unadj: 40 * (1/8) = 5.00
            (datetime(2024, 7, 10, 16, 0, tzinfo=ET), 42.00),
        ],
        splits={str(split_2024_ts): {"date": split_2024_ts, "numerator": 1, "denominator": 8}},
        regular_start=datetime(2024, 7, 10, 9, 30, tzinfo=ET),
        regular_end=datetime(2024, 7, 10, 16, 0, tzinfo=ET),
    )
    with write_tx(conn):
        _, rev_id = _add_us_holding(
            conn,
            ticker="REVSPL",
            isin="US0000003002",
            name="Reverse Split Co",
            trades=[
                ("BUY", "2024-01-10", "5", "40.00", "200.00"),
                ("BUY", "2024-07-10", "2", "42.00", "84.00"),
            ],
        )
    with _mock_client(lambda req: httpx.Response(200, json=rev_payload)) as http:
        sync_us_equity_prices(
            conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[rev_id]
        )
    lg_rev = load_ledger(conn, as_of=date(2024, 7, 10))
    hg_rev = next(h for h in compute_holdings(lg_rev) if h.instrument_id == rev_id)
    assert hg_rev.market_value == Decimal("7") * Decimal("42.00") * Decimal("83.00")
    assert not any(r.code == UNRECORDED_US_SPLIT for r in holding_quality(lg_rev, hg_rev).reasons)

    # 4. Unrecognised non-US exchanges (LSEETF, IBIS, "London", "LSE - USD") with non-US ISIN
    # still run the own-price check and refuse wrong-exchange collisions; blocklisted LSE shows
    # enter-by-hand guidance without blaming US price sync.
    nato_payload = _yahoo_payload(
        [(datetime(2024, 7, 10, 16, 0, tzinfo=ET), 124.00)],
        regular_start=datetime(2024, 7, 10, 9, 30, tzinfo=ET),
        regular_end=datetime(2024, 7, 10, 16, 0, tzinfo=ET),
    )
    for idx, exch in enumerate(("LSEETF", "IBIS", "London", "LSE - USD"), start=1):
        with write_tx(conn):
            iid = int(
                conn.execute(
                    "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                    "VALUES ('etf', ?, 'NATO', ?, ?, 'USD', '{}')",
                    (f"IE000OJ5TQ0{idx}", exch, f"NATO {exch}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind, dedup_key,
                    occurrence_index, detail, created_at
                ) VALUES ('BUY', ?, ?, '2024-07-10', '2024-07-10', '10', '15.00', '150.00', '0',
                          'USD', 'manual', ?, 0, '{}', '2024-07-10')
                """,
                (acc, iid, f"nato-{idx}"),
            )
        with _mock_client(lambda req: httpx.Response(200, json=nato_payload)) as http:
            sync_us_equity_prices(
                conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[iid]
            )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM prices WHERE instrument_id = ? AND source = ?",
                (iid, US_PRICE_SOURCE),
            ).fetchone()[0]
            == 0
        ), exch
        lg_n = load_ledger(conn, as_of=date(2024, 7, 10))
        hg_n = next(h for h in compute_holdings(lg_n) if h.instrument_id == iid)
        q_n = holding_quality(lg_n, hg_n)
        assert any("different price for NATO" in r.detail for r in q_n.reasons), exch

    # Recognised US venue with a non-US ISIN (e.g. ADR / Cayman issuer on NasdaqGS) still skips
    # the own-price check so discounted ESPP buys price cleanly.
    with write_tx(conn):
        adr_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('equity', 'KYG000001001', 'KYADR', 'NasdaqGS', 'Cayman ADR', 'USD', '{}')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('BUY', ?, ?, '2024-07-10', '2024-07-10', '5', '70.00', '350.00', '0',
                      'USD', 'manual', 'ky-adr-1', 0, '{}', '2024-07-10')
            """,
            (acc, adr_id),
        )
    with _mock_client(lambda req: httpx.Response(200, json=nato_payload)) as http:
        sync_us_equity_prices(
            conn, http=http, as_of=date(2024, 7, 10), now_utc=now_after, instrument_ids=[adr_id]
        )
    assert (
        conn.execute(
            "SELECT price FROM prices WHERE instrument_id = ? AND source = ?",
            (adr_id, US_PRICE_SOURCE),
        ).fetchone()[0]
        == "124.00"
    )

    # Blocklisted LSE holding gets enter-by-hand guidance, not "Run the US price sync".
    with write_tx(conn):
        lse_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('etf', 'IE000OJ5TQ99', 'NATO', 'LSE', 'NATO LSE', 'USD', '{}')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('BUY', ?, ?, '2024-07-10', '2024-07-10', '10', '15.00', '150.00', '0',
                      'USD', 'manual', 'nato-lse', 0, '{}', '2024-07-10')
            """,
            (acc, lse_id),
        )
    lg_lse = load_ledger(conn, as_of=date(2024, 7, 10))
    hg_lse = next(h for h in compute_holdings(lg_lse) if h.instrument_id == lse_id)
    q_lse = holding_quality(lg_lse, hg_lse)
    assert any("skips LSE listings" in r.detail and "by hand" in r.detail for r in q_lse.reasons)
    assert not any("Run the US price sync" in r.detail for r in q_lse.reasons)

    # 5. Follow-up incremental sync near a split refetches full history instead of wiping valid
    # post-split prices on lots already entered in post-split units.
    with write_tx(conn):
        for d in ("2024-06-13", "2024-06-14"):
            _add_fx(conn, d, "83.00")
        _, inc_id = _add_us_holding(
            conn,
            ticker="INCSPL",
            isin="US0000003003",
            name="Inc Split Co",
            trades=[
                ("BUY", "2024-01-10", "50", "54.35", "2717.50"),
                ("BUY", "2024-06-12", "10", "125.00", "1250.00"),
            ],
        )

    full_bars = [
        (datetime(2024, 1, 10, 16, 0, tzinfo=ET), 54.35),
        (datetime(2024, 6, 7, 16, 0, tzinfo=ET), 120.89),
        (datetime(2024, 6, 12, 16, 0, tzinfo=ET), 125.00),
        (datetime(2024, 6, 13, 16, 0, tzinfo=ET), 129.60),
    ]
    full_bars_day2 = [*full_bars, (datetime(2024, 6, 14, 16, 0, tzinfo=ET), 131.88)]

    def _window_handler(all_bars, reg_day: date):
        def _handle(req: httpx.Request) -> httpx.Response:
            p1 = int(req.url.params["period1"])
            filtered = [(dt, px) for dt, px in all_bars if int(dt.timestamp()) >= p1]
            splits = (
                {str(split_2024_ts): {"date": split_2024_ts, "numerator": 10, "denominator": 1}}
                if split_2024_ts >= p1
                else None
            )
            return httpx.Response(
                200,
                json=_yahoo_payload(
                    filtered,
                    splits=splits,
                    regular_start=datetime(reg_day.year, reg_day.month, reg_day.day, 9, 30, tzinfo=ET),
                    regular_end=datetime(reg_day.year, reg_day.month, reg_day.day, 16, 0, tzinfo=ET),
                ),
            )
        return _handle

    with _mock_client(_window_handler(full_bars, date(2024, 6, 13))) as http:
        sync_us_equity_prices(
            conn,
            http=http,
            as_of=date(2024, 6, 13),
            now_utc=datetime(2024, 6, 14, 1, 0, tzinfo=UTC),
            instrument_ids=[inc_id],
        )
    # Day 2 incremental sync: window starts ~14d before June 13 (covers June 10 split, misses Jan 10).
    with _mock_client(_window_handler(full_bars_day2, date(2024, 6, 14))) as http:
        sync_us_equity_prices(
            conn,
            http=http,
            as_of=date(2024, 6, 14),
            now_utc=datetime(2024, 6, 15, 1, 0, tzinfo=UTC),
            instrument_ids=[inc_id],
        )
    lg_inc = load_ledger(conn, as_of=date(2024, 6, 14))
    hg_inc = next(h for h in compute_holdings(lg_inc) if h.instrument_id == inc_id)
    assert hg_inc.market_value == Decimal("60") * Decimal("131.88") * Decimal("83.00")
    assert not any(r.code == UNRECORDED_US_SPLIT for r in holding_quality(lg_inc, hg_inc).reasons)

    # 6. Wrong listing (LSEETF at $15) is still refused even when the US ticker later split 10:1.
    with write_tx(conn):
        lse_split_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
                "VALUES ('etf', 'IE000OJ5TQ88', 'NVDA', 'LSEETF', 'LSEETF Split', 'USD', '{}')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('BUY', ?, ?, '2024-01-10', '2024-01-10', '10', '15.00', '150.00', '0',
                      'USD', 'manual', 'lse-split-1', 0, '{}', '2024-01-10')
            """,
            (acc, lse_split_id),
        )
    with _mock_client(lambda req: httpx.Response(200, json=nvda_payload)) as http:
        sync_us_equity_prices(
            conn,
            http=http,
            as_of=date(2024, 7, 10),
            now_utc=now_after,
            instrument_ids=[lse_split_id],
        )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM prices WHERE instrument_id = ? AND source = ?",
            (lse_split_id, US_PRICE_SOURCE),
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_asking_again_fills_one_missing_day_of_a_sold_out_share(tmp_path: Path) -> None:
    """The daily job skips a sold-out share and calls one missing day no gap; this doesn't."""
    _cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        _, inst = _add_us_holding(
            conn,
            trades=[
                ("BUY", "2026-01-12", "10", "180.00", "1800.00"),
                ("SELL", "2026-01-16", "10", "190.00", "1900.00"),
            ],
        )
        for day in (12, 13, 15, 16):
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
                "VALUES (?, ?, 'yahoo_us', '180', 'USD')",
                (inst, f"2026-01-{day}"),
            )
    asked: list[str] = []
    new_york = ZoneInfo("America/New_York")
    bars = [(datetime(2026, 1, day, 9, 30, tzinfo=new_york), 100.0 + day) for day in range(12, 17)]

    def answer(req: httpx.Request) -> httpx.Response:
        asked.append(str(req.url))
        return httpx.Response(200, json=_yahoo_payload(bars))

    def run(**kwargs) -> dict[str, object]:  # noqa: ANN003
        with _mock_client(answer) as http:
            return sync_us_equity_prices(
                conn, http=http, as_of=date(2026, 6, 15), instrument_ids={inst}, **kwargs
            )

    run()
    assert asked == []
    run(refetch_history=True)
    assert len(asked) == 1
    saved = conn.execute(
        "SELECT price FROM prices WHERE instrument_id = ? AND as_of = '2026-01-14'", (inst,)
    ).fetchone()
    assert Decimal(saved[0]) == Decimal("114")

    set_app_settings(conn, {"per_holding_lookups_enabled": "false"})
    assert run(refetch_history=True)["skipped"] is True
    assert len(asked) == 1
    conn.close()


# A 10:1 split on 2024-06-10. Yahoo's closes are adjusted for it: 120.90 was traded at 1209.
_SPLIT_DAY = date(2024, 6, 10)
_SPLIT_END = date(2024, 12, 20)
_YEAR_END = date(2024, 12, 31)
_VALUE_AFTER_SPLIT = Decimal("1144950")  # 100 shares x $134.70 x 85
_BUY_BEFORE_SPLIT = ("BUY", "2024-01-16", "10", "500.00", "5000.00")


def _split_payload(since: date = date.min, *, every_day: bool = False) -> dict:
    """Closes from `since`, and the split only when the days asked for include it.

    `every_day` fills each other US trading day of 2024 at $100, as Schedule FA needs a whole year.
    """

    def at(day: date) -> datetime:
        return datetime.combine(day, datetime.min.time(), ET).replace(hour=16)

    closes = {
        date(2024, 1, 16): 50.0,
        date(2024, 3, 1): 80.0,
        date(2024, 6, 6): 121.0,
        date(2024, 6, 7): 120.9,
        _SPLIT_DAY: 121.8,
        date(2024, 9, 16): 120.0,
        _SPLIT_END: 134.7,
    }
    if every_day:
        day = date(2024, 1, 9)
        while day <= _YEAR_END:
            if is_us_trading_day(day):
                closes.setdefault(day, 100.0)
            day += timedelta(days=1)
        closes[_YEAR_END] = 136.0
    splits = {"s": {"date": int(at(_SPLIT_DAY).timestamp()), "numerator": 10, "denominator": 1}}
    return _yahoo_payload(
        [(at(day), px) for day, px in sorted(closes.items()) if day >= since],
        splits=splits if since <= _SPLIT_DAY else None,
    )


def _split_env(tmp_path: Path, trades: list[tuple[str, str, str, str, str]] = (_BUY_BEFORE_SPLIT,)):
    cfg, conn = _make_env(tmp_path)
    with write_tx(conn):
        day = date(2023, 12, 25)
        while day <= _YEAR_END:
            _add_fx(conn, day.isoformat(), "82.55" if day < date(2024, 2, 1) else "85.00")
            day += timedelta(days=1)
        _, inst_id = _add_us_holding(
            conn, ticker="NVDA", isin="US67066G1040", name="NVIDIA Corp", trades=trades
        )
    return cfg, conn, inst_id


def _sync_split(
    conn, inst_id: int | None = None, *, end: date = _SPLIT_END, every_day: bool = False
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        since = datetime.fromtimestamp(int(request.url.params["period1"]), UTC).date()
        return httpx.Response(200, json=_split_payload(since, every_day=every_day))

    with _mock_client(answer) as http:
        sync_us_equity_prices(
            conn,
            http=http,
            as_of=end,
            now_utc=datetime.combine(end + timedelta(days=1), datetime.min.time(), UTC).replace(
                hour=2
            ),
            instrument_ids=None if inst_id is None else [inst_id],
        )


def _record_split(conn, inst_id: int, day: str, new: str = "10", old: str = "1") -> int:
    return create_action(
        conn,
        parse_draft(
            instrument_id=inst_id, action_kind="SPLIT", ex_date=day, ratio_num=new, ratio_den=old
        ),
    )


def _holding_at(conn, inst_id: int, as_of: date = _SPLIT_END, basis: str = "book"):
    ledger = load_ledger(conn, as_of=as_of, basis=basis)
    holding = next(h for h in compute_holdings(ledger) if h.instrument_id == inst_id)
    return ledger, holding


def _schedule_fa(conn, inst_id: int):
    """Calendar 2024's worksheet, read after the year ends, and the days it has no close for."""
    year_over = date(2025, 1, 5)
    ledger = load_ledger(conn, as_of=year_over)
    sheet = foreign_assets_worksheet(
        ledger,
        load_ledger(conn, as_of=year_over, basis="native"),
        "2024-25",
        PAN_A,
        replay_lots(ledger),
    )
    return sheet, {day for m in sheet.missing if m.instrument_id == inst_id for day in m.dates}


def _reasons(conn, inst_id: int) -> dict:
    ledger, holding = _holding_at(conn, inst_id)
    return {r.code: r for r in holding_quality(ledger, holding).reasons}


@pytest.mark.parametrize("by_id", [False, True], ids=["daily-sync", "requested-history"])
@pytest.mark.parametrize("arrival", ["BUY", "RSU_VEST", "TRANSFER_IN"])
def test_shares_received_after_selling_out_before_a_split_use_the_later_price(
    tmp_path: Path, arrival: str, by_id: bool
) -> None:
    _cfg, conn, inst_id = _split_env(
        tmp_path,
        [
            _BUY_BEFORE_SPLIT,
            ("SELL", "2024-03-01", "10", "800.00", "8000.00"),
            (arrival, "2024-09-16", "5", "120.00", "600.00"),
        ],
    )
    _sync_split(conn, inst_id if by_id else None)

    _ledger, holding = _holding_at(conn, inst_id)
    assert holding.price_date == _SPLIT_END
    assert holding.market_value == Decimal("57247.50")  # 5 x $134.70 x 85
    assert UNRECORDED_US_SPLIT not in _reasons(conn, inst_id)
    conn.close()


@pytest.mark.parametrize("by_id", [False, True], ids=["daily-sync", "requested-history"])
def test_split_without_a_later_trade_blocks_only_shares_held_at_the_old_count(
    tmp_path: Path, by_id: bool
) -> None:
    # Already in post-split shares: 100 at $50, which is what the adjusted close shows.
    _cfg, conn, adjusted_id = _split_env(
        tmp_path / "adjusted", [("BUY", "2024-01-16", "100", "50.00", "5000.00")]
    )
    _sync_split(conn, adjusted_id if by_id else None)
    assert _holding_at(conn, adjusted_id)[1].market_value == _VALUE_AFTER_SPLIT
    conn.close()

    _cfg, conn, held_id = _split_env(tmp_path / "held")
    _sync_split(conn, held_id if by_id else None)
    held = _holding_at(conn, held_id)[1]
    assert (held.price_date, held.market_value) == (date(2024, 6, 7), Decimal("1027650"))
    assert UNRECORDED_US_SPLIT in _reasons(conn, held_id)
    conn.close()


def _conflict_env(tmp_path: Path, recorded: str):
    """The split recorded on `recorded`, beside a second share that has no split."""
    cfg, conn, inst_id = _split_env(tmp_path)
    with write_tx(conn):
        _, other_id = _add_us_holding(
            conn, trades=[("BUY", "2024-01-16", "1", "180.00", "180.00")]
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) VALUES "
            "(?, '2024-01-16', 'manual', '180', 'USD'), (?, '2024-12-20', 'manual', '270', 'USD')",
            (other_id, other_id),
        )
    _record_split(conn, inst_id, recorded)
    _sync_split(conn, inst_id)
    set_tax_residency(conn, PAN_A, "2024-25", True)
    return cfg, conn, inst_id


def _price(ledger, inst_id: int, day: date) -> Decimal | None:
    point, missing_fx = price_on_status(ledger, inst_id, day)
    assert missing_fx is None
    return None if point is None else point.native_price


def test_split_recorded_early_leaves_the_value_unknown(tmp_path: Path) -> None:
    cfg, conn, inst_id = _conflict_env(tmp_path, "2024-06-07")

    for basis in ("book", "native"):
        _ledger, holding = _holding_at(conn, inst_id, basis=basis)
        assert holding.units == 100
        assert (holding.latest_price, holding.market_value, holding.fx_missing_date) == (
            None,
            None,
            None,
        )
    ledger = load_ledger(conn, as_of=_SPLIT_END)
    assert _price(ledger, inst_id, date(2024, 6, 6)) == Decimal("1210.00")
    assert _price(ledger, inst_id, date(2024, 6, 7)) is None
    assert _price(ledger, inst_id, _SPLIT_DAY) is None

    overview = compute_overview(
        ledger, conn, cfg, pan=None, bucket="all", period="ALL", today=_SPLIT_END
    )
    assert overview.unpriced_count == 1
    assert Decimal(overview.net_worth) == Decimal("270") * 85

    series = twr_and_series(ledger, date(2024, 1, 1), _SPLIT_END)
    assert series.points
    assert max(p.as_of for p in series.points) < date(2024, 6, 7)
    assert series.twr_pct == Decimal("54.5")  # the other share alone: 180 x 82.55 to 270 x 85

    reasons = _reasons(conn, inst_id)
    split = reasons[UNRECORDED_US_SPLIT]
    assert "2024-06-07" in split.detail and "2024-06-10" in split.detail
    missing = reasons[PRICE_MISSING]
    assert missing.link_path == split.link_path == f"/holdings?instrument={inst_id}"
    assert missing.link_label == split.link_label != "Record split"
    assert "price sync" not in missing.detail

    _sheet, unpriced = _schedule_fa(conn, inst_id)
    assert date(2024, 6, 7) in unpriced
    assert date(2024, 6, 6) not in unpriced

    with write_tx(conn):  # a price entered by hand is still in the chart
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, '2024-06-07', 'manual', '121', 'USD')",
            (inst_id,),
        )
    chart = _client(cfg, conn).get(f"/api/holdings/{inst_id}").json()["price_history"]
    assert [(p["as_of"], p["source"]) for p in chart[-2:]] == [
        ("2024-06-06", "yahoo_us"),
        ("2024-06-07", "manual"),
    ]
    conn.close()


def test_split_recorded_late_keeps_the_close_from_before_both_days(tmp_path: Path) -> None:
    cfg, conn, inst_id = _conflict_env(tmp_path, "2024-06-11")

    ledger, holding = _holding_at(conn, inst_id)
    assert (holding.units, holding.price_date) == (100, date(2024, 6, 7))
    assert holding.market_value == Decimal("1027650")  # 100 x $120.90 x 85
    assert _price(ledger, inst_id, date(2024, 6, 7)) == Decimal("1209.00")
    assert _price(ledger, inst_id, _SPLIT_DAY) == Decimal("1209.00")  # still 10 shares
    assert _price(ledger, inst_id, date(2024, 6, 11)) == Decimal("120.900")

    overview = compute_overview(
        ledger, conn, cfg, pan=None, bucket="all", period="ALL", today=_SPLIT_END
    )
    assert overview.unpriced_count == 0
    assert Decimal(overview.net_worth) == Decimal("1027650") + Decimal("270") * 85

    series = twr_and_series(ledger, date(2024, 1, 1), _SPLIT_END)
    assert max(p.as_of for p in series.points) == _SPLIT_END
    # Both shares: bought at 82.55 to the dollar, now 1027650 + 22950 rupees.
    assert series.twr_pct == Decimal("145.7")

    reasons = _reasons(conn, inst_id)
    assert PRICE_MISSING not in reasons
    split = reasons[UNRECORDED_US_SPLIT]
    assert "2024-06-11" in split.detail and "2024-06-10" in split.detail
    assert split.link_label != "Record split"

    _sheet, unpriced = _schedule_fa(conn, inst_id)
    assert date(2024, 6, 7) not in unpriced
    assert _SPLIT_DAY in unpriced  # nothing from the split day on was saved
    conn.close()


def test_post_split_trades_all_sold_before_the_split_leave_older_closes_out(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(
        tmp_path,
        [
            ("BUY", "2024-01-16", "100", "50.00", "5000.00"),
            ("SELL", "2024-03-01", "100", "80.00", "8000.00"),
            ("BUY", "2024-09-16", "1", "120.00", "120.00"),
        ],
    )
    set_tax_residency(conn, PAN_A, "2024-25", True)
    _sync_split(conn, end=_YEAR_END, every_day=True)

    sheet, unpriced = _schedule_fa(conn, inst_id)
    [sold] = [r for r in sheet.rows if r.acquired == date(2024, 1, 16)]
    assert sold.highest.amount is None
    assert date(2024, 1, 16) in unpriced
    assert UNRECORDED_US_SPLIT not in _reasons(conn, inst_id)
    conn.close()


@pytest.mark.parametrize("saved_earlier", [False, True], ids=["first-sync", "over-saved-closes"])
@pytest.mark.parametrize("later_trade", [False, True], ids=["no-later-trade", "later-trade"])
def test_trades_already_in_post_split_shares_leave_older_closes_out(
    tmp_path: Path, later_trade: bool, saved_earlier: bool
) -> None:
    trades = [("BUY", "2024-01-16", "100", "50.00", "5000.00")]
    if later_trade:
        trades.append(("BUY", "2024-09-16", "1", "120.00", "120.00"))
    _cfg, conn, inst_id = _split_env(tmp_path, trades)
    if saved_earlier:
        # Closes as they were traded, one older than any a sync asks for now.
        closes = {date(2024, 1, 2): "500", date(2024, 1, 16): "500", date(2024, 6, 6): "1210"}
        closes |= {date(2024, 6, 7): "1209", _SPLIT_DAY: "121.80", _YEAR_END: "136"}
        day = date(2024, 1, 17)
        while day < _YEAR_END:
            if is_us_trading_day(day):
                closes.setdefault(day, "1000" if day < _SPLIT_DAY else "100")
            day += timedelta(days=1)
        with write_tx(conn):
            conn.executemany(
                "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
                "VALUES (?, ?, 'yahoo_us', ?, 'USD')",
                [(inst_id, d.isoformat(), px) for d, px in closes.items()],
            )
    set_tax_residency(conn, PAN_A, "2024-25", True)

    # The ordinary daily sync, which otherwise asks only for the last days.
    _sync_split(conn, end=_YEAR_END, every_day=True)

    first = conn.execute(
        "SELECT as_of, prev_close FROM prices WHERE source = ? ORDER BY as_of LIMIT 1",
        (US_PRICE_SOURCE,),
    ).fetchone()
    assert (first["as_of"], first["prev_close"]) == (_SPLIT_DAY.isoformat(), None)
    value = Decimal("1167560" if later_trade else "1156000")  # $136 x 85 a share
    assert _holding_at(conn, inst_id, _YEAR_END)[1].market_value == value
    assert UNRECORDED_US_SPLIT not in _reasons(conn, inst_id)

    sheet, unpriced = _schedule_fa(conn, inst_id)
    [held_all_year] = [r for r in sheet.rows if r.acquired == date(2024, 1, 16)]
    assert held_all_year.highest.amount is None
    assert {date(2024, 1, 16), date(2024, 6, 7)} <= unpriced
    assert _SPLIT_DAY not in unpriced

    series = twr_and_series(load_ledger(conn, as_of=_YEAR_END), date(2024, 1, 1), _YEAR_END)
    # Until the split the shares stand at what was paid, not ten times that.
    assert {
        p.portfolio_value for p in series.points if date(2024, 2, 1) <= p.as_of < _SPLIT_DAY
    } == {Decimal("425000")}
    paid = Decimal("412750")
    if later_trade:
        # Linked at the second purchase: 100 x $100 the day before, then $120 more went in.
        before_buy = Decimal("100") * 100 * 85
        factor = before_buy / paid * value / (before_buy + Decimal("120") * 85)
    else:
        factor = value / paid
    assert series.twr_pct == ((factor - 1) * 100).quantize(Decimal("0.1"))
    conn.close()


def test_split_date_conflict_clears_on_correction_or_a_newer_price(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    action_id = _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    assert _holding_at(conn, inst_id)[1].market_value is None

    # A price entered after both days is per share as they are now.
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, '2024-12-20', 'manual', '134.70', 'USD')",
            (inst_id,),
        )
    assert _holding_at(conn, inst_id)[1].market_value == _VALUE_AFTER_SPLIT
    assert "2024-06-07" in _reasons(conn, inst_id)[UNRECORDED_US_SPLIT].detail
    with write_tx(conn):
        conn.execute("DELETE FROM prices WHERE source = 'manual'")

    # Another ratio is another action, not this split on the wrong day.
    other_id = edit_action(
        conn,
        action_id,
        parse_draft(
            instrument_id=inst_id,
            action_kind="SPLIT",
            ex_date="2024-06-07",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    assert _holding_at(conn, inst_id)[1].price_date == date(2024, 6, 7)
    delete_action(conn, other_id)
    assert _holding_at(conn, inst_id)[1].market_value == Decimal("1027650")

    early_id = _record_split(conn, inst_id, "2024-06-07")
    edit_action(
        conn,
        early_id,
        parse_draft(
            instrument_id=inst_id,
            action_kind="SPLIT",
            ex_date="2024-06-10",
            ratio_num="10",
            ratio_den="1",
        ),
    )
    # The stored close of 7 June is usable again before any sync.
    assert _holding_at(conn, inst_id)[1].market_value == Decimal("1027650")
    assert UNRECORDED_US_SPLIT not in _reasons(conn, inst_id)
    _sync_split(conn, inst_id)
    assert _holding_at(conn, inst_id)[1].market_value == _VALUE_AFTER_SPLIT
    conn.close()


@pytest.mark.parametrize("recorded", ["2024-06-07", "2024-06-10"])
def test_wrong_split_ratio_points_to_the_existing_action(tmp_path: Path, recorded: str) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    action_id = _record_split(conn, inst_id, recorded, "2", "1")
    _sync_split(conn, inst_id, every_day=True)

    warning = _reasons(conn, inst_id)[UNRECORDED_US_SPLIT]
    assert warning.link_label == "Check split ratio"
    assert recorded in warning.detail and "2024-06-10" in warning.detail
    assert "2:1" in warning.detail and "10:1" in warning.detail
    assert "record it" not in warning.detail

    # A daily sync may only fetch closes from months after the split.
    _sync_split(conn, every_day=True)
    assert _reasons(conn, inst_id)[UNRECORDED_US_SPLIT].detail == warning.detail

    edit_action(
        conn,
        action_id,
        parse_draft(
            instrument_id=inst_id,
            action_kind="SPLIT",
            ex_date="2024-06-10",
            ratio_num="10",
            ratio_den="1",
        ),
    )
    assert UNRECORDED_US_SPLIT not in _reasons(conn, inst_id)
    conn.close()


def test_wrong_split_ratio_after_editing_a_previously_matching_split(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    action = _record_split(conn, inst_id, "2024-06-10")
    _sync_split(conn, inst_id, every_day=True)
    assert UNRECORDED_US_SPLIT not in _reasons(conn, inst_id)

    edit_action(
        conn,
        action,
        parse_draft(
            instrument_id=inst_id,
            action_kind="SPLIT",
            ex_date="2024-06-10",
            ratio_num="2",
            ratio_den="1",
        ),
    )
    _sync_split(conn, every_day=True)
    warning = _reasons(conn, inst_id)[UNRECORDED_US_SPLIT]
    assert "2:1" in warning.detail and "10:1" in warning.detail
    conn.close()


def test_wrong_split_ratio_on_the_day_takes_priority_over_a_nearby_match(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    _record_split(conn, inst_id, "2024-06-07")
    _record_split(conn, inst_id, "2024-06-10", "2", "1")
    _sync_split(conn, inst_id)
    warning = _reasons(conn, inst_id)[UNRECORDED_US_SPLIT]
    assert "2:1" in warning.detail and "10:1" in warning.detail
    assert "2024-06-10" in warning.detail and "2024-06-07" not in warning.detail
    conn.close()


def test_split_ratio_warning_survives_a_date_edit_without_filtering_closes(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    action = _record_split(conn, inst_id, "2024-06-10", "2", "1")
    _sync_split(conn, inst_id, every_day=True)

    # Move the split but leave its ratio wrong. A December sync won't see June's split.
    for ratio in ("2", "10"):
        action = edit_action(
            conn,
            action,
            parse_draft(
                instrument_id=inst_id,
                action_kind="SPLIT",
                ex_date="2024-06-07",
                ratio_num=ratio,
                ratio_den="1",
            ),
        )
        if ratio == "2":
            _sync_split(conn, every_day=True)
            warning = _reasons(conn, inst_id)[UNRECORDED_US_SPLIT]
            assert "2024-06-07" in warning.detail and warning.link_label == "Check split ratio"

    # The sync didn't withhold any closes. A ratio warning alone mustn't start doing so.
    ledger, holding = _holding_at(conn, inst_id)
    assert _price(ledger, inst_id, date(2024, 6, 7)) == Decimal("1209.00")
    assert holding.market_value == _VALUE_AFTER_SPLIT
    assert twr_and_series(ledger, date(2024, 1, 1), _SPLIT_END).twr_pct == Decimal("177.4")
    conn.close()


@pytest.mark.parametrize("metadata", ["null", "[]"])
def test_split_ratio_check_survives_metadata_that_is_not_an_object(
    tmp_path: Path, metadata: str
) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    _record_split(conn, inst_id, "2024-06-10", "2", "1")
    with write_tx(conn):
        conn.execute("UPDATE instruments SET metadata = ? WHERE id = ?", (metadata, inst_id))
    _sync_split(conn, inst_id)
    ledger, _holding = _holding_at(conn, inst_id)
    assert _price(ledger, inst_id, _SPLIT_END) is not None
    assert "10:1" in _reasons(conn, inst_id)[UNRECORDED_US_SPLIT].detail
    conn.close()


def test_split_dates_saved_without_ratios_are_not_claimed_to_match(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    _record_split(conn, inst_id, "2024-06-07", "2", "1")
    _sync_split(conn, inst_id)
    with write_tx(conn):
        conn.execute(
            "UPDATE instruments SET metadata = ? WHERE id = ?",
            ('{"yahoo_us_unrecorded_split_dates": ["2024-06-10"]}', inst_id),
        )

    assert _holding_at(conn, inst_id)[1].market_value is None
    detail = _reasons(conn, inst_id)[UNRECORDED_US_SPLIT].detail
    assert "2024-06-07" in detail and "same ratio" not in detail

    # The next sync saves the ratio, which differs from the recorded one.
    _sync_split(conn, inst_id)
    assert _holding_at(conn, inst_id)[1].price_date == date(2024, 6, 7)
    conn.close()


def test_twr_leaves_out_a_share_with_no_usable_price_on_a_day_money_moved(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    _add_price(conn, inst_id, "2024-12-20", "134.70")
    start = date(2024, 1, 1)
    ledger = load_ledger(conn, as_of=_SPLIT_END)
    # Nothing was bought or sold in the unsafe days, so the two ends can be linked.
    paid = Decimal("5000") * Decimal("82.55")
    alone = twr_and_series(ledger, start, _SPLIT_END)
    assert alone.twr_pct == ((_VALUE_AFTER_SPLIT / paid - 1) * 100).quantize(Decimal("0.1"))
    assert alone.split_date_ids == frozenset()

    with write_tx(conn):
        _, other_id = _add_us_holding(
            conn, trades=[("BUY", "2024-07-15", "1", "200.00", "200.00")]
        )
    _add_price(conn, other_id, "2024-07-15", "200")
    _add_price(conn, other_id, "2024-12-20", "230")
    ledger = load_ledger(conn, as_of=_SPLIT_END)
    series = twr_and_series(ledger, start, _SPLIT_END)
    # Only the other share is left: $200 to $230 with the dollar at 85, over less than a year.
    assert (series.twr_pct, series.annualised) == (Decimal("15.0"), False)
    assert (series.split_date_ids, series.split_excluded_ids) == ({inst_id}, frozenset())
    # The amounts still chart both shares from the first purchase, with no return before the
    # other share was bought.
    first = series.points[0]
    assert (first.as_of, first.portfolio_value, first.invested, first.twr_pct) == (
        date(2024, 1, 16),
        paid,
        paid,
        None,
    )
    assert series.points[-1].twr_pct == Decimal("15.0")
    conn.close()


def test_twr_stays_unknown_when_the_only_share_has_no_usable_price(tmp_path: Path) -> None:
    on_split_day = ("BUY", "2024-06-07", "1", "120.90", "120.90")
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, on_split_day])
    _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    _add_price(conn, inst_id, "2024-12-20", "134.70")
    ledger = load_ledger(conn, as_of=_SPLIT_END)

    series = twr_and_series(ledger, _YEAR_START, _SPLIT_END)
    assert (series.twr_pct, series.split_date_ids) == (None, {inst_id})
    assert series.points
    assert {p.twr_pct for p in series.points} == {None}
    # A period that is only the one unsafe day names it too.
    one_day = twr_and_series(ledger, date(2024, 6, 7), date(2024, 6, 7))
    assert (one_day.twr_pct, one_day.split_date_ids) == (None, {inst_id})
    conn.close()


_SPLIT_SOLD = ("SELL", "2024-09-16", "100", "120.00", "12000.00")
_DATE_NOTE = "A split date needs checking, so TWR leaves out "


def _add_monthly_fund(conn, *, pan: str = PAN_A) -> int:
    """₹1,000 into a fund at ₹10 on the 7th of January to November, worth ₹12 on 20 December."""
    with write_tx(conn):
        acc_id = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
            "VALUES ('mf_folio', 'Fund house', 'F-1', ?, 'active', '2026-01-01')",
            (pan,),
        ).lastrowid
        fund_id = conn.execute(
            "INSERT INTO instruments (kind, isin, name, currency, metadata) "
            "VALUES ('mutual_fund', 'INF000000001', 'Monthly Fund', 'INR', '{}')"
        ).lastrowid
        for month in range(1, 12):
            day = f"2024-{month:02d}-07"
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
                "settle_date, quantity, price, amount, fees, currency, source_kind, dedup_key, "
                "occurrence_index, detail, created_at) VALUES ('BUY', ?, ?, ?, ?, '100', '10', "
                "'1000', '0', 'INR', 'manual', ?, 0, '{}', '2026-01-01')",
                (acc_id, fund_id, day, day, f"sip-{month}"),
            )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, '2024-12-20', 'manual', '12', 'INR')",
            (fund_id,),
        )
    return fund_id


def _overview(conn, cfg, *, pan: str | None = None, bucket: str = "all"):
    ledger = load_ledger(conn, as_of=_SPLIT_END)
    return compute_overview(
        ledger, conn, cfg, pan=pan, bucket=bucket, period="ALL", today=_SPLIT_END
    )


@pytest.mark.parametrize("sold", [True, False], ids=["sold", "priced-by-hand"])
def test_twr_beside_a_monthly_plan_leaves_out_and_names_a_share_with_a_misdated_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sold: bool
) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2024, 12, 20, 6, tzinfo=UTC))
    cfg, conn, inst_id = _split_env(
        tmp_path, [_BUY_BEFORE_SPLIT, _SPLIT_SOLD] if sold else [_BUY_BEFORE_SPLIT]
    )
    _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    if not sold:
        _add_price(conn, inst_id, "2024-12-20", "134.70")
    _add_monthly_fund(conn)

    overview = _overview(conn, cfg)

    # The fund alone: ₹10 until the last day, ₹12 then, over less than a year.
    assert (overview.twr_pct, overview.twr_annualised) == ("20.0", False)
    assert (overview.twr_excluded_count, overview.twr_split_date_shares) == (
        1,
        [(inst_id, "NVIDIA Corp")],
    )
    assert (PRICE_MISSING, "a holding has no known price", 1, True) in overview.returns_left_out
    assert f"{_DATE_NOTE}NVIDIA Corp." in overview.lead_sentence
    assert "isn't recorded" not in overview.lead_sentence
    reason = next(r for r in overview.twr_quality.reasons if r.code == PRICE_MISSING)
    assert (reason.count, reason.detail) == (1, f"{_DATE_NOTE}NVIDIA Corp.")
    assert (overview.twr_quality.link_path, overview.twr_quality.link_label) == (
        f"/holdings?instrument={inst_id}",
        "Check split date",
    )
    assert UNRECORDED_US_SPLIT not in {r.code for r in overview.twr_quality.reasons}

    # The chart keeps the share's own days, and its value on them: 10 shares at $500 and 82.55.
    chart = {p.as_of: p for p in overview.twr_series}
    assert chart["2024-01-16"].portfolio_value == "413750.00"
    assert ("2024-09-16" in chart) is sold

    rest = _client(cfg, conn).get("/api/overview").json()
    assert rest["twr_split_date_shares"] == [{"instrument_id": inst_id, "name": "NVIDIA Corp"}]
    assert f"{_DATE_NOTE}NVIDIA Corp." in rest["twr_quality"]["note"]
    svc = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    mcp = svc.get_overview(as_of=_SPLIT_END.isoformat())
    assert (mcp["twr_pct"], mcp["twr_excluded_count"]) == ("20.0", 1)
    assert f"{_DATE_NOTE}NVIDIA Corp." in mcp["twr_quality"]["note"]
    assert mcp["returns_left_out"] == rest["returns_left_out"]
    conn.close()


def test_twr_names_every_share_left_out_for_its_split_date(tmp_path: Path) -> None:
    cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _SPLIT_SOLD])
    with write_tx(conn):
        _, second_id = _add_us_holding(
            conn,
            ticker="AMD",
            isin="US0079031078",
            name="AMD Inc",
            trades=[_BUY_BEFORE_SPLIT, _SPLIT_SOLD],
        )
    for share_id in (inst_id, second_id):
        _record_split(conn, share_id, "2024-06-07")
        _sync_split(conn, share_id)
    _add_monthly_fund(conn)

    overview = _overview(conn, cfg)
    assert (overview.twr_pct, overview.twr_excluded_count) == ("20.0", 2)
    assert overview.twr_split_date_shares == [(second_id, "AMD Inc"), (inst_id, "NVIDIA Corp")]
    reason = next(r for r in overview.twr_quality.reasons if r.code == PRICE_MISSING)
    assert (reason.count, reason.detail) == (2, f"{_DATE_NOTE}AMD Inc, NVIDIA Corp.")

    # A share with no price at all has its own instruction; the names must not be lost to it.
    unpriced_id = _add_company(conn, "Unpriced")
    with write_tx(conn):
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
            "settle_date, quantity, price, amount, fees, currency, source_kind, dedup_key, "
            "occurrence_index, detail, created_at) SELECT 'OPENING_LOT', account_id, ?, "
            "'2024-01-16', '2024-01-16', '1', '0', '0', '0', 'USD', 'manual', 'unpriced-1', 0, "
            "'{}', '2026-01-01' FROM ledger_events WHERE instrument_id = ? LIMIT 1",
            (unpriced_id, inst_id),
        )
    overview = _overview(conn, cfg)
    reason = next(r for r in overview.twr_quality.reasons if r.code == PRICE_MISSING)
    assert reason.count == 3
    assert reason.detail.startswith("No price stored.")
    assert reason.detail.endswith(f"{_DATE_NOTE}AMD Inc, NVIDIA Corp.")
    conn.close()


def test_twr_leaves_out_a_misdated_split_share_and_one_missing_a_rate(tmp_path: Path) -> None:
    cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _SPLIT_SOLD])
    _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    _add_monthly_fund(conn)
    euro_id = _add_company(conn, "Euro")
    with write_tx(conn):
        conn.execute("UPDATE instruments SET currency = 'EUR' WHERE id = ?", (euro_id,))
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
            "settle_date, quantity, price, amount, fees, currency, source_kind, dedup_key, "
            "occurrence_index, detail, created_at) SELECT 'BUY', account_id, ?, '2024-03-07', "
            "'2024-03-07', '1', '100', '100', '0', 'EUR', 'manual', 'euro-1', 0, '{}', "
            "'2026-01-01' FROM ledger_events WHERE instrument_id = ? LIMIT 1",
            (euro_id, inst_id),
        )

    overview = _overview(conn, cfg)

    assert (overview.twr_pct, overview.twr_excluded_count) == ("20.0", 2)
    assert overview.twr_split_date_shares == [(inst_id, "NVIDIA Corp")]
    counts = {code: n for code, _label, n, _twr in overview.returns_left_out}
    assert counts[FX_RATE_MISSING] == 1
    assert f"{_DATE_NOTE}NVIDIA Corp." in overview.twr_quality.note
    conn.close()


def test_a_share_left_out_of_both_returns_is_counted_once(tmp_path: Path) -> None:
    # Its cost is unknown, which only XIRR leaves it out for.
    no_cost = ("TRANSFER_IN", "2024-01-16", "10", "0", "0")
    cfg, conn, inst_id = _split_env(tmp_path, [no_cost])
    _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    _add_price(conn, inst_id, "2024-12-20", "134.70")
    _add_monthly_fund(conn)

    overview = _overview(conn, cfg)

    assert (overview.twr_pct, overview.twr_excluded_count) == ("20.0", 1)
    counts = {code: n for code, _label, n, _twr in overview.returns_left_out}
    assert (counts[COST_UNKNOWN], counts[PRICE_MISSING]) == (1, 1)
    conn.close()


def test_a_persons_or_buckets_twr_names_only_misdated_split_shares_in_it(
    tmp_path: Path,
) -> None:
    cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _SPLIT_SOLD])
    _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    with write_tx(conn):
        _, other_id = _add_us_holding(
            conn, trades=[("BUY", "2024-06-07", "1", "200.00", "200.00")]
        )
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES (?, 'Two', 0, '2026-01-01')",
            (PAN_B,),
        )
    _add_price(conn, other_id, "2024-12-20", "230")
    _add_monthly_fund(conn, pan=PAN_B)

    for scope in ({"pan": PAN_A}, {"bucket": "stocks"}):
        mine = _overview(conn, cfg, **scope)
        # The other share alone: $200 to $230 with the dollar at 85.
        assert (mine.twr_pct, mine.twr_split_date_shares) == (
            "15.0",
            [(inst_id, "NVIDIA Corp")],
        ), scope
        assert f"{_DATE_NOTE}NVIDIA Corp." in mine.twr_quality.note, scope
    for scope in ({"pan": PAN_B}, {"bucket": "mutual_funds"}):
        other = _overview(conn, cfg, **scope)
        assert (other.twr_pct, other.twr_split_date_shares) == ("20.0", []), scope
        assert _DATE_NOTE not in other.lead_sentence + other.twr_quality.note, scope
    conn.close()


_SPLIT_UNRECORDED = "No price fits these shares until the split on 2024-06-10 is recorded."
_BUY_AFTER_SPLIT = ("BUY", "2024-09-16", "100", "120.00", "12000.00")
_YEAR_START = date(2024, 1, 1)


def _chart(series) -> dict[date, Decimal]:
    return {p.as_of: p.portfolio_value for p in series.points}


def _add_price(conn, inst_id: int, day: str, price: str) -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, ?, 'manual', ?, 'USD')",
            (inst_id, day, price),
        )


def _add_second_person(conn, inst_id: int, trade: tuple[str, str, str, str, str]) -> None:
    etype, day, qty, px, amt = trade
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES (?, 'Two', 0, '2026-01-01')",
            (PAN_B,),
        )
        acc_id = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, status, created_at) "
            "VALUES ('broker', 'IBKR', 'IB-TWO', ?, 'active', '2026-01-01')",
            (PAN_B,),
        ).lastrowid
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
            "settle_date, quantity, price, amount, fees, currency, source_kind, dedup_key, "
            "occurrence_index, detail, created_at) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, '0', 'USD', 'manual', 'second-1', 0, '{}', '2026-01-01')",
            (etype, acc_id, inst_id, day, day, qty, px, amt),
        )


@pytest.mark.parametrize(
    ("later", "units_recorded"),
    [
        (_BUY_AFTER_SPLIT, 200),
        (("SELL", "2024-09-16", "5", "120.00", "600.00"), 95),
        (("RSU_VEST", "2024-09-16", "5", "120.00", "600.00"), 105),
        (("TRANSFER_IN", "2024-09-16", "5", "120.00", "600.00"), 105),
        (("BUY", "2024-06-10", "100", "121.80", "12180.00"), 200),
    ],
    ids=["buy", "sale", "vest", "transfer", "same-day"],
)
def test_units_changed_after_an_unrecorded_split_have_no_value_until_it_is_recorded(
    tmp_path: Path, later: tuple[str, str, str, str, str], units_recorded: int
) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, later])
    _sync_split(conn, inst_id)

    ledger, holding = _holding_at(conn, inst_id)
    assert (holding.market_value, holding.unrealized_gain, holding.xirr_pct) == (None, None, None)
    reasons = _reasons(conn, inst_id)
    assert reasons[PRICE_MISSING].detail == _SPLIT_UNRECORDED
    assert reasons[PRICE_MISSING].link_label == "Record split"
    assert UNRECORDED_US_SPLIT in reasons
    assert UNRECORDED_US_SPLIT in returns_left_out(ledger).reasons[inst_id]
    series = twr_and_series(ledger, _YEAR_START, _SPLIT_END)
    assert (series.twr_pct, series.split_excluded_ids) == (None, {inst_id})
    assert series.points
    assert max(_chart(series)) < date.fromisoformat(later[1])

    _record_split(conn, inst_id, "2024-06-10")
    _sync_split(conn, inst_id)
    _ledger, holding = _holding_at(conn, inst_id)
    assert holding.units == units_recorded
    assert holding.market_value == units_recorded * Decimal("134.70") * 85
    assert UNRECORDED_US_SPLIT not in _reasons(conn, inst_id)
    conn.close()


@pytest.mark.parametrize(
    ("then", "units_recorded"),
    [((), 90), ((_BUY_AFTER_SPLIT,), 190)],
    ids=["sold-out", "bought-again"],
)
def test_selling_the_old_share_count_after_an_unrecorded_split_is_not_a_clean_exit(
    tmp_path: Path, then: tuple, units_recorded: int
) -> None:
    sale = ("SELL", "2024-07-15", "10", "120.00", "1200.00")
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, sale, *then])
    _sync_split(conn, inst_id)

    ledger = load_ledger(conn, as_of=_SPLIT_END)
    holdings = compute_holdings(ledger)
    assert [h.market_value for h in holdings] == ([None] if then else [])
    assert UNRECORDED_US_SPLIT in returns_left_out(ledger).reasons[inst_id]
    totals = portfolio_totals(ledger, holdings)
    assert totals.xirr.rate_pct is None
    assert dict(totals.left_out_counts)[UNRECORDED_US_SPLIT] == 1
    series = twr_and_series(ledger, _YEAR_START, _SPLIT_END)
    assert (series.twr_pct, series.split_excluded_ids) == (None, {inst_id})
    assert max(_chart(series)) < date(2024, 7, 15)
    # 10 shares from $500 to $800, dollars from 82.55 to 85: the sale is after this period.
    assert twr_and_series(ledger, _YEAR_START, date(2024, 5, 31)).twr_pct == Decimal("64.7")

    _record_split(conn, inst_id, "2024-06-10")
    _sync_split(conn, inst_id)
    _ledger, holding = _holding_at(conn, inst_id)
    assert holding.market_value == units_recorded * Decimal("134.70") * 85
    conn.close()


def test_one_persons_later_purchase_does_not_hide_anothers_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2024, 12, 20, 6, tzinfo=UTC))
    cfg, conn, inst_id = _split_env(tmp_path)
    _add_second_person(conn, inst_id, _BUY_AFTER_SPLIT)
    _sync_split(conn, inst_id)

    ledger, family = _holding_at(conn, inst_id)
    assert (family.units, family.market_value, family.unrealized_gain) == (110, None, None)
    assert _reasons(conn, inst_id)[PRICE_MISSING].detail == (
        "No price fits 1 of 2 accounts until the split on 2024-06-10 is recorded. "
        "The other is worth ₹10,27,650."
    )
    assert compute_holdings(ledger, pan=PAN_A)[0].market_value == Decimal("1027650")
    assert compute_holdings(ledger, pan=PAN_B)[0].market_value is None
    # 10 shares bought at $500 and 82.55, last priced at $1,209 and 85.
    mine = twr_and_series(ledger, _YEAR_START, _SPLIT_END, pan=PAN_A)
    assert (mine.twr_pct, mine.split_excluded_ids) == (Decimal("149.0"), frozenset())
    assert twr_and_series(ledger, _YEAR_START, _SPLIT_END, pan=PAN_B).twr_pct is None

    detail = _client(cfg, conn).get(f"/api/holdings/{inst_id}").json()
    assert {lot["remaining_units"]: lot["market_value"] for lot in detail["lots"]} == {
        "10.0000": "1027650.00",
        "100.0000": None,
    }

    _record_split(conn, inst_id, "2024-06-10")
    _sync_split(conn, inst_id)
    assert _holding_at(conn, inst_id)[1].market_value == 200 * Decimal("134.70") * 85
    conn.close()


def test_a_price_entered_by_hand_counts_from_the_split_day_on(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _BUY_AFTER_SPLIT])
    _sync_split(conn, inst_id)
    _add_price(conn, inst_id, "2024-06-05", "1200")
    assert _holding_at(conn, inst_id)[1].market_value is None

    _add_price(conn, inst_id, "2024-12-20", "134.70")
    ledger, holding = _holding_at(conn, inst_id)
    assert (holding.price_source, holding.market_value) == ("manual", Decimal("1259445"))
    assert UNRECORDED_US_SPLIT in _reasons(conn, inst_id)
    assert inst_id not in returns_left_out(ledger).reasons
    conn.close()


@pytest.mark.parametrize(
    ("recorded", "value"),
    [("2024-06-07", None), ("2024-06-11", 200 * Decimal("120.90") * 85)],
    ids=["three-days-early", "a-day-late"],
)
def test_a_split_recorded_a_few_days_off_is_not_taken_as_missing(
    tmp_path: Path, recorded: str, value: Decimal | None
) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _BUY_AFTER_SPLIT])
    _record_split(conn, inst_id, recorded)
    _sync_split(conn, inst_id)

    ledger, holding = _holding_at(conn, inst_id)
    assert (holding.units, holding.market_value) == (200, value)
    reasons = _reasons(conn, inst_id)
    assert all(r.link_label != "Record split" for r in reasons.values())
    assert UNRECORDED_US_SPLIT not in returns_left_out(ledger).reasons.get(inst_id, ())
    conn.close()


@pytest.mark.parametrize("recorded", ["2024-06-07", "2024-06-12"])
def test_wrong_split_ratio_after_another_buy_never_suggests_a_second_split(
    tmp_path: Path, recorded: str
) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _BUY_AFTER_SPLIT])
    _record_split(conn, inst_id, recorded, "2", "1")
    _sync_split(conn, inst_id)

    ledger, holding = _holding_at(conn, inst_id)
    assert holding.market_value is None
    assert UNRECORDED_US_SPLIT in returns_left_out(ledger).reasons[inst_id]
    reasons = _reasons(conn, inst_id)
    assert reasons[PRICE_MISSING].link_label == "Check split ratio"
    assert reasons[UNRECORDED_US_SPLIT].link_label == "Check split ratio"
    assert all(r.link_label != "Record split" for r in reasons.values())
    conn.close()


def test_shares_received_after_the_split_take_the_next_price_that_fits(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    _add_second_person(conn, inst_id, ("TRANSFER_IN", "2024-09-16", "100", "0", "0"))
    _sync_split(conn, inst_id)

    series = twr_and_series(load_ledger(conn, as_of=_SPLIT_END), _YEAR_START, _SPLIT_END)
    assert max(_chart(series)) < date(2024, 9, 16)

    _add_price(conn, inst_id, "2024-12-20", "134.70")
    series = twr_and_series(load_ledger(conn, as_of=_SPLIT_END), _YEAR_START, _SPLIT_END)
    # 10 old shares at $1,209 and the 100 received at the next price entered, $134.70.
    assert _chart(series)[date(2024, 9, 16)] == Decimal("1027650") + Decimal("1144950")
    conn.close()


def test_units_with_no_price_at_all_are_not_charted_at_cost(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(
        tmp_path,
        [
            ("OPENING_LOT", "2024-01-16", "10", "500.00", "5000.00"),
            ("TRANSFER_IN", "2024-09-16", "100", "0", "0"),
        ],
    )
    with write_tx(conn):
        conn.execute(
            "UPDATE instruments SET metadata = ? WHERE id = ?",
            ('{"yahoo_us_unrecorded_split_dates": ["2024-06-10"]}', inst_id),
        )

    ledger = load_ledger(conn, as_of=_SPLIT_END)
    series = twr_and_series(ledger, _YEAR_START, _SPLIT_END)
    assert series.points
    assert max(_chart(series)) < date(2024, 9, 16)
    assert series.twr_pct is None
    # Cost makes no return either, in a period that ends before the split.
    assert twr_and_series(ledger, _YEAR_START, date(2024, 5, 31)).twr_pct is None
    conn.close()


def test_twr_leaves_out_a_split_share_only_for_a_period_that_needs_its_value(
    tmp_path: Path,
) -> None:
    cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _BUY_AFTER_SPLIT])
    with write_tx(conn):
        _, other_id = _add_us_holding(conn, trades=[("BUY", "2024-01-16", "1", "180.00", "180.00")])
    _add_price(conn, other_id, "2024-01-16", "180")
    _add_price(conn, other_id, "2024-12-20", "270")
    _sync_split(conn, inst_id)
    ledger = load_ledger(conn, as_of=_SPLIT_END)

    before = twr_and_series(ledger, _YEAR_START, date(2024, 5, 31))
    assert (before.twr_pct, before.split_excluded_ids) == (Decimal("62.6"), frozenset())
    whole = twr_and_series(ledger, _YEAR_START, _SPLIT_END)
    assert (whole.twr_pct, whole.split_excluded_ids) == (Decimal("54.5"), {inst_id})

    counted = (UNRECORDED_US_SPLIT, "a split isn't recorded", 1, True)
    overview = compute_overview(
        ledger, conn, cfg, pan=None, bucket="all", period="ALL", today=_SPLIT_END
    )
    assert (overview.twr_pct, overview.twr_excluded_count) == ("54.5", 1)
    assert counted in overview.returns_left_out
    assert (
        "XIRR and TWR also leave out 1 instrument with a split that isn't recorded."
        in overview.lead_sentence
    )
    assert "sale or transfer out" not in overview.lead_sentence
    assert UNRECORDED_US_SPLIT in {r.code for r in overview.twr_quality.reasons}
    svc = create_ext_read_service(lambda: cfg, lambda: TokenScope(allowed_pan_ids=None))
    mcp = svc.get_overview(as_of=_SPLIT_END.isoformat())
    assert (mcp["twr_pct"], mcp["twr_excluded_count"]) == ("54.5", 1)
    assert dict(zip(("code", "label", "count", "twr"), counted, strict=True)) in mcp[
        "returns_left_out"
    ]

    # Prices entered by hand from November value December, whatever September lacks.
    _add_price(conn, inst_id, "2024-11-29", "135")
    _add_price(conn, inst_id, "2024-12-20", "134.70")
    december = twr_and_series(
        load_ledger(conn, as_of=_SPLIT_END), date(2024, 12, 1), _SPLIT_END
    )
    assert (december.twr_pct, december.split_excluded_ids) == (Decimal("0.4"), frozenset())
    conn.close()


def _add_company(conn, name: str) -> int:
    with write_tx(conn):
        return conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata) "
            "VALUES ('equity', 'US0000000002', ?, 'NASDAQ', ?, 'USD', '{}')",
            (name.upper(), name),
        ).lastrowid


def test_twr_leaves_out_the_demerged_company_with_its_split_parent(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _BUY_AFTER_SPLIT])
    with write_tx(conn):
        _, flat_id = _add_us_holding(
            conn, trades=[("BUY", "2024-01-16", "100", "180.00", "18000.00")]
        )
    spun_id = _add_company(conn, "Spun")
    for priced_id, price in ((flat_id, "180"), (spun_id, "400")):
        _add_price(conn, priced_id, "2024-03-15", price)
        _add_price(conn, priced_id, "2024-12-20", price)
    _add_price(conn, flat_id, "2024-01-16", "180")
    create_action(
        conn,
        parse_draft(
            instrument_id=inst_id,
            action_kind="DEMERGER",
            ex_date="2024-03-15",
            ratio_num="1",
            ratio_den="1",
            retained_cost_pct="80",
            new_cost_pct="20",
            new_instrument_id=spun_id,
        ),
    )
    _sync_split(conn, inst_id)

    series = twr_and_series(load_ledger(conn, as_of=_SPLIT_END), _YEAR_START, _SPLIT_END)

    # Only the flat share is left: the dollar from 82.55 to 85.
    assert (series.twr_pct, series.split_excluded_ids) == (Decimal("3.0"), {inst_id, spun_id})
    conn.close()


def test_twr_leaves_out_the_demerged_company_with_its_misdated_split_parent(
    tmp_path: Path,
) -> None:
    # Sold before the demerged company is: a purchase in the unsafe days needs its value.
    cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _SPLIT_SOLD])
    spun_id = _add_company(conn, "Spun")
    for price_day in ("2024-03-15", "2024-12-20"):
        _add_price(conn, spun_id, price_day, "400")
    create_action(
        conn,
        parse_draft(
            instrument_id=inst_id,
            action_kind="DEMERGER",
            ex_date="2024-03-15",
            ratio_num="1",
            ratio_den="1",
            retained_cost_pct="80",
            new_cost_pct="20",
            new_instrument_id=spun_id,
        ),
    )
    _record_split(conn, inst_id, "2024-06-07")
    _sync_split(conn, inst_id)
    _add_monthly_fund(conn)

    overview = _overview(conn, cfg)

    assert (overview.twr_pct, overview.twr_excluded_count) == ("20.0", 2)
    assert overview.twr_split_date_shares == [(inst_id, "NVIDIA Corp"), (spun_id, "Spun")]
    assert f"{_DATE_NOTE}NVIDIA Corp, Spun." in overview.twr_quality.note
    # Only the parent has a split date to check, whichever was added first.
    assert overview.twr_quality.link_path == f"/holdings?instrument={inst_id}"
    conn.close()


def test_an_unrecorded_split_keeps_other_twr_reasons_from_before_it(tmp_path: Path) -> None:
    # Its cost is unknown and no price reaches back to 10 January.
    _cfg, conn, inst_id = _split_env(tmp_path, [("TRANSFER_IN", "2024-01-10", "10", "0", "0")])
    with write_tx(conn):
        _, other_id = _add_us_holding(conn, trades=[("BUY", "2024-01-16", "1", "180.00", "180.00")])
    _add_price(conn, other_id, "2024-01-16", "180")
    _sync_split(conn, inst_id)
    ledger = load_ledger(conn, as_of=_SPLIT_END)

    assert COST_UNKNOWN in returns_left_out(ledger).twr_reasons[inst_id]
    assert twr_and_series(ledger, _YEAR_START, date(2024, 5, 31)).twr_pct == Decimal("3.0")
    conn.close()


def test_shares_a_merger_credits_after_an_unrecorded_split_leave_the_value_unknown(
    tmp_path: Path,
) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path)
    old_id = _add_company(conn, "Absorbed")
    with write_tx(conn):
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
            "settle_date, quantity, price, amount, fees, currency, source_kind, dedup_key, "
            "occurrence_index, detail, created_at) SELECT 'BUY', account_id, ?, '2024-01-16', "
            "'2024-01-16', '20', '100', '2000', '0', 'USD', 'manual', 'absorbed-1', 0, '{}', "
            "'2026-01-01' FROM ledger_events WHERE instrument_id = ?",
            (old_id, inst_id),
        )
    create_action(
        conn,
        parse_draft(
            instrument_id=old_id,
            action_kind="MERGER",
            ex_date="2024-09-16",
            ratio_num="5",
            ratio_den="1",
            new_instrument_id=inst_id,
        ),
    )
    _sync_split(conn, inst_id)

    _ledger, holding = _holding_at(conn, inst_id)

    assert (holding.units, holding.market_value) == (110, None)
    assert _reasons(conn, inst_id)[PRICE_MISSING].detail == _SPLIT_UNRECORDED
    conn.close()


def test_a_split_share_with_no_prices_is_counted_once_and_not_blamed_on_a_sale(
    tmp_path: Path,
) -> None:
    cfg, conn, inst_id = _split_env(
        tmp_path,
        [
            ("OPENING_LOT", "2024-01-16", "10", "0", "0"),
            ("TRANSFER_IN", "2024-09-16", "100", "0", "0"),
        ],
    )
    with write_tx(conn):
        _, other_id = _add_us_holding(conn, trades=[("BUY", "2024-01-16", "1", "180.00", "180.00")])
        conn.execute(
            "UPDATE instruments SET metadata = ? WHERE id = ?",
            ('{"yahoo_us_unrecorded_split_dates": ["2024-06-10"]}', inst_id),
        )
    _add_price(conn, other_id, "2024-01-16", "180")
    ledger = load_ledger(conn, as_of=_SPLIT_END)

    overview = compute_overview(
        ledger, conn, cfg, pan=None, bucket="all", period="ALL", today=_SPLIT_END
    )
    assert "sale or transfer out" not in overview.lead_sentence
    assert (
        "XIRR and TWR also leave out 1 instrument with a split that isn't recorded."
        in overview.lead_sentence
    )
    holdings = compute_holdings(ledger)
    quality = returns_quality(
        returns_left_out(ledger),
        holdings,
        {h.instrument_id: holding_quality(ledger, h) for h in holdings},
        ledger=ledger,
        reconcile_rows=[],
        mode="twr",
        extra_split_excluded_ids=twr_and_series(ledger, _SPLIT_END, _SPLIT_END).split_excluded_ids,
    )
    assert [r.count for r in quality.reasons if r.code == UNRECORDED_US_SPLIT] == [1]

    # In May the split hadn't happened, so only the price is missing.
    in_may = returns_left_out(load_ledger(conn, as_of=date(2024, 5, 31)))
    assert UNRECORDED_US_SPLIT not in in_may.reasons[inst_id]
    conn.close()


def test_an_older_split_from_before_any_price_does_not_hide_earlier_returns(tmp_path: Path) -> None:
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_BEFORE_SPLIT, _BUY_AFTER_SPLIT])
    _sync_split(conn, inst_id)
    with write_tx(conn):
        conn.execute(
            "UPDATE instruments SET metadata = json_set(metadata, "
            "'$.yahoo_us_unrecorded_split_dates', json(?)) WHERE id = ?",
            ('["2021-07-20", "2024-06-10"]', inst_id),
        )
    ledger = load_ledger(conn, as_of=_SPLIT_END)

    assert twr_and_series(ledger, _YEAR_START, date(2024, 5, 31)).twr_pct == Decimal("64.7")
    conn.close()


def test_schedule_fa_prices_each_persons_units_after_an_unrecorded_split(tmp_path: Path) -> None:
    # The first person bought only after the split; the second still holds the old count.
    _cfg, conn, inst_id = _split_env(tmp_path, [_BUY_AFTER_SPLIT])
    _add_second_person(conn, inst_id, _BUY_BEFORE_SPLIT)
    set_tax_residency(conn, PAN_A, "2024-25", True)
    _sync_split(conn, inst_id, end=_YEAR_END, every_day=True)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
            "VALUES (?, '2024-12-31', 'yahoo_us', '136', 'USD')",
            (inst_id,),
        )

    sheet, unpriced = _schedule_fa(conn, inst_id)

    assert _YEAR_END not in unpriced
    assert [r.closing.amount for r in sheet.rows] == [100 * 136 * 85]
    conn.close()
