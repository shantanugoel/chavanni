"""A user's own choice of tax class for a fund, and a preview of which sales it changes.

The choice is stored in `scheme_classification` with source `user`, in two periods that follow the two
definitions of a specified fund (before and from 1 Apr 2025). It beats whatever Chavanni works out
by itself, survives every sync, and can be removed to go back to the automatic class. Because it is a
commit, the cached ledger of the web app (which watches SQLite's `data_version`) is rebuilt on the
next request, so every figure follows it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.engine import indian_fy, replay_lots, scheme_class_on
from chavanni.core.ledger.isin_history import canonical_instrument_id, instrument_group_ids
from chavanni.core.ledger.models import Ledger, SchemeClassRow
from chavanni.core.tax.fund_class import BASES, SOURCE_USER
from chavanni.core.tax.gains import GainsReport, RealizedGainRow, realized_gains
from chavanni.core.tax.rules import SPECIFIED_FUND_NEW_DEFINITION_FROM

ALWAYS_FROM = date(1990, 1, 1)
OVERRIDABLE_KINDS = ("mutual_fund", "etf")


class ClassOverrideError(ValueError):
    """The request cannot be applied (unknown class, or the instrument is not a fund)."""


def check_overridable(ledger: Ledger, instrument_id: int) -> None:
    inst = ledger.instruments.get(instrument_id)
    if inst is None:
        raise KeyError(instrument_id)
    if inst.effective_kind not in OVERRIDABLE_KINDS:
        raise ClassOverrideError("Only a mutual fund or an ETF has a tax class you can set.")


def check_bases(*bases: str) -> None:
    for basis in bases:
        if basis not in BASES:
            raise ClassOverrideError(f"Unknown tax class '{basis}'.")


def _rows(instrument_id: int, before: str, after: str) -> list[SchemeClassRow]:
    return [
        SchemeClassRow(instrument_id, ALWAYS_FROM, None, before, SOURCE_USER),
        SchemeClassRow(instrument_id, SPECIFIED_FUND_NEW_DEFINITION_FROM, None, after, SOURCE_USER),
    ]


def user_override(ledger: Ledger, instrument_id: int) -> tuple[str, str] | None:
    """The stored choice as (class before 1 Apr 2025, class from then on), or None."""
    rows = [r for r in ledger.scheme_classes.get(instrument_id, ()) if r.source == SOURCE_USER]
    if not rows:
        return None
    before = scheme_class_on(ledger, instrument_id, ALWAYS_FROM).basis
    after = scheme_class_on(ledger, instrument_id, SPECIFIED_FUND_NEW_DEFINITION_FROM).basis
    return before, after


def set_user_override(conn: sqlite3.Connection, instrument_id: int, before: str, after: str) -> None:
    check_bases(before, after)
    target = canonical_instrument_id(conn, int(instrument_id))
    group = instrument_group_ids(conn, int(instrument_id))
    with write_tx(conn):
        # Only the user's choice is stored now, on the surviving instrument, deleting every old
        # row of the linked group so a stale primary-key row can never block or override it.
        conn.execute(
            "DELETE FROM scheme_classification WHERE instrument_id IN ("
            + ",".join("?" for _ in group)
            + ")",
            group,
        )
        for row in _rows(target, before, after):
            conn.execute(
                "INSERT INTO scheme_classification (instrument_id, effective_from, basis, source) "
                "VALUES (?, ?, ?, ?)",
                (target, row.effective_from.isoformat(), row.basis, row.source),
            )


def clear_user_override(conn: sqlite3.Connection, instrument_id: int) -> bool:
    group = instrument_group_ids(conn, int(instrument_id))
    with write_tx(conn):
        cur = conn.execute(
            "DELETE FROM scheme_classification WHERE instrument_id IN ("
            + ",".join("?" for _ in group)
            + ")",
            group,
        )
    return cur.rowcount > 0


def with_override(
    ledger: Ledger, instrument_id: int, choice: tuple[str, str] | None
) -> Ledger:
    """A copy of `ledger` as it would be with `choice` stored (None: with the user's choice removed)."""
    classes = {k: list(v) for k, v in ledger.scheme_classes.items()}
    classes.pop(instrument_id, None)
    if choice is not None:
        classes[instrument_id] = _rows(instrument_id, *choice)
    return replace(ledger, scheme_classes=classes, memo={})


@dataclass(frozen=True, slots=True)
class ChangedSale:
    pan: str
    fy: str
    sell_event_id: int
    lot_id: int
    sell_date: date
    acq_date: date
    units: Decimal
    gain: Decimal
    after_gain: Decimal
    before_class: str
    after_class: str
    before_term: str
    after_term: str
    before_section: str
    after_section: str
    before_rate_pct: Decimal | None  # None: slab rate
    after_rate_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class ChangedYear:
    """One PAN's tax estimate for one FY, with and without the new choice."""

    pan: str
    fy: str
    changed_sales: int
    estimated_tax_before: Decimal
    estimated_tax_after: Decimal
    slab_gain_before: Decimal
    slab_gain_after: Decimal


@dataclass(frozen=True, slots=True)
class OverridePreview:
    instrument_id: int
    sales: list[ChangedSale]
    years: list[ChangedYear]
    unchanged_sales: int
    # Changed sales of other PANs when preview is scoped to one PAN: a count only, no figures or names.
    other_changed_sales: int = 0


def _estimated(rep: GainsReport) -> Decimal:
    return rep.estimated_stcg_111a_tax + rep.estimated_ltcg_112a_tax + rep.estimated_ltcg_112_tax


def _key(r: RealizedGainRow) -> tuple[int, int]:
    return (r.sell_event_id, r.lot_id)


def preview_override(
    ledger: Ledger,
    instrument_id: int,
    choice: tuple[str, str] | None,
    *,
    pan: str | None = None,
) -> OverridePreview:
    """Which sales of the instrument change tax outcome, and the tax estimate per year.

    Compares the figures the Tax page shows now with those after `choice` (None: after going back to
    the automatic class). The estimate leaves out slab-rate gains because the slab is unknown, so the
    slab-rate gain is shown separately for each year. When `pan` is given, only that PAN's sales and
    figures are returned; changed sales of other PANs are reported as a count only.
    """
    check_overridable(ledger, instrument_id)
    check_bases(*(choice or ()))
    after_ledger = with_override(ledger, instrument_id, choice)
    replay = replay_lots(ledger)
    pairs = sorted(
        {
            (m.owner_pan, indian_fy(m.sell_date))
            for m in replay.closed_matches
            if m.instrument_id == instrument_id and m.owner_pan
        }
    )
    sales: list[ChangedSale] = []
    years: list[ChangedYear] = []
    unchanged = 0
    other_changed = 0
    for sale_pan, fy in pairs:
        in_scope = pan is None or sale_pan == pan
        now = realized_gains(ledger, fy, sale_pan, replay=replay)
        then = realized_gains(after_ledger, fy, sale_pan, replay=replay)
        after_rows = {_key(r): r for r in then.rows}
        changed_here = 0
        for r in now.rows:
            if r.instrument_id != instrument_id:
                continue
            a = after_rows.get(_key(r))
            if a is None:
                continue
            # A sale changes only when its tax outcome changes: a class label with the same term,
            # section, rate and gain (pre-1-Apr-2023 lots switching other <-> specified_mf) is not a
            # change in tax.
            if (r.term, r.section, r.tax_rate_pct, r.gain) == (
                a.term,
                a.section,
                a.tax_rate_pct,
                a.gain,
            ):
                if in_scope:
                    unchanged += 1
                continue
            if not in_scope:
                other_changed += 1
                continue
            changed_here += 1
            sales.append(
                ChangedSale(
                    pan=sale_pan,
                    fy=fy,
                    sell_event_id=r.sell_event_id,
                    lot_id=r.lot_id,
                    sell_date=r.sell_date,
                    acq_date=r.acq_date,
                    units=r.units,
                    gain=r.gain,
                    after_gain=a.gain,
                    before_class=r.scheme_basis,
                    after_class=a.scheme_basis,
                    before_term=r.term,
                    after_term=a.term,
                    before_section=r.section,
                    after_section=a.section,
                    before_rate_pct=r.tax_rate_pct,
                    after_rate_pct=a.tax_rate_pct,
                )
            )
        if in_scope and changed_here:
            years.append(
                ChangedYear(
                    pan=sale_pan,
                    fy=fy,
                    changed_sales=changed_here,
                    estimated_tax_before=_estimated(now),
                    estimated_tax_after=_estimated(then),
                    slab_gain_before=now.stcg_slab_gain,
                    slab_gain_after=then.stcg_slab_gain,
                )
            )
    sales.sort(key=lambda s: (s.sell_date, s.sell_event_id, s.lot_id))
    return OverridePreview(
        instrument_id=instrument_id,
        sales=sales,
        years=years,
        unchanged_sales=unchanged,
        other_changed_sales=other_changed,
    )


__all__ = [
    "ClassOverrideError",
    "OverridePreview",
    "ChangedSale",
    "ChangedYear",
    "check_overridable",
    "clear_user_override",
    "preview_override",
    "set_user_override",
    "user_override",
    "with_override",
]
