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
