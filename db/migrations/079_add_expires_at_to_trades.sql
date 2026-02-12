-- Add expires_at column for time-based pending order expiration
-- REV retrace orders expire after 30 minutes; FVGREV orders use EOD-only (NULL = no time expiration)

SET search_path TO public;

ALTER TABLE trades ADD COLUMN expires_at TIMESTAMPTZ;

COMMENT ON COLUMN trades.expires_at IS 'When this pending order expires. NULL = no time-based expiration (EOD-only). Used for REV retrace orders (30-min expiration).';
