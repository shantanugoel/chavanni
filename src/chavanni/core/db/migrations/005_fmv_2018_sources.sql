-- Schema v5: keep the user's 31-Jan-2018 value beside any stored/official value (#24).
--
-- A user entry is its own row with source 'user', keyed with the instrument, so it never overwrites
-- a stored feed/demo NAV; removing it shows that value again. The user's row wins wherever present.

CREATE TABLE nav_2018_01_31_v5 (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    fmv TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (instrument_id, source)
) STRICT;

INSERT INTO nav_2018_01_31_v5 (instrument_id, fmv, source)
SELECT instrument_id, fmv, source FROM nav_2018_01_31 ORDER BY rowid;

DROP TABLE nav_2018_01_31;

ALTER TABLE nav_2018_01_31_v5 RENAME TO nav_2018_01_31;
