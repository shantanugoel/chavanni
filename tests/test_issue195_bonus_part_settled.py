"""A bonus between a part-settled statement and the next one (issue #195)."""

from __future__ import annotations

from decimal import Decimal as D
from itertools import permutations
from pathlib import Path

import pytest

from chavanni.core.ingest.pipeline import reverse_import
from chavanni.core.ledger.account_links import set_account_link
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.ledger.engine import compute_reconcile
from test_issue183_demat_statement_units import _statement_spec
from test_issue191_same_day_units import (
    PAN_A,
    World,
    _add_demat,
    _import,
    _ledger,
    _lot_units,
    _total_units,
    chavanni_file,
)

ISIN = "INE040A01034"
NAME = "HDFC BANK LTD"
DEMAT = "1208160011111111"
DEMAT_2 = "1208160022222222"


def _action(w: World, kind: str, ex_date: str, num: int, den: int, allotment: str | None = None) -> None:
    iid = int(w.conn.execute("SELECT id FROM instruments WHERE isin = ?", (ISIN,)).fetchone()[0])
    create_action(
        w.conn,
        parse_draft(
            instrument_id=iid, action_kind=kind, ex_date=ex_date, ratio_num=str(num), ratio_den=str(den),
            allotment_date=allotment,
        ),
    )


def _run(tmp_path: Path, *, buy: int, statements, actions, order=None, two_demats=False, undo=False):
    """Import one broker purchase of 10 Jan 2025 and the demat's statements; return the ledger."""
    w = World(tmp_path)
    _add_demat(w, DEMAT)
    if two_demats:
        _add_demat(w, DEMAT_2)
    files = [
        (
            chavanni_file(
                [("Broker", PAN_A, "equity", ISIN, "", NAME, "BUY", "2025-01-10", buy, 100, 100 * buy, 0)]
            ),
            "broker.csv",
            None,
        )
    ]
    for day, units in statements:
        spec, model = _statement_spec(f"s{day}", day, "11111111", ISIN, NAME, units)
        files.append((spec["raw"], spec["name"], model))
    ids = []
    for i in order or range(len(files)):
        _prev, res = _import(w, *files[i])
        ids.append((i, res.import_file_id))
    acc = {r[0]: int(r[1]) for r in w.conn.execute("SELECT external_id, id FROM accounts")}
    set_account_link(w.conn, acc["Broker"], acc[DEMAT])
    for action in actions:
        _action(w, *action)
    if undo:
        for i, import_id in ids:
            reverse_import(w.conn, import_id)
            _import(w, *files[i])
    ledger, rep = _ledger(w)
    return w, ledger, rep


BONUS = ("BONUS", "2025-01-15", 1, 1)


@pytest.mark.parametrize("order", list(permutations(range(3))))
@pytest.mark.parametrize("two_demats", [False, True])
def test_issue195_bonus_after_part_settlement(tmp_path: Path, order, two_demats):
    # 10 bought + 10 bonus = 20; the 6 of the first statement are part of the 10.
    w, ledger, rep = _run(
        tmp_path, buy=10, statements=[("11-01-2025", 6), ("31-01-2025", 20)],
        actions=[BONUS], order=order, two_demats=two_demats, undo=True,
    )
    assert _total_units(ledger, rep) == D("20")
    assert _lot_units(ledger, rep, "Broker") == D("20")
    assert sum((lot.remaining_cost for lot in rep.open_lots), D("0")) == D("1000")
    assert all(r.status == "match" for r in compute_reconcile(ledger)), compute_reconcile(ledger)
    w.conn.close()


@pytest.mark.parametrize(
    ("buy", "statements", "actions", "total", "at_broker"),
    [
        # Two bonuses: 10 -> 20 -> 30 (1:2 on 20).
        (10, [("11-01-2025", 6), ("31-01-2025", 30)], [BONUS, ("BONUS", "2025-01-20", 1, 2)], "30", "30"),
        # A 2:1 split before or after the bonus: 10 -> 40.
        (10, [("11-01-2025", 6), ("31-01-2025", 40)], [BONUS, ("SPLIT", "2025-01-20", 2, 1)], "40", "40"),
        (10, [("11-01-2025", 6), ("31-01-2025", 40)], [("SPLIT", "2025-01-13", 2, 1), BONUS], "40", "40"),
        # 5 real units from before: 5 + 6 of 10 on 11 Jan; (5 + 10) x 2 = 30.
        (10, [("01-01-2025", 5), ("11-01-2025", 11), ("31-01-2025", 30)], [BONUS], "30", "20"),
        # 2 of the 6 are real: the demat has (10 + 2) x 2 = 24.
        (10, [("11-01-2025", 6), ("31-01-2025", 24)], [BONUS], "24", "20"),
        # All 6 are real: (10 + 6) x 2 = 32, nothing goes.
        (10, [("11-01-2025", 6), ("31-01-2025", 32)], [BONUS], "32", "20"),
        # 1:3 bonus on 9: 12, with 6 shown first (6 + 2 go).
        (9, [("11-01-2025", 6), ("31-01-2025", 12)], [("BONUS", "2025-01-15", 1, 3)], "12", "12"),
        # 1:2 with whole shares: 3 real + 5 of 10 shown; 13 at the ex-date earn 6 (6.5 down) = 19.
        (10, [("01-01-2025", 3), ("11-01-2025", 8), ("31-01-2025", 19)],
         [("BONUS", "2025-01-15", 1, 2)], "19", "15"),
        # The same with 4 real: 14 earn 7 = 21.
        (10, [("01-01-2025", 4), ("11-01-2025", 9), ("31-01-2025", 21)],
         [("BONUS", "2025-01-15", 1, 2)], "21", "15"),
        # 1:2 on 7 earns 3, then a 2:1 split: 20. The demat's own 5 + 2 became 14, which go.
        (7, [("11-01-2025", 5), ("31-01-2025", 20)],
         [("BONUS", "2025-01-15", 1, 2), ("SPLIT", "2025-01-21", 2, 1)], "20", "20"),
        # 8 real + 3 bought earn 3 (1:3), then a 2:1 split: 28.
        (3, [("01-01-2025", 8), ("11-01-2025", 9), ("31-01-2025", 28)],
         [("BONUS", "2025-01-15", 1, 3), ("SPLIT", "2025-01-21", 2, 1)], "28", "8"),
        # Entitled on 15 Jan, credited on 5 Feb, after the second statement.
        (10, [("11-01-2025", 6), ("31-01-2025", 10)], [(*BONUS, "2025-02-05")], "20", "20"),
        (10, [("11-01-2025", 6), ("31-01-2025", 12)], [(*BONUS, "2025-02-05")], "24", "20"),
        (10, [("11-01-2025", 6), ("31-01-2025", 10), ("28-02-2025", 20)],
         [(*BONUS, "2025-02-05")], "20", "20"),
    ],
)
def test_issue195_hand_worked_cases(tmp_path: Path, buy, statements, actions, total, at_broker):
    w, ledger, rep = _run(tmp_path, buy=buy, statements=statements, actions=actions)
    assert _total_units(ledger, rep) == D(total)
    assert _lot_units(ledger, rep, "Broker") == D(at_broker)
    assert sum((lot.remaining_cost for lot in rep.open_lots if lot.cost_known), D("0")) == D(100 * buy)
    assert all(lot.remaining_units == lot.remaining_units.to_integral_value() for lot in rep.open_lots)
    last_day = max(action[1] for action in actions)
    if not any(action[0] == "SPLIT" and action[1] == last_day for action in actions):
        # What the corporate action page shows as credited is what the lots hold.
        shown = sum((effect.credited_units for effect in rep.corporate_action_effects), D("0"))
        held = sum((lot.remaining_units for lot in rep.open_lots if lot.event_type == "BONUS"), D("0"))
        assert shown == held
    assert all(r.status == "match" for r in compute_reconcile(ledger)), compute_reconcile(ledger)
    w.conn.close()
