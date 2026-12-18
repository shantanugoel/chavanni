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
-- was done and to which row, named by the row's `origin`, never by its id. Undo replays these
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

-- How many records each saved set has and the number of the last one, written in the same
-- transaction as every record. Scope `commits:<import_file_id>`: the saved copies of a file (undo
-- deletes them with the file). Scope `actions`: every user action. A record that is missing, in
-- the middle or at the end, or has come back from elsewhere, no longer adds up with its set. The
-- checksum covers the scope, the count and the last number.
CREATE TABLE IF NOT EXISTS saved_records (
    scope TEXT PRIMARY KEY,
    n INTEGER NOT NULL,
    last INTEGER NOT NULL,
    checksum TEXT NOT NULL
) STRICT;

-- Undo reads every ledger row of the instruments a file touches.
CREATE INDEX IF NOT EXISTS idx_ledger_events_instrument
    ON ledger_events(instrument_id, trade_date);

-- Where a ledger row came from, written with the row and kept by every copy an undo makes:
--   `c<commit>:<place>`  a row of an import: the `import_commits.seq` and the row's place in the
--                        statement it saved,
--   `a<number>`          a row entered by hand: the `user_actions.seq` of its `add`,
--   `e<number>`          a row made by an edit: the `user_actions.seq` of the `edit`.
-- A user action names the origin of the row it was made on. Reversals have none. Two rows never
-- share an origin, whatever their values are.
ALTER TABLE ledger_events ADD COLUMN origin TEXT;

CREATE INDEX IF NOT EXISTS idx_ledger_events_origin ON ledger_events(origin);
