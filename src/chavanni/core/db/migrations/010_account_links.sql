-- Schema v10: which demat account a broker account settles into (issue #154).
--
-- One row per broker account, the person's own choice (a demat account, or NULL for a demat that
-- isn't in Chavanni). Proven and single-demat links are worked out when needed and never stored. The table can also name a fund folio as the target later
-- (issue #138); only broker to demat is offered now and validation lives in one place.
-- A link is dropped when either account is superseded or changes owner, so it is asked again.
-- Changes are recorded as user actions (`kind = 'link'`), so they survive undo and re-import.

CREATE TABLE account_links (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id),
    -- NULL means the person chose a demat that isn't in Chavanni (the broker's own queue).
    holds_in_account_id INTEGER REFERENCES accounts(id),
    created_at TEXT NOT NULL,
    CHECK (holds_in_account_id IS NULL OR account_id <> holds_in_account_id)
) STRICT;

CREATE INDEX idx_account_links_target ON account_links(holds_in_account_id);

CREATE TRIGGER trg_account_links_account_changed
AFTER UPDATE OF owner_pan, status, superseded_by ON accounts
WHEN NEW.owner_pan IS NOT OLD.owner_pan
  OR (NEW.status = 'superseded' AND OLD.status <> 'superseded')
  OR NEW.superseded_by IS NOT OLD.superseded_by
BEGIN
    DELETE FROM account_links WHERE account_id = NEW.id OR holds_in_account_id = NEW.id;
END;

-- `user_actions` also records a link change, which is not about one instrument: its
-- `instrument_id` is empty for that kind.
CREATE TABLE user_actions_new (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    after_commit INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('edit', 'delete', 'remove', 'add', 'link')),
    instrument_id INTEGER REFERENCES instruments(id),
    content TEXT NOT NULL,
    content_sha TEXT NOT NULL,
    checksum TEXT NOT NULL
) STRICT;

INSERT INTO user_actions_new (seq, after_commit, kind, instrument_id, content, content_sha, checksum)
SELECT seq, after_commit, kind, instrument_id, content, content_sha, checksum FROM user_actions;

DROP TABLE user_actions;

ALTER TABLE user_actions_new RENAME TO user_actions;

CREATE INDEX idx_user_actions_instrument ON user_actions(instrument_id);
