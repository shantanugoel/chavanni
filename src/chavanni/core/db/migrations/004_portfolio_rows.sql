-- Schema v4: keep every row of a fund's monthly portfolio (issue #19).
--
-- A disclosure can list several rows without an ISIN (cash, receivables, payables) and the same
-- ISIN more than once (a share and a future on it). Each row is stored as published, so the
-- weights add up to what the fund disclosed. The rows come back with the next portfolio sync.

DROP TABLE mf_portfolio_holdings;

CREATE TABLE mf_portfolio_holdings (
    id INTEGER PRIMARY KEY,
    scheme_id INTEGER NOT NULL REFERENCES instruments(id),
    month TEXT NOT NULL,
    holding_isin TEXT NOT NULL,
    holding_name TEXT NOT NULL,
    weight TEXT NOT NULL,
    asset_type TEXT NOT NULL DEFAULT 'equity',
    sector TEXT,
    market_cap TEXT,
    is_hedged INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL
) STRICT;

CREATE INDEX idx_mf_portfolio_scheme_month ON mf_portfolio_holdings(scheme_id, month DESC);
