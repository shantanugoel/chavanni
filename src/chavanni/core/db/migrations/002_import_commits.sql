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

-- Removing an instrument is an action of its own, not a set of row reversals: it also applies to
-- rows another import holds, and it can find no row at all. Undo runs it again on the replayed
-- ledger at the same point: after the user actions up to `ledger_after` and the commits up to
-- `commit_seq`.
CREATE TABLE IF NOT EXISTS instrument_removals (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    -- Highest ledger id, and highest import_commits.seq, before the removal wrote anything.
    ledger_after INTEGER NOT NULL,
    commit_seq INTEGER NOT NULL,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    pan TEXT,
    clear_snapshots INTEGER NOT NULL
) STRICT;

-- Undo reads every ledger row of the instruments a file touches.
CREATE INDEX IF NOT EXISTS idx_ledger_events_instrument
    ON ledger_events(instrument_id, trade_date);
