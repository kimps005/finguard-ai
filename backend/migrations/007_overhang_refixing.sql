-- Refixing (시가하락에 따른 전환가액·행사가액 조정). conversion_price keeps the price the issue
-- decision first published; the columns below hold what the scorecard actually uses.
--   refixing_floor_price: 최저 조정가액 from the CB/BW decision (NULL when there is no refixing clause).
--   adjusted_*: the latest 전환가액·신주인수권행사가액·교환가액의조정 filing matched to this issue.
--   adjustment_uncertain: an adjustment filing exists that could be for this issue but could not be
--     parsed or matched, so the effective price is unknown.
ALTER TABLE overhang_events ADD COLUMN IF NOT EXISTS refixing_floor_price NUMERIC(18, 2);
ALTER TABLE overhang_events ADD COLUMN IF NOT EXISTS adjusted_price NUMERIC(18, 2);
ALTER TABLE overhang_events ADD COLUMN IF NOT EXISTS adjusted_shares BIGINT;
ALTER TABLE overhang_events ADD COLUMN IF NOT EXISTS adjusted_date DATE;
ALTER TABLE overhang_events ADD COLUMN IF NOT EXISTS adjusted_rcept_no VARCHAR(14);
ALTER TABLE overhang_events ADD COLUMN IF NOT EXISTS adjustment_uncertain BOOLEAN NOT NULL DEFAULT FALSE;
