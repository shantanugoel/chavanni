-- Schema v2: rows that a committed import contains but skipped because another import's ledger
-- event already held them, so undoing one import can keep what the other still contains (#55).
-- Imports committed before this migration have no rows here and no `commit_seq` in
-- `import_files.summary`; undoing them behaves as it did before.
CREATE TABLE IF NOT EXISTS import_duplicate_rows (
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    dedup_key TEXT NOT NULL,
    occurrence_index INTEGER NOT NULL,
    matched_event_id INTEGER REFERENCES ledger_events(id),
    after_event_id INTEGER REFERENCES ledger_events(id),
    row_index INTEGER NOT NULL,
    event_data TEXT NOT NULL,
    PRIMARY KEY(import_file_id, account_id, dedup_key, occurrence_index)
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_import_duplicate_match
    ON import_duplicate_rows(matched_event_id, import_file_id);

-- Undo looks for the rows near a restored trade by instrument and date.
CREATE INDEX IF NOT EXISTS idx_ledger_events_instrument_date
    ON ledger_events(instrument_id, trade_date);

-- The account a statement reported a holding under, when its snapshot was attached to another
-- account. NULL for snapshots written before this migration.
ALTER TABLE statement_snapshots ADD COLUMN statement_account_id INTEGER REFERENCES accounts(id);
