-- 110_redesign_contract_rollovers.sql
-- Redesign contract_rollovers: one row per ticker per quarterly roll.
-- Pre-populated with schedule 2025-2028 and computed offsets for 2024-2026.
-- Old table was empty (feature added after last roll), so DROP is safe.

SET search_path TO public;

DROP TABLE IF EXISTS contract_rollovers;

CREATE TABLE contract_rollovers (
    id serial PRIMARY KEY,
    ticker text NOT NULL,                       -- MNQ, MES
    roll_date date NOT NULL,                    -- CME volume-based roll date (Mon before 3rd Fri)
    expiration_date date NOT NULL,              -- 3rd Friday of expiry month
    expiry_month char(1) NOT NULL,              -- H(Mar), M(Jun), U(Sep), Z(Dec) — the EXPIRING contract
    expiry_year smallint NOT NULL,              -- 2-digit: 25, 26, etc.
    offset_points numeric(10,2),                 -- Price delta: new contract - old contract (pts)
    detected_at timestamptz,                    -- When IBKR detected the actual switch
    tv_converged_at timestamptz,                -- When TV alert prices converged with new contract
    dismissed_at timestamptz,                   -- Manual acknowledgment (backfill done)
    notes text,
    UNIQUE(ticker, roll_date)
);

-- Schedule + offsets (offsets from Databento specific-contract spread measurement)
INSERT INTO contract_rollovers (ticker, roll_date, expiration_date, expiry_month, expiry_year, offset_points, notes) VALUES
    -- 2025
    ('MNQ', '2025-03-17', '2025-03-21', 'H', 25, 203.50, 'MNQH5→MNQM5 median spread from Databento'),
    ('MES', '2025-03-17', '2025-03-21', 'H', 25, 51.75, 'MESH5→MESM5 median spread from Databento'),
    ('MNQ', '2025-06-16', '2025-06-20', 'M', 25, 225.25, 'MNQM5→MNQU5 median spread from Databento'),
    ('MES', '2025-06-16', '2025-06-20', 'M', 25, 53.25, 'MESM5→MESU5 median spread from Databento'),
    ('MNQ', '2025-09-15', '2025-09-19', 'U', 25, 242.00, 'MNQU5→MNQZ5 median spread from Databento'),
    ('MES', '2025-09-15', '2025-09-19', 'U', 25, 57.50, 'MESU5→MESZ5 median spread from Databento'),
    ('MNQ', '2025-12-15', '2025-12-19', 'Z', 25, 250.75, 'MNQZ5→MNQH6 median spread from Databento'),
    ('MES', '2025-12-15', '2025-12-19', 'Z', 25, 58.25, 'MESZ5→MESH6 median spread from Databento'),
    -- 2026
    ('MNQ', '2026-03-16', '2026-03-20', 'H', 26, 214.50, 'MNQH6→MNQM6 median spread from Databento'),
    ('MES', '2026-03-16', '2026-03-20', 'H', 26, 50.25, 'MESH6→MESM6 median spread from Databento'),
    ('MNQ', '2026-06-15', '2026-06-18', 'M', 26, NULL, NULL),
    ('MES', '2026-06-15', '2026-06-18', 'M', 26, NULL, NULL),
    ('MNQ', '2026-09-14', '2026-09-18', 'U', 26, NULL, NULL),
    ('MES', '2026-09-14', '2026-09-18', 'U', 26, NULL, NULL),
    ('MNQ', '2026-12-14', '2026-12-18', 'Z', 26, NULL, NULL),
    ('MES', '2026-12-14', '2026-12-18', 'Z', 26, NULL, NULL),
    -- 2027
    ('MNQ', '2027-03-15', '2027-03-19', 'H', 27, NULL, NULL),
    ('MES', '2027-03-15', '2027-03-19', 'H', 27, NULL, NULL),
    ('MNQ', '2027-06-14', '2027-06-18', 'M', 27, NULL, NULL),
    ('MES', '2027-06-14', '2027-06-18', 'M', 27, NULL, NULL),
    ('MNQ', '2027-09-13', '2027-09-17', 'U', 27, NULL, NULL),
    ('MES', '2027-09-13', '2027-09-17', 'U', 27, NULL, NULL),
    ('MNQ', '2027-12-13', '2027-12-17', 'Z', 27, NULL, NULL),
    ('MES', '2027-12-13', '2027-12-17', 'Z', 27, NULL, NULL),
    -- 2028
    ('MNQ', '2028-03-13', '2028-03-17', 'H', 28, NULL, NULL),
    ('MES', '2028-03-13', '2028-03-17', 'H', 28, NULL, NULL),
    ('MNQ', '2028-06-12', '2028-06-16', 'M', 28, NULL, NULL),
    ('MES', '2028-06-12', '2028-06-16', 'M', 28, NULL, NULL),
    ('MNQ', '2028-09-11', '2028-09-15', 'U', 28, NULL, NULL),
    ('MES', '2028-09-11', '2028-09-15', 'U', 28, NULL, NULL),
    ('MNQ', '2028-12-11', '2028-12-15', 'Z', 28, NULL, NULL),
    ('MES', '2028-12-11', '2028-12-15', 'Z', 28, NULL, NULL);
