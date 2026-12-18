"""Pure-Python Decimal ledger loader, FIFO lot replay, holdings valuation, and reconciliation."""

from __future__ import annotations

import json
import re
import sqlite3
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from chavanni.core.clock import to_ist_date, today_ist
from chavanni.core.ledger.models import (
    HUNDRED,
    ONE,
    ZERO,
    Account,
    CashBalanceState,
    ClosedLotMatch,
    CorporateAction,
    FyInterestSplit,
    HoldingSummary,
    Instrument,
    Ledger,
    LedgerEvent,
    MfHoldingRow,
    OpenLot,
    PanInfo,
    PricePoint,
    ReconcileAccountPart,
    ReconcileRow,
    ReplayResult,
    SchemeClassRow,
    StatementSnapshot,
    UnmatchedDisposal,
    UnmatchedSale,
)
from chavanni.core.ledger.quality import (
    ACQUIRED_ON_KEY,
    COST_KNOWN_KEY,
    KNOWN,
    UNMATCHED_SALE_NOTE,
    AcquisitionFacts,
    acquisition_facts,
    is_opening_balance,
)
from chavanni.core.ledger.settlement import (
    DEPOSITORY_ACCOUNT_KINDS,
    POOLED_INSTRUMENT_KINDS,
    account_order_key,
    apply_settlement,
    depository_order_key,
    event_content_hash,
    is_depository_row,
    is_market_sale,
)

# See docs/tax-rules.md#grandfathering-31-jan-2018
DATE_2018_01_31 = date(2018, 1, 31)
# See docs/tax-rules.md#epf-taxable-interest
EPF_TAXABLE_THRESHOLD = Decimal("250000")

ACQUISITION_EVENTS = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "DIVIDEND_REINVEST",
        "SWITCH_IN",
        "SWITCH_IN_MERGER",
        "SEGREGATION",
        "SGB_ISSUE",
        "TRANSFER_IN",
        "RSU_VEST",
    }
)
DISPOSAL_EVENTS = frozenset(
    {
        "SELL",
        "SWITCH_OUT",
        "SWITCH_OUT_MERGER",
        "REDEMPTION",
        "TRANSFER_OUT",
    }
)
CASH_LEDGER_KINDS = frozenset({"epf", "ppf", "custom"})
FY_RE = re.compile(r"^(\d{4})-(\d{2})$")


def indian_fy(d: date) -> str:
    """Return Indian FY string e.g. '2026-27' for a date."""
    start_year = d.year if d.month >= 4 else d.year - 1
    end_short = (start_year + 1) % 100
    return f"{start_year}-{end_short:02d}"


def fy_bounds(fy: str) -> tuple[date, date]:
    """Return (start_date, end_date) for an Indian FY like '2026-27'."""
    m = FY_RE.match(fy.strip())
    if not m:
        raise ValueError(f"Invalid Indian FY '{fy}'; expected YYYY-YY (e.g. 2026-27).")
    start_year = int(m.group(1))
    end_short = int(m.group(2))
    if end_short != (start_year + 1) % 100:
        raise ValueError(f"Invalid Indian FY '{fy}'; end year does not follow start year.")
    return date(start_year, 4, 1), date(start_year + 1, 3, 31)


def _dec(val: str | None, default: Decimal = ZERO) -> Decimal:
    if val is None or val == "":
        return default
    return Decimal(val)


def load_ledger(
    conn: sqlite3.Connection,
    as_of: date | None = None,
    *,
    instrument_ids: list[int] | tuple[int, ...] | set[int] | None = None,
) -> Ledger:
    """Load all facts and reference data as of `as_of` in a single read transaction.

    `instrument_ids` is an optional internal filter for snapshot captures; it never changes the
    result for the selected instruments.
    """
    effective_as_of = as_of or today_ist()
    as_of_iso = effective_as_of.isoformat()
    allowed = sorted({int(i) for i in instrument_ids}) if instrument_ids is not None else None
    inst_where = ""
    inst_params: tuple[object, ...] = ()
    if allowed is not None:
        if allowed:
            inst_where = f" AND instrument_id IN ({','.join('?' for _ in allowed)})"
            inst_params = tuple(allowed)
        else:
            inst_where = " AND 0"
    inst_where_only = inst_where.replace(" AND ", " WHERE ", 1) if inst_where else ""

    pans: dict[str, PanInfo] = {}
    for r in conn.execute("SELECT pan, label, is_primary FROM pans"):
        pans[r["pan"]] = PanInfo(
            pan=r["pan"],
            label=r["label"],
            is_primary=bool(r["is_primary"]),
        )

    accounts: dict[int, Account] = {}
    for r in conn.execute("SELECT * FROM accounts"):
        accounts[r["id"]] = Account(
            id=r["id"],
            kind=r["kind"],
            institution=r["institution"],
            external_id=r["external_id"],
            owner_pan=r["owner_pan"],
            holding_pattern=r["holding_pattern"],
            owner_confirmed_at=r["owner_confirmed_at"],
            status=r["status"],
            superseded_by=r["superseded_by"],
        )

    instruments: dict[int, Instrument] = {}
    inst_query = (
        (f"SELECT * FROM instruments WHERE id IN ({','.join('?' for _ in allowed)})" if allowed else "SELECT * FROM instruments WHERE 0")
        if allowed is not None
        else "SELECT * FROM instruments"
    )
    for r in conn.execute(inst_query, tuple(allowed) if allowed else ()):
        instruments[r["id"]] = Instrument(
            id=r["id"],
            kind=r["kind"],
            isin=r["isin"],
            amfi_code=r["amfi_code"],
            ticker=r["ticker"],
            exchange=r["exchange"],
            name=r["name"],
            amc=r["amc"],
            category=r["category"],
            sub_category=r["sub_category"],
            plan_type=r["plan_type"],
            option_type=r["option_type"],
            sector=r["sector"],
            market_cap=r["market_cap"],
            ter=_dec(r["ter"]) if r["ter"] is not None else None,
            currency=r["currency"],
            metadata=json.loads(r["metadata"] or "{}"),
        )

    raw_events = conn.execute(
        f"""
        SELECT * FROM ledger_events
        WHERE trade_date <= ?{inst_where}
        ORDER BY trade_date ASC, id ASC
        """,
        (as_of_iso, *inst_params),
    ).fetchall()

    reversed_ids: set[int] = set()
    for r in raw_events:
        if r["event_type"] == "REVERSAL" and r["related_event_id"] is not None:
            reversed_ids.add(int(r["related_event_id"]))

    live_events: list[LedgerEvent] = []
    for r in raw_events:
        if r["event_type"] == "REVERSAL":
            continue
        if int(r["id"]) in reversed_ids:
            continue
        live_events.append(
            LedgerEvent(
                id=r["id"],
                event_type=r["event_type"],
                account_id=r["account_id"],
                instrument_id=r["instrument_id"],
                trade_date=date.fromisoformat(r["trade_date"]),
                settle_date=date.fromisoformat(r["settle_date"]) if r["settle_date"] else None,
                quantity=Decimal(r["quantity"]),
                price=Decimal(r["price"]),
                amount=Decimal(r["amount"]),
                fees=Decimal(r["fees"]),
                currency=r["currency"],
                related_event_id=r["related_event_id"],
                source_kind=r["source_kind"],
                import_file_id=r["import_file_id"],
                dedup_key=r["dedup_key"],
                occurrence_index=r["occurrence_index"],
                detail=json.loads(r["detail"] or "{}"),
            )
        )

    # Settlement is derived from the live source rows (issue #14): matched depository quantities
    # are hidden from lot replay and partial remainders become in-memory remainder rows.
    settled = apply_settlement(live_events, accounts)
    events = settled.events

    if any("restored_root" in ev.detail for ev in events):
        # An event restored by import undo is a new row; list it at the original row's place.
        events.sort(key=lambda ev: (ev.trade_date, int(ev.detail.get("restored_root") or ev.id), ev.id))

    corporate_actions: dict[int, list[CorporateAction]] = defaultdict(list)
    for r in conn.execute(
        f"""
        SELECT * FROM corporate_actions WHERE ex_date <= ?{inst_where}
        ORDER BY ex_date ASC,
                 CASE action_kind WHEN 'SPLIT' THEN 0 WHEN 'DEMERGER' THEN 1 ELSE 2 END ASC,
                 id ASC
        """,
        (as_of_iso, *inst_params),
    ):
        corporate_actions[r["instrument_id"]].append(
            CorporateAction(
                id=r["id"],
                instrument_id=r["instrument_id"],
                action_kind=r["action_kind"],
                ex_date=date.fromisoformat(r["ex_date"]),
                record_date=date.fromisoformat(r["record_date"]) if r["record_date"] else None,
                ratio_num=Decimal(r["ratio_num"]),
                ratio_den=Decimal(r["ratio_den"]),
                detail=json.loads(r["detail"] or "{}"),
                source=r["source"],
            )
        )

    prices_by_inst: dict[int, list[PricePoint]] = defaultdict(list)
    for r in conn.execute(
        f"""
        SELECT * FROM prices WHERE as_of <= ?{inst_where}
        ORDER BY instrument_id ASC, as_of ASC,
                 CASE source
                     WHEN 'amfi_nav' THEN 3
                     WHEN 'nse_bhavcopy' THEN 3
                     WHEN 'mfapi_nifty50_tri' THEN 2
                     ELSE 1
                 END ASC,
                 source ASC
        """,
        (as_of_iso, *inst_params),
    ):
        prices_by_inst[r["instrument_id"]].append(
            PricePoint(
                instrument_id=r["instrument_id"],
                as_of=date.fromisoformat(r["as_of"]),
                source=r["source"],
                price=Decimal(r["price"]),
                prev_close=Decimal(r["prev_close"]) if r["prev_close"] is not None else None,
                currency=r["currency"],
            )
        )

    scheme_classes: dict[int, list[SchemeClassRow]] = defaultdict(list)
    sc_query = (
        f"SELECT * FROM scheme_classification{inst_where_only} ORDER BY instrument_id ASC, effective_from ASC"
        if allowed is not None
        else "SELECT * FROM scheme_classification ORDER BY instrument_id ASC, effective_from ASC"
    )
    for r in conn.execute(sc_query, tuple(allowed) if allowed else ()):
        scheme_classes[r["instrument_id"]].append(
            SchemeClassRow(
                instrument_id=r["instrument_id"],
                effective_from=date.fromisoformat(r["effective_from"]),
                effective_to=date.fromisoformat(r["effective_to"]) if r["effective_to"] else None,
                basis=r["basis"],
                source=r["source"],
            )
        )

    nav_2018: dict[int, Decimal] = {}
    nav_query = (
        (f"SELECT instrument_id, fmv FROM nav_2018_01_31 WHERE instrument_id IN ({','.join('?' for _ in allowed)})" if allowed else "SELECT instrument_id, fmv FROM nav_2018_01_31 WHERE 0")
        if allowed is not None
        else "SELECT instrument_id, fmv FROM nav_2018_01_31"
    )
    for r in conn.execute(nav_query, tuple(allowed) if allowed else ()):
        nav_2018[r["instrument_id"]] = Decimal(r["fmv"])

    snapshots: list[StatementSnapshot] = []
    for r in conn.execute(
        f"""
        SELECT s.* FROM statement_snapshots s
        JOIN import_files f ON f.id = s.import_file_id
        WHERE f.status = 'committed' AND s.as_of <= ?{inst_where.replace('instrument_id', 's.instrument_id')}
        ORDER BY s.as_of DESC, s.id DESC
        """,
        (as_of_iso, *inst_params),
    ):
        snapshots.append(
            StatementSnapshot(
                id=r["id"],
                import_file_id=r["import_file_id"],
                account_id=r["account_id"],
                instrument_id=r["instrument_id"],
                as_of=date.fromisoformat(r["as_of"]),
                reported_units=Decimal(r["reported_units"]),
                reported_value=(
                    Decimal(r["reported_value"]) if r["reported_value"] is not None else None
                ),
                source_kind=r["source_kind"],
            )
        )

    mf_holdings: dict[int, list[MfHoldingRow]] = defaultdict(list)
    mf_query = (
        (f"SELECT * FROM mf_portfolio_holdings WHERE scheme_id IN ({','.join('?' for _ in allowed)}) ORDER BY scheme_id, month DESC" if allowed else "SELECT * FROM mf_portfolio_holdings WHERE 0")
        if allowed is not None
        else "SELECT * FROM mf_portfolio_holdings ORDER BY scheme_id, month DESC"
    )
    for r in conn.execute(mf_query, tuple(allowed) if allowed else ()):
        mf_holdings[r["scheme_id"]].append(
            MfHoldingRow(
                scheme_id=r["scheme_id"],
                month=r["month"],
                holding_isin=r["holding_isin"],
                holding_name=r["holding_name"],
                weight=Decimal(r["weight"]),
                asset_type=r["asset_type"],
                sector=r["sector"],
                market_cap=r["market_cap"],
                is_hedged=bool(r["is_hedged"]),
                source=r["source"],
            )
        )

    import_latest_dates: dict[str, date] = {}
    for r in conn.execute(
        """
        SELECT source_kind, imported_at
        FROM import_files WHERE status = 'committed'
        """
    ):
        # imported_at is a UTC timestamp; its business date is the IST date.
        if r["imported_at"]:
            d = to_ist_date(r["imported_at"])
            prev_d = import_latest_dates.get(r["source_kind"])
            if prev_d is None or d > prev_d:
                import_latest_dates[r["source_kind"]] = d

    return Ledger(
        as_of=effective_as_of,
        pans=pans,
        accounts=accounts,
        instruments=instruments,
        events=events,
        corporate_actions=corporate_actions,
        prices_by_inst=prices_by_inst,
        scheme_classes=scheme_classes,
        nav_2018=nav_2018,
        snapshots=snapshots,
        mf_holdings=mf_holdings,
        import_latest_dates=import_latest_dates,
        memo={
            "_source_events": {ev.id: ev for ev in live_events},
            "_settlement_matches": settled.matches,
        },
        settlement_remainders=settled.remainders,
    )


def _statement_values(ledger: Ledger, ev: LedgerEvent) -> tuple[Decimal, ...]:
    """Market values the event's own statement reported for its account, instrument and date."""
    if ev.import_file_id is None:
        return ()
    idx: dict[tuple[int | None, int, int, date], tuple[Decimal, ...]] | None = ledger.memo.get(
        "statement_values"
    )
    if idx is None:
        idx = {}
        # Every row is kept: a statement can list one instrument twice in an account.
        for snap in ledger.snapshots:
            if snap.reported_value is None:
                continue
            key = (snap.import_file_id, snap.account_id, snap.instrument_id, snap.as_of)
            idx[key] = (*idx.get(key, ()), snap.reported_value)
        ledger.memo["statement_values"] = idx
    return idx.get((ev.import_file_id, ev.account_id, ev.instrument_id, ev.trade_date), ())


def event_facts(ledger: Ledger, ev: LedgerEvent) -> AcquisitionFacts:
    """Whether an acquisition event's cost and purchase date are known (core/ledger/quality.py)."""
    if ev.event_type not in ACQUISITION_EVENTS:
        return KNOWN
    stmt_vals: tuple[Decimal, ...] = ()
    if (
        ev.event_type == "OPENING_LOT"
        and COST_KNOWN_KEY not in ev.detail
        and is_opening_balance(ev.detail)
    ):
        stmt_vals = _statement_values(ledger, ev)
    inst = ledger.instruments.get(ev.instrument_id)
    return acquisition_facts(
        ev.event_type,
        ev.detail,
        ev.amount,
        ev.fees,
        statement_values=stmt_vals,
        instrument_kind=inst.kind if inst is not None else None,
    )


def acquisition_date(ev: LedgerEvent) -> date:
    """Date the units were acquired: the recorded original date if there is one, else the trade date."""
    if ev.event_type in _ORIGINAL_DATE_EVENTS:
        orig = ev.detail.get(ACQUIRED_ON_KEY)
        if orig:
            return date.fromisoformat(str(orig))
    return ev.trade_date


_ORIGINAL_DATE_EVENTS = frozenset({"SWITCH_IN_MERGER", "TRANSFER_IN", "SEGREGATION", "OPENING_LOT"})


def _apply_corporate_action(
    lots: deque[OpenLot], ca: CorporateAction, owner_pan: str | None, account_id: int
) -> None:
    """Apply split, bonus, or demerger to existing open lots in place.

    See docs/tax-rules.md#corporate-actions-and-transfers and
    docs/tax-rules.md#grandfathering-31-jan-2018 (split adjustment of the 31-Jan-2018 value).
    """
    if not lots:
        return
    if ca.action_kind == "SPLIT":
        # Split lots keep their original date; the doc marks that Unverified and uses the split date
        # for gains (docs/tax-rules.md#corporate-actions-and-transfers, difference 20, #68).
        if ca.ratio_den <= ZERO or ca.ratio_num <= ZERO:
            return
        factor = ca.ratio_num / ca.ratio_den
        for lot in lots:
            if lot.acq_date < ca.ex_date:
                lot.remaining_units *= factor
                lot.original_units *= factor
                lot.unit_cost = (
                    lot.remaining_cost / lot.remaining_units
                    if lot.remaining_units > ZERO
                    else ZERO
                )
                if ca.ex_date > DATE_2018_01_31:
                    lot.post_2018_split_factor *= factor
    elif ca.action_kind == "BONUS":
        if ca.ratio_den <= ZERO or ca.ratio_num <= ZERO:
            return
        bonus_units = sum(
            (lot.remaining_units * (ca.ratio_num / ca.ratio_den) for lot in lots if lot.acq_date < ca.ex_date),
            ZERO,
        )
        if bonus_units > ZERO:
            first = lots[0]
            synth_id = -(ca.id * 1_000_000 + account_id)
            lots.append(
                OpenLot(
                    lot_id=synth_id,
                    account_id=first.account_id,
                    instrument_id=first.instrument_id,
                    owner_pan=owner_pan,
                    acq_date=ca.ex_date,
                    event_type="BONUS",
                    original_units=bonus_units,
                    remaining_units=bonus_units,
                    unit_cost=ZERO,
                    remaining_cost=ZERO,
                    remaining_fees=ZERO,
                    post_2018_split_factor=ONE,
                    fifo_key=(ca.ex_date, -1, ca.id),
                )
            )
    elif ca.action_kind == "DEMERGER":
        raw_pct = ca.detail.get("retained_cost_pct", "100")
        try:
            pct_val = Decimal(str(raw_pct if raw_pct not in (None, "") else "100"))
        except InvalidOperation:
            return
        if not pct_val.is_finite() or pct_val < ZERO or pct_val > HUNDRED:
            return
        pct = pct_val / HUNDRED
        for lot in lots:
            if lot.acq_date < ca.ex_date:
                lot.remaining_cost = lot.remaining_cost * pct
                lot.remaining_fees = lot.remaining_fees * pct
                lot.unit_cost = (
                    lot.remaining_cost / lot.remaining_units
                    if lot.remaining_units > ZERO
                    else ZERO
                )


def _event_sort_key(ev: LedgerEvent) -> tuple[date, int, str, int, int]:
    # Same-day buys sort before sells; see docs/tax-rules.md#intraday-speculative
    if ev.event_type == "OPENING_LOT":
        prio = 0
    elif ev.event_type in ACQUISITION_EVENTS:
        prio = 1
    elif ev.event_type in DISPOSAL_EVENTS:
        prio = 2
    else:
        prio = 3
    exec_time = str(ev.detail.get("order_execution_time") or "")
    # An event restored by import undo is a new row; it keeps the original row's position.
    position = int(ev.detail.get("restored_root") or ev.id)
    return (ev.trade_date, prio, exec_time, position, ev.id)


Checkpoint = tuple[Decimal, Decimal, Decimal | None, Decimal]
"""(units, remaining cost incl. fees, cash-ledger value or None, remaining cost of lots whose cost
is known) for one (account, instrument)."""


def replay_lots(ledger: Ledger, as_of: date | None = None) -> ReplayResult:
    """Replay FIFO lots per (account_id, instrument_id) up to `as_of`."""
    return _replay(ledger, as_of or ledger.as_of, None)[0]


def replay_checkpoints(
    ledger: Ledger, dates: list[date]
) -> dict[tuple[int, int], list[Checkpoint]]:
    """Return per-(account, instrument) state at each date in ONE forward FIFO pass.

    `dates` must be sorted ascending and unique; each returned list is index-aligned with it.
    State at date d is identical to `replay_lots(ledger, as_of=d)` (events with trade_date <= d and
    corporate actions with ex_date <= d applied).
    """
    if not dates:
        return {}
    if any(dates[i] >= dates[i + 1] for i in range(len(dates) - 1)):
        raise ValueError("replay_checkpoints requires sorted, unique dates")
    return _replay(ledger, dates[-1], dates)[1]


def _lots_checkpoint(lots: deque[OpenLot]) -> Checkpoint:
    units = ZERO
    cost = ZERO
    known_cost = ZERO
    for lot in lots:
        if lot.remaining_units > ZERO:
            units += lot.remaining_units
            cost += lot.remaining_cost + lot.remaining_fees
            if lot.cost_known:
                known_cost += lot.remaining_cost + lot.remaining_fees
    return (units, cost, None, known_cost)


def _account_order_key(ledger: Ledger, account_id: int) -> tuple[int, str, str, str, int]:
    acc = ledger.accounts[account_id]
    broker = acc.kind == "broker" or acc.institution == "Zerodha"
    return (0 if broker else 1, acc.kind, acc.institution, acc.external_id, account_id)


def _deterministic_event_sort_key(ledger: Ledger, ev: LedgerEvent) -> tuple[object, ...]:
    """A total content order used whenever a replay group contains depository rows.

    Same-day depository rows are ordered by content (type, direction, quantity, normalized
    narration, row hash), never by CSV position or `ev.id`. Other events in the same mixed group
    also use stable content instead of ids, so import order and row order cannot change FIFO lots
    or tax. Pure non-CDSL groups keep `_event_sort_key()` exactly as on main.
    """
    trade_date, prio, exec_time, _position, _ev_id = _event_sort_key(ev)
    acc = ledger.accounts.get(ev.account_id)
    if is_depository_row(ev):
        if acc is not None:
            dep = depository_order_key(ev, acc)
        else:
            dep = (
                ev.trade_date,
                1 if is_market_sale(ev.event_type, ev.detail) else 0,
                ev.event_type,
                "in" if ev.event_type == "TRANSFER_IN" else "out",
                abs(ev.quantity),
                "",
                event_content_hash(ev, None),
            )
        sub = dep[2:]
        return (trade_date, prio, dep[1], exec_time, 1, sub)
    content_hash = event_content_hash(ev, acc)
    direction = (
        "buy"
        if ev.event_type == "BUY"
        else "sell"
        if ev.event_type == "SELL"
        else ev.event_type.lower()
    )
    sub = (ev.event_type, direction, abs(ev.quantity), "", content_hash)
    return (
        trade_date,
        prio,
        1 if is_market_sale(ev.event_type, ev.detail) else 0,
        exec_time,
        0,
        sub,
    )


def _merge_pool_events(
    ledger: Ledger,
    keys: list[tuple[int, int]],
    grouped_events: dict[tuple[int, int], list[LedgerEvent]],
    account_ids: list[int],
) -> list[LedgerEvent]:
    """Sort every event in a pool with one total key (never merge differently sorted lists)."""
    _ = account_ids
    all_events: list[LedgerEvent] = []
    for key in keys:
        all_events.extend(grouped_events[key])
    if any(is_depository_row(ev) for ev in all_events):
        all_events.sort(key=lambda ev: _deterministic_event_sort_key(ledger, ev))
    else:
        all_events.sort(key=_event_sort_key)
    return all_events


def _replay(
    ledger: Ledger, cutoff: date, checkpoints: list[date] | None
) -> tuple[ReplayResult, dict[tuple[int, int], list[Checkpoint]]]:
    cps = checkpoints or []
    n_cps = len(cps)
    cps_set = set(cps)
    cp_out: dict[tuple[int, int], list[Checkpoint]] = {}
    grouped_events: dict[tuple[int, int], list[LedgerEvent]] = defaultdict(list)
    for ev in ledger.events:
        if ev.trade_date > cutoff:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is not None and (acc.status == "superseded" or acc.superseded_by is not None):
            continue
        grouped_events[(ev.account_id, ev.instrument_id)].append(ev)

    open_lots: list[OpenLot] = []
    closed_matches: list[ClosedLotMatch] = []
    cash_balances: dict[tuple[int, int], CashBalanceState] = {}
    units_by_acc_inst: dict[tuple[int, int], Decimal] = {}
    unmatched_disposals: list[UnmatchedDisposal] = []

    # A PAN's demat and broker accounts hold the same shares (issue #14). When a PAN has more
    # than one live account for an instrument, equity, ETF and SGB accounts are replayed together
    # so a disposal that lacks units in its own account can take the shortfall from another live
    # account of that PAN. A single account keeps the ordinary per-account replay and its exact
    # `_event_sort_key()` FIFO order.
    cash_keys: list[tuple[int, int]] = []
    pools: dict[tuple[str, object, int], list[tuple[int, int]]] = defaultdict(list)
    pan_candidates: dict[tuple[str, int], list[tuple[int, int]]] = defaultdict(list)
    for key in grouped_events:
        account_id, instrument_id = key
        inst = ledger.instruments[instrument_id]
        if inst.kind in CASH_LEDGER_KINDS:
            cash_keys.append(key)
            continue
        acc = ledger.accounts[account_id]
        if (
            acc.kind in DEPOSITORY_ACCOUNT_KINDS
            and acc.status == "active"
            and acc.owner_pan
            and inst.kind in POOLED_INSTRUMENT_KINDS
        ):
            pan_candidates[(acc.owner_pan, instrument_id)].append(key)
        else:
            pools[("account", account_id, instrument_id)].append(key)
    for (pan, instrument_id), keys in pan_candidates.items():
        if len(keys) > 1:
            pools[("pan", pan, instrument_id)] = keys
        else:
            account_id = keys[0][0]
            pools[("account", account_id, instrument_id)] = keys

    for key in cash_keys:
        account_id, instrument_id = key
        evs = grouped_events[key]
        evs.sort(key=_event_sort_key)
        inst = ledger.instruments[instrument_id]
        acc = ledger.accounts[account_id]
        owner_pan = acc.owner_pan

        state = CashBalanceState(
            account_id=account_id,
            instrument_id=instrument_id,
            owner_pan=owner_pan,
        )
        exempt_corpus = ZERO
        taxable_corpus = ZERO
        cash_cps: list[Checkpoint] = []
        for ev in evs:
            while len(cash_cps) < n_cps and cps[len(cash_cps)] < ev.trade_date:
                bal = state.balance
                net_in = state.total_contributions - state.total_withdrawals
                cash_cps.append((bal, net_in, bal, net_in))
            if ev.event_type in ("CONTRIBUTION", "OPENING_LOT", "BUY"):
                state.manual_valuation = None
                state.total_contributions += ev.amount
                if inst.kind == "epf":
                    # See docs/tax-rules.md#epf-taxable-interest
                    if ev.event_type == "OPENING_LOT" and not ev.detail.get("current_fy_employee_contrib"):
                        exempt_corpus += Decimal(str(ev.detail.get("exempt_corpus", ev.amount)))
                        taxable_corpus += Decimal(str(ev.detail.get("taxable_corpus", "0")))
                    else:
                        emp_amt = Decimal(str(ev.detail.get("employee_amount", ev.amount)))
                        emplr_amt = max(ZERO, ev.amount - emp_amt)
                        fy = indian_fy(ev.trade_date)
                        prev_emp = state.fy_employee_contrib.get(fy, ZERO)
                        state.fy_employee_contrib[fy] = prev_emp + emp_amt
                        rem_headroom = max(ZERO, EPF_TAXABLE_THRESHOLD - prev_emp)
                        emp_ex = min(emp_amt, rem_headroom)
                        emp_tax = emp_amt - emp_ex
                        exempt_corpus += emp_ex + emplr_amt
                        taxable_corpus += emp_tax
            elif ev.event_type in ("WITHDRAWAL", "SELL", "REDEMPTION"):
                state.manual_valuation = None
                state.total_withdrawals += ev.amount
                if inst.kind == "epf":
                    tot_c = exempt_corpus + taxable_corpus
                    if tot_c > ZERO and ev.amount > ZERO:
                        w = min(ev.amount, tot_c)
                        tax_w = (w * taxable_corpus / tot_c).quantize(Decimal("0.01"))
                        taxable_corpus = max(ZERO, taxable_corpus - tax_w)
                        exempt_corpus = max(ZERO, exempt_corpus - (w - tax_w))
            elif ev.event_type == "INTEREST":
                state.manual_valuation = None
                if inst.kind == "epf":
                    fy = indian_fy(ev.trade_date)
                    tot_c = exempt_corpus + taxable_corpus
                    if tot_c > ZERO and taxable_corpus > ZERO:
                        tax_int = (ev.amount * taxable_corpus / tot_c).quantize(Decimal("0.01"))
                    else:
                        emp_total = state.fy_employee_contrib.get(fy, ZERO)
                        if emp_total > EPF_TAXABLE_THRESHOLD and emp_total > ZERO:
                            taxable_share = (emp_total - EPF_TAXABLE_THRESHOLD) / emp_total
                            tax_int = (ev.amount * taxable_share).quantize(Decimal("0.01"))
                        else:
                            tax_int = ZERO
                    ex_int = ev.amount - tax_int
                    state.taxable_interest += tax_int
                    state.exempt_interest += ex_int
                    taxable_corpus += tax_int
                    exempt_corpus += ex_int
                    prev = state.fy_interest.get(fy, FyInterestSplit(ZERO, ZERO))
                    state.fy_interest[fy] = FyInterestSplit(
                        taxable=prev.taxable + tax_int, exempt=prev.exempt + ex_int
                    )
                else:
                    state.exempt_interest += ev.amount
                    fy = indian_fy(ev.trade_date)
                    prev = state.fy_interest.get(fy, FyInterestSplit(ZERO, ZERO))
                    state.fy_interest[fy] = FyInterestSplit(
                        taxable=prev.taxable, exempt=prev.exempt + ev.amount
                    )
            elif ev.event_type == "VALUATION":
                state.manual_valuation = ev.amount
                state.manual_valuation_date = ev.trade_date
        while len(cash_cps) < n_cps:
            bal = state.balance
            net_in = state.total_contributions - state.total_withdrawals
            cash_cps.append((bal, net_in, bal, net_in))
        if n_cps:
            cp_out[key] = cash_cps
        cash_balances[key] = state
        units_by_acc_inst[key] = state.balance

    for pkey, keys in pools.items():
        instrument_id = keys[0][1]
        account_ids = sorted(
            {aid for aid, _ in keys}, key=lambda aid: _account_order_key(ledger, aid)
        )
        owner_pan = ledger.accounts[account_ids[0]].owner_pan
        pooled = pkey[0] == "pan"
        if pooled:
            events_all = _merge_pool_events(ledger, keys, grouped_events, account_ids)
        else:
            events_all = []
            for key in keys:
                events_all.extend(grouped_events[key])
            if any(is_depository_row(ev) for ev in events_all):
                events_all.sort(key=lambda ev: _deterministic_event_sort_key(ledger, ev))
            else:
                events_all.sort(key=_event_sort_key)
        has_depository = any(is_depository_row(ev) for ev in events_all)
        actions = [
            ca for ca in ledger.corporate_actions.get(instrument_id, []) if ca.ex_date <= cutoff
        ]
        ca_idx = 0
        lots_by_acc: dict[int, deque[OpenLot]] = {aid: deque() for aid in account_ids}
        lot_cps: dict[int, list[Checkpoint]] = {aid: [] for aid in account_ids}
        timeline_dates = sorted(
            {ev.trade_date for ev in events_all} | (cps_set if n_cps else set())
        )
        ev_idx = 0
        for day in timeline_dates:
            while ca_idx < len(actions) and actions[ca_idx].ex_date <= day:
                ca = actions[ca_idx]
                for aid in account_ids:
                    _apply_corporate_action(lots_by_acc[aid], ca, owner_pan, aid)
                ca_idx += 1
            while ev_idx < len(events_all) and events_all[ev_idx].trade_date == day:
                ev = events_all[ev_idx]
                ev_idx += 1
                aid = ev.account_id
                if ev.event_type in ACQUISITION_EVENTS:
                    lots = lots_by_acc[aid]
                    qty = abs(ev.quantity)
                    if qty <= ZERO:
                        continue
                    # An original acquisition date (a merger or transfer, or a purchase date the
                    # user entered for an opening balance) replaces the trade date for FIFO and term.
                    acq_date = acquisition_date(ev)
                    facts = event_facts(ledger, ev)
                    split_factor = ONE
                    # See docs/tax-rules.md#corporate-actions-and-transfers
                    if ev.event_type in _ORIGINAL_DATE_EVENTS:
                        if ev.detail.get("post_2018_split_factor") is not None:
                            split_factor = Decimal(str(ev.detail["post_2018_split_factor"]))
                        elif acq_date <= DATE_2018_01_31:
                            for ca in actions:
                                if (
                                    ca.action_kind == "SPLIT"
                                    and DATE_2018_01_31 < ca.ex_date <= ev.trade_date
                                    and acq_date < ca.ex_date
                                    and ca.ratio_den > ZERO
                                    and ca.ratio_num > ZERO
                                ):
                                    split_factor *= ca.ratio_num / ca.ratio_den
                    unit_cost = ev.amount / qty if qty > ZERO else ZERO
                    new_lot = OpenLot(
                        lot_id=ev.id,
                        account_id=aid,
                        instrument_id=instrument_id,
                        owner_pan=owner_pan,
                        acq_date=acq_date,
                        event_type=ev.event_type,
                        original_units=qty,
                        remaining_units=qty,
                        unit_cost=unit_cost,
                        remaining_cost=ev.amount,
                        remaining_fees=ev.fees,
                        post_2018_split_factor=split_factor,
                        # See docs/tax-rules.md#sgb-redemption-exemption
                        is_sgb_primary=(ev.event_type == "SGB_ISSUE"),
                        cost_known=facts.cost_known,
                        acquired_known=facts.acquired_known,
                        quality_note=facts.note,
                        recorded_on=ev.trade_date,
                    )
                    if lots and new_lot.acq_date < lots[-1].acq_date:
                        if pooled or has_depository:
                            # Events already arrive in deterministic FIFO order; a stable sort by
                            # acquisition date keeps that order for equal dates. Never fall back to
                            # `lot_id` (CSV insertion order) when depository rows are present.
                            ordered_lots = sorted([*lots, new_lot], key=lambda lot: lot.acq_date)
                        else:
                            ordered_lots = sorted(
                                [*lots, new_lot], key=lambda lot: (lot.acq_date, lot.lot_id)
                            )
                        lots_by_acc[aid] = deque(ordered_lots)
                    else:
                        lots.append(new_lot)
                elif ev.event_type in DISPOSAL_EVENTS:
                    qty_to_close = abs(ev.quantity)
                    if qty_to_close <= ZERO:
                        continue
                    total_sell_qty = qty_to_close
                    total_sale_amt = ev.amount
                    # A depository market-sale debit has no price: it is a sale, not a transfer.
                    sale_price_known = not is_market_sale(ev.event_type, ev.detail)
                    total_sell_fees = ev.fees
                    total_stt = Decimal(str(ev.detail.get("stt", "0")))

                    # FIFO per account first, then this PAN's other live accounts (broker before
                    # demat) when the disposal exceeds its own account's units.
                    sale_amt_rem = total_sale_amt
                    sell_fees_rem = total_sell_fees
                    stt_rem = total_stt
                    source_aids = [aid]
                    if pooled and (
                        ev.event_type in ("SELL", "REDEMPTION") or is_depository_row(ev)
                    ):
                        source_aids.extend(
                            other for other in account_ids if other != aid
                        )
                    for source_aid in source_aids:
                        if qty_to_close <= ZERO:
                            break
                        source_lots = lots_by_acc[source_aid]
                        while qty_to_close > ZERO and source_lots:
                            lot = source_lots[0]
                            take = min(qty_to_close, lot.remaining_units)
                            if take <= ZERO:
                                source_lots.popleft()
                                continue

                            if take == lot.remaining_units:
                                cost_amt = lot.remaining_cost
                                acq_fee = lot.remaining_fees
                                lot.remaining_units = ZERO
                                lot.remaining_cost = ZERO
                                lot.remaining_fees = ZERO
                                source_lots.popleft()
                            else:
                                frac = take / lot.remaining_units
                                cost_amt = lot.remaining_cost * frac
                                acq_fee = lot.remaining_fees * frac
                                lot.remaining_units -= take
                                lot.remaining_cost -= cost_amt
                                lot.remaining_fees -= acq_fee

                            if take == qty_to_close:
                                slice_sale = sale_amt_rem
                                slice_sell_fee = sell_fees_rem
                                slice_stt = stt_rem
                            else:
                                sell_frac = take / total_sell_qty
                                slice_sale = total_sale_amt * sell_frac
                                slice_sell_fee = total_sell_fees * sell_frac
                                slice_stt = total_stt * sell_frac
                                sale_amt_rem -= slice_sale
                                sell_fees_rem -= slice_sell_fee
                                stt_rem -= slice_stt

                            closed_matches.append(
                                ClosedLotMatch(
                                    sell_event_id=ev.id,
                                    sell_event_type=ev.event_type,
                                    lot_id=lot.lot_id,
                                    lot_event_type=lot.event_type,
                                    account_id=aid,
                                    instrument_id=instrument_id,
                                    owner_pan=owner_pan,
                                    acq_date=lot.acq_date,
                                    sell_date=ev.trade_date,
                                    units=take,
                                    cost_amount=cost_amt,
                                    allocated_acq_fees=acq_fee,
                                    sale_amount=slice_sale,
                                    allocated_sell_fees=slice_sell_fee,
                                    stt=slice_stt,
                                    post_2018_split_factor=lot.post_2018_split_factor,
                                    is_sgb_primary=lot.is_sgb_primary,
                                    cost_known=lot.cost_known,
                                    acquired_known=lot.acquired_known,
                                    quality_note=lot.quality_note,
                                    sale_price_known=sale_price_known,
                                )
                            )
                            qty_to_close -= take

                    if qty_to_close > ZERO:
                        # Non-taxable transfers and mergers still show as unmatched units for the
                        # holding, but only taxable sales make the tax year incomplete (issue #15).
                        taxable = (
                            ev.event_type not in ("TRANSFER_OUT", "SWITCH_OUT_MERGER")
                            or not sale_price_known
                        )
                        unmatched_disposals.append(
                            UnmatchedDisposal(
                                account_id=aid,
                                instrument_id=instrument_id,
                                date=ev.trade_date,
                                units=qty_to_close,
                                event_id=ev.id,
                                event_type=ev.event_type,
                                taxable=taxable,
                                sale_price_known=sale_price_known,
                            )
                        )

            if n_cps and day in cps_set:
                for aid in account_ids:
                    lot_cps[aid].append(_lots_checkpoint(lots_by_acc[aid]))

        while ca_idx < len(actions):
            ca = actions[ca_idx]
            for aid in account_ids:
                _apply_corporate_action(lots_by_acc[aid], ca, owner_pan, aid)
            ca_idx += 1

        for aid in account_ids:
            lots = lots_by_acc[aid]
            key = (aid, instrument_id)
            units_by_acc_inst[key] = sum((lot.remaining_units for lot in lots), ZERO)
            if n_cps:
                cp_out[key] = lot_cps[aid]
            open_lots.extend(lots)

    return (
        ReplayResult(
            open_lots=open_lots,
            closed_matches=closed_matches,
            cash_balances=cash_balances,
            units_by_acc_inst=units_by_acc_inst,
            unmatched_disposals=unmatched_disposals,
        ),
        cp_out,
    )


def latest_price(
    ledger: Ledger,
    instrument_id: int,
    on_date: date | None = None,
    *,
    max_step_back_days: int = 30,
) -> PricePoint | None:
    """Deterministic step-back price lookup. Returns None if no price within window."""
    target = on_date or ledger.as_of
    series = ledger.prices_by_inst.get(instrument_id)
    if not series:
        return None
    memo_key = ("price_dates", instrument_id)
    dates = ledger.memo.get(memo_key)
    if dates is None or len(dates) != len(series):
        dates = [p.as_of for p in series]
        ledger.memo[memo_key] = dates
    idx = bisect_right(dates, target) - 1
    if idx < 0:
        return None
    pt = series[idx]
    if target - pt.as_of > timedelta(days=max_step_back_days):
        return None
    return pt


def scheme_basis_on(ledger: Ledger, instrument_id: int, on_date: date) -> str:
    """Return dated classification basis ('equity_oriented', 'specified_mf', 'other').

    See docs/tax-rules.md#equity-oriented-fund and docs/tax-rules.md#section-50aa-specified-mutual-fund.
    """
    inst = ledger.instruments[instrument_id]
    rows = ledger.scheme_classes.get(instrument_id, [])
    for row in reversed(rows):
        if row.effective_from <= on_date and (row.effective_to is None or on_date <= row.effective_to):
            return row.basis

    # Sensible deterministic fallback from instrument metadata
    eff_kind = inst.effective_kind
    if eff_kind in ("equity", "etf"):
        text = f"{inst.category or ''} {inst.sub_category or ''} {inst.name} {inst.ticker or ''}".lower()
        if any(
            k in text
            for k in (
                "gold",
                "silver",
                "debt",
                "liquid",
                "overnight",
                "gilt",
                "gsec",
                "g-sec",
                "sdl",
                "bharat bond",
            )
        ):
            return "other"
        return "equity_oriented"
    if eff_kind == "mutual_fund":
        text = f"{inst.category or ''} {inst.sub_category or ''} {inst.name}".lower()
        if any(k in text for k in ("aggressive hybrid", "equity & debt", "equity and debt")):
            return "equity_oriented"
        if any(
            k in text
            for k in (
                "debt",
                "liquid",
                "overnight",
                "money market",
                "gilt",
                "g-sec",
                "gsec",
                "sdl",
                "corporate bond",
                "short duration",
                "ultra short",
                "low duration",
                "dynamic bond",
                "banking and psu",
            )
        ):
            return "specified_mf"
        if any(
            k in text
            for k in (
                "equity",
                "elss",
                "tax saver",
                "flexi cap",
                "flexicap",
                "large cap",
                "largecap",
                "mid cap",
                "midcap",
                "small cap",
                "smallcap",
                "multi cap",
                "multicap",
                "bluechip",
                "focused",
                "contra",
                "value",
                "sectoral",
                "thematic",
                "nifty",
                "sensex",
                "index",
                "arbitrage",
            )
        ):
            return "equity_oriented"
    return "other"


def instruments_with_unknown_acquisition(ledger: Ledger, *, pan: str | None = None) -> frozenset[int]:
    """Instruments with any acquisition in scope whose cost or purchase date is unknown.

    Covers lots already sold too, so returns built from every cashflow (XIRR) can leave them out.
    """
    key = ("unknown_acq_insts", pan)
    cached = ledger.memo.get(key)
    if cached is not None:
        return cached
    found: set[int] = set()
    for ev in ledger.events:
        if ev.event_type not in ACQUISITION_EVENTS or ev.instrument_id in found:
            continue
        if ev.trade_date > ledger.as_of:
            continue
        acc = ledger.accounts.get(ev.account_id)
        if acc is None or acc.status == "superseded" or acc.superseded_by is not None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        if not event_facts(ledger, ev).complete:
            found.add(ev.instrument_id)
    result = frozenset(found)
    ledger.memo[key] = result
    return result


def has_unknown_acquisition(ledger: Ledger, instrument_id: int, *, pan: str | None = None) -> bool:
    return instrument_id in instruments_with_unknown_acquisition(ledger, pan=pan)


def compute_holdings(
    ledger: Ledger,
    replay: ReplayResult | None = None,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> list[HoldingSummary]:
    """Aggregate open lots and cash balances into per-instrument holdings."""
    from chavanni.core.analytics.returns import xirr_for_instrument

    rep = replay or replay_lots(ledger)
    lots_by_inst: dict[int, list[OpenLot]] = defaultdict(list)
    for lot in rep.open_lots:
        if pan and lot.owner_pan != pan:
            continue
        if lot.remaining_units <= ZERO:
            continue
        lots_by_inst[lot.instrument_id].append(lot)

    unmatched_by_inst: dict[int, list[UnmatchedSale]] = defaultdict(list)
    for ud in rep.unmatched_disposals:
        if not ud.taxable:
            continue
        acc = ledger.accounts.get(ud.account_id)
        if acc is None or (pan and acc.owner_pan != pan):
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        unmatched_by_inst[ud.instrument_id].append(
            UnmatchedSale(
                event_id=ud.event_id,
                account_id=acc.id,
                account_label=f"{acc.institution} · {acc.external_id}",
                sell_date=ud.date,
                units=ud.units,
                event_type=ud.event_type,
                cause=UNMATCHED_SALE_NOTE,
            )
        )
    for sales in unmatched_by_inst.values():
        sales.sort(key=lambda s: (s.sell_date, s.event_id))

    cash_by_inst: dict[int, list[CashBalanceState]] = defaultdict(list)
    for (_, inst_id), state in rep.cash_balances.items():
        if pan and state.owner_pan != pan:
            continue
        if state.balance <= ZERO:
            continue
        cash_by_inst[inst_id].append(state)

    inst_ids = sorted(
        set(lots_by_inst.keys()) | set(cash_by_inst.keys()) | set(unmatched_by_inst.keys())
    )
    results: list[HoldingSummary] = []

    for inst_id in inst_ids:
        inst = ledger.instruments[inst_id]
        if not inst.matches_bucket(bucket):
            continue

        if inst_id in cash_by_inst:
            states = cash_by_inst[inst_id]
            total_val = sum((s.balance for s in states), ZERO)
            cost = sum((s.total_contributions - s.total_withdrawals for s in states), ZERO)
            gain = total_val - cost
            gain_pct = (gain / cost * HUNDRED) if cost > ZERO else None
            xirr_res = xirr_for_instrument(ledger, inst_id, pan=pan, current_value=total_val)
            results.append(
                HoldingSummary(
                    instrument_id=inst_id,
                    isin=inst.isin,
                    amfi_code=inst.amfi_code,
                    ticker=inst.ticker,
                    name=inst.name,
                    kind=inst.effective_kind,
                    bucket=inst.bucket,
                    amc=inst.amc,
                    category=inst.category,
                    sub_category=inst.sub_category,
                    plan_type=inst.plan_type,
                    sector=inst.sector,
                    market_cap=inst.market_cap,
                    ter=inst.ter,
                    units=ONE,
                    avg_cost=cost,
                    cost_basis=cost,
                    latest_price=total_val,
                    price_date=ledger.as_of,
                    price_source="ledger",
                    prev_close=None,
                    market_value=total_val,
                    day_change=None,
                    day_change_pct=None,
                    unrealized_gain=gain,
                    unrealized_gain_pct=gain_pct,
                    xirr_pct=xirr_res.rate_pct,
                    xirr_annualised=xirr_res.annualised,
                    account_ids=tuple(sorted({s.account_id for s in states})),
                    owner_pans=tuple(sorted({s.owner_pan for s in states if s.owner_pan})),
                    scheme_basis="other",
                    quality_note=(
                        UNMATCHED_SALE_NOTE if unmatched_by_inst.get(inst_id) else None
                    ),
                    unmatched_sales=tuple(unmatched_by_inst.get(inst_id, ())),
                )
            )
            continue

        inst_lots = lots_by_inst[inst_id]
        units = sum((lot.remaining_units for lot in inst_lots), ZERO)
        unmatched = tuple(unmatched_by_inst.get(inst_id, ()))
        if units <= Decimal("0.0001"):
            if not unmatched:
                continue
            # Sold out, but taxable sales remain unmatched: keep the row visible on Holdings and
            # in MCP without inventing a cost, market value or gain for units that are not held.
            unmatched_accounts = {sale.account_id for sale in unmatched}
            results.append(
                HoldingSummary(
                    instrument_id=inst_id,
                    isin=inst.isin,
                    amfi_code=inst.amfi_code,
                    ticker=inst.ticker,
                    name=inst.name,
                    kind=inst.effective_kind,
                    bucket=inst.bucket,
                    amc=inst.amc,
                    category=inst.category,
                    sub_category=inst.sub_category,
                    plan_type=inst.plan_type,
                    sector=inst.sector,
                    market_cap=inst.market_cap,
                    ter=inst.ter,
                    units=ZERO,
                    avg_cost=None,
                    cost_basis=None,
                    latest_price=None,
                    price_date=None,
                    price_source=None,
                    prev_close=None,
                    market_value=None,
                    day_change=None,
                    day_change_pct=None,
                    unrealized_gain=None,
                    unrealized_gain_pct=None,
                    xirr_pct=None,
                    xirr_annualised=True,
                    account_ids=tuple(sorted(unmatched_accounts)),
                    owner_pans=tuple(
                        sorted(
                            {
                                ledger.accounts[a].owner_pan
                                for a in unmatched_accounts
                                if a in ledger.accounts and ledger.accounts[a].owner_pan
                            }
                        )
                    ),
                    scheme_basis=scheme_basis_on(ledger, inst_id, ledger.as_of),
                    cost_known=True,
                    acquired_known=True,
                    cost_unknown_units=ZERO,
                    quality_note=UNMATCHED_SALE_NOTE,
                    unmatched_sales=unmatched,
                )
            )
            continue
        # A holding's cost is only known when every open lot's cost is; never total a guess.
        unknown_cost_lots = [lot for lot in inst_lots if not lot.cost_known]
        cost_known = not unknown_cost_lots
        acquired_known = all(lot.acquired_known for lot in inst_lots)
        quality_note = next(
            (lot.quality_note for lot in inst_lots if lot.quality_note and not (lot.cost_known and lot.acquired_known)),
            None,
        )
        if unmatched and quality_note is None:
            quality_note = UNMATCHED_SALE_NOTE
        cost_basis: Decimal | None = (
            sum((lot.remaining_cost + lot.remaining_fees for lot in inst_lots), ZERO) if cost_known else None
        )
        avg_cost = cost_basis / units if cost_basis is not None and units > ZERO else None

        pt = latest_price(ledger, inst_id, ledger.as_of)
        price_val = pt.price if pt else None
        market_val = (units * price_val) if price_val is not None else None
        day_chg: Decimal | None = None
        day_chg_pct: Decimal | None = None
        if pt and pt.prev_close and pt.prev_close > ZERO:
            day_chg = (pt.price - pt.prev_close) * units
            day_chg_pct = (pt.price - pt.prev_close) / pt.prev_close * HUNDRED

        unrealized = (
            (market_val - cost_basis) if market_val is not None and cost_basis is not None else None
        )
        unrealized_pct = (
            (unrealized / cost_basis * HUNDRED)
            if unrealized is not None and cost_basis is not None and cost_basis > ZERO
            else None
        )
        # XIRR needs every amount and date the money went in, including lots already sold.
        xirr_res = (
            xirr_for_instrument(ledger, inst_id, pan=pan, current_value=market_val)
            if market_val is not None and not has_unknown_acquisition(ledger, inst_id, pan=pan)
            else None
        )

        results.append(
            HoldingSummary(
                instrument_id=inst_id,
                isin=inst.isin,
                amfi_code=inst.amfi_code,
                ticker=inst.ticker,
                name=inst.name,
                kind=inst.effective_kind,
                bucket=inst.bucket,
                amc=inst.amc,
                category=inst.category,
                sub_category=inst.sub_category,
                plan_type=inst.plan_type,
                sector=inst.sector,
                market_cap=inst.market_cap,
                ter=inst.ter,
                units=units,
                avg_cost=avg_cost,
                cost_basis=cost_basis,
                latest_price=price_val,
                price_date=pt.as_of if pt else None,
                price_source=pt.source if pt else None,
                prev_close=pt.prev_close if pt else None,
                market_value=market_val,
                day_change=day_chg,
                day_change_pct=day_chg_pct,
                unrealized_gain=unrealized,
                unrealized_gain_pct=unrealized_pct,
                xirr_pct=xirr_res.rate_pct if xirr_res else None,
                xirr_annualised=xirr_res.annualised if xirr_res else True,
                account_ids=tuple(sorted({lot.account_id for lot in inst_lots})),
                owner_pans=tuple(sorted({lot.owner_pan for lot in inst_lots if lot.owner_pan})),
                scheme_basis=scheme_basis_on(ledger, inst_id, ledger.as_of),
                cost_known=cost_known,
                acquired_known=acquired_known,
                cost_unknown_units=sum((lot.remaining_units for lot in unknown_cost_lots), ZERO),
                quality_note=quality_note,
                unmatched_sales=unmatched,
            )
        )

    results.sort(key=lambda h: (h.market_value if h.market_value is not None else ZERO), reverse=True)
    return results


def compute_reconcile(
    ledger: Ledger,
    *,
    pan: str | None = None,
    bucket: str | None = None,
) -> list[ReconcileRow]:
    """Compare the latest statement closing balances with the units the ledger computes.

    A mutual fund folio is compared on its own. Demat and broker statements are compared by PAN and
    instrument (issue #14): the statement balances of all of a PAN's demat accounts are added up and
    compared with all units the ledger holds in those accounts, as of the latest statement date. A
    depository statement lists the same shares as the broker's tradebook, so a per-account check lets
    a double count look like a match. If you hold the same security in two demat accounts, import both
    statements; with only one, the other account's units show up as a difference.
    """
    latest_by_key: dict[tuple[int, int], StatementSnapshot] = {}
    for snap in ledger.snapshots:
        key = (snap.account_id, snap.instrument_id)
        if key not in latest_by_key:
            latest_by_key[key] = snap

    def _live(acc: Account | None) -> bool:
        return acc is not None and acc.status != "superseded" and acc.superseded_by is None

    # Snapshots of one group: ("pan", pan, instrument) for demat/broker accounts with a known owner,
    # otherwise ("account", account, instrument).
    groups: dict[tuple[str, object, int], list[StatementSnapshot]] = defaultdict(list)
    for (acc_id, inst_id), snap in latest_by_key.items():
        acc = ledger.accounts.get(acc_id)
        inst = ledger.instruments.get(inst_id)
        if inst is None or not _live(acc):
            continue
        assert acc is not None
        if pan and acc.owner_pan != pan:
            continue
        if not inst.matches_bucket(bucket):
            continue
        if acc.owner_pan and acc.kind in DEPOSITORY_ACCOUNT_KINDS:
            groups[("pan", acc.owner_pan, inst_id)].append(snap)
        else:
            groups[("account", acc_id, inst_id)].append(snap)

    # Reconcile each group at its latest statement date using one forward replay pass.
    group_dates = {gk: max(sn.as_of for sn in sns) for gk, sns in groups.items()}
    snap_dates = sorted(set(group_dates.values()))
    date_idx = {d: i for i, d in enumerate(snap_dates)}
    cps = replay_checkpoints(ledger, snap_dates)

    def _computed(acc_id: int, inst_id: int, as_of: date) -> Decimal:
        key_cps = cps.get((acc_id, inst_id))
        return key_cps[date_idx[as_of]][0] if key_cps else ZERO

    rows: list[ReconcileRow] = []
    for gk, sns in groups.items():
        kind, owner, inst_id = gk
        inst = ledger.instruments[inst_id]
        as_of = group_dates[gk]
        sns = sorted(
            sns,
            key=lambda sn: (-sn.as_of.toordinal(), account_order_key(ledger.accounts[sn.account_id])),
        )
        top = sns[0]
        if kind == "pan":
            parts_accounts = sorted(
                {
                    a.id
                    for a in ledger.accounts.values()
                    if a.owner_pan == owner and a.kind in DEPOSITORY_ACCOUNT_KINDS and _live(a)
                    and ((a.id, inst_id) in cps or any(sn.account_id == a.id for sn in sns))
                },
                key=lambda aid: account_order_key(ledger.accounts[aid]),
            )
        else:
            parts_accounts = [int(owner)]  # type: ignore[call-overload]
        reported_by_acc = {sn.account_id: sn.reported_units for sn in sns}
        parts = tuple(
            ReconcileAccountPart(
                account_label=f"{ledger.accounts[a].institution} · {ledger.accounts[a].external_id}",
                computed_units=_computed(a, inst_id, as_of),
                reported_units=reported_by_acc.get(a),
            )
            for a in parts_accounts
        )
        computed = sum((pt.computed_units for pt in parts), ZERO)
        reported = sum((sn.reported_units for sn in sns), ZERO)
        values = [sn.reported_value for sn in sns]
        reported_value = sum((v for v in values if v is not None), ZERO) if all(v is not None for v in values) else None
        diff = computed - reported
        status = "match" if abs(diff) <= Decimal("0.005") else "mismatch"
        acc_top = ledger.accounts[top.account_id]
        rows.append(
            ReconcileRow(
                account_id=top.account_id,
                account_label=(
                    " + ".join(pt.account_label for pt in parts if pt.reported_units is not None)
                    if kind == "pan"
                    else f"{acc_top.institution} · {acc_top.external_id}"
                ),
                owner_pan=acc_top.owner_pan,
                instrument_id=inst_id,
                instrument_name=inst.name,
                isin=inst.isin,
                as_of=as_of,
                source_kind=top.source_kind,
                reported_units=reported,
                computed_units=computed,
                diff_units=diff,
                reported_value=reported_value,
                status=status,
                scope=kind,
                breakdown=parts,
            )
        )

    rows.sort(key=lambda r: (0 if r.status == "mismatch" else 1, -abs(r.diff_units), r.instrument_name))
    return rows
