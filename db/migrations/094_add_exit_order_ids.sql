-- Migration: Add exit_order_ids column to trades table
-- Stores IBKR order IDs for exit orders (KL TP, direction change, EOD, scale-out)
-- so that find_by_order_id() can match exit fills to trades.

SET search_path TO public;

ALTER TABLE trades ADD COLUMN exit_order_ids text[] NOT NULL DEFAULT '{}';
