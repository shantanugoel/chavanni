-- Schema v4: hashed sessions, and expiry plus an optional PAN limit for MCP tokens (issue #31).
--
-- Sessions: until now the cookie value was stored as the row id, so anyone who could read the
-- database or a backup could sign in with it. The table is rebuilt to hold only a SHA-256 hash of
-- the cookie value (`token_hash`), plus what the session list in Settings shows. Existing rows
-- cannot be converted (the cookie value is not known to the database once hashed, and rows hold the
-- value itself), so they are dropped and everyone signs in once after the upgrade.

DROP TABLE IF EXISTS sessions;

CREATE TABLE sessions (
    id INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL DEFAULT 'full',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT ''
) STRICT;

-- MCP tokens: an optional expiry (UTC ISO timestamp) and an optional limit to some PANs, as a JSON
-- array of opaque `pans.pan_id` values. NULL means "no expiry" and "all PANs", which is what every
-- token created before this version keeps.
ALTER TABLE mcp_tokens ADD COLUMN expires_at TEXT;
ALTER TABLE mcp_tokens ADD COLUMN allowed_pan_ids TEXT;

CREATE INDEX IF NOT EXISTS idx_mcp_tokens_prefix ON mcp_tokens(token_prefix);
