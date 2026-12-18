"""Tests for FIFO lot replay, corporate actions, 112A grandfathering, Section 50AA, SGB, EPF."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core import clock
from chavanni.core.clock import today_ist
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.tax.gains import export_schedule_112a_csv, realized_gains, tax_harvesting


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests use FY 2026-27 data, so "today" must be inside that FY whatever the real date."""
    fixed = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _setup_base(tmp_path: Path):
    db_path = tmp_path / "tax.db"
    migrate(db_path)
    conn = connect_rw(db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Primary', 1, '2026-01-01')"
        )
        acc_id = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) VALUES ('demat', 'Zerodha', 'Z1', 'ABCDE1234F', '2026-01-01')"
        ).lastrowid
    return conn, int(acc_id)


def test_gain_on_a_pre_2018_lot_split_after_jan_2018_gets_no_31_jan_2018_value(tmp_path: Path) -> None:
    conn, acc_id = _setup_base(tmp_path)
    with write_tx(conn):
        inst_id = conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, name) VALUES ('equity', 'INE009A01021', 'INFY', 'Infosys Ltd')"
        ).lastrowid
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source) VALUES (?, '1990-01-01', 'equity_oriented', 'user')",
            (inst_id,),
        )
        # 31 Jan 2018 FMV = 1200 before the 1:2 split of Sep 2018
        conn.execute(
            "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '1200.00', 'nse')",
            (inst_id,),
        )
        # 1:2 split on 2018-09-04 -> 100 shares become 200 shares
        conn.execute(
            """
            INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at)
            VALUES (?, 'SPLIT', '2018-09-04', '2', '1', 'test', '2026-01-01')
            """,
            (inst_id,),
        )
        # Buy 100 shares at 900 on 2017-05-01 (cost = 90,000; post-split unit cost = 450)
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('BUY', ?, ?, '2017-05-01', '100', '900', '90000', '0', 'manual', 'b1', '2026-01-01')
            """,
            (acc_id, inst_id),
        )
        # Sell 100 post-split shares at 1800 on 2026-07-01: sale 180,000, actual cost 45,000. The gain
        # counts from the split (4 Sep 2018, after 31 Jan 2018), so no 31-Jan-2018 value (#68).
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('SELL', ?, ?, '2026-07-01', '100', '1800', '180000', '0', 'manual', 's1', '2026-07-01')
            """,
            (acc_id, inst_id),
        )

    ledger = load_ledger(conn)
    rep = realized_gains(ledger, "2026-27", "ABCDE1234F")
    conn.close()

    assert len(rep.rows) == 1
    r = rep.rows[0]
    assert r.section == "112A"
    assert r.grandfathered is False
    assert r.actual_cost == Decimal("45000.00")
    assert r.fmv_2018_total is None
    assert r.cost_of_acquisition == Decimal("45000.00")
    assert r.gain == Decimal("135000.00")
    assert r.rule_note is not None and r.rule_note.startswith("Not verified")
    # ₹1.25L exemption covers ₹1.25L of the ₹1.35L LTCG
    assert rep.ltcg_112a_taxable == Decimal("10000.00")
    assert rep.ltcg_112a_headroom == Decimal("0.00")

    csv_out = export_schedule_112a_csv(rep)
    assert "INE009A01021" in csv_out
    assert "After 31st Jan 2018" in csv_out
    assert "Complete, not verified" in csv_out


def test_section_50aa_debt_mf_and_sgb_exemption(tmp_path: Path) -> None:
    conn, acc_id = _setup_base(tmp_path)
    with write_tx(conn):
        debt_id = conn.execute(
            "INSERT INTO instruments (kind, isin, name) VALUES ('mutual_fund', 'INF179KB1HK0', 'HDFC Liquid Fund')"
        ).lastrowid
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source) VALUES (?, '1990-01-01', 'specified_mf', 'user')",
            (debt_id,),
        )
        # Acquired after 1 Apr 2023 and held > 3 years -> still STCG under Section 50AA
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('BUY', ?, ?, '2023-05-01', '100', '4000', '400000', '0', 'cas', 'd1', '2026-01-01')
            """,
            (acc_id, debt_id),
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('SELL', ?, ?, '2026-08-01', '100', '4600', '460000', '0', 'cas', 'd2', '2026-08-01')
            """,
            (acc_id, debt_id),
        )

        # SGB primary vs secondary
        sgb_id = conn.execute(
            "INSERT INTO instruments (kind, isin, name) VALUES ('sgb', 'IN0020180010', 'SGB 2018-19')"
        ).lastrowid
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('SGB_ISSUE', ?, ?, '2018-09-01', '10', '3100', '31000', '0', 'manual', 'sg1', '2026-01-01')
            """,
            (acc_id, sgb_id),
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('BUY', ?, ?, '2022-05-01', '10', '5000', '50000', '0', 'manual', 'sg2', '2026-01-01')
            """,
            (acc_id, sgb_id),
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES ('REDEMPTION', ?, ?, '2026-09-01', '20', '7500', '150000', '0', 'manual', 'sg3', '2026-09-01')
            """,
            (acc_id, sgb_id),
        )

    ledger = load_ledger(conn)
    rep = realized_gains(ledger, "2026-27", "ABCDE1234F")
    conn.close()

    debt_rows = [r for r in rep.rows if r.instrument_id == debt_id]
    assert debt_rows[0].section == "50AA"
    assert debt_rows[0].term == "STCG"
    assert debt_rows[0].gain == Decimal("60000.00")

    sgb_rows = [r for r in rep.rows if r.instrument_id == sgb_id]
    assert len(sgb_rows) == 2
    assert sgb_rows[0].term == "EXEMPT"  # primary SGB_ISSUE lot
    assert sgb_rows[1].term == "LTCG"  # secondary BUY lot taxable under 112
    assert sgb_rows[1].section == "112"


def test_epf_above_250k_taxable_interest_and_harvesting(tmp_path: Path) -> None:
    conn, acc_id = _setup_base(tmp_path)
    with write_tx(conn):
        epf_id = conn.execute(
            "INSERT INTO instruments (kind, ticker, name) VALUES ('epf', 'EPF1', 'EPF')"
        ).lastrowid
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                source_kind, dedup_key, detail, created_at
            ) VALUES ('CONTRIBUTION', ?, ?, '2025-05-01', '1', '1', '500000', 'manual', 'e1', '{"employee_amount": "500000"}', '2026-01-01')
            """,
            (acc_id, epf_id),
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                source_kind, dedup_key, created_at
            ) VALUES ('INTEREST', ?, ?, '2026-03-31', '1', '1', '40000', 'manual', 'e2', '2026-04-01')
            """,
            (acc_id, epf_id),
        )
        # Add an open equity holding for tax harvesting
        eq_id = conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, name) VALUES ('equity', 'INE040A01034', 'HDFCBANK', 'HDFC Bank')"
        ).lastrowid
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source) VALUES (?, '1990-01-01', 'equity_oriented', 'user')",
            (eq_id,),
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                source_kind, dedup_key, created_at
            ) VALUES ('BUY', ?, ?, '2024-01-10', '100', '1400', '140000', 'manual', 'h1', '2026-01-01')
            """,
            (acc_id, eq_id),
        )
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'nse_bhavcopy', '1850')",
            (eq_id, today_ist().isoformat()),
        )

    ledger = load_ledger(conn)
    rep = replay_lots(ledger)
    epf_state = rep.cash_balances[(acc_id, int(epf_id))]
    assert epf_state.taxable_interest == Decimal("20000.00")
    assert epf_state.exempt_interest == Decimal("20000.00")

    harv = tax_harvesting(ledger, "2026-27", "ABCDE1234F", replay=rep)
    assert len(harv.gain_suggestions) == 1
    sug = harv.gain_suggestions[0]
    assert (sug.units, sug.short_term_gain, sug.long_term_gain, sug.total_gain) == (
        Decimal("100"),
        Decimal("0.00"),
        Decimal("45000.00"),
        Decimal("45000.00"),
    )
    assert sug.warnings[0].code == "exit_load_unknown"
    assert [w.code for w in sug.warnings] == ["exit_load_unknown"]
    conn.close()
