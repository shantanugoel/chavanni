-- Schema v3: corporate actions keep every earlier version, and a bonus can have an allotment date
-- (issue #25).
--
-- An edit does not change a row. It retires the row (`retired_at`, `retired_reason = 'edited'`)
-- and adds a new one that names it in `replaces_id`. A delete retires the row with reason
-- 'deleted'. Retired rows are never read by the ledger: it loads `retired_at IS NULL`. That is the
-- only special case, and it is how a changed or deleted action stays gone: nothing re-creates it.
--
-- Only one live action may exist for an instrument, kind and ex-date. Retired rows do not count,
-- so an edit can keep its date, and the same action can be entered again by hand after a delete.
--
-- `allotment_date`: the date a bonus was credited, when the user knows it. The bonus lot starts on
-- it, else on the ex-date.

CREATE TABLE corporate_actions_new (
    id INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    action_kind TEXT NOT NULL,
    ex_date TEXT NOT NULL,
    record_date TEXT,
    allotment_date TEXT,
    ratio_num TEXT NOT NULL DEFAULT '1',
    ratio_den TEXT NOT NULL DEFAULT '1',
    detail TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    replaces_id INTEGER REFERENCES corporate_actions_new(id),
    retired_at TEXT,
    retired_reason TEXT CHECK (retired_reason IN ('edited', 'deleted')),
    CHECK ((retired_at IS NULL) = (retired_reason IS NULL))
) STRICT;

INSERT INTO corporate_actions_new (
    id, instrument_id, action_kind, ex_date, record_date, ratio_num, ratio_den, detail, source,
    created_at
)
SELECT id, instrument_id, action_kind, ex_date, record_date, ratio_num, ratio_den, detail, source,
       created_at
FROM corporate_actions;

DROP TABLE corporate_actions;
ALTER TABLE corporate_actions_new RENAME TO corporate_actions;

CREATE UNIQUE INDEX uq_corporate_actions_live
    ON corporate_actions(instrument_id, action_kind, ex_date)
    WHERE retired_at IS NULL;

CREATE INDEX idx_corporate_actions_instrument ON corporate_actions(instrument_id);

-- Something other than the user (an importer or a sync job) must not bring back an action the user
-- edited or deleted: its insert is skipped when any earlier version has the same key. The user's
-- own entries (`source = 'manual'`) and the edit itself (`replaces_id` set) are never skipped.
CREATE TRIGGER trg_corporate_actions_keep_user_changes
BEFORE INSERT ON corporate_actions
WHEN NEW.source <> 'manual'
 AND NEW.replaces_id IS NULL
 AND EXISTS (
    SELECT 1 FROM corporate_actions
    WHERE instrument_id = NEW.instrument_id
      AND action_kind = NEW.action_kind
      AND ex_date = NEW.ex_date
      AND retired_at IS NOT NULL
 )
BEGIN
    SELECT RAISE(IGNORE);
END;
