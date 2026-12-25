"""One transaction in two files is counted once, and a cancelled one not at all (issue #264).

All PANs, names, folios and statements are made up.
"""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

import pytest
from casparser.enums import TransactionType

from chavanni.core.config import Config
from chavanni.core.ingest.child_jobs import statement_from_jsonable, statement_to_jsonable
from chavanni.core.ingest.models import PreviewOutdatedError
from chavanni.core.ingest.parsers import cas_pdf, mfcentral_cas
from chavanni.core.ingest.pipeline import commit_import, preview_import, reverse_import
from chavanni.core.ingest.pipeline.common import pan_confirmation_required
from chavanni.core.ingest.pipeline.reread import commit_reread_import, reread_import_preview
from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots
from chavanni.core.ledger.mutations import delete_events, edit_event
from tests.support.mfcentral_pdf_builder import (
    SyntheticScheme,
    SyntheticTxn,
    build_mfcentral_detailed_pdf,
)
from tests.support.statement_import_helpers import OTHER_PAN, PAN, REL, ZERODHA_HEADER, setup

D = Decimal
FUND = "INF879O01027"


@pytest.fixture
def db(tmp_path: Path):
    cfg, conn = setup(tmp_path)
    yield cfg, conn
    conn.close()


def _import(
    db: tuple[Config, sqlite3.Connection], raw: bytes, name: str, *, preview=None, **commit
) -> int:
    cfg, conn = db
    prev = preview or preview_import(conn, raw, name)
    pans = {u.account_key: PAN for u in prev.unconfirmed_accounts if pan_confirmation_required(u)}
    return commit_import(conn, cfg, prev, raw, pan_confirmations=pans, **commit).import_file_id


def _units(db, isin: str) -> Decimal:
    ledger = load_ledger(db[1])
    return sum(
        (h.units for h in compute_holdings(ledger, replay_lots(ledger)) if h.isin == isin),
        D(0),
    )


def _statuses(db, raw: bytes, name: str) -> list[str]:
    return [d.status for d in preview_import(db[1], raw, name).diff_events]


# --- a renamed Zerodha tradebook -------------------------------------------------------------

TRADES = (
    ZERODHA_HEADER
    + f"RELIANCE,{REL},2026-04-10,NSE,EQ,buy,10,1300.00,501\n"
    + f"RELIANCE,{REL},2026-04-11,NSE,EQ,buy,5,1310.00,502\n"
).encode()
NAMES = ("tradebook-AB1234-EQ.csv", "my trades.csv")


@pytest.mark.parametrize("names", list(permutations(NAMES)))
def test_a_renamed_tradebook_goes_to_the_account_that_has_its_trades(db, names) -> None:
    first = _import(db, TRADES, names[0])
    again = TRADES + f"RELIANCE,{REL},2026-04-15,NSE,EQ,buy,2,1320.00,503\n".encode()
    prev = preview_import(db[1], again, names[1])
    assert [d.status for d in prev.diff_events] == ["duplicate", "duplicate", "new"]
    assert any("already in" in w for w in prev.warnings)
    _import(db, again, names[1], preview=prev)

    assert _units(db, REL) == D(17)
    assert db[1].execute("SELECT count(*) FROM accounts").fetchone()[0] == 1
    reverse_import(db[1], first)
    assert _units(db, REL) == D(17)


def test_a_tradebook_is_not_moved_when_two_accounts_have_its_trades(db) -> None:
    rows = TRADES.splitlines(keepends=True)
    _import(db, rows[0] + rows[1], "tradebook-AB1234-EQ.csv")
    _import(db, rows[0] + rows[2], "tradebook-CD5678-EQ.csv")
    prev = preview_import(db[1], TRADES, "my trades.csv")
    assert not prev.account_pins
    assert any("AB1234" in w and "CD5678" in w for w in prev.warnings)


def test_a_tradebook_said_to_be_another_persons_is_not_moved(db) -> None:
    _import(db, TRADES, NAMES[0])
    key = preview_import(db[1], TRADES + b"\n", NAMES[1]).accounts[0].account_key
    prev = preview_import(db[1], TRADES + b"\n", NAMES[1], pan_confirmations={key: OTHER_PAN})
    assert not prev.account_pins
    assert any("AB1234" in w for w in prev.warnings)


# --- CAS statements --------------------------------------------------------------------------

SIP = ("2026-03-05", "Purchase - SIP", "5000.00", "40.000", "PURCHASE_SIP")
BOUNCE = ("2026-03-08", "SIP Dishonoured", "-5000.00", "-40.000", "REVERSAL")
EARLIER = ("2026-02-05", "Purchase - SIP", "5000.00", "50.000", "PURCHASE_SIP")


def _cas(
    *rows: tuple[str, str, str, str, str], kind: str = "CAMS", opening: str = "0.000"
) -> dict:
    return {
        "statement_period": {"from": "01-Jan-2026", "to": "31-Mar-2026"},
        "file_type": kind,
        "cas_type": "DETAILED",
        "investor_info": {"name": "Aarav Sharma", "email": "a@example.test"},
        "folios": [
            {
                "folio": "10293847/01",
                "amc": "PPFAS Mutual Fund",
                "PAN": PAN,
                "schemes": [
                    {
                        "scheme": "Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
                        "isin": FUND,
                        "open": opening,
                        "close": str(D(opening) + sum(D(r[3]) for r in rows)),
                        "valuation": {"date": "2026-03-31", "nav": "100", "value": "0"},
                        "transactions": [
                            {
                                "date": day,
                                "description": text,
                                "amount": amount,
                                "units": units,
                                "nav": "125.0000",
                                "type": type_,
                            }
                            for day, text, amount, units, type_ in rows
                        ],
                    }
                ],
            }
        ],
    }


class Statements:
    """Imports made-up CAS statements by name. Each holds what `files` says, in every import."""

    def __init__(self, db, files: dict[str, dict]) -> None:
        self.db, self.files, self.ids = db, files, {}

    def reading(self, name: str):
        cas = self.files[name]
        parsed = cas_pdf._parse_mf_cas(
            cas,
            source_kind="cas_mfcentral" if cas["file_type"] == "MFCENTRAL" else "cas_cams",
            parser_version="test",
        )
        # What the PDF child process sends back is what the app imports.
        parsed = statement_from_jsonable(json.loads(json.dumps(statement_to_jsonable(parsed))))
        return patch(
            "chavanni.core.ingest.pipeline.preview.detect_and_parse", return_value=parsed
        )

    def preview(self, name: str):
        with self.reading(name):
            return preview_import(self.db[1], f"%PDF {name}".encode(), f"{name}.pdf")

    def add(self, name: str, preview=None, **commit) -> None:
        self.ids[name] = _import(
            self.db, f"%PDF {name}".encode(), name, preview=preview or self.preview(name), **commit
        )

    def undo(self, name: str) -> None:
        reverse_import(self.db[1], self.ids.pop(name))


# Statement a ends between a SIP and its reversal, b has both, c starts between them.
CUTS = {
    "a": _cas(EARLIER, SIP),
    "b": _cas(EARLIER, SIP, BOUNCE),
    "c": _cas(BOUNCE, opening="90.000"),
    "mfcentral": _cas(EARLIER, SIP, BOUNCE, kind="MFCENTRAL"),
}


@pytest.mark.parametrize(
    "order", [*permutations("ab"), *permutations("bc"), *permutations("abc"), ("a", "mfcentral")]
)
def test_a_bounced_sip_is_not_held_whichever_statement_comes_first(db, order) -> None:
    cas = Statements(db, CUTS)
    for name in order:
        cas.add(name)
    assert _units(db, FUND) == D(50)
    active = [e.event_type for e in load_ledger(db[1]).events]
    assert active == ["BUY"]


def test_a_statement_says_which_saved_transaction_it_takes_out_and_undo_brings_it_back(db) -> None:
    cas = Statements(db, CUTS)
    cas.add("a")
    prev = cas.preview("b")
    warning = next(w for w in prev.warnings if "takes them out" in w)
    assert "2026-03-05" in warning and "a.pdf" in warning
    cas.add("b", prev)
    cas.undo("b")
    assert _units(db, FUND) == D(90)
    cas.add("b")
    cas.undo("a")
    assert _units(db, FUND) == D(50)


@pytest.mark.parametrize("order", list(permutations("ab")))
def test_only_the_bounced_one_of_two_equal_sips_goes(db, order) -> None:
    cas = Statements(db, {"a": _cas(SIP, SIP), "b": _cas(SIP, SIP, BOUNCE)})
    for name in order:
        cas.add(name)
    assert _units(db, FUND) == D(40)


def test_statements_previewed_together_ask_for_a_new_preview(db) -> None:
    cas = Statements(db, CUTS)
    first, second = cas.preview("a"), cas.preview("b")
    cas.add("a", first)
    with pytest.raises(PreviewOutdatedError):
        cas.add("b", second)
    cas.add("b")
    assert _units(db, FUND) == D(50)


def test_an_edited_purchase_stays_and_the_preview_says_so(db) -> None:
    cas = Statements(db, CUTS)
    cas.add("a")
    row = db[1].execute("SELECT id FROM ledger_events WHERE quantity = '40.000'").fetchone()[0]
    edit_event(db[1], row, price="124")
    prev = cas.preview("b")
    assert not prev.cancelled_event_ids
    assert any("you edited them" in w for w in prev.warnings)
    cas.add("b", prev)
    assert _units(db, FUND) == D(90)


def test_a_statement_imported_before_the_fix_is_put_right_by_reading_it_again(db) -> None:
    cas = Statements(db, CUTS)
    before = {**CUTS, "b": _cas(EARLIER)}  # what version 0.5.0 kept of statement b
    cas.files = before
    cas.add("b")
    cas.add("a")
    assert _units(db, FUND) == D(90)
    cas.files = CUTS
    with cas.reading("b"):
        prev, raw, context = reread_import_preview(db[1], db[0], cas.ids["b"])
    commit_reread_import(db[1], db[0], prev, raw, context)
    assert _units(db, FUND) == D(50)


KINDS = {"cams": _cas(EARLIER, SIP), "mfcentral": _cas(EARLIER, SIP, kind="MFCENTRAL")}


@pytest.mark.parametrize("order", list(permutations(KINDS)))
@pytest.mark.parametrize("change", ["none", "delete", "edit"])
def test_mfcentral_and_cams_rows_are_one_row(db, order, change) -> None:
    cas = Statements(db, KINDS)
    cas.add(order[0])
    row = db[1].execute("SELECT id FROM ledger_events WHERE quantity = '40.000'").fetchone()[0]
    expected = {"none": D(90), "delete": D(50), "edit": D(80)}[change]
    if change == "delete":
        delete_events(db[1], [row])
    elif change == "edit":
        edit_event(db[1], row, quantity="30")
    prev = cas.preview(order[1])
    assert {d.status for d in prev.diff_events} == {"duplicate"}
    cas.add(order[1], prev)
    assert _units(db, FUND) == expected
    if change == "none":
        cas.undo(order[0])
        assert _units(db, FUND) == expected


@pytest.mark.parametrize(
    ("text", "units", "expected"),
    [
        ("Creation of units - Segregated Portfolio", "40", TransactionType.SEGREGATION),
        ("Redemption - Segregated Portfolio", "-40", TransactionType.REDEMPTION),
        ("Segregated Portfolio - Payout", "-40", TransactionType.REDEMPTION),
    ],
)
def test_a_payout_of_a_segregated_portfolio_is_a_redemption(text, units, expected) -> None:
    assert mfcentral_cas._classify_transaction(text, D(units), D("100")) == expected


def test_a_segregated_portfolio_is_gone_after_its_payout(db) -> None:
    isin = "INF879O01UQ1"
    raw = build_mfcentral_detailed_pdf(
        [
            SyntheticScheme(
                amc="PPFAS Mutual Fund",
                folio="10293847/01",
                header_lines=[f"Parag Parikh Flexi Cap Fund - Segregated Portfolio 1 ISIN: {isin}"],
                opening="0.000",
                txns=[
                    SyntheticTxn(
                        date="10-Jan-2024", description="Creation of units - Segregated Portfolio",
                        amount="400.00", units="40.000", nav="10.0000", balance="40.000",
                    ),
                    SyntheticTxn(
                        date="10-Jun-2024", description="Segregated Portfolio - Payout",
                        amount="(480.00)", units="(40.000)", nav="12.0000", balance="0.000",
                    ),
                ],
                closing="0.000", nav_date="31-Dec-2024", nav_value="12.0000",
                val_date="31-Dec-2024", val_value="0.00",
            )
        ],
        period_from="01-Jan-2024",
        period_to="31-Dec-2024",
    )
    _import(db, raw, "mfcentral.pdf")
    assert _units(db, isin) == D(0)
    assert {e.event_type for e in load_ledger(db[1]).events} == {"SEGREGATION", "SELL"}


# --- CDSL in its two formats -----------------------------------------------------------------

BO = "1208160012345678"
DPC9 = (
    f"01~12081600~{BO}~{PAN}~30112026~110000~01\n"
    f"02~{BO}~AARAV SHARMA~{PAN}~ACTIVE\n"
    + "".join(
        f"04~TXN900{n}~{BO}~{REL}~RELIANCE INDUSTRIES LTD~CR~23112026~10.000~2950.50\n"
        for n in (1, 2)
    )
).encode()
UDIFF = (
    f'"BO ID","{BO}"\n"PAN","{PAN}"\n"Period","01-11-2026 to 30-11-2026"\n\n'
    '"Txn Date","Settlement ID","ISIN","Security Description","Debit/Credit","Quantity",'
    '"Current Balance","Counter Party BO ID","Description"\n'
    + "".join(
        f'"23-11-2026","202622{n}","{REL}","RELIANCE","CR","10.000","0","1208160000000000",'
        '"Market Purchase"\n'
        for n in (1, 2)
    )
).encode()
CDSL = {"nov.dpc9": DPC9, "nov.csv": UDIFF}


@pytest.mark.parametrize("order", list(permutations(CDSL)))
def test_the_two_formats_of_a_cdsl_statement_are_one_statement(db, order) -> None:
    first = _import(db, CDSL[order[0]], order[0])
    assert _statuses(db, CDSL[order[1]], order[1]) == ["duplicate", "duplicate"]
    _import(db, CDSL[order[1]], order[1])
    assert _units(db, REL) == D(20)
    reverse_import(db[1], first)
    assert _units(db, REL) == D(20)


def test_a_deleted_cdsl_row_does_not_come_back_from_the_other_format(db) -> None:
    _import(db, DPC9, "nov.dpc9")
    row = db[1].execute("SELECT min(id) FROM ledger_events").fetchone()[0]
    delete_events(db[1], [row])
    _import(db, UDIFF, "nov.csv")
    assert _units(db, REL) == D(10)


def test_cdsl_formats_previewed_together_ask_for_a_new_preview(db) -> None:
    previews = {name: preview_import(db[1], raw, name) for name, raw in CDSL.items()}
    _import(db, DPC9, "nov.dpc9", preview=previews["nov.dpc9"])
    with pytest.raises(PreviewOutdatedError):
        _import(db, UDIFF, "nov.csv", preview=previews["nov.csv"])


# --- replacing a row that is gone ------------------------------------------------------------


def test_replacing_a_row_changed_since_the_preview_is_refused(db) -> None:
    _import(db, TRADES, NAMES[0])
    changed = TRADES.replace(b"1310.00,502", b"1311.00,502")
    prev = preview_import(db[1], changed, "tradebook-AB1234-EQ (1).csv")
    clash = next(d for d in prev.diff_events if d.status == "conflict")
    edit_event(db[1], clash.conflicting_event_id, quantity="6")
    with pytest.raises(PreviewOutdatedError):
        _import(
            db, changed, "x", preview=prev,
            conflict_resolutions={clash.row_index: "replace_existing"},
        )
    assert _units(db, REL) == D(16)


def test_answers_given_when_the_two_statements_still_clashed_survive_an_undo(db) -> None:
    """Version 0.5.0 asked about equal CAMS and MFCentral rows; "keep both" then stays both."""
    _, conn = db
    cas = Statements(db, {**KINDS, "other": _cas(EARLIER)})
    cas.add("other")
    cas.add("cams")
    with (
        patch("chavanni.core.ingest.pipeline.common._FOLIO_CAS_SOURCES", ()),
    ):
        prev = cas.preview("mfcentral")
        clashes = {d.row_index: "keep_both" for d in prev.diff_events if d.status == "conflict"}
        assert len(clashes) == 2
        cas.add("mfcentral", prev, conflict_resolutions=clashes)
    assert _units(db, FUND) == D(180)
    cas.undo("other")
    assert _units(db, FUND) == D(180)
