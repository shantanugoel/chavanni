"""Issue #23: one rule table with evidence levels and anchors checked against docs/tax-rules.md."""

from __future__ import annotations

import asyncio
import csv
import io
import re
import sqlite3
from datetime import date
from decimal import Decimal
from itertools import count
from pathlib import Path

from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger.mutations import edit_event
from chavanni.core.ledger.quality import SGB_MATURITY_UNKNOWN, TAX_RULE_UNSUPPORTED
from chavanni.core.sgb import effective_sgb_details
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.rules import (
    EVIDENCE_LABELS,
    TAX_RULES,
    classify_disposal,
    estimate_leaves_out,
    fy_tax_labels,
    rule_evidence_for,
    rules_payload,
)
from chavanni.mcp.server import create_mcp_server
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "tax-rules.md"


def _doc_sections() -> dict[str, str]:
    text = DOC.read_text(encoding="utf-8")
    anchors = list(re.finditer(r'<a id="([^"]+)"></a>', text))
    out: dict[str, str] = {}
    for i, m in enumerate(anchors):
        start = m.end()
        end = anchors[i + 1].start() if i + 1 < len(anchors) else len(text)
        out[m.group(1)] = text[start:end]
    return out


def _doc_levels(section: str) -> set[str]:
    low = section.lower()
    levels: set[str] = set()
    if re.search(r"(?<!un)\bverified\b", low):
        levels.add("verified")
    if re.search(r"\bsupported\b", low):
        levels.add("supported")
    if (
        re.search(r"\bunverified\b", low)
        or re.search(r"\bnot verified\b", low)
        or re.search(r"\bnot checked\b", low)
    ):
        levels.add("unverified")
    return levels


def test_every_rule_has_a_doc_anchor_and_the_docs_evidence_level() -> None:
    sections = _doc_sections()
    assert len(TAX_RULES) == len(set(TAX_RULES))
    for rule in TAX_RULES.values():
        assert rule.id and rule.anchor and rule.sentence
        assert rule.evidence in EVIDENCE_LABELS
        assert rule.anchor in sections, f"{rule.id}: missing anchor #{rule.anchor}"
        assert rule.evidence in _doc_levels(sections[rule.anchor]), (
            f"{rule.id}: rule says {rule.evidence}, doc section #{rule.anchor} "
            f"gives {sorted(_doc_levels(sections[rule.anchor]))}"
        )
        if rule.from_date and rule.to_date:
            assert rule.from_date <= rule.to_date
        # One plain-language sentence: no sentence break inside it.
        assert ". " not in rule.sentence[:-1], rule.id


def test_rule_payload_prints_the_same_sentence_and_section_numbers() -> None:
    rule = TAX_RULES["stcg_111a_from_2024"]
    payload = rules_payload([rule.id], "2026-27")[0]
    assert payload["sentence"] == rule.sentence
    assert payload["anchor"] == f"docs/tax-rules.md#{rule.anchor}"
    assert payload["evidence"] == rule.evidence == "verified"
    assert payload["section_label"] == "s.196 (s.111A)"
    old = rules_payload([rule.id], "2025-26")[0]
    assert old["section_label"] == "s.111A"
    assert rule_evidence_for([rule.id, "holding_guessed_class"]) == "unverified"


def test_leaves_out_keeps_only_the_requested_entries_in_order() -> None:
    assert estimate_leaves_out(["cess", "surcharge"]) == (
        "Surcharge is not applied to the estimated tax.",
        "The 4% health and education cess is not applied to the estimated tax.",
    )


# ----------------------------------------------------------------------------------------------
# SGB redemption (issue #23; docs/tax-rules.md#sgb-redemption-exemption, using #22/#63 details)
# ---------------------------------------------------------------------------------------------=

_SGB_PAN = "AAAPZ6060Q"
_sgb_seq = count(1)
SGB_2015_I = "IN0020150085"  # 2015-I, issue 2015-11-30, maturity 2023-11-30
SGB_LATER = "IN0020180033"  # 2018-19 Series I, issue 2018-05-04, maturity 2026-05-04


def _sgb_classify(*, isin: str | None, acq: date, sell: date, lot: str, event: str = "REDEMPTION"):
    return classify_disposal(
        kind="sgb",
        scheme_basis="other",
        acq_date=acq,
        sell_date=sell,
        sell_event_type=event,
        lot_event_type=lot,
        sgb_details=effective_sgb_details(isin) if isin else effective_sgb_details(None),
    )


def test_sgb_2015_scheme_exempt_before_april_2026_even_early_or_from_exchange() -> None:
    # Original subscriber, early redemption before 1 April 2026: s.47(viic) had no holding condition.
    d = _sgb_classify(isin=SGB_2015_I, acq=date(2015, 11, 30), sell=date(2022, 1, 1), lot="SGB_ISSUE")
    assert (d.term, d.section) == ("EXEMPT", "EXEMPT")
    # Bought on the exchange and redeemed with RBI before 1 April 2026: also exempt for the 2015 Scheme.
    d = _sgb_classify(isin=SGB_2015_I, acq=date(2019, 1, 1), sell=date(2022, 1, 1), lot="BUY")
    assert (d.term, d.section) == ("EXEMPT", "EXEMPT")


def test_sgb_later_series_before_april_2026_is_taxable_not_verified() -> None:
    details = effective_sgb_details(SGB_LATER)
    d = _sgb_classify(isin=SGB_LATER, acq=details.issue_date, sell=date(2023, 12, 1), lot="SGB_ISSUE")
    assert d.term == "LTCG" and d.section == "112"
    # Later series: no indexation (Unverified); an RBI-certificate bond is not listed -> 20% unindexed.
    assert d.rate_pct == Decimal("20")
    assert d.not_verified_note and "not verified" in d.not_verified_note.lower()
    # A later-series bond bought on the exchange is listed -> 10% unindexed cap before 23 Jul 2024.
    d_buy = _sgb_classify(isin=SGB_LATER, acq=date(2020, 1, 1), sell=date(2023, 12, 1), lot="BUY")
    assert d_buy.section == "112" and d_buy.rate_pct == Decimal("10")
    # Unknown series: treated as taxable with not verified, the reading that does not understate tax.
    d_unknown = _sgb_classify(isin=None, acq=date(2016, 1, 1), sell=date(2022, 1, 1), lot="SGB_ISSUE")
    assert d_unknown.term != "EXEMPT"
    assert d_unknown.not_verified_note and "series" in d_unknown.not_verified_note.lower()


def test_sgb_from_april_2026_exempt_only_original_subscriber_to_maturity() -> None:
    details = effective_sgb_details(SGB_LATER)
    assert details.maturity_date == date(2026, 5, 4)
    # Original subscriber holding from issue to maturity: exempt.
    d = _sgb_classify(isin=SGB_LATER, acq=details.issue_date, sell=details.maturity_date, lot="SGB_ISSUE")
    assert (d.term, d.section) == ("EXEMPT", "EXEMPT")
    assert "sgb_exempt_issue_to_maturity" in d.rule_ids
    # Early redemption after 1 April 2026: taxable, even for the original subscriber.
    early = _sgb_classify(isin=SGB_LATER, acq=details.issue_date, sell=date(2026, 4, 15), lot="SGB_ISSUE")
    assert early.term != "EXEMPT" and "sgb_taxable_post_2026" in early.rule_ids
    # Bought on the exchange and redeemed at maturity after 1 April 2026: taxable.
    bought = _sgb_classify(isin=SGB_LATER, acq=date(2020, 1, 1), sell=details.maturity_date, lot="BUY")
    assert bought.term != "EXEMPT" and "sgb_taxable_post_2026" in bought.rule_ids


def _sgb_db(tmp_path: Path) -> tuple[sqlite3.Connection, int]:
    db = tmp_path / "sgb-explain.db"
    migrate(db)
    conn = connect_rw(db)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2016-01-01')",
            (_SGB_PAN,),
        )
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
            " VALUES ('demat', 'TestBroker', 'SGB1', ?, '2016-01-01')",
            (_SGB_PAN,),
        ).lastrowid
    return conn, int(acc)


def _sgb_event(conn: sqlite3.Connection, acc: int, inst: int, etype: str, d: date, amount: str) -> None:
    conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
            source_kind, dedup_key, created_at
        ) VALUES (?, ?, ?, ?, '1', ?, ?, '0', 'manual', ?, '2016-01-01')
        """,
        (etype, acc, inst, d.isoformat(), amount, amount, f"sgb-{next(_sgb_seq)}"),
    )


def test_sgb_missing_maturity_date_is_incomplete_never_exempt(tmp_path: Path) -> None:
    conn, acc = _sgb_db(tmp_path)
    with write_tx(conn):
        inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('sgb', 'IN0020999999', 'Unknown SGB')"
            ).lastrowid
        )
        _sgb_event(conn, acc, inst, "SGB_ISSUE", date(2018, 5, 4), "40000.00")
        _sgb_event(conn, acc, inst, "REDEMPTION", date(2026, 6, 1), "60000.00")
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 12, 1)), "2026-27", _SGB_PAN)
    conn.close()
    assert rep.rows == []
    assert len(rep.incomplete_rows) == 1
    row = rep.incomplete_rows[0]
    assert row.section is None and row.term is None
    assert SGB_MATURITY_UNKNOWN in row.reasons
    assert row.status == "needs_sgb_details"
    assert rep.excluded_sales_count == 1 and not rep.totals_complete


def test_pre_2024_section_112_gain_needing_indexation_is_marked_unsupported() -> None:
    # Unlisted non-equity fund bought 2020, sold 2022 (>24 months): section 112 before 23 Jul 2024.
    d = classify_disposal(
        kind="mutual_fund",
        scheme_basis="other",
        acq_date=date(2018, 1, 1),
        sell_date=date(2022, 6, 1),
        sell_event_type="SELL",
        lot_event_type="BUY",
    )
    assert (d.section, d.term, d.rate_pct) == ("112", "LTCG", Decimal("20"))
    assert d.unsupported is True and d.upper_limit is True
    assert "ltcg_112_pre_2024_indexed" in d.rule_ids
    assert d.unsupported_note and "Unsupported" in d.unsupported_note
    assert "upper limit" in d.unsupported_note.lower()

    # A listed gold ETF unit also needs indexation and gets the unindexed 20% upper limit.
    etf = classify_disposal(
        kind="etf",
        scheme_basis="other",
        acq_date=date(2019, 1, 1),
        sell_date=date(2022, 6, 1),
        sell_event_type="SELL",
        lot_event_type="BUY",
    )
    assert etf.term == "LTCG" and etf.rate_pct == Decimal("20")
    assert etf.unsupported is True and etf.upper_limit is True

    # A 2015-Scheme SGB is a listed security other than a unit: the 10% cap on the unindexed gain
    # is a valid upper limit when indexation is not applied.
    sgb = classify_disposal(
        kind="sgb",
        scheme_basis="other",
        acq_date=date(2016, 8, 5),
        sell_date=date(2020, 1, 1),
        sell_event_type="SELL",
        lot_event_type="BUY",
        sgb_details=effective_sgb_details("IN0020150085"),
    )
    assert sgb.section == "112" and sgb.rate_pct == Decimal("10")
    assert sgb.unsupported is True and sgb.upper_limit is True
    assert "ltcg_112_pre_2024_indexed" in sgb.rule_ids

    # A later-Scheme SGB gets no indexation (Unverified): listed pays 10%, not listed 20%,
    # and it is not the unsupported indexation case.
    later = classify_disposal(
        kind="sgb",
        scheme_basis="other",
        acq_date=date(2018, 5, 4),
        sell_date=date(2022, 1, 1),
        sell_event_type="SELL",
        lot_event_type="BUY",
        sgb_details=effective_sgb_details(SGB_LATER),
    )
    assert later.section == "112" and later.rate_pct == Decimal("10")
    assert later.unsupported is False and later.upper_limit is False
    assert "ltcg_112_pre_2024_later_sgb_listed" in later.rule_ids
    assert later.not_verified_note and "not verified" in later.not_verified_note.lower()
    later_cert = classify_disposal(
        kind="sgb",
        scheme_basis="other",
        acq_date=date(2018, 5, 4),
        sell_date=date(2022, 1, 1),
        sell_event_type="REDEMPTION",
        lot_event_type="SGB_ISSUE",
        sgb_details=effective_sgb_details(SGB_LATER),
    )
    assert later_cert.section == "112" and later_cert.rate_pct == Decimal("20")
    assert later_cert.unsupported is False
    assert "ltcg_112_pre_2024_later_sgb_unlisted" in later_cert.rule_ids


def test_fy_2017_18_long_term_equity_is_exempt_under_s10_38_through_tax_calc(tmp_path: Path) -> None:
    db = tmp_path / "fy1718.db"
    migrate(db)
    conn = connect_rw(db)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2017-01-01')",
            (_SGB_PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', 'EQ1', ?, '2017-01-01')",
                (_SGB_PAN,),
            ).lastrowid
        )
        inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('equity', 'INE111A01011', 'Test Ltd')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source)"
            " VALUES (?, '1990-01-01', 'equity_oriented', 'user')",
            (inst,),
        )
        _sgb_event(conn, acc, inst, "BUY", date(2016, 5, 1), "100000.00")
        _sgb_event(conn, acc, inst, "SELL", date(2017, 11, 1), "250000.00")
    rep = realized_gains(load_ledger(conn, as_of=date(2018, 3, 31)), "2017-18", _SGB_PAN)
    conn.close()
    (row,) = rep.rows
    assert (row.term, row.section, row.gain) == ("EXEMPT", "10(38)", Decimal("150000.00"))
    assert rep.exempt_gain == Decimal("150000.00")
    assert rep.estimated_ltcg_112a_tax == Decimal("0.00")
    assert rep.estimated_ltcg_112_tax == Decimal("0.00")


# ----------------------------------------------------------------------------------------------
# Row explanation: rule ids, cost source, assumptions and evidence (#23)
# ----------------------------------------------------------------------------------------------

_trade_seq = count(1)


def _trade(
    conn: sqlite3.Connection,
    acc: int,
    inst: int,
    etype: str,
    d: date,
    qty: str,
    amount: str,
    *,
    detail: str = "{}",
    source_kind: str = "manual",
) -> int:
    return int(
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '0', ?, ?, ?, '2016-01-01')
            """,
            (
                etype,
                acc,
                inst,
                d.isoformat(),
                qty,
                str(Decimal(amount) / Decimal(qty)),
                amount,
                source_kind,
                f"trade-{next(_trade_seq)}",
                detail,
            ),
        ).lastrowid
    )


def _plain_db(tmp_path: Path, name: str = "plain.db") -> tuple[sqlite3.Connection, int]:
    db = tmp_path / name
    migrate(db)
    conn = connect_rw(db)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2016-01-01')",
            (_SGB_PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', ?, ?, '2016-01-01')",
                (name, _SGB_PAN),
            ).lastrowid
        )
    return conn, acc


def _equity(conn: sqlite3.Connection, name: str = "Test Ltd", isin: str = "INE111A01011") -> int:
    inst = int(
        conn.execute(
            "INSERT INTO instruments (kind, isin, name) VALUES ('equity', ?, ?)", (isin, name)
        ).lastrowid
    )
    conn.execute(
        "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source)"
        " VALUES (?, '1990-01-01', 'equity_oriented', 'user')",
        (inst,),
    )
    return inst


def test_realized_row_cost_source_actual_grandfathering_and_nil_bonus(tmp_path: Path) -> None:
    conn, acc = _plain_db(tmp_path)
    with write_tx(conn):
        inst = _equity(conn)
        conn.execute(
            "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) VALUES (?, '200', 'nse')",
            (inst,),
        )
        _trade(conn, acc, inst, "BUY", date(2016, 5, 1), "100", "10000")
        _trade(conn, acc, inst, "SELL", date(2026, 7, 1), "100", "30000")
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 12, 1)), "2026-27", _SGB_PAN)
    (row,) = rep.rows
    assert row.grandfathered is True
    assert row.cost_source == "31-Jan-2018 value"
    assert "grandfathering_112a" in row.rule_ids
    assert row.section_label == "s.198 (s.112A)"
    assert row.rule_evidence == "verified"
    assert row.assumptions
    assert any("31-Jan-2018" in a for a in row.assumptions)
    # The API prints the same rule sentence from the one rule table.
    payload = rules_payload(row.rule_ids, rep.fy)
    assert {p["id"] for p in payload} == set(row.rule_ids)
    assert all(p["sentence"] for p in payload)

    # A bonus lot's cost source is nil.
    conn2, acc2 = _plain_db(tmp_path, "bonus.db")
    with write_tx(conn2):
        inst2 = _equity(conn2)
        _trade(conn2, acc2, inst2, "BUY", date(2020, 1, 1), "100", "10000")
        conn2.execute(
            """
            INSERT INTO corporate_actions (
                instrument_id, action_kind, ex_date, ratio_num, ratio_den, source, created_at
            ) VALUES (?, 'BONUS', '2021-01-01', '1', '1', 'test', '2026-01-01')
            """,
            (inst2,),
        )
        _trade(conn2, acc2, inst2, "SELL", date(2026, 7, 1), "200", "30000")
    rep2 = realized_gains(load_ledger(conn2, as_of=date(2026, 12, 1)), "2026-27", _SGB_PAN)
    conn.close()
    conn2.close()
    assert len(rep2.rows) == 2
    by_source = {r.cost_source: r for r in rep2.rows}
    assert "actual" in by_source and "nil" in by_source
    assert by_source["nil"].cost_of_acquisition == Decimal("0.00")
    assert any("nil cost" in a for a in by_source["nil"].assumptions)


def test_realized_row_cost_source_user_entered_and_unknown(tmp_path: Path) -> None:
    conn, acc = _plain_db(tmp_path, "opening.db")
    with write_tx(conn):
        inst = _equity(conn)
        opening = _trade(
            conn,
            acc,
            inst,
            "OPENING_LOT",
            date(2020, 5, 1),
            "10",
            "0",
            detail='{"demat_opening_balance": true, "cost_known": false, "acquired_known": false}',
        )
        _trade(conn, acc, inst, "SELL", date(2026, 7, 1), "10", "15000")
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 12, 1)), "2026-27", _SGB_PAN)
    assert rep.rows == [] and len(rep.incomplete_rows) == 1
    assert rep.incomplete_rows[0].cost_source == "unknown"
    assert rep.incomplete_rows[0].assumptions

    # Entering the cost and date marks the row's cost source user-entered.
    edit_event(
        conn,
        opening,
        amount="6000",
        cost_known=True,
        acquired_on="2020-04-01",
    )
    rep2 = realized_gains(load_ledger(conn, as_of=date(2026, 12, 1)), "2026-27", _SGB_PAN)
    conn.close()
    (row,) = rep2.rows
    assert row.cost_source == "user-entered"
    assert any("entered by you" in a.lower() for a in row.assumptions)


def test_unsupported_pre_2024_indexation_marks_row_quality_and_leaves_out(tmp_path: Path) -> None:
    conn, acc = _plain_db(tmp_path, "indexation.db")
    with write_tx(conn):
        fund = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('mutual_fund', 'INF111A01012', 'Gold Fund')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source)"
            " VALUES (?, '1990-01-01', 'other', 'user')",
            (fund,),
        )
        _trade(conn, acc, fund, "BUY", date(2018, 1, 1), "10", "100000")
        _trade(conn, acc, fund, "SELL", date(2022, 6, 1), "10", "200000")
    ledger = load_ledger(conn, as_of=date(2023, 3, 31))
    rep = realized_gains(ledger, "2022-23", _SGB_PAN)
    conn.close()
    (row,) = rep.rows
    assert row.unsupported is True and row.upper_limit is True
    assert row.unsupported_note and "Unsupported" in row.unsupported_note
    assert row.rule_ids and "ltcg_112_pre_2024_indexed" in row.rule_ids
    assert row.rule_evidence == "verified"
    assert any("Indexation" in t for t in rep.estimate_leaves_out)
    # The shared quality model carries the unsupported reason, not a second warning list.
    from chavanni.core.ledger.quality import realized_row_quality

    q = realized_row_quality(ledger, row)
    assert TAX_RULE_UNSUPPORTED in q.codes
    assert q.state == "estimated"


def test_gains_api_mcp_csv_and_income_share_rules_and_leaves_out(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2016-01-01')",
            (_SGB_PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', 'API1', ?, '2016-01-01')",
                (_SGB_PAN,),
            ).lastrowid
        )
        eq = _equity(conn)
        fund = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('mutual_fund', 'INF111A01099', 'Debt Fund')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source)"
            " VALUES (?, '1990-01-01', 'specified_mf', 'user')",
            (fund,),
        )
        # 112A gain above the exemption and a slab-rate 50AA gain.
        _trade(conn, acc, eq, "BUY", date(2024, 1, 1), "100", "100000")
        _trade(conn, acc, eq, "SELL", date(2026, 7, 1), "100", "300000")
        _trade(conn, acc, fund, "BUY", date(2024, 1, 1), "100", "100000")
        _trade(conn, acc, fund, "SELL", date(2026, 7, 2), "100", "120000")
        # An equity row stored with an INF ISIN is an Indian fund for dividend exemption.
        weird = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('equity', 'INF999Z01AB9', 'Mystery Fund')"
            ).lastrowid
        )
        _trade(conn, acc, weird, "DIVIDEND", date(2019, 8, 10), "1", "1000")
    sess = create_session(conn, scope="full")
    conn.close()

    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    pan_id = next(p["pan_id"] for p in client.get("/api/meta").json()["pans"] if p["pan"] == _SGB_PAN)

    labels_resp = client.get("/api/tax-labels?fy=2026-27").json()
    assert "professional" in labels_resp["rules_disclaimer"].lower()
    gains = client.get(f"/api/gains?fy=2026-27&pan_id={pan_id}").json()
    assert gains["rules_disclaimer"] and "professional" in gains["rules_disclaimer"].lower()
    assert gains["estimate_leaves_out"]
    texts = gains["estimate_leaves_out"]
    assert any("Surcharge" in t for t in texts) and any("cess" in t.lower() for t in texts)
    assert any("Slab-rate" in t for t in texts)
    assert any("brought-forward" in t.lower() for t in texts)
    assert any("basic exemption" in t.lower() for t in texts)
    assert any("STT" in t for t in texts)
    equity_row = next(r for r in gains["rows"] if r["section"] == "112A")
    assert equity_row["section_label"] == "s.198 (s.112A)"
    assert equity_row["rule_ids"] and equity_row["rules"]
    assert equity_row["cost_source"] == "actual"
    assert equity_row["assumptions"]
    assert equity_row["rule_evidence"] == "verified"
    slab_row = next(r for r in gains["rows"] if r["section"] == "50AA")
    assert slab_row["section_label"] == "s.76 (s.50AA)"
    assert "stcg_50aa" in slab_row["rule_ids"]

    csv_text = client.get(f"/api/gains/schedule-112a.csv?fy=2026-27&pan_id={pan_id}").text
    csv_rows = list(csv.DictReader(io.StringIO(csv_text)))
    header_line = csv_text.splitlines()[0]
    assert "Rule IDs" in header_line and header_line.endswith(",Status")
    data_rows = [r for r in csv_rows if r.get("PAN") == _SGB_PAN]
    assert len(data_rows) == 1
    assert data_rows[0]["Rule Explanation"] == " ".join(
        p["sentence"] for p in equity_row["rules"]
    )
    assert data_rows[0]["Cost Source"] == "actual"
    assert data_rows[0]["Section"] == "s.198 (s.112A)"
    for text in texts:
        assert f"# - {text}" in csv_text

    # MCP returns the same rules, leaves-out list and disclaimer.
    mcp = create_mcp_server(cfg)
    res = asyncio.run(
        mcp.call_tool(
            "get_realized_gains",
            {"pan": _SGB_PAN, "fy": "2026-27", "include_rows": True},
        )
    )
    sc = getattr(res, "structured_content", None)
    mcp_g = sc.get("result", sc) if isinstance(sc, dict) else res
    assert mcp_g["estimate_leaves_out"] == texts
    assert mcp_g["rules_disclaimer"] == gains["rules_disclaimer"]
    mrow = next(r for r in mcp_g["rows"] if r["section"] == "112A")
    assert mrow["rule_ids"] == equity_row["rule_ids"]
    assert mrow["rules"] == equity_row["rules"]
    assert mrow["section_label"] == "s.198 (s.112A)"
    assert mrow["cost_source"] == "actual"

    # Income: INF ISIN stored as equity is an Indian fund (s.10(35) exempt), and the CSV has the
    # rule section/status columns.
    inc = client.get(f"/api/income?fy=2019-20&pan_id={pan_id}").json()
    (event,) = inc["events"]
    assert event["rule_section"] == "10(35)" and event["rule_status"] == "verified"
    assert event["rule_ids"] == ["dividend_exempt_10_35"]
    assert event["rules"] and event["rules"][0]["sentence"] == TAX_RULES["dividend_exempt_10_35"].sentence
    assert event["assumptions"]
    assert inc["rules_disclaimer"] and "professional" in inc["rules_disclaimer"].lower()
    inc_csv = client.get(f"/api/income.csv?fy=2019-20&pan_id={pan_id}").text
    (inc_row,) = list(csv.DictReader(io.StringIO(inc_csv)))
    assert inc_row["Rule Section"] == "10(35)"
    assert inc_row["Rule Status"] == "verified"
    assert inc_row["Rule IDs"] == "dividend_exempt_10_35"


def test_income_fy_2026_27_uses_2025_act_section_numbers_and_tax_labels_do_too() -> None:
    labels = fy_tax_labels("2026-27")
    assert "196" in labels.stcg_111a_label and "111A" in labels.stcg_111a_label
    assert "198" in labels.ltcg_112a_label and "112A" in labels.ltcg_112a_label
    assert "197" in labels.ltcg_112_label and "112" in labels.ltcg_112_label
    assert "76" in labels.debt_50aa_label and "50AA" in labels.debt_50aa_label
    # Pre-2026-27 labels stay on the 1961 Act.
    old = fy_tax_labels("2025-26")
    assert "111A" in old.stcg_111a_label and "196" not in old.stcg_111a_label


def test_maturity_unknown_incomplete_row_exposes_rule_and_assumptions(tmp_path: Path) -> None:
    conn, acc = _sgb_db(tmp_path)
    with write_tx(conn):
        inst = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('sgb', 'IN0020999999', 'Unknown SGB')"
            ).lastrowid
        )
        _sgb_event(conn, acc, inst, "SGB_ISSUE", date(2018, 5, 4), "40000.00")
        _sgb_event(conn, acc, inst, "REDEMPTION", date(2026, 6, 1), "60000.00")
    rep = realized_gains(load_ledger(conn, as_of=date(2026, 12, 1)), "2026-27", _SGB_PAN)
    conn.close()
    (row,) = rep.incomplete_rows
    assert row.rule_ids == ("sgb_exempt_issue_to_maturity",)
    assert row.rule_evidence == "verified"
    assert row.cost_source == "actual"
    assert row.assumptions
    assert row.section_label is None


def test_harvest_suggestions_print_same_rule_ids_and_2025_section_numbers(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "hdata", config_dir=tmp_path / "hcfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Test Person', 1, '2016-01-01')",
            (_SGB_PAN,),
        )
        acc = int(
            conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at)"
                " VALUES ('demat', 'TestBroker', 'H1', ?, '2016-01-01')",
                (_SGB_PAN,),
            ).lastrowid
        )
        eq = _equity(conn)
        _trade(conn, acc, eq, "BUY", date(2024, 1, 1), "100", "100000")
        conn.execute(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, '2026-12-18', 'nse_bhavcopy', '2000')",
            (eq,),
        )
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    pan_id = next(p["pan_id"] for p in client.get("/api/meta").json()["pans"] if p["pan"] == _SGB_PAN)
    harvest = client.get(f"/api/gains/harvest?fy=2026-27&pan_id={pan_id}").json()
    assert harvest["rules_disclaimer"] and "professional" in harvest["rules_disclaimer"].lower()
    assert isinstance(harvest["estimate_leaves_out"], list)
    assert harvest["gain_suggestions"], harvest
    sug = harvest["gain_suggestions"][0]
    assert "ltcg_112a_from_2024" in sug["rule_ids"]
    assert "s.198 (s.112A)" in sug["section_labels"]
    assert "s.198 (s.112A)" in sug["section_labels"]
    assert sug["rules"] and all(rule["sentence"] for rule in sug["rules"])
    assert any(rule["section_label"] == "s.198 (s.112A)" for rule in sug["rules"])
    assert sug["assumptions"]
    assert sug["rule_evidence"] in {"verified", "supported", "unverified"}

    mcp = create_mcp_server(cfg)
    res = asyncio.run(
        mcp.call_tool("get_tax_harvesting", {"pan": _SGB_PAN, "fy": "2026-27"})
    )
    sc = getattr(res, "structured_content", None)
    mps = sc.get("result", sc) if isinstance(sc, dict) else res
    assert mps["estimate_leaves_out"] == harvest["estimate_leaves_out"]
    assert mps["rules_disclaimer"] == harvest["rules_disclaimer"]
    msug = mps["gain_suggestions"][0]
    assert msug["rule_ids"] == sug["rule_ids"]
    assert msug["rules"] == sug["rules"]
    assert msug["section_labels"] == sug["section_labels"]
    assert msug["assumptions"] == sug["assumptions"]
