-- Migration: 038_drop_active_profiles.sql
-- Description: Drop the deprecated active_profiles table
--
-- The active_profiles table was created in migration 030 to support
-- multiple simultaneous active profiles (base/long/short). This design
-- was deprecated in migration 035 which switched to using the is_active
-- column on trading_profiles as the single source of truth.
--
-- The table is no longer used by any code and can be safely removed.

SET search_path TO public;

-- Drop the table (no data loss - table was already deprecated and unused)
DROP TABLE IF EXISTS active_profiles;
