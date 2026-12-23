"""Entering foreign-currency (RFC) fixed deposits: manual entry, files, edits and what is shown."""

from __future__ import annotations

import asyncio
import io
import zipfile
from decimal import Decimal

import pytest

from chavanni.core.analytics.income import compute_income, export_income_csv
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.parsers.standard_statement import parse_standard_statement_dict
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ingest.pipeline.reread import commit_reread_import, reread_import_preview
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger_export import export_ledger_archive
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.pack import build_tax_pack
from chavanni.mcp.server import create_mcp_server

from .test_manual_account_ownership import ORIGIN, PAN, chavanni, client_for, import_file, setup

HEADER = "account,pan,kind,name,event_type,trade_date,amount,currency,tt_buy_rate,fd_reference\n"
D = Decimal


def row(event_type, day, amount, currency="USD", tt="", name="RFC FD", reference="RFC-0001"):
    return ("Test Bank", PAN, "fixed_deposit", name, event_type, day, amount, currency, tt, reference)


def csv(*rows):
    return chavanni(*rows, header=HEADER)


def add_rate(conn, currency, day, price):
    with write_tx(conn):
        found = conn.execute("SELECT id FROM instruments WHERE ticker = ?", (f"{currency}INR",)).fetchone()
        rate_id = found["id"] if found else conn.execute(
            "INSERT INTO instruments (kind, name, currency, ticker) VALUES ('fx_rate', ?, 'INR', ?)",
            (currency, f"{currency}INR"),
        ).lastrowid
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'frankfurter_ecb', ?)",
            (rate_id, day, price),
        )


def post(client, **fields):
    body = {"pan": PAN, "kind": "fixed_deposit", "account_external_id": "Test Bank",
            "account_institution": "Test Bank", "name": "RFC FD", "trade_date": "2026-04-10", **fields}
    return client.post("/api/manual-events", json=body, headers=ORIGIN)


def income(conn, fy="2026-27"):
    return compute_income(load_ledger(conn), fy)


def test_rupee_dedup_keys_are_unchanged():
    data = (
        "account,pan,kind,name,event_type,trade_date,amount,fd_reference\n"
        f"Test Bank,{PAN},fixed_deposit,Rupee FD,CONTRIBUTION,2026-04-10,100000.00,FD-0001\n"
        f"Test Bank,{PAN},fixed_deposit,Unnumbered FD,CONTRIBUTION,2026-04-10,5000,\n"
    ).encode()
    assert [e.dedup_key for e in parse_chavanni_csv(data).events] == [
        "06dba69b224514348d409c870ae3698c", "c83afc43f99e96ad5449ca250e552324",
    ]


def test_manual_entry_keeps_the_deposit_currency_and_bank_rate(tmp_path):
    cfg, conn = setup(tmp_path)
    add_rate(conn, "USD", "2026-04-01", "80")
    with conn, client_for(cfg, conn) as client:
        first = post(client, event_type="CONTRIBUTION", amount="1000", fd_currency="usd")
        assert first.status_code == 200, first.text
        instrument_id = first.json()["instrument_id"]
        oman = post(client, event_type="CONTRIBUTION", amount="10.125", fd_currency="OMR", name="Oman FD")
        assert oman.status_code == 200, oman.text

        refused = post(client, event_type="CONTRIBUTION", amount="1", fd_currency="EUR")
        assert refused.status_code == 400 and "held in USD" in refused.text
        by_id = post(client, event_type="CONTRIBUTION", amount="1", fd_currency="INR",
                     fd_instrument_id=instrument_id)
        assert by_id.status_code == 400 and "held in USD" in by_id.text
        assert post(client, event_type="CONTRIBUTION", amount="1", tt_buy_rate="82").status_code == 400
        assert post(client, kind="ppf", event_type="CONTRIBUTION", amount="1",
                    fd_currency="USD").status_code == 400
        assert post(client, event_type="INTEREST", amount="1", name="Rupee FD",
                    tt_buy_rate="82").status_code == 400

        interest = post(client, event_type="INTEREST", amount="10", trade_date="2026-05-10",
                        tt_buy_rate="82.5")
        assert interest.status_code == 200, interest.text
        assert interest.json()["instrument_id"] == instrument_id
        rows = conn.execute("SELECT instrument_id, currency FROM ledger_events").fetchall()
        assert sorted(r["currency"] for r in rows) == ["OMR", "USD", "USD"]

        detail = client.get(f"/api/holdings/{instrument_id}").json()
        holding = detail["holding"]
        assert (holding["native_currency"], holding["native_balance"]) == ("USD", "1010.00")
        assert (holding["fx_rate"], holding["fx_rate_source"]) == ("80.0000", "ECB")
        assert D(holding["market_value"]) == 80800  # the bank rate is for tax only
        (top,) = [h for h in client.get("/api/overview").json()["top_holdings"] if h["native_currency"]]
        assert (top["native_balance"], top["fx_rate"], top["fx_rate_date"], top["fx_rate_source"]) == (
            "1010.00", "80.0000", "2026-04-01", "ECB")
        (deposit,) = detail["fixed_deposits"]
        assert (deposit["currency"], deposit["balance"], deposit["balance_inr"]) == ("USD", "1010.00", "80800.00")
        event = next(e for e in detail["events"] if e["event_type"] == "INTEREST")
        assert (event["currency"], event["tt_buy_rate"]) == ("USD", "82.5")

        (entry,) = client.get("/api/income?fy=2026-27").json()["events"]
        assert (entry["amount"], entry["native_amount"], entry["fx_rate"], entry["fx_rate_source"]) == (
            "825.00", "10.00", "82.5000", "Bank rate")
        assert entry["rule_ids"] == ["rfc_interest_taxable_ror"] and entry["rule_status"] == "not_verified"
        assert ",USD,10.00,82.5000,Bank rate" in export_income_csv(income(conn))

        path = f"/api/events/{event['id']}"
        same = client.patch(path, json={"tt_buy_rate": "82.50"}, headers=ORIGIN)
        assert same.json()["id"] == event["id"]
        edited = client.patch(path, json={"amount": "12"}, headers=ORIGIN).json()
        assert (edited["currency"], edited["tt_buy_rate"], edited["amount"]) == ("USD", "82.5", "12.00")
        cleared = client.patch(f"/api/events/{edited['id']}", json={"tt_buy_rate": ""}, headers=ORIGIN).json()
        assert cleared["tt_buy_rate"] is None and cleared["currency"] == "USD"
        assert income(conn).events[0].amount == 960
        contribution = next(e for e in detail["events"] if e["event_type"] == "CONTRIBUTION")
        assert client.patch(f"/api/events/{contribution['id']}", json={"tt_buy_rate": "81"},
                            headers=ORIGIN).status_code == 400
    conn.close()


def test_unrated_income_is_unknown_and_withdrawal_adds_a_note(tmp_path):
    cfg, conn = setup(tmp_path)
    with conn, client_for(cfg, conn) as client:
        import_file(conn, cfg, csv(row("CONTRIBUTION", "2026-04-10", "1000"), row("INTEREST", "2026-05-10", "10"),
                                   row("WITHDRAWAL", "2026-06-10", "100")), "usd.csv", pan=PAN)
        (entry,) = client.get("/api/income?fy=2026-27").json()["events"]
        assert entry["amount"] is None and entry["fx_rate"] is None and entry["native_amount"] == "10.00"
        report = income(conn)
        assert [n.section for n in report.rule_notes] == ["Exchange gain"]
        ledger = load_ledger(conn)
        pack = build_tax_pack(ledger=ledger, gains=realized_gains(ledger, "2026-27", pan=PAN),
                              income=compute_income(ledger, "2026-27", pan=PAN))
        with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as zf:
            text = next(zf.read(n).decode("utf-8-sig") for n in zf.namelist() if n.endswith("interest.csv"))
        assert "Currency,Native Amount,Exchange Rate (INR),Rate Source" in text
        assert ",USD,10.00,unknown," in text and "exchange gain or loss" in text
    payload = asyncio.run(create_mcp_server(cfg).call_tool("get_income_summary", {"fy": "2026-27"}))
    (mcp_event,) = payload.structured_content["events"]
    assert mcp_event["amount"] is None and mcp_event["native_currency"] == "USD"
    conn.close()


def test_csv_mixed_currencies_dedup_conflict_archive_and_reread(tmp_path):
    cfg, conn = setup(tmp_path / "source")
    add_rate(conn, "USD", "2026-04-01", "80")
    rupee = row("CONTRIBUTION", "2026-04-10", "5000", "", name="Rupee FD", reference="FD-0001")
    usd = row("CONTRIBUTION", "2026-04-10", "1500")
    interest = row("INTEREST", "2026-05-10", "10", tt="83.25")
    snap = row("VALUATION", "2026-04-10", "250.5", "KWD", name="Gulf FD", reference="GULF-1")
    raw = csv(rupee, usd, interest, snap)
    with conn, client_for(cfg, conn) as client:
        _, imported = import_file(conn, cfg, raw, "mixed.csv", pan=PAN)
        assert imported.inserted_events == 4
        stored = {(r["name"], r["currency"]) for r in conn.execute(
            "SELECT i.name, e.currency FROM ledger_events e JOIN instruments i ON i.id = e.instrument_id")}
        assert stored == {("Rupee FD", "INR"), ("RFC FD", "USD"), ("Gulf FD", "KWD")}
        assert preview_import(conn, raw + b"\n", "again.csv").duplicate_count == 4

        changed = preview_import(conn, csv(row("CONTRIBUTION", "2026-04-10", "1600")), "changed.csv")
        assert changed.conflict_count == 1 and "USD 1,500.00" in changed.diff_events[0].reason
        with pytest.raises(IngestionError, match="held in USD"):
            preview_import(conn, csv(row("INTEREST", "2026-06-10", "5", "")), "inr.csv")
        with pytest.raises(IngestionError, match="cannot mix"):
            parse_chavanni_csv(csv(usd, row("INTEREST", "2026-05-10", "10", "EUR")))

        (kwd,) = [h for h in client.get("/api/holdings").json() if h["name"] == "Gulf FD"]
        assert (kwd["native_balance"], kwd["market_value"]) == ("250.500", None)

        reread, reread_raw, context = reread_import_preview(conn, cfg, imported.import_file_id)
        commit_reread_import(conn, cfg, reread, reread_raw, context)
        assert income(conn).events[0].amount == D("832.50")
        current = conn.execute("SELECT id FROM import_files WHERE status = 'committed'").fetchone()["id"]
        archive = export_ledger_archive(conn)
        reverse_import(conn, current)
        assert client.get("/api/holdings").json() == []
    holdings = asyncio.run(create_mcp_server(cfg).call_tool("get_holdings", {})).structured_content["result"]
    assert holdings == []
    conn.close()

    cfg, conn = setup(tmp_path / "restored")
    with conn:
        commit_import(conn, cfg, preview_import(conn, archive, "archive.zip"), archive)
        assert income(conn).events[0].amount == D("832.50")
    result = asyncio.run(create_mcp_server(cfg).call_tool("get_holdings", {})).structured_content["result"]
    fd = next(h for h in result if h["name"] == "RFC FD")
    assert (fd["fd_currency"], fd["fd_native_balance"], fd["fd_balance_inr"], fd["fd_fx_rate"],
            fd["fd_fx_rate_date"], fd["fd_fx_rate_source"]) == (
        "USD", "1510.00", "120800.00", "80.0000", "2026-04-01", "ECB")
    events = asyncio.run(create_mcp_server(cfg).call_tool("list_events", {})).structured_content["result"]
    assert {(e["currency"], e["tt_buy_rate"]) for e in events if e["event_type"] == "INTEREST"} == {("USD", "83.25")}
    conn.close()


@pytest.mark.parametrize(("fields", "match"), [
    ({"kind": "equity", "currency": "USD"}, "Only a fixed deposit"),
    ({"currency": "XYZ"}, "Use one of these currencies"),
    ({"currency": "INR", "tt_buy_rate": "80"}, "bank rate"),
    ({"event_type": "CONTRIBUTION", "tt_buy_rate": "80"}, "bank rate"),
    ({"tt_buy_rate": "0"}, "greater than zero"),
])
def test_statement_rows_refuse_misplaced_currency_fields(fields, match):
    event = {"account": "Test Bank", "pan": PAN, "kind": "fixed_deposit", "name": "RFC FD",
             "event_type": "INTEREST", "trade_date": "2026-04-10", "amount": "10", "currency": "USD", **fields}
    with pytest.raises(IngestionError, match=match):
        parse_standard_statement_dict({"format": "statement-v1", "events": [event]})
