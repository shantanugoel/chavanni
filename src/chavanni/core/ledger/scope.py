"""One definition of the instruments whose daily prices are stored and loaded (issue #29).

Every price feed calls `instruments_that_matter()` before writing a price, and `load_ledger()`
loads only these instrument rows and prices. The full `instruments` catalogue stays for search.

What needs prices or instrument rows:

- **Holding, lots, holdings detail, history charts, TWR and XIRR:** every instrument with any
  ledger event, including a sold-out holding and one bought again (its past returns still need its
  historical prices), and every instrument linked to it by an ISIN link (issue #26). Reversal rows
  live in `ledger_events` too.
- **Tax (realized gains, harvesting, grandfathering 31-Jan-2018 values):** the same event
  instruments; `nav_2018_01_31` rows are only read for instruments in the ledger.
- **Reconcile:** instruments referenced by statement snapshots (they may have no live event yet;
  their latest price values a units mismatch, issue #17).
- **Benchmark / TWR comparison:** every benchmark instrument (`kind='benchmark'`).
- **Foreign-currency deposits:** the exchange rate (`kind='fx_rate'`) of each deposit's currency.
- **Look-through:** metadata (sector/market cap) of an instrument whose ISIN appears in the
  portfolio disclosure of a held mutual fund. Its prices are not needed, only its instrument row.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from chavanni.core.fx import FX_RATE_KIND
from chavanni.core.ledger.isin_history import link_resolution


@dataclass(frozen=True, slots=True)
class MatteringInstruments:
    """Instrument ids that matter, split by whether a calculation reads their daily prices."""

    # Store/load prices for these: event instruments (held, sold out, bought again), benchmarks, used FX rates.
    priced: frozenset[int]
    # Load the instrument row too (look-through metadata, reconcile snapshots) but not prices.
    metadata_only: frozenset[int]

    @property
    def loaded(self) -> frozenset[int]:
        return self.priced | self.metadata_only


def instruments_that_matter(conn: sqlite3.Connection) -> MatteringInstruments:
    """Return the one set of instruments that prices and instrument rows are kept for."""
    resolution = link_resolution(conn)

    def with_group(ids: set[int]) -> set[int]:
        out: set[int] = set()
        for iid in ids:
            if iid is not None:
                out.update(resolution.group_of(int(iid)))
        return out

    priced: set[int] = {
        int(r[0])
        for r in conn.execute(
            """
            SELECT DISTINCT le.instrument_id
            FROM ledger_events le
            JOIN instruments i ON i.id = le.instrument_id
            """
        )
        if r[0] is not None
    }
    priced.update(
        int(r[0])
        for r in conn.execute(
            """
            SELECT id FROM instruments
            WHERE kind = 'benchmark' OR (kind = ? AND ticker IN (
                SELECT currency || 'INR' FROM instruments WHERE kind = 'fixed_deposit'
            ))
            """,
            (FX_RATE_KIND,),
        )
    )
    # A merger or demerger names its resulting company; it must be loaded even before any row
    # of that company exists. A source instrument of such an action is loaded with its result.
    action_sources: set[int] = set()
    action_targets: set[int] = set()
    for r in conn.execute(
        """
        SELECT instrument_id, new_instrument_id FROM corporate_actions
        WHERE retired_at IS NULL
        """
    ):
        action_sources.add(int(r["instrument_id"]))
        if r["new_instrument_id"] is not None:
            action_targets.add(int(r["new_instrument_id"]))
    priced.update(with_group(action_sources))
    priced.update(with_group(action_targets))
    # Linked groups of anything that matters are read as the same instrument.
    priced.update(with_group(priced))

    # Reconcile instruments need their latest price to value a units mismatch (issue #17).
    priced.update(
        with_group(
            {
                int(r[0])
                for r in conn.execute("SELECT DISTINCT instrument_id FROM statement_snapshots")
                if r[0] is not None
            }
        )
    )
    metadata_only: set[int] = set()
    # Look-through falls back to the instrument's sector/market_cap by ISIN for fund holdings.
    metadata_only.update(
        with_group(
            {
                int(r[0])
                for r in conn.execute(
                    """
                    SELECT DISTINCT i.id
                    FROM mf_portfolio_holdings h
                    JOIN instruments i
                      ON i.isin IS NOT NULL AND i.isin = h.holding_isin
                    WHERE h.scheme_id IN (
                        SELECT le.instrument_id FROM ledger_events le
                    )
                    """
                )
            }
        )
    )
    metadata_only.difference_update(priced)
    return MatteringInstruments(
        priced=frozenset(priced),
        metadata_only=frozenset(metadata_only),
    )
