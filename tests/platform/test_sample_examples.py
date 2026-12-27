"""Sample data shows one example of each thing an empty app has nothing to show for."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from chavanni.core import clock, seed_demo
from chavanni.core.analytics.income import compute_income
from chavanni.core.analytics.lookthrough import compute_look_through
from chavanni.core.analytics.overview import compute_overview
from chavanni.core.analytics.returns import family_gift_match
from chavanni.core.clock import indian_fy
from chavanni.core.data_mode import ensure_sample_database
from chavanni.core.db.connect import connect_rw
from chavanni.core.extensions import plugins
from chavanni.core.extensions.wasm_runner import WasmSandboxError
from chavanni.core.ingest.pipeline import reread_import_preview, reverse_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.review_queue import (
    approve_review_item,
    list_review_items,
    preview_review_item,
    undo_review_item,
)
from chavanni.core.sample_examples import AARAV, ALPHA_ISIN, FOODS_ISIN, HOTELS_ISIN, MEERA
from chavanni.core.tax.foreign_assets import foreign_assets_worksheet, foreign_tax_worksheet
from chavanni.core.tax.gains import realized_gains, tax_harvesting
from chavanni.core.us_market_days import is_us_trading_day
from tests.support.app import fresh_config as _real


def _recent_years(day: date) -> tuple[str, ...]:
    start = day.year if day.month >= 4 else day.year - 1
    return tuple(f"{year}-{(year + 1) % 100:02d}" for year in range(start - 2, start + 1))


def _count(conn, table: str, where: str = "1") -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0])


def _set_today(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(day.year, day.month, day.day, 6, tzinfo=UTC))


# A weekday, New Year's Day, a Sunday at the start of a financial year, and a leap day.
@pytest.fixture(params=[date(2026, 12, 24), date(2027, 1, 1), date(2027, 4, 4), date(2028, 2, 29)])
def sample(request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog):
    _set_today(monkeypatch, request.param)
    cfg = ensure_sample_database(_real(tmp_path), fresh=True)
    failed = [r.getMessage() for r in caplog.records if r.name == seed_demo.__name__]
    assert failed == []
    conn = connect_rw(cfg.db_path)
    yield cfg, conn, request.param
    conn.close()


def test_the_examples_can_be_tried_and_undone(sample) -> None:
    cfg, conn, _day = sample
    waiting = [item for item in list_review_items(conn)["items"] if item["state"] == "pending"]
    assert [item["kind"] for item in waiting if item["needs_details"]] == ["change_set"]
    items = [item for item in waiting if not item["needs_details"]]
    assert sorted(item["kind"] for item in items) == ["change_set", "change_set", "statement"]
    events = _count(conn, "ledger_events")
    for item in items:
        preview = preview_review_item(conn, cfg, item["id"])
        if item["kind"] == "change_set":
            change = preview["change_set_preview"]
            assert change["can_apply"] and not change["warnings"], change
        else:
            statement = preview["statement_preview"]
            assert [row.status for row in statement.diff_events] == ["new", "new"]
            assert not statement.blocking_warnings
        approve_review_item(conn, cfg, item["id"], preview_revision=preview["preview_revision"])
    assert _count(conn, "ledger_events") > events
    for item in reversed(items):
        undo_review_item(conn, item["id"])
    assert _count(conn, "review_items", "state = 'undone'") == 3
    # The one in the history from the start can be undone too.
    approved = conn.execute("SELECT id FROM review_items WHERE state = 'applied'").fetchone()
    undo_review_item(conn, approved["id"])
    assert _count(conn, "review_items", "state = 'rejected'") == 1

    assert _count(conn, "plugin_cards") == 2
    assert _count(conn, "plugin_state", "enabled = 1 AND last_run_status != 'ok'") == 0
    assert _count(conn, "alerts", "state = 'active'") >= 1
    assert _count(conn, "alerts", "state = 'dismissed'") == 1
    assert _count(conn, "alert_deliveries") == 0


def test_every_sample_file_that_was_kept_can_be_read_again_and_reversed(sample) -> None:
    cfg, conn, _day = sample
    kept = conn.execute(
        "SELECT id, filename FROM import_files WHERE sha256 NOT LIKE 'demo_%' ORDER BY id DESC"
    ).fetchall()
    assert len(kept) == 6
    for row in kept:
        preview, _raw, _context = reread_import_preview(conn, cfg, row["id"])
        assert not any(event.status == "conflict" for event in preview.diff_events), row["filename"]
        assert reverse_import(conn, row["id"]).reversed_events > 0, row["filename"]


def test_nothing_in_the_sample_is_dated_ahead_or_left_without_a_value(sample) -> None:
    cfg, conn, day = sample
    assert _count(conn, "ledger_events", f"trade_date > '{day.isoformat()}'") == 0
    ledger = load_ledger(conn)
    holdings = compute_holdings(ledger)
    assert [h.name for h in holdings if h.units <= 0 or h.market_value is None] == []
    # Two that show how to enter a missing cost, and a deposit known only from its balance.
    no_cost = {"Wipro Ltd", "Larsen & Toubro Ltd", "Example Bank Fixed Deposit"}
    assert {h.name for h in holdings if not h.cost_known} == no_cost
    kinds = {ledger.instruments[h.instrument_id].kind for h in holdings}
    assert kinds == {"equity", "mutual_fund", "etf", "sgb", "epf", "ppf", "nps", "fixed_deposit", "custom"}
    overview = compute_overview(ledger, conn, cfg, pan=None, bucket="all", period="all", today=day)
    assert overview.twr_pct and overview.xirr_pct and overview.benchmark_twr_pct
    assert [r.status for r in compute_reconcile(ledger) if r.status != "match"] == ["mismatch"]


def test_the_sample_shows_what_its_regular_plan_costs_without_a_download(sample) -> None:
    _cfg, conn, _day = sample
    lt = compute_look_through(load_ledger(conn))
    regular = [p for p in lt.plan_audit if p.plan_type == "regular"]
    assert regular and all(p.estimated_annual_drag > 0 for p in regular)
    assert all(p.regular_ter and p.direct_ter for p in lt.plan_audit)
    assert lt.plan_audit_notes == []


def test_the_sample_shows_exit_load_terms_in_tax_harvesting_without_a_download(sample) -> None:
    _cfg, conn, day = sample
    ledger = load_ledger(conn)
    shown = [
        c.exit_load
        for pan in ledger.pans
        for report in [tax_harvesting(ledger, indian_fy(day), pan)]
        for c in (*report.gain_suggestions, *report.loss_suggestions)
        if c.exit_load is not None
    ]
    assert any(t.status == "published" and t.text.count("\n") > 2 for t in shown)


def test_the_sample_shows_each_kind_of_realized_gain(sample) -> None:
    _cfg, conn, day = sample
    ledger = load_ledger(conn)
    sections: set[str] = set()
    intraday = 0
    for fy in _recent_years(day):
        for pan in (AARAV, MEERA):
            report = realized_gains(ledger, fy, pan)
            sections |= {row.section for row in report.rows}
            intraday += len(report.speculative_rows)
    assert sections >= {"111A", "112A", "112", "50AA", "SLAB", "EXEMPT"}
    assert intraday == 1


def test_a_finished_calendar_year_of_us_shares_has_every_figure(sample) -> None:
    _cfg, conn, day = sample
    book, native = load_ledger(conn), load_ledger(conn, basis="native")
    fy = f"{day.year - 1}-{day.year % 100:02d}"  # the one that starts in the last finished year
    sheet = foreign_assets_worksheet(book, native, fy, MEERA, replay_lots(book))
    assert sheet is not None and sheet.year_over and sheet.missing == ()
    assert {row.acquired_as for row in sheet.rows} == {"Buy", "ESPP purchase", "RSU vest"}
    for row in sheet.rows:
        for figure in (row.first, row.highest, row.closing, row.dividends, row.proceeds):
            assert figure.state == "known", row
    assert sheet.dividends_total.amount > 0 and sheet.proceeds_total.amount > 0
    tax = foreign_tax_worksheet(compute_income(book, fy, pan=MEERA))
    assert [row.country for row in tax.rows] == ["US"] and tax.tax_total > 0


@pytest.mark.parametrize(
    ("opened", "reopened"),
    [
        (date(2026, 12, 1), [date(2027, 2, 15)]),
        # Aarav's first Microsoft purchase would fall on a Saturday.
        (date(2026, 12, 28), [date(2027, 1, 2)]),
        (date(2026, 12, 30), [date(2027, 1, day) for day in (1, 2, 3, 4)]),
        (date(2027, 1, 1), [date(2027, 1, 4), date(2027, 1, 7)]),
    ],
)
def test_reopening_the_sample_completes_the_us_year_that_ended_and_then_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: date, reopened: list[date]
) -> None:
    real = _real(tmp_path)
    _set_today(monkeypatch, opened)
    cfg = ensure_sample_database(real, fresh=True)
    seen: dict[str, list[object]] = {AARAV: [], MEERA: []}
    for day in [opened, *reopened]:
        _set_today(monkeypatch, day)
        ensure_sample_database(real)
        if day.year == 2026:
            continue
        conn = connect_rw(cfg.db_path)
        try:
            book, native = load_ledger(conn), load_ledger(conn, basis="native")
        finally:
            conn.close()
        for pan, figures in seen.items():
            sheet = foreign_assets_worksheet(book, native, "2026-27", pan, replay_lots(book))
            assert sheet.year_over and sheet.missing == (), (day, pan)
            assert sheet.closing_total.state == "known"
            figures.append(
                (sheet.rows, sheet.closing_total, sheet.dividends_total, sheet.proceeds_total)
            )
    for figures in seen.values():
        assert all(later == figures[0] for later in figures)


@pytest.mark.parametrize("opened", [date(2026, 5, 12), date(2026, 12, 29)])
def test_reopening_the_sample_daily_uses_its_own_rates_and_last_saved_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: date
) -> None:
    real = _real(tmp_path)
    _set_today(monkeypatch, opened)
    cfg = ensure_sample_database(real, fresh=True)
    for step in range(5):
        day = opened + timedelta(days=step)
        _set_today(monkeypatch, day)
        ensure_sample_database(real)
        conn = connect_rw(cfg.db_path)
        try:
            ledger = load_ledger(conn)
            rows = conn.execute(
                "SELECT price, prev_close FROM prices p JOIN instruments i ON i.id = p.instrument_id "
                "WHERE i.ticker = 'CSCO' AND source = 'yahoo_us' ORDER BY as_of DESC LIMIT 2"
            ).fetchall()
        finally:
            conn.close()
        cisco = next(h for h in compute_holdings(ledger) if h.ticker == "CSCO")
        # The sample's own rate of the day; the bundled real ones were above 90 by then.
        assert cisco.market_value == cisco.units * Decimal("72.50") * Decimal("86.20"), day
        assert rows[0]["prev_close"] == rows[1]["price"], day


@pytest.mark.parametrize("day", [date(2027, 1, 1), date(2028, 1, 2), date(2028, 1, 4), date(2028, 3, 12)])
def test_us_shares_trade_only_on_days_the_market_was_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day: date
) -> None:
    _set_today(monkeypatch, day)
    cfg = ensure_sample_database(_real(tmp_path), fresh=True)
    conn = connect_rw(cfg.db_path)
    try:
        traded = conn.execute(
            "SELECT e.trade_date FROM ledger_events e JOIN instruments i ON i.id = e.instrument_id "
            "WHERE i.currency = 'USD' AND e.event_type IN ('BUY', 'SELL', 'RSU_VEST')"
        ).fetchall()
    finally:
        conn.close()
    days = [date.fromisoformat(row["trade_date"]) for row in traded]
    assert days and all(is_us_trading_day(traded_on) and traded_on <= day for traded_on in days)


def test_moved_and_gifted_shares_keep_their_cost_and_are_not_cashflows(sample) -> None:
    _cfg, conn, _day = sample
    ledger = load_ledger(conn)
    isins = {inst.id: inst.isin for inst in ledger.instruments.values()}
    lots = [lot for lot in replay_lots(ledger).open_lots if lot.remaining_units > 0]

    def total(isin: str, pan: str) -> tuple[Decimal, Decimal]:
        mine = [
            lot for lot in lots
            if isins[lot.instrument_id] == isin and ledger.accounts[lot.account_id].owner_pan == pan
        ]
        return sum(lot.remaining_units for lot in mine), sum(lot.remaining_cost for lot in mine)

    # 100 at ₹2,400, split 5:1, half of them sold. Charges are kept beside the cost.
    assert total(ALPHA_ISIN, AARAV) == (Decimal(250), Decimal("120000"))
    assert len({lot.account_id for lot in lots if isins[lot.instrument_id] == ALPHA_ISIN}) == 2
    # 300 at ₹600: 80% of the cost stayed after the demerger. A third was given, with its charges.
    assert total(FOODS_ISIN, AARAV) == (Decimal(200), Decimal("96000"))
    assert total(FOODS_ISIN, MEERA) == (Decimal(100), Decimal("48024"))
    assert total(HOTELS_ISIN, AARAV) == (Decimal(150), Decimal("36000"))
    # Tax counts from the first purchase, not from the move or the gift.
    bought = {
        (isins[lot.instrument_id], ledger.accounts[lot.account_id].external_id): lot.acq_date
        for lot in lots
    }
    alpha_days = {day for (isin, _account), day in bought.items() if isin == ALPHA_ISIN}
    foods_days = {day for (isin, _account), day in bought.items() if isin == FOODS_ISIN}
    assert len(alpha_days) == len(foods_days) == 1
    moved = {
        isins[ev.instrument_id]: ev.trade_date
        for ev in ledger.events
        if ev.event_type == "TRANSFER_IN" and isins[ev.instrument_id] in (ALPHA_ISIN, FOODS_ISIN)
    }
    assert alpha_days.pop() < moved[ALPHA_ISIN] and foods_days.pop() < moved[FOODS_ISIN]
    gifts = family_gift_match(ledger, ledger.as_of)
    assert len(gifts.inside_units) >= 2 and not gifts.unclear_event_ids


def test_sample_prices_fall_on_the_day_of_a_recorded_bonus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 24, 6, tzinfo=UTC))
    conn = connect_rw(ensure_sample_database(_real(tmp_path), fresh=True).db_path)
    prices = conn.execute(
        "SELECT CAST(p.price AS REAL) FROM prices p JOIN instruments i ON i.id = p.instrument_id "
        "WHERE i.ticker = 'RELIANCE' AND p.as_of BETWEEN '2024-10-20' AND '2024-11-08' ORDER BY p.as_of"
    ).fetchall()
    conn.close()
    before, after = (row[0] for row in prices)  # 26 October and 5 November, around a 1:1 bonus
    assert before / after == pytest.approx(2, rel=0.05)


def test_a_real_ledger_never_gets_the_examples(tmp_path: Path) -> None:
    cfg = _real(tmp_path)
    ensure_sample_database(cfg, fresh=True)
    conn = connect_rw(cfg.db_path)
    try:
        assert _count(conn, "ledger_events") == 0
        seed_demo.seed_demo_data(conn)  # `chavanni seed-demo` writes here
        with pytest.raises(ValueError):
            seed_demo.add_sample_examples(conn, cfg)
        for table in ("review_items", "alerts", "plugin_cards"):
            assert _count(conn, table) == 0, table
        assert _count(conn, "plugin_state", "enabled = 1") == 0
    finally:
        conn.close()


@pytest.mark.parametrize("error", [WasmSandboxError("It took too long."), OSError("No more processes.")])
def test_sample_data_opens_without_a_plugin_that_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def broken(**_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(plugins, "run_wasm_plugin", broken)
    cfg = ensure_sample_database(_real(tmp_path), fresh=True)
    conn = connect_rw(cfg.db_path)
    try:
        assert _count(conn, "plugin_state", "enabled = 1") == 0
        assert _count(conn, "review_items", "state = 'pending'") == 4
        assert _count(conn, "alerts") >= 1
    finally:
        conn.close()
