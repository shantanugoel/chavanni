-- Exit-load terms from the same public file as the expense ratios. `exit_load_withheld` is NULL
-- only in rows saved before terms were kept, which tells "not downloaded yet" from "none filed".
ALTER TABLE fund_expense_ratios ADD COLUMN is_active INTEGER;
ALTER TABLE fund_expense_ratios ADD COLUMN exit_load TEXT;
ALTER TABLE fund_expense_ratios ADD COLUMN exit_load_withheld INTEGER;
ALTER TABLE fund_expense_ratios ADD COLUMN document_date TEXT;
