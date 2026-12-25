"""Deterministic rupee-only reference output builder and comparator (issue #326).

Builds byte-exact snapshots across Holdings, Summary, XIRR/TWR returns, Gains, Income, CSV
exports, ledger archive members, and Tax Pack files for a small curated set of fixed-date,
made-up rupee-only ledgers.  Reuses `tests/fixtures/tax_cases/*.json` plus one purpose-built
reference ledger (`tests/fixtures/reference_ledgers/mixed-rounding-and-rates.json`) that covers
every tax rate boundary, rounding edge, open holdings, intraday split-fill, dividends, and repeat
statements.

Regenerate with:
    uv run python scripts/update_reference_output.py
"""

from __future__ import annotations

import csv
import io
import json
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from chavanni.core import clock
from chavanni.core.analytics.income import IncomeReport, compute_income, export_income_csv
from chavanni.core.analytics.overview import OverviewData, compute_overview
from chavanni.core.analytics.returns import (
    PortfolioTotals,
    TwrSeries,
    XirrResult,
    portfolio_totals,
    twr_and_series,
    xirr_for_instrument,
)
from chavanni.core.ledger.engine import compute_holdings, compute_unmatched_sales
from chavanni.core.ledger.models import HoldingSummary, OpenLot, UnmatchedSale
from chavanni.core.ledger.quality import gains_report_quality
from chavanni.core.ledger_export import export_ledger_archive, export_ledger_csv
from chavanni.core.tax.gains import (
    GainsReport,
    export_schedule_112a_csv,
    gains_display_values,
    gains_unknown_figures,
    realized_gains,
)
from chavanni.core.tax.pack import build_tax_pack
from chavanni.core.tax.rules import RULE_VERSION, RULES_CHECKED_ON
from tests.support.tax_case_loader import (
    AS_OF,
    FIXED_UTC,
    ROOT,
    case_fys,
    load_case,
    load_case_file,
)
from tests.support.tax_case_loader import FIXTURES as TAX_CASE_FIXTURES

REFERENCE_LEDGERS_DIR = ROOT / "tests" / "fixtures" / "reference_ledgers"
REFERENCE_OUTPUT_DIR = ROOT / "tests" / "fixtures" / "reference_output"

# Fixed archive members compared so new tables (for example fx_rates.csv in #328) do not churn
# rupee-only reference output.
ARCHIVE_MEMBERS: tuple[str, ...] = (
    "manifest.csv",
    "pans.csv",
    "accounts.csv",
    "instruments.csv",
    "ledger_events.csv",
    "prices.csv",
    "corporate_actions.csv",
    "scheme_classification.csv",
    "nav_2018_01_31.csv",
)


@dataclass(frozen=True)
class ReferenceSpec:
    case_id: str
    path: Path
    prices: Mapping[str, tuple[tuple[str, str, str | None], ...]] = ()  # type: ignore[assignment]
    include_exports: bool = False
    include_archive: bool = False
    tax_pack_fys: tuple[str, ...] = ()


# Default dated price series attached to tax_cases fixtures that have no prices of their own,
# keyed by fixture instrument ID so Holdings, Summary, XIRR and TWR compute real rupee valuations.
_FIFO_PRICES: dict[str, tuple[tuple[str, str, str | None], ...]] = {
    "FIFOCO": (
        ("2023-12-31", "118.40", "117.20"),
        ("2024-12-31", "156.25", "154.90"),
        ("2025-12-31", "171.80", "170.10"),
        ("2026-12-17", "185.65", "183.40"),
    ),
}

_UNKNOWN_COST_PRICES: dict[str, tuple[tuple[str, str, str | None], ...]] = {
    "UNKCOST": (
        ("2024-12-31", "112.00", "110.50"),
        ("2026-12-17", "134.50", "132.75"),
    ),
}

REFERENCE_SPECS: tuple[ReferenceSpec, ...] = (
    ReferenceSpec(
        case_id="mixed-rounding-and-rates",
        path=REFERENCE_LEDGERS_DIR / "mixed-rounding-and-rates.json",
        prices={},
        include_exports=True,
        include_archive=True,
        tax_pack_fys=("2024-25",),
    ),
    ReferenceSpec(
        case_id="fifo-charges-and-stt",
        path=TAX_CASE_FIXTURES / "fifo-charges-and-stt.json",
        prices=_FIFO_PRICES,
        include_exports=True,
    ),
    ReferenceSpec(
        case_id="annual-exemption-with-section-112-gain",
        path=TAX_CASE_FIXTURES / "annual-exemption-with-section-112-gain.json",
        prices={},
    ),
    ReferenceSpec(
        case_id="annual-exemption-with-short-and-long-term-losses",
        path=TAX_CASE_FIXTURES / "annual-exemption-with-short-and-long-term-losses.json",
        prices={},
    ),
    ReferenceSpec(
        case_id="demerger-cost-apportionment",
        path=TAX_CASE_FIXTURES / "demerger-cost-apportionment.json",
        prices={},
    ),
    ReferenceSpec(
        case_id="own-demat-transfer-cost-and-date",
        path=TAX_CASE_FIXTURES / "own-demat-transfer-cost-and-date.json",
        prices={},
    ),
    ReferenceSpec(
        case_id="unknown-cost-and-sale-without-purchase",
        path=TAX_CASE_FIXTURES / "unknown-cost-and-sale-without-purchase.json",
        prices=_UNKNOWN_COST_PRICES,
    ),
    ReferenceSpec(
        case_id="epf-interest-above-threshold-two-years",
        path=TAX_CASE_FIXTURES / "epf-interest-above-threshold-two-years.json",
        prices={},
        include_exports=True,
        tax_pack_fys=("2022-23",),
    ),
    ReferenceSpec(
        case_id="dividend-after-1-april-2020",
        path=TAX_CASE_FIXTURES / "dividend-after-1-april-2020.json",
        prices={},
        include_exports=True,
    ),
)


@contextmanager
def _pinned_clock() -> Any:
    original = clock.now_utc
    clock.now_utc = lambda: FIXED_UTC
    try:
        yield
    finally:
        clock.now_utc = original


def _norm_val(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_norm_val(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _norm_val(v) for k, v in value.items()}
    return value


def _to_json_bytes(payload: Any) -> bytes:
    text = json.dumps(_norm_val(payload), indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    return _tokenize_rule_metadata(text).encode("utf-8")


def _tokenize_rule_metadata(text: str) -> str:
    text = text.replace(RULE_VERSION, "<RULE_VERSION>")
    text = text.replace(RULES_CHECKED_ON.isoformat(), "<RULES_CHECKED_ON>")
    return text


def _normalize_text_bytes(raw: bytes) -> bytes:
    return _tokenize_rule_metadata(raw.decode("utf-8")).encode("utf-8")


def _normalize_manifest_csv(raw: bytes) -> bytes:
    """Replace volatile exported_at and migration-bumped schema_version in archive manifest.csv."""
    text = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    reader = csv.DictReader(io.StringIO(text, newline=""))
    fieldnames = list(reader.fieldnames or [])
    rows = list(reader)
    for row in rows:
        if "exported_at" in row:
            row["exported_at"] = "<EXPORTED_AT>"
        if "schema_version" in row:
            row["schema_version"] = "<SCHEMA_VERSION>"
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator=newline)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _project_quality(q: Any) -> dict[str, Any] | None:
    if q is None:
        return None
    reasons = getattr(q, "reasons", ()) or ()
    return {
        "state": getattr(q, "state", None),
        "reason_codes": sorted(
            str(getattr(r, "code", r)) for r in reasons
        ),
    }


def _project_holdings(
    holdings: list[HoldingSummary],
    open_lots: list[OpenLot],
    unmatched: list[UnmatchedSale],
) -> dict[str, Any]:
    return {
        "holdings": [
            {
                "name": h.name,
                "isin": h.isin,
                "kind": h.kind,
                "bucket": h.bucket,
                "units": h.units,
                "avg_cost": h.avg_cost,
                "cost_basis": h.cost_basis,
                "paid_avg_cost": h.paid_avg_cost,
                "tax_cost_basis": h.tax_cost_basis,
                "latest_price": h.latest_price,
                "price_date": h.price_date,
                "prev_close": h.prev_close,
                "market_value": h.market_value,
                "day_change": h.day_change,
                "day_change_pct": h.day_change_pct,
                "unrealized_gain": h.unrealized_gain,
                "unrealized_gain_pct": h.unrealized_gain_pct,
                "paid_unrealized_gain": h.paid_unrealized_gain,
                "paid_unrealized_gain_pct": h.paid_unrealized_gain_pct,
                "xirr_pct": h.xirr_pct,
                "xirr_annualised": h.xirr_annualised,
                "cost_known": h.cost_known,
                "acquired_known": h.acquired_known,
                "balance_only": h.balance_only,
                "cost_unknown_units": h.cost_unknown_units,
                "pending_bonus_units": h.pending_bonus_units,
                "bonus_stripping_adjustment": h.bonus_stripping_adjustment,
                "unmatched_sales": h.unmatched_sales,
                "scheme_basis": h.scheme_basis,
                "scheme_basis_source": h.scheme_basis_source,
                "xirr_left_out_reasons": list(h.xirr_left_out_reasons),
            }
            for h in holdings
        ],
        "open_lots": [
            {
                "lot_id": lot.lot_id,
                "account_id": lot.account_id,
                "instrument_id": lot.instrument_id,
                "acq_date": lot.acq_date,
                "event_type": lot.event_type,
                "original_units": lot.original_units,
                "remaining_units": lot.remaining_units,
                "unit_cost": lot.unit_cost,
                "remaining_cost": lot.remaining_cost,
                "remaining_fees": lot.remaining_fees,
                "cost_known": lot.cost_known,
                "acquired_known": lot.acquired_known,
                "moved_in": lot.moved_in,
                "fmv_2018_per_unit": lot.fmv_2018_per_unit,
                "bonus_stripping_adjustment": lot.bonus_stripping_adjustment,
            }
            for lot in open_lots
        ],
        "unmatched_sales": [
            {
                "event_id": u.event_id,
                "account_id": u.account_id,
                "instrument_id": u.instrument_id,
                "instrument_name": u.instrument_name,
                "sell_date": u.sell_date,
                "units": u.units,
                "event_type": u.event_type,
                "cause": u.cause,
                "still_held": u.still_held,
            }
            for u in unmatched
        ],
    }


def _project_summary(overview: OverviewData) -> dict[str, Any]:
    return {
        "as_of": overview.as_of,
        "scope_label": overview.scope_label,
        "net_worth": overview.net_worth,
        "total_invested": overview.total_invested,
        "total_gain": overview.total_gain,
        "total_gain_pct": overview.total_gain_pct,
        "bonus_stripping_adjustment": overview.bonus_stripping_adjustment,
        "day_change": overview.day_change,
        "day_change_pct": overview.day_change_pct,
        "day_change_holdings_count": overview.day_change_holdings_count,
        "day_change_dates": list(overview.day_change_dates),
        "twr_pct": overview.twr_pct,
        "twr_annualised": overview.twr_annualised,
        "xirr_pct": overview.xirr_pct,
        "xirr_annualised": overview.xirr_annualised,
        "xirr_multi_root_warning": overview.xirr_multi_root_warning,
        "holdings_count": overview.holdings_count,
        "cost_unknown_count": overview.cost_unknown_count,
        "cost_unknown_value": overview.cost_unknown_value,
        "fd_snapshot_value": overview.fd_snapshot_value,
        "unpriced_count": overview.unpriced_count,
        "xirr_excluded_count": overview.xirr_excluded_count,
        "twr_excluded_count": overview.twr_excluded_count,
        "allocation_rows": [
            {
                "label": r.label,
                "cost_basis": r.cost_basis,
                "market_value": r.market_value,
                "pct": r.pct,
                "day_change": r.day_change,
                "unrealized_gain": r.unrealized_gain,
                "unrealized_gain_pct": r.unrealized_gain_pct,
                "bonus_stripping_adjustment": r.bonus_stripping_adjustment,
                "cost_unknown_count": r.cost_unknown_count,
                "cost_unknown_value": r.cost_unknown_value,
                "unpriced_count": r.unpriced_count,
            }
            for r in overview.allocation_rows
        ],
        "monthly_cashflows": [
            {
                "month_key": m.month_key,
                "inflow": m.inflow,
                "outflow": m.outflow,
                "net": m.net,
                "unclear": m.unclear,
            }
            for m in overview.monthly_cashflows
        ],
        "asset_mix": [
            {"label": s.label, "value": s.value, "pct": s.pct} for s in overview.asset_mix
        ],
        "top_holdings": [
            {
                "name": h.name,
                "kind": h.kind,
                "market_value": h.market_value,
                "cost_basis": h.cost_basis,
                "weight_pct": h.weight_pct,
                "unrealized_gain": h.unrealized_gain,
                "unrealized_gain_pct": h.unrealized_gain_pct,
                "day_change": h.day_change,
                "day_change_pct": h.day_change_pct,
            }
            for h in overview.top_holdings
        ],
        "quality": {
            "net_worth": _project_quality(overview.net_worth_quality),
            "day_change": _project_quality(overview.day_change_quality),
            "invested": _project_quality(overview.invested_quality),
            "gain": _project_quality(overview.gain_quality),
            "xirr": _project_quality(overview.xirr_quality),
            "twr": _project_quality(overview.twr_quality),
        },
    }


def _project_returns(
    totals: PortfolioTotals,
    instrument_xirrs: list[tuple[str, str | None, XirrResult]],
    twr: TwrSeries,
) -> dict[str, Any]:
    return {
        "portfolio_totals": {
            "net_worth": totals.net_worth,
            "invested": totals.invested,
            "gain": totals.gain,
            "gain_pct": totals.gain_pct,
            "cost_unknown_count": totals.cost_unknown_count,
            "cost_unknown_value": totals.cost_unknown_value,
            "unpriced_count": totals.unpriced_count,
            "fd_snapshot_value": totals.fd_snapshot_value,
            "bonus_stripping_adjustment": totals.bonus_stripping_adjustment,
            "xirr": {
                "rate_pct": totals.xirr.rate_pct,
                "annualised": totals.xirr.annualised,
                "multi_root_warning": totals.xirr.multi_root_warning,
            },
            "xirr_excluded_count": totals.xirr_excluded_count,
            "twr_excluded_count": totals.twr_excluded_count,
        },
        "instrument_xirr": [
            {
                "name": name,
                "isin": isin,
                "rate_pct": res.rate_pct,
                "annualised": res.annualised,
                "multi_root_warning": res.multi_root_warning,
            }
            for name, isin, res in instrument_xirrs
        ],
        "twr": {
            "twr_pct": twr.twr_pct,
            "annualised": twr.annualised,
            "points": [
                {
                    "as_of": p.as_of,
                    "portfolio_value": p.portfolio_value,
                    "invested": p.invested,
                    "twr_pct": p.twr_pct,
                }
                for p in twr.points
            ],
        },
    }


def _project_gains(ledger: Any, report: GainsReport) -> dict[str, Any]:
    pan_info = ledger.pans.get(report.pan)
    pan_id = pan_info.pan_id if pan_info is not None else None
    gains_q = gains_report_quality(ledger, report, pan_id=pan_id, tax=False)
    tax_q = gains_report_quality(ledger, report, pan_id=pan_id, tax=True)
    unknown = gains_unknown_figures(
        report, gains_quality_state=gains_q.state, tax_quality_state=tax_q.state
    )
    display = gains_display_values(
        report, gains_quality_state=gains_q.state, tax_quality_state=tax_q.state
    )
    return {
        "fy": report.fy,
        "pan": report.pan,
        "totals": {
            "stcg_111a_gain": report.stcg_111a_gain,
            "stcg_slab_gain": report.stcg_slab_gain,
            "ltcg_112a_gain": report.ltcg_112a_gain,
            "ltcg_112_gain": report.ltcg_112_gain,
            "exempt_gain": report.exempt_gain,
            "ltcg_112a_exemption_limit": report.ltcg_112a_exemption_limit,
            "ltcg_112a_exemption_used": report.ltcg_112a_exemption_used,
            "ltcg_112a_taxable": report.ltcg_112a_taxable,
            "ltcg_112a_headroom": report.ltcg_112a_headroom,
            "estimated_stcg_111a_tax": report.estimated_stcg_111a_tax,
            "estimated_ltcg_112a_tax": report.estimated_ltcg_112a_tax,
            "estimated_ltcg_112_tax": report.estimated_ltcg_112_tax,
            "excluded_sales_count": report.excluded_sales_count,
            "speculative_gain": report.speculative_gain,
            "speculative_rows_count": report.speculative_rows_count,
            "guessed_class_count": report.guessed_class_count,
        },
        "display": display,
        "unknown_figures": sorted(unknown),
        "section_totals": [
            {
                "section": st.section,
                "tax_rate_pct": st.tax_rate_pct,
                "sale_consideration": st.sale_consideration,
                "cost_of_acquisition": st.cost_of_acquisition,
                "transfer_expenses": st.transfer_expenses,
                "gain": st.gain,
                "rows_count": st.rows_count,
            }
            for st in report.section_totals
        ],
        "rows": [
            {
                "sell_event_id": r.sell_event_id,
                "lot_id": r.lot_id,
                "instrument_name": r.instrument_name,
                "isin": r.isin,
                "kind": r.kind,
                "scheme_basis": r.scheme_basis,
                "acq_date": r.acq_date,
                "sell_date": r.sell_date,
                "holding_days": r.holding_days,
                "holding_from": r.holding_from,
                "units": r.units,
                "actual_cost": r.actual_cost,
                "fmv_2018_total": r.fmv_2018_total,
                "grandfathered": r.grandfathered,
                "cost_of_acquisition": r.cost_of_acquisition,
                "sale_consideration": r.sale_consideration,
                "transfer_expenses": r.transfer_expenses,
                "stt": r.stt,
                "gain": r.gain,
                "term": r.term,
                "section": r.section,
                "tax_rate_pct": r.tax_rate_pct,
                "rule_evidence": r.rule_evidence,
                "unsupported": r.unsupported,
                "loss_not_set_off": r.loss_not_set_off,
                "bonus_stripping_loss_ignored": r.bonus_stripping_loss_ignored,
                "bonus_stripping_cost_adjustment": r.bonus_stripping_cost_adjustment,
            }
            for r in report.rows
        ],
        "speculative_rows": [
            {
                "buy_event_id": r.buy_event_id,
                "sell_event_id": r.sell_event_id,
                "instrument_name": r.instrument_name,
                "isin": r.isin,
                "buy_date": r.buy_date,
                "sell_date": r.sell_date,
                "units": r.units,
                "buy_amount": r.buy_amount,
                "buy_fees": r.buy_fees,
                "buy_stt": r.buy_stt,
                "sale_amount": r.sale_amount,
                "sale_fees": r.sale_fees,
                "sale_stt": r.sale_stt,
                "gain": r.gain,
                "rule_evidence": r.rule_evidence,
            }
            for r in report.speculative_rows
        ],
        "incomplete_rows": [
            {
                "sell_event_id": r.sell_event_id,
                "lot_id": r.lot_id,
                "instrument_name": r.instrument_name,
                "isin": r.isin,
                "acq_date": r.acq_date,
                "sell_date": r.sell_date,
                "units": r.units,
                "actual_cost": r.actual_cost,
                "sale_consideration": r.sale_consideration,
                "transfer_expenses": r.transfer_expenses,
                "term": r.term,
                "section": r.section,
                "reasons": list(r.reasons),
                "unsupported": r.unsupported,
                "gain": r.gain,
            }
            for r in report.incomplete_rows
        ],
    }


def _project_income(report: IncomeReport) -> dict[str, Any]:
    return {
        "fy": report.fy,
        "pan": report.pan,
        "totals": {
            "total_income": report.total_income,
            "total_dividend": report.total_dividend,
            "taxable_dividend": report.taxable_dividend,
            "exempt_dividend": report.exempt_dividend,
            "dividend_115bbda_taxable": report.dividend_115bbda_taxable,
            "gross_interest": report.gross_interest,
            "taxable_interest": report.taxable_interest,
            "exempt_interest": report.exempt_interest,
            "unknown_interest": report.unknown_interest,
            "epf_taxable_interest": report.epf_taxable_interest,
            "epf_exempt_interest": report.epf_exempt_interest,
            "epf_unknown_interest": report.epf_unknown_interest,
            "sgb_interest": report.sgb_interest,
            "ppf_interest": report.ppf_interest,
            "other_interest": report.other_interest,
            "not_verified": report.not_verified,
        },
        "dividend_quarters": [
            {
                "quarter": q.quarter,
                "start_date": q.start_date,
                "end_date": q.end_date,
                "taxable_dividend": q.taxable_dividend,
                "exempt_dividend": q.exempt_dividend,
                "total_dividend": q.total_dividend,
            }
            for q in report.dividend_quarters
        ],
        "by_instrument": [
            {
                "instrument_name": row.instrument_name,
                "isin": row.isin,
                "kind": row.kind,
                "events_count": row.events_count,
                "total_amount": row.total_amount,
                "taxable_amount": row.taxable_amount,
                "exempt_amount": row.exempt_amount,
                "unknown_interest": row.unknown_interest,
            }
            for row in report.by_instrument
        ],
        "events": [
            {
                "event_id": ev.event_id,
                "trade_date": ev.trade_date,
                "event_type": ev.event_type,
                "instrument_name": ev.instrument_name,
                "isin": ev.isin,
                "kind": ev.kind,
                "amount": ev.amount,
                "taxable_amount": ev.taxable_amount,
                "exempt_amount": ev.exempt_amount,
                "tax_bucket": ev.tax_bucket,
                "rule_section": ev.rule_section,
                "rule_status": ev.rule_status,
                "rule_evidence": ev.rule_evidence,
            }
            for ev in report.events
        ],
    }


def build_case_outputs(
    spec: ReferenceSpec,
    *,
    mutate_case: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, bytes]:
    """Generate all reference files (relative path -> raw bytes) for one ReferenceSpec."""
    files: dict[str, bytes] = {}
    case = load_case_file(spec.path)
    if mutate_case is not None:
        case = mutate_case(case)

    with _pinned_clock(), tempfile.TemporaryDirectory(prefix="chavanni-ref-") as tmp:
        loaded = load_case(
            case,
            Path(tmp),
            as_of=AS_OF,
            fixed_pan_ids=True,
            prices=spec.prices or None,
        )
        try:
            conn = loaded.conn
            ledger = loaded.ledger
            replay = loaded.replay
            cid = spec.case_id

            # 1. Holdings (+ open lots & unmatched sales)
            holdings = compute_holdings(ledger, replay)
            unmatched = compute_unmatched_sales(ledger, replay)
            files[f"holdings/{cid}.json"] = _to_json_bytes(
                _project_holdings(holdings, list(replay.open_lots), unmatched)
            )

            # 2. Summary (Overview)
            overview = compute_overview(
                ledger,
                conn,
                loaded.cfg,
                pan=None,
                bucket="all",
                period="ALL",
                today=AS_OF,
                replay=replay,
            )
            files[f"summary/{cid}.json"] = _to_json_bytes(_project_summary(overview))

            # 3. Returns (portfolio totals, per-instrument XIRR, TWR series)
            totals = portfolio_totals(ledger, holdings, replay=replay)
            inst_xirrs: list[tuple[str, str | None, XirrResult]] = []
            holding_by_inst = {h.instrument_id: h for h in holdings}
            for inst_id in sorted(
                ledger.instruments, key=lambda iid: (ledger.instruments[iid].name, iid)
            ):
                inst = ledger.instruments[inst_id]
                h = holding_by_inst.get(inst_id)
                cur_val = h.market_value if h is not None else Decimal("0")
                res = xirr_for_instrument(ledger, inst_id, current_value=cur_val)
                inst_xirrs.append((inst.name, inst.isin, res))
            twr = twr_and_series(
                ledger,
                date(1900, 1, 1),
                AS_OF,
                replay=replay,
            )
            files[f"returns/{cid}.json"] = _to_json_bytes(
                _project_returns(totals, inst_xirrs, twr)
            )

            # 4. Gains, Income, CSV exports, and Tax Pack per person and FY
            people = case["inputs"].get("people", [])
            for p_idx, person in enumerate(people):
                pan = str(person["pan"]).upper()
                p_suffix = "" if p_idx == 0 else f"-p{p_idx + 1}"
                for fy in case_fys(case):
                    gains = realized_gains(ledger, fy, pan, replay=replay)
                    income = compute_income(ledger, fy, pan=pan, replay=replay)
                    files[f"gains/{cid}-{fy}{p_suffix}.json"] = _to_json_bytes(
                        _project_gains(ledger, gains)
                    )
                    files[f"income/{cid}-{fy}{p_suffix}.json"] = _to_json_bytes(
                        _project_income(income)
                    )

                    if spec.include_exports:
                        files[f"exports/{cid}/{fy}{p_suffix}-schedule_112a.csv"] = (
                            _normalize_text_bytes(export_schedule_112a_csv(gains).encode("utf-8"))
                        )
                        files[f"exports/{cid}/{fy}{p_suffix}-income.csv"] = (
                            _normalize_text_bytes(export_income_csv(income).encode("utf-8"))
                        )

                    if p_idx == 0 and fy in spec.tax_pack_fys:
                        pack = build_tax_pack(
                            ledger=ledger,
                            gains=gains,
                            income=income,
                            generated_at=FIXED_UTC,
                        )
                        with zipfile.ZipFile(io.BytesIO(pack.zip_bytes), "r") as zf:
                            for member in zf.namelist():
                                files[f"tax_pack/{cid}-{fy}/{member}"] = _normalize_text_bytes(
                                    zf.read(member)
                                )

            # 5. Ledger CSV & Archive exports
            if spec.include_exports:
                files[f"exports/{cid}/ledger.csv"] = export_ledger_csv(conn).encode("utf-8")
            if spec.include_archive:
                archive_bytes = export_ledger_archive(conn)
                with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
                    present = set(zf.namelist())
                    for member in ARCHIVE_MEMBERS:
                        if member not in present:
                            raise KeyError(f"Expected archive member {member!r} missing")
                        raw = zf.read(member)
                        if member == "manifest.csv":
                            raw = _normalize_manifest_csv(raw)
                        files[f"archive/{cid}/{member}"] = raw
        finally:
            loaded.conn.close()

    return files


def build_all_reference_outputs(
    specs: tuple[ReferenceSpec, ...] = REFERENCE_SPECS,
) -> dict[str, bytes]:
    """Generate every reference output file across all curated ledgers."""
    all_files: dict[str, bytes] = {}
    for spec in specs:
        for rel, content in build_case_outputs(spec).items():
            if rel in all_files:
                raise ValueError(f"Duplicate reference output path: {rel}")
            all_files[rel] = content
    return dict(sorted(all_files.items()))


def _iter_reference_files(root: Path) -> set[str]:
    """Return repo-style relative paths of non-hidden files under ``root``."""
    out: set[str] = set()
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        out.add(rel.as_posix())
    return out


def write_reference_outputs(
    target_dir: Path = REFERENCE_OUTPUT_DIR,
    specs: tuple[ReferenceSpec, ...] = REFERENCE_SPECS,
) -> dict[str, bytes]:
    """Write all reference output files; only prune stale files in ``REFERENCE_OUTPUT_DIR``."""
    expected = build_all_reference_outputs(specs)
    target_dir.mkdir(parents=True, exist_ok=True)
    pruning_default = target_dir.resolve() == REFERENCE_OUTPUT_DIR.resolve()
    if pruning_default:
        existing = _iter_reference_files(target_dir)
        for stale in sorted(existing - set(expected)):
            (target_dir / stale).unlink()
    for rel, data in expected.items():
        dest = target_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    if pruning_default:
        for directory in sorted(
            (p for p in target_dir.rglob("*") if p.is_dir()),
            key=lambda p: len(p.parts),
            reverse=True,
        ):
            try:
                directory.rmdir()
            except OSError:
                pass
    return expected


def compare_reference_outputs(
    target_dir: Path = REFERENCE_OUTPUT_DIR,
    specs: tuple[ReferenceSpec, ...] = REFERENCE_SPECS,
) -> list[str]:
    """Compare generated reference outputs byte-for-byte with files on disk."""
    expected = build_all_reference_outputs(specs)
    if not target_dir.exists():
        return [f"Reference output directory missing: {target_dir}"]
    actual_paths = _iter_reference_files(target_dir)
    expected_paths = set(expected)
    diffs: list[str] = []
    for missing in sorted(expected_paths - actual_paths):
        diffs.append(f"missing: {missing}")
    for extra in sorted(actual_paths - expected_paths):
        diffs.append(f"unexpected: {extra}")
    for rel in sorted(expected_paths & actual_paths):
        disk_bytes = (target_dir / rel).read_bytes()
        if disk_bytes != expected[rel]:
            diffs.append(f"changed: {rel}")
    return diffs
