"""Holding period decided from "listed", "unit" and "equity-oriented" (issue #60).

See docs/tax-rules.md#holding-periods. All names are made up.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path

import pytest

from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.tax import rules
from chavanni.core.tax.gains import realized_gains, tax_harvesting
from chavanni.core.tax.rules import classify_disposal, open_lot_term

PAN = "AAAPZ6060Q"
_dedup = count(1)


def _classify(
    kind: str,
    basis: str,
    acq: date,
    sell: date,
    *,
    event: str = "SELL",
    lot: str = "BUY",
) -> rules.TaxRuleDecision:
    return classify_disposal(
        kind=kind,
        scheme_basis=basis,
        acq_date=acq,
        sell_date=sell,
        sell_event_type=event,
        lot_event_type=lot,
    )


# --- The three examples in the issue -----------------------------------------------------------


def test_sgb_sold_on_the_exchange_before_23_jul_2024_is_long_term_after_12_months() -> None:
    d = _classify("sgb", "other", date(2019, 1, 10), date(2021, 6, 1))
    # A series after the 2015 Scheme gets no indexation (Unverified), so a listed bond pays 10%
    # of the unindexed gain; an unknown series uses the same reading (#23).
    assert (d.term, d.section, d.rate_pct) == ("LTCG", "112", Decimal("10"))


def test_taxable_sgb_redemption_of_a_bond_bought_on_the_exchange_is_long_term_after_12_months() -> None:
    d = _classify("sgb", "other", date(2025, 1, 1), date(2026, 8, 1), event="REDEMPTION")
    assert (d.term, d.section, d.rate_pct) == ("LTCG", "112", Decimal("12.5"))


def test_listed_debt_etf_bought_before_april_2023_is_long_term_after_12_months_from_23_jul_2024() -> None:
    d = _classify("etf", "specified_mf", date(2023, 3, 1), date(2024, 8, 1))
    assert (d.term, d.section, d.rate_pct) == ("LTCG", "112", Decimal("12.5"))


# --- Day before, on and after the anniversary ---------------------------------------------------

# (id, kind, basis, acquired, anniversary, sell_event_type)
# A lot becomes long-term the day AFTER the anniversary ("more than" N months).
BOUNDARY = [
    ("equity-share-12m", "equity", "equity_oriented", date(2023, 3, 1), date(2024, 3, 1), "SELL"),
    ("equity-etf-12m-before-cutoff", "etf", "equity_oriented", date(2019, 3, 10), date(2020, 3, 10), "SELL"),
    ("equity-etf-12m-after-cutoff", "etf", "equity_oriented", date(2024, 9, 10), date(2025, 9, 10), "SELL"),
    ("equity-fund-12m", "mutual_fund", "equity_oriented", date(2023, 9, 15), date(2024, 9, 15), "SELL"),
    ("gold-etf-36m-before-cutoff", "etf", "other", date(2020, 3, 1), date(2023, 3, 1), "SELL"),
    ("gold-etf-12m-after-cutoff", "etf", "other", date(2024, 9, 10), date(2025, 9, 10), "SELL"),
    ("debt-etf-36m-before-cutoff", "etf", "specified_mf", date(2020, 3, 1), date(2023, 3, 1), "SELL"),
    ("unlisted-gold-fof-36m-before-cutoff", "mutual_fund", "other", date(2020, 3, 1), date(2023, 3, 1), "SELL"),
    ("unlisted-gold-fof-24m-after-cutoff", "mutual_fund", "other", date(2024, 9, 10), date(2026, 9, 10), "SELL"),
    ("unlisted-debt-fund-36m-before-cutoff", "mutual_fund", "specified_mf", date(2020, 3, 1), date(2023, 3, 1), "SELL"),
    ("unlisted-debt-fund-24m-after-cutoff", "mutual_fund", "specified_mf", date(2022, 9, 15), date(2024, 9, 15), "SELL"),
    ("sgb-sold-12m-before-cutoff", "sgb", "other", date(2019, 1, 10), date(2020, 1, 10), "SELL"),
    ("sgb-sold-12m-after-cutoff", "sgb", "other", date(2024, 9, 10), date(2025, 9, 10), "SELL"),
    ("sgb-bought-on-exchange-redeemed-12m", "sgb", "other", date(2025, 1, 1), date(2026, 1, 1), "REDEMPTION"),
]


@pytest.mark.parametrize(
    ("kind", "basis", "acq", "anniversary", "event"),
    [pytest.param(*c[1:], id=c[0]) for c in BOUNDARY],
)
def test_term_changes_the_day_after_the_anniversary(
    kind: str, basis: str, acq: date, anniversary: date, event: str
) -> None:
    terms = [
        _classify(kind, basis, acq, anniversary + timedelta(days=offset), event=event).term
        for offset in (-1, 0, 1)
    ]
    assert terms == ["STCG", "STCG", "LTCG"]


@pytest.mark.parametrize(
    ("kind", "basis", "acq", "anniversary", "event"),
    [pytest.param(*c[1:], id=c[0]) for c in BOUNDARY if c[5] == "SELL"],
)
def test_open_lot_shows_the_term_a_sale_would_get(
    kind: str, basis: str, acq: date, anniversary: date, event: str
) -> None:
    for offset in (-1, 0, 1):
        on = anniversary + timedelta(days=offset)
        shown = open_lot_term(
            kind=kind, scheme_basis=basis, acq_date=acq, on_date=on
        )
        assert shown == _classify(kind, basis, acq, on)


# --- The 23 July 2024 change ---------------------------------------------------------------------


def test_listed_units_that_are_not_equity_oriented_change_period_on_23_jul_2024() -> None:
    # Gold ETF bought 10 Jul 2023: 12 months have passed by 22 Jul 2024 but the old 36 months apply.
    acq = date(2023, 7, 10)
    assert _classify("etf", "other", acq, date(2024, 7, 22)).term == "STCG"
    assert _classify("etf", "other", acq, date(2024, 7, 23)).term == "LTCG"
    # Debt ETF bought before 1 Apr 2023 (the issue's third example).
    acq = date(2023, 3, 1)
    assert _classify("etf", "specified_mf", acq, date(2024, 7, 22)).term == "STCG"
    assert _classify("etf", "specified_mf", acq, date(2024, 7, 23)).term == "LTCG"


def test_listed_securities_other_than_units_keep_12_months_on_both_sides_of_the_change() -> None:
    acq = date(2023, 7, 10)  # 12 months end 10 Jul 2024
    for sell in (date(2024, 7, 22), date(2024, 7, 23)):
        assert _classify("sgb", "other", acq, sell).term == "LTCG"
        assert _classify("sgb", "other", acq, sell).ltcg_threshold_days == 366


def test_unlisted_units_wait_36_then_24_months() -> None:
    acq = date(2022, 7, 10)  # 24 months end 10 Jul 2024, 36 months end 10 Jul 2025
    assert _classify("mutual_fund", "other", acq, date(2024, 7, 22)).term == "STCG"
    assert _classify("mutual_fund", "other", acq, date(2024, 7, 23)).term == "LTCG"


def test_specified_fund_bought_on_or_after_1_apr_2023_is_always_short_term_at_slab_rate() -> None:
    for kind in ("etf", "mutual_fund"):
        d = _classify(kind, "specified_mf", date(2023, 4, 1), date(2027, 1, 1))
        assert (d.term, d.section, d.rate_pct) == ("STCG", "50AA", None)


# --- SGB redemption that is taxable, for a bond that was not bought on the exchange -------------

NOT_BOUGHT_ON_EXCHANGE = ("OPENING_LOT", "TRANSFER_IN")


@pytest.mark.parametrize("lot", NOT_BOUGHT_ON_EXCHANGE)
def test_taxable_redemption_of_a_bond_not_bought_on_the_exchange_is_short_term_at_slab_rate(lot: str) -> None:
    d = _classify("sgb", "other", date(2016, 1, 1), date(2026, 8, 1), event="REDEMPTION", lot=lot)
    assert (d.term, d.section, d.rate_pct) == ("STCG", "50AA", None)
    assert d.not_verified_note is not None and "not verified" in d.not_verified_note.lower()


@pytest.mark.parametrize("lot", NOT_BOUGHT_ON_EXCHANGE)
def test_taxable_redemption_of_such_a_bond_before_23_jul_2024_waits_36_months(lot: str) -> None:
    acq, anniversary = date(2020, 3, 1), date(2023, 3, 1)
    terms = [
        _classify("sgb", "other", acq, anniversary + timedelta(days=o), event="REDEMPTION", lot=lot)
        for o in (-1, 0, 1)
    ]
    assert [t.term for t in terms] == ["STCG", "STCG", "LTCG"]
    assert all(t.not_verified_note for t in terms)


@pytest.mark.parametrize("lot", NOT_BOUGHT_ON_EXCHANGE)
def test_such_a_bond_sold_on_the_exchange_is_listed(lot: str) -> None:
    d = _classify("sgb", "other", date(2019, 1, 10), date(2021, 6, 1), lot=lot)
    assert (d.term, d.not_verified_note) == ("LTCG", rules.SGB_LISTED_NOTE)


def test_a_bond_held_in_demat_is_labelled_not_verified_too() -> None:
    for sell, event in ((date(2021, 6, 1), "SELL"), (date(2026, 8, 1), "REDEMPTION")):
        d = _classify("sgb", "other", date(2019, 1, 10), sell, event=event)
        assert (d.term, d.not_verified_note) == ("LTCG", rules.SGB_LISTED_NOTE)


@pytest.mark.parametrize("basis", ["specified_mf", "other"])
def test_a_fund_stored_as_equity_waits_36_months_before_23_jul_2024(basis: str) -> None:
    """Its name doesn't say it is an ETF, so its effective kind is still `equity`."""
    acq = date(2022, 6, 1)
    assert _classify("equity", basis, acq, date(2024, 7, 22)).section == "SLAB"
    assert _classify("equity", basis, acq, date(2024, 7, 23)).section == "112"


def test_redemption_without_maturity_details_is_incomplete_not_exempt() -> None:
    # From 1 April 2026 the exemption needs original issue to maturity; without the bond's
    # maturity date the result is incomplete (#23).
    d = _classify("sgb", "other", date(2016, 1, 1), date(2026, 8, 1), event="REDEMPTION", lot="SGB_ISSUE")
    assert (d.term, d.section) == ("INCOMPLETE", "INCOMPLETE")
    assert d.incomplete_reason == "sgb_maturity_unknown"


# --- Through the Tax page's calculation and harvesting -------------------------------------------


def _db(tmp_path: Path) -> tuple[sqlite3.Connection, int]:
    db_path = tmp_path / "terms.db"
    migrate(db_path)
    conn = connect_rw(db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2018-01-01')",
            (PAN,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
            " VALUES ('demat', 'TestBroker', 'TB1', ?, '2018-01-01')",
            (PAN,),
        ).lastrowid
    return conn, int(acc)


def _event(conn: sqlite3.Connection, acc: int, inst: int, etype: str, d: date, amount: str) -> None:
    conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
            source_kind, dedup_key, created_at
        ) VALUES (?, ?, ?, ?, '10', ?, ?, '0', 'manual', ?, '2018-01-01')
        """,
        (etype, acc, inst, d.isoformat(), str(Decimal(amount) / 10), amount, f"k{next(_dedup)}"),
    )


def test_an_etf_stored_as_equity_gets_the_listed_unit_period(tmp_path: Path) -> None:
    """A gold ETF imported as kind `equity` is an ETF by name: 36 months before 23 Jul 2024, 12 after."""
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, name, metadata) "
                "VALUES ('equity', 'Test Gold ETF', '{\"indian_listed\": true}')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source)"
            " VALUES (?, '1990-01-01', 'other', 'user')",
            (inst,),
        )
        _event(conn, acc, inst, "BUY", date(2022, 3, 1), "100000")
        _event(conn, acc, inst, "SELL", date(2023, 6, 1), "110000")  # 15 months: not enough before the change
        _event(conn, acc, inst, "BUY", date(2024, 9, 10), "100000")
        _event(conn, acc, inst, "SELL", date(2025, 9, 11), "110000")  # 12 months and a day
    ledger = load_ledger(conn, as_of=date(2026, 3, 31))
    before = realized_gains(ledger, "2023-24", PAN)
    assert [(r.term, r.section) for r in before.rows] == [("STCG", "SLAB")]
    after = realized_gains(ledger, "2025-26", PAN)
    assert [(r.term, r.section) for r in after.rows] == [("LTCG", "112")]


def test_sgb_sold_on_the_exchange_before_23_jul_2024_through_the_tax_calculation(tmp_path: Path) -> None:
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        inst = int(conn.execute("INSERT INTO instruments (kind, name) VALUES ('sgb', 'Test SGB')").lastrowid)
        _event(conn, acc, inst, "BUY", date(2019, 1, 10), "100000")
        _event(conn, acc, inst, "SELL", date(2021, 6, 1), "150000")
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 3, 31)), "2021-22", PAN)
    assert [(r.term, r.section, r.gain) for r in rep.rows] == [("LTCG", "112", Decimal("50000.00"))]
    # The harvest report builds on the same call; it must still work for a PAN with such sales.
    assert tax_harvesting(load_ledger(conn, as_of=date(2026, 3, 31)), "2021-22", PAN).totals_complete


def test_sgb_bought_on_the_exchange_and_redeemed_through_the_tax_calculation(tmp_path: Path) -> None:
    """The issue's second example, through replay: a BUY and a later RBI redemption."""
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        inst = int(conn.execute("INSERT INTO instruments (kind, name) VALUES ('sgb', 'Test SGB')").lastrowid)
        _event(conn, acc, inst, "BUY", date(2025, 1, 1), "100000")
        _event(conn, acc, inst, "REDEMPTION", date(2026, 8, 1), "130000")
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 12, 1)), "2026-27", PAN)
    assert [(r.term, r.section, r.tax_rate_pct, r.rule_note) for r in rep.rows] == [
        ("LTCG", "112", Decimal("12.5"), rules.SGB_LISTED_NOTE)
    ]
    assert rep.estimated_ltcg_112_tax == Decimal("3750.00")


def test_redeemed_opening_balance_is_labelled_through_the_tax_calculation(tmp_path: Path) -> None:
    """Nothing says how an opening balance was bought, so the estimate must not assume long-term."""
    conn, acc = _db(tmp_path)
    with write_tx(conn):
        inst = int(conn.execute("INSERT INTO instruments (kind, name) VALUES ('sgb', 'Test SGB')").lastrowid)
        _event(conn, acc, inst, "OPENING_LOT", date(2018, 1, 1), "100000")
        _event(conn, acc, inst, "REDEMPTION", date(2026, 8, 1), "130000")
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 12, 1)), "2026-27", PAN)
    assert [(r.term, r.section, r.tax_rate_pct) for r in rep.rows] == [("STCG", "50AA", None)]
    assert rep.rows[0].rule_note is not None
    assert rep.stcg_slab_gain == Decimal("30000.00")


# --- Hardcoded leap-day and month-end boundary vectors (#377) ------------------------------------


@pytest.mark.parametrize(
    ("kind", "basis", "acq", "sell", "expected_term"),
    [
        # 2023-02-28 + 12m = 2024-02-28 (Feb 29 in leap year is day AFTER anniversary -> LTCG).
        ("equity", "equity_oriented", date(2023, 2, 28), date(2024, 2, 28), "STCG"),
        ("equity", "equity_oriented", date(2023, 2, 28), date(2024, 2, 29), "LTCG"),
        # 2024-02-29 + 12m = 2025-02-28 (clamped); 2025-02-28 is STCG, 2025-03-01 is LTCG.
        ("equity", "equity_oriented", date(2024, 2, 29), date(2025, 2, 28), "STCG"),
        ("equity", "equity_oriented", date(2024, 2, 29), date(2025, 3, 1), "LTCG"),
        # 2024-02-29 + 24m (unlisted MF from 23 Jul 2024) = 2026-02-28; 2026-03-01 is LTCG.
        ("mutual_fund", "other", date(2024, 2, 29), date(2026, 2, 28), "STCG"),
        ("mutual_fund", "other", date(2024, 2, 29), date(2026, 3, 1), "LTCG"),
        # Month-end clamping: Jan 31 + 12m = Jan 31 (STCG) -> Feb 1 (LTCG); Mar 31 + 24m = Mar 31 -> Apr 1.
        ("equity", "equity_oriented", date(2024, 1, 31), date(2025, 1, 31), "STCG"),
        ("equity", "equity_oriented", date(2024, 1, 31), date(2025, 2, 1), "LTCG"),
        ("mutual_fund", "other", date(2023, 3, 31), date(2025, 3, 31), "STCG"),
        ("mutual_fund", "other", date(2023, 3, 31), date(2025, 4, 1), "LTCG"),
    ],
)
def test_hardcoded_leap_day_and_month_end_holding_period_boundaries(
    kind: str, basis: str, acq: date, sell: date, expected_term: str
) -> None:
    """Explicit hardcoded dates catch any leap-day clamping regression in clock.add_months (#377)."""
    assert _classify(kind, basis, acq, sell).term == expected_term


def test_hardcoded_bonus_stripping_leap_day_and_month_end_boundaries(tmp_path: Path) -> None:
    """Record date 2024-05-31: -3m clamps to 2024-02-29 (leap day), +9m clamps to 2025-02-28 (#377)."""
    from chavanni.core.clock import add_months

    assert add_months(date(2024, 5, 31), -3) == date(2024, 2, 29)
    assert add_months(date(2024, 5, 31), 9) == date(2025, 2, 28)

    def run_case(root: Path, buy_day: date, sell_day: date) -> Decimal:
        conn, acc = _db(root)
        try:
            with write_tx(conn):
                inst = int(
                    conn.execute(
                        "INSERT INTO instruments (kind, isin, name) VALUES ('equity', 'INE000A01098', 'Leap Strip Co')"
                    ).lastrowid
                )
                conn.execute(
                    "INSERT INTO corporate_actions (instrument_id, action_kind, ex_date, record_date, allotment_date, ratio_num, ratio_den, created_at) "
                    "VALUES (?, 'BONUS', '2024-05-30', '2024-05-31', '2024-06-05', '1', '1', '2026-01-01')",
                    (inst,),
                )
                _event(conn, acc, inst, "BUY", buy_day, "100000")
                _event(conn, acc, inst, "SELL", sell_day, "80000")
            rep = realized_gains(load_ledger(conn, as_of=date(2026, 3, 31)), "2024-25", PAN)
            return rep.rows[0].bonus_stripping_loss_ignored
        finally:
            conn.close()

    # Inside both clamped boundaries (2024-02-29 .. 2025-02-28): loss ignored.
    assert run_case(tmp_path / "in", date(2024, 2, 29), date(2025, 2, 28)) == Decimal("20000.00")
    # One day before -3m boundary (2024-02-28): outside buy window -> loss allowed.
    assert run_case(tmp_path / "early_buy", date(2024, 2, 28), date(2025, 2, 28)) == Decimal("0.00")
    # One day after +9m boundary (2025-03-01): outside sale window -> loss allowed.
    assert run_case(tmp_path / "late_sell", date(2024, 2, 29), date(2025, 3, 1)) == Decimal("0.00")
