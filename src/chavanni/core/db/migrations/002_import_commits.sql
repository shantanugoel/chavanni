-- Schema v2: what each committed import contained, and what the user did to the ledger, so undo
-- can replay the imports that remain and the user's actions on them (#55, #89, #94).
--
-- `import_commits`: one row per commit: the parsed statement (events, accounts, instruments,
-- snapshots as exact Decimal and date text) and every choice made when it was committed.
-- A forced re-parse of a committed file adds a row. Undo deletes the rows of the undone file.
-- An import made before this migration has no row here, so undoing it, or a file that shares
-- an instrument with it, is refused.
--
-- `checksum` covers the number, the file, the instruments and `content_sha` (the hash of
-- `content`): an undo checks it for every row before it uses or skips one, and `content_sha`
-- against `content` for every row it reads.
CREATE TABLE IF NOT EXISTS import_commits (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    -- JSON array of the instrument ids the file touches.
    instruments TEXT NOT NULL,
    content TEXT NOT NULL,
    content_sha TEXT NOT NULL,
    checksum TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_import_commits_file ON import_commits(import_file_id);

-- What the user did, in the order it happened: one row for every edit, delete, removal of an
-- instrument and entry by hand. `after_commit` is the highest `import_commits.seq` ever used when it
-- was done, which places it among the commits (those numbers never repeat). `content` says what
-- was done and to which row, described by what the row is, never by its id. Undo replays these
-- with the commits and adds none.
CREATE TABLE IF NOT EXISTS user_actions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    after_commit INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('edit', 'delete', 'remove', 'add')),
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    content TEXT NOT NULL,
    content_sha TEXT NOT NULL,
    checksum TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_user_actions_instrument ON user_actions(instrument_id);

-- Undo reads every ledger row of the instruments a file touches.
CREATE INDEX IF NOT EXISTS idx_ledger_events_instrument
    ON ledger_events(instrument_id, trade_date);
