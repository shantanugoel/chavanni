-- Migration 010: daily foreign exchange rates (SBI TT buying rate + manual overrides, #328).
CREATE TABLE fx_rates (
    base TEXT NOT NULL,
    quote TEXT NOT NULL,
    as_of TEXT NOT NULL,
    source TEXT NOT NULL,
    rate TEXT NOT NULL,
    source_ref TEXT,
    PRIMARY KEY (base, quote, as_of, source)
) STRICT;
