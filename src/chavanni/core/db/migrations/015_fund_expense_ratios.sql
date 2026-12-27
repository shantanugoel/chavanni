-- Published yearly expense ratios for every AMFI scheme, from a public file downloaded again each
-- week. All schemes are kept, so which funds are held is matched on this machine.
CREATE TABLE fund_expense_ratios (
    scheme_code TEXT PRIMARY KEY,
    isin TEXT,
    isin2 TEXT,
    ter_regular TEXT,
    ter_direct TEXT,
    ter_date TEXT,
    fetched_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_fund_expense_ratios_isin ON fund_expense_ratios (isin);
CREATE INDEX idx_fund_expense_ratios_isin2 ON fund_expense_ratios (isin2);
