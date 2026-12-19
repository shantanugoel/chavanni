"""Small points from issue #138 comment 7875306190 (except same-day lot order).

All PANs, names and statements are made up.
"""

from __future__ import annotations

import io
import sys
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

import test_issue33_full_backup as fb
import test_issue37_import_guidance as ig
from ca_world import PAN_B, World
from chavanni.cli.main import main as cli_main
from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.amfi import parse_nav_all, sync_amfi_nav
from chavanni.core.feeds.nse_bhavcopy import parse_bhavcopy_csv, sync_nse_bhavcopy
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.jobs import run_job
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.ledger.mutations import remove_instrument_events
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.rules import rules_for
from chavanni.web.app import _single_web_process_lock

PAN = ig.PAN
D = Decimal
TODAY = date(2026, 12, 20)
ORIGIN = {"Origin": "https://localhost"}
PASS = "a long test passphrase 33"


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    data = tmp_path / "data"
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(data))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg_dir))
    cfg = Config.load(data_dir=data, config_dir=cfg_dir)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    return cfg


# ----------------------------------------------------------------------------------------------
# Entry form: per-kind event types and VALUATION accepted by the server
# ----------------------------------------------------------------------------------------------


def test_manual_form_server_accepts_stated_balance_withdrawal_and_transfers(tmp_path: Path) -> None:
    cfg, conn = ig.setup(tmp_path)
    with ig.client_for(cfg, conn) as client:
        base = {
            "pan": PAN,
            "account_institution": "Manual",
            "account_external_id": "MAN-1",
            "name": "EPF Account",
            "quantity": "1",
            "price": "1",
            "fees": "0",
        }
        for kind, ev_type, amount in (
            ("epf", "VALUATION", "2000000"),
            ("ppf", "VALUATION", "500000"),
            ("custom", "VALUATION", "100000"),
            ("epf", "WITHDRAWAL", "500"),
            ("ppf", "WITHDRAWAL", "500"),
            ("epf", "TRANSFER_IN", "500"),
            ("ppf", "TRANSFER_OUT", "500"),
            ("equity", "TRANSFER_IN", "500"),
        ):
            body = {
                **base,
                "kind": kind,
                "name": f"{kind} {ev_type}",
                "event_type": ev_type,
                "trade_date": "2024-04-10",
                "amount": amount,
            }
            if ev_type in ("TRANSFER_IN", "TRANSFER_OUT"):
                body["quantity"] = amount
                body["price"] = "1"
            r = client.post("/api/manual-events", json=body, headers=ORIGIN)
            assert r.status_code == 200, (kind, ev_type, r.text)
        bad = client.post(
            "/api/manual-events",
            json={
                **base,
                "kind": "equity",
                "name": "Share",
                "event_type": "VALUATION",
                "trade_date": "2024-04-10",
                "amount": "100",
            },
            headers=ORIGIN,
        )
        assert bad.status_code == 400
        assert "VALUATION" in bad.json()["detail"]
    conn.close()


def test_event_edit_accepts_valuation_type(tmp_path: Path) -> None:
    cfg, conn = ig.setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Me', 1, '2026-01-01')",
            (PAN,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
            "VALUES ('fixed_income', 'EPFO', 'P1', ?, '2026-01-01')",
            (PAN,),
        ).lastrowid
        inst = conn.execute(
            "INSERT INTO instruments (kind, name) VALUES ('ppf', 'PPF')"
        ).lastrowid
        ev = conn.execute(
            "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
            "quantity, price, amount, fees, source_kind, dedup_key, detail, created_at) "
            "VALUES ('VALUATION', ?, ?, '2025-03-31', '1', '1000', '1000', '0', 'manual', "
            "'v1', '{}', '2026-01-01')",
            (acc, inst),
        ).lastrowid
    with ig.client_for(cfg, conn) as client:
        r = client.patch(f"/api/events/{ev}", json={"amount": "1500"}, headers=ORIGIN)
        assert r.status_code == 200, r.text
    conn.close()


# ----------------------------------------------------------------------------------------------
# EPF/PPF withdrawal larger than the balance: warning, Data Health item, not silent
# ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["epf", "ppf"])
def test_withdrawal_larger_than_balance_warns_even_when_holding_is_gone(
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
            "INSERT INTO instruments (kind, name) VALUES (?, 'Fund')", (kind,)
        ).lastrowid
        rows = [
            ("CONTRIBUTION", "2024-04-10", "1000"),
            ("WITHDRAWAL", "2025-06-01", "1500"),
        ]
        for n, (et, day, amt) in enumerate(rows):
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
                "quantity, price, amount, fees, source_kind, dedup_key, detail, created_at) "
                "VALUES (?, ?, ?, ?, '1', ?, ?, '0', 'manual', ?, '{}', '2026-01-01')",
                (et, acc, inst, day, amt, amt, f"w{n}"),
            )
    with ig.client_for(cfg, conn) as client:
        events = client.get("/api/events?limit=100").json()
        withdrawal = next(e for e in events if e["event_type"] == "WITHDRAWAL")
        codes = [
            r["code"] for r in withdrawal["quality"]["reasons"]
        ]
        assert "provident_invested_unknown" in codes
        assert "edit_event=" in (withdrawal["quality"].get("link_path") or "")
        dh = client.get("/api/data-health").json()
        item = next(
            i for i in dh["items"]
            if i.get("code") == "provident_invested_unknown"
            and i.get("instrument_id") == inst
        )
        assert "balance" in (item.get("detail") or item.get("explanation") or "").lower()
        r = client.post(
            "/api/manual-events",
            json={
                "pan": PAN,
                "kind": kind,
                "name": "Fund",
                "event_type": "CONTRIBUTION",
                "trade_date": "2025-07-01",
                "quantity": "1",
                "price": "1",
                "amount": "1000",
                "fees": "0",
            },
            headers=ORIGIN,
        )
        assert r.status_code == 200, r.text
        dh2 = client.get("/api/data-health").json()
        assert any(
            i.get("code") == "provident_invested_unknown"
            and i.get("instrument_id") == inst
            for i in dh2["items"]
        )
    conn.close()


# ----------------------------------------------------------------------------------------------
# Remove holding without ignore: re-import same file brings it back
# ----------------------------------------------------------------------------------------------


def test_removed_holding_without_ignore_comes_back_on_reimport(tmp_path: Path) -> None:
    cfg, conn = ig.setup(tmp_path)
    raw = (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
        f"ACC-1,{PAN},equity,INE002A01018,RELIANCE,Reliance,BUY,2025-04-10,1,100,100,0\n"
    ).encode()
    prev = preview_import(conn, raw, "hold.csv")
    commit_import(
        conn, cfg, prev, raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
    )
    inst = int(conn.execute("SELECT id FROM instruments WHERE isin = 'INE002A01018'").fetchone()["id"])
    remove_instrument_events(conn, inst, ignore_future_imports=False)
    assert int(
        conn.execute(
            "SELECT COUNT(*) FROM ledger_events le WHERE le.event_type != 'REVERSAL' "
            "AND NOT EXISTS (SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' "
            "AND r.related_event_id = le.id)"
        ).fetchone()[0]
    ) == 0
    prev2 = preview_import(conn, raw, "hold.csv")
    assert prev2.duplicate_count == 0 and prev2.new_count == 1
    res2 = commit_import(
        conn, cfg, prev2, raw,
        pan_confirmations={u.account_key: PAN for u in prev2.unconfirmed_accounts},
    )
    assert res2.inserted_events == 1
    ledger = load_ledger(conn, as_of=TODAY)
    lots = [lot for lot in replay_lots(ledger).open_lots if lot.instrument_id == inst]
    assert sum(lot.remaining_units for lot in lots) == D("1")
    conn.close()


# ----------------------------------------------------------------------------------------------
# Price feeds: bad HTML/empty file fails, future dates refused, exponent refused
# ----------------------------------------------------------------------------------------------


def test_sync_nav_with_html_or_no_rows_is_recorded_failed(tmp_path: Path, monkeypatch) -> None:
    cfg, conn = ig.setup(tmp_path)
    html = "<html><body>Under maintenance</body></html>"
    with pytest.raises(ValueError):
        sync_amfi_nav(conn, raw_text=html)
    assert conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 0
    monkeypatch.setattr(
        "chavanni.core.jobs.sync_amfi_nav",
        lambda _conn: sync_amfi_nav(_conn, raw_text=html),
    )
    with pytest.raises(ValueError):
        run_job(cfg, "sync-nav")
    row = conn.execute(
        "SELECT status FROM job_runs WHERE job_name = 'sync-nav' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row is not None and row["status"] == "failed"
    conn.close()


def test_nav_future_date_and_exponent_are_not_stored(tmp_path: Path) -> None:
    cfg, conn = ig.setup(tmp_path)
    future_nav = (
        "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)\n"
        "PPFAS Mutual Fund\n"
        "122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;85.1234;18-Dec-2027\n"
    )
    with pytest.raises(ValueError):
        sync_amfi_nav(conn, raw_text=future_nav)
    assert conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 0
    exponent_nav = (
        "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)\n"
        "PPFAS Mutual Fund\n"
        "122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;1e5;15-Dec-2026\n"
    )
    assert parse_nav_all(exponent_nav) == []
    with pytest.raises(ValueError):
        sync_amfi_nav(conn, raw_text=exponent_nav)
    conn.close()


def test_bhavcopy_future_date_and_exponent_are_not_stored(tmp_path: Path) -> None:
    cfg, conn = ig.setup(tmp_path)
    header = (
        "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,ClsPric,PrvsClsgPric\n"
    )
    future = (
        header
        + "2027-12-18,2027-12-18,CM,NSE,STK,1333,INE040A01034,HDFCBANK,EQ,1792.40,1780.10\n"
    )

    def z(txt: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("BhavCopy_NSE_CM_0_0_0_20271218_F_0000.csv", txt)
        return buf.getvalue()

    with pytest.raises(ValueError):
        sync_nse_bhavcopy(conn, zip_bytes=z(future))
    assert conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 0
    assert parse_bhavcopy_csv(
        header
        + "2026-12-15,2026-12-15,CM,NSE,STK,1333,INE040A01034,HDFCBANK,EQ,1e5,1780.10\n"
    ) == []
    conn.close()


def test_cli_run_sync_nav_http_error_has_no_traceback(tmp_path: Path, monkeypatch, capsys) -> None:
    cfg = _env(tmp_path, monkeypatch)
    request = httpx.Request("GET", "https://example.invalid/NAVAll.txt")
    response = httpx.Response(500, request=request)

    def boom(_conn):
        raise httpx.HTTPStatusError("Server error 500", request=request, response=response)

    monkeypatch.setattr("chavanni.core.jobs.sync_amfi_nav", boom)
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["run", "sync-nav"])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err and "Error:" in err
    conn = connect_rw(cfg.db_path)
    try:
        row = conn.execute(
            "SELECT status FROM job_runs WHERE job_name = 'sync-nav' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row["status"] == "failed"
    finally:
        conn.close()


# ----------------------------------------------------------------------------------------------
# Command line small points
# ----------------------------------------------------------------------------------------------


def test_secret_set_no_input_and_empty_name_are_clean_errors(
    tmp_path, monkeypatch, capsys
) -> None:
    cfg = _env(tmp_path, monkeypatch)

    def eof(_prompt=""):
        raise EOFError

    monkeypatch.setattr("getpass.getpass", eof)
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["secret", "set", "cas_password"])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err and "No secret value" in err
    with pytest.raises(SystemExit) as excinfo2:
        cli_main(["secret", "set", ""])
    assert excinfo2.value.code == 1
    assert "empty" in capsys.readouterr().err.lower()
    conn = connect_rw(cfg.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM secrets").fetchone()[0] == 0
    finally:
        conn.close()


def test_export_openapi_directory_and_bad_folder_are_clean_errors(
    tmp_path, monkeypatch, capsys
) -> None:
    _env(tmp_path, monkeypatch)
    folder = tmp_path / "existing-folder"
    folder.mkdir()
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["export-openapi", "--output", str(folder)])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err and "folder" in err.lower()
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder")
    with pytest.raises(SystemExit) as excinfo2:
        cli_main(["export-openapi", "--output", str(blocker / "openapi.json")])
    assert excinfo2.value.code == 1
    err2 = capsys.readouterr().err
    assert "Traceback" not in err2 and "Could not write" in err2


def test_second_web_process_has_clean_message_not_traceback(
    tmp_path, monkeypatch, capsys
) -> None:
    cfg = _env(tmp_path, monkeypatch)
    with _single_web_process_lock(cfg):
        with pytest.raises(SystemExit) as excinfo:
            cli_main(["web", "--port", "8799"])
        assert excinfo.value.code == 1
        captured = capsys.readouterr()
        assert "Traceback" not in captured.err
        assert "already using this data folder" in captured.err


def test_cli_port_and_poll_seconds_validation(tmp_path, monkeypatch, capsys) -> None:
    _env(tmp_path, monkeypatch)
    for argv in (
        ["web", "--port", "99999"],
        ["web", "--port", "0"],
        ["scheduler", "--poll-seconds", "-1"],
        ["scheduler", "--poll-seconds", "nan"],
        ["scheduler", "--poll-seconds", "inf"],
    ):
        with pytest.raises(SystemExit) as excinfo:
            cli_main(argv)
        assert excinfo.value.code != 0
        err = capsys.readouterr().err
        assert "Traceback" not in err
        assert "port" in err.lower() or "poll-seconds" in err.lower()


def test_mcp_token_revoke_missing_exits_nonzero(tmp_path, monkeypatch, capsys) -> None:
    _env(tmp_path, monkeypatch)
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["mcp-token", "revoke", "77"])
    assert excinfo.value.code == 1
    assert "not found" in capsys.readouterr().err


def test_backup_encrypted_refuses_existing_file_without_overwrite(
    tmp_path, monkeypatch, capsys
) -> None:
    src_cfg, backup = fb._made_backup(tmp_path)
    before = backup.read_bytes()
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(src_cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(src_cfg.config_dir))
    monkeypatch.setattr(sys, "stdin", io.StringIO(PASS + "\n"))
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["backup-encrypted", str(backup)])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "--overwrite" in err and backup.read_bytes() == before
    monkeypatch.setattr(sys, "stdin", io.StringIO(PASS + "\n"))
    cli_main(["backup-encrypted", str(backup), "--overwrite"])
    out = capsys.readouterr().out
    assert "Wrote encrypted full backup" in out
    assert backup.read_bytes() != before


def test_cli_import_include_conflicts_says_force_reparse(
    tmp_path, monkeypatch, capsys
) -> None:
    _env(tmp_path, monkeypatch)
    csv_path = tmp_path / "one.csv"
    csv_path.write_bytes(
        (
            "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees\n"
            f"ACC-1,{PAN},equity,INE002A01018,RELIANCE,Reliance,BUY,2025-04-10,1,100,100,0\n"
        ).encode()
    )
    cli_main(["import", str(csv_path), "--commit", "--pan", PAN])
    capsys.readouterr()
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["import", str(csv_path), "--commit", "--include-conflicts", "--pan", PAN])
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "--force-reparse" in err
    cli_main(
        ["import", str(csv_path), "--commit", "--include-conflicts", "--force-reparse", "--pan", PAN]
    )
    assert "Committed import" in capsys.readouterr().out


# ----------------------------------------------------------------------------------------------
# Gift rule and clubbing note; own-account moves still cite the own-account rule
# ----------------------------------------------------------------------------------------------


def test_transfer_from_another_person_cites_gift_rule_and_clubbing_note(tmp_path: Path) -> None:
    w = World(tmp_path)
    try:
        inst = w.instrument()
        w.event(
            w.acc_b, inst, "TRANSFER_IN", "2025-06-10", "10", "0",
            detail={"cost_known": False, "acquired_known": False},
        )
        w.sell(w.acc_b, inst, "2025-07-01", "10", "6000")
        ledger = load_ledger(w.conn, as_of=TODAY)
        rep = realized_gains(ledger, "2025-26", PAN_B)
        (row,) = rep.incomplete_rows
        assert "gift_or_inheritance" in row.rule_ids
        assert "own_account_transfer" not in row.rule_ids
        text = " ".join(row.assumptions).lower()
        assert "clubbing" in text and "check" in text
        assert any(
            "clubbing" in r.sentence.lower() for r in rules_for(["gift_or_inheritance"])
        )
        docs = Path("docs/tax-rules.md").read_text(encoding="utf-8").lower()
        assert "clubbing" in docs and "does not work out clubbing" in docs
    finally:
        w.conn.close()
