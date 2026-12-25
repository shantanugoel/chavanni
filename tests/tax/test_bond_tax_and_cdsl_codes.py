"""Issues #185 (bond tax class by ISIN) and #186 (CDSL short narration codes)."""

from __future__ import annotations

import asyncio
import csv
import io
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from casparser.enums import FileType
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.returns import returns_left_out
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    load_ledger,
    replay_lots,
)
from chavanni.core.ledger.settlement import classify_narration, is_market_sale
from chavanni.core.tax.gains import realized_gains, tax_harvesting
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.ingest.test_column_mapping import commit_mapped, plan_file, unique_mapping
from tests.support.statement_import_helpers import (
    CHAV_HEADER,
    HDFC,
    PAN,
    REL,
    demat_cas_model,
    import_file,
    setup,
)

D = Decimal
HDRS = {"Origin": "https://localhost"}
TODAY = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)
BOND_ISIN = "INE999A07012"
BOND_NAME = "850TESTNCD28"
ZERODHA_BOND = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,"
    "order_id,order_execution_time\n"
    f"{BOND_NAME},{BOND_ISIN},2023-05-10,NSE,EQ,N1,buy,false,100,1000.00,9001,800001,"
    "2023-05-10T10:00:00\n"
    f"{BOND_NAME},{BOND_ISIN},2024-12-10,NSE,EQ,N1,sell,false,100,1100.00,9002,800002,"
    "2024-12-10T10:00:00\n"
).encode()
ZERODHA_HEADER = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,"
    "order_id,order_execution_time\n"
)


@pytest.fixture(autouse=True)
def _pin_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: TODAY)


def _api(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    from chavanni.core.db.migrate import migrate

    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return cfg, client


def _client_for(cfg: Config) -> tuple[TestClient, str]:
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    meta = client.get("/api/meta").json()
    pan_id = next(p["pan_id"] for p in meta["pans"] if p["pan"] == PAN)
    return client, pan_id


def _manual(client: TestClient, **payload: object) -> dict:
    body = {"pan": PAN, "kind": "equity", **payload}
    r = client.post("/api/manual-events", json=body, headers=HDRS)
    assert r.status_code == 200, r.text
    return r.json()


def _mcp_payload(cfg: Config, tool: str, args: dict):
    res = asyncio.run(create_mcp_server(cfg).call_tool(tool, args))
    sc = getattr(res, "structured_content", None)
    assert isinstance(sc, dict), res
    return sc.get("result", sc)


def _pack_files(raw: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return {name: zf.read(name).decode() for name in zf.namelist()}


def _zerodha(*rows: tuple[str, str, str, str, str, str, str]) -> bytes:
    lines = [ZERODHA_HEADER]
    for sym, isin, day, side, qty, price, tid in rows:
        lines.append(
            f"{sym},{isin},{day},NSE,EQ,EQ,{side},false,{qty},{price},{tid},9{tid},{day}T10:00:00\n"
        )
    return "".join(lines).encode()


def _cdsl(
    txns: list[tuple[str, str, str, str, str]],
    *,
    bo: str = "1208160012345678",
    pan: str = PAN,
    desc_name: str = "SECURITY",
    counterparty: str = "1208160000000000",
) -> bytes:
    out = [
        f'"BO ID","{bo}"\n"PAN","{pan}"\n"Period","01-05-2025 to 31-12-2026"\n\n',
        '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
        '"Current Balance","Counter Party BO ID","Description"\n',
    ]
    for i, (day, isin, drcr, qty, narration) in enumerate(txns):
        out.append(
            f'"{day}","S{i}","{isin}","{desc_name} {isin}","{drcr}","{qty}","0",'
            f'"{counterparty}","{narration}"\n'
        )
    return "".join(out).encode()


def _gain_summary(g) -> tuple:
    return (
        tuple(
            (
                r.sell_date.isoformat(),
                str(r.units),
                str(r.actual_cost),
                str(r.sale_consideration),
                str(r.gain),
                r.section,
                r.term,
            )
            for r in g.rows
        ),
        tuple(
            (
                r.sell_date.isoformat(),
                str(r.units),
                str(r.actual_cost),
                str(r.sale_consideration),
                str(r.gain),
                r.status,
                r.reasons,
                r.rule_ids,
            )
            for r in g.incomplete_rows
        ),
        str(g.stcg_111a_gain),
        str(g.ltcg_112a_gain),
        str(g.ltcg_112a_exemption_used),
        str(g.ltcg_112a_taxable),
        str(g.estimated_stcg_111a_tax),
        str(g.estimated_ltcg_112a_tax),
        bool(g.totals_complete),
        g.excluded_sales_count,
    )


def _world_snapshot(conn, preview_groups) -> dict:
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    rep = replay_lots(ledger)
    holdings = sorted(
        (
            h.isin or "",
            str(h.units),
            str(h.cost_basis),
            h.cost_known,
            h.acquired_known,
        )
        for h in compute_holdings(ledger, rep, pan=PAN)
    )
    lots = sorted(
        (
            lot.instrument_id,
            str(lot.remaining_units),
            str(lot.remaining_cost),
            lot.cost_known,
            lot.acquired_known,
        )
        for lot in rep.open_lots
        if lot.remaining_units > 0 and lot.owner_pan == PAN
    )
    left = returns_left_out(ledger, rep, pan=PAN)
    return {
        "holdings": holdings,
        "lots": lots,
        "gains": _gain_summary(realized_gains(ledger, "2025-26", PAN, rep)),
        "returns_left": left.reasons,
        "twr_left": left.twr_reasons,
        "moves": sorted(
            (mv.kind, mv.out_units, mv.cost_known) for mv in rep.matched_moves
        ),
        "settled": sorted(
            (ev_id, str(m.settled), str(m.remainder))
            for ev_id, m in getattr(ledger, "settlement_matches", {}).items()
        ),
        "preview": preview_groups,
    }


# ----------------------------------------------------------------------------------------------
# #185: a bond ISIN is never s.111A or s.112A, whatever stored kind or entry path
# ---------------------------------------------------------------------------------------------


def test_ncd_tradebook_listed_by_hand_tax_pack_mcp_health_overview(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "ncd")
    import_file(conn, cfg, {"raw": ZERODHA_BOND, "name": "tradebook.csv", "pan": PAN})
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    inst = next(i for i in ledger.instruments.values() if i.isin == BOND_ISIN)
    # Kind and prices/lots are not changed by the tax fix.
    assert inst.kind == "equity"
    g = realized_gains(ledger, "2024-25", PAN)
    assert g.rows == []
    assert g.stcg_111a_gain == D("0")
    assert g.ltcg_112a_gain == D("0")
    assert g.estimated_total_tax == D("0.00")
    assert g.totals_complete is False
    assert g.excluded_sales_count == 1
    (row,) = g.incomplete_rows
    assert row.status == "work_this_out_by_hand"
    assert row.reasons == ("custom_asset_tax_unsupported",)
    assert row.rule_ids == ("custom_asset_tax_by_hand",)
    assert row.rule_evidence == "unverified"
    assert (row.units, row.actual_cost, row.sale_consideration, row.gain) == (
        D("100.0000"),
        D("100000.00"),
        D("110000.00"),
        D("10000.00"),
    )
    assert "bonds" in row.note

    csv_112a = _gains_112a(ledger, "2024-25")
    assert BOND_ISIN not in csv_112a
    assert "work_this_out_by_hand" not in csv_112a.lower()

    client, pan_id = _client_for(cfg)
    api = client.get(f"/api/gains?fy=2024-25&pan_id={pan_id}").json()
    assert api["rows"] == []
    assert api["totals_complete"] is False
    assert api["excluded_sales_count"] == 1
    assert api["ltcg_112a_headroom"] is None
    assert api["incomplete_rows"][0]["status"] == "work_this_out_by_hand"
    assert api["incomplete_rows"][0]["gain"] == "10000.00"
    assert api["incomplete_rows"][0]["rules"][0]["id"] == "custom_asset_tax_by_hand"

    harvest = client.get(f"/api/gains/harvest?fy=2024-25&pan_id={pan_id}").json()
    assert harvest["gain_suggestions"] == [] and harvest["loss_suggestions"] == []
    assert harvest["totals_complete"] is False

    from chavanni.core.analytics.risk_notes import compute_risk_notes
    from chavanni.core.pans import pan_ids

    fy_ledger = load_ledger(conn, as_of=date(2025, 1, 31))
    risk = compute_risk_notes(fy_ledger, cfg, dismissed={}, pan_ids=pan_ids(conn))
    unknown = [n for n in risk if n.note_key.startswith("tax:headroom_unknown:")]
    assert unknown and all(n.body for n in unknown)

    pack = client.get(f"/api/tax-pack.zip?fy=2024-25&pan_id={pan_id}")
    assert pack.status_code == 200
    assert pack.headers["X-Chavanni-Pack-Status"] == "incomplete:1"
    files = _pack_files(pack.content)
    assert "Incomplete" in files["summary.html"]
    assert BOND_ISIN in files["sales_left_out.csv"]
    assert "10000.00" in files["sales_left_out.csv"]
    assert "Work this out by hand" in files["sales_left_out.csv"]
    assert BOND_ISIN not in files["schedule_112a.csv"]
    assert "custom_asset_tax_by_hand" in files["rules.csv"]
    assert "custom_asset_tax_by_hand" not in files["capital_gains_totals.csv"]

    mcp = _mcp_payload(cfg, "get_realized_gains", {"pan": PAN, "fy": "2024-25"})
    assert "ltcg_112a_gain" in api["unknown_figures"]
    assert mcp["ltcg_112a_gain"] is None
    assert "ltcg_112a_gain" in mcp["unknown_figures"]
    assert mcp["totals_complete"] is False
    assert mcp["ltcg_112a_headroom"] is None
    assert mcp["incomplete_rows"][0]["status"] == "work_this_out_by_hand"
    assert mcp["incomplete_rows"][0]["gain"] == "10000.00"
    mcp_harvest = _mcp_payload(cfg, "get_tax_harvesting", {"pan": PAN, "fy": "2024-25"})
    assert mcp_harvest["totals_complete"] is False
    conn.close()


def _gains_112a(ledger, fy: str) -> str:
    from chavanni.core.tax.gains import export_schedule_112a_csv

    return export_schedule_112a_csv(realized_gains(ledger, fy, PAN))


@pytest.mark.parametrize(
    "way",
    ["zerodha", "mapped", "chavanni_csv", "cdsl", "cas", "manual"],
)
def test_bond_sale_is_by_hand_in_every_entry_path(tmp_path: Path, way: str) -> None:
    if way == "manual":
        cfg, client = _api(tmp_path / way)
        _manual(
            client,
            kind="equity",
            isin=BOND_ISIN,
            name=BOND_NAME,
            event_type="BUY",
            trade_date="2023-05-10",
            quantity="100",
            price="1000",
            amount="100000",
        )
        _manual(
            client,
            kind="equity",
            isin=BOND_ISIN,
            name=BOND_NAME,
            event_type="SELL",
            trade_date="2024-12-10",
            quantity="100",
            price="1100",
            amount="110000",
        )
        conn = connect_rw(cfg.db_path)
        ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    else:
        cfg, conn = setup(tmp_path / way)
        if way == "zerodha":
            raw = _zerodha(
                (BOND_NAME, BOND_ISIN, "2023-05-10", "buy", "100", "1000.00", "9001"),
                (BOND_NAME, BOND_ISIN, "2024-12-10", "sell", "100", "1100.00", "9002"),
            )
            import_file(conn, cfg, {"raw": raw, "name": "tradebook.csv", "pan": PAN})
        elif way == "mapped":
            raw = (
                "Trade Date,Type,Stock Name,ISIN,Qty,Rate,Trade ID\n"
                f"2023-05-10,buy,{BOND_NAME},{BOND_ISIN},100,1000.00,M1\n"
                f"2024-12-10,sell,{BOND_NAME},{BOND_ISIN},100,1100.00,M2\n"
            ).encode()
            plan = plan_file(conn, raw, "bond.csv")
            mapping = unique_mapping(plan, kind="shares_etf", account_name="Mapped Broker")
            commit_mapped(conn, cfg, raw, "bond.csv", mapping)
        elif way == "chavanni_csv":
            raw = (
                CHAV_HEADER
                + f"Broker,{PAN},equity,{BOND_ISIN},,{BOND_NAME},BUY,2023-05-10,100,1000,100000,0\n"
                + f"Broker,{PAN},equity,{BOND_ISIN},,{BOND_NAME},SELL,2024-12-10,100,1100,110000,0\n"
            ).encode()
            import_file(conn, cfg, {"raw": raw, "name": "bond.csv", "pan": PAN})
        elif way == "cdsl":
            # A CDSL credit and a Market Sale debit create the instrument and sell it.
            raw = _cdsl(
                [
                    ("10-05-2023", BOND_ISIN, "CR", "100.000", "Market Purchase"),
                    ("10-12-2024", BOND_ISIN, "DR", "100.000", "Market Sale"),
                ],
                desc_name=BOND_NAME,
            )
            import_file(conn, cfg, {"raw": raw, "name": "cdsl.csv", "pan": PAN})
        else:  # cas
            model = demat_cas_model(
                "2024-12-31",
                [
                    {
                        "client_id": "12345678",
                        "type": "CDSL Demat Account",
                        "bonds": [(BOND_ISIN, BOND_NAME, 100, 1100)],
                    }
                ],
                file_type=FileType.CDSL,
            )
            import_file(
                conn,
                cfg,
                {"raw": b"%PDF-1.4 cas", "name": "cas.pdf", "cas": model, "pan": PAN},
            )
            # A manual sale of the statement holding still follows the bond rule.
            raw = (
                CHAV_HEADER
                + f"My Bond,{PAN},custom,{BOND_ISIN},,{BOND_NAME},SELL,2024-12-10,100,1100,110000,0\n"
            ).encode()
            import_file(conn, cfg, {"raw": raw, "name": "sell.csv", "pan": PAN})
        ledger = load_ledger(conn, as_of=date(2026, 12, 20))

    inst = next(i for i in ledger.instruments.values() if i.isin == BOND_ISIN)
    assert inst.kind in ("equity", "custom")
    g = realized_gains(ledger, "2024-25", PAN)
    assert g.rows == []
    assert g.ltcg_112a_gain == D("0")
    assert g.stcg_111a_gain == D("0")
    assert g.totals_complete is False
    (row,) = g.incomplete_rows
    assert row.status == "work_this_out_by_hand"
    assert row.reasons == ("custom_asset_tax_unsupported",)
    assert row.rule_ids == ("custom_asset_tax_by_hand",)
    conn.close()


def test_share_and_bond_sold_same_year_exemption_applies_to_share_only(
    tmp_path: Path,
) -> None:
    cfg, client = _api(tmp_path)
    # Share: LTCG 2,00,000 under s.112A.
    _manual(
        client,
        kind="equity",
        isin=HDFC,
        name="HDFC Bank Ltd",
        event_type="BUY",
        trade_date="2020-01-01",
        quantity="100",
        price="1000",
        amount="100000",
    )
    _manual(
        client,
        kind="equity",
        isin=HDFC,
        name="HDFC Bank Ltd",
        event_type="SELL",
        trade_date="2025-06-01",
        quantity="100",
        price="3000",
        amount="300000",
    )
    # Bond: gain 30,000, but it is left out of s.112A and the exemption.
    _manual(
        client,
        kind="equity",
        isin=BOND_ISIN,
        name=BOND_NAME,
        event_type="BUY",
        trade_date="2023-05-10",
        quantity="100",
        price="1000",
        amount="100000",
    )
    _manual(
        client,
        kind="equity",
        isin=BOND_ISIN,
        name=BOND_NAME,
        event_type="SELL",
        trade_date="2025-06-10",
        quantity="100",
        price="1300",
        amount="130000",
    )
    ledger = load_ledger(connect_rw(cfg.db_path), as_of=date(2026, 12, 20))
    g = realized_gains(ledger, "2025-26", PAN)
    assert len(g.rows) == 1
    share_row = g.rows[0]
    assert share_row.isin == HDFC
    assert share_row.section == "112A"
    assert share_row.gain == D("200000.00")
    assert g.ltcg_112a_gain == D("200000.00")
    assert g.ltcg_112a_exemption_limit == D("125000")
    assert g.ltcg_112a_exemption_used == D("125000")
    assert g.ltcg_112a_taxable == D("75000.00")
    assert g.estimated_ltcg_112a_tax == D("9375.00")
    assert g.estimated_total_tax == D("9375.00")
    assert g.totals_complete is False
    assert g.excluded_sales_count == 1
    (row,) = g.incomplete_rows
    assert row.isin == BOND_ISIN
    assert row.status == "work_this_out_by_hand"
    assert row.gain == D("30000.00")

    pan_id = next(p["pan_id"] for p in client.get("/api/meta").json()["pans"] if p["pan"] == PAN)
    csv_112a = client.get(
        f"/api/gains/schedule-112a.csv?fy=2025-26&pan_id={pan_id}"
    ).text
    assert HDFC in csv_112a and BOND_ISIN not in csv_112a

    pack = client.get(f"/api/tax-pack.zip?fy=2025-26&pan_id={pan_id}")
    files = _pack_files(pack.content)
    cap = [
        r
        for r in csv.DictReader(io.StringIO(files["capital_gains.csv"]))
        if r.get("ISIN") in (HDFC, BOND_ISIN)
    ]
    assert [r["ISIN"] for r in cap] == [HDFC]
    left = files["sales_left_out.csv"]
    assert BOND_ISIN in left and "30000.00" in left
    totals = files["capital_gains_totals.csv"]
    assert "200000.00" in totals and "230000.00" not in totals

    api = client.get(f"/api/gains?fy=2025-26&pan_id={pan_id}").json()
    assert api["ltcg_112a_gain"] == "200000.00"
    assert api["ltcg_112a_exemption_used"] == "125000.00"
    assert api["ltcg_112a_taxable"] == "75000.00"
    assert api["estimated_ltcg_112a_tax"] == "9375.00"
    mcp = _mcp_payload(cfg, "get_realized_gains", {"pan": PAN, "fy": "2025-26"})
    for key in (
        "ltcg_112a_gain",
        "ltcg_112a_exemption_left",
        "ltcg_112a_taxable",
        "estimated_ltcg_112a_tax",
        "totals_complete",
        "ltcg_112a_headroom",
    ):
        assert mcp[key] == api[key], key
    assert len(mcp["incomplete_rows"]) == 1
    assert mcp["incomplete_rows"][0]["gain"] == "30000.00"


def test_bond_tradebook_and_statement_both_orders_undo_tax_pack(tmp_path: Path) -> None:
    model = demat_cas_model(
        "2024-06-30",
        [{"client_id": "12345678", "type": "CDSL Demat Account", "bonds": [(BOND_ISIN, BOND_NAME, 100, 1050)]}],
        file_type=FileType.CDSL,
    )
    for tradebook_first in (True, False):
        cfg, conn = setup(tmp_path / ("tb-first" if tradebook_first else "cas-first"))
        if tradebook_first:
            _, tb_res = import_file(
                conn, cfg, {"raw": ZERODHA_BOND, "name": "tradebook.csv", "pan": PAN}
            )
            import_file(
                conn,
                cfg,
                {"raw": b"%PDF-1.4 stmt", "name": "stmt.pdf", "cas": model, "pan": PAN},
            )
        else:
            import_file(
                conn,
                cfg,
                {"raw": b"%PDF-1.4 stmt", "name": "stmt.pdf", "cas": model, "pan": PAN},
            )
            _, tb_res = import_file(
                conn, cfg, {"raw": ZERODHA_BOND, "name": "tradebook.csv", "pan": PAN}
            )
        ledger = load_ledger(conn, as_of=date(2026, 12, 20))
        inst = next(i for i in ledger.instruments.values() if i.isin == BOND_ISIN)
        assert inst.kind == ("equity" if tradebook_first else "custom")
        assert compute_holdings(ledger, pan=PAN) == []
        rec = [r for r in compute_reconcile(ledger) if r.isin == BOND_ISIN]
        assert rec and rec[0].status == "match"
        g = realized_gains(ledger, "2024-25", PAN)
        assert g.rows == [] and g.totals_complete is False
        (row,) = g.incomplete_rows
        assert row.status == "work_this_out_by_hand"
        assert (row.actual_cost, row.sale_consideration, row.gain) == (
            D("100000.00"),
            D("110000.00"),
            D("10000.00"),
        )
        # Undo the tradebook: the statement-only holding has no sale.
        reverse_import(conn, tb_res.import_file_id)
        after = realized_gains(load_ledger(conn, as_of=date(2026, 12, 20)), "2024-25", PAN)
        assert after.incomplete_rows == [] and after.rows == []
        assert after.totals_complete is True
        conn.close()


def test_table_driven_categories_match_main_answers(tmp_path: Path) -> None:
    # (label, kind, isin, name, category, sub_category, expected_by_hand, expected_section)
    cases = [
        ("share", "equity", "INE040A01034", "HDFC Bank Ltd", None, None, False, "112A"),
        ("partly_paid", "equity", "IN9397D01014", "Bharti Airtel partly paid", None, None, False, "112A"),
        ("rights", "equity", "INE999A20015", "Sample Rights Entitlement", None, None, False, "112A"),
        ("preference", "equity", "INE999A03011", "Sample Preference Shares", None, None, True, None),
        ("preference_04", "equity", "INE999A04019", "Sample Preference Shares 2", None, None, True, None),
        ("reit", "equity", "INE999A25014", "Sample REIT", None, None, False, "112A"),
        ("invit", "equity", "INE999A23019", "Sample InvIT", None, None, False, "112A"),
        (
            "etf",
            "etf",
            "INF204KB17I5",
            "Sample Nifty 50 ETF",
            "Exchange Traded Funds (ETFs)",
            "Equity ETF",
            False,
            "112",
        ),
        (
            "fund",
            "mutual_fund",
            "INF879O01027",
            "Sample Flexi Cap Fund",
            "Equity Scheme",
            "Flexi Cap Fund",
            False,
            "112",
        ),
        ("sgb", "sgb", "IN0020150085", "SGB 2015-I", None, None, False, "112"),
        ("sgb_as_equity", "equity", "IN0020150085", "SGB 2015-I", None, None, False, "112"),
        ("sgb_as_custom", "custom", "IN0020150085", "SGB 2015-I", None, None, False, "112"),
        ("foreign", "equity", "US02079K3059", "Alphabet Inc", None, None, True, None),
        # Under #327 an equity without an Indian ISIN is left out as "Listing not known" until answered.
        ("no_isin", "equity", None, "Sample Shares Ltd", None, None, True, None),
        ("bond_debenture", "equity", "INE999A07012", "850TESTNCD28", None, None, True, None),
        ("bond_gs", "equity", "IN0020200153", "Sample Government Bond", None, None, True, None),
        ("state_loan", "equity", "IN1620170150", "Sample State Loan", None, None, True, None),
        ("state_loan_2", "equity", "IN2620180017", "Sample State Loan 2", None, None, True, None),
        ("in8_debenture", "equity", "IN8999A07284", "Sample NCD IN8", None, None, True, None),
        ("in8_share", "equity", "IN8999A01014", "Sample Share IN8", None, None, False, "112A"),
        ("bond_09", "equity", "INE999A09190", "Sample Bond", None, None, True, None),
        ("deep_discount", "equity", "INE999A11535", "Sample Deep Discount Bond", None, None, True, None),
        ("debenture_c7", "equity", "INE999AC7JH1", "Sample NCD C7", None, None, True, None),
        ("commercial_paper", "equity", "INE999AD4284", "Sample Commercial Paper", None, None, True, None),
        ("warrant", "equity", "INE999A13010", "Sample Warrants", None, None, True, None),
    ]
    for idx, (label, kind, isin, name, cat, sub, by_hand, section) in enumerate(cases):
        cfg, client = _api(tmp_path / f"case-{idx}-{label}")
        payload = {
            "pan": PAN,
            "kind": kind,
            "name": name,
            "event_type": "BUY",
            "trade_date": "2023-01-02",
            "quantity": "10",
            "price": "1000",
            "amount": "10000",
        }
        if isin is not None:
            payload["isin"] = isin
        if cat is not None:
            payload["category"] = cat
            payload["sub_category"] = sub
        r = client.post("/api/manual-events", json=payload, headers=HDRS)
        assert r.status_code == 200, (label, r.text)
        sell = {
            "pan": PAN,
            "kind": kind,
            "name": name,
            "event_type": "SELL",
            "trade_date": "2025-06-02",
            "quantity": "10",
            "price": "1500",
            "amount": "15000",
        }
        if isin is not None:
            sell["isin"] = isin
        if cat is not None:
            sell["category"] = cat
            sell["sub_category"] = sub
        r = client.post("/api/manual-events", json=sell, headers=HDRS)
        assert r.status_code == 200, (label, r.text)
        ledger = load_ledger(connect_rw(cfg.db_path), as_of=date(2026, 12, 20))
        g = realized_gains(ledger, "2025-26", PAN)
        if by_hand:
            assert g.rows == [] and len(g.incomplete_rows) == 1, label
            assert g.incomplete_rows[0].status == "work_this_out_by_hand", label
        else:
            assert g.incomplete_rows == [], label
            assert len(g.rows) == 1, label
            assert g.rows[0].section == section, (label, g.rows[0].section, section)


def test_bond_holding_harvesting_and_lots_show_by_hand(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path / "held")
    import_file(
        conn,
        cfg,
        {
            "raw": (
                CHAV_HEADER
                + f"Broker,{PAN},equity,{BOND_ISIN},,{BOND_NAME},BUY,2023-05-10,200,1000,200000,0\n"
                + f"Broker,{PAN},equity,{BOND_ISIN},,{BOND_NAME},SELL,2025-06-10,100,1200,120000,0\n"
            ).encode(),
            "name": "trades.csv",
            "pan": PAN,
        },
    )
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    g = realized_gains(ledger, "2025-26", PAN)
    assert g.rows == [] and g.totals_complete is False
    (incomplete,) = g.incomplete_rows
    assert incomplete.status == "work_this_out_by_hand" and incomplete.gain == D("20000.00")
    harvest = tax_harvesting(ledger, "2026-27", PAN)
    assert harvest.gain_suggestions == [] and harvest.loss_suggestions == []
    assert any(
        "custom_asset_tax_unsupported" in {r.code for r in item.reasons}
        for item in harvest.left_out
    )
    client, pan_id = _client_for(cfg)
    health = client.get(f"/api/data-health?pan_id={pan_id}").json()
    assert "custom_asset_tax_unsupported" in {item["code"] for item in health["items"]}
    lots = client.get("/api/lots").json()
    assert lots and all(lot["term_status"] is None for lot in lots)
    rows = _mcp_payload(cfg, "get_lots", {"pan": PAN})["rows"]
    assert rows and all(r["tax_term"] is None and r["tax_section"] is None for r in rows)
    mcp_harvest = _mcp_payload(cfg, "get_tax_harvesting", {"pan": PAN, "fy": "2026-27"})
    assert mcp_harvest["gain_suggestions"] == [] and mcp_harvest["loss_suggestions"] == []
    conn.close()


# ----------------------------------------------------------------------------------------------
# #186: CDSL short codes behave exactly like the words
# ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("codes", "kind", "sale"),
    [
        (["ON-DR", "ON_DR", "ON:DR", "ON DR", "EP-DR", "EP_DR", "EP:DR", "EP DR", "MDR", "SETTLEMENT-DR"], "market", True),
        (["ON-CR", "ON_CR", "ON:CR", "ON CR", "MCR"], "market", False),
        (["OF-DR", "OF_DR", "OF:DR", "OF DR"], "off_market", False),
        (["OF-CR", "OF_CR", "OF:CR", "OF CR"], "off_market", False),
    ],
)
def test_code_classification_forms(codes: list[str], kind: str, sale: bool) -> None:
    for code in codes:
        detail = {"cdsl_depository_txn": True, "narration": code, "description": code}
        assert classify_narration(detail) == kind, code
        assert is_market_sale("TRANSFER_OUT", detail) is sale, code


@pytest.mark.parametrize(
    "text",
    [
        "EP-DR TD:1234 TX:5678",
        "ON-DR TD:99",
        "MDR TX:12",
        "OF-CR TD:1234",
        "ON CR TD:1234",
    ],
)
def test_codes_with_trailing_text(text: str) -> None:
    kind = "off_market" if text.startswith("OF") else "market"
    detail = {"cdsl_depository_txn": True, "narration": text, "description": text}
    assert classify_narration(detail) == kind
    if kind == "market":
        assert is_market_sale("TRANSFER_OUT", detail) is ("CR" not in text)


@pytest.mark.parametrize(
    "text",
    [
        "PAID ON CR TODAY",
        "TRANSFER ON CR",
        "ON CREDIT",
        "MON-DR",
        "ON-DRAGON",
        "ON CR AGRO LTD",
        "MDR PHARMA LTD",
        "AMDR",
        "MCRYSTAL",
        "BOND OF-DR",
        "EP-DRESS",
        "On credit",
        "HDFC ON-DR",
        "MDR SOMETHING",
    ],
)
def test_codes_never_match_inside_names_or_ordinary_words(text: str) -> None:
    detail = {"cdsl_depository_txn": True, "narration": text, "description": text}
    assert classify_narration(detail) == "unknown", text
    assert is_market_sale("TRANSFER_OUT", detail) is False, text


def _run_code_world(
    tmp_path: Path,
    tag: str,
    *,
    tradebook: bytes | None,
    cdsl_files: list[bytes],
) -> dict:
    cfg, conn = setup(tmp_path / tag)
    if tradebook is not None:
        import_file(conn, cfg, {"raw": tradebook, "name": "tradebook.csv", "pan": PAN})
    preview_groups = []
    for idx, raw in enumerate(cdsl_files):
        prev = preview_import(conn, raw, f"cdsl-{idx}.csv")
        preview_groups.append(
            tuple(
                (g.question_kind, str(g.add_units), str(g.skip_units))
                for g in prev.depository_groups
            )
        )
        confirmations = {u.account_key: PAN for u in prev.unconfirmed_accounts}
        answers = {g.group_key: "add" for g in prev.depository_groups if g.needs_answer}
        commit_import(
            conn,
            cfg,
            prev,
            raw,
            pan_confirmations=confirmations,
            depository_answers=answers,
        )
    snap = _world_snapshot(conn, tuple(preview_groups))
    conn.close()
    return snap


@pytest.mark.parametrize(
    ("code", "word"),
    [
        ("ON-DR", "Market Sale"),
        ("EP-DR", "Market Sale"),
        ("MDR", "Market Sale"),
        ("ON-CR", "Market Purchase"),
        ("MCR", "Market Purchase"),
        ("OF-DR", "Off Market Transfer"),
        ("OF-CR", "Off Market Transfer"),
    ],
)
def test_each_code_equals_its_words_end_to_end(
    tmp_path: Path, code: str, word: str
) -> None:
    pair = [
        ("ON-DR", "Market Sale"),
        ("EP-DR", "Market Sale"),
        ("MDR", "Market Sale"),
        ("ON-CR", "Market Purchase"),
        ("MCR", "Market Purchase"),
        ("OF-DR", "Off Market Transfer"),
        ("OF-CR", "Off Market Transfer"),
    ]
    role = pair.index((code, word))
    if role < 3:
        # Sale debit: broker bought 10; a CDSL debit of 4 with unknown proceeds is left out of tax.
        tb = _zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1"))
        row = ("04-06-2025", REL, "DR", "4.000", code)
        raw_code = _cdsl([row])
        raw_word = _cdsl([("04-06-2025", REL, "DR", "4.000", word)])
        a = _run_code_world(tmp_path / f"a-{role}", tag="a", tradebook=tb, cdsl_files=[raw_code])
        b = _run_code_world(tmp_path / f"b-{role}", tag="b", tradebook=tb, cdsl_files=[raw_word])
        assert a == b
        assert a["preview"][0][0][0] == "market_sale"
        assert a["gains"][1] and a["gains"][1][0][5] == "needs_sale_price"
        assert "sale_price_unknown" in tuple(a["returns_left"].values())[0]
    elif role < 5:
        # Purchase credit: already in the broker's file, it must count once.
        tb = _zerodha(("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1"))
        raw_code = _cdsl([("03-05-2025", REL, "CR", "10.000", code)])
        raw_word = _cdsl([("03-05-2025", REL, "CR", "10.000", word)])
        a = _run_code_world(tmp_path / f"a-{role}", tag="a", tradebook=tb, cdsl_files=[raw_code])
        b = _run_code_world(tmp_path / f"b-{role}", tag="b", tradebook=tb, cdsl_files=[raw_word])
        assert a == b
        assert a["holdings"][0][0] == REL and D(a["holdings"][0][1]) == D("10")
        assert D(a["holdings"][0][2]) == D("10000")
        assert a["settled"] and all(D(r[1]) == D("10") and D(r[2]) == D("0") for r in a["settled"])
    else:
        # Off-market rows never settle against broker trades.
        tb = _zerodha(
            ("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1"),
            ("RELIANCE", REL, "2025-06-01", "sell", "4", "1500.00", "S1"),
        )
        side = "DR" if code == "OF-DR" else "CR"
        qty = "4.000" if side == "DR" else "10.000"
        raw_code = _cdsl([("04-06-2025", REL, side, qty, code)])
        raw_word = _cdsl([("04-06-2025", REL, side, qty, word)])
        a = _run_code_world(tmp_path / f"a-{role}", tag="a", tradebook=tb, cdsl_files=[raw_code])
        b = _run_code_world(tmp_path / f"b-{role}", tag="b", tradebook=tb, cdsl_files=[raw_word])
        assert a == b
        assert a["preview"][0][0][0] != "market_sale"


def test_off_market_codes_make_the_same_own_move_as_words(tmp_path: Path) -> None:
    # Account A receives 10 units, then sends them to own account B with OF-DR / OF-CR.
    bo_a = "1208160011111111"
    bo_b = "1208160022222222"
    seed = _cdsl([("01-05-2025", REL, "CR", "10.000", "Market Purchase")], bo=bo_a)
    out_code = _cdsl([("05-05-2025", REL, "DR", "10.000", "OF-DR")], bo=bo_a, counterparty=bo_b)
    in_code = _cdsl([("06-05-2025", REL, "CR", "10.000", "OF-CR")], bo=bo_b, counterparty=bo_a)
    out_word = _cdsl(
        [("05-05-2025", REL, "DR", "10.000", "Off Market Transfer")], bo=bo_a, counterparty=bo_b
    )
    in_word = _cdsl(
        [("06-05-2025", REL, "CR", "10.000", "Off Market Transfer")], bo=bo_b, counterparty=bo_a
    )
    a = _run_code_world(
        tmp_path / "own-a", tag="a", tradebook=None, cdsl_files=[seed, out_code, in_code]
    )
    b = _run_code_world(
        tmp_path / "own-b", tag="b", tradebook=None, cdsl_files=[seed, out_word, in_word]
    )
    assert a == b
    assert a["moves"] and a["moves"][0][0] == "own_transfer"
    assert len(a["holdings"]) == 1 and D(a["holdings"][0][1]) == D("10")


def test_broker_purchase_and_sale_settle_once_with_codes(tmp_path: Path) -> None:
    tb = _zerodha(
        ("RELIANCE", REL, "2025-05-01", "buy", "10", "1000.00", "B1"),
        ("RELIANCE", REL, "2025-06-01", "sell", "4", "1500.00", "S1"),
    )
    raw = _cdsl(
        [
            ("03-05-2025", REL, "CR", "10.000", "ON-CR TD:11 TX:22"),
            ("04-06-2025", REL, "DR", "4.000", "ON-DR TD:33 TX:44"),
        ]
    )
    snap = _run_code_world(tmp_path, tag="settle", tradebook=tb, cdsl_files=[raw])
    assert len(snap["holdings"]) == 1
    assert snap["holdings"][0][0] == REL
    assert D(snap["holdings"][0][1]) == D("6")
    assert D(snap["holdings"][0][2]) == D("6000")
    rows, incomplete, stcg, ltcg, *_rest = snap["gains"]
    assert incomplete == ()
    assert len(rows) == 1 and rows[0][4] == "2000.00" and rows[0][5] == "111A"
    assert stcg == "2000.00" and ltcg == "0.00"


def test_sgb_in_cas_equities_section_is_stored_as_sgb(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    model = demat_cas_model(
        "2025-01-31",
        [
            {
                "client_id": "12345678",
                "type": "CDSL Demat Account",
                "equities": [("IN0020150085", "SGB 2015-I", 100, 1000)],
            }
        ],
        file_type=FileType.CDSL,
    )
    prev, _res = import_file(
        conn,
        cfg,
        {"raw": b"%PDF-1.4 stmt", "name": "stmt.pdf", "cas": model, "pan": PAN},
    )
    assert prev.instruments["IN0020150085"].kind == "sgb"
    assert (
        conn.execute("SELECT kind FROM instruments WHERE isin='IN0020150085'").fetchone()[0]
        == "sgb"
    )
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    inst = next(i for i in ledger.instruments.values() if i.isin == "IN0020150085")
    assert inst.kind == "sgb" and inst.effective_kind == "sgb"
    conn.close()


def test_stored_equity_instrument_with_sgb_isin_is_corrected_and_taxed_as_sgb(
    tmp_path: Path,
) -> None:
    from chavanni.core.db.connect import write_tx

    cfg, conn = setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO instruments (kind, isin, ticker, exchange, name, currency, metadata)
            VALUES ('equity', 'IN0020150085', NULL, 'NSE', 'SGB 2015-I', 'INR', '{}')
            """
        )
    rows = (
        f"Broker,{PAN},sgb,in0020150085,,SGB 2015-I,BUY,2023-05-10,100,1000,100000,0\n"
        f"Broker,{PAN},sgb,in0020150085,,SGB 2015-I,SELL,2024-12-10,100,1100,110000,0\n"
    )
    from chavanni.core.ledger.models import effective_instrument_kind

    assert effective_instrument_kind(kind="equity", isin="IN0020150085") == "sgb"
    prev, _res = import_file(
        conn, cfg, {"raw": (CHAV_HEADER + rows).encode(), "name": "sgb.csv", "pan": PAN}
    )
    assert prev.instruments["IN0020150085"].kind == "sgb"
    assert (
        conn.execute("SELECT kind FROM instruments WHERE isin='IN0020150085'").fetchone()[0]
        == "sgb"
    )
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    inst = next(i for i in ledger.instruments.values() if i.isin == "IN0020150085")
    assert inst.effective_kind == "sgb"
    g = realized_gains(ledger, "2024-25", PAN)
    assert [(r.section, r.gain) for r in g.rows] == [("112", D("10000.00"))]
    assert g.incomplete_rows == [] and g.totals_complete is True
    conn.close()


@pytest.mark.parametrize("kind", ["equity", "etf", "custom", "sgb"])
def test_sgb_isin_is_an_sgb_whatever_the_file_says(tmp_path: Path, kind: str) -> None:
    # 100 x (1,100 - 1,000) = 10,000 gain, held 19 months: long-term under s.112, no exemption.
    cfg, conn = setup(tmp_path)
    rows = "".join(
        f"Broker,{PAN},{kind},in0020150085,,SGB 2015-I,{side},{day},100,{price},{amount},0\n"
        for side, day, price, amount in (
            ("BUY", "2023-05-10", 1000, 100000),
            ("SELL", "2024-12-10", 1100, 110000),
        )
    )
    import_file(
        conn,
        cfg,
        {
            "raw": (CHAV_HEADER + rows).encode(),
            "name": "t.csv",
            "pan": PAN,
            "confirm_foreign_isin_rupees": True,
        },
    )
    assert conn.execute("SELECT kind FROM instruments WHERE isin='IN0020150085'").fetchone()[0] == "sgb"
    g = realized_gains(load_ledger(conn, as_of=date(2026, 12, 20)), "2024-25", PAN)
    assert [(r.section, r.gain) for r in g.rows] == [("112", D("10000.00"))]
    assert g.incomplete_rows == [] and g.totals_complete is True


def test_foreign_share_is_worked_out_by_hand(tmp_path: Path) -> None:
    cfg, conn = setup(tmp_path)
    rows = (
        f"Broker,{PAN},equity,US02079K3059,,Alphabet Inc,BUY,2023-05-10,100,1000,100000,0\n"
        f"Broker,{PAN},equity,US02079K3059,,Alphabet Inc,SELL,2024-12-10,60,1100,66000,0\n"
    )
    import_file(
        conn,
        cfg,
        {
            "raw": (CHAV_HEADER + rows).encode(),
            "name": "t.csv",
            "pan": PAN,
            "confirm_foreign_isin_rupees": True,
        },
    )
    ledger = load_ledger(conn, as_of=date(2026, 12, 20))
    g = realized_gains(ledger, "2024-25", PAN)
    assert g.rows == [] and g.totals_complete is False
    (row,) = g.incomplete_rows
    assert row.status == "work_this_out_by_hand" and row.gain == D("6000.00")
    (held,) = [h for h in compute_holdings(ledger) if h.isin == "US02079K3059"]
    assert held.units == D("40")
    harvest = tax_harvesting(ledger, "2026-27", PAN)
    assert harvest.gain_suggestions == [] and harvest.loss_suggestions == []
