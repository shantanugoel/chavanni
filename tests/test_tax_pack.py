"""The year-end tax pack (issue #39).

All PANs, names and statements here are made up (the repo's allow-listed sample PANs).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.analytics.income import compute_income
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import indian_fy, load_ledger
from chavanni.core.secrets import mask_pan
from chavanni.core.seed_demo import seed_demo_data
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.pack import (
    PACK_FILES,
    build_tax_pack,
    tax_pack_filename,
)
from chavanni.core.tax.rules import RULES_DISCLAIMER
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from test_tax_cases import (
    _case_fys,
    _plain_unit,
    _section,
    fixture_files,
    load_case,
    load_case_file,
)

FIXED = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
PAN_A = "ABCDE1234F"
PAN_B = "FGHIJ5678K"


@pytest.fixture(autouse=True)
def _pin_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: FIXED)


def _csv_parts(text: str) -> tuple[list[str], list[dict[str, str]]]:
    rows = list(csv.reader(io.StringIO(text)))
    header = rows[0]
    data = [
        dict(zip(header, row, strict=True))
        for row in rows[1:]
        if row and not row[0].startswith("#")
    ]
    return header, data


def _totals(text: str) -> dict[str, dict[str, str]]:
    _header, rows = _csv_parts(text)
    return {row["Figure"]: row for row in rows if row.get("Figure")}


def _open_zip(data: bytes) -> zipfile.ZipFile:
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert set(zf.namelist()) == set(PACK_FILES)
    assert all(name.isascii() for name in zf.namelist())
    return zf


def _check_common_files(zf: zipfile.ZipFile, *, incomplete: bool) -> None:
    for name in PACK_FILES:
        text = zf.read(name).decode("utf-8")
        lines = text.rstrip("\n").splitlines()
        if name.endswith(".csv"):
            assert lines[-1] == f"# {RULES_DISCLAIMER}", (name, lines[-2:])
            assert lines[-2].startswith("# Status:")
            assert ("Incomplete" in lines[-2]) == incomplete, (name, lines[-2])
            assert "# Unverified rules this file relies on:" in text, name
        else:
            assert RULES_DISCLAIMER in text
            assert "<script" not in text.lower()
            assert "http://" not in text and "https://" not in text
            assert "<link" not in text.lower()
            assert "Incomplete" in text if incomplete else "Complete" in text


def _pack_for_loaded(loaded, fy: str, pan: str):
    gains = realized_gains(loaded.ledger, fy, pan, replay=loaded.replay)
    income = compute_income(loaded.ledger, fy, pan=pan, replay=loaded.replay)
    return build_tax_pack(ledger=loaded.ledger, gains=gains, income=income)


def _pack_for_case(path: Path, tmp_path: Path):
    case = load_case_file(path)
    return case, load_case(case, tmp_path / path.stem)


# ----------------------------------------------------------------------------------------------
# Totals match the Tax page API for every demo PAN and every year with data
# ----------------------------------------------------------------------------------------------


def test_pack_totals_match_tax_api_for_all_demo_pans_and_all_years_with_data(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    session = create_session(conn, scope="full")
    event_dates = [
        str(r["trade_date"])
        for r in conn.execute(
            "SELECT trade_date FROM ledger_events WHERE event_type != 'REVERSAL'"
        )
    ]
    conn.close()
    data_fys = sorted(
        {indian_fy(date.fromisoformat(d)) for d in event_dates},
        reverse=True,
    )
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), session.session_id)
    meta = client.get("/api/meta").json()
    pans = {p["pan"]: p for p in meta["pans"]}
    assert set(pans) == {PAN_A, PAN_B}
    # Every year with data that the Tax page can pick.
    years = [fy for fy in data_fys if fy in meta["available_fys"]]
    assert years and "2026-27" in years

    for pan, pan_info in pans.items():
        for fy in years:
            pid = pan_info["pan_id"]
            gains_resp = client.get(f"/api/gains?fy={fy}&pan_id={pid}")
            income_resp = client.get(f"/api/income?fy={fy}&pan_id={pid}")
            pack_resp = client.get(f"/api/tax-pack.zip?fy={fy}&pan_id={pid}")
            assert gains_resp.status_code == 200, gains_resp.text
            assert income_resp.status_code == 200, income_resp.text
            assert pack_resp.status_code == 200, pack_resp.text
            assert pack_resp.headers["content-type"].startswith("application/zip")
            assert pack_resp.headers["cache-control"] == "no-store"
            disp = pack_resp.headers["content-disposition"]
            assert disp.startswith('attachment; filename="chavanni-tax-pack-')
            assert pan not in disp
            assert pan[-4:] in disp
            assert disp.isascii()

            gains = gains_resp.json()
            income = income_resp.json()
            zf = _open_zip(pack_resp.content)
            incomplete = not gains["tax_pack_complete"]
            _check_common_files(zf, incomplete=incomplete)
            summary = zf.read("summary.html").decode("utf-8")
            assert mask_pan(pan) in summary
            assert pan not in summary
            assert "FY " + fy in summary
            assert "2026-12-18 11:30:00 IST" in summary
            assert gains["tax_pack_missing_count"] > 0 if incomplete else gains["tax_pack_missing_count"] == 0
            # Every printed page/section carries the status line.
            for chunk in summary.split('<section class="sheet">')[1:]:
                assert ("Incomplete" in chunk) if incomplete else ("Complete" in chunk)

            totals = _totals(zf.read("tax_totals.csv").decode("utf-8"))
            expected_pairs = {
                "stcg_111a_gain": gains["stcg_111a_gain"],
                "stcg_slab_gain": gains["stcg_slab_gain"],
                "ltcg_112a_gain": gains["ltcg_112a_gain"],
                "ltcg_112_gain": gains["ltcg_112_gain"],
                "exempt_gain": gains["exempt_gain"],
                "ltcg_112a_exemption_limit": gains["ltcg_112a_exemption_limit"],
                "ltcg_112a_exemption_used": gains["ltcg_112a_exemption_used"],
                "ltcg_112a_exemption_left": gains["ltcg_112a_exemption_left"],
                "ltcg_112a_taxable": gains["ltcg_112a_taxable"],
                "ltcg_112a_headroom": gains["ltcg_112a_headroom"],
                "estimated_stcg_111a_tax": gains["estimated_stcg_111a_tax"],
                "estimated_ltcg_112a_tax": gains["estimated_ltcg_112a_tax"],
                "estimated_ltcg_112_tax": gains["estimated_ltcg_112_tax"],
                "estimated_total_tax": gains["estimated_total_tax"],
                "speculative_gain": gains["speculative_gain"],
                "total_income": income["total_income"],
                "taxable_dividend": income["taxable_dividend"],
                "exempt_dividend": income["exempt_dividend"],
                "total_dividend": income["total_dividend"],
                "taxable_interest": income["taxable_interest"],
                "exempt_interest": income["exempt_interest"],
                "gross_interest": income["gross_interest"],
                "unknown_interest": income["unknown_interest"],
                "dividend_115bbda_taxable": income["dividend_115bbda_taxable"],
                "epf_taxable_interest": income["epf_taxable_interest"],
                "epf_exempt_interest": income["epf_exempt_interest"],
                "epf_unknown_interest": income["epf_unknown_interest"],
                "sgb_interest": income["sgb_interest"],
                "ppf_interest": income["ppf_interest"],
                "other_interest": income["other_interest"],
            }
            for figure, api_value in expected_pairs.items():
                cell = totals[figure]["Amount"]
                assert cell == ("unknown" if api_value is None else api_value), (
                    pan,
                    fy,
                    figure,
                    cell,
                    api_value,
                )
            count_pairs = {
                "speculative_rows_count": gains["speculative_rows_count"],
                "excluded_sales_count": gains["excluded_sales_count"],
                "guessed_class_count": gains["guessed_class_count"],
            }
            for figure, api_value in count_pairs.items():
                assert totals[figure]["Count"] == str(api_value), (pan, fy, figure)
            # Every total the Tax page computes is in the pack's own report object (no double sum).
            assert Decimal(gains["estimated_total_tax"]) == (
                Decimal(gains["estimated_stcg_111a_tax"])
                + Decimal(gains["estimated_ltcg_112a_tax"])
                + Decimal(gains["estimated_ltcg_112_tax"])
            )

            # Period rows match the API.
            _h, quarters = _csv_parts(zf.read("dividends_by_quarter.csv").decode("utf-8"))
            quarter_totals = {
                q["Quarter"].split()[0]: q for q in quarters if q["Row Type"] == "quarter_total"
            }
            for q in income["dividend_quarters"]:
                row = quarter_totals[q["quarter"]]
                assert row["Taxable Dividends"] == q["taxable_dividend"]
                assert row["Exempt Dividends"] == q["exempt_dividend"]
                assert row["Total Dividends"] == q["total_dividend"]
                assert row["Period Start"] == q["start_date"]
                assert row["Period End"] == q["end_date"]
            assert "Calendar quarters" in zf.read("dividends_by_quarter.csv").decode("utf-8")

            # Per-sale rows match the API rows, including provenance columns.
            _h, cap = _csv_parts(zf.read("capital_gains.csv").decode("utf-8"))
            api_rows = {
                (str(r["sell_event_id"]), str(r["lot_id"])): r for r in gains["rows"]
            }
            assert len(cap) == len(gains["rows"])
            for row in cap:
                api_row = api_rows[(row["Sell Event ID"], row["Lot ID"])]
                assert row["Gain"] == api_row["gain"]
                assert row["Cost of Acquisition"] == api_row["cost_of_acquisition"]
                assert row["Sale Consideration"] == api_row["sale_consideration"]
                assert Decimal(row["Units"]) == Decimal(api_row["units"])
                assert row["Cost Source"] == api_row["cost_source"]
                assert row["Rule Version"] == api_row["rule_version"]
                assert row["Assumptions"] == " | ".join(api_row["assumptions"])
                assert row["Rule IDs"] == "; ".join(api_row["rule_ids"])
                assert row["Rule Evidence"] == (api_row["rule_evidence"] or "")

            _h, left = _csv_parts(zf.read("sales_left_out.csv").decode("utf-8"))
            api_left = gains["incomplete_rows"]
            assert len(left) == len(api_left)
            for row, api_row in zip(left, api_left, strict=True):
                assert row["Sell Event ID"] == str(api_row["sell_event_id"])
                assert row["Instrument"] == api_row["instrument_name"]
                assert row["Status"] == {
                    "needs_earlier_purchase": "Needs earlier purchase",
                    "needs_sale_price": "Needs sale price",
                    "needs_cost": "Needs cost",
                    "needs_purchase_date": "Needs purchase date",
                    "needs_cost_and_purchase_date": "Needs cost and purchase date",
                    "needs_sgb_details": "Needs SGB details",
                    "needs_sgb_details_and_cost": "Needs cost and SGB details",
                    "nps_tax_unsupported": "NPS tax not supported",
                }.get(api_row["status"], api_row["status"])
                assert row["Gain"] == "unknown"
                assert row["Cost Source"] == api_row["cost_source"]

            _h, spec = _csv_parts(zf.read("same_day_trades.csv").decode("utf-8"))
            assert len(spec) == len(gains["speculative_rows"])
            for row, api_row in zip(spec, gains["speculative_rows"], strict=True):
                assert row["Sell Event ID"] == str(api_row["sell_event_id"])
                assert row["Gain"] == api_row["gain"]

            _h, income_rows = _csv_parts(zf.read("other_income.csv").decode("utf-8"))
            events = {row["Event ID"]: row for row in income_rows if row["Row Type"] == "event"}
            assert set(events) == {str(e["event_id"]) for e in income["events"]}
            for api_event in income["events"]:
                row = events[str(api_event["event_id"])]
                assert row["Amount"] == api_event["amount"]
                assert row["Taxable Amount"] == (
                    "unknown" if api_event["taxable_amount"] is None else api_event["taxable_amount"]
                )
                assert row["Exempt Amount"] == (
                    "unknown" if api_event["exempt_amount"] is None else api_event["exempt_amount"]
                )
                assert row["Rule Version"] == api_event["rule_version"]
                assert row["Cost Source"] == "not applicable (income)"
                assert row["Assumptions"] == " | ".join(api_event["assumptions"])


# ----------------------------------------------------------------------------------------------
# The 33 agreed examples: pack rows and totals match their expected figures
# ----------------------------------------------------------------------------------------------


_TOTAL_MAP = {
    "ltcg_112a": "ltcg_112a_gain",
    "stcg_111a": "stcg_111a_gain",
    "ltcg_112": "ltcg_112_gain",
    "slab_gains": "stcg_slab_gain",
    "speculative": "speculative_gain",
    "exemption_used": "ltcg_112a_exemption_used",
    "exemption_left": "ltcg_112a_exemption_left",
    "estimated_tax": "estimated_total_tax",
    "exempt_dividend": "exempt_dividend",
    "taxable_dividend": "taxable_dividend",
    "epf_taxable_interest": "epf_taxable_interest",
    "epf_exempt_interest": "epf_exempt_interest",
}


def _assert_expected_totals(
    pack_totals: dict[str, dict[str, str]],
    expected: dict[str, object],
    where: str,
) -> None:
    for key, expected_value in expected.items():
        if key not in _TOTAL_MAP:
            continue
        figure = _TOTAL_MAP[key]
        row = pack_totals[figure]
        assert row["Amount"] == expected_value, (where, key, row, expected_value)


def test_pack_matches_the_33_tax_examples(tmp_path: Path) -> None:
    files = fixture_files()
    assert len(files) == 33
    for path in files:
        case, loaded = _pack_for_case(path, tmp_path)
        try:
            fys = _case_fys(case)
            people = [str(p["pan"]).upper() for p in case["inputs"]["people"]]
            packs: dict[tuple[str, str], dict[str, dict[str, str]]] = {}
            zf_by_key: dict[tuple[str, str], zipfile.ZipFile] = {}
            for fy in fys:
                for pan in people:
                    result = _pack_for_loaded(loaded, fy, pan)
                    zf = _open_zip(result.zip_bytes)
                    zf_by_key[(pan, fy)] = zf
                    _check_common_files(zf, incomplete=not result.complete)
                    packs[(pan, fy)] = _totals(zf.read("tax_totals.csv").decode("utf-8"))

                    # Expected rows for this PAN/FY, matched by sale transaction and units.
                    expected_rows = case.get("expected", {}).get("rows", [])
                    event_account_pan = {
                        ev.id: loaded.ledger.accounts[ev.account_id].owner_pan
                        for ev in loaded.ledger.events
                    }
                    expected_for_fy = [
                        r
                        for r in expected_rows
                        if event_account_pan.get(loaded.tx_to_event[str(r["sale"])]) == pan
                    ]
                    # Rows belong to the case's financial year(s); compare on the first FY only
                    # when the fixture spans several years with income-only expectations.
                    if len(fys) > 1 and fy != fys[0] and case["inputs"].get("transactions"):
                        expected_for_fy = []
                    realized = _csv_parts(zf.read("capital_gains.csv").decode("utf-8"))[1]
                    speculative = _csv_parts(zf.read("same_day_trades.csv").decode("utf-8"))[1]
                    left_out = _csv_parts(zf.read("sales_left_out.csv").decode("utf-8"))[1]
                    for expected_row in expected_for_fy:
                        sale_id = loaded.tx_to_event[str(expected_row["sale"])]
                        units = _plain_unit(Decimal(str(expected_row["units"])))
                        candidates: list[dict[str, str]] = []
                        if expected_row["term"] == "SPECULATIVE":
                            candidates = [
                                r
                                for r in speculative
                                if r["Sell Event ID"] == str(sale_id)
                                and _plain_unit(Decimal(r["Units"])) == units
                            ]
                        elif expected_row.get("gain") is None:
                            candidates = [
                                r
                                for r in left_out
                                if r["Sell Event ID"] == str(sale_id)
                                and _plain_unit(Decimal(r["Units"])) == units
                            ]
                        else:
                            candidates = [
                                r
                                for r in realized
                                if r["Sell Event ID"] == str(sale_id)
                                and _plain_unit(Decimal(r["Units"])) == units
                            ]
                        assert candidates, (case["id"], fy, pan, expected_row)
                        row = candidates[0]
                        if expected_row["term"] == "SPECULATIVE":
                            net_sale = Decimal(row["Sale Amount"]) - Decimal(row["Sale Fees"])
                            assert net_sale == Decimal(str(expected_row["sale_amount"]))
                            assert row["Gain"] == expected_row["gain"]
                        elif expected_row.get("gain") is None:
                            assert row["Gain"] == "unknown"
                            assert row["Term"] == (
                                "unknown" if expected_row["term"] == "UNKNOWN" else expected_row["term"]
                            )
                            assert row["Sale Consideration"] == (
                                "unknown" if expected_row.get("sale_amount") is None else expected_row["sale_amount"]
                            ) or (
                                expected_row.get("sale_amount") is not None
                                and Decimal(row["Sale Consideration"]) - Decimal(row["Transfer Expenses"])
                                == Decimal(str(expected_row["sale_amount"]))
                            )
                            assert row["Actual Cost"] == (
                                "unknown" if expected_row.get("cost") is None else expected_row["cost"]
                            )
                            assert row["Acquisition Date"] == (
                                "unknown" if expected_row.get("acquired") is None else expected_row["acquired"]
                            )
                        else:
                            assert row["Term"] == expected_row["term"]
                            assert _section(row["Section"]) == _section(expected_row["section"])
                            assert Decimal(row["Cost of Acquisition"]) == Decimal(str(expected_row["cost"]))
                            assert Decimal(row["Gain"]) == Decimal(str(expected_row["gain"]))
                            assert row["Tax Rate %"] == (
                                "unknown" if expected_row["rate_percent"] is None else expected_row["rate_percent"]
                            )
                            if expected_row.get("sale_amount") is not None:
                                net_sale = Decimal(row["Sale Consideration"]) - Decimal(
                                    row["Transfer Expenses"]
                                )
                                assert net_sale == Decimal(str(expected_row["sale_amount"]))
                            assert row["Rule Evidence"] == {
                                "Verified": "verified",
                                "Supported": "supported",
                                "Unverified": "unverified",
                            }.get(str(expected_row["evidence"]), str(expected_row["evidence"]))
                            assert row["Cost Source"]
                            assert row["Rule Version"]
                            assert "Assumptions" in row
            # Case-level expected totals.
            expected_totals = case.get("expected", {}).get("totals", {})
            flat = {
                k: v
                for k, v in expected_totals.items()
                if k not in ("by_pan", "by_financial_year")
            }
            if flat:
                first_fy = fys[0]
                if "by_pan" in expected_totals or len(fys) > 1:
                    # Multi-PAN or multi-year flat totals are combinations of the individual
                    # packs, which are one PAN and one FY each.
                    keys = [(pan, fy) for fy in fys for pan in people]
                    summed = {
                        figure: {
                            "Amount": f"{sum((Decimal(packs[key][figure]['Amount']) for key in keys), Decimal('0.00')):.2f}"
                        }
                        for figure in set(_TOTAL_MAP.values())
                    }
                    _assert_expected_totals(summed, flat, f"{case['id']} totals")
                else:
                    _assert_expected_totals(
                        packs[(people[0], first_fy)],
                        flat,
                        f"{case['id']} totals",
                    )
            if "by_pan" in expected_totals:
                for pan, entry in expected_totals["by_pan"].items():
                    _assert_expected_totals(
                        packs[(pan, fys[0])],
                        entry,
                        f"{case['id']} by_pan {pan}",
                    )
            if "by_financial_year" in expected_totals:
                for fy, entry in expected_totals["by_financial_year"].items():
                    _assert_expected_totals(
                        packs[(people[0], fy)],
                        entry,
                        f"{case['id']} by_financial_year {fy}",
                    )
        finally:
            loaded.conn.close()


# ----------------------------------------------------------------------------------------------
# Missing gaps, edge cases and safe output
# ----------------------------------------------------------------------------------------------


def test_unknown_cost_and_unmatched_sale_pack_is_incomplete_and_names_each_sale(tmp_path: Path) -> None:
    case, loaded = _pack_for_case(
        Path(__file__).resolve().parent / "fixtures" / "tax_cases" / "unknown-cost-and-sale-without-purchase.json",
        tmp_path,
    )
    try:
        result = _pack_for_loaded(loaded, case["financial_year"], PAN_A)
    finally:
        loaded.conn.close()
    assert not result.complete
    assert result.missing_count == 2
    assert [m.instrument_name for m in result.missing] == [
        "Unknown Cost Holdings Ltd",
        "No Purchase Records Ltd",
    ]
    zf = _open_zip(result.zip_bytes)
    _check_common_files(zf, incomplete=True)
    summary = zf.read("summary.html").decode("utf-8")
    assert "Incomplete" in summary
    assert "Unknown Cost Holdings Ltd" in summary
    assert "2024-08-01" in summary
    assert "50.0000 units" in summary
    assert "No Purchase Records Ltd" in summary
    assert "Enter the cost of acquisition" in summary
    assert "Add the earlier purchase on record" in summary
    assert "2 things missing" in summary
    _header, left = _csv_parts(zf.read("sales_left_out.csv").decode("utf-8"))
    assert len(left) == 2
    assert {r["Status"] for r in left} == {"Needs cost", "Needs earlier purchase"}
    assert all(r["Gain"] == "unknown" for r in left)
    assert any("cost_unknown" in r["Reason Codes"] for r in left)


def test_unknown_date_pack_is_incomplete_and_names_the_sale(tmp_path: Path) -> None:
    case, loaded = _pack_for_case(
        Path(__file__).resolve().parent / "fixtures" / "tax_cases" / "unknown-date-with-undated-units.json",
        tmp_path,
    )
    try:
        result = _pack_for_loaded(loaded, case["financial_year"], PAN_A)
    finally:
        loaded.conn.close()
    assert not result.complete and result.missing_count == 1
    zf = _open_zip(result.zip_bytes)
    _check_common_files(zf, incomplete=True)
    summary = zf.read("summary.html").decode("utf-8")
    assert "Dated Holding Ltd" in summary
    assert "2024-08-01" in summary
    assert "4.0000 units" in summary
    assert "Enter the cost of acquisition and the purchase date" in summary
    _header, left = _csv_parts(zf.read("sales_left_out.csv").decode("utf-8"))
    assert left[0]["Status"] == "Needs cost and purchase date"
    assert left[0]["Acquisition Date"] == "unknown"
    assert left[0]["Actual Cost"] == "unknown"


def test_pack_for_a_person_with_nothing_at_all_is_complete(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Nisha Empty', 1, ?)",
            ("QQQQQ1111Q", FIXED.isoformat()),
        )
    conn.close()
    ledger = load_ledger(conn_thin := connect_rw(cfg.db_path), as_of=date(2026, 12, 18))
    conn_thin.close()
    gains = realized_gains(ledger, "2026-27", "QQQQQ1111Q")
    income = compute_income(ledger, "2026-27", pan="QQQQQ1111Q")
    result = build_tax_pack(ledger=ledger, gains=gains, income=income)
    assert result.complete and result.missing_count == 0
    zf = _open_zip(result.zip_bytes)
    _check_common_files(zf, incomplete=False)
    summary = zf.read("summary.html").decode("utf-8")
    assert "Complete" in summary and "Nothing is missing" in summary
    totals = _totals(zf.read("tax_totals.csv").decode("utf-8"))
    assert totals["ltcg_112a_gain"]["Amount"] == "0.00"
    assert totals["total_income"]["Amount"] == "0.00"
    _h, accounts = _csv_parts(zf.read("accounts_and_statements.csv").decode("utf-8"))
    assert accounts == []


def test_pack_for_a_ledger_with_a_merger(tmp_path: Path) -> None:
    case, loaded = _pack_for_case(
        Path(__file__).resolve().parent / "fixtures" / "tax_cases" / "merger-cost-and-holding.json",
        tmp_path,
    )
    try:
        result = _pack_for_loaded(loaded, case["financial_year"], PAN_A)
    finally:
        loaded.conn.close()
    assert result.complete and result.missing_count == 0
    zf = _open_zip(result.zip_bytes)
    _check_common_files(zf, incomplete=False)
    _h, rows = _csv_parts(zf.read("capital_gains.csv").decode("utf-8"))
    assert len(rows) == 1
    row = rows[0]
    assert row["Instrument"] == "Merged Co Ltd"
    assert row["Acquisition Date"] == "2022-01-10"
    assert row["Cost of Acquisition"] == "100000.00"
    assert row["Gain"] == "200000.00"
    totals = _totals(zf.read("tax_totals.csv").decode("utf-8"))
    assert totals["estimated_total_tax"]["Amount"] == "9375.00"


def test_closed_current_and_future_year_packs(tmp_path: Path) -> None:
    case, loaded = _pack_for_case(
        Path(__file__).resolve().parent / "fixtures" / "tax_cases" / "listed-share-on-23-july-2024.json",
        tmp_path,
    )
    try:
        for fy, expected_complete in (("2024-25", True), ("2026-27", True), ("2030-31", True)):
            result = _pack_for_loaded(loaded, fy, PAN_A)
            assert result.complete is expected_complete
            assert result.filename == f"chavanni-tax-pack-{fy}-Asha_Example-234F.zip"
            zf = _open_zip(result.zip_bytes)
            _check_common_files(zf, incomplete=False)
            summary = zf.read("summary.html").decode("utf-8")
            assert f"FY {fy}" in summary
            if fy == "2030-31":
                assert "not verified" in summary  # rate table outside checked years says so
    finally:
        loaded.conn.close()


def test_pack_api_auth_pan_ids_cache_and_safe_filename(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, 1, ?)",
            (
                "QQQQQ1111Q",
                'Asha "Quoted" / Sharma, <script>alert(1)</script> आरव',
                FIXED.isoformat(),
            ),
        )
    session = create_session(conn, scope="full")
    pan_id = str(conn.execute("SELECT pan_id FROM pans WHERE pan = 'QQQQQ1111Q'").fetchone()[0])
    conn.close()

    client = TestClient(create_app(cfg), base_url="https://localhost")
    unauth = client.get(f"/api/tax-pack.zip?fy=2026-27&pan_id={pan_id}")
    assert unauth.status_code in (401, 403)
    client.cookies.set(session_cookie_name(cfg), session.session_id)
    assert client.get("/api/tax-pack.zip?fy=2026-27").status_code == 422
    assert client.get("/api/tax-pack.zip?fy=2026-27&pan_id=nosuchid").status_code == 404
    raw_pan = client.get("/api/tax-pack.zip?fy=2026-27&pan=QQQQQ1111Q")
    assert raw_pan.status_code == 400
    resp = client.get(f"/api/tax-pack.zip?fy=2026-27&pan_id={pan_id}")
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    disp = resp.headers["content-disposition"]
    filename = disp.split('filename="', 1)[1].split('"', 1)[0]
    assert filename.startswith("chavanni-tax-pack-2026-27-")
    assert filename.endswith("-111Q.zip")
    assert filename.isascii()
    assert "QQQQQ1111Q" not in filename
    for bad in ('"', "/", ",", "<", ">", "<script>"):
        assert bad not in filename
    zf = _open_zip(resp.content)
    summary = zf.read("summary.html").decode("utf-8")
    assert "&lt;script&gt;" in summary
    assert "<script>" not in summary
    assert "आरव" in summary
    assert mask_pan("QQQQQ1111Q") in summary
    assert "QQQQQ1111Q" not in summary


def test_formula_cells_are_protected_in_pack_csvs(tmp_path: Path) -> None:
    case = {
        "id": "formula-cell",
        "title": "formula cell",
        "financial_year": "2025-26",
        "inputs": {
            "people": [{"pan": PAN_A, "name": "Asha Example"}],
            "accounts": [
                {
                    "id": "demat",
                    "pan": PAN_A,
                    "kind": "demat",
                    "institution": "CDSL",
                    "number": "1201",
                }
            ],
            "instruments": [
                {
                    "id": "FORMULA",
                    "kind": "equity",
                    "name": "=cmd|calc, Ltd",
                    "isin": "INE000A01048",
                    "facts": {"listed": True},
                }
            ],
            "transactions": [
                {
                    "id": "b1",
                    "date": "2024-05-01",
                    "account": "demat",
                    "instrument": "FORMULA",
                    "type": "BUY",
                    "units": "10",
                    "amount": "1000.00",
                    "charges": "0.00",
                    "stt": "1.00",
                    "facts": {},
                },
                {
                    "id": "s1",
                    "date": "2025-06-01",
                    "account": "demat",
                    "instrument": "FORMULA",
                    "type": "SELL",
                    "units": "10",
                    "amount": "1500.00",
                    "charges": "0.00",
                    "stt": "1.50",
                    "facts": {},
                },
            ],
            "corporate_actions": [],
        },
        "expected": {"rows": [], "totals": {}},
    }
    loaded = load_case(case, tmp_path)
    try:
        result = _pack_for_loaded(loaded, "2025-26", PAN_A)
    finally:
        loaded.conn.close()
    zf = _open_zip(result.zip_bytes)
    _h, rows = _csv_parts(zf.read("capital_gains.csv").decode("utf-8"))
    assert rows and rows[0]["Instrument"] == "'=cmd|calc, Ltd"
    for name in ("capital_gains.csv", "other_income.csv", "rules.csv"):
        text = zf.read(name).decode("utf-8")
        assert ",=cmd|calc" not in text
        assert "'=cmd|calc" in text or "=cmd" not in text


def test_pack_filename_is_ascii_safe_and_never_has_the_full_pan() -> None:
    name = tax_pack_filename(
        "2025-26",
        'Asha "Quoted" / Sharma, <script> & आरव',
        "ABCDE1234F",
    )
    assert name.isascii()
    assert name.startswith("chavanni-tax-pack-2025-26-")
    assert name.endswith("-234F.zip")
    assert "ABCDE1234F" not in name
    assert not re.search(r"[^A-Za-z0-9._-]", name)
    pan_label = tax_pack_filename("2025-26", "ABCDE1234F", "ABCDE1234F")
    assert "ABCDE1234F" not in pan_label
