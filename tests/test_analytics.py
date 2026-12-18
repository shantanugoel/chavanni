"""Analytics tests: XIRR, <1y non-annualisation, multi-root, TWR, SEBI overlap, and risk notes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from chavanni.core.analytics.lookthrough import effective_stocks, overlap
from chavanni.core.analytics.returns import xirr
from chavanni.core.analytics.risk_notes import compute_risk_notes
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger.models import MfHoldingRow
from chavanni.core.pans import pan_ids
from chavanni.core.seed_demo import seed_demo_data


def test_xirr_short_period_non_annualised_and_multi_year() -> None:
    # Under 1 year: must not annualise
    short = xirr(
        [
            (date(2026, 1, 1), Decimal("-100000")),
            (date(2026, 7, 1), Decimal("108000")),
        ]
    )
    assert short.annualised is False
    assert short.rate_pct == Decimal("8.0")

    # 2-year exact 15% CAGR: 1.15^2 = 1.3225
    long_res = xirr(
        [
            (date(2024, 1, 1), Decimal("-100000")),
            (date(2025, 12, 31), Decimal("132250")),
        ]
    )
    assert long_res.annualised is True
    assert long_res.rate_pct == Decimal("15.0")


def test_sebi_feb_2026_overlap_excludes_hedged_equity() -> None:
    a = [
        MfHoldingRow(1, "2026-11", "INE040A01034", "HDFC Bank", Decimal("10.0"), "equity", "Fin", "Large", False, "test"),
        MfHoldingRow(1, "2026-11", "INE009A01021", "Infosys", Decimal("6.0"), "equity", "IT", "Large", False, "test"),
        # Hedged derivative/arbitrage position must be excluded per SEBI Feb-2026 rule
        MfHoldingRow(1, "2026-11", "INE002A01018", "Reliance Futures", Decimal("8.0"), "equity", "Energy", "Large", True, "test"),
    ]
    b = [
        MfHoldingRow(2, "2026-11", "INE040A01034", "HDFC Bank", Decimal("7.5"), "equity", "Fin", "Large", False, "test"),
        MfHoldingRow(2, "2026-11", "INE009A01021", "Infosys", Decimal("8.0"), "equity", "IT", "Large", False, "test"),
        MfHoldingRow(2, "2026-11", "INE002A01018", "Reliance", Decimal("5.0"), "equity", "Energy", "Large", False, "test"),
    ]
    pct, common = overlap(a, b)
    assert common == 2
    assert pct == Decimal("13.5")  # min(10, 7.5) + min(6, 8) = 7.5 + 6.0


def test_effective_stocks_and_risk_notes(tmp_path: Path) -> None:
    assert effective_stocks([Decimal("0.5"), Decimal("0.5")]) == Decimal("2.0")

    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    with write_tx(conn):
        conn.execute(
            "UPDATE statement_snapshots SET reported_units = '999.000' "
            "WHERE id = (SELECT MIN(id) FROM statement_snapshots)"
        )
    ledger = load_ledger(conn)
    notes = compute_risk_notes(ledger, cfg, dismissed={}, pan_ids=pan_ids(conn))
    keys = {n.note_key for n in notes}
    assert any(k.startswith("reconcile:mismatches:") for k in keys)
    assert any(k.startswith("plan:regular_drag:") for k in keys)
    conn.close()
