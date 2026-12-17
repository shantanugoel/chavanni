"""Business dates follow IST, whatever the server's TZ (issue #8).

Timestamps are stored in UTC. Between 00:00 and 05:30 IST the UTC date (and the date on a UTC server)
is still yesterday, so every "today" and every "date of this timestamp" must go through
`chavanni.core.clock`. These tests pin the clock with monkeypatch.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.jobs import backup_database
from chavanni.core.ledger.engine import indian_fy, load_ledger
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name


def _pin_clock(monkeypatch: pytest.MonkeyPatch, iso_utc: str) -> None:
    fixed = datetime.fromisoformat(iso_utc)
    assert fixed.tzinfo is not None
    monkeypatch.setattr(clock, "now_utc", lambda: fixed.astimezone(UTC))


# 00:00-05:30 IST on 1 April 2026 is 18:30-24:00 UTC on 31 March 2026.
EARLY_IST_INSTANTS = [
    "2026-03-31T18:30:00+00:00",  # 00:00 IST
    "2026-03-31T20:00:00+00:00",  # 01:30 IST
    "2026-03-31T23:59:59+00:00",  # 05:29:59 IST
]


@pytest.mark.parametrize("instant", EARLY_IST_INSTANTS)
def test_today_ist_in_early_ist_hours_is_new_fy(monkeypatch: pytest.MonkeyPatch, instant: str) -> None:
    _pin_clock(monkeypatch, instant)
    assert clock.today_ist() == date(2026, 4, 1)
    assert indian_fy(clock.today_ist()) == "2026-27"
    assert clock.to_ist_date(instant) == date(2026, 4, 1)


def test_last_utc_second_before_ist_midnight_is_old_fy(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_clock(monkeypatch, "2026-03-31T18:29:59+00:00")  # 23:59:59 IST, 31 March
    assert clock.today_ist() == date(2026, 3, 31)
    assert indian_fy(clock.today_ist()) == "2025-26"
    assert clock.to_ist_date("2026-03-31T18:29:59+00:00") == date(2026, 3, 31)


def test_to_ist_date_accepts_z_naive_and_datetime() -> None:
    assert clock.to_ist_date("2026-03-31T20:00:00Z") == date(2026, 4, 1)
    assert clock.to_ist_date("2026-03-31T20:00:00.123456+00:00") == date(2026, 4, 1)
    assert clock.to_ist_date("2026-03-31T20:00:00") == date(2026, 4, 1)  # naive = UTC
    assert clock.to_ist_date(datetime(2026, 3, 31, 20, 0, tzinfo=UTC)) == date(2026, 4, 1)


def _setup(tmp_path: Path) -> tuple[Config, TestClient]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return cfg, client


def test_fy_boundary_business_dates_use_ist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 01:30 IST on 1 April 2026 (still 31 March in UTC).
    _pin_clock(monkeypatch, "2026-03-31T20:00:00+00:00")
    cfg, client = _setup(tmp_path)

    conn = connect_rw(cfg.db_path)
    z_csv = (
        b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
        b"INFY,INE009A01021,2026-03-10,NSE,buy,5,1800.00,T1\n"
    )
    prev = preview_import(conn, z_csv, "tradebook.csv")
    res = commit_import(
        conn,
        cfg,
        prev,
        z_csv,
        pan_confirmations={u.account_key: "ABCDE1234F" for u in prev.unconfirmed_accounts},
    )
    with write_tx(conn):
        # Imported at 01:15 IST on 1 April: same business day as "now".
        conn.execute(
            "UPDATE import_files SET imported_at = ? WHERE id = ?",
            ("2026-03-31T19:45:00+00:00", res.import_file_id),
        )
        # NAV feed finished at 00:45 IST on 1 April with 1 April NAVs; bhavcopy at 23:30 IST on
        # 31 March with 31 March prices. Chips age by the data date, measured from IST "today".
        conn.execute(
            "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) VALUES (?, 'ok', ?, ?, ?)",
            ("sync-nav", "2026-03-31T19:14:00+00:00", "2026-03-31T19:15:00+00:00", '{"data_date": "2026-04-01"}'),
        )
        conn.execute(
            "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) VALUES (?, 'ok', ?, ?, ?)",
            ("sync-bhavcopy", "2026-03-31T17:59:00+00:00", "2026-03-31T18:00:00+00:00", '{"data_date": "2026-03-31"}'),
        )

    ledger = load_ledger(conn)
    assert ledger.as_of == date(2026, 4, 1)
    assert ledger.import_latest_dates["zerodha_tradebook"] == date(2026, 4, 1)

    backup = backup_database(conn, cfg)
    assert backup["backup_path"].endswith("chavanni-2026-04-01.db")
    assert (cfg.backups_dir / "monthly" / "chavanni-2026-04.db").exists()
    conn.close()

    with client:
        meta = client.get("/api/meta").json()
        assert meta["as_of"] == "2026-04-01"
        assert meta["current_fy"] == "2026-27"

        ov = client.get("/api/overview").json()
        assert ov["as_of"] == "2026-04-01"
        chips = {c["source_kind"]: c for c in ov["freshness_chips"]}
        assert chips["zerodha_tradebook"]["last_date"] == "2026-04-01"
        assert chips["zerodha_tradebook"]["age_days"] == 0
        assert chips["sync-nav"]["last_date"] == "2026-04-01"
        assert chips["sync-nav"]["age_days"] == 0
        assert chips["sync-bhavcopy"]["last_date"] == "2026-03-31"
        assert chips["sync-bhavcopy"]["age_days"] == 1
        assert clock.to_ist_date(chips["sync-nav"]["last_checked_at"]) == date(2026, 4, 1)
        assert clock.to_ist_date(chips["sync-bhavcopy"]["last_checked_at"]) == date(2026, 3, 31)

        r = client.post(
            "/api/notes/stale:demo/dismiss",
            json={"action": "snooze", "snooze_days": 1},
            headers={"Origin": "https://localhost"},
        )
        assert r.status_code == 200, r.text

    conn = connect_rw(cfg.db_path)
    row = conn.execute("SELECT until_date FROM dismissed_notes WHERE note_key = 'stale:demo'").fetchone()
    conn.close()
    assert row["until_date"] == "2026-04-02"
