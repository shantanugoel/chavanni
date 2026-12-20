"""The independent calculator against the agreed examples and the app (issue #28)."""

from __future__ import annotations

import ast
import json
import os
import random
import shutil
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

import pytest

from tax_calculator import calculate, money
from test_tax_cases import (
    _canonical_totals,
    _rows_diff,
    _totals_diff,
    fixture_files,
    load_case_file,
    observe_app,
)

ROOT = Path(__file__).resolve().parents[1]
CALCULATOR = Path(__file__).resolve().parent / "tax_calculator.py"
SEEDS = int(os.environ.get("TAX_CALCULATOR_SEEDS", "100"))
TOTAL_KEYS = [
    "ltcg_112a",
    "stcg_111a",
    "ltcg_112",
    "slab_gains",
    "speculative",
    "exemption_used",
    "exemption_left",
    "loss_carried_forward",
    "estimated_tax",
    "units_held",
    "cost_held",
]


def test_calculator_imports_nothing_from_chavanni() -> None:
    tree = ast.parse(CALCULATOR.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.split(".")[0] == "chavanni", alias.name
                assert not alias.name.startswith("chavanni."), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert module.split(".")[0] != "chavanni", module
            assert node.level == 0, "no relative imports in the standalone calculator"


@pytest.mark.parametrize("path", fixture_files(), ids=lambda p: p.stem)
def test_calculator_matches_agreed_examples(path: Path) -> None:
    case = load_case_file(path)
    result = calculate(case["inputs"], case["financial_year"])
    row_diff = _rows_diff(case["id"], case["expected"].get("rows", []), result["rows"])
    assert row_diff is None, row_diff
    expected_totals = case["expected"].get("totals", {})
    actual_totals = _canonical_totals(result["totals"], expected_totals)
    total_diff = _totals_diff(case["id"], expected_totals, actual_totals)
    assert total_diff is None, total_diff


# ----------------------------------------------------------------------------------------------
# Random portfolios: generator shared by the app comparison and the invariant tests
# ----------------------------------------------------------------------------------------------


def _rand_money(rng: random.Random, low: int, high: int) -> str:
    cents = rng.randint(low * 100, high * 100)
    return f"{cents / 100:.2f}"


def _sale_dates(rng: random.Random, fy: str) -> list[str]:
    if fy == "2024-25":
        choices = [
            "2024-07-22",
            "2024-07-23",
            "2024-09-10",
            "2024-12-15",
            "2025-02-20",
        ]
    elif fy == "2025-26":
        choices = ["2025-05-10", "2025-08-15", "2025-11-20", "2026-01-15", "2026-03-20"]
    else:
        choices = ["2026-05-10", "2026-07-15", "2026-09-20", "2026-10-05"]
    return sorted(rng.sample(choices, rng.randint(1, min(3, len(choices)))))


def _make_undated_case(seed: int) -> dict:
    """One dated purchase, undated statement units and several sales (issue #28 review B)."""
    rng = random.Random(seed)
    pan = "ABCDE1234F"
    account_id = "demat"
    undated = Decimal(rng.randint(5, 15))
    sale_units = [undated + Decimal(rng.randint(1, 25)) for _ in range(3)]
    buy_units = sum(sale_units, Decimal("0")) + Decimal(rng.randint(10, 50))
    buy_date = date(2022, 1, 10) + timedelta(days=rng.randint(0, 700))
    buy_price = Decimal(_rand_money(rng, 100, 1500))
    account = {
        "id": account_id,
        "pan": pan,
        "kind": "demat",
        "institution": "CDSL",
        "number": "1201",
    }
    instrument = {
        "id": "INST",
        "kind": "equity",
        "name": f"Undated Shares {seed} Ltd",
        "isin": f"INE{seed % 10000:04d}A01010",
        "facts": {"listed": True},
    }
    txs: list[dict] = [
        {
            "id": "b1",
            "date": buy_date.isoformat(),
            "account": account_id,
            "instrument": "INST",
            "type": "BUY",
            "units": str(buy_units),
            "amount": f"{buy_units * buy_price:.2f}",
            "charges": "0.00",
            "stt": _rand_money(rng, 0, 5),
            "facts": {},
        },
        {
            "id": "ob",
            "date": "2024-05-01",
            "account": account_id,
            "instrument": "INST",
            "type": "OPENING_BALANCE",
            "units": str(undated),
            "amount": "0.00",
            "charges": "0.00",
            "stt": "0.00",
            "facts": {
                "cost_known": False,
                "acquired_known": False,
                "acquired_on": None,
            },
        },
    ]
    for idx, (day, units) in enumerate(
        zip(("2025-06-10", "2025-09-15", "2025-12-10"), sale_units, strict=True), start=1
    ):
        price = Decimal(_rand_money(rng, 100, 2000))
        txs.append(
            {
                "id": f"s{idx}",
                "date": day,
                "account": account_id,
                "instrument": "INST",
                "type": "SELL",
                "units": str(units),
                "amount": f"{units * price:.2f}",
                "charges": "0.00",
                "stt": _rand_money(rng, 0, 5),
                "facts": {},
            }
        )
    return {
        "id": f"random-undated-{seed}",
        "title": f"Random undated-units sales {seed}",
        "rules": ["section-112a-exemption"],
        "financial_year": "2025-26",
        "inputs": {
            "people": [{"pan": pan, "name": "Random Person"}],
            "accounts": [account],
            "instruments": [instrument],
            "transactions": txs,
            "corporate_actions": [],
        },
        "expected": {"rows": [], "totals": {}},
    }


def _make_moved_gold_case(seed: int) -> dict:
    """A gold ETF bought in one demat, moved to another and sold 12-24 months later."""
    rng = random.Random(seed)
    pan = "ABCDE1234F"
    buy_date = date(2023, 7, 1) + timedelta(days=rng.randint(0, 300))
    out_date = buy_date + timedelta(days=25)
    in_date = buy_date + timedelta(days=26)
    sale_date = date(2025, 6, 15)
    units = Decimal(rng.randint(50, 300))
    buy_price = Decimal(_rand_money(rng, 100, 5000))
    sale_price = Decimal(_rand_money(rng, 100, 6000))
    return {
        "id": f"random-moved-gold-{seed}",
        "title": f"Random moved gold ETF {seed}",
        "rules": ["holding-periods", "corporate-actions-and-transfers"],
        "financial_year": "2025-26",
        "inputs": {
            "people": [{"pan": pan, "name": "Random Person"}],
            "accounts": [
                {
                    "id": "demat_a",
                    "pan": pan,
                    "kind": "demat",
                    "institution": "CDSL",
                    "number": "1201",
                },
                {
                    "id": "demat_b",
                    "pan": pan,
                    "kind": "demat",
                    "institution": "NSDL",
                    "number": "1202",
                },
            ],
            "instruments": [
                {
                    "id": "GOLDETF",
                    "kind": "etf",
                    "name": f"Moved Gold ETF {seed}",
                    "isin": f"INF{seed % 10000:04d}A01010",
                    "facts": {
                        "listed": True,
                        "amfi_category": "Other Scheme - Gold ETF",
                    },
                }
            ],
            "transactions": [
                {
                    "id": "t1",
                    "date": buy_date.isoformat(),
                    "account": "demat_a",
                    "instrument": "GOLDETF",
                    "type": "BUY",
                    "units": str(units),
                    "amount": f"{units * buy_price:.2f}",
                    "charges": _rand_money(rng, 0, 80),
                    "stt": _rand_money(rng, 0, 5),
                    "facts": {},
                },
                {
                    "id": "t2",
                    "date": out_date.isoformat(),
                    "account": "demat_a",
                    "instrument": "GOLDETF",
                    "type": "TRANSFER_OUT",
                    "units": str(units),
                    "amount": "0.00",
                    "charges": "0.00",
                    "stt": "0.00",
                    "facts": {},
                },
                {
                    "id": "t3",
                    "date": in_date.isoformat(),
                    "account": "demat_b",
                    "instrument": "GOLDETF",
                    "type": "TRANSFER_IN",
                    "units": str(units),
                    "amount": "0.00",
                    "charges": "0.00",
                    "stt": "0.00",
                    "facts": {},
                },
                {
                    "id": "t4",
                    "date": sale_date.isoformat(),
                    "account": "demat_b",
                    "instrument": "GOLDETF",
                    "type": "SELL",
                    "units": str(units),
                    "amount": f"{units * sale_price:.2f}",
                    "charges": _rand_money(rng, 0, 80),
                    "stt": _rand_money(rng, 0, 5),
                    "facts": {},
                },
            ],
            "corporate_actions": [],
        },
        "expected": {"rows": [], "totals": {}},
    }


def make_random_case(seed: int) -> dict:
    """A valid equity/fund portfolio with FIFO lots, rates, losses and sometimes an action."""
    if seed % 7 == 5:
        return _make_undated_case(seed)
    if seed % 7 == 6:
        return _make_moved_gold_case(seed)
    rng = random.Random(seed)
    pan = "ABCDE1234F"
    kind = rng.choice(["equity", "equity", "equity", "etf", "mutual_fund"])
    account_id = "demat" if kind in ("equity", "etf") else "folio"
    account = {
        "id": account_id,
        "pan": pan,
        "kind": "demat" if kind == "demat" else ("mf_folio" if kind == "mutual_fund" else "demat"),
        "institution": "CDSL" if kind != "mutual_fund" else "Example AMC",
        "number": "1201" if kind != "mutual_fund" else "3001",
    }
    facts: dict[str, object] = {"listed": kind != "mutual_fund"}
    if kind in ("etf", "mutual_fund"):
        facts["fund_class"] = "equity_oriented"
        facts["amfi_category"] = (
            "Equity Scheme - Large Cap Fund"
            if kind == "mutual_fund"
            else "Exchange Traded Funds (ETFs) - Equity ETF"
        )
    if rng.random() < 0.2:
        facts["fmv_31_jan_2018"] = _rand_money(rng, 100, 500)
    instrument = {
        "id": "INST",
        "kind": kind,
        "name": f"Random {kind.title()} {seed} Ltd",
        "isin": f"INE{seed % 10000:04d}A01010" if kind != "mutual_fund" else f"INF{seed % 10000:04d}A01010",
        "facts": facts,
    }
    fy = rng.choice(["2024-25", "2025-26", "2026-27"])
    sales_dates = _sale_dates(rng, fy)
    # Buys are before the sales, some before 1 Feb 2018 so the 31-Jan-2018 value can apply.
    buy_dates: list[str] = []
    if rng.random() < 0.25:
        buy_dates.append("2017-06-01")
    early_start = date(2021, 1, 10)
    early_end = date(2024, 3, 31)
    span = (early_end - early_start).days
    for _ in range(rng.randint(2, 4)):
        buy_dates.append((early_start + timedelta(days=rng.randint(0, span))).isoformat())
    buy_dates = sorted(set(buy_dates))
    txs: list[dict] = []
    total_bought = Decimal("0")
    for idx, d in enumerate(buy_dates):
        units = Decimal(rng.randint(10, 200))
        price = Decimal(_rand_money(rng, 20, 1500))
        amount = units * price
        total_bought += units
        txs.append(
            {
                "id": f"b{idx + 1}",
                "date": d,
                "account": account_id,
                "instrument": "INST",
                "type": "BUY",
                "units": str(units),
                "amount": f"{amount:.2f}",
                "charges": _rand_money(rng, 0, 40),
                "stt": _rand_money(rng, 0, 5),
                "facts": {},
            }
        )
    actions: list[dict] = []
    held_after = total_bought
    if rng.random() < 0.25:
        ex = date(2024, 6, 1) if fy in ("2024-25", "2025-26", "2026-27") else date(2023, 6, 1)
        if all(date.fromisoformat(d) < ex for d in buy_dates) and date.fromisoformat(sales_dates[0]) > ex:
            ratio = rng.choice(["2:1", "1:2"])
            num, den = (Decimal(x) for x in ratio.split(":"))
            actions.append(
                {
                    "id": "c1",
                    "instrument": "INST",
                    "kind": "SPLIT",
                    "ex_date": ex.isoformat(),
                    "record_date": None,
                    "allotment_date": None,
                    "ratio": ratio,
                    "resulting_instrument": None,
                    "cost_share_percent": None,
                }
            )
            held_after = held_after * num / den
            if kind in ("equity", "etf"):
                held_after = held_after.to_integral_value(rounding=ROUND_FLOOR)
    elif rng.random() < 0.25:
        ex = date(2024, 6, 1) if fy in ("2024-25", "2025-26", "2026-27") else date(2023, 6, 1)
        if all(date.fromisoformat(d) < ex for d in buy_dates) and date.fromisoformat(sales_dates[0]) > ex + timedelta(days=5):
            ratio = rng.choice(["1:2", "1:1"])
            num, den = (Decimal(x) for x in ratio.split(":"))
            bonus = held_after * num / den
            if kind in ("equity", "etf"):
                bonus = bonus.to_integral_value(rounding=ROUND_FLOOR)
            held_after += bonus
            actions.append(
                {
                    "id": "c1",
                    "instrument": "INST",
                    "kind": "BONUS",
                    "ex_date": ex.isoformat(),
                    "record_date": None,
                    "allotment_date": (ex + timedelta(days=4)).isoformat(),
                    "ratio": ratio,
                    "resulting_instrument": None,
                    "cost_share_percent": None,
                }
            )
    # Same-day speculative pair in some seeds.
    if rng.random() < 0.25 and date.fromisoformat(sales_dates[0]) > date(2024, 6, 1):
        day = (date.fromisoformat(sales_dates[0]) - timedelta(days=1)).isoformat()
        units = Decimal(rng.randint(1, 5))
        price = Decimal(_rand_money(rng, 20, 1500))
        txs.append(
            {
                "id": "sb",
                "date": day,
                "account": account_id,
                "instrument": "INST",
                "type": "BUY",
                "units": str(units),
                "amount": f"{units * price:.2f}",
                "charges": _rand_money(rng, 0, 10),
                "stt": _rand_money(rng, 0, 2),
                "facts": {},
            }
        )
        txs.append(
            {
                "id": "ss",
                "date": day,
                "account": account_id,
                "instrument": "INST",
                "type": "SELL",
                "units": str(units),
                "amount": f"{units * price * Decimal('1.02'):.2f}",
                "charges": _rand_money(rng, 0, 10),
                "stt": _rand_money(rng, 0, 2),
                "facts": {},
            }
        )
    sale_budget = held_after
    for idx, d in enumerate(sales_dates):
        if sale_budget <= Decimal("1"):
            break
        # Keep at least one unit for a later sale; the last sale may sell all that is left.
        max_units = int(sale_budget) if idx == len(sales_dates) - 1 else max(1, int(sale_budget) // 2)
        units = Decimal(rng.randint(1, max_units))
        sale_budget -= units
        price = Decimal(_rand_money(rng, 10, 1800))
        txs.append(
            {
                "id": f"s{idx + 1}",
                "date": d,
                "account": account_id,
                "instrument": "INST",
                "type": "SELL",
                "units": str(units),
                "amount": f"{units * price:.2f}",
                "charges": _rand_money(rng, 0, 40),
                "stt": _rand_money(rng, 0, 5),
                "facts": {},
            }
        )
    return {
        "id": f"random-{seed}",
        "title": f"Random portfolio {seed}",
        "rules": ["section-112a-exemption"],
        "financial_year": fy,
        "inputs": {
            "people": [{"pan": pan, "name": "Random Person"}],
            "accounts": [account],
            "instruments": [instrument],
            "transactions": txs,
            "corporate_actions": actions,
        },
        "expected": {"rows": [], "totals": {}},
    }


def test_calculator_matches_app_over_generated_portfolios(tmp_path: Path) -> None:
    for seed in range(SEEDS):
        case = make_random_case(seed)
        calc = calculate(case["inputs"], case["financial_year"])
        work = tmp_path / f"seed_{seed}"
        observed = observe_app(case, work, totals_keys=TOTAL_KEYS)
        shutil.rmtree(work, ignore_errors=True)
        row_diff = _rows_diff(case["id"], calc["rows"], observed["rows"])
        assert row_diff is None, f"seed {seed}\n{row_diff}\ninputs: {json.dumps(case['inputs'])}"
        expected_totals = {k: calc["totals"][k] for k in TOTAL_KEYS}
        actual_totals = _canonical_totals(observed["totals"], expected_totals)
        total_diff = _totals_diff(f"seed {seed}", expected_totals, actual_totals)
        assert total_diff is None, f"seed {seed}\n{total_diff}\ninputs: {json.dumps(case['inputs'])}"


# ----------------------------------------------------------------------------------------------
# Invariants that must hold for any portfolio
# ----------------------------------------------------------------------------------------------


def _simple_case(seed: int) -> dict:
    """A buys/sells-only equity portfolio with no corporate actions or grandfathering."""
    rng = random.Random(seed)
    pan = "ABCDE1234F"
    instrument = {
        "id": "INST",
        "kind": "equity",
        "name": f"Invariant Shares {seed} Ltd",
        "isin": f"INE{seed % 10000:04d}A01010",
        "facts": {"listed": True},
    }
    account = {
        "id": "demat",
        "pan": pan,
        "kind": "demat",
        "institution": "CDSL",
        "number": "1201",
    }
    txs = []
    total_buy_units = Decimal("0")
    n = 0
    for i in range(rng.randint(2, 4)):
        n += 1
        units = Decimal(rng.randint(10, 100))
        price = Decimal(_rand_money(rng, 10, 500))
        total_buy_units += units
        txs.append(
            {
                "id": f"b{i}",
                "date": f"2023-{rng.randint(1, 9):02d}-{rng.randint(1, 28):02d}",
                "account": "demat",
                "instrument": "INST",
                "type": "BUY",
                "units": str(units),
                "amount": f"{units * price:.2f}",
                "charges": _rand_money(rng, 0, 20),
                "stt": _rand_money(rng, 0, 3),
                "facts": {},
            }
        )
    remaining = total_buy_units
    sells = rng.randint(1, 3)
    for i in range(sells):
        if remaining <= 0:
            break
        units = Decimal(rng.randint(1, int(remaining)))
        remaining -= units
        price = Decimal(_rand_money(rng, 10, 700))
        txs.append(
            {
                "id": f"s{i}",
                "date": f"2025-{rng.randint(4, 12):02d}-{rng.randint(1, 28):02d}",
                "account": "demat",
                "instrument": "INST",
                "type": "SELL",
                "units": str(units),
                "amount": f"{units * price:.2f}",
                "charges": _rand_money(rng, 0, 20),
                "stt": _rand_money(rng, 0, 3),
                "facts": {},
            }
        )
    return {
        "id": f"invariant-{seed}",
        "title": f"Invariant {seed}",
        "rules": ["section-112a-exemption"],
        "financial_year": "2025-26",
        "inputs": {
            "people": [{"pan": pan, "name": "Random Person"}],
            "accounts": [account],
            "instruments": [instrument],
            "transactions": sorted(txs, key=lambda t: (t["date"], t["id"])),
            "corporate_actions": [],
        },
        "expected": {"rows": [], "totals": {}},
    }


def test_random_portfolios_conserve_units_and_cost(tmp_path: Path) -> None:
    from chavanni.core.ledger.engine import replay_lots
    from chavanni.core.tax.gains import realized_gains
    from test_tax_cases import load_case

    for seed in range(25):
        case = _simple_case(seed)
        loaded = load_case(case, tmp_path / f"seed_{seed}")
        try:
            rep = replay_lots(loaded.ledger)
            report = realized_gains(loaded.ledger, "2025-26", "ABCDE1234F", replay=loaded.replay)
            bought_units = sum(
                (
                    Decimal(t["units"])
                    for t in case["inputs"]["transactions"]
                    if t["type"] == "BUY"
                ),
                Decimal("0"),
            )
            sold_units = sum((r.units for r in report.rows), Decimal("0")) + sum(
                (r.units for r in report.speculative_rows), Decimal("0")
            )
            held_units = sum((lot.remaining_units for lot in rep.open_lots), Decimal("0"))
            assert sold_units + held_units == bought_units, seed
            spent = sum(
                (
                    Decimal(t["amount"]) + Decimal(t["charges"])
                    for t in case["inputs"]["transactions"]
                    if t["type"] == "BUY"
                ),
                Decimal("0"),
            )
            closed_cost = sum((r.cost_of_acquisition for r in report.rows), Decimal("0")) + sum(
                (r.buy_amount + r.buy_fees for r in report.speculative_rows), Decimal("0")
            )
            held_cost = sum((lot.cost_with_fees for lot in rep.open_lots), Decimal("0"))
            assert abs(closed_cost + held_cost - spent) <= Decimal("0.05"), (
                seed,
                closed_cost,
                held_cost,
                spent,
            )
            # The independent calculator gives the same conservation.
            calc = calculate(case["inputs"], case["financial_year"])
            calc_sold = sum(
                (
                    Decimal(r["units"])
                    for r in calc["rows"]
                    if r["term"] != "UNKNOWN"
                ),
                Decimal("0"),
            )
            assert calc_sold + Decimal(calc["totals"]["units_held"]) == bought_units, seed
        finally:
            loaded.conn.close()


def test_random_rows_add_up_to_totals_and_calculator(tmp_path: Path) -> None:
    from chavanni.core.tax.gains import realized_gains
    from test_tax_cases import load_case

    for seed in range(40):
        case = make_random_case(seed)
        loaded = load_case(case, tmp_path / f"seed_{seed}")
        try:
            rep = realized_gains(
                loaded.ledger, case["financial_year"], "ABCDE1234F", replay=loaded.replay
            )
            section_sums = {
                "112A": Decimal("0"),
                "111A": Decimal("0"),
                "112": Decimal("0"),
                "SLAB": Decimal("0"),
            }
            for row in rep.rows:
                key = "SLAB" if row.section in ("SLAB", "50AA") else row.section
                section_sums[key] += row.gain
            assert section_sums["112A"] == rep.ltcg_112a_gain, seed
            assert section_sums["111A"] == rep.stcg_111a_gain, seed
            assert section_sums["112"] == rep.ltcg_112_gain, seed
            assert section_sums["SLAB"] == rep.stcg_slab_gain, seed
            assert sum((r.gain for r in rep.speculative_rows), Decimal("0")) == rep.speculative_gain, seed
            assert rep.ltcg_112a_exemption_used <= rep.ltcg_112a_exemption_limit, seed
            calc = calculate(case["inputs"], case["financial_year"])
            calc_sections = {
                "112A": Decimal("0"),
                "111A": Decimal("0"),
                "112": Decimal("0"),
                "SLAB": Decimal("0"),
            }
            for row in calc["rows"]:
                if row["section"] in calc_sections:
                    calc_sections[row["section"]] += Decimal(str(row["gain"]))
            assert calc_sections["112A"] == Decimal(str(calc["totals"]["ltcg_112a"])), seed
            assert calc_sections["111A"] == Decimal(str(calc["totals"]["stcg_111a"])), seed
            assert calc_sections["112"] == Decimal(str(calc["totals"]["ltcg_112"])), seed
            assert calc_sections["SLAB"] == Decimal(str(calc["totals"]["slab_gains"])), seed
        finally:
            loaded.conn.close()


def test_import_order_does_not_change_the_tax_result(tmp_path: Path) -> None:
    from chavanni.core.config import Config
    from chavanni.core.db.connect import connect_rw, write_tx
    from chavanni.core.db.migrate import migrate
    from chavanni.core.ingest.pipeline import commit_import, preview_import
    from chavanni.core.ledger.engine import load_ledger
    from chavanni.core.tax.gains import realized_gains

    def make_csv(name: str, rows: list[tuple[str, str, str, str]]) -> bytes:
        lines = ["account,pan,kind,isin,name,event_type,trade_date,quantity,price,amount,fees"]
        for etype, d, units, amount in rows:
            price = Decimal(amount) / Decimal(units)
            lines.append(
                f"ACC1,ABCDE1234F,equity,INE200A01011,Order Test Ltd,{etype},{d},{units},{price:.2f},{amount},0.00"
            )
        return ("\n".join(lines) + "\n").encode()

    runs = 0

    def run_order(order: list[bytes]) -> tuple[list[tuple], tuple]:
        nonlocal runs
        runs += 1
        cfg = Config.load(
            data_dir=tmp_path / f"order-{runs}" / "data",
            config_dir=tmp_path / f"order-{runs}" / "cfg",
        )
        cfg.ensure_dirs()
        migrate(cfg.db_path)
        conn = connect_rw(cfg.db_path)
        try:
            with write_tx(conn):
                conn.execute(
                    "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F', 'Person', 1, '2026-01-01')"
                )
            for idx, raw in enumerate(order):
                prev = preview_import(conn, raw, f"order-{idx}.csv")
                commit_import(
                    conn,
                    cfg,
                    prev,
                    raw,
                    pan_confirmations={u.account_key: "ABCDE1234F" for u in prev.unconfirmed_accounts},
                )
            ledger = load_ledger(conn, as_of=date(2026, 12, 18))
            rep = realized_gains(ledger, "2025-26", "ABCDE1234F")
            rows = sorted(
                (
                    r.sell_date.isoformat(),
                    r.acq_date.isoformat(),
                    str(r.units),
                    str(r.cost_of_acquisition),
                    str(r.sale_consideration),
                    str(r.gain),
                    r.term,
                    r.section,
                    str(r.tax_rate_pct),
                    r.rule_evidence,
                )
                for r in rep.rows
            )
            totals = (
                str(rep.ltcg_112a_gain),
                str(rep.stcg_111a_gain),
                str(rep.ltcg_112_gain),
                str(rep.stcg_slab_gain),
                str(rep.ltcg_112a_exemption_used),
                str(rep.estimated_stcg_111a_tax + rep.estimated_ltcg_112a_tax + rep.estimated_ltcg_112_tax),
            )
            return rows, totals
        finally:
            conn.close()

    for seed in range(6):
        rng = random.Random(seed)
        buys: list[tuple[str, str, str, str]] = []
        for d in ["2024-05-10", "2024-06-10", "2024-07-10", "2024-08-10"]:
            units = str(rng.randint(10, 50))
            amount = f"{Decimal(units) * Decimal(_rand_money(rng, 50, 200)):.2f}"
            buys.append(("BUY", d, units, amount))
        sells = [
            ("SELL", "2025-05-10", str(rng.randint(5, 20)), ""),
            ("SELL", "2025-06-10", str(rng.randint(5, 20)), ""),
        ]
        sells = [
            (et, d, u, f"{Decimal(u) * Decimal(_rand_money(rng, 50, 250)):.2f}")
            for et, d, u, _ in sells
        ]
        # Each file has its own buys before its sale; together FIFO depends on both files.
        file_a = make_csv("a", [buys[0], buys[2], sells[0]])
        file_b = make_csv("b", [buys[1], buys[3], sells[1]])
        first = run_order([file_a, file_b])
        second = run_order([file_b, file_a])
        assert first == second, (seed, first, second)



def test_random_portfolios_include_undated_repeated_sales_and_moved_gold_etf() -> None:
    undated = make_random_case(5)
    assert undated["id"] == "random-undated-5"
    result = calculate(undated["inputs"], undated["financial_year"])
    assert any(r.get("term") == "UNKNOWN" for r in result["rows"])
    assert any(r.get("evidence") == "Verified" for r in result["rows"])
    undated_units = Decimal(
        next(t["units"] for t in undated["inputs"]["transactions"] if t["type"] == "OPENING_BALANCE")
    )
    unknown_units = sum(
        (Decimal(r["units"]) for r in result["rows"] if r.get("term") == "UNKNOWN"),
        Decimal("0"),
    )
    # Repeated sales cannot mark more units of one purchase than the undated units count.
    assert Decimal("0") < unknown_units <= undated_units

    moved = make_random_case(6)
    assert moved["id"] == "random-moved-gold-6"
    moved_result = calculate(moved["inputs"], moved["financial_year"])
    assert len(moved_result["rows"]) == 1
    row = moved_result["rows"][0]
    assert row["section"] == "112" and row["rate_percent"] == "12.5"
    assert row["evidence"] == "Unverified"


def test_money_rounds_exact_half_paisa_up_on_both_sides() -> None:
    assert money(Decimal("7.675")) == Decimal("7.68")
    assert money(Decimal("-7.675")) == Decimal("-7.68")
    assert money(Decimal("10111.565")) == Decimal("10111.57")
