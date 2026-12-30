-- Bot R: bot Q whose quick-trade trees have 127 leaves instead of 31.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C', 'E', 'S', 'M', 'P', 'Q', 'R'));
