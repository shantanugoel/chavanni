-- Schema v11: a broker account can also link to a mutual fund folio (issue #138).
--
-- One row per broker account and kind of target: one demat (or NULL for a demat outside
-- Chavanni) and one or more fund folios of the same holder. Proven links are worked out when
-- needed and never stored here. A link is dropped when either account is superseded or changes
-- owner, so it is asked again. Changes are still recorded as `link` user actions.

CREATE TABLE account_links_new (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    target_kind TEXT NOT NULL CHECK (target_kind IN ('demat', 'folio')),
    holds_in_account_id INTEGER REFERENCES accounts(id),
    created_at TEXT NOT NULL,
    CHECK (holds_in_account_id IS NULL OR account_id <> holds_in_account_id),
    CHECK (target_kind = 'demat' OR holds_in_account_id IS NOT NULL)
) STRICT;

INSERT INTO account_links_new (account_id, target_kind, holds_in_account_id, created_at)
SELECT account_id, 'demat', holds_in_account_id, created_at FROM account_links;

DROP TRIGGER trg_account_links_account_changed;
DROP TABLE account_links;
ALTER TABLE account_links_new RENAME TO account_links;

CREATE UNIQUE INDEX idx_account_links_demat
    ON account_links(account_id) WHERE target_kind = 'demat';
CREATE UNIQUE INDEX idx_account_links_folio
    ON account_links(account_id, holds_in_account_id) WHERE target_kind = 'folio';
CREATE INDEX idx_account_links_target ON account_links(holds_in_account_id);

CREATE TRIGGER trg_account_links_account_changed
AFTER UPDATE OF owner_pan, status, superseded_by ON accounts
WHEN NEW.owner_pan IS NOT OLD.owner_pan
  OR (NEW.status = 'superseded' AND OLD.status <> 'superseded')
  OR NEW.superseded_by IS NOT OLD.superseded_by
BEGIN
    DELETE FROM account_links WHERE account_id = NEW.id OR holds_in_account_id = NEW.id;
END;
