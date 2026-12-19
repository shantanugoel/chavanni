-- Saved column mappings for unknown CSV/XLSX imports (issue #40).
--
-- A mapping is tied to the import that saved it: it is offered again for a file with the same
-- column names in the same order and the same file kind, and undo removes it with its import.
CREATE TABLE column_mappings (
    id INTEGER PRIMARY KEY,
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    file_kind TEXT NOT NULL,
    signature TEXT NOT NULL,
    mapping_json TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_column_mappings_lookup ON column_mappings(signature);
CREATE INDEX idx_column_mappings_file ON column_mappings(import_file_id);

-- Cross-source duplicate/conflict lookup in the preview (same account and dedup key, any source).
CREATE INDEX idx_ledger_events_account_dedup
    ON ledger_events(account_id, dedup_key, occurrence_index);
