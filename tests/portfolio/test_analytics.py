"""Analytics tests: XIRR, <1y non-annualisation, multi-root, TWR, SEBI overlap, and risk notes."""

from __future__ import annotations

import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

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


def test_twr_wipeout_zero_recovery_topups_and_benchmark_window() -> None:
    """TWR handles total wipeouts, zero-price gaps, large top-ups, and short benchmark tails (#374)."""
    from chavanni.core.analytics.returns import twr_and_series
    from chavanni.core.ledger.models import (
        Account,
        Instrument,
        Ledger,
        LedgerEvent,
        PanInfo,
        PricePoint,
    )

    pan = "ABCDE1234F"

    def make_ledger(
        events: list[LedgerEvent],
        prices: dict[int, list[PricePoint]],
        as_of: date,
        extra_insts: dict[int, Instrument] | None = None,
    ) -> Ledger:
        accounts = {
            1: Account(1, "demat", "Broker", "A1", pan, "single", None, "active", None),
        }
        instruments = {
            1: Instrument(
                1, "equity", "INE000A01001", None, "EQ1", "NSE", "Equity 1", None,
                "Equity", None, None, None, None, None, None, "INR", {},
            ),
        }
        if extra_insts:
            instruments.update(extra_insts)
        return Ledger(
            as_of=as_of,
            pans={pan: PanInfo(pan, "Test", True, "p1")},
            accounts=accounts,
            instruments=instruments,
            events=events,
            corporate_actions={},
            prices_by_inst=prices,
            scheme_classes={},
            nav_2018={},
            snapshots=[],
            mf_holdings={},
            import_latest_dates={},
        )

    def ev(
        eid: int, etype: str, iid: int, day: date, qty: str, price: str, amount: str, fees: str = "0"
    ) -> LedgerEvent:
        return LedgerEvent(
            id=eid, event_type=etype, account_id=1, instrument_id=iid, trade_date=day,
            settle_date=None, quantity=Decimal(qty), price=Decimal(price), amount=Decimal(amount),
            fees=Decimal(fees), currency="INR", related_event_id=None, source_kind="manual",
            import_file_id=None, dedup_key=f"twr374-{eid}", occurrence_index=0, detail={},
        )

    def px(iid: int, day: date, price: str, src: str = "test") -> PricePoint:
        return PricePoint(
            instrument_id=iid, as_of=day, price=Decimal(price), prev_close=None,
            currency="INR", source=src,
        )

    # 1. Total wipeout: short period, multi-step (100 -> 50 -> 0), and >1y annualised.
    l_wipe = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 1, 11), "0")]},
        date(2024, 1, 11),
    )
    assert twr_and_series(l_wipe, date(2024, 1, 1), date(2024, 1, 11)).twr_pct == Decimal("-100.0")

    l_wipe_two_step = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 1, 31), "50"), px(1, date(2024, 2, 10), "0")]},
        date(2024, 2, 10),
    )
    assert twr_and_series(l_wipe_two_step, date(2024, 1, 1), date(2024, 2, 10)).twr_pct == Decimal("-100.0")

    l_wipe_long = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {1: [px(1, date(2024, 1, 1), "100"), px(1, date(2025, 2, 1), "0")]},
        date(2025, 2, 1),
    )
    res_long = twr_and_series(l_wipe_long, date(2024, 1, 1), date(2025, 2, 1))
    assert res_long.annualised is True
    assert res_long.twr_pct == Decimal("-100.0")
    assert len(res_long.points) >= 2

    # Wipeout followed by a fresh purchase stays -100.0% across the wipeout, +20.0% after it.
    eq2 = {
        2: Instrument(
            2, "equity", "INE000A01002", None, "EQ2", "NSE", "Equity 2", None,
            "Equity", None, None, None, None, None, None, "INR", {},
        )
    }
    l_wipe_reinvest = make_ledger(
        [
            ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000"),
            ev(2, "BUY", 2, date(2024, 1, 15), "50", "100", "5000"),
        ],
        {
            1: [
                px(1, date(2024, 1, 1), "100"),
                px(1, date(2024, 1, 11), "0"),
                px(1, date(2024, 1, 14), "0"),
                px(1, date(2024, 1, 15), "0"),
                px(1, date(2024, 1, 25), "0"),
            ],
            2: [px(2, date(2024, 1, 15), "100"), px(2, date(2024, 1, 25), "120")],
        },
        date(2024, 1, 25),
        extra_insts=eq2,
    )
    assert twr_and_series(l_wipe_reinvest, date(2024, 1, 1), date(2024, 1, 25)).twr_pct == Decimal("-100.0")
    assert twr_and_series(l_wipe_reinvest, date(2024, 1, 15), date(2024, 1, 25)).twr_pct == Decimal("20.0")

    # Zero-price gap (100 -> 0 -> 120 with no inflows) reports unknown TWR rather than -100.0%.
    l_zero_gap = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 1, 31), "0"), px(1, date(2024, 2, 10), "120")]},
        date(2024, 2, 10),
    )
    res_gap = twr_and_series(l_zero_gap, date(2024, 1, 1), date(2024, 2, 10))
    assert res_gap.twr_pct is None
    assert res_gap.points[-1].portfolio_value == Decimal("12000.00")

    # 2. Large top-ups into a small holding stay undistorted.
    for close_px, fees, expected in [
        ("100", "120", Decimal("-0.1")),
        ("99.5", "0", Decimal("-0.5")),
        ("98.5", "0", Decimal("-1.5")),
    ]:
        l_topup = make_ledger(
            [
                ev(1, "BUY", 1, date(2024, 1, 1), "10", "100", "1000"),
                ev(2, "BUY", 1, date(2024, 1, 2), "1000", "100", "100000", fees=fees),
            ],
            {1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 1, 2), close_px), px(1, date(2024, 1, 10), close_px)]},
            date(2024, 1, 10),
        )
        assert twr_and_series(l_topup, date(2024, 1, 1), date(2024, 1, 10)).twr_pct == expected

    # 3. Benchmark short-window guards (annualised and non-annualised).
    bench_inst = {
        99: Instrument(
            99, "benchmark", None, None, "NIFTY50", "NSE", "Nifty 50", None,
            None, None, None, None, None, None, None, "INR", {},
        )
    }
    # 365-day portfolio with only 10 days of benchmark data -> benchmark is None (not 3,142.1%).
    l_bench_tail = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {
            1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 12, 31), "110")],
            99: [px(99, date(2024, 12, 21), "100", src="nse"), px(99, date(2024, 12, 31), "110", src="nse")],
        },
        date(2024, 12, 31),
        extra_insts=bench_inst,
    )
    res_tail = twr_and_series(l_bench_tail, date(2024, 1, 1), date(2024, 12, 31))
    assert res_tail.twr_pct == Decimal("10.0")
    assert res_tail.annualised is True
    assert res_tail.benchmark_twr_pct is None

    # Under-a-year (180d) portfolio with only 10 days of benchmark data -> benchmark is None.
    l_bench_short_tail = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {
            1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 6, 29), "105")],
            99: [px(99, date(2024, 6, 19), "100", src="nse"), px(99, date(2024, 6, 29), "110", src="nse")],
        },
        date(2024, 6, 29),
        extra_insts=bench_inst,
    )
    res_short_tail = twr_and_series(l_bench_short_tail, date(2024, 1, 1), date(2024, 6, 29))
    assert res_short_tail.annualised is False
    assert res_short_tail.benchmark_twr_pct is None

    # Single benchmark observation -> None (not 0.0%).
    l_bench_single = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {
            1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 6, 29), "105")],
            99: [px(99, date(2024, 6, 29), "100", src="nse")],
        },
        date(2024, 6, 29),
        extra_insts=bench_inst,
    )
    assert twr_and_series(l_bench_single, date(2024, 1, 1), date(2024, 6, 29)).benchmark_twr_pct is None

    # Aligned 365-day portfolio with 1-day holiday slack at both ends (363d) still annualises cleanly.
    l_bench_holiday = make_ledger(
        [ev(1, "BUY", 1, date(2024, 1, 1), "100", "100", "10000")],
        {
            1: [px(1, date(2024, 1, 1), "100"), px(1, date(2024, 12, 31), "110")],
            99: [px(99, date(2024, 1, 2), "100", src="nse"), px(99, date(2024, 12, 30), "110", src="nse")],
        },
        date(2024, 12, 31),
        extra_insts=bench_inst,
    )
    res_holiday = twr_and_series(l_bench_holiday, date(2024, 1, 1), date(2024, 12, 31))
    assert res_holiday.benchmark_twr_pct == Decimal("10.1")


def test_xirr_analytical_boundaries_close_roots_and_multi_root_warning() -> None:
    """XIRR finds close/repeated/extreme roots accurately and warns only on actual multi-root streams (#374)."""
    # 364d vs 365d boundary (non-leap 2021-2023 dates).
    res_364 = xirr([(date(2021, 1, 1), Decimal("-100")), (date(2021, 12, 31), Decimal("110"))])
    assert (res_364.rate_pct, res_364.annualised, res_364.multi_root_warning) == (Decimal("10.0"), False, False)

    res_365 = xirr([(date(2021, 1, 1), Decimal("-100")), (date(2022, 1, 1), Decimal("110"))])
    assert (res_365.rate_pct, res_365.annualised, res_365.multi_root_warning) == (Decimal("10.0"), True, False)

    # Short period (<365d) with multiple sign changes returns simple return with multi_root_warning=False.
    res_short_multi = xirr([
        (date(2021, 1, 1), Decimal("-100")),
        (date(2021, 4, 1), Decimal("60")),
        (date(2021, 6, 1), Decimal("-50")),
        (date(2021, 12, 1), Decimal("120")),
    ])
    assert (res_short_multi.rate_pct, res_short_multi.annualised, res_short_multi.multi_root_warning) == (
        Decimal("20.0"), False, False
    )

    # -99.9% near-total loss (-1000 -> +1 over 365 days).
    res_near_loss = xirr([(date(2021, 1, 1), Decimal("-1000")), (date(2022, 1, 1), Decimal("1"))])
    assert (res_near_loss.rate_pct, res_near_loss.annualised, res_near_loss.multi_root_warning) == (
        Decimal("-99.9"), True, False
    )

    # Close root pairs inside former coarse grid cells (closest root to 12% chosen, warning=True).
    multi_cases = [
        # roots 18% and 25% -> closest to 12% is 18.0%
        ([(date(2021, 1, 1), Decimal("-100")), (date(2022, 1, 1), Decimal("243")), (date(2023, 1, 1), Decimal("-147.50"))], Decimal("18.0")),
        # roots 9% and 14% -> closest to 12% is 14.0%
        ([(date(2021, 1, 1), Decimal("-100")), (date(2022, 1, 1), Decimal("223")), (date(2023, 1, 1), Decimal("-124.26"))], Decimal("14.0")),
        # roots 11% and 12% -> closest to 12% is 12.0%
        ([(date(2021, 1, 1), Decimal("-100")), (date(2022, 1, 1), Decimal("223")), (date(2023, 1, 1), Decimal("-124.32"))], Decimal("12.0")),
        # roots 20% and 28% -> closest to 12% is 20.0%
        ([(date(2021, 1, 1), Decimal("-100")), (date(2022, 1, 1), Decimal("248")), (date(2023, 1, 1), Decimal("-153.60"))], Decimal("20.0")),
        # 3 very close roots: 10.0%, 10.1%, 10.2% -> closest to 12% is 10.2%
        (
            [
                (date(2021, 1, 1), Decimal("-1")),
                (date(2022, 1, 1), Decimal("3.303")),
                (date(2023, 1, 1), Decimal("-3.636602")),
                (date(2024, 1, 1), Decimal("1.3346322")),
            ],
            Decimal("10.2"),
        ),
    ]
    for cfs, expected_pct in multi_cases:
        res = xirr(cfs)
        assert res.rate_pct == expected_pct, (cfs, res)
        assert res.annualised is True
        assert res.multi_root_warning is True

    # Exact repeated/tangent root (10%, 10%): single distinct root -> 10.0%, warning=False.
    res_rep = xirr([(date(2021, 1, 1), Decimal("-100")), (date(2022, 1, 1), Decimal("220")), (date(2023, 1, 1), Decimal("-121"))])
    assert (res_rep.rate_pct, res_rep.annualised, res_rep.multi_root_warning) == (Decimal("10.0"), True, False)

    # Adversarial near-tangent with NO real root: must not invent a root (including near grid point u=0).
    for no_root_cfs in (
        [
            (date(2021, 1, 1), Decimal("-100")),
            (date(2022, 1, 1), Decimal("220")),
            (date(2023, 1, 1), Decimal("-121.000000001")),
        ],
        [
            (date(2021, 1, 1), Decimal("-100")),
            (date(2022, 1, 1), Decimal("200.00001")),
            (date(2023, 1, 1), Decimal("-100.000010000001")),
        ],
    ):
        res_near_miss = xirr(no_root_cfs)
        assert (res_near_miss.rate_pct, res_near_miss.annualised, res_near_miss.multi_root_warning) == (
            None, True, False
        ), no_root_cfs

    # Ultra-close distinct roots (10.0% and 10.0005%): must NOT merge and must warn.
    res_ultra_close = xirr([
        (date(2021, 1, 1), Decimal("-1000000")),
        (date(2022, 1, 1), Decimal("2200005")),
        (date(2023, 1, 1), Decimal("-1210005.50")),
    ])
    assert (res_ultra_close.rate_pct, res_ultra_close.annualised, res_ultra_close.multi_root_warning) == (
        Decimal("10.0"), True, True
    )

    # High-order (5th-order) repeated root at 10.0%: must resolve cleanly without float64 sign-flip noise.
    res_fifth = xirr([
        (date(2021, 1, 1) + timedelta(days=365 * i), Decimal(str(v)))
        for i, v in enumerate([100000, -550000, 1210000, -1331000, 732050, -161051])
    ])
    assert (res_fifth.rate_pct, res_fifth.annualised, res_fifth.multi_root_warning) == (
        Decimal("10.0"), True, False
    )

    # Multiple sign changes but strictly unique real root (buy -> partial sell -> buy -> final value).
    res_unique = xirr([
        (date(2021, 1, 1), Decimal("-1000")),
        (date(2021, 7, 1), Decimal("200")),
        (date(2022, 1, 1), Decimal("-500")),
        (date(2023, 1, 1), Decimal("1650")),
    ])
    assert res_unique.rate_pct is not None
    assert res_unique.annualised is True
    assert res_unique.multi_root_warning is False

    # Exact zero-rate root alongside a negative root (-5% and 0%): closest to 12% is 0.0%, warning=True.
    res_zero_root = xirr([
        (date(2021, 1, 1), Decimal("-100")),
        (date(2022, 1, 1), Decimal("195")),
        (date(2023, 1, 1), Decimal("-95")),
    ])
    assert (res_zero_root.rate_pct, res_zero_root.annualised, res_zero_root.multi_root_warning) == (
        Decimal("0.0"), True, True
    )

    # Money owed at every step is not enough for one root: -87.5%, -75% and -50% all solve this.
    res_all_owed = xirr([
        (date(2021, 1, 1) + timedelta(days=365 * i), Decimal(v)) for i, v in enumerate([-64, 56, -14, 1])
    ])
    assert (res_all_owed.rate_pct, res_all_owed.annualised, res_all_owed.multi_root_warning) == (
        Decimal("-50.0"), True, True
    )

    # Money added and taken back that nets to nothing is exactly 0.0%, never -0.0%.
    res_round_trip = xirr([
        (date(2021, 1, 1), Decimal("-100")),
        (date(2021, 7, 1), Decimal("50")),
        (date(2022, 1, 1), Decimal("-50")),
        (date(2023, 1, 1), Decimal("100")),
    ])
    assert (str(res_round_trip.rate_pct), res_round_trip.multi_root_warning) == ("0.0", False)

    # Inclusive search boundaries: exact +10,000% and -99.9999%.
    res_upper = xirr([(date(2021, 1, 1), Decimal("-100")), (date(2022, 1, 1), Decimal("10100"))])
    assert (res_upper.rate_pct, res_upper.annualised, res_upper.multi_root_warning) == (
        Decimal("10000.0"), True, False
    )
    res_lower = xirr([(date(2021, 1, 1), Decimal("-1000000")), (date(2022, 1, 1), Decimal("1"))])
    assert (res_lower.rate_pct, res_lower.annualised, res_lower.multi_root_warning) == (
        Decimal("-100.0"), True, False
    )
    res_just_inside_lower = xirr([
        (date(2021, 1, 1), Decimal("-1")),
        (date(2022, 1, 1), Decimal("102.0000010000000000000001")),
        (date(2023, 1, 1), Decimal("-0.0001020000000000000102")),
    ])
    assert (
        res_just_inside_lower.rate_pct,
        res_just_inside_lower.annualised,
        res_just_inside_lower.multi_root_warning,
    ) == (Decimal("-100.0"), True, False)

    # Extreme Decimal scale (normalised before float) and >10,000% cap.
    res_huge_scale = xirr([(date(2021, 1, 1), Decimal("-1e400")), (date(2022, 1, 1), Decimal("1.15e400"))])
    assert (res_huge_scale.rate_pct, res_huge_scale.annualised, res_huge_scale.multi_root_warning) == (
        Decimal("15.0"), True, False
    )
    res_above_cap = xirr([
        (date(2021, 1, 1), Decimal("-100")),
        (date(2021, 1, 2), Decimal("110")),
        (date(2022, 1, 1), Decimal("1")),
    ])
    assert (res_above_cap.rate_pct, res_above_cap.annualised, res_above_cap.multi_root_warning) == (None, True, False)


@pytest.mark.speed
def test_xirr_of_a_sip_with_a_part_redemption_is_fast() -> None:
    """Sixty monthly ₹5,000 purchases with ₹20,000 taken out half way, ending in gain or loss."""
    start = date(2016, 1, 5)
    bought = [(start + timedelta(days=30 * m), Decimal("-5000")) for m in range(60)]
    bought.append((start + timedelta(days=30 * 30 + 7), Decimal("20000")))
    end = start + timedelta(days=30 * 60 + 10)

    started = time.process_time()
    for _ in range(50):
        gain = xirr([*bought, (end, Decimal("420000"))])
        loss = xirr([*bought, (end, Decimal("250000"))])
    elapsed = time.process_time() - started

    assert (gain.rate_pct, gain.multi_root_warning) == (Decimal("16.2"), False)
    assert (loss.rate_pct, loss.multi_root_warning) == (Decimal("-4.5"), False)
    # A page works this out for every holding.
    assert elapsed < 0.5, elapsed
