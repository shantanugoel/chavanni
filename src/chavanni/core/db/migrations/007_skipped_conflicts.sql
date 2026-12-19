-- Remembered skipped conflict decisions (issue #37).
--
-- A skipped conflict is stored per person (owner PAN, blank when none) and account identity, with
-- a fingerprint of the incoming row and of the ledger row it clashed with. The next preview shows
-- the row as skipped before only while both fingerprints and the person/account still match.
-- Undoing the import that made the decision deletes its rows. The table is part of the ledger
-- archive so a restored ledger remembers the same decisions.
CREATE TABLE skipped_conflicts (
    id INTEGER PRIMARY KEY,
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    pan TEXT NOT NULL DEFAULT '',
    account_kind TEXT NOT NULL,
    account_institution TEXT NOT NULL,
    account_external_id TEXT NOT NULL,
    incoming_fingerprint TEXT NOT NULL,
    ledger_fingerprint TEXT NOT NULL,
    ledger_origin TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_skipped_conflicts_lookup
    ON skipped_conflicts(pan, account_kind, account_institution, account_external_id, incoming_fingerprint);

CREATE INDEX idx_skipped_conflicts_file
    ON skipped_conflicts(import_file_id);
