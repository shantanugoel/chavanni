"""Idempotent realistic Indian family demo dataset seeder (for QA, demos, and exploration)."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from chavanni.core import sample_examples as more
from chavanni.core.benchmark import TRI_SOURCE
from chavanni.core.clock import indian_fy, today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import write_tx
from chavanni.core.extensions.corporate_action_proposer import run_corporate_action_proposer
from chavanni.core.extensions.plugins import toggle_plugin
from chavanni.core.fx import previous_month_end
from chavanni.core.ingest.accounts import resolve_manual_account
from chavanni.core.ingest.parsers.cas_pdf import PARSER_VERSION as CAS_PARSER_VERSION
from chavanni.core.ingest.parsers.cdsl_dpc9 import PARSER_VERSION as CDSL_DPC9_PARSER_VERSION
from chavanni.core.ingest.parsers.zerodha import PARSER_VERSION as ZERODHA_PARSER_VERSION
from chavanni.core.ledger.fixed_deposits import (
    FIXED_DEPOSIT_KIND,
    create_deposit,
    fixed_deposit_terms,
)
from chavanni.core.ledger.mutations import insert_manual_event
from chavanni.core.ledger.user_actions import added_origin, record_added_row
from chavanni.core.review_queue import enqueue_statement
from chavanni.core.sample_examples import weekday
from chavanni.core.tax.residency import set_tax_residency

log = logging.getLogger(__name__)


def seed_demo_data(conn: sqlite3.Connection) -> dict[str, int]:
    """Seed an idempotent 2-PAN multi-crore Indian household portfolio if empty."""
    existing = conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0]
    if existing > 0:
        return {"already_seeded": 1, "events": int(existing)}

    now = datetime.now(UTC).isoformat()
    today = today_ist()
    fy_start = date(today.year if today.month >= 4 else today.year - 1, 4, 1)
    fy_prev_end = date(fy_start.year, 3, 31)
    start_month = date(today.year - 3, today.month, 1)

    with write_tx(conn):
        # 1. Family PANs
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, 1, ?)",
            ("ABCDE1234F", "Aarav (Primary)", now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, 0, ?)",
            ("FGHIJ5678K", "Meera (Spouse)", now),
        )

        # 2. Accounts
        accounts_spec = [
            ("mf_folio", "PPFAS Mutual Fund", "10293847/01", "ABCDE1234F"),
            ("mf_folio", "HDFC Mutual Fund", "44991122/18", "ABCDE1234F"),
            ("mf_folio", "UTI Mutual Fund", "77123456/09", "ABCDE1234F"),
            ("mf_folio", "ICICI Prudential Mutual Fund", "66778899/04", "ABCDE1234F"),
            ("mf_folio", "Kotak Mutual Fund", "55889900/12", "FGHIJ5678K"),
            ("mf_folio", "Axis Mutual Fund", "33445566/07", "FGHIJ5678K"),
            ("mf_folio", "Mirae Asset Mutual Fund", "88224466/15", "FGHIJ5678K"),
            ("demat", "Zerodha", "ZRD-AARAV-01", "ABCDE1234F"),
            ("demat", "Zerodha", "ZRD-MEERA-02", "FGHIJ5678K"),
            ("fixed_income", "EPFO", "MH/BAN/0045123", "ABCDE1234F"),
            ("fixed_income", "SBI PPF", "PPF-30991122", "FGHIJ5678K"),
            ("nps", "NPS Tier I", "110000000041", "ABCDE1234F"),
            ("nps", "NPS Tier II", "110000000041", "ABCDE1234F"),
            ("nps", "NPS Tier I", "220000000087", "FGHIJ5678K"),
        ]
        acc_ids: dict[str, int] = {}
        from chavanni.core.log_redaction import register_known_pran

        for kind, inst_name, ext_id, pan in accounts_spec:
            if kind == "nps":
                register_known_pran(ext_id)
            conn.execute(
                """
                INSERT OR IGNORE INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, owner_confirmed_at, status, created_at)
                VALUES (?, ?, ?, ?, 'single', ?, 'active', ?)
                """,
                (kind, inst_name, ext_id, pan, now, now),
            )
            acc_row = conn.execute(
                "SELECT id FROM accounts WHERE kind = ? AND institution = ? AND external_id = ?",
                (kind, inst_name, ext_id),
            ).fetchone()
            acc_ids[ext_id] = int(acc_row["id"])
            acc_ids[f"{kind}:{inst_name}:{ext_id}"] = int(acc_row["id"])

        # 3. Instruments (8 MFs, 12 Direct Stocks, Gold ETF, SGB, EPF, PPF, Benchmark)
        inst_specs = [
            # Mutual Funds
            ("PPFAS", "mutual_fund", "INF879O01027", "122639", None, "AMFI", "Parag Parikh Flexi Cap Fund - Direct Growth", "PPFAS Mutual Fund", "Equity Scheme", "Flexi Cap Fund", "direct", "growth", None, None, "0.63", Decimal("84.50")),
            ("HDFC_MID", "mutual_fund", "INF179K01XQ0", "118989", None, "AMFI", "HDFC Mid-Cap Opportunities Fund - Direct Growth", "HDFC Mutual Fund", "Equity Scheme", "Mid Cap Fund", "direct", "growth", None, None, "0.76", Decimal("188.40")),
            ("UTI_NIFTY", "mutual_fund", "INF789F01XA0", "120716", None, "AMFI", "UTI Nifty 50 Index Fund - Direct Growth", "UTI Mutual Fund", "Other Scheme", "Index Funds", "direct", "growth", None, None, "0.18", Decimal("164.20")),
            ("ICICI_BAL", "mutual_fund", "INF109K01Z48", "120256", None, "AMFI", "ICICI Prudential Equity & Debt Fund - Direct Growth", "ICICI Prudential Mutual Fund", "Hybrid Scheme", "Aggressive Hybrid Fund", "direct", "growth", None, None, "0.98", Decimal("382.50")),
            ("MIRAE_LARGE", "mutual_fund", "INF769K01BI1", "118834", None, "AMFI", "Mirae Asset Large & Midcap Fund - Direct Growth", "Mirae Asset Mutual Fund", "Equity Scheme", "Large & Mid Cap Fund", "direct", "growth", None, None, "0.56", Decimal("156.20")),
            ("KOTAK_ELSS", "mutual_fund", "INF174K01369", "120166", None, "AMFI", "Kotak ELSS Tax Saver Fund - Regular Growth", "Kotak Mutual Fund", "Equity Scheme", "ELSS", "regular", "growth", None, None, "1.78", Decimal("112.80")),
            ("AXIS_SMALL", "mutual_fund", "INF846K01K35", "125354", None, "AMFI", "Axis Small Cap Fund - Direct Growth", "Axis Mutual Fund", "Equity Scheme", "Small Cap Fund", "direct", "growth", None, None, "0.55", Decimal("104.30")),
            ("HDFC_LIQ", "mutual_fund", "INF179KB1HK0", "119091", None, "AMFI", "HDFC Liquid Fund - Direct Growth", "HDFC Mutual Fund", "Debt Scheme", "Liquid Fund", "direct", "growth", None, None, "0.20", Decimal("4980.00")),
            # Direct Indian Stocks & Gold ETF
            ("HDFCBANK", "equity", "INE040A01034", None, "HDFCBANK", "NSE", "HDFC Bank Ltd", None, "Equity", "Private Banks", None, None, "Financial Services", "Large Cap", None, Decimal("1785.00")),
            ("INFY", "equity", "INE009A01021", None, "INFY", "NSE", "Infosys Ltd", None, "Equity", "IT Services", None, None, "Information Technology", "Large Cap", None, Decimal("1920.00")),
            ("TCS", "equity", "INE467B01029", None, "TCS", "NSE", "Tata Consultancy Services Ltd", None, "Equity", "IT Services", None, None, "Information Technology", "Large Cap", None, Decimal("4190.00")),
            ("RELIANCE", "equity", "INE002A01018", None, "RELIANCE", "NSE", "Reliance Industries Ltd", None, "Equity", "Oil & Gas", None, None, "Energy", "Large Cap", None, Decimal("1295.00")),
            ("ICICIBANK", "equity", "INE090A01021", None, "ICICIBANK", "NSE", "ICICI Bank Ltd", None, "Equity", "Private Banks", None, None, "Financial Services", "Large Cap", None, Decimal("1310.00")),
            ("BHARTIARTL", "equity", "INE397D01024", None, "BHARTIARTL", "NSE", "Bharti Airtel Ltd", None, "Equity", "Telecom", None, None, "Telecom", "Large Cap", None, Decimal("1685.00")),
            ("LT", "equity", "INE018A01030", None, "LT", "NSE", "Larsen & Toubro Ltd", None, "Equity", "Engineering & Construction", None, None, "Industrials", "Large Cap", None, Decimal("3640.00")),
            ("M&M", "equity", "INE101A01026", None, "M&M", "NSE", "Mahindra & Mahindra Ltd", None, "Equity", "Automobiles", None, None, "Automobile", "Large Cap", None, Decimal("3045.00")),
            ("HAL", "equity", "INE066F01020", None, "HAL", "NSE", "Hindustan Aeronautics Ltd", None, "Equity", "Aerospace & Defense", None, None, "Industrials", "Mid Cap", None, Decimal("4420.00")),
            ("SUNPHARMA", "equity", "INE044A01036", None, "SUNPHARMA", "NSE", "Sun Pharmaceutical Industries Ltd", None, "Equity", "Pharmaceuticals", None, None, "Healthcare", "Large Cap", None, Decimal("1860.00")),
            ("ITC", "equity", "INE154A01025", None, "ITC", "NSE", "ITC Ltd", None, "Equity", "FMCG", None, None, "Consumer Staples", "Large Cap", None, Decimal("478.00")),
            ("WIPRO", "equity", "INE075A01022", None, "WIPRO", "NSE", "Wipro Ltd", None, "Equity", "IT Services", None, None, "Information Technology", "Large Cap", None, Decimal("262.00")),
            ("ASIANPAINT", "equity", "INE021A01026", None, "ASIANPAINT", "NSE", "Asian Paints Ltd", None, "Equity", "Paints", None, None, "Materials", "Large Cap", None, Decimal("2410.00")),
            ("GOLDBEES", "etf", "INF204KB17I5", None, "GOLDBEES", "NSE", "Nippon India ETF Gold BeES", "Nippon India", "Exchange Traded Funds (ETFs)", "Gold ETF", None, None, "Gold", "Commodity", "0.79", Decimal("64.80")),
            # SGB, EPF, PPF
            ("SGB", "sgb", "IN0020200195", None, "SGBSEP28VI", "NSE", "Sovereign Gold Bond 2.50% Sep 2028", "RBI", "Sovereign Gold Bond", "SGB", None, None, "Gold", "Sovereign", None, Decimal("7850.00")),
            ("EPF", "epf", None, None, "EPF-AARAV", "EPFO", "Employees' Provident Fund (Aarav)", "EPFO", "Provident Fund", "EPF", None, None, "Fixed Income", "Fixed Income", None, Decimal("1.00")),
            ("PPF", "ppf", None, None, "PPF-MEERA", "SBI", "Public Provident Fund (Meera)", "SBI", "Provident Fund", "PPF", None, None, "Fixed Income", "Fixed Income", None, Decimal("1.00")),
            # NPS schemes (made-up scheme codes and managers)
            ("NPS_E1", "nps", None, None, "DEMOE001", "NPS", "Suryodaya Pension Fund NPS Scheme E - Tier I", "Suryodaya Pension Fund", "NPS", "Tier I", None, None, None, None, None, Decimal("59.28")),
            ("NPS_C1", "nps", None, None, "DEMOC001", "NPS", "Suryodaya Pension Fund NPS Scheme C - Tier I", "Suryodaya Pension Fund", "NPS", "Tier I", None, None, None, None, None, Decimal("41.56")),
            ("NPS_E2", "nps", None, None, "DEMOE002", "NPS", "Northstar Pension Trust NPS Scheme E - Tier II", "Northstar Pension Trust", "NPS", "Tier II", None, None, None, None, None, Decimal("52.10")),
            # Benchmark
            ("NIFTY50", "benchmark", None, None, "NIFTY50", "NSE", "Nifty 50 TRI Proxy", None, "Index", "Benchmark", None, None, None, None, None, Decimal("24650.00")),
        ]

        inst_ids: dict[str, int] = {}
        latest_px: dict[str, Decimal] = {}
        for key, kind, isin, amfi, ticker, exch, name, amc, cat, sub, plan, opt, sec, mcap, ter, cur_px in inst_specs:
            existing_inst = (
                conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()
                if isin
                else conn.execute(
                    "SELECT id FROM instruments WHERE kind = ? AND ticker = ?", (kind, ticker)
                ).fetchone()
            )
            if existing_inst is not None:
                iid = int(existing_inst["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO instruments (
                        kind, isin, amfi_code, ticker, exchange, name, amc,
                        category, sub_category, plan_type, option_type, sector, market_cap, ter, currency
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'INR')
                    """,
                    (kind, isin, amfi, ticker, exch, name, amc, cat, sub, plan, opt, sec, mcap, ter),
                )
                iid = int(cur.lastrowid)
            inst_ids[key] = iid
            latest_px[key] = cur_px

        nps_meta = {
            "NPS_E1": {"scheme_code": "DEMOE001", "pension_fund_manager": "Suryodaya Pension Fund", "asset_class": "E", "tier": "I"},
            "NPS_C1": {"scheme_code": "DEMOC001", "pension_fund_manager": "Suryodaya Pension Fund", "asset_class": "C", "tier": "I"},
            "NPS_E2": {"scheme_code": "DEMOE002", "pension_fund_manager": "Northstar Pension Trust", "asset_class": "E", "tier": "II"},
        }
        for key, meta in nps_meta.items():
            conn.execute(
                "UPDATE instruments SET metadata = ? WHERE id = ?",
                (json.dumps(meta, sort_keys=True), inst_ids[key]),
            )

        # 31-Jan-2018 grandfathering FMVs for pre-2018 holdings
        conn.execute("INSERT OR IGNORE INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '24.85', 'amfi_seed')", (inst_ids["PPFAS"],))
        conn.execute("INSERT OR IGNORE INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '1810.00', 'nse_seed')", (inst_ids["HDFCBANK"],))
        conn.execute("INSERT OR IGNORE INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '1140.00', 'nse_seed')", (inst_ids["INFY"],))

        # Corporate actions: INFY 1:1 bonus (2018-09-04) & RELIANCE 1:1 bonus (2024-10-28)
        conn.execute(
            """
            INSERT OR IGNORE INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at)
            VALUES (?, 'BONUS', '2018-09-04', '1', '1', 'nse_corporate', ?)
            """,
            (inst_ids["INFY"], now),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at)
            VALUES (?, 'BONUS', '2024-10-28', '1', '1', 'nse_corporate', ?)
            """,
            (inst_ids["RELIANCE"], now),
        )

        # Distinct price-trajectory profiles per instrument over 37 months for crisp TWR vs benchmark chart
        curve_profile: dict[str, tuple[str, int]] = {
            "PPFAS": ("0.63", 0),
            "HDFC_MID": ("0.58", 1),
            "UTI_NIFTY": ("0.73", 2),
            "ICICI_BAL": ("0.66", 3),
            "MIRAE_LARGE": ("0.64", 4),
            "KOTAK_ELSS": ("0.71", 1),
            "AXIS_SMALL": ("0.60", 2),
            "HDFC_LIQ": ("0.81", 0),
            "HDFCBANK": ("0.84", 3),
            "INFY": ("0.76", 4),
            "TCS": ("0.79", 1),
            "RELIANCE": ("0.78", 2),
            "ICICIBANK": ("0.68", 0),
            "BHARTIARTL": ("0.56", 1),
            "LT": ("0.62", 3),
            "M&M": ("0.54", 4),
            "HAL": ("0.48", 2),
            "SUNPHARMA": ("0.61", 0),
            "ITC": ("0.77", 3),
            "ASIANPAINT": ("1.21", 2),
            "GOLDBEES": ("0.69", 4),
            "SGB": ("0.69", 4),
            "NPS_E1": ("0.74", 1),
            "NPS_C1": ("0.82", 2),
            "NPS_E2": ("0.78", 3),
            "NIFTY50": ("0.73", 2),
        }
        mf_keys = {"PPFAS", "HDFC_MID", "UTI_NIFTY", "ICICI_BAL", "MIRAE_LARGE", "KOTAK_ELSS", "AXIS_SMALL", "HDFC_LIQ"}
        nps_keys = {"NPS_E1", "NPS_C1", "NPS_E2"}

        def monthly_price(key: str, m_idx: int) -> Decimal:
            if m_idx == 37:
                return latest_px[key]
            progress = Decimal(m_idx) / Decimal(37)
            start_fac_s, phase = curve_profile.get(key, ("0.72", 0))
            start_fac = Decimal(start_fac_s)
            if key == "HDFC_LIQ":
                wave = Decimal("1")
            else:
                wave = Decimal("1") + Decimal(str((((m_idx + phase) % 6) - 2.5) * 0.011))
            return (latest_px[key] * (start_fac + (Decimal("1") - start_fac) * progress) * wave).quantize(
                Decimal("0.01")
            )

        # Synced Nifty prices are on another scale, so none may stay beside the demo's.
        conn.execute("DELETE FROM prices WHERE instrument_id = ?", (inst_ids["NIFTY50"],))

        def _insert_price(key: str, d: date, px: Decimal, prev_factor: Decimal) -> None:
            prev = (px * prev_factor).quantize(Decimal("0.01"))
            src = (
                "protean_nps_nav"
                if key in nps_keys
                else ("amfi_nav" if key in mf_keys else (TRI_SOURCE if key == "NIFTY50" else "nse_bhavcopy"))
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, prev_close, currency)
                VALUES (?, ?, ?, ?, ?, 'INR')
                """,
                (inst_ids[key], d.isoformat(), src, str(px), str(prev)),
            )

        # A price every 10 days, on a straight line between the monthly ones, so
        # time-weighted returns never have to use one that is weeks old.
        for step in range(37 * 3 + 1):
            m_idx, third = divmod(step, 3)
            d = min(start_month + timedelta(days=step * 10), today)
            for key in latest_px:
                if key in ("EPF", "PPF"):
                    continue
                px = monthly_price(key, m_idx)
                if third:
                    px += ((monthly_price(key, m_idx + 1) - px) * third / 3).quantize(Decimal("0.01"))
                _insert_price(key, d, px, Decimal("0.994"))
        # Ensure exact latest price on today
        for key, cur_px in latest_px.items():
            if key in ("EPF", "PPF"):
                continue
            _insert_price(key, today, cur_px, Decimal("0.992"))

        # Import file records for Freshness chips & Reconcile
        floor = conn.execute("SELECT COALESCE(MAX(id), 0) FROM ledger_events").fetchone()[0]

        demo_summary = json.dumps({"ledger_id_floor": floor, "demo": True})

        imp_cas = conn.execute(
            "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status, summary) VALUES ('demo_cas_sha', 'cams_kfintech_family_cas.pdf', ?, 'cas_cams', ?, 'committed', ?)",
            (CAS_PARSER_VERSION, (today - timedelta(days=4)).isoformat() + "T10:00:00+00:00", demo_summary),
        ).lastrowid
        imp_zrd = conn.execute(
            "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status, summary) VALUES ('demo_zrd_sha', 'zerodha_tradebook_2026.csv', ?, 'zerodha_tradebook', ?, 'committed', ?)",
            (ZERODHA_PARSER_VERSION, (today - timedelta(days=6)).isoformat() + "T10:00:00+00:00", demo_summary),
        ).lastrowid
        imp_cdsl = conn.execute(
            "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status, summary) VALUES ('demo_cdsl_sha', 'cdsl_easi_transactions.txt', ?, 'cdsl_dpc9', ?, 'committed', ?)",
            (CDSL_DPC9_PARSER_VERSION, (today - timedelta(days=42)).isoformat() + "T10:00:00+00:00", demo_summary),
        ).lastrowid

        events_added = 0

        def add_ev(acc_key: str, inst_key: str, ev_type: str, td: date, qty: str, px: str, amt: str, fees: str = "0", src: str = "cas_cams", imp_id: int | None = None, detail: dict | None = None) -> None:
            nonlocal events_added
            d_json = json.dumps(detail or {})
            dk = hashlib.sha256(f"{acc_key}|{inst_key}|{ev_type}|{td.isoformat()}|{qty}|{amt}|{events_added}".encode()).hexdigest()[:32]
            event_id = conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                    currency, source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at, origin
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'INR', ?, ?, ?, 0, ?, ?, ?)
                """,
                (ev_type, acc_ids[acc_key], inst_ids[inst_key], td.isoformat(), qty, px, amt, fees, src, imp_id, dk, d_json, now, added_origin(conn) if imp_id is None else None),
            ).lastrowid
            if imp_id is None:  # entered by hand, as far as an undo is concerned
                record_added_row(conn, conn.execute("SELECT * FROM ledger_events WHERE id = ?", (event_id,)).fetchone())
            events_added += 1

        # Mutual Funds (~₹2.18 Cr)
        # PPFAS: Pre-2018 grandfathered lot + 28 monthly SIPs + current-FY LTCG sale
        add_ev("10293847/01", "PPFAS", "BUY", date(2017, 6, 15), "15000.000", "21.50", "322500.00", "0", "cas_cams", imp_cas)
        sip_start_ppfas = today - timedelta(days=900)
        for m in range(28):
            sd = sip_start_ppfas + timedelta(days=m * 30)
            if sd >= today - timedelta(days=60):
                break
            nav = Decimal("57.20") + Decimal(m) * Decimal("0.92")
            units = (Decimal("120000") / nav).quantize(Decimal("0.001"))
            add_ev("10293847/01", "PPFAS", "BUY", sd, str(units), str(nav), "120000.00", "6.00", "cas_cams", imp_cas)
        add_ev("10293847/01", "PPFAS", "SELL", max(fy_start, today - timedelta(days=55)), "4500.000", "81.20", "365400.00", "0", "cas_cams", imp_cas, {"stt": "3.65"})

        # HDFC Mid-Cap Opportunities: 22 monthly SIPs
        sip_start_mid = today - timedelta(days=720)
        for m in range(22):
            sd = sip_start_mid + timedelta(days=m * 30)
            if sd >= today:
                break
            nav = Decimal("134.00") + Decimal(m) * Decimal("2.45")
            units = (Decimal("110000") / nav).quantize(Decimal("0.001"))
            add_ev("44991122/18", "HDFC_MID", "BUY", sd, str(units), str(nav), "110000.00", "5.50", "cas_cams", imp_cas)

        # UTI Nifty 50 Index: 22,000 units
        add_ev("77123456/09", "UTI_NIFTY", "BUY", date(today.year - 3, 2, 10), "14000.000", "118.40", "1657600.00", "82.88", "cas_cams", imp_cas)
        add_ev("77123456/09", "UTI_NIFTY", "BUY", date(today.year - 1, 8, 12), "8000.000", "146.50", "1172000.00", "58.60", "cas_cams", imp_cas)

        # ICICI Prudential Equity & Debt (Aggressive Hybrid): 5,000 units
        add_ev("66778899/04", "ICICI_BAL", "BUY", date(today.year - 2, 4, 18), "3200.000", "288.00", "921600.00", "46.08", "cas_cams", imp_cas)
        add_ev("66778899/04", "ICICI_BAL", "BUY", date(today.year - 1, 5, 22), "1800.000", "336.00", "604800.00", "30.24", "cas_cams", imp_cas)

        # HDFC Liquid (Section 50AA post-Apr 2023) + current-FY partial sale
        add_ev("44991122/18", "HDFC_LIQ", "BUY", max(date(2023, 5, 1), today - timedelta(days=420)), "420.000", "4615.00", "1938300.00", "96.90", "cas_cams", imp_cas)
        add_ev("44991122/18", "HDFC_LIQ", "SELL", max(fy_start, today - timedelta(days=45)), "70.000", "4895.00", "342650.00", "0", "cas_cams", imp_cas)

        # Spouse MFs: Kotak ELSS (Regular Plan — triggers regular-plan drag alert), Mirae Asset Large & Midcap, Axis Small Cap
        add_ev("55889900/12", "KOTAK_ELSS", "BUY", date(today.year - 2, 3, 20), "16000.000", "91.50", "1464000.00", "73.20", "cas_cams", imp_cas)
        add_ev("88224466/15", "MIRAE_LARGE", "BUY", date(today.year - 2, 7, 14), "9000.000", "121.40", "1092600.00", "54.63", "cas_cams", imp_cas)
        add_ev("88224466/15", "MIRAE_LARGE", "BUY", date(today.year - 1, 9, 10), "5000.000", "139.20", "696000.00", "34.80", "cas_cams", imp_cas)

        sip_start_small = today - timedelta(days=620)
        for m in range(20):
            sd = sip_start_small + timedelta(days=m * 30)
            if sd >= today:
                break
            nav = Decimal("78.50") + Decimal(m) * Decimal("1.30")
            units = (Decimal("90000") / nav).quantize(Decimal("0.001"))
            add_ev("33445566/07", "AXIS_SMALL", "BUY", sd, str(units), str(nav), "90000.00", "4.50", "cas_cams", imp_cas)

        # Direct NSE Stocks & Gold ETF (~₹1.67 Cr)
        # Aarav's Demat
        add_ev("ZRD-AARAV-01", "HDFCBANK", "BUY", date(2017, 9, 10), "750", "1740.00", "1305000.00", "650.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "HDFCBANK", "BUY", today - timedelta(days=450), "600", "1615.00", "969000.00", "485.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "HDFCBANK", "SELL", max(fy_start, today - timedelta(days=25)), "150", "1745.00", "261750.00", "130.00", "zerodha_tradebook", imp_zrd, {"stt": "261.75"})
        add_ev("ZRD-AARAV-01", "INFY", "BUY", date(2017, 11, 20), "400", "975.00", "390000.00", "195.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "TCS", "BUY", date(today.year - 2, 6, 8), "300", "3580.00", "1074000.00", "537.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "RELIANCE", "BUY", min(date(today.year - 3, 5, 11), date(2024, 5, 11)), "700", "2420.00", "1694000.00", "847.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "ICICIBANK", "BUY", date(today.year - 2, 1, 18), "750", "1015.00", "761250.00", "380.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "BHARTIARTL", "BUY", date(today.year - 2, 4, 11), "700", "1085.00", "759500.00", "380.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "LT", "BUY", date(today.year - 2, 9, 19), "300", "2790.00", "837000.00", "418.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "M&M", "BUY", date(today.year - 2, 11, 6), "300", "1940.00", "582000.00", "291.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "HAL", "BUY", today - timedelta(days=310), "200", "3180.00", "636000.00", "318.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "GOLDBEES", "BUY", date(today.year - 2, 10, 24), "22000", "51.80", "1139600.00", "570.00", "zerodha_tradebook", imp_zrd)

        # Meera's Demat (including Asian Paints for tax-loss harvesting demo)
        add_ev("ZRD-MEERA-02", "ITC", "BUY", date(today.year - 2, 8, 18), "2200", "438.00", "963600.00", "482.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-MEERA-02", "ICICIBANK", "BUY", today - timedelta(days=190), "550", "1215.00", "668250.00", "334.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-MEERA-02", "SUNPHARMA", "BUY", date(today.year - 2, 2, 22), "550", "1340.00", "737000.00", "368.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-MEERA-02", "ASIANPAINT", "BUY", date(today.year - 1, 7, 9), "300", "2960.00", "888000.00", "444.00", "zerodha_tradebook", imp_zrd)

        # Holdings a statement listed without what was paid or when (issue #13): a demat CAS
        # opening balance, part of it sold this FY, and an inter-depository credit. Their cost and
        # purchase date stay unknown until entered, so they are left out of costs, gains and XIRR.
        opening_date = today - timedelta(days=200)
        add_ev(
            "ZRD-AARAV-01", "WIPRO", "OPENING_LOT", opening_date, "1200", "240.00", "288000.00", "0",
            "cas_cdsl", imp_cdsl,
            {"demat_opening_balance": True, "cost_known": False, "acquired_known": False},
        )
        conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) VALUES (?, ?, ?, ?, '1200', '288000.00', 'cas_cdsl')",
            (imp_cdsl, acc_ids["ZRD-AARAV-01"], inst_ids["WIPRO"], opening_date.isoformat()),
        )
        add_ev(
            "ZRD-AARAV-01", "WIPRO", "SELL", max(fy_start, today - timedelta(days=35)), "400", "268.00", "107200.00", "54.00",
            "zerodha_tradebook", imp_zrd, {"stt": "107.20"},
        )
        add_ev(
            "ZRD-AARAV-01", "LT", "TRANSFER_IN", today - timedelta(days=120), "50", "0", "0", "0",
            "cdsl_dpc9", imp_cdsl,
            {"cdsl_depository_txn": True, "description": "INTER DEPOSITORY CREDIT", "cost_known": False, "acquired_known": False},
        )

        # SGB Primary + Secondary + Half-yearly 2.5% Coupon Interest
        add_ev("ZRD-AARAV-01", "SGB", "SGB_ISSUE", date(2020, 9, 8), "180", "5117.00", "921060.00", "0", "chavanni_csv", None)
        add_ev("ZRD-AARAV-01", "SGB", "BUY", date(2023, 11, 14), "70", "6180.00", "432600.00", "216.00", "zerodha_tradebook", imp_zrd)
        add_ev("ZRD-AARAV-01", "SGB", "INTEREST", max(fy_start, today - timedelta(days=30)), "250", "63.96", "15990.00", "0", "manual", None)

        # Current-FY Equity Dividends spread across months (Aarav & Meera)
        add_ev("ZRD-AARAV-01", "HDFCBANK", "DIVIDEND", max(fy_start, today - timedelta(days=175)), "1350", "19.50", "26325.00", "0", "manual", None)
        add_ev("ZRD-AARAV-01", "INFY", "DIVIDEND", max(fy_start, today - timedelta(days=140)), "800", "22.00", "17600.00", "0", "manual", None)
        add_ev("ZRD-AARAV-01", "TCS", "DIVIDEND", max(fy_start, today - timedelta(days=105)), "300", "28.00", "8400.00", "0", "manual", None)
        add_ev("ZRD-AARAV-01", "LT", "DIVIDEND", max(fy_start, today - timedelta(days=75)), "300", "28.00", "8400.00", "0", "manual", None)
        add_ev("ZRD-MEERA-02", "ITC", "DIVIDEND", max(fy_start, today - timedelta(days=45)), "2200", "7.50", "16500.00", "0", "manual", None)
        add_ev("ZRD-MEERA-02", "SUNPHARMA", "DIVIDEND", max(fy_start, today - timedelta(days=20)), "550", "13.50", "7425.00", "0", "manual", None)
        add_ev("ZRD-MEERA-02", "ICICIBANK", "DIVIDEND", max(fy_start, today - timedelta(days=10)), "550", "10.00", "5500.00", "0", "manual", None)

        # EPF (>₹2.5L/yr employee contribution taxable-interest split) & PPF (~₹50L combined)
        add_ev("MH/BAN/0045123", "EPF", "OPENING_LOT", date(fy_prev_end.year - 2, 4, 1), "1", "1", "1350000.00", "0", "manual", None, {"taxable_corpus": "0"})
        for yr_off, emp_amt, tot_amt, int_amt in (
            (2, "340000.00", "500000.00", "142000.00"),
            (1, "380000.00", "560000.00", "198000.00"),
        ):
            c_date = date(fy_prev_end.year - yr_off, 4, 30)
            i_date = date(fy_prev_end.year - yr_off + 1, 3, 31)
            employer_amt = format(Decimal(tot_amt) - Decimal(emp_amt), "f")
            add_ev("MH/BAN/0045123", "EPF", "CONTRIBUTION", c_date, "1", "1", tot_amt, "0", "manual", None, {"employee_amount": emp_amt, "employer_amount": employer_amt})
            add_ev("MH/BAN/0045123", "EPF", "INTEREST", i_date, "1", "1", int_amt, "0", "manual", None)
        if today > fy_start + timedelta(days=30):
            add_ev("MH/BAN/0045123", "EPF", "CONTRIBUTION", fy_start + timedelta(days=29), "1", "1", "380000.00", "0", "manual", None, {"employee_amount": "260000.00", "employer_amount": "120000.00"})

        add_ev("PPF-30991122", "PPF", "OPENING_LOT", date(fy_prev_end.year - 2, 4, 1), "1", "1", "850000.00", "0", "manual", None)
        add_ev("PPF-30991122", "PPF", "CONTRIBUTION", date(fy_prev_end.year - 2, 4, 5), "1", "1", "150000.00", "0", "manual", None)
        add_ev("PPF-30991122", "PPF", "INTEREST", date(fy_prev_end.year - 1, 3, 31), "1", "1", "71000.00", "0", "manual", None)
        add_ev("PPF-30991122", "PPF", "CONTRIBUTION", date(fy_prev_end.year - 1, 4, 5), "1", "1", "150000.00", "0", "manual", None)
        add_ev("PPF-30991122", "PPF", "INTEREST", fy_prev_end, "1", "1", "86500.00", "0", "manual", None)
        if today > fy_start + timedelta(days=5):
            add_ev("PPF-30991122", "PPF", "CONTRIBUTION", fy_start + timedelta(days=4), "1", "1", "150000.00", "0", "manual", None)

        # NPS: Tier I (locked) contributions, a scheme change carrying cost, and Tier II.
        nps_t1 = "nps:NPS Tier I:110000000041"
        nps_t2 = "nps:NPS Tier II:110000000041"
        nps_m1 = "nps:NPS Tier I:220000000087"
        add_ev(nps_t1, "NPS_E1", "BUY", today - timedelta(days=760), "5000.000", "20.00", "100000.00", "0", "manual", None,
               {"nps_contribution": True, "employee_amount": "50000.00", "employer_amount": "40000.00", "voluntary_amount": "10000.00"})
        add_ev(nps_t1, "NPS_E1", "BUY", today - timedelta(days=420), "2000.000", "30.00", "60000.00", "0", "manual", None,
               {"nps_contribution": True, "employee_amount": "30000.00", "employer_amount": "25000.00", "voluntary_amount": "5000.00"})
        add_ev(nps_t1, "NPS_C1", "BUY", today - timedelta(days=500), "1000.000", "25.00", "25000.00", "0", "manual", None,
               {"nps_contribution": True, "employee_amount": "10000.00", "employer_amount": "10000.00", "voluntary_amount": "5000.00"})
        add_ev(nps_t1, "NPS_E1", "TRANSFER_OUT", today - timedelta(days=180), "1000.000", "0", "0", "0", "manual", None,
               {"nps_scheme_change": True, "change_id": "demo-nps-change-1", "from_scheme_code": "DEMOE001", "to_scheme_code": "DEMOC001", "to_instrument_id": inst_ids["NPS_C1"], "to_tier": "I"})
        add_ev(nps_t1, "NPS_C1", "TRANSFER_IN", today - timedelta(days=180), "1000.000", "0", "0", "0", "manual", None,
               {"nps_scheme_change": True, "change_id": "demo-nps-change-1", "from_instrument_id": inst_ids["NPS_E1"], "from_scheme_code": "DEMOE001", "to_scheme_code": "DEMOC001", "to_tier": "I"})
        add_ev(nps_t2, "NPS_E2", "BUY", today - timedelta(days=300), "1000.000", "22.00", "22000.00", "0", "manual", None,
               {"nps_contribution": True, "employee_amount": "0.00", "employer_amount": "0.00", "voluntary_amount": "22000.00"})
        add_ev(nps_m1, "NPS_E1", "BUY", today - timedelta(days=600), "1500.000", "24.00", "36000.00", "0", "manual", None,
               {"nps_contribution": True, "employee_amount": "15000.00", "employer_amount": "15000.00", "voluntary_amount": "6000.00"})

        # Statement snapshots for Reconcile: each matches the ledger on its statement date.
        snap_date = today - timedelta(days=4)
        conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) VALUES (?, ?, ?, ?, '22000.000', '3612400.00', 'cas_cams')",
            (imp_cas, acc_ids["77123456/09"], inst_ids["UTI_NIFTY"], snap_date.isoformat()),
        )
        conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) VALUES (?, ?, ?, ?, '16000.000', '1804800.00', 'cas_cams')",
            (imp_cas, acc_ids["55889900/12"], inst_ids["KOTAK_ELSS"], snap_date.isoformat()),
        )
        conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, reported_value, source_kind) VALUES (?, ?, ?, ?, '14000.000', '2186800.00', 'cas_cams')",
            (imp_cas, acc_ids["88224466/15"], inst_ids["MIRAE_LARGE"], snap_date.isoformat()),
        )
        axis_rows = conn.execute(
            "SELECT quantity FROM ledger_events WHERE account_id = ? AND instrument_id = ?",
            (acc_ids["33445566/07"], inst_ids["AXIS_SMALL"]),
        ).fetchall()
        axis_computed = sum((Decimal(str(r[0])) for r in axis_rows), Decimal("0"))
        conn.execute(
            "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, source_kind) VALUES (?, ?, ?, ?, ?, 'cas_cams')",
            (imp_cas, acc_ids["33445566/07"], inst_ids["AXIS_SMALL"], snap_date.isoformat(), f"{axis_computed:.3f}"),
        )
        # CDSL DPC9 snapshots for stocks
        # The sales above are never dated before the financial year starts, so nor is this.
        statement_day = max(fy_start, today - timedelta(days=10))
        for tk, qty_s in (("HDFCBANK", "1200"), ("INFY", "800"), ("RELIANCE", "1400"), ("BHARTIARTL", "700")):
            conn.execute(
                "INSERT INTO statement_snapshots (import_file_id, account_id, instrument_id, as_of, reported_units, source_kind) VALUES (?, ?, ?, ?, ?, 'cdsl_dpc9')",
                (imp_cdsl, acc_ids["ZRD-AARAV-01"], inst_ids[tk], statement_day.isoformat(), qty_s),
            )

        # Import file coverage (dates each statement covers, per account) for Data Health.
        cas_start = today - timedelta(days=365)
        cas_end = snap_date
        for ext in (
            "10293847/01", "44991122/18", "77123456/09", "66778899/04",
            "55889900/12", "33445566/07", "88224466/15",
        ):
            conn.execute(
                "INSERT OR REPLACE INTO import_file_coverage (import_file_id, account_id, coverage_start, coverage_end) VALUES (?, ?, ?, ?)",
                (imp_cas, acc_ids[ext], cas_start.isoformat(), cas_end.isoformat()),
            )
        for ext in ("ZRD-AARAV-01", "ZRD-MEERA-02"):
            conn.execute(
                "INSERT OR REPLACE INTO import_file_coverage (import_file_id, account_id, coverage_start, coverage_end) VALUES (?, ?, ?, ?)",
                (imp_zrd, acc_ids[ext], (today - timedelta(days=1100)).isoformat(), (today - timedelta(days=6)).isoformat()),
            )
        conn.execute(
            "INSERT OR REPLACE INTO import_file_coverage (import_file_id, account_id, coverage_start, coverage_end) VALUES (?, ?, ?, ?)",
            (imp_cdsl, acc_ids["ZRD-AARAV-01"], (today - timedelta(days=90)).isoformat(), statement_day.isoformat()),
        )

        # MF underlying portfolio disclosures (for Look-through & SEBI Feb-2026 Overlap Matrix)
        month = today.strftime("%Y-%m")
        mf_portfolios = {
            "PPFAS": [
                ("INE040A01034", "HDFC Bank Ltd", "8.4", "Financial Services", "Large Cap"),
                ("INE090A01021", "ICICI Bank Ltd", "5.9", "Financial Services", "Large Cap"),
                ("INE154A01025", "ITC Ltd", "4.8", "Consumer Staples", "Large Cap"),
                ("INE009A01021", "Infosys Ltd", "4.2", "Information Technology", "Large Cap"),
                ("INE467B01029", "Tata Consultancy Services Ltd", "3.9", "Information Technology", "Large Cap"),
                ("INE238A01034", "Axis Bank Ltd", "4.1", "Financial Services", "Large Cap"),
                ("INE397D01024", "Bharti Airtel Ltd", "4.5", "Telecom", "Large Cap"),
                ("INE018A01030", "Larsen & Toubro Ltd", "3.6", "Industrials", "Large Cap"),
            ],
            "UTI_NIFTY": [
                ("INE040A01034", "HDFC Bank Ltd", "11.8", "Financial Services", "Large Cap"),
                ("INE090A01021", "ICICI Bank Ltd", "8.2", "Financial Services", "Large Cap"),
                ("INE002A01018", "Reliance Industries Ltd", "8.6", "Energy", "Large Cap"),
                ("INE009A01021", "Infosys Ltd", "5.8", "Information Technology", "Large Cap"),
                ("INE467B01029", "Tata Consultancy Services Ltd", "4.1", "Information Technology", "Large Cap"),
                ("INE154A01025", "ITC Ltd", "4.0", "Consumer Staples", "Large Cap"),
                ("INE397D01024", "Bharti Airtel Ltd", "3.9", "Telecom", "Large Cap"),
                ("INE018A01030", "Larsen & Toubro Ltd", "3.8", "Industrials", "Large Cap"),
            ],
            "KOTAK_ELSS": [
                ("INE040A01034", "HDFC Bank Ltd", "9.1", "Financial Services", "Large Cap"),
                ("INE090A01021", "ICICI Bank Ltd", "7.4", "Financial Services", "Large Cap"),
                ("INE002A01018", "Reliance Industries Ltd", "6.2", "Energy", "Large Cap"),
                ("INE009A01021", "Infosys Ltd", "5.3", "Information Technology", "Large Cap"),
                ("INE018A01030", "Larsen & Toubro Ltd", "4.4", "Industrials", "Large Cap"),
                ("INE238A01034", "Axis Bank Ltd", "3.5", "Financial Services", "Large Cap"),
                ("INE585B01010", "Maruti Suzuki India Ltd", "3.1", "Automobile", "Large Cap"),
            ],
            "MIRAE_LARGE": [
                ("INE040A01034", "HDFC Bank Ltd", "7.6", "Financial Services", "Large Cap"),
                ("INE090A01021", "ICICI Bank Ltd", "6.5", "Financial Services", "Large Cap"),
                ("INE397D01024", "Bharti Airtel Ltd", "4.8", "Telecom", "Large Cap"),
                ("INE018A01030", "Larsen & Toubro Ltd", "4.6", "Industrials", "Large Cap"),
                ("INE044A01036", "Sun Pharmaceutical Industries Ltd", "3.8", "Healthcare", "Large Cap"),
                ("INE009A01021", "Infosys Ltd", "4.3", "Information Technology", "Large Cap"),
                ("INE263A01024", "Bharat Electronics Ltd", "3.4", "Industrials", "Mid Cap"),
            ],
            "ICICI_BAL": [
                ("INE040A01034", "HDFC Bank Ltd", "6.8", "Financial Services", "Large Cap"),
                ("INE090A01021", "ICICI Bank Ltd", "6.1", "Financial Services", "Large Cap"),
                ("INE002A01018", "Reliance Industries Ltd", "5.4", "Energy", "Large Cap"),
                ("INE397D01024", "Bharti Airtel Ltd", "4.2", "Telecom", "Large Cap"),
                ("INE044A01036", "Sun Pharmaceutical Industries Ltd", "3.5", "Healthcare", "Large Cap"),
                ("INE101A01026", "Mahindra & Mahindra Ltd", "3.3", "Automobile", "Large Cap"),
            ],
            "HDFC_MID": [
                ("INE066F01020", "Hindustan Aeronautics Ltd", "4.5", "Industrials", "Mid Cap"),
                ("INE361B01024", "Divi's Laboratories Ltd", "3.9", "Healthcare", "Mid Cap"),
                ("INE028A01039", "Bank of Baroda", "3.6", "Financial Services", "Mid Cap"),
                ("INE775A01035", "Samvardhana Motherson", "3.4", "Automobile", "Mid Cap"),
                ("INE669C01036", "Tech Mahindra Ltd", "3.2", "Information Technology", "Mid Cap"),
                ("INE263A01024", "Bharat Electronics Ltd", "4.1", "Industrials", "Mid Cap"),
            ],
            "AXIS_SMALL": [
                ("INE118H01025", "BSE Ltd", "4.8", "Financial Services", "Small Cap"),
                ("INE372A01015", "Apar Industries Ltd", "3.1", "Industrials", "Small Cap"),
                ("INE414G01012", "Muthoot Finance Ltd", "3.2", "Financial Services", "Mid Cap"),
                ("INE881D01027", "Oracle Financial Services", "3.5", "Information Technology", "Mid Cap"),
                ("INE935N01020", "Dixon Technologies", "3.8", "Consumer Discretionary", "Mid Cap"),
                ("INE066F01020", "Hindustan Aeronautics Ltd", "2.6", "Industrials", "Mid Cap"),
            ],
        }
        for skey, rows in mf_portfolios.items():
            # Make the demo funds fully listed: 95% in the listed shares and 5% in a listed cash
            # row (never call an unlisted remainder cash or debt).
            total_w = sum((Decimal(wt) for _hisin, _hname, wt, _sec, _mcap in rows), Decimal("0"))
            remaining = Decimal("95")
            for idx, (hisin, hname, wt, sec, mcap) in enumerate(rows):
                if idx < len(rows) - 1 and total_w > 0:
                    weight = (Decimal(wt) / total_w * remaining).quantize(Decimal("0.01"))
                else:
                    weight = remaining
                remaining -= weight
                conn.execute(
                    """
                    INSERT INTO mf_portfolio_holdings (
                        scheme_id, month, holding_isin, holding_name, weight,
                        asset_type, sector, market_cap, is_hedged, source
                    ) VALUES (?, ?, ?, ?, ?, 'equity', ?, ?, 0, 'india_mf_info')
                    """,
                    (inst_ids[skey], month, hisin, hname, str(weight), sec, mcap),
                )
            conn.execute(
                """
                INSERT INTO mf_portfolio_holdings (
                    scheme_id, month, holding_isin, holding_name, weight,
                    asset_type, sector, market_cap, is_hedged, source
                ) VALUES (?, ?, '', 'Cash & equivalents', '5.00', 'debt', NULL, NULL, 0, 'india_mf_info')
                """,
                (inst_ids[skey], month),
            )

        # Record sample recent job runs
        nav_summary = json.dumps(
            {"parsed_rows": 14210, "prices_upserted": 8, "data_date": today.isoformat()}
        )
        bhav_summary = json.dumps(
            {"parsed_rows": 2180, "prices_upserted": 14, "data_date": today.isoformat()}
        )
        conn.execute(
            """
            INSERT INTO job_runs (job_name, status, started_at, finished_at, summary)
            VALUES ('sync-nav', 'ok', ?, ?, ?)
            """,
            (now, now, nav_summary),
        )
        conn.execute(
            """
            INSERT INTO job_runs (job_name, status, started_at, finished_at, summary)
            VALUES ('sync-bhavcopy', 'ok', ?, ?, ?)
            """,
            (now, now, bhav_summary),
        )

    return {"already_seeded": 0, "events": events_added}


def _add_fixed_deposit(conn: sqlite3.Connection, _config: Config) -> None:
    today = today_ist()
    opened = today - timedelta(days=200)
    now = datetime.now(UTC).isoformat()
    terms = fixed_deposit_terms("FD20417", "7.10", (opened + timedelta(days=730)).isoformat())
    with write_tx(conn):
        _parsed, account = resolve_manual_account(
            conn, pan="ABCDE1234F", inst_kind=FIXED_DEPOSIT_KIND, institution="Sample Bank",
            external_id="SB-0041", now=now,
        )
        assert account is not None
        insert_manual_event(
            conn,
            account_id=int(account["id"]),  # type: ignore[index]
            instrument_id=create_deposit(conn, "Sample Bank Fixed Deposit", terms),
            event_type="CONTRIBUTION",
            trade_date=opened,
            quantity=Decimal("1"),
            price=Decimal("1"),
            amount=Decimal("500000.00"),
            fees=Decimal("0"),
            now=now,
        )


def _add_waiting_statement(conn: sqlite3.Connection, _config: Config) -> None:
    """Trades in two shares the demo doesn't hold, so approving them can also be undone.

    An undo is refused when it touches a share from the demo's imports, which have no saved copy.
    """
    today = today_ist()
    traded = weekday(today - timedelta(days=2))
    shares = (
        ("INE062A01020", "SBIN", "State Bank of India", "Public Banks", "Financial Services",
         "60", "842.00", "50520.00", "61.00", "848.50"),
        ("INE280A01028", "TITAN", "Titan Company Ltd", "Jewellery", "Consumer Discretionary",
         "20", "3415.00", "68300.00", "82.00", "3448.00"),
    )
    events = []
    with write_tx(conn):
        for isin, ticker, name, industry, sector, quantity, price, amount, fees, latest in shares:
            instrument_id = conn.execute(
                """
                INSERT INTO instruments (
                    kind, isin, ticker, exchange, name, category, sub_category, sector, market_cap,
                    currency
                ) VALUES ('equity', ?, ?, 'NSE', ?, 'Equity', ?, ?, 'Large Cap', 'INR')
                """,
                (isin, ticker, name, industry, sector),
            ).lastrowid
            # No feed runs with sample data, so an approved trade needs its price here.
            for as_of, value in ((traded, price), (today, latest)):
                conn.execute(
                    "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
                    "VALUES (?, ?, 'nse_bhavcopy', ?, ?, 'INR')",
                    (instrument_id, as_of.isoformat(), value, price),
                )
            events.append(
                {
                    "account": "ZRD-MEERA-02", "institution": "Zerodha", "pan": "FGHIJ5678K",
                    "kind": "equity", "exchange": "NSE", "event_type": "BUY",
                    "trade_date": traded.isoformat(), "isin": isin, "ticker": ticker, "name": name,
                    "quantity": quantity, "price": price, "amount": amount, "fees": fees,
                }
            )
    enqueue_statement(
        conn, statement={"format": "statement-v1", "events": events}, producer="sample",
        producer_label="Sample broker app", title="Trades sent by a connected app",
        transcribed_by_agent=False,
    )


def _add_bonus_proposal(conn: sqlite3.Connection, _config: Config) -> None:
    """A 1:10 bonus, small because the made-up prices don't fall on the ex-date."""
    today = today_ist()
    ex_date = weekday(today - timedelta(days=5)).isoformat()
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO corporate_action_feed (
                source, exchange, trade_date, ex_date, record_date, symbol, series, isin,
                raw_purpose, event_category, source_file, source_url, fetched_at
            ) VALUES ('nse_pr_bc', 'NSE', ?, ?, ?, 'SUNPHARMA', 'EQ', 'INE044A01036',
                      'BONUS 1:10', 'bonus', 'sample data', '', ?)
            """,
            (ex_date, ex_date, ex_date, now),
        )
        # The shares NSE lists, so Settings says its corporate actions cover them.
        conn.execute(
            "INSERT INTO nse_bhavcopy_isins (trade_date, isin) "
            "SELECT ?, isin FROM instruments WHERE exchange = 'NSE' AND isin IS NOT NULL",
            (today.isoformat(),),
        )
        conn.execute(
            "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) "
            "VALUES ('sync-corporate-actions', 'ok', ?, ?, ?)",
            (now, now, json.dumps({"parsed_rows": 1, "data_date": today.isoformat()})),
        )
    run_corporate_action_proposer(conn)


def _add_plugin_card(conn: sqlite3.Connection, config: Config) -> None:
    ran = False
    try:
        _plugin, outcome = toggle_plugin(conn, config, "asset_drift", enabled=True)
        ran = outcome is not None and outcome.ok
    finally:
        if not ran:
            # An example that shows an error teaches nothing.
            toggle_plugin(conn, config, "asset_drift", enabled=False)


def _add_us_share_example(conn: sqlite3.Connection, config: Config) -> None:
    """Seed one USD US share with its own prices and SBI FX rates for Sample Data mode (#332)."""
    if not config.sample_mode:
        return
    today = today_ist()
    now = datetime.now(UTC).isoformat()
    buy1_d = today - timedelta(days=365)
    buy2_d = today - timedelta(days=120)
    with write_tx(conn):
        acc_id = int(
            conn.execute(
                """
                INSERT INTO accounts (
                    kind, institution, external_id, owner_pan, holding_pattern,
                    owner_confirmed_at, status, created_at
                ) VALUES ('broker', 'IBKR', 'IBKR-DEMO-01', 'ABCDE1234F', 'single', ?, 'active', ?)
                """,
                (now, now),
            ).lastrowid
        )
        inst_id = int(
            conn.execute(
                """
                INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata)
                VALUES ('equity', 'US0378331005', 'AAPL', 'NASDAQ', 'Apple Inc', 'USD',
                        '{"company_share": true}')
                """
            ).lastrowid
        )
        for idx, (d, qty, px, amt) in enumerate(
            (
                (buy1_d, "10.0000", "185.00", "1850.00"),
                (buy2_d, "5.0000", "212.00", "1060.00"),
            ),
            start=1,
        ):
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind, dedup_key,
                    occurrence_index, detail, created_at
                ) VALUES ('BUY', ?, ?, ?, ?, ?, ?, ?, '0', 'USD', 'manual', ?, 0, '{}', ?)
                """,
                (acc_id, inst_id, d.isoformat(), d.isoformat(), qty, px, amt, f"demo-us-aapl-{idx}", now),
            )


_SAMPLE_US_PRICE_SERIES: dict[str, list[Decimal]] = {
    "US0378331005": [
        Decimal("224.50"),
        Decimal("226.10"),
        Decimal("227.80"),
        Decimal("229.00"),
        Decimal("228.40"),
        Decimal("230.20"),
        Decimal("231.50"),
        Decimal("234.00"),
    ],
    "US5949181045": [
        Decimal("432.00"),
        Decimal("435.50"),
        Decimal("438.20"),
        Decimal("440.10"),
        Decimal("439.00"),
        Decimal("441.80"),
        Decimal("444.20"),
        Decimal("448.00"),
    ],
    "US17275R1023": [
        Decimal("70.10"),
        Decimal("70.40"),
        Decimal("70.90"),
        Decimal("71.30"),
        Decimal("71.10"),
        Decimal("71.60"),
        Decimal("72.00"),
        Decimal("72.50"),
    ],
}


def _add_us_rsu_example(conn: sqlite3.Connection, config: Config) -> None:
    """Seed one USD RSU holding (older lot + RSU vest + linked cover sale) for Sample Data mode."""
    if not config.sample_mode:
        return
    today = today_ist()
    now = datetime.now(UTC).isoformat()
    old_buy_d = today - timedelta(days=240)
    vest_d = today - timedelta(days=60)
    cover_d = today - timedelta(days=59)
    vest_key = "demo:rsu:MSFT-2026:1"
    with write_tx(conn):
        acc_id = int(
            conn.execute(
                """
                INSERT INTO accounts (
                    kind, institution, external_id, owner_pan, holding_pattern,
                    owner_confirmed_at, status, created_at
                ) VALUES ('broker', 'E*TRADE', 'ETRADE-DEMO-01', 'ABCDE1234F', 'single', ?, 'active', ?)
                """,
                (now, now),
            ).lastrowid
        )
        inst_id = int(
            conn.execute(
                """
                INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata)
                VALUES ('equity', 'US5949181045', 'MSFT', 'NASDAQ', 'Microsoft Corp', 'USD', '{}')
                """
            ).lastrowid
        )
        # Older purchase lot: must remain untouched when the later RSU vest sells to cover.
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('BUY', ?, ?, ?, ?, '10.0000', '380.00', '3800.00', '0',
                      'USD', 'manual', 'demo-us-msft-buy-1', 0, '{}', ?)
            """,
            (acc_id, inst_id, old_buy_d.isoformat(), old_buy_d.isoformat(), now),
        )
        vest_detail = json.dumps(
            {
                "rsu_vest_key": vest_key,
                "vested_shares": "40",
                "grant_number": "G-DEMO-1",
                "vest_date": vest_d.isoformat(),
                "employer_tax_inr_per_share": "35910.00",
            },
            sort_keys=True,
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('RSU_VEST', ?, ?, ?, ?, '40.0000', '420.00', '16800.00', '0',
                      'USD', 'manual', 'demo-us-msft-vest-1', 0, ?, ?)
            """,
            (acc_id, inst_id, vest_d.isoformat(), vest_d.isoformat(), vest_detail, now),
        )
        cover_detail = json.dumps(
            {
                "linked_vest_key": vest_key,
                "grant_number": "G-DEMO-1",
                "vest_date": vest_d.isoformat(),
            },
            sort_keys=True,
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date,
                quantity, price, amount, fees, currency, source_kind, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('SELL', ?, ?, ?, ?, '14.0000', '422.00', '5908.00', '0',
                      'USD', 'manual', 'demo-us-msft-cover-1', 0, ?, ?)
            """,
            (acc_id, inst_id, cover_d.isoformat(), cover_d.isoformat(), cover_detail, now),
        )
    set_tax_residency(conn, "ABCDE1234F", indian_fy(cover_d), True)


def _sample_usd_rate(day: date, today: date) -> str:
    days_ago = max(0, (today - day).days)
    return f"{Decimal('86.20') - Decimal(min(days_ago, 400)) * Decimal('0.008'):.4f}"


def _daily_us_closes(
    conn: sqlite3.Connection, instrument_id: int, recent: list[tuple[date, Decimal]]
) -> list[tuple[date, Decimal]]:
    """Weekday closes from the first trade, or the newest saved price, through the `recent` ones.

    Schedule FA needs a close for every trading day of its calendar year, also after a reopening.
    """
    points = {
        date.fromisoformat(str(row["d"])[:10]): Decimal(str(row["price"]))
        for row in conn.execute(
            """
            SELECT trade_date AS d, price FROM ledger_events
            WHERE instrument_id = ? AND event_type IN ('BUY', 'SELL', 'RSU_VEST')
            UNION ALL
            SELECT * FROM (
                SELECT as_of AS d, price FROM prices
                WHERE instrument_id = ? AND source = 'yahoo_us' ORDER BY as_of DESC LIMIT 1
            )
            """,
            (instrument_id, instrument_id),
        )
    }
    path = [*sorted((d, px) for d, px in points.items() if d < recent[0][0]), *recent]
    closes: list[tuple[date, Decimal]] = []
    for (start, first), (end, final) in pairwise(path):
        days = (end - start).days
        closes += [
            (day, first + (final - first) * step / days)
            for step in range(days)
            if (day := start + timedelta(days=step)).weekday() < 5
        ]
    return closes


def refresh_sample_us_data(conn: sqlite3.Connection, *, today: date | None = None) -> None:
    """Keep Sample Data's US share prices and FX rates current so reopening never goes stale."""
    cur_day = today or today_ist()
    sample_isins = tuple(_SAMPLE_US_PRICE_SERIES.keys())
    marks = ",".join("?" for _ in sample_isins)
    inst_rows = conn.execute(
        f"SELECT id, isin FROM instruments WHERE isin IN ({marks}) AND currency = 'USD' ORDER BY id",
        sample_isins,
    ).fetchall()
    if not inst_rows:
        return
    latest_fx = conn.execute(
        "SELECT MAX(as_of) AS d FROM fx_rates WHERE base = 'USD' AND quote = 'INR' AND source = 'sbi_tt_buy'"
    ).fetchone()
    fx_d = date.fromisoformat(str(latest_fx["d"])[:10]) if latest_fx and latest_fx["d"] else None

    def fresh(saved: date | None) -> bool:
        # A year that ended since needs its last closes: Schedule FA values shares on 31 December.
        return saved is not None and saved.year == cur_day.year and (cur_day - saved).days <= 2

    all_fresh = fresh(fx_d)
    if all_fresh:
        for r in inst_rows:
            latest_px = conn.execute(
                "SELECT MAX(as_of) AS d FROM prices WHERE instrument_id = ? AND source = 'yahoo_us'",
                (int(r["id"]),),
            ).fetchone()
            px_d = (
                date.fromisoformat(str(latest_px["d"])[:10])
                if latest_px and latest_px["d"]
                else None
            )
            if not fresh(px_d):
                all_fresh = False
                break
    if all_fresh:
        return

    now = datetime.now(UTC).isoformat()
    inst_ids = [int(r["id"]) for r in inst_rows]
    id_marks = ",".join("?" for _ in inst_ids)
    buy_rows = conn.execute(
        f"SELECT trade_date FROM ledger_events WHERE instrument_id IN ({id_marks}) "
        "AND event_type != 'REVERSAL'",
        tuple(inst_ids),
    ).fetchall()
    trade_fx_points: list[tuple[date, str]] = []
    for r in buy_rows:
        try:
            bd = date.fromisoformat(str(r["trade_date"])[:10])
            # Holdings use the trade day's rate and tax the month-end before it.
            for rate_d in (bd, previous_month_end(bd)):
                trade_fx_points.append((rate_d, _sample_usd_rate(rate_d, cur_day)))
        except ValueError:
            continue
    # Every day, or a real rate from the bundled copy would sit between the made-up ones.
    first_rate_day = min((d for d, _rate in trade_fx_points), default=cur_day)
    trade_fx_points += [
        (day, _sample_usd_rate(day, cur_day))
        for step in range((cur_day - first_rate_day).days)
        if (day := first_rate_day + timedelta(days=step))
    ]

    recent_days = [cur_day - timedelta(days=offset) for offset in (10, 7, 5, 4, 3, 2, 1, 0)]
    fx_recent = [
        Decimal("85.80"),
        Decimal("85.85"),
        Decimal("85.90"),
        Decimal("85.95"),
        Decimal("86.00"),
        Decimal("86.05"),
        Decimal("86.10"),
        Decimal("86.20"),
    ]
    recent_fx_points = [(d, f"{fx_r:.4f}") for d, fx_r in zip(recent_days, fx_recent, strict=True)]
    prices_upserted = rates_saved = 0
    with write_tx(conn):
        for r in inst_rows:
            inst_id = int(r["id"])
            series = _SAMPLE_US_PRICE_SERIES[str(r["isin"])]
            closes = _daily_us_closes(conn, inst_id, list(zip(recent_days, series, strict=True)))
            prices_upserted += conn.executemany(
                "INSERT OR IGNORE INTO prices (instrument_id, as_of, source, price, currency) "
                "VALUES (?, ?, 'yahoo_us', ?, 'USD')",
                [
                    (inst_id, d.isoformat(), f"{px:.2f}")
                    for d, px in closes
                    if d not in recent_days or d.year < cur_day.year
                ],
            ).rowcount
            prev_px: Decimal | None = None
            for d, px in zip(recent_days, series, strict=True):
                if d.year < cur_day.year:
                    # Saved above, only if missing: a finished year's Schedule FA must not change.
                    prev_px = px
                    continue
                conn.execute(
                    """
                    INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency)
                    VALUES (?, ?, 'yahoo_us', ?, ?, 'USD')
                    ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET
                        price = excluded.price,
                        prev_close = excluded.prev_close,
                        currency = excluded.currency
                    """,
                    (
                        inst_id,
                        d.isoformat(),
                        f"{px:.2f}",
                        f"{prev_px:.2f}" if prev_px is not None else None,
                    ),
                )
                prev_px = px
                prices_upserted += 1
        # Never overwrite a saved rate on reopening, so costs and tax figures stay the same.
        for d, rate_str in recent_fx_points + trade_fx_points:
            rates_saved += conn.execute(
                """
                INSERT OR IGNORE INTO fx_rates (base, quote, as_of, source, rate)
                VALUES ('USD', 'INR', ?, 'sbi_tt_buy', ?)
                """,
                (d.isoformat(), rate_str),
            ).rowcount
        conn.execute(
            "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) "
            "VALUES ('sync-us-prices', 'ok', ?, ?, ?)",
            (
                now,
                now,
                json.dumps(
                    {
                        "held_instruments": len(inst_rows),
                        "synced_instruments": len(inst_rows),
                        "prices_upserted": prices_upserted,
                        "data_date": cur_day.isoformat(),
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) "
            "VALUES ('sync-fx-rates', 'ok', ?, ?, ?)",
            (
                now,
                now,
                json.dumps({"data_date": cur_day.isoformat(), "days_saved": rates_saved}),
            ),
        )


def _add_us_prices(conn: sqlite3.Connection, _config: Config) -> None:
    refresh_sample_us_data(conn)


def add_sample_examples(conn: sqlite3.Connection, config: Config) -> None:
    """One example of each thing a new person would not find in an empty app.

    Only for Sample Data mode: `chavanni seed-demo` writes to the real ledger, where nothing
    should be waiting for approval or switched on. The examples go through the same functions as
    real ones. One that can't be made is left out, so sample data always opens.
    """
    if not config.sample_mode:
        raise ValueError("Examples are only for sample data.")
    for add in (
        _add_fixed_deposit,
        more.add_household_assets,
        more.add_bonds,
        more.add_fund_transactions,
        more.add_broker_orders,
        more.add_mapped_file,
        more.add_corporate_actions,
        more.add_nps_charge,
        _add_us_share_example,
        _add_us_rsu_example,
        more.add_us_employee_shares,
        _add_us_prices,
        more.add_inbox_examples,
        _add_waiting_statement,
        _add_bonus_proposal,
        more.add_corporate_action_notice,
        more.add_job_runs,
        # These read the finished ledger.
        _add_plugin_card,
        more.add_goal_projection,
        more.add_alert_choices,
    ):
        try:
            add(conn, config)
        except Exception:
            log.exception("Could not add a sample data example (%s)", add.__name__)
