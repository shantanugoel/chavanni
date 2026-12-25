"""Rupees, units, codes and tax notes read the same in Python and in the browser."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from decimal import Decimal as D
from pathlib import Path

from chavanni.core import labels
from chavanni.core.ledger.quality import (
    COST_UNKNOWN,
    PRICE_MISSING,
    SGB_MATURITY_UNKNOWN,
    build_quality,
    make_reason,
)
from chavanni.core.number_format import format_inr, format_units
from chavanni.core.tax import bonus_stripping, gains, rules

ROOT = Path(__file__).resolve().parents[2]

_PARITY_SCRIPT = """
import { readFileSync } from "node:fs";
import * as labels from "./frontend/src/lib/labels.ts";
import { groupDigits } from "./frontend/src/lib/units.ts";
import { plainTaxNote } from "./frontend/src/lib/tax.ts";

const input = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify({
  units: input.values.map(groupDigits),
  accountKinds: labels.ACCOUNT_KIND_LABELS,
  instrumentKinds: labels.INSTRUMENT_KIND_LABELS,
  eventTypes: input.codes.map(labels.eventTypeLabel),
  plainNotes: input.notes.map(plainTaxNote),
}));
"""


def test_amounts_and_units_are_grouped_and_rounded_like_every_other_figure() -> None:
    assert format_inr(D("49398115.2"), 2) == "₹4,93,98,115.20"
    assert format_inr(D("999")) == "₹999"
    assert format_inr(D("0.125"), 2) == "₹0.13"
    assert format_inr(D("1999.99")) == "₹2,000"
    assert format_inr(D("-150000"), 2) == "−₹1,50,000.00"
    assert format_inr(D("-0.004"), 2) == "₹0.00"
    assert format_units(D("1234567.8900")) == "12,34,567.89"
    assert format_units(D("4500"), 4) == "4,500.0000"


def test_python_and_browser_agree_on_units_labels_and_plain_tax_notes() -> None:
    values = ["1234567.8912345", "-150000.5", "999", "100000", "0.00005"]
    codes = ["OPENING_LOT", "SWITCH_IN_MERGER", "SGB_ISSUE", "RSU_VEST", "BUY"]
    notes = [
        value
        for module in (rules, gains, bonus_stripping)
        for name, value in vars(module).items()
        if name.endswith("_NOTE") and isinstance(value, str)
    ]
    for start in range(rules.RULE_TABLE_FIRST_FY_START - 1, rules.RULE_TABLE_LAST_FY_START + 1):
        fy = f"{start}-{(start + 1) % 100:02d}"
        table = rules.fy_tax_labels(fy)
        notes += [table.stcg_111a_note, table.ltcg_112a_note, table.ltcg_112_note, table.debt_50aa_note]
        notes.append(gains.loss_set_off_note(fy))
    notes.append(bonus_stripping.bonus_cost_adjustment_note(D("1500")))
    assert sum("docs/" in n for n in notes) > 20

    node = shutil.which("node")
    assert node is not None, "node is required to test the frontend helpers"
    result = subprocess.run(
        [node, "--input-type=module", "-e", _PARITY_SCRIPT],
        cwd=ROOT,
        input=json.dumps({"values": values, "codes": codes, "notes": notes}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    browser = json.loads(result.stdout)

    assert browser["units"] == [format_units(D(v)) for v in values]
    assert browser["accountKinds"] == labels.ACCOUNT_KIND_LABELS
    assert browser["instrumentKinds"] == labels.INSTRUMENT_KIND_LABELS
    assert browser["eventTypes"] == [labels.event_type_label(c) for c in codes]

    plain = [labels.without_rule_refs(n) for n in notes]
    assert browser["plainNotes"] == plain
    for note, text in zip(notes, plain, strict=True):
        assert "docs/" not in text
        assert text.count("(") == text.count(")"), note
        assert not re.search(r"\s[.,;)]|\(\s", text), note


def test_a_holding_without_a_price_says_so_whatever_else_is_missing() -> None:
    price, dates = make_reason(PRICE_MISSING), make_reason(SGB_MATURITY_UNKNOWN)
    assert build_quality([price, dates]).label == build_quality([price]).label
    assert build_quality([make_reason(COST_UNKNOWN), dates]).label != build_quality([price]).label
