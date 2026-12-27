-- Bot E: bot C whose quick-trade model gives recent years more weight.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C', 'E'));
