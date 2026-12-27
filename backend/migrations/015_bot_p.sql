-- Bot P: bot M whose quick trades follow the average of three models and may wait at a deeper limit price.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C', 'E', 'S', 'M', 'P'));
