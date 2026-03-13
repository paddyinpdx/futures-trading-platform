-- Add level_tvid to trade_exits for zone TVID correlation on partial closes
SET search_path TO public;

ALTER TABLE trade_exits ADD COLUMN level_tvid TEXT;

COMMENT ON COLUMN trade_exits.level_tvid IS 'Zone TVID from the FVG boundary target that triggered this exit';
