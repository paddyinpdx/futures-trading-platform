--
-- PostgreSQL database dump
--

-- ============================================================================
-- WARNING: DO NOT MODIFY THIS FILE!
-- ============================================================================
-- This is the BASE SCHEMA against which migrations are applied.
-- Migrations in db/migrations/ expect this exact schema as their starting point.
--
-- To change the schema:
--   1. Create a new migration file in db/migrations/ (e.g., 024_your_change.sql)
--   2. The migration will be applied on top of this base schema
--
-- If you modify this file, migrations may fail because they expect the
-- original column names, types, and structure.
--
-- After migrations are applied, db/schema.sql reflects the CURRENT state.
-- ============================================================================

\restrict 20ej4FUIBoNroh9IzrA4x7SOtwveRXQtcRYVcLgldYgS4SagwKNh2fRTqwb1cfd

-- Dumped from database version 16.11
-- Dumped by pg_dump version 16.11

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: alerts; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    source character varying(20),
    message text NOT NULL,
    direction character varying(10),
    price numeric(10,2),
    alert_type character varying(20) DEFAULT 'signal'::character varying NOT NULL,
    action character varying(20),
    action_reason text,
    indicator_version character varying(50),
    indicator_settings jsonb,
    raw_message text,
    confidence_id uuid
);


ALTER TABLE public.alerts OWNER TO keryx;

--
-- Name: TABLE alerts; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.alerts IS 'DEPRECATED: Legacy alerts table. New alerts go to trade_alerts or level_alerts.';


--
-- Name: COLUMN alerts.indicator_version; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.alerts.indicator_version IS 'Version of indicator that generated this signal (e.g., reversals_v1.2)';


--
-- Name: COLUMN alerts.indicator_settings; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.alerts.indicator_settings IS 'JSON object containing all indicator input parameters at time of signal generation';


--
-- Name: COLUMN alerts.confidence_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.alerts.confidence_id IS 'Reference to confidence record (replaces direct confidence storage)';


--
-- Name: conditions; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.conditions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    setup_direction character varying(20) NOT NULL,
    score numeric(4,1) NOT NULL,
    quality character varying(20) NOT NULL,
    momentum_state character varying(20),
    extension_state character varying(20),
    adx_exhausted boolean DEFAULT false,
    is_choppy boolean DEFAULT false,
    atr_percentile integer,
    raw_message text,
    CONSTRAINT check_quality CHECK (((quality)::text = ANY ((ARRAY['PRIME'::character varying, 'Developing'::character varying, 'Not Ready'::character varying])::text[]))),
    CONSTRAINT check_score CHECK (((score >= 1.0) AND (score <= 10.0))),
    CONSTRAINT check_setup_direction CHECK (((setup_direction)::text = ANY ((ARRAY['Fade Longs'::character varying, 'Fade Shorts'::character varying, 'Neutral'::character varying])::text[])))
);


ALTER TABLE public.conditions OWNER TO keryx;

--
-- Name: confidences; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.confidences (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    alert_id uuid NOT NULL,
    raw_score integer NOT NULL,
    qualified_score integer NOT NULL,
    qualification_details jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    qualification_trace jsonb,
    CONSTRAINT confidences_qualified_score_check CHECK ((qualified_score >= 0)),
    CONSTRAINT confidences_raw_score_check CHECK ((raw_score >= 0))
);


ALTER TABLE public.confidences OWNER TO keryx;

--
-- Name: TABLE confidences; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.confidences IS 'Stores raw and qualified confidence scores with full signal qualification details';


--
-- Name: COLUMN confidences.alert_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.confidences.alert_id IS 'References trade_alerts table (source signal for this qualification)';


--
-- Name: COLUMN confidences.raw_score; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.confidences.raw_score IS 'Original confidence score from indicator (0-100)';


--
-- Name: COLUMN confidences.qualified_score; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.confidences.qualified_score IS 'Confidence after signal qualification/enrichment (0-100)';


--
-- Name: COLUMN confidences.qualification_details; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.confidences.qualification_details IS 'Full qualification result including tags, support/resistance, skip reasons, etc.';


--
-- Name: COLUMN confidences.qualification_trace; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.confidences.qualification_trace IS 'Flowchart trace showing step-by-step qualification process (nodes, path, metadata)';


--
-- Name: daily_reports; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.daily_reports (
    id integer NOT NULL,
    report_date date NOT NULL,
    total_trades integer,
    wins integer,
    losses integer,
    win_rate numeric(5,2),
    total_pnl_pct numeric(10,2),
    total_pnl_dollars numeric(10,2),
    avg_win_pct numeric(10,2),
    avg_loss_pct numeric(10,2),
    profit_factor numeric(10,2),
    largest_win_pct numeric(10,2),
    largest_loss_pct numeric(10,2),
    generated_at timestamp with time zone DEFAULT now(),
    breakevens integer DEFAULT 0
);


ALTER TABLE public.daily_reports OWNER TO keryx;

--
-- Name: daily_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.daily_reports_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.daily_reports_id_seq OWNER TO keryx;

--
-- Name: daily_reports_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.daily_reports_id_seq OWNED BY public.daily_reports.id;


--
-- Name: gaps; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.gaps (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker character varying(20) NOT NULL,
    distance numeric(10,2) NOT NULL,
    direction character varying(10) NOT NULL,
    fill_price numeric(10,2) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    filled_at timestamp with time zone,
    raw_message text,
    CONSTRAINT check_direction CHECK (((direction)::text = ANY ((ARRAY['up'::character varying, 'down'::character varying])::text[])))
);


ALTER TABLE public.gaps OWNER TO keryx;

--
-- Name: level_alerts; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.level_alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(10) NOT NULL,
    source character varying(50) NOT NULL,
    level_name character varying(50) NOT NULL,
    level_price numeric(10,2) NOT NULL,
    current_price numeric(10,2) NOT NULL,
    distance numeric(10,2) NOT NULL,
    proximity_type character varying(20) NOT NULL,
    message text NOT NULL,
    icons character varying(10)
);


ALTER TABLE public.level_alerts OWNER TO keryx;

--
-- Name: TABLE level_alerts; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.level_alerts IS 'Informational alerts about price proximity to key levels';


--
-- Name: COLUMN level_alerts.source; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.level_alerts.source IS 'Source indicator: MA (Moving Averages), KDL (Key Daily Levels), MPL (Market Profile Levels), etc.';


--
-- Name: COLUMN level_alerts.distance; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.level_alerts.distance IS 'Distance from level in points (positive or negative)';


--
-- Name: COLUMN level_alerts.proximity_type; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.level_alerts.proximity_type IS 'Type of proximity: near (within threshold), cross (crossed level), above/below';


--
-- Name: levels; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.levels (
    id integer NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    name character varying(30) NOT NULL,
    price numeric(10,2) NOT NULL,
    source character varying(20),
    display_name character varying(100),
    raw_message text
);


ALTER TABLE public.levels OWNER TO keryx;

--
-- Name: levels_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.levels_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.levels_id_seq OWNER TO keryx;

--
-- Name: levels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.levels_id_seq OWNED BY public.levels.id;


--
-- Name: market_conditions; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.market_conditions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker character varying(10) NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    opinion_score numeric(5,2) NOT NULL,
    overextension numeric(5,2),
    momentum_state character varying(20),
    volatility_percentile integer,
    price_deviation numeric(5,2),
    volume_surge boolean DEFAULT false,
    price_structure character varying(20),
    time_multiplier numeric(3,2),
    session_progress integer,
    source character varying(50) DEFAULT 'conditions-0dte'::character varying,
    version character varying(20),
    CONSTRAINT check_momentum_state CHECK ((((momentum_state)::text = ANY ((ARRAY['BullAccel'::character varying, 'BullDecel'::character varying, 'BearAccel'::character varying, 'BearDecel'::character varying])::text[])) OR (momentum_state IS NULL))),
    CONSTRAINT check_opinion_score CHECK (((opinion_score >= 1.0) AND (opinion_score <= 10.0))),
    CONSTRAINT check_volatility_percentile CHECK (((volatility_percentile >= 0) AND (volatility_percentile <= 100)))
);


ALTER TABLE public.market_conditions OWNER TO keryx;

--
-- Name: option_quotes; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.option_quotes (
    id integer NOT NULL,
    "timestamp" timestamp with time zone NOT NULL,
    symbol character varying(50),
    option_type character varying(4) NOT NULL,
    strike numeric(10,2) NOT NULL,
    underlying_price numeric(10,2) NOT NULL,
    bid numeric(10,2),
    ask numeric(10,2),
    mid numeric(10,2),
    last numeric(10,2),
    delta numeric(10,4),
    gamma numeric(10,4),
    theta numeric(10,4),
    vega numeric(10,4),
    iv numeric(10,4),
    created_at timestamp with time zone DEFAULT now(),
    ticker character varying(20),
    volume integer,
    source character varying(20) DEFAULT 'schwab'::character varying
);


ALTER TABLE public.option_quotes OWNER TO keryx;

--
-- Name: COLUMN option_quotes.ticker; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.option_quotes.ticker IS 'Underlying ticker (SPX or SPY) for easier filtering';


--
-- Name: COLUMN option_quotes.volume; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.option_quotes.volume IS 'Option contract volume';


--
-- Name: COLUMN option_quotes.source; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.option_quotes.source IS 'Data source (schwab, thetadata, or simulated)';


--
-- Name: option_quotes_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.option_quotes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.option_quotes_id_seq OWNER TO keryx;

--
-- Name: option_quotes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.option_quotes_id_seq OWNED BY public.option_quotes.id;


--
-- Name: simulator_sessions; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.simulator_sessions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    start_time timestamp with time zone NOT NULL,
    end_time timestamp with time zone NOT NULL,
    speed numeric(4,1) DEFAULT 1.0 NOT NULL,
    status character varying(20) DEFAULT 'running'::character varying NOT NULL,
    current_replay_time timestamp with time zone,
    total_events integer,
    processed_events integer,
    metadata jsonb,
    error_message text
);


ALTER TABLE public.simulator_sessions OWNER TO keryx;

--
-- Name: TABLE simulator_sessions; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.simulator_sessions IS 'Historical simulator sessions for backtesting';


--
-- Name: trade_alerts; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trade_alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(10) NOT NULL,
    source character varying(50) NOT NULL,
    direction character varying(10) NOT NULL,
    confidence integer NOT NULL,
    price numeric(10,2) NOT NULL,
    confidence_id uuid,
    message text NOT NULL,
    icons character varying(10),
    traded boolean DEFAULT false
);


ALTER TABLE public.trade_alerts OWNER TO keryx;

--
-- Name: TABLE trade_alerts; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.trade_alerts IS 'Actionable trade signals from indicators (reversals, future strategies)';


--
-- Name: COLUMN trade_alerts.confidence; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alerts.confidence IS 'Raw confidence score before qualification';


--
-- Name: COLUMN trade_alerts.confidence_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alerts.confidence_id IS 'Links to signal qualification result in confidences table';


--
-- Name: COLUMN trade_alerts.traded; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alerts.traded IS 'Whether this alert triggered a trade (for tracking signal conversion)';


--
-- Name: trades; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trades (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    alert_id uuid,
    opened_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    direction character varying(10) NOT NULL,
    entry_price numeric(10,2) NOT NULL,
    option_type character varying(4) NOT NULL,
    strike numeric(10,2) NOT NULL,
    entry_option_price numeric(10,2) NOT NULL,
    entry_delta numeric(5,3),
    entry_time_value numeric(10,2),
    profit_target_pct numeric(5,2),
    stop_loss_pct numeric(5,2),
    closed_at timestamp with time zone,
    exit_price numeric(10,2),
    exit_option_price numeric(10,2),
    exit_reason character varying(20),
    underlying_pnl numeric(10,2),
    option_pnl_pct numeric(10,2),
    option_pnl_dollars numeric(10,2),
    status character varying(10) DEFAULT 'open'::character varying,
    breakeven_triggered boolean DEFAULT false,
    max_drawdown_pct numeric(10,2) DEFAULT 0,
    tags text DEFAULT ''::text,
    peak_pnl_pct numeric(10,2) DEFAULT 0,
    management_mode character varying(20),
    option_symbol character varying(50),
    entry_order_id character varying(50),
    exit_order_id character varying(50),
    is_live boolean DEFAULT false,
    price_source character varying(20) DEFAULT 'live'::character varying,
    schwab_account character varying(50) NOT NULL,
    config_snapshot jsonb,
    entry_iv numeric(6,3),
    entry_gamma numeric(8,5),
    exit_iv numeric(6,3),
    exit_gamma numeric(8,5),
    target_mode character varying(20) DEFAULT 'option_pct'::character varying,
    spx_profit_target numeric(10,2),
    spx_stop_loss numeric(10,2),
    breakeven_mode character varying(20) DEFAULT 'option_pct'::character varying,
    spx_breakeven_price numeric(10,2),
    confidence_id uuid,
    outcome character varying(20),
    outcome_pnl_pct numeric(10,2),
    outcome_reason text,
    max_favorable_pnl_pct numeric(10,2),
    max_adverse_pnl_pct numeric(10,2),
    entry_conditions_score numeric(5,2),
    entry_time_of_day character varying(20),
    entry_nearest_level_distance numeric(10,2),
    entry_gap_context jsonb,
    manual boolean DEFAULT false,
    entry_price_mode character varying(20) DEFAULT 'market'::character varying,
    limit_price numeric(10,2),
    stop_loss_option_price numeric(10,2),
    profit_target_option_price numeric(10,2),
    CONSTRAINT check_breakeven_mode CHECK (((breakeven_mode)::text = ANY ((ARRAY['option_pct'::character varying, 'spx_price'::character varying])::text[]))),
    CONSTRAINT check_entry_time_of_day CHECK ((((entry_time_of_day)::text = ANY ((ARRAY['opening_hour'::character varying, 'doldrums'::character varying, 'power_hour'::character varying, 'normal'::character varying, 'pre_post_market'::character varying])::text[])) OR (entry_time_of_day IS NULL))),
    CONSTRAINT check_outcome CHECK ((((outcome)::text = ANY ((ARRAY['hit_target'::character varying, 'stopped_out'::character varying, 'expired'::character varying, 'manual_close'::character varying, 'breakeven'::character varying])::text[])) OR (outcome IS NULL))),
    CONSTRAINT check_target_mode CHECK (((target_mode)::text = ANY ((ARRAY['option_pct'::character varying, 'spx_price'::character varying])::text[]))),
    CONSTRAINT trades_status_check CHECK (((status)::text = ANY ((ARRAY['open'::character varying, 'closed'::character varying, 'pending'::character varying])::text[])))
);


ALTER TABLE public.trades OWNER TO keryx;

--
-- Name: COLUMN trades.alert_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.alert_id IS 'References trade_alerts table (source signal for this trade)';


--
-- Name: COLUMN trades.profit_target_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.profit_target_pct IS 'Profit target percentage (nullable - use when not using option price or SPX price targets)';


--
-- Name: COLUMN trades.stop_loss_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.stop_loss_pct IS 'Stop loss percentage (nullable - use when not using option price or SPX price stops)';


--
-- Name: COLUMN trades.price_source; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.price_source IS 'Source of option pricing data: live (Schwab API) or simulated';


--
-- Name: COLUMN trades.schwab_account; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.schwab_account IS 'Account name (Demo/Brokerage/Roth IRA) used for this trade';


--
-- Name: COLUMN trades.config_snapshot; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.config_snapshot IS 'Snapshot of trading and enrichment config at trade open time';


--
-- Name: COLUMN trades.target_mode; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.target_mode IS 'Trade management mode: option_pct (legacy %) or spx_price (price levels)';


--
-- Name: COLUMN trades.spx_profit_target; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.spx_profit_target IS 'SPX price profit target (only when target_mode = spx_price)';


--
-- Name: COLUMN trades.spx_stop_loss; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.spx_stop_loss IS 'SPX price stop loss (only when target_mode = spx_price)';


--
-- Name: COLUMN trades.breakeven_mode; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.breakeven_mode IS 'Breakeven calculation mode: option_pct or spx_price';


--
-- Name: COLUMN trades.spx_breakeven_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.spx_breakeven_price IS 'SPX price for breakeven lock (only when breakeven_mode = spx_price)';


--
-- Name: COLUMN trades.confidence_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.confidence_id IS 'Reference to confidence record (replaces confidence and original_confidence columns)';


--
-- Name: COLUMN trades.outcome; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.outcome IS 'Trade outcome: hit_target, stopped_out, expired, manual_close, breakeven';


--
-- Name: COLUMN trades.outcome_pnl_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.outcome_pnl_pct IS 'Final P&L percentage at trade close';


--
-- Name: COLUMN trades.outcome_reason; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.outcome_reason IS 'Detailed explanation of why trade closed';


--
-- Name: COLUMN trades.max_favorable_pnl_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.max_favorable_pnl_pct IS 'Peak P&L percentage achieved during trade (how close to target)';


--
-- Name: COLUMN trades.max_adverse_pnl_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.max_adverse_pnl_pct IS 'Worst drawdown percentage during trade (how close to stop)';


--
-- Name: COLUMN trades.entry_conditions_score; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_conditions_score IS 'Market conditions opinion score (1-10) at trade entry';


--
-- Name: COLUMN trades.entry_time_of_day; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_time_of_day IS 'Time period classification: opening_hour, doldrums, power_hour, normal, pre_post_market';


--
-- Name: COLUMN trades.entry_nearest_level_distance; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_nearest_level_distance IS 'Distance in points to nearest support/resistance level at entry';


--
-- Name: COLUMN trades.entry_gap_context; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_gap_context IS 'Gap information at entry: {exists: bool, direction: str, distance: float, fill_price: float}';


--
-- Name: COLUMN trades.manual; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.manual IS 'True if trade was manually opened by user, false if triggered by alert';


--
-- Name: COLUMN trades.entry_price_mode; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_price_mode IS 'How order should be triggered: market (immediate), limit_spx (wait for SPX price), limit_option (wait for option price)';


--
-- Name: COLUMN trades.limit_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.limit_price IS 'For limit orders: the SPX or option price to wait for before opening';


--
-- Name: COLUMN trades.stop_loss_option_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.stop_loss_option_price IS 'Stop loss at specific option price (e.g., $6.20) - alternative to stop_loss_pct or spx_stop_loss';


--
-- Name: COLUMN trades.profit_target_option_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.profit_target_option_price IS 'Profit target at specific option price - alternative to profit_target_pct or spx_profit_target';


--
-- Name: underlying_prices; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.underlying_prices (
    id integer NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    price numeric(10,2) NOT NULL,
    timeframe character varying(10),
    source character varying(20) NOT NULL
);


ALTER TABLE public.underlying_prices OWNER TO keryx;

--
-- Name: TABLE underlying_prices; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.underlying_prices IS 'Real-time underlying price updates from TradingView alerts and Schwab API';


--
-- Name: COLUMN underlying_prices.ticker; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.underlying_prices.ticker IS 'Ticker symbol (MES1!, MNQ1!, SPX, etc.)';


--
-- Name: COLUMN underlying_prices.timeframe; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.underlying_prices.timeframe IS 'Chart timeframe from TradingView (e.g., 30S, 1m) or NULL for Schwab';


--
-- Name: COLUMN underlying_prices.source; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.underlying_prices.source IS 'Price source: TV (TradingView) or Schwab';


--
-- Name: underlying_prices_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.underlying_prices_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.underlying_prices_id_seq OWNER TO keryx;

--
-- Name: underlying_prices_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.underlying_prices_id_seq OWNED BY public.underlying_prices.id;


--
-- Name: zones; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.zones (
    id integer NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    name character varying(30) NOT NULL,
    top_price numeric(10,2) NOT NULL,
    bottom_price numeric(10,2) NOT NULL,
    invalidated_at timestamp with time zone,
    raw_message text
);


ALTER TABLE public.zones OWNER TO keryx;

--
-- Name: zones_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.zones_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.zones_id_seq OWNER TO keryx;

--
-- Name: zones_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.zones_id_seq OWNED BY public.zones.id;


--
-- Name: daily_reports id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.daily_reports ALTER COLUMN id SET DEFAULT nextval('public.daily_reports_id_seq'::regclass);


--
-- Name: levels id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.levels ALTER COLUMN id SET DEFAULT nextval('public.levels_id_seq'::regclass);


--
-- Name: option_quotes id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.option_quotes ALTER COLUMN id SET DEFAULT nextval('public.option_quotes_id_seq'::regclass);


--
-- Name: underlying_prices id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.underlying_prices ALTER COLUMN id SET DEFAULT nextval('public.underlying_prices_id_seq'::regclass);


--
-- Name: zones id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.zones ALTER COLUMN id SET DEFAULT nextval('public.zones_id_seq'::regclass);


--
-- Name: alerts alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.alerts
    ADD CONSTRAINT alerts_pkey PRIMARY KEY (id);


--
-- Name: conditions conditions_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.conditions
    ADD CONSTRAINT conditions_pkey PRIMARY KEY (id);


--
-- Name: confidences confidences_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.confidences
    ADD CONSTRAINT confidences_pkey PRIMARY KEY (id);


--
-- Name: daily_reports daily_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.daily_reports
    ADD CONSTRAINT daily_reports_pkey PRIMARY KEY (id);


--
-- Name: daily_reports daily_reports_report_date_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.daily_reports
    ADD CONSTRAINT daily_reports_report_date_key UNIQUE (report_date);


--
-- Name: gaps gaps_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.gaps
    ADD CONSTRAINT gaps_pkey PRIMARY KEY (id);


--
-- Name: level_alerts level_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.level_alerts
    ADD CONSTRAINT level_alerts_pkey PRIMARY KEY (id);


--
-- Name: levels levels_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.levels
    ADD CONSTRAINT levels_pkey PRIMARY KEY (id);


--
-- Name: market_conditions market_conditions_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.market_conditions
    ADD CONSTRAINT market_conditions_pkey PRIMARY KEY (id);


--
-- Name: option_quotes option_quotes_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.option_quotes
    ADD CONSTRAINT option_quotes_pkey PRIMARY KEY (id);


--
-- Name: simulator_sessions simulator_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.simulator_sessions
    ADD CONSTRAINT simulator_sessions_pkey PRIMARY KEY (id);


--
-- Name: trade_alerts trade_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_alerts
    ADD CONSTRAINT trade_alerts_pkey PRIMARY KEY (id);


--
-- Name: trades trades_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trades
    ADD CONSTRAINT trades_pkey PRIMARY KEY (id);


--
-- Name: underlying_prices underlying_prices_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.underlying_prices
    ADD CONSTRAINT underlying_prices_pkey PRIMARY KEY (id);


--
-- Name: underlying_prices underlying_prices_ticker_timestamp_unique; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.underlying_prices
    ADD CONSTRAINT underlying_prices_ticker_timestamp_unique UNIQUE (ticker, "timestamp", source);


--
-- Name: zones zones_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.zones
    ADD CONSTRAINT zones_pkey PRIMARY KEY (id);


--
-- Name: idx_alerts_confidence_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_alerts_confidence_id ON public.alerts USING btree (confidence_id);


--
-- Name: idx_alerts_csv_dedup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_alerts_csv_dedup ON public.alerts USING btree ("timestamp", ticker, indicator_version);


--
-- Name: idx_alerts_indicator_settings; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_alerts_indicator_settings ON public.alerts USING gin (indicator_settings) WHERE (indicator_settings IS NOT NULL);


--
-- Name: idx_alerts_indicator_version; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_alerts_indicator_version ON public.alerts USING btree (indicator_version, "timestamp" DESC);


--
-- Name: idx_alerts_raw_message; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_alerts_raw_message ON public.alerts USING gin (to_tsvector('english'::regconfig, raw_message));


--
-- Name: idx_alerts_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_alerts_time ON public.alerts USING btree (ticker, "timestamp" DESC);


--
-- Name: idx_alerts_type; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_alerts_type ON public.alerts USING btree (alert_type, "timestamp" DESC);


--
-- Name: idx_conditions_quality; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_conditions_quality ON public.conditions USING btree (quality, "timestamp" DESC);


--
-- Name: idx_conditions_score; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_conditions_score ON public.conditions USING btree (score DESC, "timestamp" DESC);


--
-- Name: idx_conditions_setup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_conditions_setup ON public.conditions USING btree (setup_direction, quality, "timestamp" DESC);


--
-- Name: idx_conditions_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_conditions_ticker_time ON public.conditions USING btree (ticker, "timestamp" DESC);


--
-- Name: idx_confidences_alert_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_confidences_alert_id ON public.confidences USING btree (alert_id);


--
-- Name: idx_confidences_created_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_confidences_created_at ON public.confidences USING btree (created_at DESC);


--
-- Name: idx_confidences_qualification_action; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_confidences_qualification_action ON public.confidences USING btree (((qualification_details ->> 'action'::text)));


--
-- Name: idx_confidences_scores; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_confidences_scores ON public.confidences USING btree (raw_score, qualified_score);


--
-- Name: idx_confidences_trace; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_confidences_trace ON public.confidences USING gin (qualification_trace);


--
-- Name: idx_gaps_active; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_gaps_active ON public.gaps USING btree (ticker, filled_at) WHERE (filled_at IS NULL);


--
-- Name: idx_gaps_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_gaps_ticker_time ON public.gaps USING btree (ticker, created_at DESC);


--
-- Name: idx_level_alerts_ticker_level; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_level_alerts_ticker_level ON public.level_alerts USING btree (ticker, level_name, created_at DESC);


--
-- Name: idx_level_alerts_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_level_alerts_ticker_time ON public.level_alerts USING btree (ticker, created_at DESC);


--
-- Name: idx_level_alerts_timestamp; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_level_alerts_timestamp ON public.level_alerts USING btree (created_at DESC);


--
-- Name: idx_levels_lookup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_levels_lookup ON public.levels USING btree (ticker, name, "timestamp" DESC);


--
-- Name: idx_levels_raw_message; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_levels_raw_message ON public.levels USING gin (to_tsvector('english'::regconfig, raw_message));


--
-- Name: idx_market_conditions_momentum; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_momentum ON public.market_conditions USING btree (momentum_state, "timestamp" DESC) WHERE (momentum_state IS NOT NULL);


--
-- Name: idx_market_conditions_opinion; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_opinion ON public.market_conditions USING btree (opinion_score DESC, "timestamp" DESC);


--
-- Name: idx_market_conditions_ticker_latest; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_ticker_latest ON public.market_conditions USING btree (ticker, id DESC);


--
-- Name: idx_market_conditions_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_ticker_time ON public.market_conditions USING btree (ticker, "timestamp" DESC);


--
-- Name: idx_option_quotes_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_option_quotes_unique ON public.option_quotes USING btree ("timestamp", symbol);


--
-- Name: INDEX idx_option_quotes_unique; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON INDEX public.idx_option_quotes_unique IS 'Unique constraint for idempotent bulk downloads';


--
-- Name: idx_quotes_strike_type; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_quotes_strike_type ON public.option_quotes USING btree (strike, option_type);


--
-- Name: idx_quotes_symbol; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_quotes_symbol ON public.option_quotes USING btree (symbol);


--
-- Name: idx_quotes_timestamp; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_quotes_timestamp ON public.option_quotes USING btree ("timestamp");


--
-- Name: idx_simulator_sessions_started; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_simulator_sessions_started ON public.simulator_sessions USING btree (started_at DESC);


--
-- Name: idx_simulator_sessions_status; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_simulator_sessions_status ON public.simulator_sessions USING btree (status);


--
-- Name: idx_trade_alerts_confidence; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_confidence ON public.trade_alerts USING btree (confidence_id);


--
-- Name: idx_trade_alerts_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_ticker_time ON public.trade_alerts USING btree (ticker, created_at DESC);


--
-- Name: idx_trade_alerts_timestamp; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_timestamp ON public.trade_alerts USING btree (created_at DESC);


--
-- Name: idx_trade_alerts_traded; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_traded ON public.trade_alerts USING btree (traded, created_at DESC);


--
-- Name: idx_trades_account; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_account ON public.trades USING btree (schwab_account, status);


--
-- Name: idx_trades_conditions_score; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_conditions_score ON public.trades USING btree (entry_conditions_score DESC) WHERE (entry_conditions_score IS NOT NULL);


--
-- Name: idx_trades_confidence_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_confidence_id ON public.trades USING btree (confidence_id);


--
-- Name: idx_trades_config_snapshot; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_config_snapshot ON public.trades USING gin (config_snapshot);


--
-- Name: idx_trades_gap_context; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_gap_context ON public.trades USING gin (entry_gap_context) WHERE (entry_gap_context IS NOT NULL);


--
-- Name: idx_trades_level_distance; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_level_distance ON public.trades USING btree (entry_nearest_level_distance) WHERE (entry_nearest_level_distance IS NOT NULL);


--
-- Name: idx_trades_open; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_open ON public.trades USING btree (status, ticker) WHERE ((status)::text = 'open'::text);


--
-- Name: idx_trades_outcome; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_outcome ON public.trades USING btree (outcome, closed_at DESC) WHERE (outcome IS NOT NULL);


--
-- Name: idx_trades_target_mode; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_target_mode ON public.trades USING btree (target_mode, status);


--
-- Name: idx_trades_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_time ON public.trades USING btree (opened_at DESC);


--
-- Name: idx_trades_time_of_day; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_time_of_day ON public.trades USING btree (entry_time_of_day, outcome) WHERE (entry_time_of_day IS NOT NULL);


--
-- Name: idx_underlying_prices_latest; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_underlying_prices_latest ON public.underlying_prices USING btree (ticker, source, "timestamp" DESC);


--
-- Name: idx_underlying_prices_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_underlying_prices_ticker_time ON public.underlying_prices USING btree (ticker, "timestamp" DESC);


--
-- Name: idx_zones_lookup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_zones_lookup ON public.zones USING btree (ticker, name, "timestamp" DESC);


--
-- Name: confidences confidences_alert_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.confidences
    ADD CONSTRAINT confidences_alert_id_fkey FOREIGN KEY (alert_id) REFERENCES public.trade_alerts(id) ON DELETE CASCADE;


--
-- Name: trade_alerts trade_alerts_confidence_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_alerts
    ADD CONSTRAINT trade_alerts_confidence_id_fkey FOREIGN KEY (confidence_id) REFERENCES public.confidences(id);


--
-- Name: trades trades_alert_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trades
    ADD CONSTRAINT trades_alert_id_fkey FOREIGN KEY (alert_id) REFERENCES public.trade_alerts(id) ON DELETE CASCADE;


--
-- Name: trades trades_confidence_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trades
    ADD CONSTRAINT trades_confidence_id_fkey FOREIGN KEY (confidence_id) REFERENCES public.confidences(id);


--
-- PostgreSQL database dump complete
--

\unrestrict 20ej4FUIBoNroh9IzrA4x7SOtwveRXQtcRYVcLgldYgS4SagwKNh2fRTqwb1cfd

