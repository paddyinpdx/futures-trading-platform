-- Keryx Trading Validation Schema
-- Automatically run on first container startup

-- Levels from indicators (KDLI, MPKL, etc.)
CREATE TABLE IF NOT EXISTS levels (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    name VARCHAR(30) NOT NULL,
    price DECIMAL(10,2) NOT NULL,
    source VARCHAR(20),
    display_name VARCHAR(100),
    raw_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_levels_lookup ON levels (ticker, name, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_levels_raw_message ON levels USING gin(to_tsvector('english', raw_message));

-- Zones (FVGs, order blocks, etc.)
CREATE TABLE IF NOT EXISTS zones (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    name VARCHAR(30) NOT NULL,
    top_price DECIMAL(10,2) NOT NULL,
    bottom_price DECIMAL(10,2) NOT NULL,
    invalidated_at TIMESTAMPTZ,
    raw_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_zones_lookup ON zones (ticker, name, timestamp DESC);

CREATE TABLE IF NOT EXISTS option_quotes (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL,
    symbol VARCHAR(50),
    option_type VARCHAR(4) NOT NULL,
    strike DECIMAL(10,2) NOT NULL,
    underlying_price DECIMAL(10,2) NOT NULL,
    bid DECIMAL(10,2),
    ask DECIMAL(10,2),
    mid DECIMAL(10,2),
    last DECIMAL(10,2),
    delta DECIMAL(10,4),
    gamma DECIMAL(10,4),
    theta DECIMAL(10,4),
    vega DECIMAL(10,4),
    iv DECIMAL(10,4),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_quotes_timestamp ON option_quotes(timestamp);
CREATE INDEX IF NOT EXISTS idx_quotes_strike_type ON option_quotes(strike, option_type);
CREATE INDEX IF NOT EXISTS idx_quotes_symbol ON option_quotes(symbol);

-- Raw alerts (everything received)
CREATE TABLE IF NOT EXISTS alerts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    source VARCHAR(20),
    message TEXT NOT NULL,
    direction VARCHAR(10),
    confidence INT,
    price DECIMAL(10,2),
    alert_type VARCHAR(20) NOT NULL DEFAULT 'signal',

    -- CSV ingestion support (added 2024-12-20)
    indicator_version VARCHAR(50),
    indicator_settings JSONB,

    -- Raw message tracking (added 2025-12-22)
    raw_message TEXT,

    -- Confidence tracking (added 2025-12-23)
    confidence_id UUID REFERENCES confidences(id)
);
CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts (ticker, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_raw_message ON alerts USING gin(to_tsvector('english', raw_message));
CREATE INDEX IF NOT EXISTS idx_alerts_type ON alerts (alert_type, timestamp DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_csv_dedup ON alerts (timestamp, ticker, indicator_version);
CREATE INDEX IF NOT EXISTS idx_alerts_indicator_version ON alerts (indicator_version, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_indicator_settings ON alerts USING GIN (indicator_settings) WHERE indicator_settings IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_alerts_confidence_id ON alerts(confidence_id);

-- Confidence tracking (raw and qualified scores with qualification details)
CREATE TABLE IF NOT EXISTS confidences (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id UUID NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    raw_score INT NOT NULL CHECK (raw_score >= 0),
    qualified_score INT NOT NULL CHECK (qualified_score >= 0),
    qualification_details JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_confidences_alert_id ON confidences(alert_id);
CREATE INDEX IF NOT EXISTS idx_confidences_scores ON confidences(raw_score, qualified_score);
CREATE INDEX IF NOT EXISTS idx_confidences_created_at ON confidences(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_confidences_qualification_action ON confidences((qualification_details->>'action'));

-- Theoretical trades
CREATE TABLE IF NOT EXISTS trades (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id UUID REFERENCES alerts(id),
    
    -- Entry
    opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    schwab_account VARCHAR(50) NOT NULL DEFAULT 'Demo',
    direction VARCHAR(10) NOT NULL,
    entry_price DECIMAL(10,2) NOT NULL,
    confidence INT,  -- Deprecated: use confidence_id instead
    original_confidence INT,
    confidence_id UUID REFERENCES confidences(id),

    max_drawdown_pct DECIMAL(10,2) DEFAULT 0,
    tags TEXT DEFAULT '',
    peak_pnl_pct DECIMAL(10,2) DEFAULT 0,
    management_mode VARCHAR(20),
    action VARCHAR(20),
    action_reason TEXT,

    -- Option simulation
    option_type VARCHAR(4) NOT NULL,
    strike DECIMAL(10,2) NOT NULL,
    entry_option_price DECIMAL(10,2) NOT NULL,
    entry_delta DECIMAL(5,3),
    entry_time_value DECIMAL(10,2),
    entry_iv DECIMAL(6,3),       -- Implied volatility at entry (e.g., 0.250 = 25%)
    entry_gamma DECIMAL(8,5),    -- Gamma at entry

    -- Live trading (Schwab API)
    option_symbol VARCHAR(50),
    entry_order_id VARCHAR(50),
    exit_order_id VARCHAR(50),
    is_live BOOLEAN DEFAULT false,
    price_source VARCHAR(20) DEFAULT 'simulated',

    -- Simulation mode support (new: 2024-12-20)
    simulation_session_id UUID DEFAULT NULL,
    is_simulation BOOLEAN DEFAULT false,

    -- Targets
    breakeven_triggered BOOLEAN NOT NULL DEFAULT false,
    profit_target_pct DECIMAL(5,2),
    stop_loss_pct DECIMAL(5,2) NOT NULL,

    -- SPX price-based targets (new: 2024-12-20)
    target_mode VARCHAR(20) DEFAULT 'option_pct',
    spx_profit_target DECIMAL(10,2),
    spx_stop_loss DECIMAL(10,2),
    breakeven_mode VARCHAR(20) DEFAULT 'option_pct',
    spx_breakeven_price DECIMAL(10,2),

    -- Constraints for mode validation
    CONSTRAINT check_target_mode CHECK (target_mode IN ('option_pct', 'spx_price')),
    CONSTRAINT check_breakeven_mode CHECK (breakeven_mode IN ('option_pct', 'spx_price')),

    -- Exit (filled when closed)
    closed_at TIMESTAMPTZ,
    exit_price DECIMAL(10,2),
    exit_option_price DECIMAL(10,2),
    exit_iv DECIMAL(6,3),        -- Implied volatility at exit
    exit_gamma DECIMAL(8,5),     -- Gamma at exit
    exit_reason VARCHAR(20),

    -- Results
    underlying_pnl DECIMAL(10,2),
    option_pnl_pct DECIMAL(10,2),
    option_pnl_dollars DECIMAL(10,2),

    -- Status
    status VARCHAR(10) DEFAULT 'open',

    -- Config snapshot (audit trail)
    config_snapshot JSONB,

    -- Outcome tracking (Migration 009)
    outcome VARCHAR(20),
    outcome_pnl_pct DECIMAL(10,2),
    outcome_reason TEXT,
    max_favorable_pnl_pct DECIMAL(10,2),
    max_adverse_pnl_pct DECIMAL(10,2),

    -- Entry context for analysis (Migration 009)
    entry_conditions_score DECIMAL(5,2),
    entry_time_of_day VARCHAR(20),
    entry_nearest_level_distance DECIMAL(10,2),
    entry_gap_context JSONB,

    -- Constraints
    CONSTRAINT check_outcome CHECK (outcome IN ('hit_target', 'stopped_out', 'expired', 'manual_close', 'breakeven') OR outcome IS NULL),
    CONSTRAINT check_entry_time_of_day CHECK (entry_time_of_day IN ('opening_hour', 'doldrums', 'power_hour', 'normal', 'pre_post_market') OR entry_time_of_day IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_trades_open ON trades (status, ticker) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_trades_time ON trades (opened_at DESC);
CREATE INDEX IF NOT EXISTS idx_trades_account ON trades (schwab_account, status);
CREATE INDEX IF NOT EXISTS idx_trades_target_mode ON trades (target_mode, status);
CREATE INDEX IF NOT EXISTS idx_trades_config_snapshot ON trades USING GIN (config_snapshot);
CREATE INDEX IF NOT EXISTS idx_trades_simulation_session ON trades (simulation_session_id);
CREATE INDEX IF NOT EXISTS idx_trades_real ON trades (is_simulation) WHERE is_simulation = FALSE;
CREATE INDEX IF NOT EXISTS idx_trades_confidence_id ON trades(confidence_id);
-- Outcome tracking indexes (Migration 009)
CREATE INDEX IF NOT EXISTS idx_trades_outcome ON trades(outcome, closed_at DESC) WHERE outcome IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_conditions_score ON trades(entry_conditions_score DESC) WHERE entry_conditions_score IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_time_of_day ON trades(entry_time_of_day, outcome) WHERE entry_time_of_day IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_level_distance ON trades(entry_nearest_level_distance) WHERE entry_nearest_level_distance IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_gap_context ON trades USING GIN(entry_gap_context) WHERE entry_gap_context IS NOT NULL;

-- Simulation sessions
CREATE TABLE IF NOT EXISTS simulation_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,

    -- Replay time range
    start_time TIMESTAMPTZ NOT NULL,
    end_time TIMESTAMPTZ NOT NULL,

    -- Playback settings
    speed DECIMAL(4,1) NOT NULL DEFAULT 1.0,

    -- Session state
    status VARCHAR(20) NOT NULL DEFAULT 'running',
    current_replay_time TIMESTAMPTZ,

    -- Progress tracking
    total_events INT,
    processed_events INT,

    -- Metadata
    metadata JSONB,
    error_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_simulation_sessions_status ON simulation_sessions(status);
CREATE INDEX IF NOT EXISTS idx_simulation_sessions_started ON simulation_sessions(started_at DESC);

-- Daily summaries
CREATE TABLE IF NOT EXISTS daily_reports (
    id SERIAL PRIMARY KEY,
    report_date DATE NOT NULL UNIQUE,
    total_trades INT,
    wins INT,
    losses INT,
    breakevens INTEGER DEFAULT 0,
    win_rate DECIMAL(5,2),
    total_pnl_pct DECIMAL(10,2),
    total_pnl_dollars DECIMAL(10,2),
    avg_win_pct DECIMAL(10,2),
    avg_loss_pct DECIMAL(10,2),
    profit_factor DECIMAL(10,2),
    largest_win_pct DECIMAL(10,2),
    largest_loss_pct DECIMAL(10,2),
    generated_at TIMESTAMPTZ DEFAULT NOW()
);


-- Gaps table - tracks price gaps at market open
CREATE TABLE IF NOT EXISTS gaps (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker VARCHAR(20) NOT NULL,
    distance DECIMAL(10,2) NOT NULL,  -- Gap size in points (always positive)
    direction VARCHAR(10) NOT NULL,    -- 'up' or 'down'
    fill_price DECIMAL(10,2) NOT NULL, -- Price where gap will be filled
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    filled_at TIMESTAMPTZ,  -- NULL if gap hasn't filled yet
    raw_message TEXT,
    CONSTRAINT check_direction CHECK (direction IN ('up', 'down'))
);

CREATE INDEX idx_gaps_active ON gaps(ticker, filled_at) WHERE filled_at IS NULL;
CREATE INDEX idx_gaps_ticker_time ON gaps(ticker, created_at DESC);

-- Conditions table - tracks reversal setup conditions
CREATE TABLE IF NOT EXISTS conditions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    setup_direction VARCHAR(20) NOT NULL,  -- 'Fade Longs' or 'Fade Shorts'
    score DECIMAL(4,1) NOT NULL,           -- 1.0 to 10.0
    quality VARCHAR(20) NOT NULL,           -- 'PRIME', 'Developing', 'Not Ready'
    momentum_state VARCHAR(20),             -- 'Bull Accel', 'Bull Decel', etc.
    extension_state VARCHAR(20),            -- 'ExtremeBull', 'Bullish', 'Normal', etc.
    adx_exhausted BOOLEAN DEFAULT false,
    is_choppy BOOLEAN DEFAULT false,
    atr_percentile INT,                     -- 0-100
    raw_message TEXT,

    CONSTRAINT check_setup_direction CHECK (setup_direction IN ('Fade Longs', 'Fade Shorts', 'Neutral')),
    CONSTRAINT check_quality CHECK (quality IN ('PRIME', 'Developing', 'Not Ready')),
    CONSTRAINT check_score CHECK (score >= 1.0 AND score <= 10.0)
);

CREATE INDEX IF NOT EXISTS idx_conditions_ticker_time ON conditions (ticker, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_conditions_quality ON conditions (quality, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_conditions_score ON conditions (score DESC, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_conditions_setup ON conditions (setup_direction, quality, timestamp DESC);

-- Market Conditions table (Migration 010)
CREATE TABLE IF NOT EXISTS market_conditions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker VARCHAR(10) NOT NULL,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Opinion (indicator's composite assessment)
    opinion_score DECIMAL(5,2) NOT NULL,
    CONSTRAINT check_opinion_score CHECK (opinion_score >= 1.0 AND opinion_score <= 10.0),

    -- Raw measurements from indicator
    overextension DECIMAL(5,2),
    momentum_state VARCHAR(20),
    volatility_percentile INTEGER,
    CONSTRAINT check_volatility_percentile CHECK (volatility_percentile >= 0 AND volatility_percentile <= 100),
    CONSTRAINT check_momentum_state CHECK (momentum_state IN ('BullAccel', 'BullDecel', 'BearAccel', 'BearDecel') OR momentum_state IS NULL),
    price_deviation DECIMAL(5,2),

    -- Additional 0DTE metrics
    volume_surge BOOLEAN DEFAULT false,
    price_structure VARCHAR(20),
    time_multiplier DECIMAL(3,2),
    session_progress INTEGER,

    -- Source tracking
    source VARCHAR(50) DEFAULT 'conditions-0dte',
    version VARCHAR(20)
);

CREATE INDEX IF NOT EXISTS idx_market_conditions_ticker_time ON market_conditions (ticker, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_market_conditions_opinion ON market_conditions (opinion_score DESC, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_market_conditions_momentum ON market_conditions (momentum_state, timestamp DESC) WHERE momentum_state IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_market_conditions_ticker_latest ON market_conditions (ticker, id DESC);

-- Underlying Prices table (Migration 011)
CREATE TABLE IF NOT EXISTS underlying_prices (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    ticker VARCHAR(20) NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    timeframe VARCHAR(10),
    source VARCHAR(20) NOT NULL,
    CONSTRAINT underlying_prices_ticker_timestamp_unique UNIQUE (ticker, timestamp, source)
);

CREATE INDEX IF NOT EXISTS idx_underlying_prices_ticker_time ON underlying_prices (ticker, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_underlying_prices_latest ON underlying_prices (ticker, source, timestamp DESC);

-- Confirm initialization
DO $$
BEGIN
    RAISE NOTICE 'Keryx database initialized successfully';
END $$;