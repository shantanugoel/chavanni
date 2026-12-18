-- Schema v2: what each committed import contained, so undo can replay the imports that remain
-- (#55, #89). One row per commit: the parsed statement (events, accounts, instruments,
-- snapshots as exact Decimal and date text) and every choice made when it was committed.
-- A forced re-parse of a committed file adds a row. Undo deletes the rows of the undone file.
-- An import made before this migration has no row here, so undoing it, or a file that shares
-- an instrument with it, is refused.
CREATE TABLE IF NOT EXISTS import_commits (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    -- Highest ledger id before the commit wrote anything: places user actions around it.
    ledger_after INTEGER NOT NULL,
    -- JSON array of the instrument ids the file touches.
    instruments TEXT NOT NULL,
    content TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_import_commits_file ON import_commits(import_file_id);

-- Undo reads every ledger row of the instruments a file touches.
CREATE INDEX IF NOT EXISTS idx_ledger_events_instrument
    ON ledger_events(instrument_id, trade_date);
