"""Issue #154: which purchases a sale uses with two demats or two brokers.

All PANs, names and statements are made up. Expected figures are worked out by hand.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from chavanni.core.ledger.account_links import AccountLinks, account_links
from chavanni.core.ledger.engine import replay_lots
from chavanni.core.tax.gains import realized_gains
from test_unknown_date_order import PAN, Book

D = Decimal
FY = "2025-26"


def _book_with_links(b: Book, links: dict[int, int] | None = None):
    ledger = b.ledger()
    if links:
        ledger.account_links = dict(links)
    return ledger


def test_link_resolution_user_files_single_and_unknown():
    b = Book()
    broker = b.account("Z001", kind="broker", institution="Zerodha")
    a = b.account("D001", kind="demat", institution="CDSL")
    b2 = b.account("D002", kind="demat", institution="CDSL")
    ledger = _book_with_links(b)
    links = account_links(ledger)
    assert links.demat_of(broker) is None
    assert links.possible_demats(broker) == (a, b2)
    assert not links.same_demat(broker, a)
    # The person's stored choice wins.
    ledger.account_links = {broker: a}
    chosen = account_links(ledger, use_cache=False)
    assert chosen.demat_of(broker) == a
    assert chosen.source(broker) == "user"
    assert chosen.same_demat(broker, a) and not chosen.same_demat(broker, b2)
    # Removing it makes the link unknown again.
    ledger.account_links = {}
    assert account_links(ledger, use_cache=False).demat_of(broker) is None
    # One demat in all records resolves to it (as before #154).
    b3 = Book()
    only_broker = b3.account("Z001", kind="broker", institution="Zerodha")
    only_demat = b3.account("D001", kind="demat", institution="CDSL")
    only = account_links(_book_with_links(b3))
    assert only.demat_of(only_broker) == only_demat
    assert only.source(only_broker) == "only"


def test_cdsl_rows_prove_the_demat_in_both_import_orders_and_contradiction_proves_nothing():
    dep = {"cdsl_depository_txn": True, "narration": "Market Purchase"}

    def build(order: tuple[str, ...], *, contradiction: bool = False) -> AccountLinks:
        b = Book()
        broker = b.account("Z001", kind="broker", institution="Zerodha")
        a = b.account("D001", kind="demat", institution="CDSL")
        other = b.account("D002", kind="demat", institution="CDSL")
        inst = b.instrument()
        rows = {
            "broker_buy": lambda: b.event(
                "BUY", "2025-05-05", "10", "100", acc=broker, inst=inst, price="10"
            ),
            "credit_a": lambda: b.event(
                "TRANSFER_IN", "2025-05-07", "10", "0", acc=a, inst=inst, detail=dict(dep)
            ),
            "broker_sell": lambda: b.event(
                "SELL", "2025-05-20", "10", "150", acc=broker, inst=inst, price="15"
            ),
            "debit_b": lambda: b.event(
                "TRANSFER_OUT",
                "2025-05-22",
                "10",
                "0",
                acc=(other if contradiction else a),
                inst=inst,
                detail={**dep, "narration": "Market Sale"},
            ),
        }
        for name in order:
            rows[name]()
        return account_links(_book_with_links(b))

    names = ("broker_buy", "credit_a", "broker_sell", "debit_b")
    for order in (names, tuple(reversed(names))):
        links = build(order)
        broker = next(i for i, a in links.ledger.accounts.items() if a.kind == "broker")
        a = next(i for i, acc in links.ledger.accounts.items() if acc.external_id == "D001")
        assert links.demat_of(broker) == a
        assert links.source(broker) == "files"
    # The same broker's trades appearing in two demats is a contradiction: nothing is proven.
    links = build(names, contradiction=True)
    broker = next(i for i, acc in links.ledger.accounts.items() if acc.kind == "broker")
    assert links.demat_of(broker) is None
    assert links.source(broker) is None
