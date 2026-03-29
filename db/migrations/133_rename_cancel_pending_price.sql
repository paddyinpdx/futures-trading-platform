-- Migration: Rename cancel_pending_price to fvgrev_invalid_price on trades table
-- The FVGREV fib retrace limit order feature has been removed.
-- cancel_pending_price was named for that feature; fvgrev_invalid_price
-- describes what the value actually is: the price that invalidates the zone thesis.

SET search_path TO public;

ALTER TABLE trades RENAME COLUMN cancel_pending_price TO fvgrev_invalid_price;
