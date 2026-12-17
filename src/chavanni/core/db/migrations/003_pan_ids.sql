-- Schema v3: an opaque id for each PAN (issue #30).
--
-- URLs, API filters, note keys and links name a PAN by `pan_id` instead of the PAN itself, so PANs
-- stay out of access logs, proxy logs and browser history. The id is random and says nothing about
-- the PAN. A trigger fills it for every new row, whichever code path inserts the PAN.
-- Format: `p` followed by 12 random digits. It has a single letter, so it can never look like a
-- PAN (five letters, four digits, a letter) to the log filter or the privacy scan.

ALTER TABLE pans ADD COLUMN pan_id TEXT;

UPDATE pans SET pan_id = ('p' || printf('%012d', (random() & 9223372036854775807) % 1000000000000)) WHERE pan_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_pans_pan_id ON pans(pan_id);

CREATE TRIGGER IF NOT EXISTS pans_assign_pan_id
AFTER INSERT ON pans
WHEN NEW.pan_id IS NULL
BEGIN
    UPDATE pans SET pan_id = ('p' || printf('%012d', (random() & 9223372036854775807) % 1000000000000)) WHERE pan = NEW.pan;
END;

-- Dismissed or snoozed Section 112A headroom notes were keyed `tax:headroom:<PAN>:<FY>`.
-- Re-key them to the opaque id so they stay dismissed. Keys for PANs no longer in the table are
-- left as they are; no note can be shown for them.
UPDATE dismissed_notes
SET note_key = 'tax:headroom:'
    || (SELECT p.pan_id FROM pans p WHERE p.pan = substr(dismissed_notes.note_key, 14, 10))
    || substr(note_key, 24)
WHERE note_key LIKE 'tax:headroom:%'
  AND EXISTS (SELECT 1 FROM pans p WHERE p.pan = substr(dismissed_notes.note_key, 14, 10));

-- Before schema v3 a blank label defaulted to the PAN itself, and labels are shown unmasked in
-- pickers and sent to MCP clients. Give such rows the label new PANs get instead.
UPDATE pans
SET label = 'Member ' || substr(pan, 7, 4)
WHERE upper(trim(label)) = pan;
