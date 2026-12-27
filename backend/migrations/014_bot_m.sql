-- Bot M: bot E whose investment limit shrinks while the US market shows danger signs.
-- Accounts already open keep the bot they follow.
ALTER TABLE bot_accounts
    DROP CONSTRAINT bot_accounts_algorithm_check,
    ADD CONSTRAINT bot_accounts_algorithm_check CHECK (algorithm IN ('Y', 'B', 'C', 'E', 'S', 'M'));
