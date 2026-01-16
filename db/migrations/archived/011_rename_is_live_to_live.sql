-- Migration 011: Remove is_ prefix from is_live for consistency
-- Standardizing boolean naming convention (no is_ prefix)

ALTER TABLE trades RENAME COLUMN is_live TO live;
