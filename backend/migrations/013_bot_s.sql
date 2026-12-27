-- Bot S: bot E with a quarter of its quick trades and a fifth more in its long holdings; the rest stays in cash.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C', 'E', 'S'));
