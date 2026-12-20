-- Schema v11: a broker account can also link one fund folio per mutual fund (issue #138).
--
-- A demat link (target_kind = 'demat') keeps issue #154's meaning for every instrument.
-- A folio link belongs to one broker account AND one mutual fund instrument: choosing a folio
-- for one fund never changes another fund's link. Proven links are worked out when needed and
-- never stored here. A link is dropped when either account is superseded or changes owner, or
-- when its instrument is removed.

CREATE TABLE account_links_new (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    target_kind TEXT NOT NULL CHECK (target_kind IN ('demat', 'folio', 'separate')),
    instrument_id INTEGER REFERENCES instruments(id),
    holds_in_account_id INTEGER REFERENCES accounts(id),
    created_at TEXT NOT NULL,
    CHECK (holds_in_account_id IS NULL OR account_id <> holds_in_account_id),
    CHECK (
        (target_kind = 'demat' AND instrument_id IS NULL)
        OR (
            target_kind = 'folio'
            AND instrument_id IS NOT NULL
            AND holds_in_account_id IS NOT NULL
        )
        OR (
            target_kind = 'separate'
            AND instrument_id IS NOT NULL
            AND holds_in_account_id IS NULL
        )
    )
) STRICT;

INSERT INTO account_links_new (account_id, target_kind, instrument_id, holds_in_account_id, created_at)
SELECT account_id, 'demat', NULL, holds_in_account_id, created_at FROM account_links;

DROP TRIGGER IF EXISTS trg_account_links_account_changed;
DROP TABLE account_links;
ALTER TABLE account_links_new RENAME TO account_links;

CREATE UNIQUE INDEX idx_account_links_demat
    ON account_links(account_id) WHERE target_kind = 'demat';
CREATE UNIQUE INDEX idx_account_links_folio
    ON account_links(account_id, instrument_id) WHERE target_kind IN ('folio', 'separate');
CREATE INDEX idx_account_links_target ON account_links(holds_in_account_id);

CREATE TRIGGER trg_account_links_account_changed
AFTER UPDATE OF owner_pan, status, superseded_by ON accounts
WHEN NEW.owner_pan IS NOT OLD.owner_pan
  OR (NEW.status = 'superseded' AND OLD.status <> 'superseded')
  OR NEW.superseded_by IS NOT OLD.superseded_by
BEGIN
    DELETE FROM account_links WHERE account_id = NEW.id OR holds_in_account_id = NEW.id;
END;

CREATE TRIGGER trg_account_links_instrument_deleted
AFTER DELETE ON instruments
BEGIN
    DELETE FROM account_links WHERE instrument_id = OLD.id;
END;
