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

from tests.support.independent_tax_calculator import calculate, money
from tests.tax.test_tax_cases import (
    _canonical_totals,
    _rows_diff,
    _totals_diff,
    fixture_files,
    load_case_file,
    observe_app,
)

ROOT = Path(__file__).resolve().parents[2]
CALCULATOR = Path(__file__).resolve().parents[1] / "support" / "independent_tax_calculator.py"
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
    table = {
        "2017-18": ["2017-06-15", "2017-11-10", "2018-02-15", "2018-03-20"],
        "2018-19": ["2018-04-20", "2018-08-15", "2018-12-10", "2019-02-25"],
        "2021-22": ["2021-05-15", "2021-09-10", "2022-01-20", "2022-03-15"],
        "2023-24": ["2023-05-10", "2023-09-20", "2024-01-15", "2024-03-10"],
        "2024-25": ["2024-07-22", "2024-07-23", "2024-09-10", "2024-12-15", "2025-02-20"],
        "2025-26": ["2025-05-10", "2025-08-15", "2025-11-20", "2026-01-15", "2026-03-20"],
        "2026-27": ["2026-05-10", "2026-07-15", "2026-09-20", "2026-10-05"],
    }
    choices = table[fy]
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
        "isin": f"INE{seed % 10000:04d}01010",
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
                    "isin": f"INF{seed % 10000:04d}01010",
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


def _make_multi_instrument_cross_section_case(seed: int) -> dict:
    """Two instruments (equity + non-equity MF/gold ETF) with cross-section gains and losses (#377)."""
    rng = random.Random(seed)
    pan = "ABCDE1234F"
    fy = rng.choice(["2018-19", "2021-22", "2023-24", "2024-25", "2025-26", "2026-27"])
    fy_start = int(fy.split("-")[0])
    s_dates = _sale_dates(rng, fy)
    sale_d1 = s_dates[0]
    sale_d2 = s_dates[-1]
    eq_buy_long = date(fy_start - 2, 4, 15).isoformat()
    eq_buy_short = date(fy_start, 4, 2).isoformat()
    if eq_buy_short >= sale_d1:
        eq_buy_short = date(fy_start - 1, 11, 15).isoformat()
    debt_buy = date(fy_start - 4, 5, 10).isoformat()
    eq_u1, eq_u2 = Decimal(rng.randint(20, 80)), Decimal(rng.randint(20, 80))
    debt_u = Decimal(rng.randint(30, 100))
    eq_p1 = Decimal(_rand_money(rng, 80, 400))
    eq_p2 = Decimal(_rand_money(rng, 100, 500))
    eq_sell_p = Decimal(_rand_money(rng, 40, 600))
    debt_p = Decimal(_rand_money(rng, 100, 300))
    debt_sell_p = Decimal(_rand_money(rng, 50, 450))
    eq_facts: dict[str, object] = {"listed": True}
    if fy_start <= 2021:
        eq_facts["fmv_31_jan_2018"] = _rand_money(rng, 120, 350)
    return {
        "id": f"random-cross-section-{seed}",
        "title": f"Random cross-section portfolio {seed}",
        "rules": ["loss-set-off", "section-112a-exemption"],
        "financial_year": fy,
        "inputs": {
            "people": [{"pan": pan, "name": "Random Person"}],
            "accounts": [
                {"id": "demat", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"},
                {"id": "folio", "pan": pan, "kind": "mf_folio", "institution": "Example AMC", "number": "3001"},
            ],
            "instruments": [
                {
                    "id": "EQ1",
                    "kind": "equity",
                    "name": f"Cross Equity {seed} Ltd",
                    "isin": f"INE{seed % 10000:04d}01011",
                    "facts": eq_facts,
                },
                {
                    "id": "DEBT1",
                    "kind": "mutual_fund",
                    "name": f"Cross Gold Fund {seed}",
                    "isin": f"INF{seed % 10000:04d}01012",
                    "facts": {"listed": False, "fund_class": "other"},
                },
            ],
            "transactions": [
                {
                    "id": "b1", "date": eq_buy_long, "account": "demat", "instrument": "EQ1",
                    "type": "BUY", "units": str(eq_u1), "amount": f"{eq_u1 * eq_p1:.2f}",
                    "charges": _rand_money(rng, 0, 25), "stt": _rand_money(rng, 0, 5), "facts": {},
                },
                {
                    "id": "b2", "date": eq_buy_short, "account": "demat", "instrument": "EQ1",
                    "type": "BUY", "units": str(eq_u2), "amount": f"{eq_u2 * eq_p2:.2f}",
                    "charges": _rand_money(rng, 0, 25), "stt": _rand_money(rng, 0, 5), "facts": {},
                },
                {
                    "id": "b3", "date": debt_buy, "account": "folio", "instrument": "DEBT1",
                    "type": "BUY", "units": str(debt_u), "amount": f"{debt_u * debt_p:.2f}",
                    "charges": "0.00", "stt": "0.00", "facts": {},
                },
                {
                    "id": "s1", "date": sale_d1, "account": "demat", "instrument": "EQ1",
                    "type": "SELL", "units": str(eq_u1 + eq_u2 // 2),
                    "amount": f"{(eq_u1 + eq_u2 // 2) * eq_sell_p:.2f}",
                    "charges": _rand_money(rng, 0, 25), "stt": _rand_money(rng, 0, 5), "facts": {},
                },
                {
                    "id": "s2", "date": sale_d2, "account": "folio", "instrument": "DEBT1",
                    "type": "REDEMPTION", "units": str(debt_u),
                    "amount": f"{debt_u * debt_sell_p:.2f}",
                    "charges": "0.00", "stt": "0.00", "facts": {},
                },
            ],
            "corporate_actions": [],
        },
        "expected": {"rows": [], "totals": {}},
    }


def _make_multi_pan_case(seed: int) -> dict:
    """Two PANs with independent 112A exemptions and loss isolation (#377)."""
    rng = random.Random(seed)
    fy = rng.choice(["2023-24", "2024-25", "2025-26"])
    fy_start = int(fy.split("-")[0])
    s_dates = _sale_dates(rng, fy)
    buy_a = date(fy_start - 2, 5, 10).isoformat()
    buy_b = date(fy_start - 2, 6, 10).isoformat()
    ua, ub = Decimal(rng.randint(100, 300)), Decimal(rng.randint(100, 300))
    pa = Decimal(_rand_money(rng, 500, 1200))
    pb = Decimal(_rand_money(rng, 500, 1200))
    sa = Decimal(_rand_money(rng, 300, 2200))
    sb = Decimal(_rand_money(rng, 300, 2200))
    return {
        "id": f"random-multi-pan-{seed}",
        "title": f"Random two-PAN portfolio {seed}",
        "rules": ["section-112a-exemption", "loss-set-off"],
        "financial_year": fy,
        "inputs": {
            "people": [
                {"pan": "ABCDE1234F", "name": "Person A"},
                {"pan": "FGHIJ5678K", "name": "Person B"},
            ],
            "accounts": [
                {"id": "demat_a", "pan": "ABCDE1234F", "kind": "demat", "institution": "CDSL", "number": "1201"},
                {"id": "demat_b", "pan": "FGHIJ5678K", "kind": "demat", "institution": "NSDL", "number": "1202"},
            ],
            "instruments": [
                {
                    "id": "EQA",
                    "kind": "equity",
                    "name": f"Family Share {seed} Ltd",
                    "isin": f"INE{seed % 10000:04d}01013",
                    "facts": {"listed": True},
                }
            ],
            "transactions": [
                {
                    "id": "ba", "date": buy_a, "account": "demat_a", "instrument": "EQA",
                    "type": "BUY", "units": str(ua), "amount": f"{ua * pa:.2f}",
                    "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
                },
                {
                    "id": "bb", "date": buy_b, "account": "demat_b", "instrument": "EQA",
                    "type": "BUY", "units": str(ub), "amount": f"{ub * pb:.2f}",
                    "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
                },
                {
                    "id": "sa", "date": s_dates[0], "account": "demat_a", "instrument": "EQA",
                    "type": "SELL", "units": str(ua), "amount": f"{ua * sa:.2f}",
                    "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
                },
                {
                    "id": "sb", "date": s_dates[-1], "account": "demat_b", "instrument": "EQA",
                    "type": "SELL", "units": str(ub), "amount": f"{ub * sb:.2f}",
                    "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
                },
            ],
            "corporate_actions": [],
        },
        "expected": {"rows": [], "totals": {}},
    }


def _make_merger_or_demerger_case(seed: int) -> dict:
    """Equity share merger (with non-integer ratio whole-share floor) or demerger (#377)."""
    rng = random.Random(seed)
    pan = "ABCDE1234F"
    kind = "MERGER" if (seed // 10) % 2 == 0 else "DEMERGER"
    fy = rng.choice(["2024-25", "2025-26"])
    ratio = rng.choice(["1:3", "2:3", "3:2", "1:2"])
    num, den = (Decimal(x) for x in ratio.split(":"))
    u1 = Decimal(rng.randint(25, 100))
    u2 = Decimal(rng.randint(25, 100))
    p1 = Decimal(_rand_money(rng, 100, 600))
    p2 = Decimal(_rand_money(rng, 100, 600))
    credited = ((u1 + u2) * num / den).to_integral_value(rounding=ROUND_FLOOR)
    pre_new_u = Decimal(rng.randint(5, 20)) if rng.random() < 0.5 else Decimal("0")
    pre_new_p = Decimal(_rand_money(rng, 100, 600))
    sell_new_u = max(Decimal("1"), (credited + pre_new_u) // 2)
    sell_p = Decimal(_rand_money(rng, 150, 900))
    ex_date = "2024-06-15" if fy == "2024-25" else "2025-06-15"
    sale_date = "2024-11-15" if fy == "2024-25" else "2025-11-15"
    cost_share = str(rng.choice([25, 35, 40])) if kind == "DEMERGER" else None
    txs: list[dict] = [
        {
            "id": "b1", "date": "2022-03-10", "account": "demat", "instrument": "OLDCO",
            "type": "BUY", "units": str(u1), "amount": f"{u1 * p1:.2f}",
            "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
        },
        {
            "id": "b2", "date": "2023-08-10", "account": "demat", "instrument": "OLDCO",
            "type": "BUY", "units": str(u2), "amount": f"{u2 * p2:.2f}",
            "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
        },
    ]
    if pre_new_u > Decimal("0"):
        txs.append(
            {
                "id": "b_pre", "date": "2023-04-10", "account": "demat", "instrument": "NEWCO",
                "type": "BUY", "units": str(pre_new_u), "amount": f"{pre_new_u * pre_new_p:.2f}",
                "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
            }
        )
    txs.append(
        {
            "id": "s1", "date": sale_date, "account": "demat", "instrument": "NEWCO",
            "type": "SELL", "units": str(sell_new_u), "amount": f"{sell_new_u * sell_p:.2f}",
            "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
        }
    )
    if kind == "DEMERGER":
        txs.append(
            {
                "id": "s2", "date": sale_date, "account": "demat", "instrument": "OLDCO",
                "type": "SELL", "units": str(u1 // 2), "amount": f"{(u1 // 2) * sell_p:.2f}",
                "charges": _rand_money(rng, 0, 20), "stt": _rand_money(rng, 0, 5), "facts": {},
            }
        )
    return {
        "id": f"random-{kind.lower()}-{seed}",
        "title": f"Random {kind.lower()} portfolio {seed}",
        "rules": ["corporate-actions-and-transfers"],
        "financial_year": fy,
        "inputs": {
            "people": [{"pan": pan, "name": "Random Person"}],
            "accounts": [
                {"id": "demat", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"},
            ],
            "instruments": [
                {
                    "id": "OLDCO", "kind": "equity", "name": f"Old Co {seed} Ltd",
                    "isin": f"INE{seed % 10000:04d}01014", "facts": {"listed": True},
                },
                {
                    "id": "NEWCO", "kind": "equity", "name": f"New Co {seed} Ltd",
                    "isin": f"INE{seed % 10000:04d}01015", "facts": {"listed": True},
                },
            ],
            "transactions": txs,
            "corporate_actions": [
                {
                    "id": "ca1",
                    "instrument": "OLDCO",
                    "kind": kind,
                    "ex_date": ex_date,
                    "record_date": None,
                    "allotment_date": None,
                    "ratio": ratio,
                    "resulting_instrument": "NEWCO",
                    "cost_share_percent": cost_share,
                }
            ],
        },
        "expected": {"rows": [], "totals": {}},
    }


def make_random_case(seed: int) -> dict:
    """A valid equity/fund portfolio with FIFO lots, rates, losses and sometimes an action."""
    if seed % 10 == 5:
        return _make_undated_case(seed)
    if seed % 10 == 6:
        return _make_moved_gold_case(seed)
    if seed % 10 == 7:
        return _make_multi_instrument_cross_section_case(seed)
    if seed % 10 == 8:
        return _make_multi_pan_case(seed)
    if seed % 10 == 9:
        return _make_merger_or_demerger_case(seed)
    rng = random.Random(seed)
    pan = "ABCDE1234F"
    kind = rng.choice(["equity", "equity", "equity", "etf", "mutual_fund"])
    account_id = "demat" if kind in ("equity", "etf") else "folio"
    account = {
        "id": account_id,
        "pan": pan,
        "kind": "mf_folio" if kind == "mutual_fund" else "demat",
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
        "isin": f"INE{seed % 10000:04d}01010" if kind != "mutual_fund" else f"INF{seed % 10000:04d}01010",
        "facts": facts,
    }
    fy = rng.choice(["2017-18", "2018-19", "2021-22", "2023-24", "2024-25", "2025-26", "2026-27"])
    fy_start = int(fy.split("-")[0])
    sales_dates = _sale_dates(rng, fy)
    # Buys are before the sales, some before 1 Feb 2018 so the 31-Jan-2018 value can apply.
    buy_dates: list[str] = []
    if fy_start >= 2018 and rng.random() < 0.25:
        buy_dates.append("2017-06-01")
    early_start = date(fy_start - 3, 1, 10)
    early_end = date(fy_start, 3, 20)
    span = (early_end - early_start).days
    for _ in range(rng.randint(2, 4)):
        buy_dates.append((early_start + timedelta(days=rng.randint(0, span))).isoformat())
    # Guarantee a recent buy within 3 months of 1 April on bonus-eligible seeds so bonus stripping fires.
    want_action = rng.choice(["SPLIT", "SPLIT", "BONUS", "BONUS", "NONE", "NONE"])
    if want_action == "BONUS":
        buy_dates.append(date(fy_start, 2, 15).isoformat())
    buy_dates = sorted(set(buy_dates))
    txs: list[dict] = []
    total_bought = Decimal("0")
    buy_prices: list[Decimal] = []
    for idx, d in enumerate(buy_dates):
        units = Decimal(rng.randint(10, 200))
        price = Decimal(_rand_money(rng, 20, 1500))
        buy_prices.append(price)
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
    ex = date(fy_start, 4, 1)
    if want_action == "SPLIT" and all(date.fromisoformat(d) < ex for d in buy_dates):
        sales_dates = [
            d if date.fromisoformat(d) > ex else (ex + timedelta(days=20)).isoformat()
            for d in sales_dates
        ]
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
    elif want_action == "BONUS" and all(date.fromisoformat(d) < ex for d in buy_dates):
        sales_dates = [
            d if date.fromisoformat(d) > ex + timedelta(days=10) else (ex + timedelta(days=20)).isoformat()
            for d in sales_dates
        ]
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
                "record_date": (ex + timedelta(days=1)).isoformat(),
                "allotment_date": (ex + timedelta(days=5)).isoformat(),
                "ratio": ratio,
                "resulting_instrument": None,
                "cost_share_percent": None,
            }
        )
    # Same-day speculative pair in some seeds.
    if rng.random() < 0.25 and date.fromisoformat(sales_dates[0]) > date(fy_start, 5, 2):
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
        # Keep at least one unit for a later sale; on BONUS seeds sell original units at a loss
        # some of the time so s.94(8) bonus stripping is exercised across random portfolios.
        if want_action == "BONUS" and idx == 0 and sale_budget > total_bought:
            units = total_bought
            price = max(Decimal("5.00"), (min(buy_prices) * Decimal("0.5")).quantize(Decimal("0.01")))
        else:
            max_units = int(sale_budget) if idx == len(sales_dates) - 1 else max(1, int(sale_budget) // 2)
            units = Decimal(rng.randint(1, max_units))
            price = Decimal(_rand_money(rng, 10, 1800))
        sale_budget -= units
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
        multi_pan = len(case["inputs"].get("people", [])) > 1
        keys = [*TOTAL_KEYS, "by_pan"] if multi_pan else list(TOTAL_KEYS)
        if multi_pan:
            case.setdefault("expected", {}).setdefault("totals", {})["by_pan"] = {
                pan: {k: None for k in pan_totals}
                for pan, pan_totals in calc["totals"]["by_pan"].items()
            }
        observed = observe_app(case, work, totals_keys=keys)
        shutil.rmtree(work, ignore_errors=True)
        row_diff = _rows_diff(case["id"], calc["rows"], observed["rows"])
        assert row_diff is None, f"seed {seed}\n{row_diff}\ninputs: {json.dumps(case['inputs'])}"
        expected_totals: dict[str, object] = {k: calc["totals"][k] for k in TOTAL_KEYS}
        if multi_pan:
            expected_totals["by_pan"] = calc["totals"]["by_pan"]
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
        "isin": f"INE{seed % 10000:04d}01010",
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
    from tests.tax.test_tax_cases import load_case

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
    from tests.tax.test_tax_cases import load_case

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
                if key in section_sums:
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


def test_calculator_matches_app_on_all_eight_oracle_bug_regressions(tmp_path: Path) -> None:
    """Side-by-side parity tests for all 8 fixed independent_tax_calculator bugs (#377)."""
    pan = "ABCDE1234F"
    cases: list[tuple[str, dict, list[str]]] = [
        # 1a. STCG must NOT get 31-Jan-2018 grandfathering (buy 2017-06-01, sell 2018-04-10 -> ₹30,000 tax).
        (
            "stcg-no-grandfathering",
            {
                "id": "bug1-stcg",
                "financial_year": "2018-19",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [{"id": "EQ", "kind": "equity", "name": "GF STCG", "isin": "INE000A01901", "facts": {"listed": True, "fmv_31_jan_2018": "1500.00"}}],
                    "transactions": [
                        {"id": "t1", "date": "2017-06-01", "account": "d1", "instrument": "EQ", "type": "BUY", "units": "100", "amount": "100000.00", "charges": "0.00", "stt": "100.00", "facts": {}},
                        {"id": "t2", "date": "2018-04-10", "account": "d1", "instrument": "EQ", "type": "SELL", "units": "100", "amount": "300000.00", "charges": "0.00", "stt": "300.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            TOTAL_KEYS,
        ),
        # 1b. FY 2017-18 s.10(38) LTCG must NOT get 31-Jan-2018 grandfathering.
        (
            "fy1718-10-38-no-grandfathering",
            {
                "id": "bug1-10-38",
                "financial_year": "2017-18",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [{"id": "EQ", "kind": "equity", "name": "GF 10(38)", "isin": "INE000A01902", "facts": {"listed": True, "fmv_31_jan_2018": "1500.00"}}],
                    "transactions": [
                        {"id": "t1", "date": "2016-06-01", "account": "d1", "instrument": "EQ", "type": "BUY", "units": "100", "amount": "100000.00", "charges": "0.00", "stt": "100.00", "facts": {}},
                        {"id": "t2", "date": "2018-02-15", "account": "d1", "instrument": "EQ", "type": "SELL", "units": "100", "amount": "300000.00", "charges": "0.00", "stt": "300.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            TOTAL_KEYS,
        ),
        # 2. Primary SGB held in a real 16-digit CDSL demat redeemed early -> listed LTCG s.112.
        (
            "demat-sgb-early-redemption",
            {
                "id": "bug2-demat-sgb",
                "financial_year": "2026-27",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1208160012345678"}],
                    "instruments": [{"id": "SGB", "kind": "gold_bond", "name": "SGB 2020-21 VI", "isin": "IN0020200195", "facts": {"sgb_issue_date": "2020-09-08", "sgb_maturity_date": "2028-09-08", "sgb_series": "2020-21 Series VI"}}],
                    "transactions": [
                        {"id": "t1", "date": "2020-09-08", "account": "d1", "instrument": "SGB", "type": "SGB_ISSUE", "units": "10", "amount": "50000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2026-09-08", "account": "d1", "instrument": "SGB", "type": "SGB_PREMATURE", "units": "10", "amount": "70000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            TOTAL_KEYS,
        ),
        # 3. Pre-FY 2022-23 ETF bonus stripping applies (s.94(8) already covered units).
        (
            "pre-2022-etf-bonus-stripping",
            {
                "id": "bug3-etf-strip",
                "financial_year": "2021-22",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [{"id": "ETF1", "kind": "etf", "name": "Nifty ETF", "isin": "INF000A01903", "facts": {"listed": True, "fund_class": "equity_oriented"}}],
                    "transactions": [
                        {"id": "t1", "date": "2021-04-01", "account": "d1", "instrument": "ETF1", "type": "BUY", "units": "100", "amount": "100000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2021-08-01", "account": "d1", "instrument": "ETF1", "type": "SELL", "units": "100", "amount": "80000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [
                        {"id": "c1", "instrument": "ETF1", "kind": "BONUS", "ex_date": "2021-05-14", "record_date": "2021-05-15", "allotment_date": "2021-05-20", "ratio": "1:1", "resulting_instrument": None, "cost_share_percent": None},
                    ],
                },
            },
            TOTAL_KEYS,
        ),
        # 4. Post-ex-date lot bought on ex_date (before record_date) never received bonus -> NOT disallowed.
        (
            "bonus-stripping-post-ex-date",
            {
                "id": "bug4-ex-date",
                "financial_year": "2024-25",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [{"id": "EQ", "kind": "equity", "name": "ExDate Co", "isin": "INE000A01904", "facts": {"listed": True}}],
                    "transactions": [
                        {"id": "t0", "date": "2023-01-01", "account": "d1", "instrument": "EQ", "type": "BUY", "units": "100", "amount": "50000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t1", "date": "2024-05-14", "account": "d1", "instrument": "EQ", "type": "BUY", "units": "50", "amount": "50000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2024-08-01", "account": "d1", "instrument": "EQ", "type": "SELL", "units": "150", "amount": "90000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [
                        {"id": "c1", "instrument": "EQ", "kind": "BONUS", "ex_date": "2024-05-14", "record_date": "2024-05-15", "allotment_date": "2024-05-20", "ratio": "1:1", "resulting_instrument": None, "cost_share_percent": None},
                    ],
                },
            },
            TOTAL_KEYS,
        ),
        # 5. Listed SGB redeemed before 1 Apr 2018 -> 10% s.112(1) cap.
        (
            "listed-sgb-pre-2018",
            {
                "id": "bug5-sgb-2017",
                "financial_year": "2017-18",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1208160012345678"}],
                    "instruments": [{"id": "SGB", "kind": "gold_bond", "name": "SGB 2016-II", "isin": "IN0020160043", "facts": {"sgb_issue_date": "2016-03-29", "sgb_maturity_date": "2024-03-29", "sgb_series": "2016 Series II"}}],
                    "transactions": [
                        {"id": "t1", "date": "2016-04-01", "account": "d1", "instrument": "SGB", "type": "BUY", "units": "10", "amount": "30000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2018-02-01", "account": "d1", "instrument": "SGB", "type": "REDEMPTION", "units": "10", "amount": "40000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            TOTAL_KEYS,
        ),
        # 6. Share merger 100 shares at 1:3 rounds down to 33 whole shares.
        (
            "merger-whole-share-rounding",
            {
                "id": "bug6-merger",
                "financial_year": "2025-26",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [
                        {"id": "OLD", "kind": "equity", "name": "Old Ltd", "isin": "INE000A01905", "facts": {"listed": True}},
                        {"id": "NEW", "kind": "equity", "name": "New Ltd", "isin": "INE000A01906", "facts": {"listed": True}},
                    ],
                    "transactions": [
                        {"id": "t1", "date": "2023-01-10", "account": "d1", "instrument": "OLD", "type": "BUY", "units": "100", "amount": "10000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2025-08-10", "account": "d1", "instrument": "NEW", "type": "SELL", "units": "33", "amount": "15000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [
                        {"id": "m1", "instrument": "OLD", "kind": "MERGER", "ex_date": "2025-05-01", "record_date": None, "allotment_date": None, "ratio": "1:3", "resulting_instrument": "NEW", "cost_share_percent": None},
                    ],
                },
            },
            TOTAL_KEYS,
        ),
        # 6b. Zero-credit share merger (1 share at 1:3 -> 0 whole shares -> synthetic sale row).
        (
            "merger-zero-credit-synthetic-sale",
            {
                "id": "bug6-merger-zero-credit",
                "financial_year": "2025-26",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [
                        {"id": "OLD", "kind": "equity", "name": "Tiny Old Ltd", "isin": "INE000A01908", "facts": {"listed": True}},
                        {"id": "NEW", "kind": "equity", "name": "Tiny New Ltd", "isin": "INE000A01909", "facts": {"listed": True}},
                    ],
                    "transactions": [
                        {"id": "t1", "date": "2023-01-10", "account": "d1", "instrument": "OLD", "type": "BUY", "units": "1", "amount": "100.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [
                        {"id": "m1", "instrument": "OLD", "kind": "MERGER", "ex_date": "2025-05-01", "record_date": None, "allotment_date": None, "ratio": "1:3", "resulting_instrument": "NEW", "cost_share_percent": None},
                    ],
                },
            },
            TOTAL_KEYS,
        ),
        # 7. Pre-Apr-2020 MF IDCW > ₹10L is wholly exempt under s.10(35).
        (
            "pre-2020-mf-idcw-above-10l",
            {
                "id": "bug7-mf-idcw",
                "financial_year": "2019-20",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "f1", "pan": pan, "kind": "mf_folio", "institution": "Example AMC", "number": "3001"}],
                    "instruments": [{"id": "MF1", "kind": "mutual_fund", "name": "Income Fund IDCW", "isin": "INF000A01907", "facts": {"listed": False}}],
                    "transactions": [
                        {"id": "t1", "date": "2019-09-01", "account": "f1", "instrument": "MF1", "type": "DIVIDEND", "units": "0", "amount": "1500000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            ["exempt_dividend", "taxable_dividend"],
        ),
        # 8. Missing SGB maturity date on post-Apr-2026 SGB_ISSUE redemption -> UNKNOWN incomplete row.
        (
            "sgb-missing-maturity-date",
            {
                "id": "bug8-sgb-missing-maturity",
                "financial_year": "2026-27",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "other", "institution": "RBI", "number": "R1"}],
                    "instruments": [{"id": "SGB", "kind": "gold_bond", "name": "Unknown SGB", "isin": "IN0000SGB998", "facts": {"sgb_issue_date": "2018-09-01"}}],
                    "transactions": [
                        {"id": "t1", "date": "2018-09-01", "account": "d1", "instrument": "SGB", "type": "SGB_ISSUE", "units": "10", "amount": "50000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2026-09-01", "account": "d1", "instrument": "SGB", "type": "REDEMPTION", "units": "10", "amount": "70000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            TOTAL_KEYS,
        ),
        # 9. Fund recorded as equity with INF ISIN: pre-2020 ₹15L dividend exempt under s.10(35).
        (
            "fund-recorded-as-equity-inf-isin-dividend",
            {
                "id": "bug7-equity-inf-div",
                "financial_year": "2019-20",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [{"id": "EQETF", "kind": "equity", "name": "Misclassified ETF", "isin": "INF000A01910", "facts": {"listed": True}}],
                    "transactions": [
                        {"id": "t1", "date": "2019-09-01", "account": "d1", "instrument": "EQETF", "type": "DIVIDEND", "units": "0", "amount": "1500000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            ["exempt_dividend", "taxable_dividend"],
        ),
        # 10. Merger when target is already held beforehand (queue_date=ex_date) + post-merger transfer carrying 31-Jan-2018 FMV.
        (
            "merger-existing-target-fifo-and-transferred-fmv",
            {
                "id": "bug6-merger-fifo-fmv-transfer",
                "financial_year": "2025-26",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [
                        {"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"},
                        {"id": "d2", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1202"},
                    ],
                    "instruments": [
                        {"id": "OLD", "kind": "equity", "name": "Old FMV Ltd", "isin": "INE000A01911", "facts": {"listed": True, "fmv_31_jan_2018": "200.00"}},
                        {"id": "NEW", "kind": "equity", "name": "New FMV Ltd", "isin": "INE000A01912", "facts": {"listed": True}},
                    ],
                    "transactions": [
                        {"id": "t1", "date": "2017-05-01", "account": "d1", "instrument": "OLD", "type": "BUY", "units": "60", "amount": "6000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2023-05-01", "account": "d1", "instrument": "NEW", "type": "BUY", "units": "10", "amount": "900.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t3", "date": "2025-07-01", "account": "d1", "instrument": "NEW", "type": "SELL", "units": "10", "amount": "4000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "tr_out", "date": "2025-08-01", "account": "d1", "instrument": "NEW", "type": "TRANSFER_OUT", "units": "20", "amount": "0.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "tr_in", "date": "2025-08-02", "account": "d2", "instrument": "NEW", "type": "TRANSFER_IN", "units": "20", "amount": "0.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t4", "date": "2025-10-01", "account": "d2", "instrument": "NEW", "type": "SELL", "units": "20", "amount": "20000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [
                        {"id": "m1", "instrument": "OLD", "kind": "MERGER", "ex_date": "2024-05-01", "record_date": None, "allotment_date": None, "ratio": "1:3", "resulting_instrument": "NEW", "cost_share_percent": None},
                    ],
                },
            },
            TOTAL_KEYS,
        ),
        # 11. SGB_ISSUE moved via own-account transfer and redeemed post-Apr-2026 without maturity date -> UNKNOWN.
        (
            "sgb-transferred-missing-maturity-date",
            {
                "id": "bug8-sgb-transferred",
                "financial_year": "2026-27",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [
                        {"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1208160012345678"},
                        {"id": "d2", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1208160087654321"},
                    ],
                    "instruments": [{"id": "SGB", "kind": "gold_bond", "name": "Unknown SGB Moved", "isin": "IN0000SGB997", "facts": {"sgb_issue_date": "2018-09-01"}}],
                    "transactions": [
                        {"id": "t1", "date": "2018-09-01", "account": "d1", "instrument": "SGB", "type": "SGB_ISSUE", "units": "10", "amount": "50000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "tr_out", "date": "2020-01-10", "account": "d1", "instrument": "SGB", "type": "TRANSFER_OUT", "units": "10", "amount": "0.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "tr_in", "date": "2020-01-11", "account": "d2", "instrument": "SGB", "type": "TRANSFER_IN", "units": "10", "amount": "0.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2026-09-01", "account": "d2", "instrument": "SGB", "type": "REDEMPTION", "units": "10", "amount": "70000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            TOTAL_KEYS,
        ),
        # 12. Unclassified fund recorded as equity with INF ISIN: gain (s.50AA STCG SLAB) and loss (>12m LTCG 112), both Unverified.
        (
            "fund-recorded-as-equity-inf-isin-sales",
            {
                "id": "bug7-equity-inf-sales",
                "financial_year": "2025-26",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [{"id": "EQETF", "kind": "equity", "name": "Unclassified ETF", "isin": "INF000A01913", "facts": {"listed": True}}],
                    "transactions": [
                        {"id": "t1", "date": "2023-05-01", "account": "d1", "instrument": "EQETF", "type": "BUY", "units": "100", "amount": "10000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2025-06-01", "account": "d1", "instrument": "EQETF", "type": "SELL", "units": "60", "amount": "9000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t3", "date": "2025-07-01", "account": "d1", "instrument": "EQETF", "type": "SELL", "units": "40", "amount": "3000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            TOTAL_KEYS,
        ),
        # 13. Direct sale of merged pre-2018 shares (no transfer) -> carried 31-Jan-2018 FMV marks evidence Unverified.
        (
            "merger-carried-fmv-direct-sale-unverified",
            {
                "id": "bug6-merger-fmv-direct",
                "financial_year": "2025-26",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [
                        {"id": "OLD", "kind": "equity", "name": "Old Direct Ltd", "isin": "INE000A01914", "facts": {"listed": True, "fmv_31_jan_2018": "200.00"}},
                        {"id": "NEW", "kind": "equity", "name": "New Direct Ltd", "isin": "INE000A01915", "facts": {"listed": True}},
                    ],
                    "transactions": [
                        {"id": "t1", "date": "2017-05-01", "account": "d1", "instrument": "OLD", "type": "BUY", "units": "60", "amount": "6000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                        {"id": "t2", "date": "2025-08-01", "account": "d1", "instrument": "NEW", "type": "SELL", "units": "20", "amount": "20000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [
                        {"id": "m1", "instrument": "OLD", "kind": "MERGER", "ex_date": "2024-05-01", "record_date": None, "allotment_date": None, "ratio": "1:3", "resulting_instrument": "NEW", "cost_share_percent": None},
                    ],
                },
            },
            TOTAL_KEYS,
        ),
        # 14. Pre-2020 equity dividend with no ISIN and no payer -> unknown payer, treated as taxable.
        (
            "pre-2020-dividend-unknown-payer-taxable",
            {
                "id": "bug7-div-unknown-payer",
                "financial_year": "2019-20",
                "inputs": {
                    "people": [{"pan": pan, "name": "Test"}],
                    "accounts": [{"id": "d1", "pan": pan, "kind": "demat", "institution": "CDSL", "number": "1201"}],
                    "instruments": [{"id": "NOISIN", "kind": "equity", "name": "Unknown Payer Co", "facts": {"listed": True}}],
                    "transactions": [
                        {"id": "t1", "date": "2019-09-01", "account": "d1", "instrument": "NOISIN", "type": "DIVIDEND", "units": "0", "amount": "50000.00", "charges": "0.00", "stt": "0.00", "facts": {}},
                    ],
                    "corporate_actions": [],
                },
            },
            ["exempt_dividend", "taxable_dividend"],
        ),
    ]

    def _norm_synthetic_sale_id(rows: list[dict]) -> list[dict]:
        out: list[dict] = []
        for row in rows:
            copy = dict(row)
            if isinstance(copy.get("sale"), str) and copy["sale"].startswith("#"):
                copy["sale"] = "#synthetic"
            out.append(copy)
        return out

    for label, case, keys in cases:
        calc = calculate(case["inputs"], case["financial_year"])
        work = tmp_path / label
        observed = observe_app(case, work, totals_keys=keys)
        shutil.rmtree(work, ignore_errors=True)
        row_diff = _rows_diff(
            label,
            _norm_synthetic_sale_id(calc["rows"]),
            _norm_synthetic_sale_id(observed["rows"]),
        )
        assert row_diff is None, f"{label}\n{row_diff}"
        expected_totals = {k: calc["totals"][k] for k in keys}
        actual_totals = _canonical_totals(observed["totals"], expected_totals)
        total_diff = _totals_diff(label, expected_totals, actual_totals)
        assert total_diff is None, f"{label}\n{total_diff}"

    # Verify exact expected assertions on key cases.
    by_label = {label: case for label, case, _ in cases}
    stcg_calc = calculate(by_label["stcg-no-grandfathering"]["inputs"], "2018-19")
    assert stcg_calc["totals"]["estimated_tax"] == "30000.00"
    idcw_calc = calculate(by_label["pre-2020-mf-idcw-above-10l"]["inputs"], "2019-20")
    assert idcw_calc["totals"]["exempt_dividend"] == "1500000.00"
    assert idcw_calc["totals"]["taxable_dividend"] == "0.00"
    sgb_unk = calculate(by_label["sgb-missing-maturity-date"]["inputs"], "2026-27")
    assert sgb_unk["rows"][0]["term"] == "UNKNOWN"
    assert sgb_unk["rows"][0]["gain"] is None
    zero_merger = calculate(by_label["merger-zero-credit-synthetic-sale"]["inputs"], "2025-26")
    assert len(zero_merger["rows"]) == 1
    assert zero_merger["rows"][0]["term"] == "UNKNOWN"
    assert zero_merger["rows"][0]["cost"] == "100.00"
    assert zero_merger["rows"][0]["sale_amount"] is None


def test_random_portfolios_cover_all_rule_families() -> None:
    """Ensure the 100 generated seeds retain strong coverage across all rule families."""
    bonuses = splits = mergers = demergers = multi_inst = multi_pan = earlier_fy = stripped = 0
    for seed in range(SEEDS):
        case = make_random_case(seed)
        actions = case["inputs"].get("corporate_actions", [])
        kinds = {a["kind"] for a in actions}
        if "BONUS" in kinds:
            bonuses += 1
            res = calculate(case["inputs"], case["financial_year"])
            if any(Decimal(str(r.get("loss_ignored") or "0")) > Decimal("0") for r in res["rows"]):
                stripped += 1
        if "SPLIT" in kinds:
            splits += 1
        if "MERGER" in kinds:
            mergers += 1
        if "DEMERGER" in kinds:
            demergers += 1
        if len(case["inputs"].get("instruments", [])) > 1 and not kinds:
            multi_inst += 1
        if len(case["inputs"].get("people", [])) > 1:
            multi_pan += 1
        if int(case["financial_year"].split("-")[0]) < 2024:
            earlier_fy += 1
    assert bonuses >= 10, bonuses
    assert stripped >= 2, stripped
    assert splits >= 10, splits
    assert mergers >= 5, mergers
    assert demergers >= 5, demergers
    assert multi_inst >= 10, multi_inst
    assert multi_pan >= 10, multi_pan
    assert earlier_fy >= 10, earlier_fy
