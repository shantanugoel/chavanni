"""NPS scheme change redesign (PR #143 round 3).

All PRANs, PANs, people, scheme codes, managers and figures are made up.
"""

from __future__ import annotations

import logging
import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.log_redaction import PanRedactingFilter
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN = "ABCDE1234F"
OTHER_PAN = "FGHIJ5678K"
PRAN = "110000000041"
TODAY = date(2026, 12, 18)
ORIGIN = {"Origin": "https://localhost"}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime.combine(TODAY, datetime.min.time(), tzinfo=UTC).replace(hour=6)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _cfg(tmp_path: Path, name: str = "a") -> Config:
    cfg = Config.load(data_dir=tmp_path / name / "data", config_dir=tmp_path / name / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg


def _client(cfg: Config) -> TestClient:
    conn = connect_rw(cfg.db_path)
    try:
        sess = create_session(conn, scope="full")
    finally:
        conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def _contribute(
    client: TestClient,
    *,
    day: str,
    qty: str,
    price: str,
    scheme_code: str = "SM001003",
    asset_class: str = "E",
    name: str = "SBI NPS Scheme E Tier I",
    manager: str = "SBI Pension Funds",
    tier: str = "I",
    pan: str = PAN,
    pran: str = PRAN,
):
    amount = str((Decimal(qty) * Decimal(price)).quantize(Decimal("0.01")))
    r = client.post(
        "/api/nps/contributions",
        json={
            "pan": pan,
            "pran": pran,
            "tier": tier,
            "scheme_code": scheme_code,
            "pension_fund_manager": manager,
            "asset_class": asset_class,
            "name": name,
            "trade_date": day,
            "quantity": qty,
            "price": price,
            "amount": amount,
            "fees": "0",
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    return r.json()


def _change(
    client: TestClient,
    *,
    from_instrument_id: int,
    units_out: str,
    units_in: str | None = None,
    day: str = "2026-01-10",
    to_scheme_code: str = "SM001007",
    to_asset_class: str = "C",
    to_tier: str = "I",
    to_manager: str = "SBI Pension Funds",
    confirm_shortfall: bool = False,
    pan: str = PAN,
    pran: str = PRAN,
):
    if units_in is None:
        units_in = units_out
    return client.post(
        "/api/nps/scheme-changes",
        json={
            "pan": pan,
            "pran": pran,
            "from_instrument_id": from_instrument_id,
            "trade_date": day,
            "units_out": units_out,
            "units_in": units_in,
            "quantity": units_out,
            "to_scheme_code": to_scheme_code,
            "to_pension_fund_manager": to_manager,
            "to_asset_class": to_asset_class,
            "to_tier": to_tier,
            "confirm_shortfall": confirm_shortfall,
        },
        headers=ORIGIN,
    )


def _nav(client: TestClient, instrument_id: int, price: str = "25", day: str = "2026-12-18"):
    r = client.post(
        f"/api/nps/schemes/{instrument_id}/nav",
        json={"as_of": day, "price": price},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text


def _holdings(client: TestClient) -> dict[int, dict]:
    return {h["instrument_id"]: h for h in client.get("/api/holdings").json() if h["kind"] == "nps"}


def _events(client: TestClient) -> list[dict]:
    return client.get("/api/events?limit=5000").json()


def _base(client: TestClient) -> tuple[int, int]:
    first = _contribute(client, day="2025-04-10", qty="100", price="20")
    inst_e = first["instrument_id"]
    second = _contribute(client, day="2025-08-10", qty="50", price="22")
    assert second["instrument_id"] == inst_e
    r = _change(client, from_instrument_id=inst_e, units_out="120", units_in="120")
    assert r.status_code == 200, r.text
    inst_c = r.json()["to_instrument_id"]
    _nav(client, inst_e)
    _nav(client, inst_c)
    return inst_e, inst_c


def _csv_import(client: TestClient, text: str, name: str = "nps.csv", resolution: str | None = None):
    r = client.post(
        "/api/imports/preview",
        files={"file": (name, text.encode(), "text/csv")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    confs = {u["account_key"]: PAN for u in body["unconfirmed_accounts"]}
    payload: dict[str, object] = {
        "preview_token": body["preview_token"],
        "pan_confirmations": confs,
    }
    if resolution:
        payload["conflict_resolutions"] = {
            str(d["row_index"]): resolution for d in body["diff_events"] if d["status"] == "conflict"
        }
    r = client.post("/api/imports/commit", json=payload, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r.json(), body


NPS_CSV_HEADER = (
    "account,pran,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,"
    "scheme_code,pension_fund_manager,asset_class,nps_tier\n"
)


def _csv_contributions() -> str:
    return (
        NPS_CSV_HEADER
        + "110000000041,,ABCDE1234F,nps,,,SBI NPS E I,BUY,2025-04-10,100,20,2000,0,SM001003,SBI Pension Funds,E,I\n"
        + "110000000041,,ABCDE1234F,nps,,,SBI NPS E I,BUY,2025-08-10,50,22,1100,0,SM001003,SBI Pension Funds,E,I\n"
    )


# ----------------------------------------------------------------------------------------------
# Redesign: scheme change is two rows with no cost; replay carries cost
# ----------------------------------------------------------------------------------------------


def test_scheme_change_is_two_rows_with_no_cost_and_carried_lots(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base(client)
    change_rows = [e for e in _events(client) if e.get("nps_scheme_change")]
    assert len(change_rows) == 2
    assert {e["event_type"] for e in change_rows} == {"TRANSFER_OUT", "TRANSFER_IN"}
    assert {e["nps_change_id"] for e in change_rows} == {change_rows[0]["nps_change_id"]}
    for row in change_rows:
        assert Decimal(row["price"]) == 0
        assert Decimal(row["amount"]) == 0
        assert Decimal(row["fees"]) == 0
    conn = connect_rw(cfg.db_path)
    try:
        details = [
            row[0]
            for row in conn.execute(
                "SELECT detail FROM ledger_events WHERE event_type != 'REVERSAL' "
                "AND json_extract(detail, '$.nps_scheme_change') = 1"
            )
        ]
    finally:
        conn.close()
    assert len(details) == 2
    for raw in details:
        detail = __import__("json").loads(raw)
        for forbidden in (
            "cost_known",
            "acquired_known",
            "original_acq_date",
            "source_event_ids",
            "protected_charge_ids",
            "source_lot_index",
        ):
            assert forbidden not in detail, (forbidden, detail)
    h = _holdings(client)
    assert h[inst_e]["units"] == "30.0000"
    assert h[inst_e]["cost_basis"] == "660.00"
    assert h[inst_c]["units"] == "120.0000"
    assert h[inst_c]["cost_basis"] == "2440.00"
    assert Decimal(h[inst_e]["cost_basis"]) + Decimal(h[inst_c]["cost_basis"]) == Decimal("3100")
    assert Decimal(h[inst_e]["market_value"]) + Decimal(h[inst_c]["market_value"]) == Decimal("3750")


def test_scheme_change_units_out_and_in_differ_and_cost_is_conserved(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    first = _contribute(client, day="2025-04-10", qty="100", price="20")
    inst_e = first["instrument_id"]
    _contribute(client, day="2025-08-10", qty="50", price="22")
    r = _change(client, from_instrument_id=inst_e, units_out="120", units_in="150")
    assert r.status_code == 200, r.text
    inst_c = r.json()["to_instrument_id"]
    _nav(client, inst_e)
    _nav(client, inst_c)
    h = _holdings(client)
    assert h[inst_e]["units"] == "30.0000"
    assert h[inst_c]["units"] == "150.0000"
    assert Decimal(h[inst_e]["cost_basis"]) + Decimal(h[inst_c]["cost_basis"]) == Decimal("3100")
    # Date carried too; both carried lots retain the original purchase dates.
    lots = [lot for lot in client.get("/api/lots").json() if lot["instrument_id"] == inst_c]
    assert sorted(lot["acq_date"] for lot in lots) == ["2025-04-10", "2025-08-10"]


def test_scheme_change_api_requires_both_units_and_never_assumes_equal(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _contribute(client, day="2025-04-10", qty="100", price="20")["instrument_id"]
    r = client.post(
        "/api/nps/scheme-changes",
        json={
            "pan": PAN,
            "pran": PRAN,
            "from_instrument_id": inst,
            "trade_date": "2026-01-10",
            "quantity": "10",
            "to_scheme_code": "SM001007",
            "to_pension_fund_manager": "SBI Pension Funds",
            "to_asset_class": "C",
            "to_tier": "I",
        },
        headers=ORIGIN,
    )
    assert r.status_code in (400, 422), r.text
    assert all(not e.get("nps_scheme_change") for e in _events(client))


def test_csv_scheme_change_takes_different_units_and_stores_no_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    text = (
        NPS_CSV_HEADER
        + "110000000041,,ABCDE1234F,nps,,,E,BUY,2025-04-10,100,20,2000,0,SM001003,SBI Pension Funds,E,I\n"
        + "110000000041,,ABCDE1234F,nps,,,E,BUY,2025-08-10,50,22,1100,0,SM001003,SBI Pension Funds,E,I\n"
        + "110000000041,,ABCDE1234F,nps,,,E,TRANSFER_OUT,2026-01-10,120,20,2400,0,SM001003,SBI Pension Funds,E,I\n"
        + "110000000041,,ABCDE1234F,nps,,,C,TRANSFER_IN,2026-01-10,150,20,3000,0,SM001007,SBI Pension Funds,C,I\n"
    )
    res, _ = _csv_import(client, text)
    assert res["inserted_events"] == 4
    holdings = _holdings(client)
    by_code = {h["ticker"]: h for h in holdings.values()}
    assert by_code["SM001003"]["units"] == "30.0000"
    assert by_code["SM001007"]["units"] == "150.0000"
    assert Decimal(by_code["SM001003"]["cost_basis"]) + Decimal(by_code["SM001007"]["cost_basis"]) == Decimal("3100")
    for row in [e for e in _events(client) if e.get("nps_scheme_change")]:
        assert Decimal(row["price"]) == 0 and Decimal(row["amount"]) == 0


def test_same_day_change_chain_carries_cost_through_each_scheme(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_a = _contribute(client, day="2025-04-10", qty="100", price="20")["instrument_id"]
    _contribute(client, day="2025-08-10", qty="100", price="30")
    first = _change(client, from_instrument_id=inst_a, units_out="100", units_in="100", day="2026-01-10", to_scheme_code="SM001007")
    assert first.status_code == 200, first.text
    inst_b = first.json()["to_instrument_id"]
    second = _change(client, from_instrument_id=inst_b, units_out="50", units_in="50", day="2026-01-10", to_scheme_code="SM001008")
    assert second.status_code == 200, second.text
    inst_c = second.json()["to_instrument_id"]
    for iid in (inst_a, inst_b, inst_c):
        _nav(client, iid)
    h = _holdings(client)
    assert h[inst_a]["units"] == "100.0000" and h[inst_a]["cost_basis"] == "3000.00"
    assert h[inst_b]["units"] == "50.0000" and h[inst_b]["cost_basis"] == "1000.00"
    assert h[inst_c]["units"] == "50.0000" and h[inst_c]["cost_basis"] == "1000.00"
    assert _total_cost(client) == Decimal("5000")


def test_scheme_changes_that_return_to_the_first_scheme_conserve_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_a = _contribute(client, day="2025-04-10", qty="100", price="20")["instrument_id"]
    inst_b = _contribute(client, day="2025-04-11", qty="100", price="40", scheme_code="SM001007", asset_class="C", name="C")["instrument_id"]
    first = _change(client, from_instrument_id=inst_a, units_out="60", units_in="60", day="2026-01-10", to_scheme_code="SM001007")
    assert first.status_code == 200, first.text
    second = _change(
        client,
        from_instrument_id=inst_b,
        units_out="60",
        units_in="60",
        day="2026-02-10",
        to_scheme_code="SM001003",
        to_asset_class="E",
    )
    assert second.status_code == 200, second.text
    _nav(client, inst_a)
    _nav(client, inst_b)
    h = _holdings(client)
    assert h[inst_a]["units"] == "100.0000"
    assert h[inst_b]["units"] == "100.0000"
    assert Decimal(h[inst_a]["cost_basis"]) + Decimal(h[inst_b]["cost_basis"]) == Decimal("6000")
    # A's original lot is 60 * 20 = 1200; the returned units carry B's FIFO cost 60 * 40 = 2400.
    assert h[inst_a]["cost_basis"] == "3200.00"
    assert h[inst_b]["cost_basis"] == "2800.00"


def test_one_sided_conflict_answer_on_scheme_change_is_refused(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_a = _contribute(client, day="2025-04-10", qty="100", price="20")["instrument_id"]
    _contribute(client, day="2025-08-10", qty="50", price="22")
    first = _change(client, from_instrument_id=inst_a, units_out="40", units_in="40", day="2026-01-10", to_scheme_code="SM001007")
    assert first.status_code == 200, first.text
    csv_text = (
        NPS_CSV_HEADER
        + "110000000041,,ABCDE1234F,nps,,,E,TRANSFER_OUT,2026-01-10,40,0,0,0,SM001003,SBI Pension Funds,E,I\n"
        + "110000000041,,ABCDE1234F,nps,,,G,TRANSFER_IN,2026-01-10,40,0,0,0,SM001009,SBI Pension Funds,G,I\n"
    )
    for resolution in ("skip", "replace_existing"):
        r = client.post(
            "/api/imports/preview",
            files={"file": (f"{resolution}.csv", csv_text.encode(), "text/csv")},
            headers=ORIGIN,
        )
        assert r.status_code == 200, r.text
        preview = r.json()
        assert any(d["status"] == "conflict" for d in preview["diff_events"]), preview
        r = client.post(
            "/api/imports/commit",
            json={
                "preview_token": preview["preview_token"],
                "pan_confirmations": {u["account_key"]: PAN for u in preview["unconfirmed_accounts"]},
                "conflict_resolutions": {
                    str(d["row_index"]): resolution
                    for d in preview["diff_events"]
                    if d["status"] == "conflict"
                },
            },
            headers=ORIGIN,
        )
        assert r.status_code == 400, (resolution, r.text)
        assert "scheme change" in r.text.lower()
        assert len([e for e in _events(client) if e.get("nps_scheme_change")]) == 2


def test_archive_exports_and_roundtrips_a_change_across_different_pans(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    t2 = _contribute(
        client,
        day="2025-04-10",
        qty="100",
        price="20",
        scheme_code="SM002003",
        name="Tier II E",
        tier="II",
    )
    r = _change(
        client,
        from_instrument_id=t2["instrument_id"],
        units_out="40",
        units_in="40",
        day="2026-01-10",
        to_scheme_code="SM001007",
        to_asset_class="C",
        to_tier="I",
    )
    assert r.status_code == 200, r.text
    inst_c = r.json()["to_instrument_id"]
    _nav(client, t2["instrument_id"])
    _nav(client, inst_c)
    conn = connect_rw(cfg.db_path)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Other', 0, '2026-01-01')",
            (OTHER_PAN,),
        )
        conn.execute(
            "UPDATE accounts SET owner_pan = ? WHERE kind = 'nps' AND institution = 'NPS Tier II'",
            (OTHER_PAN,),
        )
        conn.commit()
    finally:
        conn.close()
    archive = client.get("/api/export/ledger.zip")
    assert archive.status_code == 200, archive.text
    src = sorted(
        (h["ticker"], h["units"], h["cost_basis"], h["market_value"])
        for h in client.get("/api/holdings").json()
        if h["kind"] == "nps"
    )
    dst = _cfg(tmp_path, "dst")
    dst_client = _client(dst)
    r = dst_client.post(
        "/api/imports/preview",
        files={"file": ("ledger.zip", archive.content, "application/zip")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    prev = r.json()
    r = dst_client.post(
        "/api/imports/commit",
        json={"preview_token": prev["preview_token"], "pan_confirmations": {}},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    got = sorted(
        (h["ticker"], h["units"], h["cost_basis"], h["market_value"])
        for h in dst_client.get("/api/holdings").json()
        if h["kind"] == "nps"
    )
    assert got == src


def test_nav_lookup_endpoints_by_instrument_and_scheme_code(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _contribute(client, day="2025-04-10", qty="100", price="20")["instrument_id"]
    _nav(client, inst, price="25", day="2026-12-18")
    r = client.get(f"/api/nps/schemes/{inst}/nav?as_of=2026-12-18")
    assert r.status_code == 200, r.text
    assert r.json()["price"] == "25"
    assert r.json()["source"] == "manual"
    r = client.get("/api/nps/nav?scheme_code=sm001003&tier=I&as_of=2026-12-18")
    assert r.status_code == 200, r.text
    assert r.json()["instrument_id"] == inst
    assert r.json()["price"] == "25"
    r = client.get("/api/nps/nav?scheme_code=SM001003&tier=I&as_of=2026-12-17")
    assert r.status_code == 404
    r = client.get("/api/nps/nav?scheme_code=UNKNOWN&tier=I&as_of=2026-12-18")
    assert r.status_code == 404
    r = client.get(f"/api/nps/schemes/{inst}/nav?as_of=2026-12-20")
    assert r.status_code == 400


# ----------------------------------------------------------------------------------------------
# Reviewer table 1: rows used by a scheme change can be edited/deleted safely
# ----------------------------------------------------------------------------------------------


def test_row1_delete_used_contribution_leaves_unknown_cost_for_missing_units(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base(client)
    first = next(e for e in _events(client) if e["event_type"] == "BUY" and e["trade_date"] == "2025-04-10")
    r = client.patch(
        f"/api/events/{first['id']}",
        json={"employee_amount": "1200", "employer_amount": "600", "voluntary_amount": "200"},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    edited_id = r.json()["id"]
    r = client.request(
        "DELETE",
        f"/api/events/{edited_id}",
        json={"confirm_shortfall": True},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert inst_e not in h  # source has no units left
    assert h[inst_c]["units"] == "120.0000"
    assert h[inst_c]["market_value"] == "3000.00"
    # Only 50 of the 120 arrived units have a carried, known cost (50 @ 22 = 1100).
    assert Decimal(h[inst_c]["cost_known"] if "cost_known" in h[inst_c] else "0") in (0, False)
    assert h[inst_c]["cost_basis"] is None
    assert h[inst_c]["cost_unknown_units"] == "70.0000"
    lots = [lot for lot in client.get("/api/lots").json() if lot["instrument_id"] == inst_c]
    known_lots = [lot for lot in lots if lot["cost_known"]]
    assert len(known_lots) == 1
    assert Decimal(known_lots[0]["remaining_units"]) == Decimal("50")
    assert Decimal(known_lots[0]["remaining_cost"]) == Decimal("1100")


def test_row2_edit_used_contribution_amount_updates_carried_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base(client)
    first = next(e for e in _events(client) if e["event_type"] == "BUY" and e["trade_date"] == "2025-04-10")
    r = client.patch(
        f"/api/events/{first['id']}",
        json={"employee_amount": "1200", "employer_amount": "600", "voluntary_amount": "200"},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    r = client.patch(
        f"/api/events/{r.json()['id']}",
        json={
            "amount": "4000",
            "price": "40",
            "employee_amount": "2400",
            "employer_amount": "1200",
            "voluntary_amount": "400",
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert h[inst_e]["cost_basis"] == "660.00"  # 30 * 22
    assert h[inst_c]["cost_basis"] == "4440.00"  # 100 * 40 + 20 * 22
    assert Decimal(h[inst_e]["cost_basis"]) + Decimal(h[inst_c]["cost_basis"]) == Decimal("5100")


def test_row3_edit_used_contribution_units_updates_carried_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base(client)
    first = next(e for e in _events(client) if e["event_type"] == "BUY" and e["trade_date"] == "2025-04-10")
    r = client.patch(
        f"/api/events/{first['id']}",
        json={"employee_amount": "1200", "employer_amount": "600", "voluntary_amount": "200"},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    r = client.patch(
        f"/api/events/{r.json()['id']}",
        json={
            "quantity": "150",
            "amount": "3000",
            "employee_amount": "1800",
            "employer_amount": "900",
            "voluntary_amount": "300",
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert h[inst_e]["cost_basis"] == "1700.00"  # 30 * 20 + 50 * 22
    assert h[inst_c]["cost_basis"] == "2400.00"  # 120 * 20
    assert Decimal(h[inst_e]["cost_basis"]) + Decimal(h[inst_c]["cost_basis"]) == Decimal("4100")


def test_row4_undo_contributions_import_after_hand_change_has_unknown_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    res, _ = _csv_import(client, _csv_contributions())
    imported = res["import_file_id"]
    h = _holdings(client)
    inst_e = next(i for i, v in h.items() if v["ticker"] == "SM001003")
    r = _change(client, from_instrument_id=inst_e, units_out="120", units_in="120")
    assert r.status_code == 200, r.text
    inst_c = r.json()["to_instrument_id"]
    _nav(client, inst_e)
    _nav(client, inst_c)
    r = client.post(f"/api/imports/{imported}/reverse", json={}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert inst_e not in h
    assert h[inst_c]["units"] == "120.0000"
    assert h[inst_c]["market_value"] == "3000.00"
    assert h[inst_c]["cost_basis"] is None
    assert h[inst_c]["cost_unknown_units"] == "120.0000"
    # The scheme change rows remain as a pair, ready for the contribution to be entered again.
    change_rows = [e for e in _events(client) if e.get("nps_scheme_change")]
    assert len(change_rows) == 2


def test_row5_replace_contribution_import_updates_carried_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base(client)
    csv_text = (
        NPS_CSV_HEADER
        + "110000000041,,ABCDE1234F,nps,,,SBI NPS E I,BUY,2025-04-10,100,40,4000,0,SM001003,SBI Pension Funds,E,I\n"
    )
    res, body = _csv_import(client, csv_text, name="replace.csv", resolution="replace_existing")
    assert res["inserted_events"] == 1
    assert any(d["status"] == "conflict" for d in body["diff_events"])
    h = _holdings(client)
    assert h[inst_e]["cost_basis"] == "660.00"  # 30 * 22 left
    assert h[inst_c]["cost_basis"] == "4440.00"  # 100 * 40 + 20 * 22 moved
    assert Decimal(h[inst_e]["cost_basis"]) + Decimal(h[inst_c]["cost_basis"]) == Decimal("5100")


# ----------------------------------------------------------------------------------------------
# Reviewer table 2: backdated entries and deleting an earlier change
# ----------------------------------------------------------------------------------------------


def _base_60(client: TestClient) -> tuple[int, int]:
    first = _contribute(client, day="2025-04-10", qty="100", price="20")
    inst_e = first["instrument_id"]
    _contribute(client, day="2025-08-10", qty="50", price="22")
    r = _change(client, from_instrument_id=inst_e, units_out="60", units_in="60")
    assert r.status_code == 200, r.text
    inst_c = r.json()["to_instrument_id"]
    _nav(client, inst_e)
    _nav(client, inst_c)
    return inst_e, inst_c


def _total_cost(client: TestClient) -> Decimal:
    return sum(
        (Decimal(h["cost_basis"]) for h in _holdings(client).values() if h["cost_basis"] is not None),
        Decimal("0"),
    )


def test_table2_row1_add_older_contribution_updates_carried_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base_60(client)
    assert _total_cost(client) == Decimal("3100")
    _contribute(client, day="2025-01-05", qty="50", price="10")
    h = _holdings(client)
    assert h[inst_e]["cost_basis"] == "2900.00"
    assert h[inst_c]["cost_basis"] == "700.00"
    assert _total_cost(client) == Decimal("3600")


def test_table2_row2_change_date_of_older_contribution(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base_60(client)
    aug = next(e for e in _events(client) if e["event_type"] == "BUY" and e["trade_date"] == "2025-08-10")
    r = client.patch(f"/api/events/{aug['id']}", json={"trade_date": "2025-03-01"}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert h[inst_e]["cost_basis"] == "1800.00"
    assert h[inst_c]["cost_basis"] == "1300.00"
    assert _total_cost(client) == Decimal("3100")


def test_table2_row3_backdated_charge_keeps_total_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base_60(client)
    r = client.post(
        "/api/nps/charges",
        json={
            "pan": PAN,
            "pran": PRAN,
            "instrument_id": inst_e,
            "trade_date": "2025-05-01",
            "quantity": "10",
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert _total_cost(client).quantize(Decimal("0.01")) == Decimal("3100.00")
    assert Decimal(h[inst_c]["cost_basis"]).quantize(Decimal("0.01")) == Decimal("1333.33")
    assert Decimal(h[inst_e]["cost_basis"]).quantize(Decimal("0.01")) == Decimal("1766.67")


def test_table2_row4_add_second_earlier_change_conserves_cost(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, inst_c = _base_60(client)
    r = _change(
        client,
        from_instrument_id=inst_e,
        units_out="50",
        units_in="50",
        day="2025-09-01",
        to_scheme_code="SM001017",
    )
    assert r.status_code == 200, r.text
    inst_d = r.json()["to_instrument_id"]
    _nav(client, inst_d)
    h = _holdings(client)
    assert h[inst_e]["cost_basis"] == "880.00"
    assert h[inst_c]["cost_basis"] == "1220.00"
    assert h[inst_d]["cost_basis"] == "1000.00"
    assert _total_cost(client) == Decimal("3100")


def test_table2_row5_delete_earlier_change_recomputes_later_change(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _contribute(client, day="2025-04-10", qty="100", price="20")["instrument_id"]
    _contribute(client, day="2025-08-10", qty="50", price="22")
    jan = _change(client, from_instrument_id=inst, units_out="100", units_in="100", day="2026-01-10", to_scheme_code="SM001007")
    assert jan.status_code == 200, jan.text
    inst_b = jan.json()["to_instrument_id"]
    feb = _change(client, from_instrument_id=inst, units_out="50", units_in="50", day="2026-02-10", to_scheme_code="SM001008")
    assert feb.status_code == 200, feb.text
    inst_c = feb.json()["to_instrument_id"]
    for iid in (inst, inst_b, inst_c):
        _nav(client, iid)
    assert _total_cost(client) == Decimal("3100")
    jan_rows = [e for e in _events(client) if e.get("nps_change_id") == jan.json()["change_id"]]
    r = client.request("DELETE", f"/api/events/{jan_rows[0]['id']}", json={}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert h[inst]["cost_basis"] == "2100.00"  # 50 * 20 + 50 * 22
    assert h[inst_c]["cost_basis"] == "1000.00"  # 50 * 20
    assert _total_cost(client) == Decimal("3100")


def test_table2_row6_delete_first_of_two_same_day_changes(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst = _contribute(client, day="2025-04-10", qty="100", price="20")["instrument_id"]
    _contribute(client, day="2025-08-10", qty="50", price="22")
    first = _change(client, from_instrument_id=inst, units_out="80", units_in="80", day="2026-01-10", to_scheme_code="SM001007")
    assert first.status_code == 200, first.text
    inst_b = first.json()["to_instrument_id"]
    second = _change(client, from_instrument_id=inst, units_out="50", units_in="50", day="2026-01-10", to_scheme_code="SM001008")
    assert second.status_code == 200, second.text
    inst_c = second.json()["to_instrument_id"]
    for iid in (inst, inst_b, inst_c):
        _nav(client, iid)
    assert _total_cost(client) == Decimal("3100")
    first_rows = [e for e in _events(client) if e.get("nps_change_id") == first.json()["change_id"]]
    r = client.request("DELETE", f"/api/events/{first_rows[0]['id']}", json={}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    h = _holdings(client)
    assert h[inst]["cost_basis"] == "2100.00"  # 50 * 20 + 50 * 22
    assert h[inst_c]["cost_basis"] == "1000.00"  # 50 * 20
    assert _total_cost(client) == Decimal("3100")


# ----------------------------------------------------------------------------------------------
# Point 3 stories: odd NPS rows never block other imports or the archive
# ----------------------------------------------------------------------------------------------


def _fund_csv() -> bytes:
    return (
        b"account,pan,kind,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        b"510012341234,ABCDE1234F,mutual_fund,FOO1,Foo Fund One,BUY,2025-04-10,10,10,100,0\n"
    )


def test_point3_story1_odd_nps_shortfall_does_not_block_fund_import_or_archive(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    _contribute(client, day="2025-04-10", qty="100", price="20")
    sell = client.post(
        "/api/manual-events",
        json={
            "pan": PAN,
            "pran": PRAN,
            "nps_tier": "I",
            "kind": "nps",
            "scheme_code": "SM001003",
            "pension_fund_manager": "SBI Pension Funds",
            "asset_class": "E",
            "name": "SBI NPS E I",
            "event_type": "SELL",
            "trade_date": "2025-06-01",
            "quantity": "60",
            "price": "25",
            "amount": "1500",
            "confirm_shortfall": True,
        },
        headers=ORIGIN,
    )
    # SELL 60 after the contribution is valid; delete the contribution with confirm so the sale is short.
    assert sell.status_code == 200, sell.text
    contribution = next(e for e in _events(client) if e["event_type"] == "BUY")
    r = client.request(
        "DELETE",
        f"/api/events/{contribution['id']}",
        json={"confirm_shortfall": True},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    # A fund import does not touch the NPS row and must succeed.
    r = client.post(
        "/api/imports/preview",
        files={"file": ("fund.csv", _fund_csv(), "text/csv")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    r = client.post(
        "/api/imports/commit",
        json={
            "preview_token": body["preview_token"],
            "pan_confirmations": {u["account_key"]: PAN for u in body["unconfirmed_accounts"]},
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    assert any(h["kind"] == "mutual_fund" for h in client.get("/api/holdings").json())
    # The archive still exports and imports into an empty database.
    r = client.get("/api/export/ledger.zip")
    assert r.status_code == 200, r.text
    dst = _cfg(tmp_path, "dst")
    dst_client = _client(dst)
    r = dst_client.post(
        "/api/imports/preview",
        files={"file": ("ledger.zip", r.content, "application/zip")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    r = dst_client.post(
        "/api/imports/commit",
        json={
            "preview_token": body["preview_token"],
            "pan_confirmations": {u["account_key"]: PAN for u in body["unconfirmed_accounts"]},
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    assert any(h["kind"] == "mutual_fund" for h in dst_client.get("/api/holdings").json())


def test_point3_story2_reassign_pran_accounts_archive_roundtrip_and_fund_import(
    tmp_path: Path,
) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    t2 = _contribute(
        client,
        day="2025-04-10",
        qty="100",
        price="20",
        scheme_code="SM002003",
        asset_class="E",
        name="NPS Tier II E",
        tier="II",
    )
    r = _change(
        client,
        from_instrument_id=t2["instrument_id"],
        units_out="40",
        units_in="40",
        day="2026-01-10",
        to_scheme_code="SM001007",
        to_asset_class="C",
        to_tier="I",
    )
    assert r.status_code == 200, r.text
    inst_c = r.json()["to_instrument_id"]
    _nav(client, t2["instrument_id"])
    _nav(client, inst_c)
    summary = client.get("/api/nps/summary").json()
    accounts = {a["tier"]: a for a in summary["accounts"]}
    assert set(accounts) == {"I", "II"}
    assert all(a["owner_pan"] == PAN for a in accounts.values())
    new_pan = OTHER_PAN
    r = client.post(
        f"/api/settings/accounts/{accounts['II']['id']}/reassign-pan",
        json={"owner_pan": new_pan},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body.get("moved_account_ids", [])) == {accounts["I"]["id"], accounts["II"]["id"]}
    assert "PRAN" in (body.get("message") or "") or "all" in (body.get("message") or "").lower()
    summary = client.get("/api/nps/summary").json()
    assert all(a["owner_pan"] == new_pan for a in summary["accounts"])
    # Fund import still works while the change moves units across accounts now on different PANs.
    r = client.post(
        "/api/imports/preview",
        files={"file": ("fund.csv", _fund_csv(), "text/csv")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    body_prev = r.json()
    r = client.post(
        "/api/imports/commit",
        json={
            "preview_token": body_prev["preview_token"],
            "pan_confirmations": {u["account_key"]: PAN for u in body_prev["unconfirmed_accounts"]},
        },
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    # Archive export works and round-trips into an empty database with the same NPS figures.
    archive = client.get("/api/export/ledger.zip")
    assert archive.status_code == 200, archive.text
    dst = _cfg(tmp_path, "dst")
    dst_client = _client(dst)
    r = dst_client.post(
        "/api/imports/preview",
        files={"file": ("ledger.zip", archive.content, "application/zip")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    prev = r.json()
    r = dst_client.post(
        "/api/imports/commit",
        json={"preview_token": prev["preview_token"], "pan_confirmations": {}},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    src_holdings = sorted(
        (h["ticker"], h["units"], h["cost_basis"], h["market_value"])
        for h in client.get("/api/holdings").json()
        if h["kind"] == "nps"
    )
    dst_holdings = sorted(
        (h["ticker"], h["units"], h["cost_basis"], h["market_value"])
        for h in dst_client.get("/api/holdings").json()
        if h["kind"] == "nps"
    )
    assert dst_holdings == src_holdings


def test_half_a_change_still_refused_and_edit_leg_refused(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    inst_e, _inst_c = _base(client)
    change = [e for e in _events(client) if e.get("nps_scheme_change")]
    r = client.patch(
        f"/api/events/{change[0]['id']}",
        json={"quantity": "10"},
        headers=ORIGIN,
    )
    assert r.status_code == 400
    assert "delete the whole scheme change" in r.json()["detail"].lower()
    # CSV with one half refused.
    half = (
        NPS_CSV_HEADER
        + "110000000041,,ABCDE1234F,nps,,,E,TRANSFER_OUT,2026-02-10,10,0,0,0,SM001003,SBI Pension Funds,E,I\n"
    )
    r = client.post(
        "/api/imports/preview",
        files={"file": ("half.csv", half.encode(), "text/csv")},
        headers=ORIGIN,
    )
    assert r.status_code == 400, r.text
    assert "scheme change" in r.text.lower()


# ----------------------------------------------------------------------------------------------
# Property: cost follows the rows that exist now, through edits, deletes, undo and cycles
# ----------------------------------------------------------------------------------------------


def _independent_nps(cfg: Config) -> dict[int, list[dict[str, object]]]:
    """A small independent FIFO calculation from the currently active NPS rows."""
    from decimal import localcontext

    conn = connect_rw(cfg.db_path)
    try:
        raw_rows = conn.execute(
            """
            SELECT le.id, le.event_type, le.trade_date, le.quantity, le.amount, le.detail,
                   le.instrument_id
            FROM ledger_events le
            JOIN instruments i ON i.id = le.instrument_id
            WHERE i.kind = 'nps' AND le.event_type != 'REVERSAL'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            ORDER BY le.id ASC
            """
        ).fetchall()
    finally:
        conn.close()
    events = []
    for r in raw_rows:
        detail = __import__("json").loads(r["detail"] or "{}")
        events.append(
            {
                "id": int(r["id"]),
                "event_type": str(r["event_type"]),
                "day": date.fromisoformat(str(r["trade_date"])),
                "quantity": Decimal(str(r["quantity"])),
                "amount": Decimal(str(r["amount"])),
                "detail": detail,
                "instrument_id": int(r["instrument_id"]),
            }
        )
    lots: dict[int, list[dict[str, object]]] = {
        iid: [] for iid in {e["instrument_id"] for e in events}
    }

    def add_lots(iid: int, new_lots: list[dict[str, object]]) -> None:
        lots.setdefault(iid, []).extend(new_lots)
        lots[iid].sort(key=lambda lot: lot["queue_date"])  # stable for same-day slices

    by_day: dict[date, list[dict[str, object]]] = {}
    for ev in events:
        by_day.setdefault(ev["day"], []).append(ev)
    for day in sorted(by_day):
        day_events = sorted(by_day[day], key=lambda e: e["id"])
        done_changes: set[str] = set()
        for ev in day_events:
            detail = ev["detail"]
            if detail.get("nps_scheme_change"):
                cid = str(detail.get("change_id") or "")
                if cid in done_changes:
                    continue
                done_changes.add(cid)
                group = [e for e in events if str(e["detail"].get("change_id") or "") == cid]
                outs = [e for e in group if e["event_type"] == "TRANSFER_OUT"]
                ins = [e for e in group if e["event_type"] == "TRANSFER_IN"]
                if len(outs) != 1 or len(ins) != 1:
                    continue
                out_ev, in_ev = outs[0], ins[0]
                src_iid, dst_iid = int(out_ev["instrument_id"]), int(in_ev["instrument_id"])
                units_out = Decimal(out_ev["quantity"])
                units_in = Decimal(in_ev["quantity"])
                source_lots = lots.setdefault(src_iid, [])
                slices: list[dict[str, object]] = []
                need = units_out
                while need > 0 and source_lots:
                    lot = source_lots[0]
                    take = min(need, lot["units"])  # type: ignore[type-var]
                    if take >= lot["units"]:  # type: ignore[operator]
                        cost = lot["cost"]
                        known = lot["known"]
                        source_lots.pop(0)
                    else:
                        frac = take / lot["units"]  # type: ignore[operator]
                        cost = lot["cost"] * frac  # type: ignore[operator]
                        known = lot["known"]
                        lot["units"] = lot["units"] - take  # type: ignore[operator]
                        lot["cost"] = lot["cost"] - cost  # type: ignore[operator]
                    slices.append(
                        {
                            "units": take,
                            "cost": cost if known else Decimal("0"),
                            "known": bool(known),
                            "acq_date": lot["acq_date"],
                        }
                    )
                    need -= take
                new_lots: list[dict[str, object]] = []
                if not slices:
                    new_lots.append(
                        {
                            "units": units_in,
                            "cost": Decimal("0"),
                            "known": False,
                            "acq_date": day,
                            "queue_date": day,
                        }
                    )
                else:
                    consumed = sum((sl["units"] for sl in slices), Decimal("0"))
                    has_remainder = consumed < units_out
                    target_units: list[Decimal] = []
                    remaining = units_in
                    with localcontext() as ctx:
                        ctx.prec = 60
                        for idx, sl in enumerate(slices):
                            if has_remainder or idx < len(slices) - 1:
                                target = units_in * sl["units"] / units_out  # type: ignore[operator]
                            else:
                                target = remaining
                            target_units.append(target)
                            remaining -= target
                        if has_remainder and remaining > 0:
                            target_units.append(remaining)
                            remaining = Decimal("0")
                    if target_units and remaining != 0:
                        target_units[-1] += remaining
                    for idx, sl in enumerate(slices):
                        target = target_units[idx]
                        if target <= 0:
                            continue
                        new_lots.append(
                            {
                                "units": target,
                                "cost": sl["cost"],
                                "known": sl["known"],
                                "acq_date": sl["acq_date"],
                                "queue_date": day,
                            }
                        )
                    if len(target_units) > len(slices):
                        rem = target_units[len(slices)]
                        if rem > 0:
                            new_lots.append(
                                {
                                    "units": rem,
                                    "cost": Decimal("0"),
                                    "known": False,
                                    "acq_date": day,
                                    "queue_date": day,
                                }
                            )
                add_lots(dst_iid, new_lots)
            elif ev["event_type"] == "BUY":
                add_lots(
                    int(ev["instrument_id"]),
                    [
                        {
                            "units": Decimal(ev["quantity"]),
                            "cost": Decimal(ev["amount"]),
                            "known": True,
                            "acq_date": day,
                            "queue_date": day,
                        }
                    ],
                )
            elif detail.get("nps_charge"):
                source_lots = lots.setdefault(int(ev["instrument_id"]), [])
                need = Decimal(ev["quantity"])
                carry_cost = Decimal("0")
                while need > 0 and source_lots:
                    lot = source_lots[0]
                    take = min(need, lot["units"])  # type: ignore[type-var]
                    if take >= lot["units"]:  # type: ignore[operator]
                        carry_cost += lot["cost"]  # type: ignore[operator]
                        source_lots.pop(0)
                    else:
                        lot["units"] = lot["units"] - take  # type: ignore[operator]
                    need -= take
                if carry_cost != 0 and source_lots:
                    source_lots[0]["cost"] = source_lots[0]["cost"] + carry_cost  # type: ignore[operator]
    return {iid: [lot for lot in ls if lot["units"] > 0] for iid, ls in lots.items()}


def test_log_masks_pran_after_pran_is_even_when_unknown() -> None:
    unknown = "550000000066"
    rec = logging.LogRecord(
        "chavanni", logging.ERROR, __file__, 1, "PRAN is %s rejected", (unknown,), None
    )
    PanRedactingFilter().filter(rec)
    assert unknown not in rec.getMessage()
    assert "******0066" in rec.getMessage()


def _assert_matches_independent(client: TestClient, cfg: Config, step_log: list[str]) -> None:
    expected = _independent_nps(cfg)
    actual = {h["instrument_id"]: h for h in _holdings(client).values()}
    exp_total = Decimal("0")
    all_known = True
    for iid, lots in expected.items():
        units = sum((Decimal(lot["units"]) for lot in lots), Decimal("0"))  # type: ignore[arg-type]
        if units <= 0:
            continue
        assert iid in actual, (step_log, iid, expected)
        h = actual[iid]
        assert Decimal(h["units"]) == Decimal(f"{units:.4f}"), (step_log, iid, h, units)
        known = all(bool(lot["known"]) for lot in lots)
        if known:
            cost = sum((Decimal(lot["cost"]) for lot in lots), Decimal("0"))  # type: ignore[arg-type]
            exp_total += cost
            assert h["cost_basis"] == f"{cost:.2f}", (step_log, iid, h, cost)
        else:
            all_known = False
            assert h["cost_basis"] is None, (step_log, iid, h, lots)
            unknown_units = sum(
                (Decimal(lot["units"]) for lot in lots if not lot["known"]),  # type: ignore[arg-type]
                Decimal("0"),
            )
            assert h["cost_unknown_units"] == f"{unknown_units:.4f}", (
                step_log,
                iid,
                h,
                unknown_units,
            )
    exp_ids = {
        iid
        for iid, lots in expected.items()
        if sum((Decimal(lot["units"]) for lot in lots), Decimal("0")) > 0  # type: ignore[arg-type]
    }
    assert {iid for iid, h in actual.items() if Decimal(h["units"]) > 0} == exp_ids, (
        step_log,
        actual,
        expected,
    )
    if all_known and exp_total > 0:
        got_total = sum((Decimal(h["cost_basis"]) for h in actual.values()), Decimal("0"))
        assert abs(got_total - exp_total) <= Decimal("0.02"), (step_log, got_total, exp_total)


@pytest.mark.parametrize("seed", [1, 2])
def test_property_cost_follows_active_rows_through_random_nps_operations(
    tmp_path: Path, seed: int,
) -> None:
    rng = random.Random(seed)
    cfg = _cfg(tmp_path)
    client = _client(cfg)
    schemes = {
        "SM001003": ("E", "SBI Pension Funds", "SBI NPS E I"),
        "SM001004": ("C", "SBI Pension Funds", "SBI NPS C I"),
        "SM001005": ("G", "HDFC Pension Funds", "HDFC NPS G I"),
    }
    days = [date(2025, 1, 4) + timedelta(days=7 * i) for i in range(90)]
    rng.shuffle(days)
    scheme_ids: dict[str, int] = {}
    initial_days = [days.pop() for _ in range(3)]
    for code, (asset, manager, name), day in zip(
        schemes, schemes.values(), initial_days, strict=True
    ):
        r = _contribute(
            client,
            day=day.isoformat(),
            qty="20",
            price="10",
            scheme_code=code,
            asset_class=asset,
            name=name,
            manager=manager,
        )
        scheme_ids[code] = r["instrument_id"]
    imports: list[int] = []
    undone: set[int] = set()
    step_log: list[str] = []
    _assert_matches_independent(client, cfg, step_log)

    def next_day() -> str:
        return days.pop().isoformat()

    def active_nps_events() -> list[dict]:
        return [e for e in _events(client) if e.get("instrument_kind") == "nps"]

    for step in range(18):
        choices = ["contribute", "charge", "change", "edit", "delete"]
        if len(days) >= 2:
            choices += ["import_csv", "import_csv"]
        if imports and any(i not in undone for i in imports):
            choices += ["undo_import"]
        op = rng.choice(choices)
        if op == "contribute":
            code = rng.choice(list(schemes))
            asset, manager, name = schemes[code]
            qty = str(rng.randint(5, 40))
            price = str(rng.randint(10, 30))
            _contribute(
                client,
                day=next_day(),
                qty=qty,
                price=price,
                scheme_code=code,
                asset_class=asset,
                name=name,
                manager=manager,
            )
            step_log.append(f"{step} contribute {code} {qty}@{price}")
        elif op == "charge":
            code = rng.choice(list(schemes))
            iid = scheme_ids[code]
            qty = str(rng.randint(1, 15))
            r = client.post(
                "/api/nps/charges",
                json={
                    "pan": PAN,
                    "pran": PRAN,
                    "instrument_id": iid,
                    "trade_date": next_day(),
                    "quantity": qty,
                    "confirm_shortfall": True,
                },
                headers=ORIGIN,
            )
            assert r.status_code == 200, (step_log, r.text)
            step_log.append(f"{step} charge {code} {qty}")
        elif op == "change":
            src = rng.choice(list(schemes))
            dst = rng.choice([c for c in schemes if c != src])
            asset, manager, _name = schemes[dst]
            units_out = str(rng.randint(5, 40))
            units_in = str(rng.randint(5, 55))
            day = next_day()
            r = _change(
                client,
                from_instrument_id=scheme_ids[src],
                to_scheme_code=dst,
                to_asset_class=asset,
                to_manager=manager,
                day=day,
                units_out=units_out,
                units_in=units_in,
                confirm_shortfall=True,
            )
            assert r.status_code == 200, (step_log, r.text)
            scheme_ids[dst] = r.json()["to_instrument_id"]
            step_log.append(
                f"{step} change {src}->{dst} {units_out}->{units_in} on {day}"
            )
        elif op == "edit":
            buys = [e for e in active_nps_events() if e["event_type"] == "BUY"]
            if buys:
                ev = rng.choice(buys)
                qty = rng.randint(5, 40)
                price = rng.randint(10, 30)
                r = client.patch(
                    f"/api/events/{ev['id']}",
                    json={
                        "quantity": str(qty),
                        "price": str(price),
                        "amount": str(qty * price),
                        "confirm_shortfall": True,
                    },
                    headers=ORIGIN,
                )
                assert r.status_code == 200, (step_log, r.text)
                step_log.append(f"{step} edit {ev['id']} -> {qty}@{price}")
        elif op == "delete":
            candidates = [
                e
                for e in active_nps_events()
                if e["event_type"] in ("BUY", "TRANSFER_OUT", "TRANSFER_IN")
            ]
            if candidates:
                ev = rng.choice(candidates)
                r = client.request(
                    "DELETE",
                    f"/api/events/{ev['id']}",
                    json={"confirm_shortfall": True},
                    headers=ORIGIN,
                )
                assert r.status_code == 200, (step_log, r.text)
                step_log.append(f"{step} delete {ev['id']} {ev['event_type']}")
        elif op == "import_csv":
            code = rng.choice(list(schemes))
            asset, manager, name = schemes[code]
            rows = [NPS_CSV_HEADER]
            for _ in range(2):
                qty = rng.randint(5, 30)
                price = rng.randint(10, 30)
                rows.append(
                    f"110000000041,,ABCDE1234F,nps,,,{name},BUY,{next_day()},{qty},{price},{qty * price},0,"
                    f"{code},{manager},{asset},I\n"
                )
            res, _body = _csv_import(client, "".join(rows), name=f"prop{step}.csv")
            imports.append(int(res["import_file_id"]))
            step_log.append(f"{step} import {res['import_file_id']} {code}")
        elif op == "undo_import":
            available = [i for i in imports if i not in undone]
            if available:
                fid = rng.choice(available)
                r = client.post(f"/api/imports/{fid}/reverse", json={}, headers=ORIGIN)
                assert r.status_code == 200, (step_log, r.text)
                undone.add(fid)
                step_log.append(f"{step} undo import {fid}")
        _assert_matches_independent(client, cfg, step_log)
