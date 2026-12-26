"""Tests for SBI TT buying exchange rates, carry-back rules, sync guards, overrides and exports (#328)."""

from __future__ import annotations

import io
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import chavanni.core.clock as clock_mod
import chavanni.core.feeds.sbi_fx as sbi_fx_mod
import chavanni.core.fx as fx_mod
from chavanni.core.analytics.data_health import build_data_health
from chavanni.core.config import Config
from chavanni.core.db.backup import write_checked_backup
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.sbi_fx import sync_sbi_fx_rates
from chavanni.core.fx import (
    BUNDLED_SBI_USD_SHA256,
    SOURCE_MANUAL,
    SOURCE_SBI_BUNDLED,
    SOURCE_SBI_TT_BUY,
    delete_manual_fx_rate,
    has_foreign_trades,
    load_bundled_sbi_usd_rates,
    load_fx_store,
    parse_sbi_usd_csv,
    previous_month_end,
    set_manual_fx_rate,
)
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger_export import export_ledger_archive, parse_ledger_export
from chavanni.core.settings import set_app_settings
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
HDRS = {"Origin": "https://localhost"}


def _setup(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, created_at) VALUES (?, 'Primary', '2025-01-01T00:00:00Z')",
            (PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('broker', 'USBroker', 'US-1', ?, '2025-01-01')",
                (PAN,),
            ).lastrowid
        )
    return cfg, conn, acc


def _api(tmp_path: Path):
    cfg, conn, acc = _setup(tmp_path)
    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return cfg, conn, acc, client


def _add_trade(
    conn,
    acc_id: int,
    *,
    currency: str = "USD",
    inst_currency: str | None = None,
    event_type: str = "BUY",
    trade_date: str = "2024-01-15",
    dedup_key: str = "k1",
) -> int:
    icur = inst_currency or currency
    with write_tx(conn):
        row = conn.execute(
            "SELECT id FROM instruments WHERE ticker = 'AAPL' AND currency = ?",
            (icur,),
        ).fetchone()
        if row is not None:
            iid = int(row["id"])
        else:
            iid = int(
                conn.execute(
                    "INSERT INTO instruments (kind, isin, ticker, name, currency) "
                    "VALUES ('equity', ?, 'AAPL', 'Apple Inc', ?)",
                    ("US0378331005" if icur == "USD" else None, icur),
                ).lastrowid
            )
        eid = int(
            conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                    fees, currency, source_kind, dedup_key, created_at, origin
                ) VALUES (?, ?, ?, ?, '10', '150', '1500', '0', ?, 'manual', ?, '2025-01-01', ?)
                """,
                (event_type, acc_id, iid, trade_date, currency, dedup_key, f"manual:{dedup_key}"),
            ).lastrowid
        )
    return eid


def test_bundled_sbi_archive_rules_zeros_multi_rate_gaps_and_month_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even when today_ist() is pinned earlier than the bundle's latest date (2026-12-23),
    # the SHA-256 verified bundled copy must load completely.
    monkeypatch.setattr(clock_mod, "today_ist", lambda: date(2026, 12, 18))
    load_bundled_sbi_usd_rates.cache_clear()
    bundled = load_bundled_sbi_usd_rates()
    assert len(bundled) > 1600
    assert min(bundled) == date(2020, 1, 6)
    assert BUNDLED_SBI_USD_SHA256

    # Multiple rates on 2025-11-21: last non-zero (14:58 -> 88.95) beats earlier (09:04 -> 88.25).
    assert bundled[date(2025, 11, 21)][0] == Decimal("88.95")

    # Zero rows in the archive count as missing (e.g. 2020-01-04 and 2020-05-30 have TT BUY = 0.00).
    assert date(2020, 1, 4) not in bundled
    assert date(2020, 5, 30) not in bundled

    # Synthetic CSV rules: zero after a real rate does NOT erase the real rate; out-of-order rows
    # still pick the later timestamp of the day.
    csv_text = (
        "DATE,PDF FILE,TT BUY,TT SELL\r\n"
        "2025-05-02 15:00,https://github.com/sahilgupta/sbi-fx-ratekeeper/blob/main/a.pdf,85.40,86.25\r\n"
        "2025-05-02 09:00,https://github.com/sahilgupta/sbi-fx-ratekeeper/blob/main/b.pdf,85.10,85.95\r\n"
        "2025-05-02 17:00,https://github.com/sahilgupta/sbi-fx-ratekeeper/blob/main/c.pdf,0.00,0.00\r\n"
        "2025-05-03 09:00,https://github.com/sahilgupta/sbi-fx-ratekeeper/blob/main/d.pdf,0,0\r\n"
    )
    parsed = parse_sbi_usd_csv(csv_text, max_date=date(2026, 12, 18))
    assert list(parsed.keys()) == [date(2025, 5, 2)]
    assert parsed[date(2025, 5, 2)][0] == Decimal("85.40")

    # Lookup rules on the real bundled archive.
    _cfg, conn, _acc = _setup(tmp_path)
    store = load_fx_store(conn)

    # Exact date and 1-7 day lookback inclusive.
    r_exact = store.lookup("USD", date(2024, 1, 15))
    assert r_exact is not None
    assert r_exact.rate == Decimal("82.43")
    assert r_exact.as_of == date(2024, 1, 15)
    assert r_exact.carried_back_days == 0
    assert r_exact.source == SOURCE_SBI_BUNDLED

    # Previous month-end helper (dated rule in Python, not a stored rate type).
    assert previous_month_end(date(2024, 1, 15)) == date(2023, 12, 31)
    assert previous_month_end(date(2024, 3, 10)) == date(2024, 2, 29)
    assert previous_month_end(date(2026, 11, 20)) == date(2026, 10, 31)

    r_dec31 = store.lookup("USD", previous_month_end(date(2024, 1, 15)))
    assert r_dec31 is not None
    assert r_dec31.as_of == date(2023, 12, 30)
    assert r_dec31.rate == Decimal("82.78")
    assert r_dec31.carried_back_days == 1

    r_oct31 = store.lookup("USD", previous_month_end(date(2026, 11, 20)))
    assert r_oct31 is not None
    assert r_oct31.as_of == date(2026, 10, 31)
    assert r_oct31.rate == Decimal("94.36")

    # Exact 7-day carry-back succeeds; 8-day gap fails (returns None).
    # In the bundle, 2020-05-12 has a rate and the next non-zero is 2020-06-02.
    r_day7 = store.lookup("USD", date(2020, 5, 19))
    assert r_day7 is not None and r_day7.as_of == date(2020, 5, 12) and r_day7.carried_back_days == 7
    assert store.lookup("USD", date(2020, 5, 20)) is None
    assert store.lookup("USD", date(2020, 5, 31)) is None

    # Count exact gap days between April 2020 and August 2021 (issue #328 notes 41 gap days).
    gap_days: list[date] = []
    cur = date(2020, 4, 1)
    while cur <= date(2021, 8, 31):
        if store.lookup("USD", cur) is None:
            gap_days.append(cur)
        cur += timedelta(days=1)
    assert len(gap_days) == 41
    assert date(2020, 5, 31) in gap_days
    assert date(2021, 8, 10) in gap_days

    # Date before the archive begins (2020-01-06) returns None.
    assert store.lookup("USD", date(2020, 1, 5)) is None
    assert store.lookup("USD", date(2019, 12, 31)) is None
    conn.close()


def test_tax_takes_an_older_rate_only_once_sbi_rates_reach_the_day(tmp_path: Path) -> None:
    _cfg, conn, _acc = _setup(tmp_path)

    def add(day: str, source: str, rate: str) -> None:
        with write_tx(conn):
            conn.execute(
                "INSERT INTO fx_rates (base, quote, as_of, source, rate) "
                "VALUES ('USD', 'INR', ?, ?, ?)",
                (day, source, rate),
            )

    def for_tax(day: date) -> tuple[date, Decimal] | None:
        found = load_fx_store(conn).tax_lookup("usd", day)
        return None if found is None else (found.as_of, found.rate)

    # SBI's rates start on 6 January 2020; before that, a missing day isn't one SBI skipped.
    add("2019-12-30", SOURCE_MANUAL, "71.00")
    assert for_tax(date(2019, 12, 31)) is None
    assert for_tax(date(2019, 12, 30)) == (date(2019, 12, 30), Decimal("71.00"))

    # The bundled rates reach past 31 December 2023, which SBI published none for.
    assert for_tax(date(2023, 12, 31)) == (date(2023, 12, 30), Decimal("82.78"))

    wanted = date(2026, 12, 31)
    add("2026-12-28", SOURCE_SBI_TT_BUY, "92.00")
    assert for_tax(wanted) is None
    assert load_fx_store(conn).lookup("USD", wanted) is not None
    # A rate typed for a later day doesn't show what SBI published.
    add("2027-01-03", SOURCE_MANUAL, "95.00")
    assert for_tax(wanted) is None
    assert for_tax(date(2027, 1, 3)) == (date(2027, 1, 3), Decimal("95.00"))
    add("2027-01-04", SOURCE_SBI_TT_BUY, "96.00")
    assert for_tax(wanted) == (date(2026, 12, 28), Decimal("92.00"))
    conn.close()


def test_manual_override_precedence_api_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fx_mod, "today_ist", lambda: date(2026, 12, 25))
    _cfg, conn, _acc, client = _api(tmp_path)

    # Set manual override on 2024-01-15 -> wins on 2024-01-15, does NOT beat newer SBI rate on 2024-01-16.
    resp = client.put(
        "/api/fx-rates",
        json={"base": "USD", "as_of": "2024-01-15", "rate": "83.10"},
        headers=HDRS,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["source"] == SOURCE_MANUAL
    assert resp.json()["source_label"] == "Entered by you"

    r15 = load_fx_store(conn).lookup("USD", date(2024, 1, 15))
    assert r15 is not None and r15.rate == Decimal("83.10") and r15.source == SOURCE_MANUAL
    # On 2024-01-16, SBI published a newer rate, which must win over the older manual rate on 2024-01-15.
    r16 = load_fx_store(conn).lookup("USD", date(2024, 1, 16))
    assert r16 is not None and r16.as_of == date(2024, 1, 16) and r16.source == SOURCE_SBI_BUNDLED

    # GET endpoint reports lookup (found & missing) and manual overrides.
    g1 = client.get("/api/fx-rates?base=USD&as_of=2024-01-15", headers=HDRS)
    assert g1.status_code == 200
    body = g1.json()
    assert body["lookup"]["found"] is True
    assert body["lookup"]["rate"] == "83.10"
    assert body["lookup"]["source"] == SOURCE_MANUAL
    assert len(body["manual_rates"]) == 1

    g_gap = client.get("/api/fx-rates?base=USD&as_of=2020-05-31", headers=HDRS)
    assert g_gap.status_code == 200
    assert g_gap.json()["lookup"]["found"] is False
    assert g_gap.json()["lookup"]["rate"] is None

    # Refusals: JSON float, zero, negative, future date, pre-1900 date, underscore, exponent,
    # non-ASCII digits, unsupported currency.
    for bad_payload, expected_status in (
        ({"base": "USD", "as_of": "2024-01-15", "rate": 83.1}, 422),
        ({"base": "USD", "as_of": "2024-01-15", "rate": "0"}, 400),
        ({"base": "USD", "as_of": "2024-01-15", "rate": "-1.5"}, 400),
        ({"base": "USD", "as_of": "2024-01-15", "rate": "1_0"}, 400),
        ({"base": "USD", "as_of": "2024-01-15", "rate": "1e5"}, 400),
        ({"base": "USD", "as_of": "2024-01-15", "rate": "८४.२५"}, 400),
        ({"base": "USD", "as_of": "0002-01-15", "rate": "83.10"}, 400),
        ({"base": "USD", "as_of": "2026-12-26", "rate": "92.00"}, 400),
        ({"base": "EUR", "as_of": "2024-01-15", "rate": "90.00"}, 400),
    ):
        r = client.put("/api/fx-rates", json=bad_payload, headers=HDRS)
        assert r.status_code == expected_status, (bad_payload, r.status_code, r.text)

    # Pre-1900 date on GET returns 400 (never 500 from year-1 lookback underflow), and export works.
    g_old = client.get("/api/fx-rates?base=USD&as_of=0001-01-03", headers=HDRS)
    assert g_old.status_code == 400
    assert export_ledger_archive(conn)

    # Removing manual override restores the SBI archive rate.
    d_resp = client.delete("/api/fx-rates/USD/2024-01-15", headers=HDRS)
    assert d_resp.status_code == 200 and d_resp.json()["deleted"] is True
    r15_after = load_fx_store(conn).lookup("USD", date(2024, 1, 15))
    assert r15_after is not None and r15_after.rate == Decimal("82.43")
    assert r15_after.source == SOURCE_SBI_BUNDLED
    conn.close()


def test_sync_gates_and_damaged_or_shorter_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sbi_fx_mod, "today_ist", lambda: date(2026, 12, 25))
    monkeypatch.setattr(fx_mod, "today_ist", lambda: date(2026, 12, 25))
    _cfg, conn, acc = _setup(tmp_path)

    requests_made: list[str] = []

    def _make_http(body: str, status: int = 200) -> httpx.Client:
        def handler(req: httpx.Request) -> httpx.Response:
            requests_made.append(str(req.url))
            return httpx.Response(status, text=body)

        return httpx.Client(transport=httpx.MockTransport(handler))

    # 1. No foreign trade -> NO HTTP request.
    with _make_http("DATE,PDF FILE,TT BUY\n2025-01-02 09:00,,85.00\n") as http:
        res = sync_sbi_fx_rates(conn, http=http, bundled_rates={})
    assert res["skipped"] is True and requests_made == []

    # EUR trade does NOT trigger USD download.
    _add_trade(conn, acc, currency="EUR", dedup_key="eur1")
    assert has_foreign_trades(conn) is False
    with _make_http("DATE,PDF FILE,TT BUY\n2025-01-02 09:00,,85.00\n") as http:
        res_eur = sync_sbi_fx_rates(conn, http=http, bundled_rates={})
    assert res_eur["skipped"] is True and requests_made == []

    # Add a USD trade that is already completely sold -> MUST still count as a foreign trade.
    _add_trade(conn, acc, currency="USD", event_type="BUY", trade_date="2025-01-02", dedup_key="u1")
    _add_trade(conn, acc, currency="USD", event_type="SELL", trade_date="2025-01-03", dedup_key="u2")
    assert has_foreign_trades(conn) is True

    # 2. Switch off -> NO HTTP request even with foreign trades.
    set_app_settings(conn, {"sched_sync_fx_rates_enabled": "false"})
    with _make_http("DATE,PDF FILE,TT BUY\n2025-01-02 09:00,,85.00\n") as http:
        res_off = sync_sbi_fx_rates(conn, http=http, bundled_rates={})
    assert res_off["skipped"] is True and requests_made == []

    # Turn switch back on + add a manual rate that sync must preserve.
    set_app_settings(conn, {"sched_sync_fx_rates_enabled": "true"})
    set_manual_fx_rate(conn, base="USD", as_of=date(2025, 1, 2), rate="86.00")

    good_csv = (
        "DATE,PDF FILE,TT BUY\r\n"
        "2025-01-02 09:00,https://github.com/sahilgupta/sbi-fx-ratekeeper/blob/main/1.pdf,85.10\r\n"
        "2025-01-03 09:00,https://github.com/sahilgupta/sbi-fx-ratekeeper/blob/main/2.pdf,85.20\r\n"
        "2025-01-06 09:00,https://github.com/sahilgupta/sbi-fx-ratekeeper/blob/main/3.pdf,85.30\r\n"
    )
    with _make_http(good_csv) as http:
        ok = sync_sbi_fx_rates(conn, http=http, bundled_rates={})
    assert ok["skipped"] is False
    assert ok["rates_saved"] == 3
    assert ok["data_date"] == "2025-01-06"
    assert len(requests_made) == 1

    # Manual rate survived sync and still wins on 2025-01-02; synced SBI wins on 2025-01-03.
    assert load_fx_store(conn).lookup("USD", date(2025, 1, 2)).rate == Decimal("86.00")
    r03 = load_fx_store(conn).lookup("USD", date(2025, 1, 3))
    assert r03 is not None and r03.rate == Decimal("85.20") and r03.source == SOURCE_SBI_TT_BUY

    # 3. Shorter file -> refused, saved 3 SBI rows kept untouched.
    shorter_csv = (
        "DATE,PDF FILE,TT BUY\r\n"
        "2025-01-02 09:00,,85.10\r\n"
        "2025-01-06 09:00,,85.30\r\n"
    )
    with _make_http(shorter_csv) as http, pytest.raises(RuntimeError, match="shorter"):
        sync_sbi_fx_rates(conn, http=http, bundled_rates={})
    assert (
        conn.execute("SELECT COUNT(*) FROM fx_rates WHERE source = ?", (SOURCE_SBI_TT_BUY,)).fetchone()[0]
        == 3
    )

    # 4. Same or larger row count, same/wider endpoints, but missing a middle saved date -> refused!
    dropped_mid_csv = (
        "DATE,PDF FILE,TT BUY\r\n"
        "2025-01-02 09:00,,85.10\r\n"
        "2025-01-06 09:00,,85.30\r\n"
        "2025-01-07 09:00,,85.40\r\n"
        "2025-01-08 09:00,,85.50\r\n"
    )
    with _make_http(dropped_mid_csv) as http, pytest.raises(RuntimeError, match="missing"):
        sync_sbi_fx_rates(conn, http=http, bundled_rates={})

    # 5. Same row count but dropped older min date -> refused as narrower date range.
    shifted_csv = (
        "DATE,PDF FILE,TT BUY\r\n"
        "2025-01-03 09:00,,85.20\r\n"
        "2025-01-06 09:00,,85.30\r\n"
        "2025-01-07 09:00,,85.40\r\n"
    )
    with _make_http(shifted_csv) as http, pytest.raises(RuntimeError, match="narrower"):
        sync_sbi_fx_rates(conn, http=http, bundled_rates={})

    # 6. Damaged CSVs (including csv.Error from NUL / unclosed quote) -> refused with "kept saved rates".
    for bad_csv in (
        "WRONG,COLS\n2025-01-02,85.0\n",
        "DATE,PDF FILE,TT BUY\n2025-01-02 09:00,only_two_cols\n",
        "DATE,PDF FILE,TT BUY\n2025-01-02 09:00,,-5.00\n",
        "DATE,PDF FILE,TT BUY\n2027-01-01 09:00,,99.00\n",
        "DATE,PDF FILE,TT BUY\n2025-01-02 09:00,\x00,85.00\n",
    ):
        with _make_http(bad_csv) as http, pytest.raises(RuntimeError, match="kept saved rates"):
            sync_sbi_fx_rates(conn, http=http, bundled_rates={})

    assert (
        conn.execute("SELECT COUNT(*) FROM fx_rates WHERE source = ?", (SOURCE_SBI_TT_BUY,)).fetchone()[0]
        == 3
    )
    conn.close()


def test_export_restore_backup_and_data_health_visibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fx_mod, "today_ist", lambda: date(2026, 12, 25))
    cfg, conn, acc = _setup(tmp_path / "src")

    # Rupee-only DB: Data Health hides sync-fx-rates, and export has an empty fx_rates.csv.
    from chavanni.core.ledger.engine import load_ledger

    health_inr = build_data_health(load_ledger(conn, as_of=date(2026, 12, 18)), conn, cfg)
    assert not any(f["job_name"] == "sync-fx-rates" for f in health_inr["feeds"])

    inr_zip = export_ledger_archive(conn)
    with zipfile.ZipFile(io.BytesIO(inr_zip)) as zf:
        assert "fx_rates.csv" in zf.namelist()
        assert zf.read("fx_rates.csv").decode("utf-8").strip().splitlines() == [
            "base,quote,as_of,source,rate,source_ref"
        ]

    # Add a USD trade + a manual override (without running sync) -> Data Health shows sync-fx-rates,
    # and export includes BOTH bundled SBI rates and the manual override!
    _add_trade(conn, acc, currency="USD", trade_date="2024-01-15", dedup_key="u1")
    set_manual_fx_rate(conn, base="USD", as_of=date(2020, 5, 31), rate="75.50")

    health_usd = build_data_health(load_ledger(conn, as_of=date(2026, 12, 25)), conn, cfg)
    assert any(f["job_name"] == "sync-fx-rates" for f in health_usd["feeds"])

    usd_zip = export_ledger_archive(conn)
    parsed_archive = parse_ledger_export(usd_zip)
    assert len(parsed_archive.tables["fx_rates"]) > 1600
    assert any(
        r["source"] == SOURCE_MANUAL and r["as_of"] == "2020-05-31" and r["rate"] == "75.50"
        for r in parsed_archive.tables["fx_rates"]
    )

    # Restore archive into a clean DB -> manual override and SBI rates both survive!
    dst_cfg, dst_conn = Config.load(
        data_dir=tmp_path / "dst" / "data", config_dir=tmp_path / "dst" / "cfg"
    ), None
    dst_cfg.ensure_dirs()
    migrate(dst_cfg.db_path)
    dst_conn = connect_rw(dst_cfg.db_path)
    # Feed-only sbi_tt_buy rows in destination must NOT block archive import into an empty DB.
    with write_tx(dst_conn):
        dst_conn.execute(
            "INSERT INTO fx_rates (base, quote, as_of, source, rate) VALUES ('USD', 'INR', '2024-01-15', 'sbi_tt_buy', '82.43')"
        )
    prev = preview_import(dst_conn, usd_zip, "ledger.zip")
    commit_import(dst_conn, dst_cfg, prev, usd_zip)
    restored_manual = load_fx_store(dst_conn).lookup("USD", date(2020, 5, 31))
    assert restored_manual is not None
    assert restored_manual.source == SOURCE_MANUAL
    assert restored_manual.rate == Decimal("75.5")
    restored_sbi = load_fx_store(dst_conn).lookup("USD", date(2024, 1, 15))
    assert restored_sbi is not None and restored_sbi.source == SOURCE_SBI_TT_BUY

    # Manual FX rate in an otherwise empty DB counts as user data and blocks archive overwrite.
    dst2_cfg = Config.load(data_dir=tmp_path / "dst2" / "data", config_dir=tmp_path / "dst2" / "cfg")
    dst2_cfg.ensure_dirs()
    migrate(dst2_cfg.db_path)
    dst2_conn = connect_rw(dst2_cfg.db_path)
    set_manual_fx_rate(dst2_conn, base="USD", as_of=date(2020, 5, 31), rate="75.00")
    prev2 = preview_import(dst2_conn, usd_zip, "ledger.zip")
    with pytest.raises(IngestionError, match="no user-entered"):
        commit_import(dst2_conn, dst2_cfg, prev2, usd_zip)
    assert delete_manual_fx_rate(dst2_conn, base="USD", as_of=date(2020, 5, 31)) is True
    dst2_conn.close()

    # SQLite backup preserves fx_rates including manual overrides.
    backup_path = tmp_path / "backup.db"
    write_checked_backup(conn, backup_path)
    b_conn = connect_rw(backup_path)
    b_manual = load_fx_store(b_conn).lookup("USD", date(2020, 5, 31))
    assert b_manual is not None and b_manual.source == SOURCE_MANUAL and b_manual.rate == Decimal("75.50")

    # Older sync run date never hides a newer bundled copy in latest_feed_data_date.
    from chavanni.core.jobs import latest_feed_data_date

    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO job_runs (job_name, status, started_at, finished_at, summary)
            VALUES ('sync-fx-rates', 'ok', '2026-06-01T10:00:00Z', '2026-06-01T10:00:05Z',
                    '{"data_date": "2026-06-01"}')
            """
        )
    assert latest_feed_data_date(conn, "sync-fx-rates") == max(load_bundled_sbi_usd_rates())

    # Schema version 9 archive without `fx_rates.csv` imports cleanly.
    v9_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(inr_zip), "r") as zin, zipfile.ZipFile(
        v9_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            if item.filename == "fx_rates.csv":
                continue
            raw = zin.read(item.filename)
            if item.filename == "manifest.csv":
                from chavanni.core.db.connect import SCHEMA_VERSION

                raw = raw.replace(f",{SCHEMA_VERSION},".encode(), b",9,")
            zout.writestr(item, raw)
    v9_parsed = parse_ledger_export(v9_buf.getvalue())
    assert v9_parsed.tables["fx_rates"] == []

    # Offline _sync_all on a rupee-only DB omits sync_fx_rates and still raises AllSyncsFailed.
    import chavanni.core.jobs as jobs_mod

    offline_cfg = Config.load(
        data_dir=tmp_path / "offline" / "data", config_dir=tmp_path / "offline" / "cfg"
    )
    offline_cfg.ensure_dirs()
    migrate(offline_cfg.db_path)
    offline_conn = connect_rw(offline_cfg.db_path)
    boom = lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("offline"))  # noqa: E731
    monkeypatch.setattr(jobs_mod, "sync_amfi_nav", boom)
    monkeypatch.setattr(jobs_mod, "sync_nse_bhavcopy", boom)
    monkeypatch.setattr(jobs_mod, "sync_nifty_benchmark", boom)
    monkeypatch.setattr(jobs_mod, "sync_mf_portfolios", boom)
    import chavanni.core.feeds.corporate_actions_sync as ca_mod

    monkeypatch.setattr(ca_mod, "sync_corporate_actions_data", boom)
    with pytest.raises(jobs_mod.AllSyncsFailed) as exc_info:
        jobs_mod._sync_all(offline_conn, offline_cfg)
    assert "sync_fx_rates" not in exc_info.value.partial_summary
    offline_conn.close()

    b_conn.close()
    conn.close()
    dst_conn.close()
