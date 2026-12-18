-- Schema v6: depositories' statements list the demat accounts in the file (fix122d point 1).
--
-- A depository CAS lists every share of every demat account in it, including accounts that hold
-- none. Saving which accounts a complete CAS listed lets replay give a missing share a balance of
-- zero on that date; undo removes these rows and re-import brings them back.

CREATE TABLE statement_account_lists (
    id INTEGER PRIMARY KEY,
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    as_of TEXT NOT NULL,
    complete INTEGER NOT NULL DEFAULT 1,
    source_kind TEXT NOT NULL,
    UNIQUE (import_file_id, account_id, as_of)
) STRICT;

CREATE INDEX idx_statement_account_lists_lookup
    ON statement_account_lists(account_id, as_of DESC);
