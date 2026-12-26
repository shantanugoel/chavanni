-- One row per person and tax year that was answered: was the person resident and ordinarily
-- resident in India? No row means the question is unanswered.
CREATE TABLE tax_residency (
    pan TEXT NOT NULL REFERENCES pans(pan),
    fy TEXT NOT NULL,
    resident_ordinarily INTEGER NOT NULL CHECK (resident_ordinarily IN (0, 1)),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (pan, fy)
) STRICT;
