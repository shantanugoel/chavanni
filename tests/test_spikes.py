"""Architectural spike tests: 50k-event Decimal replay speed/conservation and WAL RO concurrency."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core.db.connect import connect_ro, connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import replay_lots
from chavanni.core.ledger.models import ZERO, Account, Instrument, Ledger, LedgerEvent, PanInfo
from speed import fastest


@pytest.mark.speed
def test_spike1_50k_event_decimal_replay_under_budget() -> None:
    """Pure-Python Decimal FIFO replay over 50,000 events completes quickly with zero fee/unit drift."""
    pans = {"ABCDE1234F": PanInfo("ABCDE1234F", "Primary", True)}
    accounts = {
        1: Account(1, "mf_folio", "PPFAS", "1001", "ABCDE1234F", "single", "2026-01-01", "active", None)
    }
    instruments = {
        i: Instrument(
            i, "mutual_fund", f"INF0000000{i:02d}", str(100000 + i), None, "AMFI",
            f"Fund {i}", "AMC", "Equity", "Flexi Cap", "direct", "growth", None, None, None, "INR"
        )
        for i in range(1, 21)
    }

    events: list[LedgerEvent] = []
    start_d = date(2016, 1, 1)
    expected_total_fees = ZERO
    # 50,000 events in two funds (20,000 buys + 5,000 partial sells each): many lots in one fund, so
    # work done over all its lots at every event is far above the limit.
    eid = 1
    for inst_id in (1, 2):
        for k in range(20000):
            td = start_d + timedelta(days=k % 3000)
            fee = Decimal("1.25")
            expected_total_fees += fee
            events.append(
                LedgerEvent(
                    id=eid,
                    event_type="BUY",
                    account_id=1,
                    instrument_id=inst_id,
                    trade_date=td,
                    settle_date=None,
                    quantity=Decimal("10.000"),
                    price=Decimal("50.00"),
                    amount=Decimal("500.00"),
                    fees=fee,
                    currency="INR",
                    related_event_id=None,
                    source_kind="cas_cams",
                    import_file_id=None,
                    dedup_key=f"k{eid}",
                    occurrence_index=0,
                    detail={},
                )
            )
            eid += 1
        for k in range(5000):
            td = start_d + timedelta(days=2000 + (k % 1000))
            events.append(
                LedgerEvent(
                    id=eid,
                    event_type="SELL",
                    account_id=1,
                    instrument_id=inst_id,
                    trade_date=td,
                    settle_date=None,
                    quantity=Decimal("7.500"),
                    price=Decimal("70.00"),
                    amount=Decimal("525.00"),
                    fees=Decimal("0"),
                    currency="INR",
                    related_event_id=None,
                    source_kind="cas_cams",
                    import_file_id=None,
                    dedup_key=f"k{eid}",
                    occurrence_index=0,
                    detail={},
                )
            )
            eid += 1

    events.sort(key=lambda e: (e.trade_date, e.id))
    ledger = Ledger(
        as_of=date(2026, 12, 16),
        pans=pans,
        accounts=accounts,
        instruments=instruments,
        events=events,
        corporate_actions={},
        prices_by_inst={},
        scheme_classes={},
        nav_2018={},
        snapshots=[],
        mf_holdings={},
        import_latest_dates={},
    )

    rep = replay_lots(ledger)
    elapsed = fastest(lambda: replay_lots(ledger), 4.0)
    assert elapsed < 4.0, f"50k-event replay took {elapsed:.3f}s"
    # Fee conservation: remaining_fees + closed allocated_acq_fees == expected_total_fees
    rem_fees = sum((lot.remaining_fees for lot in rep.open_lots), ZERO)
    closed_fees = sum((m.allocated_acq_fees for m in rep.closed_matches), ZERO)
    assert abs((rem_fees + closed_fees) - expected_total_fees) <= Decimal("0.0001")


def test_spike2_wal_readonly_cold_start_and_concurrent_writer(tmp_path: Path) -> None:
    """DB-enforced read-only WAL connections survive cold start (no -shm) and concurrent writes."""
    db_path = tmp_path / "chavanni.db"
    migrate(db_path)

    # Force checkpoint + close all writers so -wal/-shm are absent (cold start)
    rw = connect_rw(db_path)
    rw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    rw.close()

    ro = connect_ro(db_path)
    # Writes must be blocked by SQLite itself
    try:
        ro.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Test', 1, '2026-01-01')"
        )
        raise AssertionError("Read-only connection allowed write!")
    except sqlite3.OperationalError:
        pass

    # Start a concurrent writer after the reader is already open
    rw2 = connect_rw(db_path)
    with write_tx(rw2):
        rw2.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Primary', 1, '2026-01-01')"
        )

    rows = ro.execute("SELECT pan FROM pans").fetchall()
    assert [r["pan"] for r in rows] == ["ABCDE1234F"]
    ro.close()
    rw2.close()
