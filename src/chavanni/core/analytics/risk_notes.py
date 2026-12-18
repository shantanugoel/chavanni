"""Proactive Overview right-margin risk, tax, and freshness notes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from chavanni.core.analytics.lookthrough import LookThroughReport, compute_look_through
from chavanni.core.config import Config
from chavanni.core.ledger.engine import compute_holdings, compute_reconcile, indian_fy, replay_lots
from chavanni.core.ledger.models import ZERO, HoldingSummary, Ledger, ReplayResult
from chavanni.core.ledger.settlement import find_possible_double_counts
from chavanni.core.log_redaction import redact_pans
from chavanni.core.tax.gains import has_approaching_ltcg_lot, realized_gains


@dataclass(frozen=True, slots=True)
class RiskNote:
    note_key: str
    severity: str  # warning | info | error
    title: str
    body: str
    link_path: str
    link_label: str


def _fmt_inr_compact(val: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = 120
        ctx.Emax = 999_999_999
        ctx.Emin = -999_999_999
        if val >= Decimal("10000000"):
            return f"₹{(val / Decimal('10000000')):.2f} Cr"
        if val >= Decimal("100000"):
            return f"₹{(val / Decimal('100000')):.2f} L"
        return f"₹{val:,.0f}"


def compute_risk_notes(
    ledger: Ledger,
    config: Config,
    *,
    dismissed: dict[str, tuple[str, str | None]],
    pan_ids: Mapping[str, str],
    pan: str | None = None,
    holdings_list: list[HoldingSummary] | None = None,
    lookthrough: LookThroughReport | None = None,
    replay: ReplayResult | None = None,
) -> list[RiskNote]:
    """Generate concise, actionable margin notes for the Overview screen.

    `pan_ids` maps each PAN to its opaque id (`chavanni.core.pans.pan_ids`). Note keys and links
    use that id, never the PAN: note keys travel in URL paths when a note is dismissed.
    """
    today = ledger.as_of
    rep = replay if replay is not None else replay_lots(ledger)
    h_list = holdings_list if holdings_list is not None else compute_holdings(ledger, rep, pan=pan)
    lt = lookthrough if lookthrough is not None else compute_look_through(ledger, pan=pan, holdings_list=h_list)
    notes: list[RiskNote] = []

    # 1. Reconcile mismatches
    reconcile_rows = compute_reconcile(ledger, pan=pan)
    mismatches = [r for r in reconcile_rows if r.status == "mismatch"]
    if mismatches:
        notes.append(
            RiskNote(
                note_key="reconcile:mismatches",
                severity="warning",
                title=f"{len(mismatches)} statement balance mismatch{'es' if len(mismatches) > 1 else ''}",
                body=f"{mismatches[0].instrument_name} differs by {mismatches[0].diff_units:+.3f} units vs statement.",
                link_path="/reconcile",
                link_label="Review Reconcile",
            )
        )

    # 1b. Shares counted twice: broker trades plus a depository row for the same shares (#14)
    doubles = [d for d in find_possible_double_counts(ledger) if pan is None or d.pan == pan]
    if doubles:
        notes.append(
            RiskNote(
                note_key="reconcile:double_counts",
                severity="warning",
                title=f"{len(doubles)} holding{'s' if len(doubles) > 1 else ''} may be counted twice",
                body=(
                    f"{doubles[0].instrument_name}: {doubles[0].units:.3f} units appear as broker trades "
                    f"and again as a {doubles[0].depository_noun}. Undo the depository import and import it again."
                ),
                link_path="/reconcile",
                link_label="Review Reconcile",
            )
        )

    # 2. Regular plan drag (VRO-style alert)
    if lt.regular_plan_value > ZERO:
        notes.append(
            RiskNote(
                note_key="plan:regular_drag",
                severity="warning",
                title="Regular plan funds detected",
                body=(
                    f"{_fmt_inr_compact(lt.regular_plan_value)} sits in Regular MF plans "
                    f"(~{_fmt_inr_compact(lt.estimated_annual_commission_drag)}/yr estimated commission drag)."
                ),
                link_path="/overlap",
                link_label="Inspect plan audit",
            )
        )

    # 3. Per-PAN Section 112A harvest headroom: the exemption plus any losses new gains would
    # set off first, so it can be more than the exemption itself.
    fy = indian_fy(today)
    target_pans = [pan] if pan else sorted(ledger.pans.keys())
    for p in target_pans:
        g = realized_gains(ledger, fy, p, replay=rep)
        pid = pan_ids.get(p)
        if pid is None:
            continue  # no opaque id, so no key or link that keeps the PAN out of URLs
        label = redact_pans(ledger.pans[p].label) if p in ledger.pans else f"PAN ••••{p[-4:]}"
        if not g.totals_complete:
            # A sale with an unknown cost or date may hold a gain or a loss, so the room left is
            # unknown: never state a figure that could lead to more tax than shown (#13).
            n = g.excluded_sales_count
            notes.append(
                RiskNote(
                    note_key=f"tax:headroom_unknown:{pid}:{fy}",
                    severity="warning",
                    title=f"Tax-free LTCG room unknown ({label})",
                    body=(
                        f"{n} sale{'' if n == 1 else 's'} in FY {fy} for PAN ••••{p[-4:]} "
                        f"need{'s' if n == 1 else ''} a cost, purchase date or earlier purchase on "
                        "record, so the Section 112A room left is unknown until they are resolved."
                    ),
                    link_path=f"/tax?pan_id={pid}",
                    link_label="Review sales",
                )
            )
        elif g.ltcg_112a_headroom > Decimal("5000"):
            notes.append(
                RiskNote(
                    note_key=f"tax:headroom:{pid}:{fy}",
                    severity="info",
                    title=f"LTCG harvest headroom ({label})",
                    body=(
                        f"About {_fmt_inr_compact(g.ltcg_112a_headroom)} more equity LTCG (Section 112A) "
                        f"can be realized in FY {fy} for PAN ••••{p[-4:]} without adding to the estimated tax."
                        + (f" {g.estimate_note}" if g.estimate_note else "")
                    ),
                    link_path=f"/tax?pan_id={pid}",
                    link_label="View Tax Harvesting",
                )
            )

    # 4. Approaching LTCG boundary
    approaching = has_approaching_ltcg_lot(ledger, pan=pan, within_days=30)
    if approaching:
        name, days, ltcg_d, rule_note = approaching[0]
        notes.append(
            RiskNote(
                note_key=f"tax:approaching_ltcg:{name}",
                severity="info",
                title="Lot crossing 1-year LTCG mark",
                body=(
                    f"{name} turns long-term in {days} days ({ltcg_d.strftime('%d %b %Y')})."
                    + (f" {rule_note}" if rule_note else "")
                ),
                link_path="/holdings",
                link_label="Check lots",
            )
        )

    # 5. High pairwise MF overlap (>40%)
    high_overlap = [
        c
        for c in lt.overlap_matrix
        if c.scheme_a_id < c.scheme_b_id and c.overlap_pct >= Decimal("40")
    ]
    if high_overlap:
        top = max(high_overlap, key=lambda c: c.overlap_pct)
        notes.append(
            RiskNote(
                note_key=f"overlap:high:{top.scheme_a_id}:{top.scheme_b_id}",
                severity="warning",
                title=f"High fund overlap ({top.overlap_pct:.1f}%)",
                body=f"{top.scheme_a_name} and {top.scheme_b_name} share {top.common_stocks} stocks.",
                link_path="/overlap",
                link_label="Open Overlap Matrix",
            )
        )

    # 6. Single-stock concentration (>10%)
    over_10 = [u for u in lt.underlying_stocks if u.total_pct > Decimal("10")]
    if over_10:
        top_s = over_10[0]
        notes.append(
            RiskNote(
                note_key=f"concentration:{top_s.isin}",
                severity="warning",
                title=f"Single-stock weight {top_s.total_pct:.1f}%",
                body=f"Look-through exposure to {top_s.name} exceeds 10% of equity.",
                link_path="/overlap",
                link_label="Inspect look-through",
            )
        )

    # 7. Stale statement imports
    for src_kind, imp_date in sorted(ledger.import_latest_dates.items()):
        threshold = config.staleness_days.get(src_kind, 35)
        age = (today - imp_date).days
        if age > threshold:
            notes.append(
                RiskNote(
                    note_key=f"stale:{src_kind}",
                    severity="warning",
                    title=f"Stale statement: {src_kind}",
                    body=f"Last {src_kind} import was {age} days ago (threshold {threshold} d).",
                    link_path="/inbox",
                    link_label="Upload update",
                )
            )

    # Filter dismissed / snoozed notes
    visible: list[RiskNote] = []
    for n in notes:
        d_info = dismissed.get(n.note_key)
        if d_info is not None:
            action, until_str = d_info
            if action == "dismiss":
                continue
            if action == "snooze" and until_str:
                try:
                    if date.fromisoformat(until_str) >= today:
                        continue
                except ValueError:
                    pass
        visible.append(n)
    return visible
