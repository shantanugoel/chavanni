"""Cross-language parity: frontend eventEdit.ts hints match the Python edit_event API (issue #74)."""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.mutations import edit_event

ROOT = Path(__file__).resolve().parents[2]

_PARITY_SCRIPT = r"""
import { readFileSync } from "node:fs";
import { editEventChanges, eventEditHint } from "./frontend/src/lib/eventEdit.ts";
const cases = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify(cases.map(([original, draft, kind]) => ({
  sent: editEventChanges(original, draft, kind),
  hint: eventEditHint(original, draft, kind),
}))));
"""
_EDIT_TYPES = (
    "BUY", "SELL", "REDEMPTION", "SWITCH_IN", "SWITCH_OUT", "DIVIDEND_REINVEST", "SGB_ISSUE",
    "RSU_VEST", "OPENING_LOT", "TRANSFER_IN", "TRANSFER_OUT", "DIVIDEND",
)
_KIND_EDIT_TYPES = {
    "equity": ("BUY", "SELL", "OPENING_LOT", "DIVIDEND", "TRANSFER_IN", "TRANSFER_OUT", "RSU_VEST"),
    "mutual_fund": (
        "BUY", "SELL", "OPENING_LOT", "DIVIDEND", "TRANSFER_IN", "TRANSFER_OUT",
        "SWITCH_IN", "SWITCH_OUT", "REDEMPTION", "DIVIDEND_REINVEST",
    ),
    "sgb": ("SGB_ISSUE", "BUY", "SELL", "OPENING_LOT", "TRANSFER_IN", "TRANSFER_OUT", "REDEMPTION"),
}
_LONG_PRICE = "3333.333333333333333333333333"


def _kind_for_type(ev_type: str) -> str:
    if ev_type in ("REDEMPTION", "SWITCH_IN", "SWITCH_OUT", "DIVIDEND_REINVEST"):
        return "mutual_fund"
    if ev_type == "SGB_ISSUE":
        return "sgb"
    return "equity"


def _random_edits(rng: random.Random, count: int) -> list[tuple[dict[str, str], dict[str, str], str]]:
    cases = []
    for _ in range(count):
        ev_type = rng.choice(_EDIT_TYPES)
        kind = _kind_for_type(ev_type)
        qty = rng.choice(["10.0000", "3", "0.00000001", "1000000000", "593.152"])
        price = rng.choice(["50.00", "185.45", "12.3456789012", _LONG_PRICE, "0.00", "1"])
        exact = Decimal(qty) * Decimal(price)
        amount = rng.choice([f"{exact:.2f}", f"{exact:.8f}", "0.00", "500.00", "0.01"])
        original = {
            "event_type": ev_type,
            "trade_date": "2024-06-03",
            "quantity": qty,
            "price": price,
            "amount": amount,
            "fees": "0.00",
        }
        draft = dict(original)
        for key in rng.sample(["quantity", "price", "amount", "fees"], rng.choice([1, 1, 1, 2, 3])):
            draft[key] = rng.choice(
                ["0", "0.01", "0.00000001", "20", "51", "185.5", "1000000000", "999999999999999",
                 "1e5", "1,000", "-1", "1.123456789", "", original[key], original[key] + "0",
                 f"{Decimal(draft['quantity']) * Decimal('50.6'):.4f}"
                 if re.fullmatch(r"[0-9.]+", draft["quantity"]) else "506"]
            )
        if rng.random() < 0.25:
            draft["event_type"] = rng.choice(_KIND_EDIT_TYPES[kind])
        cases.append((original, draft, kind))
    return cases


def test_edit_hint_matches_the_api_on_random_edits(tmp_path: Path) -> None:
    """The live hint says exactly what the API does: the same error, or the price/amount stored."""
    cases = _random_edits(random.Random(107), 240)
    node = shutil.which("node")
    assert node is not None, "node is required to test the frontend helpers"
    out = subprocess.run(
        [node, "--input-type=module", "-e", _PARITY_SCRIPT],
        cwd=ROOT,
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    results = json.loads(out.stdout)

    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    ids = []
    with write_tx(conn):
        acc = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, created_at) "
            "VALUES ('demat', 'TestBroker', 'ACC-1', '2026-01-01')"
        ).lastrowid
        for i, (original, _draft, kind) in enumerate(cases):
            inst = conn.execute(
                "INSERT INTO instruments (kind, name) VALUES (?, ?)", (kind, f"Company {i}")
            ).lastrowid
            ids.append(
                conn.execute(
                    """
                    INSERT INTO ledger_events (
                        event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                        fees, source_kind, dedup_key, occurrence_index, detail, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, 0, '{}', '2026-01-01')
                    """,
                    (
                        original["event_type"], acc, inst, original["trade_date"],
                        original["quantity"], original["price"], original["amount"],
                        original["fees"], f"parity-{i}",
                    ),
                ).lastrowid
            )

    problems = []
    seen = {"error": 0, "price": 0, "amount": 0, "none": 0}
    for (original, draft, _kind), result, event_id in zip(cases, results, ids, strict=True):
        hint = result["hint"]
        try:
            stored = edit_event(conn, event_id, **result["sent"], confirm_shortfall=True)
        except ValueError as exc:
            seen["error"] += 1
            if hint != str(exc):
                problems.append((original, draft, f"API: {exc}", f"hint: {hint}"))
            continue
        match = re.fullmatch(r"(Price|Amount) will become \u20b9([0-9,.]+)", hint or "")
        if hint is None:
            seen["none"] += 1
            if draft["event_type"] == "DIVIDEND":
                agrees = Decimal(str(stored["amount"])) == Decimal(draft["amount"])
                if original["event_type"] != "DIVIDEND":
                    agrees = agrees and (
                        Decimal(str(stored["quantity"])) == Decimal("1")
                        and Decimal(str(stored["price"])) == Decimal("1")
                        and Decimal(str(stored["fees"])) == Decimal("0")
                    )
            else:
                agrees = all(
                    Decimal(str(stored[k])) == Decimal(draft[k]) for k in ("price", "amount")
                )
        elif match:
            field = match.group(1).lower()
            seen[field] += 1
            shown = Decimal(match.group(2).replace(",", ""))
            actual = Decimal(str(stored[field]))
            agrees = abs(shown - actual) <= max(Decimal("0.005"), actual * Decimal("1e-14"))
        else:
            agrees = False
        if not agrees:
            problems.append((original, draft, f"API stored: {stored}", f"hint: {hint}"))
    conn.close()
    assert problems == [], f"{len(problems)} mismatches, first: {problems[0]}"
    assert min(seen.values()) >= 10, seen
