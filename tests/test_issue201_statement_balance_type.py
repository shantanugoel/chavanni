"""A statement's opening balance can't become another kind of entry (issue #201)."""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

from chavanni.core.ledger.mutations import ALLOWED_EDIT_EVENT_TYPES, edit_event
from test_issue191_same_day_units import _ledger, _total_units
from test_issue195_bonus_part_settled import _run


def _opening(ledger):
    return next(e for e in ledger.listed_events if e.event_type == "OPENING_LOT")


@pytest.mark.parametrize("buy", [40, 100])
def test_statement_balance_keeps_its_type(tmp_path: Path, buy: int):
    # 40 bought at the broker, 100 on the demat statement: the balance adds 60 (or nothing).
    w, ledger, rep = _run(tmp_path, buy=buy, statements=[("31-01-2025", 100)], actions=[])
    assert _total_units(ledger, rep) == D("100")
    ev = _opening(ledger)
    rows = w.conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]
    for new_type in sorted(ALLOWED_EDIT_EVENT_TYPES - {"OPENING_LOT"}):
        for fields in ({"amount": "6000"}, {"quantity": "60", "price": "100"}):
            with pytest.raises(ValueError, match="type can't be changed|only for EPF"):
                edit_event(
                    w.conn, ev.id, event_type=new_type, confirm_shortfall=True,
                    display_units=abs(ev.quantity), **fields,
                )
    assert w.conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == rows
    ledger, rep = _ledger(w)
    assert _total_units(ledger, rep) == D("100")


def test_statement_balance_still_takes_a_cost(tmp_path: Path):
    w, ledger, _rep = _run(tmp_path, buy=40, statements=[("31-01-2025", 100)], actions=[])
    ev = _opening(ledger)
    edit_event(
        w.conn, ev.id, event_type="OPENING_LOT", amount="6000", cost_known=True,
        acquired_on="2024-05-06", display_units=abs(ev.quantity),
    )
    ledger, rep = _ledger(w)
    assert _total_units(ledger, rep) == D("100")
    assert sum(lot.remaining_cost for lot in rep.open_lots) == D("10000")
