"""Regression tests for real-deployment production fixes."""

from __future__ import annotations

import csv
import gzip
import io
import json
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
import zstandard as zstd
from fastapi.testclient import TestClient

from chavanni.core.analytics.lookthrough import compute_look_through
from chavanni.core.analytics.returns import twr_and_series
from chavanni.core.clock import IST, today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds import fund_costs
from chavanni.core.feeds.equity_metadata import parse_nse_index_csv, sync_equity_metadata
from chavanni.core.feeds.historical_equity import sync_historical_equity_prices
from chavanni.core.feeds.historical_mf import MAX_DECOMPRESSED_BYTES as HISTORICAL_MF_MAX_BYTES
from chavanni.core.feeds.historical_mf import sync_historical_mf_navs
from chavanni.core.feeds.mf_portfolios import MAX_DECOMPRESSED_BYTES, sync_mf_portfolios
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import latest_price, load_ledger
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name


def _auth_client(tmp_path: Path) -> tuple[Config, TestClient]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    conn.close()
    app = create_app(cfg)
    client = TestClient(app, base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return cfg, client


def test_empty_db_has_no_feed_or_backup_attention_items_until_data_exists(tmp_path: Path) -> None:
    cfg, client = _auth_client(tmp_path)

    with client:
        ov_empty = client.get("/api/overview").json()
        assert ov_empty["freshness_chips"] == []

        health_empty = client.get("/api/data-health").json()
        assert health_empty["empty"] is True
        assert health_empty["summary"]["attention_count"] == 0
        assert [
            i for i in health_empty["items"] if i["category"] in ("feed", "backup", "source")
        ] == []

        # Once a statement is imported, feed freshness chips and backup/feed health checks appear.
        conn = connect_rw(cfg.db_path)
        z_csv = (
            b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
            b"INFY,INE009A01021,2026-04-10,NSE,buy,5,1800.00,T1\n"
        )
        prev = preview_import(conn, z_csv, "tradebook.csv")
        commit_import(
            conn,
            cfg,
            prev,
            z_csv,
            pan_confirmations={u.account_key: "ABCDE1234F" for u in prev.unconfirmed_accounts},
        )
        conn.close()

        ov_pop = client.get("/api/overview").json()
        kinds = {c["source_kind"] for c in ov_pop["freshness_chips"]}
        assert {"sync-nav", "sync-bhavcopy", "sync-benchmark"} <= kinds

        # Feed chips remain consistent when filtering to an empty bucket or another PAN.
        ov_mf = client.get("/api/overview", params={"bucket": "mutual_funds"}).json()
        assert {"sync-nav", "sync-bhavcopy", "sync-benchmark"} <= {
            c["source_kind"] for c in ov_mf["freshness_chips"]
        }
        other_pan_res = client.post(
            "/api/settings/pans",
            json={"pan": "ZZZZZ9999Z", "label": "Spouse"},
            headers={"Origin": "https://localhost"},
        )
        assert other_pan_res.status_code == 200
        other_pan_id = other_pan_res.json()["pan_id"]
        ov_other_pan = client.get("/api/overview", params={"pan_id": other_pan_id}).json()
        assert {"sync-nav", "sync-bhavcopy", "sync-benchmark"} <= {
            c["source_kind"] for c in ov_other_pan["freshness_chips"]
        }


def test_feed_freshness_chips_consistent_with_generic_csv_and_empty_filters(tmp_path: Path) -> None:
    """Chavanni CSV emits no import-source chip; feed chips must still stay consistent across filters."""
    cfg, client = _auth_client(tmp_path)
    conn = connect_rw(cfg.db_path)
    generic_csv = (
        b"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        b"My Broker,ABCDE1234F,equity,INE009A01021,INFY,Infosys Ltd,BUY,2026-04-10,5,1800.00,9000.00,0\n"
    )
    prev = preview_import(conn, generic_csv, "trades.csv")
    commit_import(
        conn,
        cfg,
        prev,
        generic_csv,
        pan_confirmations={u.account_key: "ABCDE1234F" for u in prev.unconfirmed_accounts},
    )
    conn.close()

    with client:
        ov_all = client.get("/api/overview").json()
        assert {"sync-nav", "sync-bhavcopy", "sync-benchmark"} <= {
            c["source_kind"] for c in ov_all["freshness_chips"]
        }
        ov_mf = client.get("/api/overview", params={"bucket": "mutual_funds"}).json()
        assert {"sync-nav", "sync-bhavcopy", "sync-benchmark"} <= {
            c["source_kind"] for c in ov_mf["freshness_chips"]
        }
        other_pan_res = client.post(
            "/api/settings/pans",
            json={"pan": "ZZZZZ9999Z", "label": "Spouse"},
            headers={"Origin": "https://localhost"},
        )
        assert other_pan_res.status_code == 200
        ov_other_pan = client.get(
            "/api/overview", params={"pan_id": other_pan_res.json()["pan_id"]}
        ).json()
        assert {"sync-nav", "sync-bhavcopy", "sync-benchmark"} <= {
            c["source_kind"] for c in ov_other_pan["freshness_chips"]
        }

        health_pop = client.get("/api/data-health").json()
        assert health_pop["empty"] is False
        codes = {i["code"] for i in health_pop["items"]}
        assert "feed_stale" in codes
        assert "backup_missing" in codes


def test_freshness_chips_omit_unimported_sources_and_track_imported(tmp_path: Path) -> None:
    cfg, client = _auth_client(tmp_path)
    conn = connect_rw(cfg.db_path)

    # Import only Zerodha CSV; never import CDSL DPC9 or CAS PDF
    z_csv = (
        b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
        b"INFY,INE009A01021,2026-04-10,NSE,buy,5,1800.00,T1\n"
    )
    prev = preview_import(conn, z_csv, "tradebook.csv")
    commit_import(
        conn,
        cfg,
        prev,
        z_csv,
        pan_confirmations={u.account_key: "ABCDE1234F" for u in prev.unconfirmed_accounts},
    )
    conn.close()

    with client:
        ov = client.get("/api/overview").json()
        kinds = {c["source_kind"]: c for c in ov["freshness_chips"]}
        assert "zerodha_tradebook" in kinds
        assert kinds["zerodha_tradebook"]["stale"] is False
        assert "cdsl_dpc9" not in kinds
        assert "cas_cams" not in kinds
        assert {"sync-nav", "sync-bhavcopy", "sync-benchmark"} <= set(kinds.keys())

        # Now import a CDSL DPC9 file; chip appears and is fresh today, stale if backdated 60 days
        conn = connect_rw(cfg.db_path)
        dpc9 = (
            b"01~1208160012345678~ABCDE1234F~2026-10-31\n"
            b"05~INE009A01021~INFOSYS LTD~CR~2026-04-10~5~1800.00\n"
            b"04~INE009A01021~INFOSYS LTD~5~9000.00~2026-10-31\n"
        )
        prev2 = preview_import(conn, dpc9, "cdsl.dpc9")
        res2 = commit_import(conn, cfg, prev2, dpc9)
        conn.close()

        ov2 = client.get("/api/overview").json()
        kinds2 = {c["source_kind"]: c for c in ov2["freshness_chips"]}
        assert "cdsl_dpc9" in kinds2
        assert kinds2["cdsl_dpc9"]["stale"] is False
        assert kinds2["cdsl_dpc9"]["age_days"] == 0

        # Backdate the CDSL DPC9 import beyond staleness threshold (35d) -> stale=True.
        # Stored as UTC, but its business date is the IST date (noon IST is unambiguous).
        conn = connect_rw(cfg.db_path)
        old_ts = (
            datetime.combine(today_ist() - timedelta(days=60), time(12, 0), tzinfo=IST).astimezone(UTC).isoformat()
        )
        with write_tx(conn):
            conn.execute("UPDATE import_files SET imported_at = ? WHERE id = ?", (old_ts, res2.import_file_id))
        conn.close()

        ov3 = client.get("/api/overview").json()
        kinds3 = {c["source_kind"]: c for c in ov3["freshness_chips"]}
        assert kinds3["cdsl_dpc9"]["stale"] is True
        assert kinds3["cdsl_dpc9"]["age_days"] == 60


def _write_zst_sqlite(db_path: Path, zst_path: Path, setup_fn) -> None:
    ext = sqlite3.connect(str(db_path))
    setup_fn(ext)
    ext.commit()
    ext.close()
    zst_path.write_bytes(zstd.ZstdCompressor().compress(db_path.read_bytes()))


def test_mf_portfolios_captn3m0_schema_overlap_and_error_on_unknown(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)

    now = "2026-12-01T00:00:00Z"
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Self', 1, ?)",
            (now,),
        )
        acc_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('mf_folio', 'PPFAS', '12345', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        demat_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('demat', 'Zerodha', 'Z1', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        mf1 = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, amfi_code, exchange, name, amc, category, sub_category, currency) "
                "VALUES ('mutual_fund', 'INF879O01027', '122639', 'AMFI', 'Parag Parikh Flexi Cap Fund - Direct Plan - Growth', 'PPFAS Mutual Fund', 'Equity Scheme', 'Flexi Cap Fund', 'INR')"
            ).lastrowid
        )
        mf2 = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, amfi_code, exchange, name, amc, category, sub_category, currency) "
                "VALUES ('mutual_fund', 'INF109K01Z48', '120586', 'AMFI', 'ICICI Prudential Bluechip Fund - Direct Plan - Growth', 'ICICI Prudential Mutual Fund', 'Equity Scheme', 'Large Cap Fund', 'INR')"
            ).lastrowid
        )
        mf_fof = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, amfi_code, exchange, name, amc, currency) "
                "VALUES ('mutual_fund', 'INF247L01718', '145552', 'AMFI', 'Motilal Oswal Nasdaq 100 FOF - Direct Plan - Growth', 'Motilal Oswal', 'INR')"
            ).lastrowid
        )
        eq1 = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE040A01034', 'HDFCBANK', 'NSE', 'HDFC Bank Ltd', 'INR')"
            ).lastrowid
        )
        for iid, aid, amt, qty, px in [
            (mf1, acc_id, "100000", "1000", "100"),
            (mf2, acc_id, "100000", "1000", "100"),
            (mf_fof, acc_id, "50000", "1000", "50"),
            (eq1, demat_id, "20000", "10", "2000"),
        ]:
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
                "VALUES ('BUY', ?, ?, '2026-04-01', ?, ?, ?, '0', 'manual', ?, 0, ?)",
                (aid, iid, qty, px, amt, f"k_{iid}", now),
            )
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, currency) VALUES (?, '2026-12-15', 'amfi_nav', ?, 'INR')",
                (iid, px),
            )

    zst_path = tmp_path / "portfolio.db.zst"

    def _build_captn3m0(ext: sqlite3.Connection) -> None:
        ext.execute("CREATE TABLE schemes (scheme_id TEXT PRIMARY KEY, amc TEXT, name TEXT)")
        ext.execute(
            "CREATE TABLE holdings (scheme_id TEXT, period TEXT, as_on TEXT, section TEXT, subsection TEXT, "
            "name TEXT, isin TEXT, industry_rating TEXT, quantity REAL, market_value_lakh REAL, pct_nav REAL, ytm REAL)"
        )
        ext.executemany(
            "INSERT INTO schemes VALUES (?, ?, ?)",
            [
                ("PPFAS_FLEXI", "PPFAS Mutual Fund", "Parag Parikh Flexi Cap Fund"),
                ("ICICI_BLUE", "ICICI Prudential Mutual Fund", "ICICI Pru Bluechip Fund"),
                ("MOTILAL_NASDAQ_ACTIVE", "Motilal Oswal", "Motilal Oswal Nasdaq 100"),  # Must NOT match FoF
            ],
        )
        # PPFAS: old period 2026-10 + latest period 2026-11 (percentage pct_nav, hedged & debt rows)
        ext.executemany(
            "INSERT INTO holdings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("PPFAS_FLEXI", "2026-10", "2026-10-31", "Equity & Equity Related", "Listed", "HDFC Bank Ltd", "INE040A01034", "Banks", 100, 10, 5.0, None),
                ("PPFAS_FLEXI", "2026-11", "2026-11-30", "Equity & Equity Related", "Listed", "HDFC Bank Ltd", "INE040A01034", "Banks", 100, 10, 8.5, None),
                ("PPFAS_FLEXI", "2026-11", "2026-11-30", "Equity & Equity Related", "Listed", "Infosys Ltd", "INE009A01021", "IT - Software", 50, 8, 6.0, None),
                ("PPFAS_FLEXI", "2026-11", "2026-11-30", "Derivatives", "Stock Futures", "HDFC Bank Futures", "INE040A01034_FUT", "Banks", 10, 2, 4.0, None),
                ("PPFAS_FLEXI", "2026-11", "2026-11-30", "Debt", "TREPS", "TREPS", "TREPS0001", "Sovereign", 1, 5, 5.0, 6.5),
                # ICICI Bluechip: fractional weights (0.075, 0.05 -> scaled x100 to 7.5%, 5.0%)
                ("ICICI_BLUE", "2026-11", "2026-11-30", "Equity & Equity Related", "Listed", "HDFC Bank Ltd", "INE040A01034", "Banks", 100, 10, 0.075, None),
                ("ICICI_BLUE", "2026-11", "2026-11-30", "Equity & Equity Related", "Listed", "ICICI Bank Ltd", "INE090A01021", "Banks", 80, 9, 0.05, None),
                # Motilal non-FoF should not match FoF
                ("MOTILAL_NASDAQ_ACTIVE", "2026-11", "2026-11-30", "Equity & Equity Related", "Listed", "Reliance Ind", "INE002A01018", "Oil, Gas & Consumable Fuels", 10, 5, 10.0, None),
            ],
        )

    _write_zst_sqlite(tmp_path / "ext_port.db", zst_path, _build_captn3m0)
    res = sync_mf_portfolios(conn, local_zst_path=zst_path)
    assert res["held_schemes"] == 3
    assert res["matched_schemes"] == 2
    assert res["holdings_upserted"] == 6
    assert res["equity_sectors_backfilled"] >= 1

    # Direct equity HDFC Bank sector was backfilled from portfolio disclosures
    hdfc_sec = conn.execute("SELECT sector FROM instruments WHERE id = ?", (eq1,)).fetchone()["sector"]
    assert hdfc_sec == "Banks"

    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    lt = compute_look_through(ledger)
    assert len([f for f in lt.funds if f.status in ("covered", "partial")]) == 2
    assert lt.effective_stocks is not None and lt.effective_stocks > Decimal("1")
    assert lt.top_10_concentration_pct is not None and lt.top_10_concentration_pct > Decimal("0")
    pair = next(
        c for c in lt.overlap_matrix if c.scheme_a_id == mf1 and c.scheme_b_id == mf2
    )
    assert pair.common_stocks == 1
    assert pair.overlap_pct == Decimal("7.5")
    assert any(s.label == "Banks" for s in lt.sector_allocation)

    # Safety cap allows >1.5 GiB portfolio.db and enforces max_decompressed_bytes
    assert MAX_DECOMPRESSED_BYTES >= 4 * 1024 * 1024 * 1024
    with pytest.raises(ValueError, match="Decompressed portfolio.db exceeds safety cap"):
        sync_mf_portfolios(conn, local_zst_path=zst_path, max_decompressed_bytes=1024)

    # Streaming HTTP path via MockTransport
    zst_bytes = zst_path.read_bytes()

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return httpx.Response(
                200,
                json={
                    "assets": [
                        {
                            "name": "portfolio.db.zst",
                            "browser_download_url": "https://downloads.example.test/portfolio.db.zst",
                        }
                    ]
                },
            )
        if request.url.host == "downloads.example.test":
            return httpx.Response(200, content=zst_bytes)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_mock_handler)) as mock_http:
        http_res = sync_mf_portfolios(conn, http=mock_http)
    assert http_res["matched_schemes"] == 2
    assert http_res["holdings_upserted"] == 6

    # Unsupported schema raises RuntimeError instead of silently succeeding with 0 rows
    bad_zst = tmp_path / "bad_port.db.zst"
    _write_zst_sqlite(tmp_path / "bad.db", bad_zst, lambda c: c.execute("CREATE TABLE weird (x INT)"))
    with pytest.raises(RuntimeError, match="Unsupported portfolio.db schema"):
        sync_mf_portfolios(conn, local_zst_path=bad_zst)
    conn.close()


def test_equity_metadata_sync_and_lookthrough_fallbacks(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)

    now = "2026-12-01T00:00:00Z"
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Self', 1, ?)",
            (now,),
        )
        demat_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('demat', 'Zerodha', 'Z1', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        mf_acc_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('mf_folio', 'PPFAS', '111', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        # Direct stock with NULL sector/cap -> enriched by Nifty 100
        tcs_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE467B01029', 'TCS', 'NSE', 'Tata Consultancy Services Ltd', 'INR')"
            ).lastrowid
        )
        # Midcap stock -> enriched by Nifty Midcap 150
        pers_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE262H01021', 'PERSISTENT', 'NSE', 'Persistent Systems Ltd', 'INR')"
            ).lastrowid
        )
        # Direct stock NOT in NSE CSV, but present in MF holdings with sector -> must NOT stay Unclassified
        niche_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE999Z01099', 'NICHECO', 'NSE', 'Niche Co Ltd', 'INR')"
            ).lastrowid
        )
        # Truly unknown direct stock -> must remain Unclassified for BOTH sector & market_cap
        unk_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE000Z01001', 'UNKCO', 'NSE', 'Unknown Co Ltd', 'INR')"
            ).lastrowid
        )
        # Equity ETF -> enriched by classify_etf_metadata
        etf_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, category, sub_category, currency) "
                "VALUES ('etf', 'INF740KA1EU7', 'BANKBEES', 'NSE', 'Nippon India ETF Bank BeES', "
                "'Exchange Traded Funds (ETFs)', 'Equity ETF', 'INR')"
            ).lastrowid
        )
        # Mutual Fund holding TCS (with no market_cap on mf_portfolio_holdings row) + NICHECO (with sector)
        mf_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, exchange, name, category, sub_category, currency) "
                "VALUES ('mutual_fund', 'INF879O01027', 'AMFI', 'Parag Parikh Flexi Cap Fund - Direct Growth', 'Equity Scheme', 'Flexi Cap Fund', 'INR')"
            ).lastrowid
        )
        for iid, aid, qty, px in [
            (tcs_id, demat_id, "10", "4000"),
            (pers_id, demat_id, "10", "5000"),
            (niche_id, demat_id, "10", "1000"),
            (unk_id, demat_id, "10", "500"),
            (etf_id, demat_id, "100", "500"),
            (mf_id, mf_acc_id, "1000", "100"),
        ]:
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
                "VALUES ('BUY', ?, ?, '2026-04-01', ?, ?, ?, '0', 'manual', ?, 0, ?)",
                (aid, iid, qty, px, str(Decimal(qty) * Decimal(px)), f"k_{iid}", now),
            )
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, currency) VALUES (?, '2026-12-15', 'nse_bhavcopy', ?, 'INR')",
                (iid, px),
            )
        conn.executemany(
            "INSERT INTO mf_portfolio_holdings (scheme_id, month, holding_isin, holding_name, weight, asset_type, sector, is_hedged, source) "
            "VALUES (?, '2026-11', ?, ?, ?, 'equity', ?, 0, 'india_mf_info')",
            [
                (mf_id, "INE467B01029", "Tata Consultancy Services Ltd", "10.0", "Information Technology"),
                (mf_id, "INE999Z01099", "Niche Co Ltd", "5.0", "Capital Goods"),
            ],
        )

    csv_n100 = (
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Tata Consultancy Services Ltd.,Information Technology,TCS,EQ,INE467B01029\n"
    )
    csv_m150 = (
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Persistent Systems Ltd.,Information Technology,PERSISTENT,EQ,INE262H01021\n"
    )
    assert len(parse_nse_index_csv(csv_n100)) == 1

    res = sync_equity_metadata(
        conn,
        csv_overrides={
            "ind_nifty100list.csv": csv_n100,
            "ind_niftymidcap150list.csv": csv_m150,
        },
    )
    assert res["indices_fetched"] == 2
    assert res["instruments_updated"] == 2
    assert res["mf_holdings_updated"] >= 1
    assert res["etfs_classified"] == 1

    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    lt = compute_look_through(ledger)
    by_isin = {u.isin: u for u in lt.underlying_stocks}

    assert by_isin["INE467B01029"].sector == "Information Technology"
    assert by_isin["INE467B01029"].market_cap == "Large Cap"
    assert by_isin["INE262H01021"].sector == "Information Technology"
    assert by_isin["INE262H01021"].market_cap == "Mid Cap"
    assert by_isin["INE999Z01099"].sector == "Capital Goods"
    assert by_isin["INE999Z01099"].market_cap == "Unclassified"
    assert by_isin["INE000Z01001"].sector == "Unclassified"
    assert by_isin["INE000Z01001"].market_cap == "Unclassified"
    # An ETF without a disclosure is uncovered, never a company row in the look-through table.
    assert "INF740KA1EU7" not in by_isin
    etf_row = next(f for f in lt.funds if f.instrument_id == etf_id)
    assert etf_row.status == "uncovered" and etf_row.reason_code == "no_disclosure"
    assert conn.execute(
        "SELECT sector, market_cap FROM instruments WHERE id = ?", (etf_id,)
    ).fetchone()["sector"] == "Financial Services"
    conn.close()


def test_equity_metadata_refreshes_a_stored_market_cap(tmp_path: Path) -> None:
    # A later NSE list can move a held share from Midcap 150 to Nifty 100 (#597).
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    now = "2026-12-01T00:00:00Z"
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Self', 1, ?)",
            (now,),
        )
        demat_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('demat', 'Zerodha', 'Z1', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        pers_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE262H01021', 'PERSISTENT', 'NSE', 'Persistent Systems Ltd', 'INR')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
            "VALUES ('BUY', ?, ?, '2026-04-01', '10', '5000', '50000', '0', 'manual', 'k_pers', 0, ?)",
            (demat_id, pers_id, now),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, currency) VALUES (?, '2026-12-15', 'nse_bhavcopy', '5000', 'INR')",
            (pers_id,),
        )

    csv_mid = (
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Persistent Systems Ltd.,Information Technology,PERSISTENT,EQ,INE262H01021\n"
    )
    csv_large = (
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Persistent Systems Ltd.,Capital Goods,PERSISTENT,EQ,INE262H01021\n"
    )
    first = sync_equity_metadata(conn, csv_overrides={"ind_niftymidcap150list.csv": csv_mid})
    assert first["instruments_updated"] == 1
    row = conn.execute("SELECT sector, market_cap FROM instruments WHERE id = ?", (pers_id,)).fetchone()
    assert tuple(row) == ("Information Technology", "Mid Cap")

    second = sync_equity_metadata(conn, csv_overrides={"ind_nifty100list.csv": csv_large})
    assert second["instruments_updated"] == 1
    row = conn.execute("SELECT sector, market_cap FROM instruments WHERE id = ?", (pers_id,)).fetchone()
    assert tuple(row) == ("Capital Goods", "Large Cap")
    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    held = next(u for u in compute_look_through(ledger).underlying_stocks if u.isin == "INE262H01021")
    assert held.market_cap == "Large Cap"
    assert held.sector == "Capital Goods"

    # A later list that does not name the share leaves the stored classification.
    third = sync_equity_metadata(
        conn,
        csv_overrides={
            "ind_nifty100list.csv": (
                "Company Name,Industry,Symbol,Series,ISIN Code\n"
                "Tata Consultancy Services Ltd.,Information Technology,TCS,EQ,INE467B01029\n"
            )
        },
    )
    assert third["instruments_updated"] == 0
    row = conn.execute("SELECT sector, market_cap FROM instruments WHERE id = ?", (pers_id,)).fetchone()
    assert tuple(row) == ("Capital Goods", "Large Cap")
    conn.close()


def test_equity_metadata_fails_when_no_index_list_can_be_read(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    now = "2026-12-01T00:00:00+00:00"
    with write_tx(conn):
        conn.execute("INSERT INTO pans (pan, label, created_at) VALUES ('ABCDE1234F', 'Test', ?)", (now,))
        account_id = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES ('broker', 'ZERODHA', 'Z1', 'ABCDE1234F', ?)",
            (now,),
        ).lastrowid
        etf_id = conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, name, category, sub_category) "
            "VALUES ('etf', 'INF204KB14I2', 'NIFTYBEES', 'Nippon India ETF Nifty 50 BeES', "
            "'Exchange Traded Funds (ETFs)', 'Equity ETF')"
        ).lastrowid
        conn.execute(
            "INSERT INTO ledger_events (account_id, instrument_id, event_type, trade_date, quantity, price, "
            "amount, fees, source_kind, dedup_key, created_at) "
            "VALUES (?, ?, 'BUY', '2025-01-01', '1', '200', '200', '0', 'manual', 'k1', ?)",
            (account_id, etf_id, now),
        )
    refused = httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(403)))
    with refused, pytest.raises(RuntimeError, match="HTTP 403"):
        sync_equity_metadata(conn, refused)
    # Classifying an ETF needs no download, so it is still saved.
    row = conn.execute("SELECT sector, market_cap FROM instruments WHERE id = ?", (etf_id,)).fetchone()
    assert tuple(row) == ("Broad Market Index (ETF)", "Large Cap")
    conn.close()


def test_historical_mf_equity_backfill_split_unadjust_and_smooth_twr(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)

    now = "2026-12-01T00:00:00Z"
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Self', 1, ?)",
            (now,),
        )
        demat_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('demat', 'Zerodha', 'Z1', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        mf_acc_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('mf_folio', 'PPFAS', '111', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        # PPFAS ISIN without amfi_code initially -> MFISINDb list return should resolve amfi_code 122639
        mf_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, exchange, name, currency) "
                "VALUES ('mutual_fund', 'INF879O01027', 'AMFI', 'Parag Parikh Flexi Cap Fund - Direct Plan - Growth', 'INR')"
            ).lastrowid
        )
        # Equity with a 2:1 split on 2026-06-01
        eq_ns = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE009A01021', 'INFY', 'NSE', 'Infosys Ltd', 'INR')"
            ).lastrowid
        )
        # BSE fallback equity
        eq_bo = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE999B01011', 'BSEONLY', 'NSE', 'BSE Only Co', 'INR')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
            "VALUES ('BUY', ?, ?, '2025-12-01', '100', '70.00', '7000.00', '0', 'cas_cams', 'mf1', 0, ?)",
            (mf_acc_id, mf_id, now),
        )
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
            "VALUES ('BUY', ?, ?, '2025-12-01', '10', '1000.00', '10000.00', '0', 'zerodha_tradebook', 'eq1', 0, ?)",
            (demat_id, eq_ns, now),
        )
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
            "VALUES ('BUY', ?, ?, '2026-01-15', '10', '100.00', '1000.00', '0', 'zerodha_tradebook', 'eq2', 0, ?)",
            (demat_id, eq_bo, now),
        )
        conn.execute(
            "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at) "
            "VALUES (?, 'SPLIT', '2026-06-01', '2', '1', 'manual', ?)",
            (eq_ns, now),
        )
        # Daily EOD Bhavcopy price on 2026-12-15 with prev_close (must NOT be shadowed by yahoo_historical)
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
            "VALUES (?, '2026-12-15', 'nse_bhavcopy', '600.00', '590.00', 'INR')",
            (eq_ns,),
        )

    # 1. Test historical_mf.py against local funds.db.zst with `funds` table (captn3m0 schema)
    funds_zst = tmp_path / "funds.db.zst"

    def _build_funds_db(ext: sqlite3.Connection) -> None:
        ext.execute("CREATE TABLE funds (scheme_code INTEGER, date TEXT, nav REAL)")
        ext.executemany(
            "INSERT INTO funds VALUES (?, ?, ?)",
            [
                (122639, "2026-03-31", "75.00"),
                (122639, "2026-06-30", "80.00"),
            ],
        )

    _write_zst_sqlite(tmp_path / "funds.db", funds_zst, _build_funds_db)
    mf_zst_res = sync_historical_mf_navs(conn, local_zst_path=funds_zst)
    assert mf_zst_res["prices_upserted"] == 2
    assert conn.execute("SELECT amfi_code FROM instruments WHERE id = ?", (mf_id,)).fetchone()["amfi_code"] == "122639"
    assert HISTORICAL_MF_MAX_BYTES >= 4 * 1024 * 1024 * 1024
    with pytest.raises(ValueError, match="historical-mf-data exceeds safety cap"):
        sync_historical_mf_navs(conn, local_zst_path=funds_zst, max_decompressed_bytes=1024)

    # 2. Test historical_mf.py via mocked mfapi.in
    mfapi_data = {
        "data": [
            {"date": "15-12-2025", "nav": "71.50"},
            {"date": "30-09-2026", "nav": "84.00"},
            {"date": "15-12-2026", "nav": "88.00"},
        ]
    }

    def _mf_handler(request: httpx.Request) -> httpx.Response:
        if "api.mfapi.in/mf/122639" in str(request.url):
            return httpx.Response(200, text=json.dumps(mfapi_data))
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_mf_handler)) as http:
        mf_api_res = sync_historical_mf_navs(conn, http=http)
    assert mf_api_res["prices_upserted"] == 3

    # 3. Test historical_equity.py via mocked Yahoo (.NS with split unadjustment + .BO fallback)
    ist = ZoneInfo("Asia/Kolkata")
    ts_pre1 = int(datetime(2026, 3, 30, 15, 30, tzinfo=ist).timestamp())
    ts_split = int(datetime(2026, 6, 1, 9, 15, tzinfo=ist).timestamp())
    ts_post = int(datetime(2026, 9, 30, 15, 30, tzinfo=ist).timestamp())
    ts_dec = int(datetime(2026, 12, 15, 15, 30, tzinfo=ist).timestamp())

    infy_yahoo = {
        "chart": {
            "result": [
                {
                    "timestamp": [ts_pre1, ts_post, ts_dec],
                    "indicators": {"quote": [{"close": [520.0, 560.0, 605.0]}]},
                    "events": {
                        "splits": {
                            "s1": {"date": ts_split, "numerator": 2, "denominator": 1}
                        }
                    },
                }
            ]
        }
    }
    bse_yahoo = {
        "chart": {
            "result": [
                {
                    "timestamp": [ts_pre1, ts_post, ts_dec],
                    "indicators": {"quote": [{"close": [105.0, 112.0, 118.0]}]},
                }
            ]
        }
    }

    def _eq_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "INFY.NS" in u:
            return httpx.Response(200, text=json.dumps(infy_yahoo))
        if "BSEONLY.NS" in u:
            return httpx.Response(404)
        if "BSEONLY.BO" in u:
            return httpx.Response(200, text=json.dumps(bse_yahoo))
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_eq_handler)) as http:
        eq_res = sync_historical_equity_prices(conn, http=http, as_of=date(2026, 12, 16))
    assert eq_res["synced_instruments"] == 2
    assert eq_res["failed_tickers"] == []

    # Verify pre-split close 520.0 was unadjusted x2 -> 1040.00 (matches 10 pre-split units = 10,400)
    pre_px = conn.execute(
        "SELECT price FROM prices WHERE instrument_id = ? AND as_of = '2026-03-30'", (eq_ns,)
    ).fetchone()["price"]
    assert Decimal(pre_px) == Decimal("1040.00")

    # Verify nse_bhavcopy on 2026-12-15 was NOT overwritten/shadowed
    ledger = load_ledger(conn, as_of=date(2026, 12, 16))
    pt_dec = latest_price(ledger, eq_ns, date(2026, 12, 15))
    assert pt_dec is not None
    assert pt_dec.source == "nse_bhavcopy"
    assert pt_dec.price == Decimal("600.00")
    assert pt_dec.prev_close == Decimal("590.00")

    # Verify TWR progresses smoothly across months rather than jumping solely in Dec 2026
    twr = twr_and_series(ledger, date(2025, 12, 1), date(2026, 12, 16))
    by_month = {p.as_of: p for p in twr.points}
    mar_twr = by_month[date(2026, 3, 31)].twr_pct
    sep_twr = by_month[date(2026, 9, 30)].twr_pct
    dec_twr = by_month[date(2026, 12, 16)].twr_pct
    assert Decimal("0") < mar_twr < sep_twr < dec_twr
    assert dec_twr - sep_twr < Decimal("15.0")

    # Verify missing-price carry-forward: BUY at 200 then partial SELL at 250 -> no sawtooth drop back to 200
    flat_dir = tmp_path / "flat_case"
    cfg2 = Config.load(data_dir=flat_dir / "data", config_dir=flat_dir / "cfg")
    cfg2.ensure_dirs()
    migrate(cfg2.db_path)
    conn2 = connect_rw(cfg2.db_path)
    with write_tx(conn2):
        conn2.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Self', 1, ?)",
            (now,),
        )
        d2 = int(
            conn2.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('demat', 'Zerodha', 'Z2', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        flat_id = int(
            conn2.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', 'INE777A01011', 'FLATCO', 'NSE', 'Flat Co', 'INR')"
            ).lastrowid
        )
        conn2.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
            "VALUES ('BUY', ?, ?, '2026-01-10', '10', '200.00', '2000.00', '0', 'zerodha_tradebook', 'flat1', 0, ?)",
            (d2, flat_id, now),
        )
        conn2.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
            "VALUES ('SELL', ?, ?, '2026-02-10', '5', '250.00', '1250.00', '0', 'zerodha_tradebook', 'flat2', 0, ?)",
            (d2, flat_id, now),
        )
    ledger2 = load_ledger(conn2, as_of=date(2026, 6, 30))
    flat_twr = twr_and_series(ledger2, date(2026, 1, 10), date(2026, 6, 30))
    post_sell = [p for p in flat_twr.points if p.as_of >= date(2026, 2, 10)]
    assert post_sell
    assert all(p.portfolio_value == Decimal("1250.00") for p in post_sell)
    conn2.close()
    conn.close()


def test_sync_all_triggers_equity_metadata_for_mf_only_portfolio(tmp_path: Path) -> None:
    from unittest.mock import MagicMock, patch

    from chavanni.core.jobs import _sync_all

    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    now = "2026-12-23T00:00:00Z"

    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Self', 1, ?)",
            (now,),
        )
        acc_id = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, created_at) "
                "VALUES ('mf_folio', 'PPFAS', '111', 'ABCDE1234F', 'single', ?)",
                (now,),
            ).lastrowid
        )
        mf_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, exchange, name, category, sub_category, currency) "
                "VALUES ('mutual_fund', 'INF879O01027', 'AMFI', 'Sample Equity MF', 'Equity Scheme', 'Flexi Cap Fund', 'INR')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees, source_kind, dedup_key, occurrence_index, created_at) "
            "VALUES ('BUY', ?, ?, '2026-12-01', '100', '50', '5000', '0', 'manual', 'mf_only_1', 0, ?)",
            (acc_id, mf_id, now),
        )
        # Only a non-share bond ISIN and a hedged share row: should NOT trigger sync_equity_metadata.
        conn.execute(
            "INSERT INTO mf_portfolio_holdings (scheme_id, month, holding_isin, holding_name, weight, asset_type, market_cap, is_hedged, source) "
            "VALUES (?, '2026-11', 'INE002A07015', 'Sample Bond', '10.0', 'debt', NULL, 0, 'india_mf_info')",
            (mf_id,),
        )
        conn.execute(
            "INSERT INTO mf_portfolio_holdings (scheme_id, month, holding_isin, holding_name, weight, asset_type, market_cap, is_hedged, source) "
            "VALUES (?, '2026-11', 'INE002A01018', 'Reliance Hedged', '5.0', 'equity', NULL, 1, 'india_mf_info')",
            (mf_id,),
        )

    mock_eq_meta = MagicMock(return_value={"mf_holdings_updated": 1})
    with (
        patch("chavanni.core.jobs._sync_nav_with_nps", return_value={}),
        patch("chavanni.core.jobs.sync_nse_bhavcopy", return_value={}),
        patch("chavanni.core.jobs.sync_nifty_benchmark", return_value={}),
        patch("chavanni.core.jobs.mf_portfolios_need_sync", return_value=False),
        patch("chavanni.core.jobs.sync_historical_mf_navs", return_value={}),
        patch("chavanni.core.jobs.sync_equity_metadata", mock_eq_meta),
    ):
        res_skip = _sync_all(conn, cfg)
        assert "sync_equity_metadata" not in res_skip
        assert mock_eq_meta.call_count == 0

        # Now add an unhedged equity share ISIN missing market_cap.
        with write_tx(conn):
            conn.execute(
                "INSERT INTO mf_portfolio_holdings (scheme_id, month, holding_isin, holding_name, weight, asset_type, market_cap, is_hedged, source) "
                "VALUES (?, '2026-11', 'INE002A01018', 'Reliance Industries', '8.0', 'equity', NULL, 0, 'india_mf_info')",
                (mf_id,),
            )

        res_run = _sync_all(conn, cfg)
        assert "sync_equity_metadata" in res_run
        assert mock_eq_meta.call_count == 1
    conn.close()



_COST_COLUMNS = (
    "scheme_code", "isin", "isin2", "scheme_name", "is_active", "ssd_exit_load", "ssd_doc_date",
    "ssd_withheld_fields", "ter_date", "ter_regular", "ter_direct", "source",
)


def _cost_row(code: str, **values: str) -> dict[str, str]:
    row = dict.fromkeys(_COST_COLUMNS, "")
    row.update(scheme_code=code, scheme_name=f"Made-up Fund {code}", source="MF", is_active="true")
    row.update(ter_date="2026-12-10", ter_regular="1.2", ter_direct="0.6")
    row.update(values)
    return row


def _cost_file(
    rows: list[dict[str, str]],
    *,
    filler: int = fund_costs.MIN_SCHEMES,
    columns: tuple[str, ...] = _COST_COLUMNS,
) -> bytes:
    """A whole feed file: the given rows plus enough others to pass the minimum."""
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    writer.writerows(_cost_row(str(9_000_000 + i)) for i in range(filler))
    return gzip.compress(text.getvalue().encode("utf-8"))


def _cost_http(body: bytes, seen: list[httpx.Request] | None = None) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, content=body)

    return httpx.Client(transport=httpx.MockTransport(handle))


def _cost_db(tmp_path: Path) -> sqlite3.Connection:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return connect_rw(cfg.db_path)


def _saved_costs(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [tuple(r) for r in conn.execute("SELECT * FROM fund_expense_ratios ORDER BY scheme_code")]


def test_expense_ratio_sync_keeps_mutual_funds_and_never_guesses_a_bad_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fund_costs, "today_ist", lambda: date(2026, 12, 15))
    conn = _cost_db(tmp_path)
    rows = [
        _cost_row(
            "100001",
            isin="inf000a02011",
            ter_regular="1.2345",
            ter_direct="0.0500",
            scheme_name='Made-up Fund, "Quoted"\nOver two lines',
        ),
        _cost_row("100002", isin2="INF000A02012", ter_regular="10", ter_direct="10.0001"),
        _cost_row("100003", ter_regular="0", ter_direct="-0.5", ter_date="2026-12-16"),
        _cost_row("100004", ter_regular="NaN", ter_direct="n/a", ter_date="soon"),
        _cost_row("100005", source="SIF"),
    ]
    seen: list[httpx.Request] = []

    res = fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file(rows), seen))

    assert [str(r.url) for r in seen] == [fund_costs.FUND_COSTS_URL]
    assert res == {
        "schemes_saved": fund_costs.MIN_SCHEMES + 4,
        "schemes_with_both_ratios": fund_costs.MIN_SCHEMES + 1,
        "schemes_with_exit_load": 0,
        "data_date": "2026-12-15",
    }
    saved = {r[0]: r[1:6] for r in _saved_costs(conn)}
    assert saved["100001"] == ("INF000A02011", None, "1.2345", "0.0500", "2026-12-10")
    assert saved["100002"] == (None, "INF000A02012", "10", None, "2026-12-10")
    assert saved["100003"] == (None, None, None, None, None)
    assert saved["100004"] == (None, None, None, None, None)
    assert "100005" not in saved
    conn.close()


def _saved_terms(conn: sqlite3.Connection) -> dict[str, tuple[object, ...]]:
    return {
        r[0]: tuple(r[1:])
        for r in conn.execute(
            "SELECT scheme_code, is_active, exit_load, exit_load_withheld, document_date "
            "FROM fund_expense_ratios"
        )
    }


def test_exit_load_terms_are_kept_word_for_word_and_a_bad_cell_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fund_costs, "today_ist", lambda: date(2026, 12, 15))
    conn = _cost_db(tmp_path)
    text = 'Within 12 months: 1%, "beyond" 10% of units.\r\n  After that: <b>Nil</b>'
    rows = [
        _cost_row("100001", ssd_exit_load=f"  {text}\n", ssd_doc_date="2026-09-01 13:54:38"),
        _cost_row("100002", ssd_exit_load="Nil", ssd_doc_date="not a date", is_active="false"),
        _cost_row(
            "100003",
            ssd_exit_load="left over",
            ssd_doc_date="2026-12-16 00:00:00",
            ssd_withheld_fields="shifted_at_source:expense_actual,exit_load,benchmark",
            is_active="maybe",
        ),
        _cost_row("100004", ssd_withheld_fields="shifted_at_source:expense_actual"),
    ]

    res = fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file(rows)))

    assert res["schemes_with_exit_load"] == 2
    saved = _saved_terms(conn)
    assert saved["100001"] == (1, text.replace("\r\n", "\n"), 0, "2026-09-01")
    assert saved["100002"] == (0, "Nil", 0, None)
    assert saved["100003"] == (0, None, 1, None)
    assert saved["100004"] == (1, None, 0, None)
    conn.close()


@pytest.mark.parametrize("dropped", ["is_active", "ssd_exit_load", "ssd_doc_date"])
def test_a_file_without_the_exit_load_columns_still_saves_ratios(
    tmp_path: Path, dropped: str
) -> None:
    conn = _cost_db(tmp_path)
    columns = tuple(c for c in _COST_COLUMNS if c != dropped)
    row = _cost_row("100001", ssd_exit_load="Nil", ssd_doc_date="2026-09-01 00:00:00")

    res = fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file([row], columns=columns)))

    assert res["schemes_with_exit_load"] == 0
    assert res["schemes_with_both_ratios"] == fund_costs.MIN_SCHEMES + 1
    # Downloaded, with nothing filed: not the NULLs of a download from before terms were kept.
    assert _saved_terms(conn)["100001"] == (None, None, 0, None)
    conn.close()


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (_cost_file([], columns=_COST_COLUMNS[:-2] + ("source",)), "has no ter_direct column"),
        (_cost_file([_cost_row("9000000")]), "repeated scheme code"),
        (_cost_file([_cost_row("")]), "missing or repeated scheme code"),
        (gzip.compress(gzip.decompress(_cost_file([])) + b"\xff\xfe"), "not valid UTF-8"),
        (_cost_file([])[:-200], "can't be unpacked"),
        (b"<html>not the file</html>", "can't be unpacked"),
        (_cost_file([], filler=fund_costs.MIN_SCHEMES - 1), "lists only 4999"),
    ],
)
def test_expense_ratio_sync_refuses_a_damaged_file_and_keeps_saved_ratios(
    tmp_path: Path, body: bytes, why: str
) -> None:
    conn = _cost_db(tmp_path)
    fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file([_cost_row("100001")])))
    before = _saved_costs(conn)

    with pytest.raises(RuntimeError, match=why):
        fund_costs.sync_fund_costs(conn, http=_cost_http(body))

    assert _saved_costs(conn) == before
    conn.close()


def test_expense_ratio_sync_refuses_a_first_file_with_hardly_any_ratios(tmp_path: Path) -> None:
    conn = _cost_db(tmp_path)
    blank = [
        _cost_row(str(i), ter_regular="", ter_direct="", ter_date="")
        for i in range(fund_costs.MIN_SCHEMES)
    ]
    with pytest.raises(RuntimeError, match="dated ratios for only 1 schemes"):
        fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file(blank, filler=1)))
    assert _saved_costs(conn) == []
    conn.close()


def test_expense_ratio_sync_refuses_a_file_under_half_of_what_is_saved_or_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _cost_db(tmp_path)
    fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file([], filler=12_000)))
    before = _saved_costs(conn)

    with pytest.raises(RuntimeError, match="lists only 5999"):
        fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file([], filler=5999)))
    for limit, why in (("_MAX_DOWNLOAD_BYTES", "is over"), ("_MAX_UNPACKED_BYTES", "unpacks to over")):
        with monkeypatch.context() as patched:
            patched.setattr(fund_costs, limit, 1024)
            with pytest.raises(RuntimeError, match=why):
                fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file([])))
    blank = [_cost_row(str(100_000 + i), ter_regular="", ter_direct="", ter_date="") for i in range(12_000)]
    with pytest.raises(RuntimeError, match="dated ratios for only 5000"):
        fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file(blank)))
    assert _saved_costs(conn) == before

    fund_costs.sync_fund_costs(conn, http=_cost_http(_cost_file([], filler=6000)))
    assert len(_saved_costs(conn)) == 6000
    conn.close()
