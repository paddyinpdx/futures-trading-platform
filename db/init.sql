--
-- PostgreSQL database dump
--

\restrict e1dasVIEvXhX497jbK8QYaPE8SzIN41mX95eD07twCFuPO8sQcU5y4ddKazoU2I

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

--
-- Name: update_updated_at_column(); Type: FUNCTION; Schema: public; Owner: keryx
--

CREATE FUNCTION public.update_updated_at_column() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;


ALTER FUNCTION public.update_updated_at_column() OWNER TO keryx;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: active_profiles; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.active_profiles (
    profile_type character varying(10) NOT NULL,
    profile_name character varying(100) NOT NULL,
    updated_at timestamp with time zone DEFAULT now(),
    CONSTRAINT check_active_profile_type CHECK (((profile_type)::text = ANY ((ARRAY['base'::character varying, 'long'::character varying, 'short'::character varying])::text[])))
);


ALTER TABLE public.active_profiles OWNER TO keryx;

--
-- Name: TABLE active_profiles; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.active_profiles IS 'Tracks which profile is active for each type (base, long, short). System maintains 3 active profiles simultaneously.';


--
-- Name: backtest_runs; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.backtest_runs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    name character varying(200),
    profile_name character varying(100),
    config_snapshot jsonb NOT NULL,
    date_range_start date NOT NULL,
    date_range_end date NOT NULL,
    ticker character varying(20) DEFAULT 'SPX'::character varying,
    instrument_type character varying(20) DEFAULT 'option'::character varying,
    quantity integer DEFAULT 1,
    status character varying(20) DEFAULT 'running'::character varying,
    started_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone,
    error_message text,
    results jsonb,
    CONSTRAINT check_backtest_instrument_type CHECK (((instrument_type)::text = ANY ((ARRAY['option'::character varying, 'stock'::character varying, 'future'::character varying])::text[]))),
    CONSTRAINT check_backtest_status CHECK (((status)::text = ANY ((ARRAY['running'::character varying, 'completed'::character varying, 'failed'::character varying, 'cancelled'::character varying])::text[])))
);


ALTER TABLE public.backtest_runs OWNER TO keryx;

--
-- Name: TABLE backtest_runs; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.backtest_runs IS 'Historical backtest runs with configuration snapshots and results';


--
-- Name: COLUMN backtest_runs.name; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.name IS 'Optional user-friendly name for this run';


--
-- Name: COLUMN backtest_runs.profile_name; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.profile_name IS 'Reference to trading profile used (NULL if custom settings)';


--
-- Name: COLUMN backtest_runs.config_snapshot; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.config_snapshot IS 'Full configuration used for this run (preserved even if profile changes)';


--
-- Name: COLUMN backtest_runs.date_range_start; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.date_range_start IS 'First date of backtest period';


--
-- Name: COLUMN backtest_runs.date_range_end; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.date_range_end IS 'Last date of backtest period';


--
-- Name: COLUMN backtest_runs.ticker; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.ticker IS 'Ticker symbol (SPX, SPY, MES1, etc.)';


--
-- Name: COLUMN backtest_runs.instrument_type; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.instrument_type IS 'Type of instrument traded (option, stock, future)';


--
-- Name: COLUMN backtest_runs.quantity; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.quantity IS 'Number of contracts/shares per trade';


--
-- Name: COLUMN backtest_runs.status; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.status IS 'Run status: running, completed, failed, cancelled';


--
-- Name: COLUMN backtest_runs.results; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.results IS 'JSONB containing metrics, analysis, and statistics';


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
    tv_alert_message text,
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
    tv_alert_message text NOT NULL,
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
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    name character varying(30) NOT NULL,
    price numeric(10,2) NOT NULL,
    source character varying(20),
    display_name character varying(100),
    tv_alert_message text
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
    created_at timestamp with time zone DEFAULT now() NOT NULL,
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
    tv_alert_message text,
    CONSTRAINT check_momentum_state CHECK ((((momentum_state)::text = ANY ((ARRAY['BullAccel'::character varying, 'BullDecel'::character varying, 'BearAccel'::character varying, 'BearDecel'::character varying])::text[])) OR (momentum_state IS NULL))),
    CONSTRAINT check_opinion_score CHECK (((opinion_score >= 1.0) AND (opinion_score <= 10.0))),
    CONSTRAINT check_volatility_percentile CHECK (((volatility_percentile >= 0) AND (volatility_percentile <= 100)))
);


ALTER TABLE public.market_conditions OWNER TO keryx;

--
-- Name: COLUMN market_conditions.tv_alert_message; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.market_conditions.tv_alert_message IS 'Original TradingView alert message for debugging/traceability';


--
-- Name: option_quotes; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.option_quotes (
    id integer NOT NULL,
    quote_time timestamp with time zone NOT NULL,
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
    source character varying(20) DEFAULT 'schwab'::character varying,
    CONSTRAINT option_type_format CHECK (((option_type)::text = ANY ((ARRAY['c'::character varying, 'p'::character varying])::text[])))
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
-- Name: trade_alert_qualifications; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trade_alert_qualifications (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    trade_alert_id uuid NOT NULL,
    raw_score integer NOT NULL,
    qualified_score integer NOT NULL,
    qualification_details jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    qualification_trace jsonb,
    backtest_run_id uuid,
    trade_skip_reason character varying(100),
    CONSTRAINT trade_alert_confidences_qualified_score_check CHECK ((qualified_score >= 0)),
    CONSTRAINT trade_alert_confidences_raw_score_check CHECK ((raw_score >= 0))
);


ALTER TABLE public.trade_alert_qualifications OWNER TO keryx;

--
-- Name: TABLE trade_alert_qualifications; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.trade_alert_qualifications IS 'Stores qualification results for trade alerts including raw score, qualified score, and full qualification trace. Each backtest run creates its own qualification records (isolated by backtest_run_id).';


--
-- Name: COLUMN trade_alert_qualifications.trade_alert_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alert_qualifications.trade_alert_id IS 'References trade_alerts table (source alert for this qualification)';


--
-- Name: COLUMN trade_alert_qualifications.raw_score; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alert_qualifications.raw_score IS 'Original confidence score from TradingView indicator (0-100)';


--
-- Name: COLUMN trade_alert_qualifications.qualified_score; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alert_qualifications.qualified_score IS 'Confidence after signal qualification/enrichment (0-100) - used for trade decisions';


--
-- Name: COLUMN trade_alert_qualifications.qualification_details; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alert_qualifications.qualification_details IS 'Full qualification result including tags, support/resistance, skip reasons, etc.';


--
-- Name: COLUMN trade_alert_qualifications.qualification_trace; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alert_qualifications.qualification_trace IS 'Flowchart trace showing step-by-step qualification process (nodes, path, metadata)';


--
-- Name: COLUMN trade_alert_qualifications.backtest_run_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alert_qualifications.backtest_run_id IS 'Reference to backtest run that created this qualification (NULL for live trading)';


--
-- Name: COLUMN trade_alert_qualifications.trade_skip_reason; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alert_qualifications.trade_skip_reason IS 'If qualified but blocked from trading (e.g., max_trades_3_reached), stores the reason';


--
-- Name: trade_alerts; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trade_alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(10) NOT NULL,
    source character varying(50) NOT NULL,
    direction character varying(10) NOT NULL,
    price numeric(10,2) NOT NULL,
    tv_alert_message text NOT NULL,
    icons character varying(10)
);


ALTER TABLE public.trade_alerts OWNER TO keryx;

--
-- Name: TABLE trade_alerts; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.trade_alerts IS 'Actionable trade signals from indicators (reversals, future strategies)';


--
-- Name: trades; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trades (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    opened_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    direction character varying(10) NOT NULL,
    entry_price numeric(10,2) NOT NULL,
    option_type character varying(4),
    strike numeric(10,2),
    entry_option_price numeric(10,2),
    entry_delta numeric(5,3),
    entry_time_value numeric(10,2),
    profit_target_pct numeric(5,2),
    stop_loss_pct numeric(5,2),
    closed_at timestamp with time zone,
    exit_price numeric(10,2),
    exit_option_price numeric(10,2),
    exit_reason character varying(20),
    underlying_pnl numeric(10,2),
    pnl_pct numeric(10,2),
    pnl_dollars numeric(10,2),
    status character varying(10) DEFAULT 'open'::character varying,
    breakeven_triggered boolean DEFAULT false,
    max_drawdown_pct numeric(10,2) DEFAULT 0,
    tags text DEFAULT ''::text,
    peak_pnl_pct numeric(10,2) DEFAULT 0,
    management_mode character varying(20),
    option_symbol character varying(50),
    entry_order_id character varying(50),
    exit_order_id character varying(50),
    live boolean DEFAULT false,
    price_source character varying(20) DEFAULT 'live'::character varying,
    trading_account character varying(50) NOT NULL,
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
    trade_alert_qualification_id uuid,
    manual boolean DEFAULT false,
    entry_price_mode character varying(20) DEFAULT 'market'::character varying,
    limit_price numeric(10,2),
    stop_loss_option_price numeric(10,2),
    profit_target_option_price numeric(10,2),
    entry_quote_source jsonb,
    exit_quote_source jsonb,
    ema_reclaimed boolean DEFAULT false,
    ema_reclaim_start timestamp with time zone,
    instrument_type character varying(20) DEFAULT 'option'::character varying NOT NULL,
    contract_multiplier integer DEFAULT 100,
    backtest_run_id uuid,
    approval_required boolean DEFAULT false NOT NULL,
    exit_settings jsonb,
    quantity integer DEFAULT 1 NOT NULL,
    CONSTRAINT check_breakeven_mode CHECK (((breakeven_mode)::text = ANY ((ARRAY['option_pct'::character varying, 'spx_price'::character varying])::text[]))),
    CONSTRAINT check_direction CHECK (((direction)::text = ANY ((ARRAY['bullish'::character varying, 'bearish'::character varying])::text[]))),
    CONSTRAINT check_instrument_type CHECK (((instrument_type)::text = ANY ((ARRAY['option'::character varying, 'stock'::character varying, 'future'::character varying])::text[]))),
    CONSTRAINT check_option_fields_for_options CHECK (((((instrument_type)::text = 'option'::text) AND ((status)::text <> 'pending'::text) AND ((exit_reason)::text IS DISTINCT FROM 'cancelled'::text) AND (option_type IS NOT NULL) AND (strike IS NOT NULL) AND (entry_option_price IS NOT NULL)) OR ((instrument_type)::text <> 'option'::text) OR ((status)::text = 'pending'::text) OR ((exit_reason)::text = 'cancelled'::text))),
    CONSTRAINT check_target_mode CHECK (((target_mode)::text = ANY ((ARRAY['option_pct'::character varying, 'spx_price'::character varying, 'price_pct'::character varying])::text[]))),
    CONSTRAINT trades_status_check CHECK (((status)::text = ANY ((ARRAY['open'::character varying, 'closed'::character varying, 'pending'::character varying])::text[])))
);


ALTER TABLE public.trades OWNER TO keryx;

--
-- Name: COLUMN trades.id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.id IS 'Primary key';


--
-- Name: COLUMN trades.opened_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.opened_at IS '[Entry] Timestamp when trade was opened';


--
-- Name: COLUMN trades.ticker; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.ticker IS '[Setup] Underlying symbol (SPX, SPY)';


--
-- Name: COLUMN trades.direction; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.direction IS 'Market direction: bullish (expecting price up) or bearish (expecting price down). For options: bullish=call, bearish=put.';


--
-- Name: COLUMN trades.entry_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_price IS '[Entry] SPX/underlying price at entry';


--
-- Name: COLUMN trades.option_type; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.option_type IS '[Setup] Option type: call or put';


--
-- Name: COLUMN trades.strike; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.strike IS '[Setup] Option strike price';


--
-- Name: COLUMN trades.entry_option_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_option_price IS '[Entry] Option price paid at entry';


--
-- Name: COLUMN trades.entry_delta; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_delta IS '[Entry] Option delta at entry';


--
-- Name: COLUMN trades.entry_time_value; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_time_value IS '[Entry] Time value component at entry';


--
-- Name: COLUMN trades.profit_target_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.profit_target_pct IS '[Exit Config] Profit target as option % gain';


--
-- Name: COLUMN trades.stop_loss_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.stop_loss_pct IS '[Exit Config] Stop loss as option % loss';


--
-- Name: COLUMN trades.closed_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.closed_at IS '[Exit] Timestamp when trade was closed';


--
-- Name: COLUMN trades.exit_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_price IS '[Exit] SPX/underlying price at exit';


--
-- Name: COLUMN trades.exit_option_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_option_price IS '[Exit] Option price received at exit';


--
-- Name: COLUMN trades.exit_reason; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_reason IS '[Exit] Why trade closed: target, stop, manual, time_decay, etc.';


--
-- Name: COLUMN trades.underlying_pnl; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.underlying_pnl IS '[Performance] P&L in underlying points';


--
-- Name: COLUMN trades.pnl_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.pnl_pct IS '[Performance] P&L as percentage';


--
-- Name: COLUMN trades.pnl_dollars; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.pnl_dollars IS '[Performance] P&L in dollars';


--
-- Name: COLUMN trades.status; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.status IS '[Performance] Trade status: open, closed, pending';


--
-- Name: COLUMN trades.breakeven_triggered; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.breakeven_triggered IS '[Performance] Whether breakeven stop was activated';


--
-- Name: COLUMN trades.max_drawdown_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.max_drawdown_pct IS '[Performance] Largest drawdown % during trade';


--
-- Name: COLUMN trades.tags; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.tags IS '[Identity] Comma-separated tags from signal qualification';


--
-- Name: COLUMN trades.peak_pnl_pct; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.peak_pnl_pct IS '[Performance] Highest P&L % reached during trade';


--
-- Name: COLUMN trades.management_mode; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.management_mode IS '[Exit Config] Trade management mode: scalper, runner, aggressive, etc.';


--
-- Name: COLUMN trades.option_symbol; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.option_symbol IS '[Setup] Full OCC option symbol';


--
-- Name: COLUMN trades.entry_order_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_order_id IS '[Entry] Schwab order ID for live entry orders';


--
-- Name: COLUMN trades.exit_order_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_order_id IS '[Exit] Schwab order ID for live exit orders';


--
-- Name: COLUMN trades.live; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.live IS '[Execution] True if real orders placed, false if simulated';


--
-- Name: COLUMN trades.price_source; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.price_source IS '[Execution] Option price source: live (Schwab) or simulated';


--
-- Name: COLUMN trades.trading_account; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.trading_account IS '[Identity] Account context: Brokerage, Roth IRA, Backtest, etc.';


--
-- Name: COLUMN trades.config_snapshot; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.config_snapshot IS '[Identity] Trading config snapshot at trade open time';


--
-- Name: COLUMN trades.entry_iv; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_iv IS '[Entry] Implied volatility at entry';


--
-- Name: COLUMN trades.entry_gamma; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_gamma IS '[Entry] Option gamma at entry';


--
-- Name: COLUMN trades.exit_iv; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_iv IS '[Exit] Implied volatility at exit';


--
-- Name: COLUMN trades.exit_gamma; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_gamma IS '[Exit] Option gamma at exit';


--
-- Name: COLUMN trades.target_mode; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.target_mode IS '[Exit Config] Target calculation: option_pct or spx_price';


--
-- Name: COLUMN trades.spx_profit_target; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.spx_profit_target IS '[Exit Config] SPX price profit target';


--
-- Name: COLUMN trades.spx_stop_loss; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.spx_stop_loss IS '[Exit Config] SPX price stop loss';


--
-- Name: COLUMN trades.breakeven_mode; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.breakeven_mode IS '[Exit Config] Breakeven mode: option_pct or spx_price';


--
-- Name: COLUMN trades.spx_breakeven_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.spx_breakeven_price IS '[Exit Config] SPX price for breakeven lock';


--
-- Name: COLUMN trades.trade_alert_qualification_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.trade_alert_qualification_id IS '[Identity] FK to trade_alert_qualifications - NULL for manual trades';


--
-- Name: COLUMN trades.manual; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.manual IS '[Identity] True if manually opened by user, false if triggered by alert';


--
-- Name: COLUMN trades.entry_price_mode; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_price_mode IS '[Entry] Order type: market, limit_spx, limit_option';


--
-- Name: COLUMN trades.limit_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.limit_price IS '[Entry] Limit price for pending orders';


--
-- Name: COLUMN trades.stop_loss_option_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.stop_loss_option_price IS '[Exit Config] Stop loss at specific option price';


--
-- Name: COLUMN trades.profit_target_option_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.profit_target_option_price IS '[Exit Config] Profit target at specific option price';


--
-- Name: COLUMN trades.entry_quote_source; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.entry_quote_source IS 'Metadata about entry quote source (price, Greeks, IV sources and fallback chain)';


--
-- Name: COLUMN trades.exit_quote_source; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_quote_source IS 'Metadata about exit quote source (price, Greeks, IV sources and fallback chain)';


--
-- Name: COLUMN trades.ema_reclaimed; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.ema_reclaimed IS 'True once price held on favorable side of EMA for reclaim_minutes';


--
-- Name: COLUMN trades.ema_reclaim_start; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.ema_reclaim_start IS 'When price first crossed to favorable side of EMA (NULL if not yet crossed)';


--
-- Name: COLUMN trades.instrument_type; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.instrument_type IS '[Setup] Instrument type: option, stock, or future';


--
-- Name: COLUMN trades.contract_multiplier; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.contract_multiplier IS '[Setup] Contract multiplier for P&L (options=100, MES=5, MNQ=2)';


--
-- Name: COLUMN trades.backtest_run_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.backtest_run_id IS 'Reference to backtest run that generated this trade (NULL for live trades)';


--
-- Name: COLUMN trades.approval_required; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.approval_required IS 'True when pending order was created due to profile auto-trade restrictions';


--
-- Name: COLUMN trades.exit_settings; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.exit_settings IS 'Condition-based exit configuration: {take_profit: ExitCondition, stop_loss: ExitCondition, breakeven_trigger: ExitCondition}. Replaces legacy percentage-based exits.';


--
-- Name: COLUMN trades.quantity; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trades.quantity IS '[Setup] Number of contracts/shares in this trade';


--
-- Name: CONSTRAINT check_option_fields_for_options ON trades; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON CONSTRAINT check_option_fields_for_options ON public.trades IS 'Option fields (option_type, strike, entry_option_price) required for options except pending or cancelled orders';


--
-- Name: trading_profiles; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trading_profiles (
    name character varying(100) NOT NULL,
    settings jsonb NOT NULL,
    is_active boolean DEFAULT false,
    is_system boolean DEFAULT false,
    description text,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    profile_type character varying(10) DEFAULT 'base'::character varying NOT NULL,
    CONSTRAINT check_profile_type CHECK (((profile_type)::text = ANY ((ARRAY['base'::character varying, 'long'::character varying, 'short'::character varying])::text[])))
);


ALTER TABLE public.trading_profiles OWNER TO keryx;

--
-- Name: TABLE trading_profiles; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.trading_profiles IS 'Trading profiles containing complete configuration: position (what to trade), entry (qualification + restrictions), exit (long/short exit settings). Only one profile can be active at a time (is_active=true).';


--
-- Name: COLUMN trading_profiles.name; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trading_profiles.name IS 'Profile name (primary key), e.g., DEFAULT, Aggressive, Conservative';


--
-- Name: COLUMN trading_profiles.settings; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trading_profiles.settings IS 'JSONB containing qualification and management settings';


--
-- Name: COLUMN trading_profiles.is_active; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trading_profiles.is_active IS 'Whether this profile is currently active for live trading (only one can be true)';


--
-- Name: COLUMN trading_profiles.is_system; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trading_profiles.is_system IS 'System profiles (like DEFAULT) cannot be modified or deleted';


--
-- Name: COLUMN trading_profiles.description; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trading_profiles.description IS 'Optional description of this profile';


--
-- Name: COLUMN trading_profiles.profile_type; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trading_profiles.profile_type IS '[DEPRECATED] No longer used. Kept for backward compatibility.';


--
-- Name: underlying_prices; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.underlying_prices (
    id integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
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
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    name character varying(30) NOT NULL,
    top_price numeric(10,2) NOT NULL,
    bottom_price numeric(10,2) NOT NULL,
    invalidated_at timestamp with time zone,
    tv_alert_message text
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
-- Name: active_profiles active_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.active_profiles
    ADD CONSTRAINT active_profiles_pkey PRIMARY KEY (profile_type);


--
-- Name: backtest_runs backtest_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.backtest_runs
    ADD CONSTRAINT backtest_runs_pkey PRIMARY KEY (id);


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
-- Name: trade_alert_qualifications trade_alert_confidences_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_alert_qualifications
    ADD CONSTRAINT trade_alert_confidences_pkey PRIMARY KEY (id);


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
-- Name: trading_profiles trading_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trading_profiles
    ADD CONSTRAINT trading_profiles_pkey PRIMARY KEY (name);


--
-- Name: underlying_prices underlying_prices_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.underlying_prices
    ADD CONSTRAINT underlying_prices_pkey PRIMARY KEY (id);


--
-- Name: underlying_prices underlying_prices_ticker_created_at_unique; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.underlying_prices
    ADD CONSTRAINT underlying_prices_ticker_created_at_unique UNIQUE (ticker, created_at, source);


--
-- Name: zones zones_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.zones
    ADD CONSTRAINT zones_pkey PRIMARY KEY (id);


--
-- Name: idx_backtest_runs_profile; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_backtest_runs_profile ON public.backtest_runs USING btree (profile_name);


--
-- Name: idx_backtest_runs_started_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_backtest_runs_started_at ON public.backtest_runs USING btree (started_at DESC);


--
-- Name: idx_backtest_runs_status; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_backtest_runs_status ON public.backtest_runs USING btree (status);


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

CREATE INDEX idx_levels_lookup ON public.levels USING btree (ticker, name, created_at DESC);


--
-- Name: idx_levels_raw_message; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_levels_raw_message ON public.levels USING gin (to_tsvector('english'::regconfig, tv_alert_message));


--
-- Name: idx_market_conditions_momentum; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_momentum ON public.market_conditions USING btree (momentum_state, created_at DESC) WHERE (momentum_state IS NOT NULL);


--
-- Name: idx_market_conditions_opinion; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_opinion ON public.market_conditions USING btree (opinion_score DESC, created_at DESC);


--
-- Name: idx_market_conditions_ticker_latest; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_ticker_latest ON public.market_conditions USING btree (ticker, id DESC);


--
-- Name: idx_market_conditions_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_ticker_time ON public.market_conditions USING btree (ticker, created_at DESC);


--
-- Name: idx_option_quotes_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_option_quotes_unique ON public.option_quotes USING btree (quote_time, symbol);


--
-- Name: idx_quotes_quote_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_quotes_quote_time ON public.option_quotes USING btree (quote_time);


--
-- Name: idx_quotes_strike_type; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_quotes_strike_type ON public.option_quotes USING btree (strike, option_type);


--
-- Name: idx_quotes_symbol; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_quotes_symbol ON public.option_quotes USING btree (symbol);


--
-- Name: idx_trade_alert_qualifications_action; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_action ON public.trade_alert_qualifications USING btree (((qualification_details ->> 'action'::text)));


--
-- Name: idx_trade_alert_qualifications_backtest_run; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_backtest_run ON public.trade_alert_qualifications USING btree (backtest_run_id) WHERE (backtest_run_id IS NOT NULL);


--
-- Name: idx_trade_alert_qualifications_created_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_created_at ON public.trade_alert_qualifications USING btree (created_at DESC);


--
-- Name: idx_trade_alert_qualifications_scores; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_scores ON public.trade_alert_qualifications USING btree (raw_score, qualified_score);


--
-- Name: idx_trade_alert_qualifications_trace; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_trace ON public.trade_alert_qualifications USING gin (qualification_trace);


--
-- Name: idx_trade_alert_qualifications_trade_alert_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_trade_alert_id ON public.trade_alert_qualifications USING btree (trade_alert_id);


--
-- Name: idx_trade_alerts_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_ticker_time ON public.trade_alerts USING btree (ticker, created_at DESC);


--
-- Name: idx_trade_alerts_timestamp; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_timestamp ON public.trade_alerts USING btree (created_at DESC);


--
-- Name: idx_trades_account; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_account ON public.trades USING btree (trading_account, status);


--
-- Name: idx_trades_backtest_run; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_backtest_run ON public.trades USING btree (backtest_run_id) WHERE (backtest_run_id IS NOT NULL);


--
-- Name: idx_trades_config_snapshot; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_config_snapshot ON public.trades USING gin (config_snapshot);


--
-- Name: idx_trades_exit_settings; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_exit_settings ON public.trades USING gin (exit_settings);


--
-- Name: idx_trades_instrument_type; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_instrument_type ON public.trades USING btree (instrument_type, status);


--
-- Name: idx_trades_open; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_open ON public.trades USING btree (status, ticker) WHERE ((status)::text = 'open'::text);


--
-- Name: idx_trades_qualification_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_qualification_id ON public.trades USING btree (trade_alert_qualification_id);


--
-- Name: idx_trades_target_mode; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_target_mode ON public.trades USING btree (target_mode, status);


--
-- Name: idx_trades_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_time ON public.trades USING btree (opened_at DESC);


--
-- Name: idx_trading_profiles_active; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_trading_profiles_active ON public.trading_profiles USING btree (is_active) WHERE (is_active = true);


--
-- Name: idx_trading_profiles_type; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trading_profiles_type ON public.trading_profiles USING btree (profile_type);


--
-- Name: idx_underlying_prices_latest; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_underlying_prices_latest ON public.underlying_prices USING btree (ticker, source, created_at DESC);


--
-- Name: idx_underlying_prices_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_underlying_prices_ticker_time ON public.underlying_prices USING btree (ticker, created_at DESC);


--
-- Name: idx_zones_lookup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_zones_lookup ON public.zones USING btree (ticker, name, created_at DESC);


--
-- Name: trade_alert_qualifications_alert_run_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX trade_alert_qualifications_alert_run_unique ON public.trade_alert_qualifications USING btree (trade_alert_id, COALESCE(backtest_run_id, '00000000-0000-0000-0000-000000000000'::uuid));


--
-- Name: trading_profiles update_trading_profiles_updated_at; Type: TRIGGER; Schema: public; Owner: keryx
--

CREATE TRIGGER update_trading_profiles_updated_at BEFORE UPDATE ON public.trading_profiles FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();


--
-- Name: active_profiles active_profiles_profile_name_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.active_profiles
    ADD CONSTRAINT active_profiles_profile_name_fkey FOREIGN KEY (profile_name) REFERENCES public.trading_profiles(name) ON DELETE CASCADE;


--
-- Name: backtest_runs backtest_runs_profile_name_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.backtest_runs
    ADD CONSTRAINT backtest_runs_profile_name_fkey FOREIGN KEY (profile_name) REFERENCES public.trading_profiles(name) ON DELETE SET NULL;


--
-- Name: trade_alert_qualifications trade_alert_confidences_alert_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_alert_qualifications
    ADD CONSTRAINT trade_alert_confidences_alert_id_fkey FOREIGN KEY (trade_alert_id) REFERENCES public.trade_alerts(id) ON DELETE CASCADE;


--
-- Name: trade_alert_qualifications trade_alert_qualifications_backtest_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_alert_qualifications
    ADD CONSTRAINT trade_alert_qualifications_backtest_run_id_fkey FOREIGN KEY (backtest_run_id) REFERENCES public.backtest_runs(id) ON DELETE CASCADE;


--
-- Name: trades trades_backtest_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trades
    ADD CONSTRAINT trades_backtest_run_id_fkey FOREIGN KEY (backtest_run_id) REFERENCES public.backtest_runs(id) ON DELETE CASCADE;


--
-- Name: trades trades_qualification_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trades
    ADD CONSTRAINT trades_qualification_id_fkey FOREIGN KEY (trade_alert_qualification_id) REFERENCES public.trade_alert_qualifications(id);


--
-- PostgreSQL database dump complete
--

\unrestrict e1dasVIEvXhX497jbK8QYaPE8SzIN41mX95eD07twCFuPO8sQcU5y4ddKazoU2I


-- Reset search_path for application queries (pg_dump sets it to empty)
SET search_path TO public;
