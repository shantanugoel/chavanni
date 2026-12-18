-- SQLite WAL database schema - Chavanni baseline (schema version 1).

CREATE TABLE IF NOT EXISTS pans (
    pan TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    pan_id TEXT
) STRICT;

-- Opaque id for each PAN: `p` plus 12 random digits. It has one letter, so it can never look like
-- a PAN (five letters, four digits, a letter) to the log filter or the privacy scan. The trigger
-- fills it for every new row, whichever code path inserts the PAN.
CREATE UNIQUE INDEX IF NOT EXISTS idx_pans_pan_id ON pans(pan_id);

CREATE TRIGGER IF NOT EXISTS pans_assign_pan_id
AFTER INSERT ON pans
WHEN NEW.pan_id IS NULL
BEGIN
    UPDATE pans SET pan_id = ('p' || printf('%012d', (random() & 9223372036854775807) % 1000000000000)) WHERE pan = NEW.pan;
END;

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    institution TEXT NOT NULL,
    external_id TEXT NOT NULL,
    owner_pan TEXT REFERENCES pans(pan),
    holding_pattern TEXT NOT NULL DEFAULT 'single',
    owner_confirmed_at TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    superseded_by INTEGER REFERENCES accounts(id),
    created_at TEXT NOT NULL
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS uq_accounts_active
    ON accounts(kind, institution, external_id)
    WHERE status = 'active';

CREATE TABLE IF NOT EXISTS instruments (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    isin TEXT UNIQUE,
    amfi_code TEXT,
    ticker TEXT,
    exchange TEXT,
    name TEXT NOT NULL,
    amc TEXT,
    category TEXT,
    sub_category TEXT,
    plan_type TEXT,
    option_type TEXT,
    sector TEXT,
    market_cap TEXT,
    ter TEXT,
    currency TEXT NOT NULL DEFAULT 'INR',
    metadata TEXT NOT NULL DEFAULT '{}'
) STRICT;

CREATE INDEX IF NOT EXISTS idx_instruments_amfi ON instruments(amfi_code);
CREATE INDEX IF NOT EXISTS idx_instruments_ticker ON instruments(ticker);

CREATE TABLE IF NOT EXISTS import_files (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'committed',
    summary TEXT NOT NULL DEFAULT '{}',
    UNIQUE(sha256, parser_version)
) STRICT;

CREATE TABLE IF NOT EXISTS import_file_coverage (
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    coverage_start TEXT,
    coverage_end TEXT,
    PRIMARY KEY(import_file_id, account_id)
) STRICT;

CREATE TABLE IF NOT EXISTS ledger_events (
    id INTEGER PRIMARY KEY,
    event_type TEXT NOT NULL,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    trade_date TEXT NOT NULL,
    settle_date TEXT,
    quantity TEXT NOT NULL,
    price TEXT NOT NULL,
    amount TEXT NOT NULL,
    fees TEXT NOT NULL DEFAULT '0',
    currency TEXT NOT NULL DEFAULT 'INR',
    related_event_id INTEGER REFERENCES ledger_events(id),
    source_kind TEXT NOT NULL,
    import_file_id INTEGER REFERENCES import_files(id),
    dedup_key TEXT NOT NULL,
    occurrence_index INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(source_kind, account_id, dedup_key, occurrence_index)
) STRICT;

-- Rows a committed file contains but whose ledger representation was already present.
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

CREATE INDEX IF NOT EXISTS idx_ledger_events_acc_inst_date
    ON ledger_events(account_id, instrument_id, trade_date, id);
CREATE INDEX IF NOT EXISTS idx_ledger_events_import_file
    ON ledger_events(import_file_id);
CREATE INDEX IF NOT EXISTS idx_ledger_events_related
    ON ledger_events(related_event_id);

CREATE TRIGGER IF NOT EXISTS trg_ledger_events_no_update
BEFORE UPDATE ON ledger_events
BEGIN
    SELECT RAISE(ABORT, 'ledger_events is append-only; use REVERSAL events');
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_events_no_delete
BEFORE DELETE ON ledger_events
BEGIN
    SELECT RAISE(ABORT, 'ledger_events is append-only; use REVERSAL events');
END;

CREATE TABLE IF NOT EXISTS statement_snapshots (
    id INTEGER PRIMARY KEY,
    import_file_id INTEGER NOT NULL REFERENCES import_files(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    statement_account_id INTEGER REFERENCES accounts(id),
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    as_of TEXT NOT NULL,
    reported_units TEXT NOT NULL,
    reported_value TEXT,
    source_kind TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_statement_snapshots_lookup
    ON statement_snapshots(account_id, instrument_id, as_of DESC);

CREATE TABLE IF NOT EXISTS prices (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    as_of TEXT NOT NULL,
    source TEXT NOT NULL,
    price TEXT NOT NULL,
    prev_close TEXT,
    currency TEXT NOT NULL DEFAULT 'INR',
    PRIMARY KEY(instrument_id, as_of, source)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_prices_inst_date
    ON prices(instrument_id, as_of DESC);

CREATE TABLE IF NOT EXISTS corporate_actions (
    id INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    action_kind TEXT NOT NULL,
    ex_date TEXT NOT NULL,
    record_date TEXT,
    ratio_num TEXT NOT NULL DEFAULT '1',
    ratio_den TEXT NOT NULL DEFAULT '1',
    detail TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    UNIQUE(instrument_id, action_kind, ex_date)
) STRICT;

CREATE TABLE IF NOT EXISTS scheme_classification (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    basis TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY(instrument_id, effective_from)
) STRICT;

CREATE TABLE IF NOT EXISTS nav_2018_01_31 (
    instrument_id INTEGER PRIMARY KEY REFERENCES instruments(id),
    fmv TEXT NOT NULL,
    source TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS mf_portfolio_holdings (
    scheme_id INTEGER NOT NULL REFERENCES instruments(id),
    month TEXT NOT NULL,
    holding_isin TEXT NOT NULL,
    holding_name TEXT NOT NULL,
    weight TEXT NOT NULL,
    asset_type TEXT NOT NULL DEFAULT 'equity',
    sector TEXT,
    market_cap TEXT,
    is_hedged INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL,
    PRIMARY KEY(scheme_id, month, holding_isin, source)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_mf_portfolio_scheme_month
    ON mf_portfolio_holdings(scheme_id, month DESC);

CREATE TABLE IF NOT EXISTS job_runs (
    id INTEGER PRIMARY KEY,
    job_name TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    summary TEXT NOT NULL DEFAULT '{}',
    error TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_job_runs_name_started
    ON job_runs(job_name, started_at DESC);

CREATE TABLE IF NOT EXISTS dismissed_notes (
    note_key TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    until_date TEXT,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS secrets (
    name TEXT PRIMARY KEY,
    nonce BLOB NOT NULL,
    ciphertext BLOB NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS webauthn_credentials (
    id INTEGER PRIMARY KEY,
    credential_id BLOB NOT NULL UNIQUE,
    public_key BLOB NOT NULL,
    sign_count INTEGER NOT NULL DEFAULT 0,
    transports TEXT NOT NULL DEFAULT '[]',
    label TEXT NOT NULL DEFAULT 'Passkey',
    created_at TEXT NOT NULL,
    last_used_at TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL DEFAULT 'full',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT ''
) STRICT;

CREATE TABLE IF NOT EXISTS recovery_keys (
    id INTEGER PRIMARY KEY,
    key_hash TEXT NOT NULL,
    salt BLOB NOT NULL,
    created_at TEXT NOT NULL,
    used_at TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS bootstrap_tokens (
    token_hash TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed_at TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS mcp_tokens (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    token_prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT,
    expires_at TEXT,
    allowed_pan_ids TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_mcp_tokens_prefix ON mcp_tokens(token_prefix);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT OR IGNORE INTO app_settings (key, value, updated_at) VALUES
    ('mcp_http_enabled', 'true', '2026-01-01T00:00:00+00:00'),
    ('staleness_cas_days', '35', '2026-01-01T00:00:00+00:00'),
    ('staleness_broker_days', '35', '2026-01-01T00:00:00+00:00'),
    ('staleness_nav_days', '3', '2026-01-01T00:00:00+00:00'),
    ('staleness_bhavcopy_days', '4', '2026-01-01T00:00:00+00:00');
