-- Schema v8: ISIN links, corporate action target companies and price-file candidates (issue #26).
--
-- A link is one row: the old instrument, its successor instrument, the date, where it came from,
-- the corporate action that made it and when it was undone. It moves nothing. The ledger rows,
-- snapshots, prices, classifications, notes and actions stay with the instrument they were stored
-- under; `load_ledger()` resolves linked instruments when reading.
--
-- `corporate_actions.new_instrument_id` names the resulting company of a merger or demerger.
--
-- `price_feed_candidates` keeps only the hints a price feed needs for a Data Health suggestion:
-- an ISIN not in use yet whose ticker or name fits a held share that stopped getting prices.
-- It never stores a price for a share nobody holds.

CREATE TABLE instrument_links (
    id INTEGER PRIMARY KEY,
    old_instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    new_instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    action_id INTEGER REFERENCES corporate_actions(id),
    old_isin TEXT NOT NULL,
    new_isin TEXT NOT NULL,
    changed_on TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    undone_at TEXT,
    moved_rows TEXT NOT NULL DEFAULT '{}',
    CHECK (old_instrument_id <> new_instrument_id)
) STRICT;

CREATE INDEX idx_instrument_links_old ON instrument_links(old_instrument_id);
CREATE INDEX idx_instrument_links_new ON instrument_links(new_instrument_id);
CREATE INDEX idx_instrument_links_action ON instrument_links(action_id);
CREATE UNIQUE INDEX uq_instrument_links_active_old
    ON instrument_links(old_instrument_id)
    WHERE undone_at IS NULL;

ALTER TABLE corporate_actions ADD COLUMN new_instrument_id INTEGER REFERENCES instruments(id);

-- Two demergers of one share on a day may name two different new companies.
DROP INDEX uq_corporate_actions_live;
CREATE UNIQUE INDEX uq_corporate_actions_live
    ON corporate_actions(instrument_id, action_kind, ex_date, COALESCE(new_instrument_id, 0))
    WHERE retired_at IS NULL;

CREATE TABLE price_feed_candidates (
    isin TEXT NOT NULL,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (isin, trade_date, source)
) STRICT;

CREATE INDEX idx_price_feed_candidates_ticker ON price_feed_candidates(ticker);
