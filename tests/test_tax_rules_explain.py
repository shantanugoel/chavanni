"""Issue #23: one rule table with evidence levels and anchors checked against docs/tax-rules.md."""

from __future__ import annotations

import re
from pathlib import Path

from chavanni.core.tax.rules import (
    EVIDENCE_LABELS,
    TAX_RULES,
    estimate_leaves_out,
    rule_evidence_for,
    rules_payload,
)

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

import sqlite3
from datetime import date
from decimal import Decimal
from itertools import count

from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger
from chavanni.core.ledger.quality import SGB_MATURITY_UNKNOWN
from chavanni.core.sgb import effective_sgb_details
from chavanni.core.tax.gains import realized_gains
from chavanni.core.tax.rules import classify_disposal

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
