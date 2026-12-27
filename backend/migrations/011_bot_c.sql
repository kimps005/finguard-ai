-- Bot C: bot B that moves money between its two parts with the market's direction and lets its peak fade.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C'));
