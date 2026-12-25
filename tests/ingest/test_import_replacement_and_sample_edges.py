"""Import replacement, sample mode and provident balance edges. All PANs, names and statements are made up."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

import tests.ingest.test_account_ownership as t150
import tests.ingest.test_import_guidance as ig
import tests.ingest.test_import_undo_origins as undo
import tests.portfolio.test_nps_undo_and_costs as nps
from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.data_mode import (
    SAMPLE_MARKER_CONTENT,
    SAMPLE_MARKER_FILENAME,
    DataModeError,
    ensure_sample_database,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import preview_import, reverse_import
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.tax.gains import realized_gains
from tests.support.corporate_action_world import PAN_A, World

PAN = ig.PAN
D = Decimal


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


# 7. A leftover marker temp file from an interrupted sample start is recognised as the app's own.
def test_sample_mode_rebuilds_over_an_own_leftover_marker_temp(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    sample_dir = cfg.data_dir / "sample"
    sample_dir.mkdir(parents=True)
    leftover = sample_dir / f".{SAMPLE_MARKER_FILENAME}.12345.67890.tmp"
    leftover.write_text(SAMPLE_MARKER_CONTENT, encoding="ascii")

    rebuilt = ensure_sample_database(cfg, fresh=True)
    assert rebuilt.db_path.is_file()
    assert (sample_dir / SAMPLE_MARKER_FILENAME).is_file()
    assert not leftover.exists()


def test_sample_mode_refuses_a_folder_with_any_other_file_and_leaves_it_alone(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    sample_dir = cfg.data_dir / "sample"
    sample_dir.mkdir(parents=True)
    leftover = sample_dir / f".{SAMPLE_MARKER_FILENAME}.1.2.tmp"
    leftover.write_text(SAMPLE_MARKER_CONTENT, encoding="ascii")
    stranger = sample_dir / "keep-me.txt"
    stranger.write_text("not the app's file", encoding="utf-8")

    with pytest.raises(DataModeError, match="no Chavanni sample marker"):
        ensure_sample_database(cfg, fresh=True)
    assert stranger.read_text(encoding="utf-8") == "not the app's file"
    assert leftover.exists()  # nothing was deleted from a refused folder


# 8 (server answer). Picking another person's PAN for a real account number names that account.
def test_preview_owner_conflict_error_names_the_account_card(tmp_path: Path) -> None:
    cfg, conn = t150.setup(tmp_path)
    number = "1208160012345678"
    t150.import_file(
        conn,
        cfg,
        t150.chavanni(t150.equity_row(number, t150.PAN, "10", "2026-04-10")),
        "a.csv",
    )
    raw = t150.chavanni(t150.equity_row(number, t150.OTHER_PAN, "4", "2026-04-11"))
    with t150.client_for(cfg, conn) as client:
        first = client.post(
            "/api/imports/preview",
            files={"file": ("b.csv", raw, "text/csv")},
            headers=t150.ORIGIN,
        )
        assert first.status_code == 200, first.text
        (acc,) = first.json()["unconfirmed_accounts"]
        assert acc["owner_conflict"] is True
        key = acc["account_key"]

        refused = client.post(
            "/api/imports/preview",
            files={"file": ("b.csv", raw, "text/csv")},
            data={"pan_confirmations": json.dumps({key: t150.OTHER_PAN})},
            headers=t150.ORIGIN,
        )
        assert refused.status_code == 400, refused.text
        detail = refused.json()["detail"]
        assert isinstance(detail, dict)
        assert detail["code"] == "owner_conflict"
        assert detail["account_key"] == key
        assert "belongs to PAN" in detail["message"]
        assert t150.PAN not in detail["message"]
    conn.close()


# 10. EPF or PPF with unknown invested is included in XIRR and its fix is interest/balance.
@pytest.mark.parametrize("kind", ["epf", "ppf"])
def test_provident_unknown_invested_overview_and_data_health_advice(
    tmp_path: Path, kind: str
) -> None:
    cfg, conn = ig.setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Me', 1, '2026-01-01')",
            (PAN,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES (?, 'Made up', 'P1', ?, '2026-01-01')",
            (kind, PAN),
        ).lastrowid
        inst = conn.execute(
            "INSERT INTO instruments (kind, name, metadata) VALUES (?, 'Fund', '{}')",
            (kind,),
        ).lastrowid
        rows = (
            ("CONTRIBUTION", "2024-04-10", "100"),
            ("VALUATION", "2025-03-31", "200"),
            ("WITHDRAWAL", "2025-06-01", "60"),
        )
        for n, (event_type, day, amount) in enumerate(rows):
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
                "quantity, price, amount, fees, source_kind, dedup_key, detail, created_at) "
                "VALUES (?, ?, ?, ?, '1', ?, ?, '0', 'manual', ?, '{}', '2026-01-01')",
                (event_type, acc, inst, day, amount, amount, f"k{n}"),
            )
    with ig.client_for(cfg, conn) as client:
        h = next(x for x in client.get("/api/holdings").json() if x["instrument_id"] == inst)
        assert h["cost_basis"] is None and h["cost_known"] is False
        assert "provident_invested_unknown" in h["quality_reasons"]

        ov = client.get("/api/overview").json()
        assert ov["xirr_excluded_count"] == 1
        assert ov["xirr_pct"] is None
        assert (
            "1 holding with an unknown cost is left out of invested, gain and XIRR."
            in ov["lead_sentence"]
        )

        dh = client.get("/api/data-health").json()
        items = [i for i in dh["items"] if i.get("instrument_id") == inst]
        assert items, dh["items"]
        item = items[0]
        assert item["code"] == "provident_invested_unknown"
        assert item["link_label"] != "Enter cost & date"
        text = f"{item['explanation']} {item['detail'] or ''}".lower()
        assert "missing interest" in text
        assert "stated balance" in text
    conn.close()


# 12. The 31-Jan-2018 value label does not depend on sale order when value equals cost.
def _grandfather_world(root: Path, *, reverse_sales: bool) -> list:
    w = World(root)
    try:
        inst = w.instrument(isin="INE000A01011", name="Grandfather Ltd")
        w.buy(w.acc_a, inst, "2016-02-10", "201", "20102.01")
        w.action(inst, "SPLIT", "2017-06-01", "2", "1")
        with write_tx(w.conn):
            w.conn.execute(
                "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '50.005', 'test')",
                (inst,),
            )
        sales = [
            ("2", "122.00"),
            ("1", "60.00"),
            ("1", "60.00"),
            ("1", "60.00"),
            ("1", "60.00"),
            ("1", "60.00"),
        ]
        if reverse_sales:
            sales = list(reversed(sales))
        for qty, amount in sales:
            w.sell(w.acc_a, inst, "2025-06-10", qty, amount)
        ledger = load_ledger(w.conn, as_of=date(2026, 12, 10))
        return list(realized_gains(ledger, "2025-26", PAN_A).rows)
    finally:
        w.conn.close()


def test_grandfathering_label_ignores_rounding_noise_and_sale_order(tmp_path: Path) -> None:
    forward = _grandfather_world(tmp_path / "forward", reverse_sales=False)
    backward = _grandfather_world(tmp_path / "backward", reverse_sales=True)
    assert len(forward) == len(backward) == 6
    # Every row's grandfathered flag matches whether 31-Jan-2018 FMV actually raised its cost.
    assert all(row.grandfathered == (row.cost_of_acquisition > row.actual_cost) for row in forward)
    assert all(row.grandfathered == (row.cost_of_acquisition > row.actual_cost) for row in backward)
    key = lambda row: (  # noqa: E731
        row.units,
        row.sale_consideration,
        row.cost_of_acquisition,
        row.gain,
        row.grandfathered,
    )
    assert sorted(map(key, forward)) == sorted(map(key, backward))
    # Total actual cost across all 7 sold shares (402 shares for ₹20,102.01) is exact ₹350.04, never inflated.
    assert sum((row.actual_cost for row in forward), Decimal("0")) == Decimal("350.04")
    assert sum((row.actual_cost for row in backward), Decimal("0")) == Decimal("350.04")


# 13. Replacing two scheme changes with equal "out" rows on one day replaces both old changes.
def test_replace_two_scheme_changes_with_equal_out_rows_works(tmp_path: Path) -> None:
    client = nps._client(nps._cfg(tmp_path))
    nps._contribute(client, day="2025-01-11", qty="500", price="20")
    header = nps.NPS_CSV_HEADER.rstrip("\n") + ",change_id\n"

    def row(kind: str, code: str, asset: str, qty: str, change_id: str) -> str:
        base = nps._csv_row(
            scheme_code=code,
            name=f"SBI NPS Scheme {asset} Tier I",
            manager="SBI Pension Funds",
            asset_class=asset,
            event_type=kind,
            day="2025-09-01",
            qty=qty,
            price="0",
            amount="0",
        )
        return base.rstrip("\n") + f",{change_id}\n"

    first = (
        header
        + row("TRANSFER_OUT", "SM001003", "E", "50", "ch1")
        + row("TRANSFER_IN", "SM001004", "C", "60", "ch1")
        + row("TRANSFER_OUT", "SM001003", "E", "50", "ch2")
        + row("TRANSFER_IN", "SM001005", "G", "70", "ch2")
    )
    nps._csv_import(client, first, "first.csv")

    second = (
        header
        + row("TRANSFER_OUT", "SM001003", "E", "49", "ch1")
        + row("TRANSFER_IN", "SM001004", "C", "59", "ch1")
        + row("TRANSFER_OUT", "SM001003", "E", "49", "ch2")
        + row("TRANSFER_IN", "SM001005", "G", "69", "ch2")
    )
    r = client.post(
        "/api/imports/preview",
        files={"file": ("second.csv", second.encode(), "text/csv")},
        headers=nps.ORIGIN,
    )
    assert r.status_code == 200, r.text
    preview = r.json()
    conflicts = [d for d in preview["diff_events"] if d["status"] == "conflict"]
    assert len(conflicts) == 4, preview["diff_events"]
    done = client.post(
        "/api/imports/commit",
        json={
            "preview_token": preview["preview_token"],
            "pan_confirmations": {u["account_key"]: nps.PAN for u in preview["unconfirmed_accounts"]},
            "conflict_resolutions": {
                str(d["row_index"]): "replace_existing" for d in conflicts
            },
        },
        headers=nps.ORIGIN,
    )
    assert done.status_code == 200, done.text
    active = [e for e in nps._events(client) if e.get("nps_scheme_change")]
    assert len(active) == 4, active
    assert sorted(e["quantity"] for e in active if e["event_type"] == "TRANSFER_OUT") == [
        "49.0000",
        "49.0000",
    ]
    assert sorted(e["quantity"] for e in active if e["event_type"] == "TRANSFER_IN") == [
        "59.0000",
        "69.0000",
    ]
    by_id = {e["id"]: e for e in active}
    partners: dict[str, list[dict]] = {}
    for e in active:
        partners.setdefault(str(e.get("nps_change_id")), []).append(e)
    assert len(partners) == 2 and all(len(v) == 2 for v in partners.values())
    for pair in partners.values():
        assert {p["event_type"] for p in pair} == {"TRANSFER_OUT", "TRANSFER_IN"}
    assert all(e["id"] in by_id for e in active)


@pytest.mark.parametrize("correction", ["units", "amounts", "extra_debit"])
def test_replace_group_uses_all_partners_when_both_debits_clash(
    tmp_path: Path, correction: str
) -> None:
    client = nps._client(nps._cfg(tmp_path))
    nps._contribute(client, day="2025-01-11", qty="500", price="20")
    nps._contribute(
        client, day="2025-01-11", qty="500", price="10", scheme_code="SM001004",
        asset_class="C", name="SBI NPS Scheme C Tier I",
    )
    header = nps.NPS_CSV_HEADER.rstrip("\n") + ",change_id,change_amount\n"

    def change(cid: str, dest: str, units: str, *, fix: str = "") -> str:
        sources = [("SM001003", "E", "1000"), ("SM001004", "C", "500")]
        if fix == "amounts":
            sources = [("SM001003", "E", "500"), ("SM001004", "C", "1000")]
        if fix == "extra_debit":
            sources.append(("SM001007", "C", "100"))
        rows = []
        total = str(sum(D(amount) for _, _, amount in sources))
        for code, asset, amount in [*sources, (dest, "G", total)]:
            kind = "TRANSFER_IN" if code == dest else "TRANSFER_OUT"
            row = nps._csv_row(
                scheme_code=code, name=f"SBI NPS Scheme {asset} Tier I",
                manager="SBI Pension Funds", asset_class=asset, event_type=kind,
                day="2025-09-01", qty=units, price="0", amount="0",
            )
            rows.append(row.rstrip("\n") + f",{cid},{amount}\n")
        return "".join(rows)

    original = header + change("first", "SM001005", "50") + change("second", "SM001006", "50")
    nps._csv_import(client, original, "original.csv")
    before = {e["id"] for e in nps._events(client) if e.get("nps_change_id") == "first"}
    assert len(before) == 3
    if correction == "extra_debit":
        nps._contribute(
            client, day="2025-01-11", qty="500", price="2", scheme_code="SM001007",
            asset_class="C", name="SBI NPS Scheme C Tier I",
        )
    # Only the destination identifies the old group. The new ID gives no hint.
    units = "49" if correction == "units" else "50"
    revised = header + change("revised", "SM001006", units, fix=correction)
    _, preview = nps._csv_import(
        client, revised, "revised.csv", resolution="replace_existing",
    )
    assert sum(d["status"] == "conflict" for d in preview["diff_events"]) == 3
    active = [e for e in nps._events(client) if e.get("nps_scheme_change")]
    count = 4 if correction == "extra_debit" else 3
    assert len(active) == 3 + count
    assert {e["id"] for e in active if e["nps_change_id"] == "first"} == before
    assert [e["quantity"] for e in active if e["nps_change_id"] == "revised"] == [
        f"{units}.0000"
    ] * count


def test_changed_debit_date_cannot_replace_smaller_change_with_same_credit(tmp_path: Path) -> None:
    client = nps._client(nps._cfg(tmp_path))
    nps._contribute(client, day="2025-01-11", qty="500", price="20")
    nps._contribute(
        client, day="2025-01-11", qty="500", price="10", scheme_code="SM001004",
        asset_class="C", name="SBI NPS Scheme C Tier I",
    )
    header = nps.NPS_CSV_HEADER.rstrip("\n") + ",change_id,change_amount\n"

    def change(cid: str, *, pair: bool = False, day: str = "2025-09-01") -> str:
        rows = [
            ("SM001003", "E", "TRANSFER_OUT", "50", "1000"),
            ("SM001005", "G", "TRANSFER_IN", "100" if pair else "150", "1000" if pair else "1500"),
        ]
        if not pair:
            rows.append(("SM001004", "C", "TRANSFER_OUT", "50", "500"))
        text = ""
        for code, asset, kind, qty, amount in rows:
            row = nps._csv_row(
                scheme_code=code, name=f"SBI NPS Scheme {asset} Tier I",
                manager="SBI Pension Funds", asset_class=asset, event_type=kind,
                day=day if asset == "C" else "2025-09-01", qty=qty, price="0", amount="0",
            )
            text += row.rstrip("\n") + f",{cid},{amount}\n"
        return text

    nps._csv_import(client, header + change("a", pair=True) + change("b"), "original.csv")
    before = {e["id"] for e in nps._events(client) if e.get("nps_scheme_change")}
    revised = header + change("b2", day="2025-08-30")
    preview = client.post(
        "/api/imports/preview", files={"file": ("revised.csv", revised.encode(), "text/csv")},
        headers=nps.ORIGIN,
    ).json()
    done = client.post(
        "/api/imports/commit",
        json={
            "preview_token": preview["preview_token"],
            "pan_confirmations": {u["account_key"]: nps.PAN for u in preview["unconfirmed_accounts"]},
            "conflict_resolutions": {
                str(d["row_index"]): "replace_existing"
                for d in preview["diff_events"] if d["status"] == "conflict"
            },
        },
        headers=nps.ORIGIN,
    )
    assert done.status_code == 400, done.text
    assert "scheme change" in done.json()["detail"].lower()
    assert {e["id"] for e in nps._events(client) if e.get("nps_scheme_change")} == before


def test_replace_on_share_rows_takes_only_the_old_row_the_preview_names(tmp_path: Path) -> None:
    """Each new row names its own old row (issue #187), and replacement touches only those."""
    cfg, conn = undo._setup_ledger(tmp_path)
    old = (
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n"
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,5,1700.00,\n"
    )
    new = (
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,4,1600.00,\n"
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,6,1600.00,\n"
    )
    undo._import(conn, cfg, undo.tradebook(old), "old.csv")
    named = [
        diff.conflicting_event_id
        for diff in preview_import(conn, undo.tradebook(new), "new.csv").diff_events
    ]
    assert len(named) == 2 and len(set(named)) == 2
    new_id = undo._import(conn, cfg, undo.tradebook(new), "new.csv", resolution="replace_existing")
    held = [int(Decimal(r["quantity"])) for r in undo._active(conn, undo.INFY)]
    assert sorted(held) == [4, 6]
    reverse_import(conn, new_id)
    held = [int(Decimal(r["quantity"])) for r in undo._active(conn, undo.INFY)]
    assert sorted(held) == [5, 10]
    conn.close()
