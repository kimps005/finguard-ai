-- Each account remembers which bot it follows: Y (long holds) or B (Y with limit buys, plus five-day dip trades).
-- Accounts opened before this file keep Y. The manual account cannot follow B.
ALTER TABLE bot_accounts
    ADD COLUMN algorithm TEXT NOT NULL DEFAULT 'Y' CHECK (algorithm IN ('Y', 'B')),
    ADD CONSTRAINT bot_accounts_b_is_virtual CHECK (algorithm = 'Y' OR mode = 'virtual');

-- B can hold one stock twice: 'long' follows Y's rules, 'quick' is sold five trading days after the purchase.
ALTER TABLE bot_holdings
    ADD COLUMN part TEXT NOT NULL DEFAULT 'long' CHECK (part IN ('long', 'quick')),
    ALTER COLUMN stop_price DROP NOT NULL,
    ADD CONSTRAINT bot_holdings_long_has_stop CHECK (part = 'quick' OR stop_price IS NOT NULL),
    DROP CONSTRAINT bot_holdings_pkey,
    ADD PRIMARY KEY (account_id, day, stock_code, part);

-- limit_price: empty means buy at the open. A 'long' limit falls back to the close, a 'quick' one ends with the day.
ALTER TABLE bot_actions
    ADD COLUMN part TEXT NOT NULL DEFAULT 'long' CHECK (part IN ('long', 'quick')),
    ADD COLUMN limit_price NUMERIC(18, 2);

ALTER TABLE bot_trades
    ADD COLUMN part TEXT NOT NULL DEFAULT 'long' CHECK (part IN ('long', 'quick'));
