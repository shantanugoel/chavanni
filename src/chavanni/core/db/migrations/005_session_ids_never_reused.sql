-- Schema v5: a session's number is never handed out again (issue #73).
--
-- `sessions.id` was a plain INTEGER PRIMARY KEY, which SQLite fills with "largest id + 1": once the
-- newest session was signed out, the next sign-in got the same number. The session list in
-- Settings addresses a session by that number, so a stale list (a second tab, a phone) could press
-- "Sign out" on a row whose number now belonged to somebody else's newer session and end it.
-- AUTOINCREMENT makes SQLite remember the largest number ever used, so a number is never reused.
--
-- SQLite cannot add AUTOINCREMENT to an existing table, so the table is rebuilt and every row is
-- copied with its number, hash and details unchanged: nobody is signed out by this upgrade.
-- `sqlite_sequence` is then seeded a generous margin (1000) above the largest surviving id, so a
-- number issued and then signed out shortly before the upgrade cannot come back either.

CREATE TABLE sessions_v5 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL DEFAULT 'full',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT ''
) STRICT;

INSERT INTO sessions_v5 (id, token_hash, scope, created_at, expires_at, last_seen_at, user_agent)
SELECT id, token_hash, scope, created_at, expires_at, last_seen_at, user_agent FROM sessions;

DROP TABLE sessions;

ALTER TABLE sessions_v5 RENAME TO sessions;

-- Seed the counter well above every surviving id (and above ids recently freed before the upgrade).
DELETE FROM sqlite_sequence WHERE name IN ('sessions', 'sessions_v5');
INSERT INTO sqlite_sequence (name, seq)
SELECT 'sessions', COALESCE((SELECT MAX(id) FROM sessions), 0) + 1000;
