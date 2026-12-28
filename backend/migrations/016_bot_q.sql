-- Bot Q: bot P whose quick-trade models also see how the 15 most similar stocks moved.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C', 'E', 'S', 'M', 'P', 'Q'));
