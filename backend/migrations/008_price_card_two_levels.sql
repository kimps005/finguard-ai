-- The price card has two levels (매수가 low, 매도가 high) since the 2-week ceiling was removed.
-- Old rows keep their ceiling columns; new rows leave them NULL.
ALTER TABLE price_card_log ALTER COLUMN ceiling DROP NOT NULL;
ALTER TABLE price_card_log ALTER COLUMN local_ceiling DROP NOT NULL;
ALTER TABLE price_card_log ALTER COLUMN ceiling_source DROP NOT NULL;
