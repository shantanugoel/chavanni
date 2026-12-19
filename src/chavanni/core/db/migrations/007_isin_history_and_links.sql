-- Schema v7: former ISINs, linked instruments and corporate action target companies (issue #26).
--
-- `instrument_former_isins` maps each old ISIN to the instrument it now belongs to, with the
-- date the ISIN changed and where that fact came from. Every lookup by ISIN resolves through it.
--
-- `instrument_links` records one ISIN-change or link operation (the action that did it, the old
-- and new instrument and ISIN, and the rows moved besides ledger events) so deleting the action
-- can undo the link as one step.
--
-- `instruments.merged_into_instrument_id` marks an instrument whose ISIN was linked to another
-- instrument that already existed: its active ledger rows, snapshots, prices and actions move to
-- the successor and the old instrument row stays only as history for reversed rows.
--
-- `corporate_actions.new_instrument_id` names the resulting company of a merger or demerger.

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
    moved_rows TEXT NOT NULL DEFAULT '{}'
) STRICT;

CREATE INDEX idx_instrument_links_old ON instrument_links(old_instrument_id);
CREATE INDEX idx_instrument_links_new ON instrument_links(new_instrument_id);
CREATE INDEX idx_instrument_links_action ON instrument_links(action_id);

CREATE TABLE instrument_former_isins (
    id INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    isin TEXT NOT NULL,
    changed_on TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    link_id INTEGER REFERENCES instrument_links(id),
    UNIQUE (isin)
) STRICT;

CREATE INDEX idx_instrument_former_isins_inst ON instrument_former_isins(instrument_id);

ALTER TABLE instruments ADD COLUMN merged_into_instrument_id INTEGER REFERENCES instruments(id);
ALTER TABLE corporate_actions ADD COLUMN new_instrument_id INTEGER REFERENCES instruments(id);
