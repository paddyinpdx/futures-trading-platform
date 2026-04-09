-- Add closed_by_ref to trade_exits for tracking what caused direction change closures.
-- Values: "trade:{uuid}" when a new trade opened, "alert:{uuid}" for exit-only.
SET search_path TO public;

ALTER TABLE trade_exits ADD COLUMN closed_by_ref text;

COMMENT ON COLUMN trade_exits.closed_by_ref IS 'Reference to what caused this exit (for direction_change exits): trade:{uuid} or alert:{uuid}';
