"""Regression tests for issue #327: listed-share tax rates only for shares known to be Indian.

All people, PANs, accounts, ISINs and amounts are made up.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import sqlite3
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.analytics.income import compute_income
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.bse_bhavcopy import held_equity_instruments
from chavanni.core.feeds.corporate_actions_nse import _dated_instrument_isin_for_symbol
from chavanni.core.feeds.equity_metadata import sync_equity_metadata
from chavanni.core.feeds.historical_equity import sync_historical_equity_prices
from chavanni.core.feeds.immediate import (
    _attempted_today,
    _record_attempted,
    instruments_needing_prices,
)
from chavanni.core.ingest.models import CommitBlockedError, PreviewOutdatedError
from chavanni.core.ingest.parsers.mapped import analyze_mapping
from chavanni.core.ingest.pipeline import (
    commit_import,
    preview_import,
    reverse_import,
)
from chavanni.core.ingest.pipeline.reread import commit_reread_import, reread_import_preview
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.listing import set_indian_listed
from chavanni.core.ledger.quality import LISTING_NOT_KNOWN
from chavanni.core.tax.fund_class import (
    EQUITY_ORIENTED,
    LISTING_STATUS_INDIAN,
    LISTING_STATUS_NOT_INDIAN,
    LISTING_STATUS_UNKNOWN,
    automatic_class,
    listing_status,
    manual_tax_reason,
    requires_manual_tax,
)
from chavanni.core.tax.gains import (
    export_schedule_112a_csv,
    realized_gains,
    tax_harvesting,
)
from chavanni.core.tax.pack import build_tax_pack
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
INFY_ISIN = "INE009A01021"
HAL_ISIN = "INE066F01020"
AAPL_ISIN = "US0378331005"
HDRS = {"Origin": "https://localhost"}
FIXED_UTC = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _pin_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: FIXED_UTC)


def _setup(tmp_path: Path) -> tuple[Config, sqlite3.Connection, int]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Asha Example', 1, '2025-01-01')",
            (PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', 'TB1', ?, '2025-01-01')",
                (PAN,),
            ).lastrowid
        )
    return cfg, conn, acc


def _api(tmp_path: Path) -> tuple[Config, sqlite3.Connection, TestClient]:
    cfg, conn, _acc = _setup(tmp_path)
    sess = create_session(conn)
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return cfg, conn, client


def test_classifier_rules_for_isin_less_foreign_and_unlisted_shares() -> None:
    # AAPL without ISIN is listing_unknown, never equity_oriented.
    assert requires_manual_tax("equity", None) is True
    assert manual_tax_reason("equity", None) == LISTING_NOT_KNOWN
    aapl_cls = automatic_class(kind="equity", name="Apple Inc", ticker="AAPL", isin=None)
    assert aapl_cls.before != EQUITY_ORIENTED and aapl_cls.from_fy2025 != EQUITY_ORIENTED

    # ETF without ISIN is also listing_unknown, not a guessed specified fund.
    assert requires_manual_tax("etf", None) is True
    assert manual_tax_reason("etf", None) == LISTING_NOT_KNOWN
    etf_cls = automatic_class(kind="etf", name="Vanguard S&P 500 ETF", ticker="VOO", isin=None)
    assert etf_cls.before == "other" and etf_cls.before_source == "kind"

    # Bad check-digit foreign ISIN is unknown, not Indian listed.
    assert listing_status("equity", "US0378331009") == LISTING_STATUS_UNKNOWN
    assert manual_tax_reason("equity", "US0378331009") == LISTING_NOT_KNOWN

    # Explicit answer resolves listing status, and False overrides even an Indian ISIN (unlisted Indian co).
    assert listing_status("equity", None, metadata={"indian_listed": True}) == LISTING_STATUS_INDIAN
    assert requires_manual_tax("equity", None, metadata={"indian_listed": True}) is False
    assert (
        listing_status("equity", INFY_ISIN, metadata={"indian_listed": False})
        == LISTING_STATUS_NOT_INDIAN
    )
    assert requires_manual_tax("equity", INFY_ISIN, metadata={"indian_listed": False}) is True

    # Indian bond ISIN stays listed_in_india for price feeds while still requiring manual tax.
    assert listing_status("equity", "INE999A07012") == LISTING_STATUS_INDIAN
    assert manual_tax_reason("equity", "INE999A07012") == "custom_asset_tax_unsupported"


def test_isin_less_share_tax_harvest_schedule_112a_pack_same_day_and_quality_answer(
    tmp_path: Path,
) -> None:
    cfg, conn, client = _api(tmp_path)
    with write_tx(conn):
        acc = int(conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()[0])
        aapl = int(
            conn.execute(
                "INSERT INTO instruments (kind, ticker, name) VALUES ('equity', 'AAPL', 'Apple Inc')"
            ).lastrowid
        )
        # Long-term buy+sell (>12 months), short-term buy+sell, and same-day buy+sell.
        for idx, (etype, day, qty, px, amt) in enumerate(
            [
                ("BUY", "2023-05-01", "10", "100", "1000"),
                ("SELL", "2025-06-01", "4", "150", "600"),
                ("BUY", "2025-07-01", "2", "160", "320"),
                ("SELL", "2025-07-01", "2", "170", "340"),
            ],
            1,
        ):
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                    source_kind, dedup_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '0', 'manual', ?, '2025-01-01')
                """,
                (etype, acc, aapl, day, qty, px, amt, f"k{idx}"),
            )

    ledger = load_ledger(conn, as_of=date(2026, 12, 18))
    rep = replay_lots(ledger)
    # Same-day trades on an unknown-listing share must NOT be matched as speculative.
    assert rep.speculative_matches == []

    g = realized_gains(ledger, "2025-26", PAN, replay=rep)
    assert g.rows == [] and g.speculative_rows == []
    assert len(g.incomplete_rows) == 2
    assert all(r.status == "work_this_out_by_hand" for r in g.incomplete_rows)
    assert all(LISTING_NOT_KNOWN in r.reasons for r in g.incomplete_rows)
    # >12m sale is possibly_112a=True so Schedule 112A flags it; same-day buy/sell matched against
    # remaining long-term lot from 2023-05-01 is also >12m!
    assert all(r.possibly_112a is True for r in g.incomplete_rows)
    assert "Apple Inc" in export_schedule_112a_csv(g)

    harvest = tax_harvesting(ledger, "2026-27", PAN, replay=rep)
    assert harvest.gain_suggestions == [] and harvest.loss_suggestions == []
    assert any(
        LISTING_NOT_KNOWN in [reason.code for reason in item.reasons]
        for item in harvest.left_out
    )

    inc = compute_income(ledger, "2025-26", pan=PAN, replay=rep)
    pack = build_tax_pack(ledger=ledger, gains=g, income=inc, generated_at=FIXED_UTC)
    assert pack.complete is False
    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes), "r") as zf:
        left_out_csv = zf.read("sales_left_out.csv").decode("utf-8")
        assert "Apple Inc" in left_out_csv
        assert "Answer whether this share or ETF is listed in India" in left_out_csv

    # Quality lists Apple Inc as listing_not_known.
    health = build_data_health(ledger, conn, cfg)
    assert any(
        it["code"] == LISTING_NOT_KNOWN and it["instrument_id"] == aapl for it in health["items"]
    )

    # Answer once via Quality batch API -> settles Tax, Schedule 112A, Tax Pack, MCP and Quality.
    resp = client.put(
        "/api/instruments/listing/batch",
        json={"answers": [{"instrument_id": aapl, "indian_listed": True}]},
        headers=HDRS,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["listing_status"] == LISTING_STATUS_INDIAN

    ledger2 = load_ledger(conn, as_of=date(2026, 12, 18))
    rep2 = replay_lots(ledger2)
    assert len(rep2.speculative_matches) == 1
    g2 = realized_gains(ledger2, "2025-26", PAN, replay=rep2)
    assert g2.incomplete_rows == []
    assert len(g2.rows) == 1 and g2.rows[0].section == "112A"
    assert "Apple Inc" in export_schedule_112a_csv(g2)
    health2 = build_data_health(ledger2, conn, cfg)
    assert not any(it["code"] == LISTING_NOT_KNOWN for it in health2["items"])

    # MCP agrees too.
    mcp = create_mcp_server(cfg)
    raw = asyncio.run(
        mcp.call_tool("get_realized_gains", {"fy": "2025-26", "pan": PAN, "include_rows": True})
    )
    blocks = raw.content if hasattr(raw, "content") else (raw[0] if isinstance(raw, tuple) else raw)
    payload = json.loads(blocks[0].text)
    assert payload["incomplete_rows"] == []
    assert len(payload["rows"]) == 1 and payload["rows"][0]["section"] == "112A"

    # Marking an Indian share unlisted (False) puts it back in work-this-out-by-hand (not listing_not_known).
    resp2 = client.put(
        f"/api/instruments/{aapl}/listing",
        json={"indian_listed": False},
        headers=HDRS,
    )
    assert resp2.status_code == 200
    g3 = realized_gains(load_ledger(conn, as_of=date(2026, 12, 18)), "2025-26", PAN)
    assert g3.rows == []
    assert all(r.reasons == ("custom_asset_tax_unsupported",) and r.possibly_112a is False for r in g3.incomplete_rows)
    conn.close()


def test_a_share_marked_unlisted_is_not_described_as_a_custom_asset_or_bond(tmp_path: Path) -> None:
    _cfg, conn, acc = _setup(tmp_path)
    with write_tx(conn):
        for name, isin in (("Unlisted Co", INFY_ISIN), ("Example Bond", "INE999A07012")):
            iid = int(
                conn.execute(
                    "INSERT INTO instruments (kind, isin, name) VALUES ('equity', ?, ?)",
                    (isin, name),
                ).lastrowid
            )
            # Selling more than was bought leaves a matched and an unmatched part.
            for etype, day, qty in (("BUY", "2025-05-01", "10"), ("SELL", "2025-08-01", "15")):
                conn.execute(
                    """
                    INSERT INTO ledger_events (
                        event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                        fees, source_kind, dedup_key, created_at
                    ) VALUES (?, ?, ?, ?, ?, '100', ?, '0', 'manual', ?, '2025-01-01')
                    """,
                    (etype, acc, iid, day, qty, str(int(qty) * 100), f"{name} {etype}"),
                )
            if name == "Unlisted Co":
                unlisted = iid
    set_indian_listed(conn, unlisted, False)

    ledger = load_ledger(conn, as_of=date(2026, 12, 18))
    g = realized_gains(ledger, "2025-26", PAN)
    pack = build_tax_pack(
        ledger=ledger,
        gains=g,
        income=compute_income(ledger, "2025-26", pan=PAN),
        generated_at=FIXED_UTC,
    )
    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes), "r") as zf:
        text = zf.read("sales_left_out.csv").decode("utf-8")
    left_out = list(
        csv.DictReader(line for line in text.splitlines() if not line.startswith("#"))
    )
    texts = {
        name: [r.note for r in g.incomplete_rows if r.instrument_name == name]
        + [
            row[column]
            for row in left_out
            if row["Instrument"] == name
            for column in ("Note", "What To Enter")
        ]
        for name in ("Unlisted Co", "Example Bond")
    }
    assert len(texts["Unlisted Co"]) == len(texts["Example Bond"]) == 6
    assert all("marked as not listed in India" in t for t in texts["Unlisted Co"])
    assert not any("bond" in t for t in texts["Unlisted Co"])
    assert all("custom assets or bonds" in t for t in texts["Example Bond"])
    conn.close()


def test_manual_entry_infy_without_isin_names_infosys_and_allows_different_share(
    tmp_path: Path,
) -> None:
    _cfg, conn, client = _api(tmp_path)
    with write_tx(conn):
        infy_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name) "
                "VALUES ('equity', ?, 'INFY', 'NSE', 'Infosys Ltd')",
                (INFY_ISIN,),
            ).lastrowid
        )
    base_payload = {
        "pan": PAN,
        "kind": "equity",
        "name": "Infosys ADR",
        "ticker": "INFY",
        "event_type": "BUY",
        "trade_date": "2025-05-01",
        "quantity": "10",
        "price": "1500",
        "amount": "15000",
    }
    r1 = client.post("/api/manual-events", json=base_payload, headers=HDRS)
    assert r1.status_code == 409, r1.text
    detail = r1.json()["detail"]
    assert detail["code"] == "ticker_matches_indian_share"
    assert "Infosys Ltd" in detail["message"]
    assert detail["matches"][0]["id"] == infy_id

    # Confirming it is a different share creates a separate ISIN-less instrument with no NSE exchange.
    r2 = client.post(
        "/api/manual-events",
        json={**base_payload, "confirm_different_instrument": True},
        headers=HDRS,
    )
    assert r2.status_code == 200, r2.text
    rows = conn.execute(
        "SELECT id, isin, ticker, exchange, name FROM instruments WHERE ticker = 'INFY' ORDER BY id"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0]["isin"] == INFY_ISIN
    assert rows[1]["isin"] is None and rows[1]["exchange"] is None and rows[1]["name"] == "Infosys ADR"
    conn.close()


def test_feeds_and_load_time_hiding_for_non_indian_and_unknown_shares(tmp_path: Path) -> None:
    _cfg, conn, acc = _setup(tmp_path)
    with write_tx(conn):
        us_hal = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, sector, market_cap) "
                "VALUES ('equity', 'US4062161017', 'HAL', 'NYSE', 'Halliburton Co', 'Old Indian Sector', 'Large Cap')"
            ).lastrowid
        )
        in_hal = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name) "
                "VALUES ('equity', ?, 'HAL', 'NSE', 'Hindustan Aeronautics Ltd')",
                (HAL_ISIN,),
            ).lastrowid
        )
        unk = int(
            conn.execute(
                "INSERT INTO instruments (kind, ticker, name) VALUES ('equity', 'AAPL', 'Apple Inc')"
            ).lastrowid
        )
        for idx, iid in enumerate((us_hal, in_hal, unk), 1):
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                    source_kind, dedup_key, created_at
                ) VALUES ('BUY', ?, ?, '2025-05-01', '10', '100', '1000', '0', 'manual', ?, '2025-05-01')
                """,
                (acc, iid, f"k{idx}"),
            )
        # Pre-existing Indian feed price + manual price on us_hal.
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-17', 'yahoo_historical', '4500')",
            (us_hal,),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-16', 'manual', '2500')",
            (us_hal,),
        )

    # Load-time hiding: us_hal hides Yahoo price and Indian sector/market_cap, keeps manual price.
    ledger = load_ledger(conn, as_of=date(2026, 12, 18))
    assert ledger.instruments[us_hal].sector is None
    assert ledger.instruments[us_hal].market_cap is None
    assert [p.source for p in ledger.prices_by_inst[us_hal]] == ["manual"]

    # Yahoo historical skips us_hal and unk, only asks for in_hal.
    requested_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        requested_urls.append(str(req.url))
        return httpx.Response(
            200,
            json={"chart": {"result": [{"timestamp": [1767600000], "indicators": {"quote": [{"close": [4200.0]}]}}]}},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        res = sync_historical_equity_prices(conn, http=http)
    assert res["held_instruments"] == 1
    assert all("AAPL" not in u for u in requested_urls)

    # NSE index metadata only enriches in_hal, never us_hal or unk.
    csv_text = f"Company Name,Industry,Symbol,Series,ISIN Code\nHindustan Aero,Aerospace,HAL,EQ,{HAL_ISIN}\nApple India,IT,AAPL,EQ,INE000A01099\n"
    sync_equity_metadata(conn, csv_overrides={"ind_nifty100list.csv": csv_text})
    assert conn.execute("SELECT sector FROM instruments WHERE id = ?", (in_hal,)).fetchone()[0] == "Aerospace"
    assert conn.execute("SELECT sector FROM instruments WHERE id = ?", (unk,)).fetchone()[0] is None

    # BSE held equities and NSE CA symbol lookup ignore us_hal and unk.
    bse_held = held_equity_instruments(conn, as_of=date(2026, 12, 18))
    assert [h.isin for h in bse_held] == [HAL_ISIN]
    assert _dated_instrument_isin_for_symbol(conn, "HAL", date(2026, 1, 1)) == HAL_ISIN

    # immediate.py skips unk until answered listed, and answering True clears tried-today cache.
    assert unk not in instruments_needing_prices(conn)
    _record_attempted(conn, {unk})
    assert unk in _attempted_today(conn, date(2026, 12, 18))
    set_indian_listed(conn, unk, True)
    assert unk not in _attempted_today(conn, date(2026, 12, 18))
    assert unk in instruments_needing_prices(conn)
    conn.close()


def test_import_reverse_match_all_three_answers_and_foreign_rupee_confirmation(
    tmp_path: Path,
) -> None:
    # 1. Reverse match: existing ISIN-less HAL + incoming INE066F01020 file for all 3 states.
    for state in ("not_listed", "listed", "unanswered"):
        cfg, conn, acc = _setup(tmp_path / state)
        with write_tx(conn):
            meta = (
                '{"indian_listed": false}'
                if state == "not_listed"
                else '{"indian_listed": true}'
                if state == "listed"
                else "{}"
            )
            hal_nol = int(
                conn.execute(
                    "INSERT INTO instruments (kind, ticker, name, metadata) VALUES ('equity', 'HAL', 'Halliburton', ?)",
                    (meta,),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                    source_kind, dedup_key, created_at
                ) VALUES ('BUY', ?, ?, '2025-04-01', '5', '100', '500', '0', 'manual', 'h1', '2025-04-01')
                """,
                (acc, hal_nol),
            )
        csv = (
            f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"TB1,{PAN},equity,{HAL_ISIN},HAL,Hindustan Aeronautics Ltd,BUY,2025-06-01,2,4000,8000,0\n"
        ).encode()
        prev = preview_import(conn, csv, "hal.csv")
        if state == "unanswered":
            assert len(prev.instrument_questions) == 1
            assert prev.instrument_questions[0].question_kind == "isin_matches_unlisted_ticker"
            with pytest.raises(CommitBlockedError):
                commit_import(
                    conn, cfg, prev, csv,
                    pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
                )
        else:
            assert prev.instrument_questions == []
            commit_import(
                conn, cfg, prev, csv,
                pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            )
            rows = conn.execute("SELECT id, isin FROM instruments WHERE ticker = 'HAL' ORDER BY id").fetchall()
            if state == "not_listed":
                assert len(rows) == 2 and rows[0]["isin"] is None and rows[1]["isin"] == HAL_ISIN
            else:
                assert len(rows) == 1 and rows[0]["id"] == hal_nol and rows[0]["isin"] == HAL_ISIN
        conn.close()

    # 2. Foreign-ISIN rupee confirmation gate blocks new commit, but reread works without asking again.
    cfg, conn, _acc = _setup(tmp_path / "foreign-gate")
    us_csv = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"US1,{PAN},equity,{AAPL_ISIN},AAPL,Apple Inc,BUY,2025-05-01,10,200,2000,0\n"
    ).encode()
    prev = preview_import(conn, us_csv, "aapl.csv")
    assert prev.foreign_isin_rupee_confirmation_needed is True
    with pytest.raises(CommitBlockedError):
        commit_import(
            conn, cfg, prev, us_csv,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        )
    res = commit_import(
        conn, cfg, prev, us_csv,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        confirm_foreign_isin_rupees=True,
    )
    assert res.inserted_events == 1
    rr_prev, rr_bytes, rr_ctx = reread_import_preview(conn, cfg, res.import_file_id)
    assert rr_prev.foreign_isin_rupee_confirmation_needed is False
    rr_res = commit_reread_import(conn, cfg, rr_prev, rr_bytes, rr_ctx)
    assert rr_res.inserted_events == 1
    conn.close()


def test_undo_and_reread_of_old_ticker_matched_import_and_mapped_different_share(
    tmp_path: Path,
) -> None:
    cfg, conn, _acc = _setup(tmp_path)
    with write_tx(conn):
        infy_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name) "
                "VALUES ('equity', ?, 'INFY', 'NSE', 'Infosys Ltd')",
                (INFY_ISIN,),
            ).lastrowid
        )
    # Simulate an import that was filed to Infosys Ltd by ticker without ISIN (using use_existing).
    csv_a = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"TB1,{PAN},equity,,INFY,INFY,BUY,2025-04-10,10,1500,15000,0\n"
    ).encode()
    prev_a = preview_import(conn, csv_a, "old_a.csv")
    assert len(prev_a.instrument_questions) == 1
    ans_a = {prev_a.instrument_questions[0].instrument_key: f"use_existing:{infy_id}"}
    # Must-fix #1: answering `use_existing` only at commit without re-previewing is refused.
    with pytest.raises(PreviewOutdatedError):
        commit_import(
            conn, cfg, prev_a, csv_a,
            pan_confirmations={u.account_key: PAN for u in prev_a.unconfirmed_accounts},
            instrument_answers=ans_a,
        )
    prev_a2 = preview_import(conn, csv_a, "old_a.csv", instrument_answers=ans_a)
    res_a = commit_import(
        conn, cfg, prev_a2, csv_a,
        pan_confirmations={u.account_key: PAN for u in prev_a2.unconfirmed_accounts},
        instrument_answers=ans_a,
    )
    # Re-importing the exact same trade with a different filename and answering `use_existing`
    # catches the conflict instead of double-counting (10 INFY stays 10).
    prev_dup = preview_import(conn, csv_a, "old_a_overlap.csv", instrument_answers=ans_a)
    assert prev_dup.new_count == 0 and (prev_dup.duplicate_count + prev_dup.conflict_count) == 1

    csv_b = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"TB1,{PAN},equity,,INFY,INFY,BUY,2025-04-12,5,1520,7600,0\n"
    ).encode()
    prev_b0 = preview_import(conn, csv_b, "old_b.csv")
    ans_b = {prev_b0.instrument_questions[0].instrument_key: f"use_existing:{infy_id}"}
    prev_b = preview_import(conn, csv_b, "old_b.csv", instrument_answers=ans_b)
    res_b = commit_import(
        conn, cfg, prev_b, csv_b,
        pan_confirmations={u.account_key: PAN for u in prev_b.unconfirmed_accounts},
        instrument_answers=ans_b,
    )

    # Re-read of old_a keeps rows pinned to Infosys Ltd without asking again.
    rr_prev, rr_bytes, rr_ctx = reread_import_preview(conn, cfg, res_a.import_file_id)
    assert rr_prev.instrument_questions == []
    commit_reread_import(conn, cfg, rr_prev, rr_bytes, rr_ctx)
    assert [h.units for h in compute_holdings(load_ledger(conn))] == [Decimal("15")]

    # Undo of old_b replays old_a cleanly on the pinned Infosys Ltd instrument.
    reverse_import(conn, res_b.import_file_id)
    assert [h.units for h in compute_holdings(load_ledger(conn))] == [Decimal("10")]

    # Mapped file with ticker INFY and no ISIN does NOT auto-select Infosys Ltd; offers it as candidate.
    raw = b"Date,Ticker,Type,Qty,Price\n2025-05-01,INFY,Buy,3,20\n"
    plan = analyze_mapping(conn, raw, "us.csv", mapping={"kind": "shares_etf"})
    iq = next(q for q in plan["questions"]["instruments"] if q["key"] == "ticker:infy")
    assert iq["value"] is None
    assert any(c.get("isin") == INFY_ISIN for c in iq["candidates"])
    # Choosing `different: true` lets the user preview AND commit without asking the question again.
    mapping2 = dict(plan["mapping"])
    mapping2["kind"] = "shares_etf"
    mapping2["account_name"] = "US Broker"
    mapping2["instruments"] = {
        "ticker:infy": {"different": True, "name": "Infosys ADR", "ticker": "INFY"}
    }
    plan2 = analyze_mapping(conn, raw, "us.csv", mapping=mapping2)
    assert plan2["can_preview"] is True, (plan2["errors"], plan2["missing"])
    iq2 = next(q for q in plan2["questions"]["instruments"] if q["key"] == "ticker:infy")
    assert iq2["value"]["different"] is True
    prev_diff = preview_import(conn, raw, "us.csv", mapping=plan2["mapping"])
    assert prev_diff.instrument_questions == []
    commit_import(
        conn, cfg, prev_diff, raw,
        pan_confirmations={u.account_key: PAN for u in prev_diff.unconfirmed_accounts},
    )
    infy_rows = conn.execute(
        "SELECT id, isin, name FROM instruments WHERE ticker = 'INFY' ORDER BY id"
    ).fetchall()
    assert len(infy_rows) == 2 and infy_rows[0]["isin"] == INFY_ISIN and infy_rows[1]["isin"] is None
    conn.close()


def test_review_queue_cli_undo_isin_cleanup_foreign_reverse_search_and_proposer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chavanni.cli.main import main as cli_main
    from chavanni.core.extensions.corporate_action_proposer import _resolve_feed_row_instrument
    from chavanni.core.review_queue import (
        approve_review_item,
        enqueue_statement,
        preview_review_item,
    )

    cfg, conn, client = _api(tmp_path)
    with write_tx(conn):
        infy_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name) "
                "VALUES ('equity', ?, 'INFY', 'NSE', 'Infosys Ltd')",
                (INFY_ISIN,),
            ).lastrowid
        )
        us_hal = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, name, metadata) "
                "VALUES ('equity', ?, 'HAL', 'Halliburton Co', '{\"indian_listed\": false}')",
                ("US4062161017",),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-16', 'nse_bhavcopy', '4500')",
            (us_hal,),
        )
        bench_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, ticker, name) VALUES ('benchmark', 'NIFTY50', 'Nifty 50')"
            ).lastrowid
        )

    # Create initial AAPL holding without an ISIN via manual entry (so it has a real undoable origin).
    r_aapl = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "event_type": "BUY",
            "kind": "equity",
            "ticker": "AAPL",
            "name": "Apple Inc",
            "trade_date": "2025-04-01",
            "quantity": "2",
            "price": "180",
            "amount": "360",
        },
        headers=HDRS,
    )
    assert r_aapl.status_code == 200, r_aapl.text
    aapl_nol = int(
        conn.execute("SELECT id FROM instruments WHERE ticker = 'AAPL' AND isin IS NULL").fetchone()[0]
    )

    # Should-fix: search hides Indian bhavcopy price on US Halliburton.
    s_resp = client.get("/api/instruments/search?q=Halliburton", headers=HDRS)
    assert s_resp.status_code == 200
    assert s_resp.json()[0]["latest_price"] is None

    # Should-fix: corporate_action_proposer ignores US Halliburton when matching NSE symbol HAL.
    fake_ca_row = {"isin": None, "symbol": "HAL"}
    assert _resolve_feed_row_instrument(conn, fake_ca_row) is None

    # Should-fix: manual entry rejects benchmark or mismatched existing_instrument_id.
    bad_man = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "event_type": "BUY",
            "kind": "equity",
            "ticker": "INFY",
            "name": "Infosys Ltd",
            "existing_instrument_id": bench_id,
            "trade_date": "2025-05-01",
            "quantity": "1",
            "price": "1500",
            "amount": "1500",
        },
        headers=HDRS,
    )
    assert bad_man.status_code == 400

    # Must-fix #6: Foreign-ISIN reverse match asks when existing AAPL has no ISIN & no answer.
    aapl_csv = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"US1,{PAN},equity,{AAPL_ISIN},AAPL,Apple Inc,BUY,2025-05-01,3,190,570,0\n"
    ).encode()
    prev_us = preview_import(conn, aapl_csv, "aapl_us.csv")
    assert len(prev_us.instrument_questions) == 1
    assert prev_us.instrument_questions[0].question_kind == "isin_matches_unlisted_ticker"
    assert prev_us.instrument_questions[0].candidate_instrument_id == aapl_nol
    # Answer same share + re-preview + commit populates US ISIN on aapl_nol, and undo clears it (#8)!
    ans_us = {prev_us.instrument_questions[0].instrument_key: f"use_existing:{aapl_nol}"}
    prev_us2 = preview_import(conn, aapl_csv, "aapl_us.csv", instrument_answers=ans_us)
    res_us = commit_import(
        conn, cfg, prev_us2, aapl_csv,
        pan_confirmations={u.account_key: PAN for u in prev_us2.unconfirmed_accounts},
        instrument_answers=ans_us,
        confirm_foreign_isin_rupees=True,
    )
    assert conn.execute("SELECT isin FROM instruments WHERE id = ?", (aapl_nol,)).fetchone()[0] == AAPL_ISIN
    reverse_import(conn, res_us.import_file_id)
    assert conn.execute("SELECT isin FROM instruments WHERE id = ?", (aapl_nol,)).fetchone()[0] is None

    # Must-fix #3: Review queue enforces both instrument match question and foreign-ISIN rupee gate.
    stmt = {
        "format": "statement-v1",
        "events": [
            {
                "account": "RQ1",
                "pan": PAN,
                "institution": "TestB",
                "kind": "equity",
                "ticker": "INFY",
                "name": "INFY",
                "event_type": "BUY",
                "trade_date": "2025-06-01",
                "quantity": "1",
                "price": "1500.00",
                "amount": "1500.00",
                "fees": "0.00",
            },
            {
                "account": "RQ1",
                "pan": PAN,
                "institution": "TestB",
                "kind": "equity",
                "isin": "US5949181045",
                "ticker": "MSFT",
                "name": "Microsoft Corp",
                "event_type": "BUY",
                "trade_date": "2025-06-02",
                "quantity": "1",
                "price": "400.00",
                "amount": "400.00",
                "fees": "0.00",
            },
        ],
    }
    sub = enqueue_statement(
        conn, statement=stmt, producer="test", producer_label="test"
    )
    rq_id = int(sub.submission_id)
    rq_prev = preview_review_item(conn, cfg, rq_id)
    assert len(rq_prev["statement_preview"].instrument_questions) == 1
    assert rq_prev["statement_preview"].foreign_isin_rupee_confirmation_needed is True
    # Approving without answers must fail.
    with pytest.raises(CommitBlockedError):
        approve_review_item(conn, cfg, rq_id, preview_revision=rq_prev["preview_revision"])
    # Answering both via owner_choices, re-previewing, then approving succeeds.
    q_key = rq_prev["statement_preview"].instrument_questions[0].instrument_key
    choices = {
        "instrument_answers": {q_key: f"use_existing:{infy_id}"},
        "confirm_foreign_isin_rupees": True,
    }
    rq_prev2 = preview_review_item(conn, cfg, rq_id, owner_choices=choices)
    done_rq = approve_review_item(
        conn, cfg, rq_id, preview_revision=rq_prev2["preview_revision"], owner_choices=choices
    )
    assert done_rq["state"] == "applied"

    # Must-fix #7: CLI --ticker-match resolves ticker match question.
    cli_file = tmp_path / "cli_infy.csv"
    cli_file.write_text(
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"CLI1,{PAN},equity,,INFY,INFY,BUY,2025-07-01,2,1600,3200,0\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["import", str(cli_file), "--pan", PAN, "--commit"])
    assert exc_info.value.code == 1
    cli_main(["import", str(cli_file), "--pan", PAN, "--ticker-match", "existing", "--commit"])
    conn.close()


def test_undo_accepts_legacy_empty_isin_ticker_match_and_shared_amfi_code(tmp_path: Path) -> None:
    cfg, conn, _acc = _setup(tmp_path)
    # 1. Legacy case: an import with an Indian ISIN was filed to an instrument whose stored ISIN
    # is blank (matching ticker) — undo replaying that import must not refuse it.
    with write_tx(conn):
        legacy_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, name, metadata) "
                "VALUES ('equity', NULL, 'LEG', 'Legacy Co', '{\"indian_listed\": true}')"
            ).lastrowid
        )
    csv1 = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"TB1,{PAN},equity,INE002A01018,LEG,Legacy Co,BUY,2025-04-01,5,100,500,0\n"
    ).encode()
    prev1 = preview_import(conn, csv1, "leg1.csv")
    commit_import(
        conn, cfg, prev1, csv1,
        pan_confirmations={u.account_key: PAN for u in prev1.unconfirmed_accounts},
    )
    # Simulate pre-#327 DB state where stored row had empty ISIN despite import carrying one.
    with write_tx(conn):
        conn.execute("UPDATE instruments SET isin = NULL WHERE id = ?", (legacy_id,))
    csv2 = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"TB1,{PAN},equity,,LEG,Legacy Co,BUY,2025-04-05,3,110,330,0\n"
    ).encode()
    prev2 = preview_import(conn, csv2, "leg2.csv")
    res2 = commit_import(
        conn, cfg, prev2, csv2,
        pan_confirmations={u.account_key: PAN for u in prev2.unconfirmed_accounts},
    )
    # Undoing csv2 replays csv1 — must succeed even though stored ISIN is empty.
    reverse_import(conn, res2.import_file_id)
    assert [h.units for h in compute_holdings(load_ledger(conn))] == [Decimal("5")]

    # 2. Shared AMFI code across two fund ISINs (payout vs reinvestment): undo must not refuse.
    with write_tx(conn):
        mf_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, amfi_code, name) "
                "VALUES ('mutual_fund', 'INF200K01015', '120503', 'Test Direct Fund')"
            ).lastrowid
        )
    mf1 = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"MF1,{PAN},mutual_fund,INF200K01015,,Test Direct Fund,BUY,2025-04-01,10,50,500,0\n"
    ).encode()
    pmf1 = preview_import(conn, mf1, "mf1.csv")
    rmf1 = commit_import(
        conn, cfg, pmf1, mf1,
        pan_confirmations={u.account_key: PAN for u in pmf1.unconfirmed_accounts},
    )
    # Mutate stored ISIN to sibling ISIN sharing the same AMFI code, and add second import.
    mf2 = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"MF1,{PAN},mutual_fund,INF200K01015,,Test Direct Fund,BUY,2025-04-10,5,52,260,0\n"
    ).encode()
    pmf2 = preview_import(conn, mf2, "mf2.csv")
    rmf2 = commit_import(
        conn, cfg, pmf2, mf2,
        pan_confirmations={u.account_key: PAN for u in pmf2.unconfirmed_accounts},
    )
    with write_tx(conn):
        conn.execute(
            "UPDATE instruments SET isin = 'INF200K01023' WHERE id = ?",
            (mf_id,),
        )
        # Update commit 1 statement to include amfi_code so shared-AMFI matching applies.
        c1 = conn.execute(
            "SELECT seq, content FROM import_commits WHERE import_file_id = ?",
            (rmf1.import_file_id,),
        ).fetchone()
        cdata = json.loads(c1["content"])
        for spec in cdata["statement"]["instruments"].values():
            spec["amfi_code"] = "120503"
        from chavanni.core.ingest.pipeline.undo import commit_checksum, content_checksum

        new_text = json.dumps(cdata)
        new_sha = content_checksum(new_text)
        inst_json = conn.execute(
            "SELECT instruments FROM import_commits WHERE seq = ?", (c1["seq"],)
        ).fetchone()[0]
        conn.execute(
            "UPDATE import_commits SET content = ?, content_sha = ?, checksum = ? WHERE seq = ?",
            (new_text, new_sha, commit_checksum(c1["seq"], rmf1.import_file_id, inst_json, new_sha), c1["seq"]),
        )
    reverse_import(conn, rmf2.import_file_id)
    conn.close()


def test_reread_wrong_isin_suffix_undo_chain_isin_cleanup_remember_different_and_answer_bounds(
    tmp_path: Path,
) -> None:
    from chavanni.core.ingest.models import IngestionError

    cfg, conn, client = _api(tmp_path)
    with write_tx(conn):
        infy_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name) "
                "VALUES ('equity', ?, 'INFY', 'NSE', 'Infosys Ltd')",
                (INFY_ISIN,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name) "
            "VALUES ('equity', 'INE002A01018', 'RELIANCE', 'NSE', 'Reliance Industries')",
        )
        bench_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, ticker, name) VALUES ('benchmark', 'NIFTY50', 'Nifty 50')"
            ).lastrowid
        )

    # Finding 2: INFY-EQ matched to Infosys Ltd (`INFY`) must NOT block a later undo.
    eq_csv = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"TB1,{PAN},equity,,INFY-EQ,INFY-EQ,BUY,2025-04-10,5,1500,7500,0\n"
    ).encode()
    p_eq0 = preview_import(conn, eq_csv, "eq1.csv")
    assert len(p_eq0.instrument_questions) == 1
    ans_eq = {p_eq0.instrument_questions[0].instrument_key: f"use_existing:{infy_id}"}
    # Finding 5: benchmark ID or huge overflowing ID must be refused cleanly with IngestionError.
    with pytest.raises(IngestionError):
        preview_import(
            conn, eq_csv, "eq1.csv",
            instrument_answers={p_eq0.instrument_questions[0].instrument_key: f"use_existing:{bench_id}"},
        )
    with pytest.raises(IngestionError):
        preview_import(
            conn, eq_csv, "eq1.csv",
            instrument_answers={p_eq0.instrument_questions[0].instrument_key: f"use_existing:{1 << 80}"},
        )
    p_eq = preview_import(conn, eq_csv, "eq1.csv", instrument_answers=ans_eq)
    commit_import(
        conn, cfg, p_eq, eq_csv,
        pan_confirmations={u.account_key: PAN for u in p_eq.unconfirmed_accounts},
        instrument_answers=ans_eq,
    )
    infy2_csv = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"TB1,{PAN},equity,{INFY_ISIN},INFY,Infosys Ltd,BUY,2025-04-15,3,1510,4530,0\n"
    ).encode()
    p_infy2 = preview_import(conn, infy2_csv, "infy2.csv")
    r_infy2 = commit_import(
        conn, cfg, p_infy2, infy2_csv,
        pan_confirmations={u.account_key: PAN for u in p_infy2.unconfirmed_accounts},
    )
    reverse_import(conn, r_infy2.import_file_id)

    # Finding 1: Re-read must NOT pin when the saved import's ISIN differs from the stored row's ISIN.
    other_isin = "INE467B01029"  # TCS
    wrong_csv = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"TB2,{PAN},equity,{other_isin},TCS,TCS Ltd,BUY,2025-05-01,2,3500,7000,0\n"
    ).encode()
    p_wrong = preview_import(conn, wrong_csv, "wrong.csv")
    r_wrong = commit_import(
        conn, cfg, p_wrong, wrong_csv,
        pan_confirmations={u.account_key: PAN for u in p_wrong.unconfirmed_accounts},
    )
    # Simulate an instrument whose ISIN no longer matches the file's ISIN (`other_isin`), so
    # re-read must move the rows to a fresh `other_isin` row instead of pinning to the wrong one.
    tcs_row_id = int(
        conn.execute("SELECT id FROM instruments WHERE isin = ?", (other_isin,)).fetchone()[0]
    )
    with write_tx(conn):
        conn.execute(
            "UPDATE instruments SET isin = 'INE040A01034', name = 'Wrong Co' WHERE id = ?",
            (tcs_row_id,),
        )
    rr_prev, rr_bytes, rr_ctx = reread_import_preview(conn, cfg, r_wrong.import_file_id)
    commit_reread_import(conn, cfg, rr_prev, rr_bytes, rr_ctx)
    fixed_isin = conn.execute(
        """
        SELECT i.isin FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id
        WHERE le.import_file_id = ? AND le.event_type != 'REVERSAL'
        ORDER BY le.id DESC LIMIT 1
        """,
        (r_wrong.import_file_id,),
    ).fetchone()[0]
    assert fixed_isin == other_isin

    # Finding 3: A (no ISIN) -> B (adds HAL_ISIN) -> C (also HAL_ISIN); undo B then undo C clears ISIN.
    r_a = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "event_type": "BUY",
            "kind": "equity",
            "ticker": "HAL",
            "name": "Halliburton",
            "trade_date": "2025-04-01",
            "quantity": "1",
            "price": "100",
            "amount": "100",
        },
        headers=HDRS,
    )
    assert r_a.status_code == 200, r_a.text
    hal_nol = int(conn.execute("SELECT id FROM instruments WHERE ticker = 'HAL' AND isin IS NULL").fetchone()[0])
    csv_b = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"H1,{PAN},equity,{HAL_ISIN},HAL,HAL India,BUY,2025-04-10,2,4000,8000,0\n"
    ).encode()
    pb0 = preview_import(conn, csv_b, "b.csv")
    ans_b = {pb0.instrument_questions[0].instrument_key: f"use_existing:{hal_nol}"}
    pb = preview_import(conn, csv_b, "b.csv", instrument_answers=ans_b)
    rb = commit_import(
        conn, cfg, pb, csv_b,
        pan_confirmations={u.account_key: PAN for u in pb.unconfirmed_accounts},
        instrument_answers=ans_b,
    )
    csv_c = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"H1,{PAN},equity,{HAL_ISIN},HAL,HAL India,BUY,2025-04-12,3,4100,12300,0\n"
    ).encode()
    pc = preview_import(conn, csv_c, "c.csv")
    rc = commit_import(
        conn, cfg, pc, csv_c,
        pan_confirmations={u.account_key: PAN for u in pc.unconfirmed_accounts},
    )
    assert conn.execute("SELECT isin FROM instruments WHERE id = ?", (hal_nol,)).fetchone()[0] == HAL_ISIN
    # Undo B first: C still supports HAL_ISIN, so ISIN stays AND ownership transfers to C.
    reverse_import(conn, rb.import_file_id)
    assert conn.execute("SELECT isin FROM instruments WHERE id = ?", (hal_nol,)).fetchone()[0] == HAL_ISIN
    # Now undo C: no remaining import supports HAL_ISIN, so ISIN clears back to NULL.
    reverse_import(conn, rc.import_file_id)
    assert conn.execute("SELECT isin FROM instruments WHERE id = ?", (hal_nol,)).fetchone()[0] is None

    # Finding 4: Marking an ISIN-less INFY holding `indian_listed=False` skips re-asking in imports & manual entry.
    r_adr = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "event_type": "BUY",
            "kind": "equity",
            "ticker": "INFY",
            "name": "Infosys ADR",
            "confirm_different_instrument": True,
            "indian_listed": False,
            "trade_date": "2025-05-10",
            "quantity": "2",
            "price": "18",
            "amount": "36",
        },
        headers=HDRS,
    )
    assert r_adr.status_code == 200, r_adr.text
    # Next ISIN-less INFY import does not ask about Infosys Ltd again.
    adr_csv = (
        f"account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"US1,{PAN},equity,,INFY,Infosys ADR,BUY,2025-05-15,1,19,19,0\n"
    ).encode()
    p_adr = preview_import(conn, adr_csv, "adr.csv")
    assert p_adr.instrument_questions == []
    # Next manual sale for Infosys ADR does not 409 either.
    r_adr_sell = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "event_type": "SELL",
            "kind": "equity",
            "ticker": "INFY",
            "name": "Infosys ADR",
            "trade_date": "2025-05-20",
            "quantity": "1",
            "price": "20",
            "amount": "20",
        },
        headers=HDRS,
    )
    assert r_adr_sell.status_code == 200, r_adr_sell.text

    # Reclassified holdings: `existing_instrument_id` accepts effective kind matches
    # (e.g. stored `etf` shown as `mutual_fund` FoF, or stored `mutual_fund` shown as `etf`).
    with write_tx(conn):
        fof_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) "
                "VALUES ('etf', 'INF204K01UN9', 'Nippon India Gold Savings Fund of Fund')"
            ).lastrowid
        )
        mf_etf_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, name) "
                "VALUES ('mutual_fund', 'INF204KB14I2', 'NIFTYBEES', 'Nippon India ETF Nifty 50 BeES')"
            ).lastrowid
        )
    r_fof = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "event_type": "BUY",
            "kind": "mutual_fund",
            "isin": "INF204K01UN9",
            "name": "Nippon India Gold Savings Fund of Fund",
            "existing_instrument_id": fof_id,
            "trade_date": "2025-06-01",
            "quantity": "10",
            "price": "25",
            "amount": "250",
        },
        headers=HDRS,
    )
    assert r_fof.status_code == 200, r_fof.text
    r_mf_etf = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "event_type": "BUY",
            "kind": "etf",
            "isin": "INF204KB14I2",
            "ticker": "NIFTYBEES",
            "name": "Nippon India ETF Nifty 50 BeES",
            "existing_instrument_id": mf_etf_id,
            "trade_date": "2025-06-02",
            "quantity": "5",
            "price": "250",
            "amount": "1250",
        },
        headers=HDRS,
    )
    assert r_mf_etf.status_code == 200, r_mf_etf.text
    conn.close()
