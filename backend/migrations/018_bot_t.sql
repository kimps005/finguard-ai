-- Bot T: bot R that invests 1.25 times as much for the orders it plans around the year end.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C', 'E', 'S', 'M', 'P', 'Q', 'R', 'T'));
