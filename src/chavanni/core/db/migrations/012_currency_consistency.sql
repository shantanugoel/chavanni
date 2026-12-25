-- Enforce that every non-reversal ledger event uses the same currency as its instrument,
-- and that an instrument's currency cannot be changed while live/non-reversal events exist
-- in another currency. Reversal rows are exempt so legacy mismatched rows can always be deleted.

CREATE TRIGGER trg_ledger_events_currency_match
BEFORE INSERT ON ledger_events
WHEN NEW.event_type != 'REVERSAL'
  AND upper(trim(coalesce(NEW.currency, 'INR'))) != upper(trim(coalesce(
      (SELECT currency FROM instruments WHERE id = NEW.instrument_id),
      'INR'
  )))
BEGIN
    SELECT RAISE(ABORT, 'ledger_events.currency must match instruments.currency');
END;

CREATE TRIGGER trg_instruments_currency_match
BEFORE UPDATE OF currency ON instruments
WHEN upper(trim(coalesce(NEW.currency, 'INR'))) != upper(trim(coalesce(OLD.currency, 'INR')))
  AND EXISTS (
      SELECT 1 FROM ledger_events
      WHERE instrument_id = NEW.id
        AND event_type != 'REVERSAL'
        AND upper(trim(coalesce(currency, 'INR'))) != upper(trim(coalesce(NEW.currency, 'INR')))
  )
BEGIN
    SELECT RAISE(ABORT, 'instruments.currency must match its ledger_events');
END;
