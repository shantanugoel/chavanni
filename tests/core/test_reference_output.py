"""Byte-for-byte reference output regression tests for rupee-only ledgers (issue #326).

These tests guard Holdings, Summary, XIRR/TWR returns, Gains, Income, CSV exports, ledger
archive members, and Tax Pack files before foreign-share work lands.  If a reference file changes
intentionally, regenerate with:

    uv run python scripts/update_reference_output.py

and explain why in the PR.
"""

from __future__ import annotations

import copy
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

import pytest
from tests.support.reference_output import (
    REFERENCE_OUTPUT_DIR,
    REFERENCE_SPECS,
    build_case_outputs,
    compare_reference_outputs,
)

from chavanni.core.analytics import income as analytics_income
from chavanni.core.ledger import engine as ledger_engine
from chavanni.core.tax import gains as tax_gains
from chavanni.core.tax import rules as tax_rules

_MIXED_SPEC = next(s for s in REFERENCE_SPECS if s.case_id == "mixed-rounding-and-rates")
_FIFO_SPEC = next(s for s in REFERENCE_SPECS if s.case_id == "fifo-charges-and-stt")


def test_reference_output_matches_byte_for_byte() -> None:
    diffs = compare_reference_outputs(REFERENCE_OUTPUT_DIR)
    assert not diffs, (
        "Reference output changed! Regenerate with "
        "`uv run python scripts/update_reference_output.py` only if intentional:\n"
        + "\n".join(diffs)
    )


def test_reference_output_is_deterministic_across_runs() -> None:
    first = build_case_outputs(_MIXED_SPEC)
    second = build_case_outputs(_MIXED_SPEC)
    assert first == second


def test_sensitivity_tax_rate_change_breaks_gains(monkeypatch: pytest.MonkeyPatch) -> None:
    baseline = build_case_outputs(_MIXED_SPEC)
    for attr, replacement in (
        ("STCG_111A_RATE_BEFORE_BUDGET_2024", Decimal("16")),
        ("STCG_111A_RATE_FROM_BUDGET_2024", Decimal("21")),
        ("LTCG_112A_RATE_BEFORE_BUDGET_2024", Decimal("11")),
        ("LTCG_112A_RATE_FROM_BUDGET_2024", Decimal("13")),
        ("LTCG_112_RATE_FROM_BUDGET_2024", Decimal("13")),
    ):
        with monkeypatch.context() as mp:
            mp.setattr(tax_rules, attr, replacement)
            mutated = build_case_outputs(_MIXED_SPEC)
        assert mutated["gains/mixed-rounding-and-rates-2024-25.json"] != (
            baseline["gains/mixed-rounding-and-rates-2024-25.json"]
        ), f"Changing {attr} did not change gains reference output"
    # Pre-23-July-2024 s.112 row uses the 20% literal in rules.py; confirm it is captured in gains.
    assert b'"section": "112"' in baseline["gains/mixed-rounding-and-rates-2024-25.json"]
    assert b'"tax_rate_pct": "20"' in baseline["gains/mixed-rounding-and-rates-2024-25.json"]
    assert b'"estimated_ltcg_112_tax": "66.50"' in baseline["gains/mixed-rounding-and-rates-2024-25.json"]


def test_sensitivity_rounding_step_breaks_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    baseline = build_case_outputs(_MIXED_SPEC)

    # 1. to_paisa half-up -> half-even in tax.gains
    with monkeypatch.context() as mp:
        mp.setattr(
            tax_gains,
            "to_paisa",
            lambda v: v.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
        )
        mutated = build_case_outputs(_MIXED_SPEC)
    assert mutated["gains/mixed-rounding-and-rates-2024-25.json"] != (
        baseline["gains/mixed-rounding-and-rates-2024-25.json"]
    )

    # 2. Schedule 112A per-unit value retains non-zero 4th decimal digit (catches 4 -> 2 place change)
    csv_112a = baseline["exports/mixed-rounding-and-rates/2024-25-schedule_112a.csv"].decode("utf-8")
    assert "83.3667" in csv_112a

    # 3. Intraday _split_fill_value rounding step (half-even -> floor/down)
    orig_split = ledger_engine._split_fill_value

    def _floor_split(total: Decimal, slice_units: list[Decimal]) -> list[Decimal]:
        if len(slice_units) <= 1:
            return orig_split(total, slice_units)
        total_qty = sum(slice_units, Decimal("0"))
        out: list[Decimal] = []
        allocated = Decimal("0")
        for u in slice_units[:-1]:
            part = (total * u / total_qty).quantize(Decimal("0.01"), rounding="ROUND_DOWN")
            out.append(part)
            allocated += part
        out.append(total - allocated)
        return out

    with monkeypatch.context() as mp:
        mp.setattr(ledger_engine, "_split_fill_value", _floor_split)
        mutated_split = build_case_outputs(_MIXED_SPEC)
    assert mutated_split["gains/mixed-rounding-and-rates-2024-25.json"] != (
        baseline["gains/mixed-rounding-and-rates-2024-25.json"]
    )

    # 4. Income _q2 rounding (half-even -> half-up and -> round-down)
    for mode in (ROUND_HALF_UP, ROUND_DOWN):
        with monkeypatch.context() as mp:
            mp.setattr(
                analytics_income,
                "_q2",
                lambda v, _m=mode: v.quantize(Decimal("0.01"), rounding=_m),
            )
            mutated_inc = build_case_outputs(_MIXED_SPEC)
        assert mutated_inc["income/mixed-rounding-and-rates-2024-25.json"] != (
            baseline["income/mixed-rounding-and-rates-2024-25.json"]
        ), f"Changing income._q2 to {mode} did not change income reference output"


def test_sensitivity_lot_order_change_breaks_gains() -> None:
    baseline = build_case_outputs(_FIFO_SPEC)

    def _swap_buy_dates(case: dict) -> dict:
        mutated = copy.deepcopy(case)
        buys = [t for t in mutated["inputs"]["transactions"] if t["type"] == "BUY"]
        assert len(buys) == 2
        buys[0]["date"], buys[1]["date"] = buys[1]["date"], buys[0]["date"]
        return mutated

    mutated = build_case_outputs(_FIFO_SPEC, mutate_case=_swap_buy_dates)
    assert mutated["gains/fifo-charges-and-stt-2024-25.json"] != (
        baseline["gains/fifo-charges-and-stt-2024-25.json"]
    )
    assert mutated["holdings/fifo-charges-and-stt.json"] != (
        baseline["holdings/fifo-charges-and-stt.json"]
    )


def test_write_reference_outputs_preserves_unrelated_files_in_custom_dir(tmp_path) -> None:
    from tests.support.reference_output import write_reference_outputs

    keep = tmp_path / "notes" / "keep.txt"
    keep.parent.mkdir(parents=True)
    keep.write_text("do not delete", encoding="utf-8")

    write_reference_outputs(tmp_path, specs=(_FIFO_SPEC,))
    assert keep.read_text(encoding="utf-8") == "do not delete"
