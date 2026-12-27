"""The same fund gets the same class and kind from every import route and order (issue #21).

Covers Review B finding 3 and 4: broker file, CDSL, CAS and manual entry, before and after the AMFI
sync; a fund of funds under an AMFI FoF heading is a mutual fund for tax; a scheme with two AMFI
ISINs updates every matching instrument; and a damaged heading clears the category.
All PANs and names are made up; fund names and ISINs are real AMFI rows.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import CASFileType, FileType, TransactionType
from casparser.types import (
    CASData,
    Folio,
    InvestorInfo,
    Scheme,
    SchemeValuation,
    StatementPeriod,
    TransactionData,
)
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.amfi import parse_nav_all, sync_amfi_nav
from chavanni.core.ingest.parsers.zerodha import parse_zerodha_tradebook
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.engine import automatic_fund_class, load_ledger
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.support.statement_import_helpers import import_file, summary_cas_model

PAN = "AAAPZ9999Q"

# (official AMFI name, ISIN, expected class before, expected from 1 Apr 2025, expected source, kind)
FUNDS = [
    (
        "ICICI Prudential BSE Sensex ETF - Direct Plan - Growth",
        "INF346A01034",
        "equity_oriented",
        "equity_oriented",
        "amfi",
        "etf",
    ),
    (
        "Bharat Bond ETF - April 2030 - Direct Plan - Growth",
        "INF754K01KO2",
        "specified_mf",
        "specified_mf",
        "amfi",
        "etf",
    ),
    (
        "UTI Nifty 50 Index Fund - Direct Plan - Growth",
        "INF789F01XA0",
        "equity_oriented",
        "equity_oriented",
        "amfi",
        "mutual_fund",
    ),
    (
        "HDFC Gold ETF Fund of Fund - Direct Plan - Growth Option",
        "INF179K01VX0",
        "specified_mf",
        "other",
        "amfi",
        "mutual_fund",
    ),
]

AMFI_TEXT = (
    "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;"
    "Net Asset Value;Date\n\n"
    "Open Ended Schemes(Other Scheme - Other  ETFs)\n\nTest Mutual Fund\n"
    "900101;INF346A01034;-;ICICI Prudential BSE Sensex ETF - Direct Plan - Growth;Direct;Growth;10.0000;17-Dec-2026\n"
    "900102;INF754K01KO2;-;Bharat Bond ETF - April 2030 - Direct Plan - Growth;Direct;Growth;10.0000;17-Dec-2026\n"
    "Open Ended Schemes(Other Scheme - Index Funds)\n\nTest Mutual Fund\n"
    "900103;INF789F01XA0;-;UTI Nifty 50 Index Fund - Direct Plan - Growth;Direct;Growth;10.0000;17-Dec-2026\n"
    "Open Ended Schemes(Other Scheme - FoF Domestic)\n\nTest Mutual Fund\n"
    "900104;INF179K01VX0;-;HDFC Gold ETF Fund of Fund - Direct Plan - Growth Option;Direct;Growth;10.0000;17-Dec-2026\n"
)

SHORT_NAMES = {
    "INF346A01034": "ICICIB22",
    "INF754K01KO2": "EBBETF0430",
    "INF789F01XA0": "UTINIFTY50",
    "INF179K01VX0": "HDFCGOLDFOF",
}


def _fresh(tmp_path: Path) -> tuple[Config, sqlite3.Connection]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2024-01-01')",
            (PAN,),
        )
    return cfg, conn


def _import_broker(conn: sqlite3.Connection, cfg: Config) -> None:
    rows = ["symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id,segment"]
    for _official, isin, *_ in FUNDS:
        symbol = SHORT_NAMES[isin]
        segment = "MF" if isin in ("INF789F01XA0", "INF179K01VX0") else "EQ"
        rows.append(f"{symbol},{isin},02-01-2024,NSE,buy,10,100.00,T-{isin[-4:]},{segment}")
    data = ("\n".join(rows) + "\n").encode()
    prev = preview_import(conn, data, "tradebook.csv")
    commit_import(
        conn,
        cfg,
        prev,
        data,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )


def _import_cdsl(conn: sqlite3.Connection, cfg: Config) -> None:
    lines = ["01~1208160012345678~" + PAN + "~2024-10-31"]
    for official, isin, *_ in FUNDS:
        name = SHORT_NAMES[isin] if isin == "INF179K01VX0" else official
        if isin == "INF179K01VX0":
            name = "HDFC GOLD ETF FUND OF FUND"
        lines.append(f"05~{isin}~{name}~CR~2024-01-02~10~100.00")
    data = ("\n".join(lines) + "\n").encode()
    prev = preview_import(conn, data, "cdsl.dpc9")
    commit_import(conn, cfg, prev, data)


def _import_cas(conn: sqlite3.Connection, cfg: Config) -> None:
    schemes = []
    for i, (official, isin, *_) in enumerate(FUNDS):
        schemes.append(
            Scheme(
                scheme=official if isin != "INF179K01VX0" else "HDFC Gold ETF Fund of Fund",
                rta_code=f"T{i}",
                rta="CAMS",
                isin=isin,
                amfi=str(900101 + i),
                open=Decimal("0"),
                close=Decimal("10"),
                close_calculated=Decimal("10"),
                valuation=SchemeValuation(
                    date="31-Mar-2026", nav=Decimal("10"), cost=Decimal("100"), value=Decimal("100")
                ),
                transactions=[
                    TransactionData(
                        date=date(2024, 1, 2),
                        description="Purchase",
                        amount=Decimal("100"),
                        units=Decimal("10"),
                        nav=Decimal("10"),
                        type=TransactionType.PURCHASE,
                    )
                ],
            )
        )
    model = CASData(
        statement_period=StatementPeriod(**{"from": "01-Jan-2024", "to": "31-Mar-2026"}),
        investor_info=InvestorInfo(
            name="Test Person", email="test@example.com", address="Test", mobile="9999999999"
        ),
        cas_type=CASFileType.DETAILED,
        file_type=FileType.CAMS,
        folios=[
            Folio(
                folio="9000001 / 0",
                amc="Test Mutual Fund",
                name="Test Person",
                PAN=PAN,
                schemes=schemes,
            )
        ],
    )
    data = b"%PDF-1.4 test cas"
    with patch("chavanni.core.ingest.parsers.cas_pdf.casparser.read_cas_pdf", return_value=model):
        prev = preview_import(conn, data, "cas.pdf")
        commit_import(conn, cfg, prev, data)


def _import_manual(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 18, 6, 0, tzinfo=UTC))
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost", headers={"Origin": "https://localhost"})
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    for _official, isin, *_ in FUNDS:
        body = {
            "pan": PAN,
            "kind": "etf" if isin in ("INF346A01034", "INF754K01KO2", "INF179K01VX0") else "mutual_fund",
            "name": SHORT_NAMES[isin],
            "isin": isin,
            "event_type": "BUY",
            "trade_date": "2024-01-02",
            "quantity": "10",
            "price": "10",
            "amount": "100",
        }
        res = client.post("/api/manual-events", json=body)
        assert res.status_code == 200, res.text


@pytest.mark.parametrize("route", ["broker", "cdsl", "cas", "manual"])
@pytest.mark.parametrize("amfi_first", [True, False])
def test_same_fund_gets_same_class_and_kind_by_every_route_and_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, amfi_first: bool
) -> None:
    cfg, conn = _fresh(tmp_path / f"{route}-{amfi_first}")
    if amfi_first:
        sync_amfi_nav(conn, raw_text=AMFI_TEXT)
    if route == "broker":
        _import_broker(conn, cfg)
    elif route == "cdsl":
        _import_cdsl(conn, cfg)
    elif route == "cas":
        _import_cas(conn, cfg)
    else:
        conn.close()
        _import_manual(cfg, monkeypatch)
        conn = connect_rw(cfg.db_path)
    if not amfi_first:
        sync_amfi_nav(conn, raw_text=AMFI_TEXT)

    ids = [int(r[0]) for r in conn.execute("SELECT id FROM instruments")]
    ledger = load_ledger(conn, as_of=date(2026, 12, 18), instrument_ids=ids)
    for official, isin, before, after, source, kind in FUNDS:
        rows = conn.execute("SELECT id, name, metadata FROM instruments WHERE isin = ?", (isin,)).fetchall()
        assert len(rows) == 1, (route, amfi_first, isin, len(rows))
        inst = ledger.instruments[int(rows[0]["id"])]
        found = automatic_fund_class(ledger, inst.id)
        assert (found.before, found.from_fy2025) == (before, after), (route, amfi_first, isin)
        assert (found.before_source, found.from_fy2025_source) == (source, source), (
            route,
            amfi_first,
            isin,
            found,
        )
        assert inst.effective_kind == kind, (route, amfi_first, isin, inst.effective_kind)
        assert inst.metadata.get("amfi_name") == official, (route, amfi_first, isin, inst.metadata)
        if route in ("broker", "manual"):
            # A sync never overwrites the displayed name: if the import came first it stays what the
            # importer (or the user) gave it; if the feed came first it was already AMFI's name.
            expected_name = official if amfi_first else SHORT_NAMES[isin]
            assert inst.name == expected_name, (route, amfi_first, isin, inst.name)
    conn.close()


def test_fof_heading_keeps_the_fund_holding_period_even_if_cdsl_called_it_etf(tmp_path: Path) -> None:
    from chavanni.core.tax.rules import classify_disposal

    cfg, conn = _fresh(tmp_path)
    _import_cdsl(conn, cfg)
    # Before the AMFI sync the CDSL name ("ETF Fund of Fund") made it an etf; after the FoF heading
    # it is a mutual fund for tax, so a 17-month holding is short-term, not a 12-month listed unit.
    sync_amfi_nav(conn, raw_text=AMFI_TEXT)
    row = conn.execute(
        "SELECT id FROM instruments WHERE isin = 'INF179K01VX0'"
    ).fetchone()
    ids = [int(r[0]) for r in conn.execute("SELECT id FROM instruments")]
    ledger = load_ledger(conn, as_of=date(2026, 12, 18), instrument_ids=ids)
    inst = ledger.instruments[int(row["id"])]
    assert inst.effective_kind == "mutual_fund"
    d = classify_disposal(
        kind=inst.effective_kind,
        scheme_basis="other",
        acq_date=date(2024, 1, 2),
        sell_date=date(2025, 6, 1),
        sell_event_type="SELL",
        lot_event_type="BUY",
    )
    assert (d.term, d.section) == ("STCG", "SLAB")
    conn.close()


def test_amfi_plan_replaces_only_a_guessed_plan(tmp_path: Path) -> None:
    cfg, conn = _fresh(tmp_path)
    # (name in the statement, ISIN, AMFI code in the statement, plan after the sync)
    funds = [
        ("HDFC Flexi Cap Fund - Growth", "INF179K01608", "101762", "regular"),
        # AMFI's row says Regular, but the statement says Direct.
        ("Sample Liquid Fund - Growth Direct Plan", "INF666M01JA1", "990001", "direct"),
        # AMFI's row says both Regular and Direct, and the statement shortens Direct.
        ("HSBC Liquid Fund - Dir - Growth", "INF336L01CC8", "120038", "direct"),
        # "Direct" in a longer option is how the payout is made, not the plan.
        ("Kotak Flexi Cap Fund - Payout", "INF174K01351", "112089", "regular"),
        # AMFI's Plan column is blank.
        ("UTI Credit Risk Fund - Regular Plan", "INF789F1ARF0", "148242", "regular"),
        # The statement's AMFI code belongs to the Direct plan.
        ("UTI Banking & PSU Debt Fund - Regular Plan", "INF789FC1HE1", "134026", "regular"),
        # An ETF has no plans.
        ("SBI Silver ETF", "INF200KB1217", "152725", "direct"),
    ]
    schemes = [
        {"name": name, "isin": isin, "amfi": code, "close": 100} for name, isin, code, _plan in funds
    ]
    cas = summary_cas_model("2026-11-30", [{"folio": "9000001 / 0", "schemes": schemes}], pan=PAN)
    import_file(conn, cfg, {"name": "cas.pdf", "raw": b"%PDF-1.4 plans", "cas": cas, "pan": PAN})
    sync_amfi_nav(
        conn,
        raw_text=(
            "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)\n\nTest Mutual Fund\n"
            "101762;INF179K01608;-;HDFC Flexi Cap Fund;Regular Plan;Growth Option;2000.0000;17-Dec-2026\n"
            "990001;INF666M01JA1;-;Sample Liquid Fund;Regular Plan;Growth;100.0000;17-Dec-2026\n"
            "112089;INF174K01351;-;Kotak Flexi Cap Fund;Regular Plan;"
            "Payout of Income Distribution cum capital withdrawal option- Direct;50.0000;17-Dec-2026\n"
            "120038;INF336L01CC8;-;HSBC Liquid Fund;Regular Plan;Direct;2881.8187;17-Dec-2026\n"
            "148242;INF789F1ARF0;-;UTI - Credit Risk Fund (Segregated - 06032020);;;1.0000;17-Dec-2026\n"
            "134026;INF789FC1HC5;-;UTI Banking & PSU Debt Fund;Direct Plan;Monthly IDCW;13.9355;17-Dec-2026\n"
            "152725;INF200KB1217;-;SBI Silver ETF;Regular Plan;Growth;145.2371;17-Dec-2026\n"
        ),
    )
    plans = dict(conn.execute("SELECT isin, plan_type FROM instruments").fetchall())
    assert plans == {isin: plan for _name, isin, _code, plan in funds}
    conn.close()


def test_amfi_sync_keeps_the_plan_amfi_states_for_the_fund_itself(tmp_path: Path) -> None:
    _cfg, conn = _fresh(tmp_path)
    with write_tx(conn):
        conn.executemany(
            "INSERT INTO instruments (kind, isin, amfi_code, name, plan_type) "
            "VALUES ('mutual_fund', ?, ?, ?, 'direct')",
            [
                ("INF179K01608", "101762", "Held by ISIN"),
                # The saved AMFI code is another plan's.
                ("INF789FC1HE1", "134026", "Held by another ISIN's code"),
                (None, "148242", "Held by code alone"),
            ],
        )

    def _sync(plan: str) -> dict[str, str | None]:
        sync_amfi_nav(
            conn,
            raw_text=(
                "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)\n\nTest Mutual Fund\n"
                f"101762;INF179K01608;-;HDFC Flexi Cap Fund;{plan};Growth;20.0000;17-Dec-2026\n"
                f"134026;INF789FC1HC5;-;UTI Banking & PSU Debt Fund;{plan};Growth;13.0000;17-Dec-2026\n"
                f"148242;INF789F1ARF0;-;UTI Credit Risk Fund;{plan};Growth;1.0000;17-Dec-2026\n"
                f"122639;INF879O01027;-;Parag Parikh Flexi Cap Fund;{plan};Growth;85.0000;17-Dec-2026\n"
            ),
        )
        return dict(
            conn.execute(
                "SELECT name, json_extract(metadata, '$.amfi_plan.plan') FROM instruments "
                "WHERE name LIKE 'Held%'"
            ).fetchall()
        )

    assert _sync("Regular Plan") == {
        "Held by ISIN": "regular",
        "Held by another ISIN's code": None,
        "Held by code alone": "regular",
    }
    # A fund first added from AMFI's list has its plan at once.
    assert conn.execute(
        "SELECT json_extract(metadata, '$.amfi_plan.plan') FROM instruments WHERE isin = 'INF879O01027'"
    ).fetchone()[0] == "regular"
    # A row that no longer states a plan takes the saved one away.
    assert set(_sync("").values()) == {None}
    # The older layout has no Plan column, so its names prove nothing.
    _sync("Regular Plan")
    sync_amfi_nav(
        conn,
        raw_text=(
            "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)\n\nTest Mutual Fund\n"
            "101762;INF179K01608;-;HDFC Regular Savings Fund;20.0000;18-Dec-2026\n"
        ),
    )
    assert conn.execute(
        "SELECT json_extract(metadata, '$.amfi_plan') FROM instruments WHERE isin = 'INF179K01608'"
    ).fetchone()[0] is None
    conn.close()


def test_dual_isin_scheme_updates_every_matching_instrument(tmp_path: Path) -> None:
    cfg, conn = _fresh(tmp_path)
    isin_a, isin_b = "INF666M01IY7", "INF666M01IZ4"
    text = (
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;"
        "Net Asset Value;Date\n\n"
        "Open Ended Schemes(Fund of Funds Scheme (Domestic) - Fund of Funds Scheme (Domestic))\n\n"
        "Test Mutual Fund\n"
        f"153004;{isin_a};{isin_b};Groww Gold ETF FOF - Direct Plan - IDCW;Direct;IDCW;10.0000;17-Dec-2026\n"
    )
    # First sync creates one instrument for the primary ISIN.
    sync_amfi_nav(conn, raw_text=text)
    first_id = int(conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin_a,)).fetchone()[0])
    # A demat import of the second ISIN creates a second instrument (never merged).
    with write_tx(conn):
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', 'D1', ?, '2024-01-01')",
                (PAN,),
            ).lastrowid
        )
        second_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name, category, sub_category) VALUES ('mutual_fund', ?, 'Groww Gold ETF FOF', 'OLD', 'OLD')",
                (isin_b,),
            ).lastrowid
        )
        for inst_id in (first_id, second_id):
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity,"
                " price, amount, fees, source_kind, dedup_key, created_at)"
                " VALUES ('BUY', ?, ?, '2024-01-02', '10', '10', '100', '0', 'manual', ?, '2024-01-01')",
                (acc, inst_id, f"k{inst_id}"),
            )
    # Sync again: both instruments matching either ISIN get category, official name metadata, code,
    # and the price. They stay two instruments.
    sync_amfi_nav(conn, raw_text=text)
    rows = conn.execute(
        "SELECT id, amfi_code, category, sub_category, metadata FROM instruments WHERE id IN (?, ?) ORDER BY id",
        (first_id, second_id),
    ).fetchall()
    assert len(rows) == 2
    for r in rows:
        assert r["amfi_code"] == "153004"
        assert (r["category"], r["sub_category"]) == (
            "Fund of Funds Scheme (Domestic)",
            "Fund of Funds Scheme (Domestic)",
        )
        assert "Groww Gold ETF FOF" in r["metadata"]
        assert (
            conn.execute(
                "SELECT count(*) FROM prices WHERE instrument_id = ? AND source = 'amfi_nav'", (r["id"],)
            ).fetchone()[0]
            == 1
        )
    conn.close()


def test_damaged_or_empty_amfi_heading_clears_category(tmp_path: Path) -> None:
    cfg, conn = _fresh(tmp_path)
    # A saved category is cleared too: nothing in the latest file supports it.
    with write_tx(conn):
        good_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name, category, sub_category)"
                " VALUES ('mutual_fund', 'INF000D00001', 'Good Debt Fund', 'Debt Scheme', 'Liquid Fund')"
            ).lastrowid
        )
    text = (
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;"
        "Net Asset Value;Date\n\n"
        "Open Ended Schemes(Equity Scheme - Large Cap Fund)\n\nTest Mutual Fund\n"
        "900201;INF000D00002;-;New Equity Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        "Open Ended Schemes(Debt Scheme - Liquid Fund\n\nTest Mutual Fund\n"
        "900202;INF000D00003;-;After Missing Close;Direct;Growth;10.0000;17-Dec-2026\n"
        "Open Ended Scheme(Debt Scheme - Overnight Fund)\n\nTest Mutual Fund\n"
        "900203;INF000D00004;-;After Singular Scheme;Direct;Growth;10.0000;17-Dec-2026\n"
        "Open Ended Schemes()\n\nTest Mutual Fund\n"
        "900204;INF000D00001;-;Good Debt Fund;Direct;Growth;10.0000;17-Dec-2026\n"
    )
    parsed = {r.amfi_code: r for r in parse_nav_all(text)}
    for code in ("900202", "900203", "900204"):
        assert (parsed[code].category, parsed[code].sub_category) == (None, None), code
    sync_amfi_nav(conn, raw_text=text)
    # New funds under damaged headings are guesses, not the previous Equity heading.
    for isin in ("INF000D00003", "INF000D00004"):
        row = conn.execute("SELECT id, category FROM instruments WHERE isin = ?", (isin,)).fetchone()
        assert row["category"] is None
        ids = [int(r[0]) for r in conn.execute("SELECT id FROM instruments")]
        ledger = load_ledger(conn, as_of=date(2026, 12, 18), instrument_ids=ids)
        found = automatic_fund_class(ledger, int(row["id"]))
        assert (found.before_source, found.from_fy2025_source) == ("guess", "guess")
        assert "no amfi category" in found.note.lower()
    # The fund already saved as debt is a guess as well, until the next good file.
    saved = conn.execute("SELECT category, sub_category FROM instruments WHERE id = ?", (good_id,)).fetchone()
    assert (saved["category"], saved["sub_category"]) == (None, None)
    sync_amfi_nav(conn, raw_text=text.replace("Open Ended Schemes()", "Open Ended Schemes(Debt Scheme - Liquid Fund)"))
    saved = conn.execute("SELECT category, sub_category FROM instruments WHERE id = ?", (good_id,)).fetchone()
    assert (saved["category"], saved["sub_category"]) == ("Debt Scheme", "Liquid Fund")
    conn.close()


_LIQUID_HEADING = "Open Ended Schemes(Debt Scheme - Liquid Fund)"


@pytest.mark.parametrize(
    "damaged",
    [
        *(_LIQUID_HEADING[:n] for n in range(1, len(_LIQUID_HEADING))),  # cut short at every place
        *(_LIQUID_HEADING[n:] for n in range(1, len(_LIQUID_HEADING))),  # its start is lost
        "Open Ended Schemes(Debt Scheme; Liquid Fund)",
        "Debt Scheme - Liquid Fund",
        "Open Ended Schemes()",
        "Open Ended Schemes( - Liquid Fund)",
    ],
)
def test_no_damaged_heading_leaves_the_category_before_it_in_force(damaged: str) -> None:
    text = (
        "Open Ended Schemes(Equity Scheme - Large Cap Fund)\n\nTest Mutual Fund\n"
        "900201;INF000D00002;-;First Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        f"{damaged}\n\nIL&FS Mutual Fund (IDF)\n"
        "900202;INF000E00003;-;Second Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        "900204;INF000E00005;-;Third Fund;Direct;Growth;10.0000;17-Dec-2026\n"
    )
    first, second, third = parse_nav_all(text)
    assert (first.category, first.sub_category) == ("Equity Scheme", "Large Cap Fund")
    for row in (second, third):
        assert (row.category, row.sub_category) == (None, None)
        assert row.amc == "IL&FS Mutual Fund (IDF)"


@pytest.mark.parametrize(
    "line",
    [
        "900203;INF000D00004;-;Joined;Direct;Growth;10.0000;17-Dec-2026" + _LIQUID_HEADING,
        "900203;INF000D00004;-;Joined;Direct;Growth;10.0000;" + _LIQUID_HEADING,
        "900203;INF000D00004;-;Cut sho" + _LIQUID_HEADING[12:],  # a lost block, from row to heading
        "900203;INF000D00004;-;Cut short",
        "900203",
        "Open EndOther Mutual Fund",
        "OpTest Mutual Fund",
    ],
)
def test_a_row_that_is_not_whole_may_hold_a_heading(line: str) -> None:
    text = (
        "Open Ended Schemes(Equity Scheme - Large Cap Fund)\n\nTest Mutual Fund\n"
        "900201;INF000D00002;-;First Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        f"{line}\n\nTest Mutual Fund\n"
        "900202;INF000D00003;-;Second Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        "Open Ended Schemes(Debt Scheme - Gilt Fund)\n\nTest Mutual Fund\n"
        "900204;INF000D00005;-;Third Fund;Direct;Growth;10.0000;17-Dec-2026\n"
    )
    assert [(r.amfi_code, r.category) for r in parse_nav_all(text)] == [
        ("900201", "Equity Scheme"),
        ("900202", None),
        ("900204", "Debt Scheme"),
    ]


@pytest.mark.parametrize(
    "line", ["OpTest Mutual Fund", "Opst Mutual Fund", "\x00\x00\x00st Mutual Fund", "\ufffd\ufffdNew Mutual Fund"]
)
def test_a_lost_block_from_a_heading_into_a_house_name_clears_the_category(line: str) -> None:
    text = (
        "Open Ended Schemes(Equity Scheme - Large Cap Fund)\n\nTest Mutual Fund\n"
        "900201;INF000D00002;-;First Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        f"{line}\n"
        "900202;INF000D00003;-;Second Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        "Open Ended Schemes(Debt Scheme - Gilt Fund)\n\nTest Mutual Fund\n"
        "900204;INF000D00005;-;Third Fund;Direct;Growth;10.0000;17-Dec-2026\n"
    )
    assert [r.category for r in parse_nav_all(text)] == ["Equity Scheme", None, "Debt Scheme"]


def test_a_fund_house_listed_once_is_a_fund_house() -> None:
    """A new house can be under one heading only, next to houses that are under many."""
    text = (
        "Open Ended Schemes(Equity Scheme - Large Cap Fund)\n\nTest Mutual Fund\n"
        "900201;INF000D00002;-;First Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        "Newcomer Mutual Fund\n"
        "900202;INF0X1N00003;-;Second Fund;Direct;Growth;10.0000;17-Dec-2026\n"
        "Other Mutual Fund\n"
        "900203;INF0X2Z00004;-;Third Fund;Direct;Growth;10.0000;17-Dec-2026\n"
    )
    assert [(r.amc, r.category) for r in parse_nav_all(text)] == [
        ("Test Mutual Fund", "Equity Scheme"),
        ("Newcomer Mutual Fund", "Equity Scheme"),
        ("Other Mutual Fund", "Equity Scheme"),
    ]


@pytest.mark.parametrize("symbol", ["GOLD1", "SILVER1", "LIQUIDSHRI", "SOMETHING"])
def test_fund_units_in_the_share_segment_are_never_a_company_share(tmp_path: Path, symbol: str) -> None:
    """Before any AMFI list is fetched: an INF ISIN is a fund unit whatever its ticker."""
    parsed = parse_zerodha_tradebook(
        "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
        f"{symbol},INF000D00007,2023-05-02,NSE,EQ,buy,10,100.00,T1\n".encode()
    )
    assert parsed.instruments["INF000D00007"].kind == "etf"
    _cfg, conn = _fresh(tmp_path)
    with write_tx(conn):  # also when it was stored as a share
        iid = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, name) VALUES ('equity', 'INF000D00007', ?, ?)",
                (symbol, symbol),
            ).lastrowid
        )
    ledger = load_ledger(conn, as_of=date(2026, 12, 18), instrument_ids=[iid])
    assert ledger.instruments[iid].effective_kind == "etf"
    found = automatic_fund_class(ledger, iid)
    assert found.before_source == found.from_fy2025_source == "guess"
    assert "equity_oriented" not in (found.before, found.from_fy2025)
    conn.close()
