"""The monthly fund-disclosure sync also brings the market caps its new holdings need (#589)."""

from pathlib import Path

import pytest

from chavanni.core import jobs
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.jobs import run_job


def _vault(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg, connect_rw(cfg.db_path)


def _held_fund_with_holding(conn, market_cap: str | None) -> None:
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES ('ABCDE1234F', 'Me', 1, '2026-01-01T00:00:00+00:00')"
        )
        account = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES ('mf_folio', 'PPFAS', 'F1', 'ABCDE1234F', '2026-01-01T00:00:00+00:00')"
        ).lastrowid
        scheme = conn.execute(
            "INSERT INTO instruments (kind, name, isin, currency) "
            "VALUES ('mutual_fund', 'A Flexi Cap Fund', 'INF879O01027', 'INR')"
        ).lastrowid
        conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, "
            "price, amount, fees, source_kind, dedup_key, created_at) "
            "VALUES ('BUY', ?, ?, '2026-04-10', '10', '80', '800', '0', 'manual', 'f1', "
            "'2026-01-01T00:00:00+00:00')",
            (account, scheme),
        )
        conn.execute(
            "INSERT INTO mf_portfolio_holdings "
            "(scheme_id, month, holding_isin, holding_name, weight, asset_type, sector, market_cap, "
            "is_hedged, source) VALUES (?, '2026-11', 'INE002A01018', 'Reliance Industries', '0.08', "
            "'equity', NULL, ?, 0, 'nse')",
            (scheme, market_cap),
        )


def test_the_fund_sync_fetches_the_market_caps_it_needs(tmp_path: Path, monkeypatch) -> None:
    cfg, conn = _vault(tmp_path)
    _held_fund_with_holding(conn, market_cap=None)
    conn.close()
    calls = []

    def fake_mf_sync(_conn):
        calls.append("mf")
        return {"schemes_updated": 1, "data_date": "2026-11-30"}

    def fake_metadata(_conn):
        calls.append("metadata")
        return {"instruments_updated": 1, "mf_holdings_updated": 1}

    monkeypatch.setattr(jobs, "sync_mf_portfolios", fake_mf_sync)
    monkeypatch.setattr(jobs, "sync_equity_metadata", fake_metadata)

    result = run_job(cfg, "sync-mf-portfolios")

    assert result.status == "ok"
    assert calls == ["mf", "metadata"]
    assert result.summary["schemes_updated"] == 1
    assert result.summary["sync_equity_metadata"]["mf_holdings_updated"] == 1


def test_a_fully_classified_fund_sync_makes_no_extra_fetch(tmp_path: Path, monkeypatch) -> None:
    cfg, conn = _vault(tmp_path)
    _held_fund_with_holding(conn, market_cap="large")
    conn.close()
    calls = []

    monkeypatch.setattr(
        jobs, "sync_mf_portfolios", lambda _conn: calls.append("mf") or {"schemes_updated": 1}
    )

    def fail_metadata(_conn):
        raise AssertionError("nothing needed classifying, so the index lists must not be fetched")

    monkeypatch.setattr(jobs, "sync_equity_metadata", fail_metadata)

    result = run_job(cfg, "sync-mf-portfolios")

    assert result.status == "ok"
    assert calls == ["mf"]
    assert "sync_equity_metadata" not in result.summary


def test_a_failed_metadata_fetch_still_reports_the_fund_sync(tmp_path: Path, monkeypatch) -> None:
    cfg, conn = _vault(tmp_path)
    _held_fund_with_holding(conn, market_cap=None)
    conn.close()

    monkeypatch.setattr(
        jobs, "sync_mf_portfolios", lambda _conn: {"schemes_updated": 2, "data_date": "2026-11-30"}
    )

    def broken(_conn):
        raise RuntimeError("NSE is down")

    monkeypatch.setattr(jobs, "sync_equity_metadata", broken)

    result = run_job(cfg, "sync-mf-portfolios")

    assert result.status == "ok"
    assert result.summary["schemes_updated"] == 2
    assert "NSE is down" in str(result.summary["sync_equity_metadata"])
