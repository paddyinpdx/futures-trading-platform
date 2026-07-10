--
-- PostgreSQL database dump
--

\restrict ESTav7zyLTbLO9BbY75bMeadehMPsjrTD4hVlJKL6dsz5GUd6WYu2aJEKF0DnW5

-- Dumped from database version 16.14
-- Dumped by pg_dump version 16.14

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
-- Name: public; Type: SCHEMA; Schema: -; Owner: keryx
--

-- *not* creating schema, since initdb creates it


ALTER SCHEMA public OWNER TO keryx;

--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: keryx
--

COMMENT ON SCHEMA public IS '';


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
-- Name: alert_observations; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.alert_observations (
    source text NOT NULL,
    ticker text NOT NULL,
    tf text DEFAULT 'unknown'::text NOT NULL,
    indicator text DEFAULT ''::text NOT NULL,
    last_seen_at timestamp with time zone NOT NULL
);


ALTER TABLE public.alert_observations OWNER TO keryx;

--
-- Name: backfill_history; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.backfill_history (
    id integer NOT NULL,
    ticker text NOT NULL,
    source text NOT NULL,
    data_range_start date NOT NULL,
    data_range_end date NOT NULL,
    backfilled_at timestamp with time zone DEFAULT now(),
    row_count integer,
    filename text,
    config_fingerprint text,
    config_detail jsonb
);


ALTER TABLE public.backfill_history OWNER TO keryx;

--
-- Name: backfill_history_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.backfill_history_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.backfill_history_id_seq OWNER TO keryx;

--
-- Name: backfill_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.backfill_history_id_seq OWNED BY public.backfill_history.id;


--
-- Name: backtest_runs; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.backtest_runs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    name text,
    profile_name text,
    config_snapshot jsonb NOT NULL,
    date_range_start date NOT NULL,
    date_range_end date NOT NULL,
    ticker text DEFAULT 'SPX'::character varying,
    quantity integer DEFAULT 1,
    status text DEFAULT 'running'::character varying,
    started_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone,
    error_message text,
    data_availability jsonb,
    summary jsonb,
    group_id uuid,
    CONSTRAINT check_backtest_status CHECK ((status = ANY (ARRAY[('running'::character varying)::text, ('completed'::character varying)::text, ('failed'::character varying)::text, ('cancelled'::character varying)::text])))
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
-- Name: COLUMN backtest_runs.quantity; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.quantity IS 'Number of contracts/shares per trade';


--
-- Name: COLUMN backtest_runs.status; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.status IS 'Run status: running, completed, failed, cancelled';


--
-- Name: COLUMN backtest_runs.data_availability; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.data_availability IS 'Data availability check results (DA) stored as JSONB for frontend rehydration';


--
-- Name: COLUMN backtest_runs.summary; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.summary IS 'Computed backtest summary (daily_results, stats, breakdowns) persisted at completion';


--
-- Name: COLUMN backtest_runs.group_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.backtest_runs.group_id IS 'Groups parallel backtest runs launched together';


--
-- Name: conditions; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.conditions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    opinion_score numeric(5,2) NOT NULL,
    overextension numeric(5,2),
    momentum_state text,
    volatility_percentile integer,
    price_deviation numeric(5,2),
    volume_surge boolean DEFAULT false,
    price_structure text,
    time_multiplier numeric(3,2),
    session_progress integer,
    source text DEFAULT 'conditions-0dte'::character varying,
    tv_alert_message text,
    adx numeric(5,2),
    adx_exhausted boolean,
    choppiness numeric(5,2),
    bull_conviction_fading boolean,
    bear_conviction_fading boolean,
    CONSTRAINT check_adx CHECK ((adx >= (0)::numeric)),
    CONSTRAINT check_choppiness CHECK (((choppiness >= (0)::numeric) AND (choppiness <= (100)::numeric))),
    CONSTRAINT check_momentum_state CHECK (((momentum_state = ANY (ARRAY[('BullAccel'::character varying)::text, ('BullDecel'::character varying)::text, ('BearAccel'::character varying)::text, ('BearDecel'::character varying)::text])) OR (momentum_state IS NULL))),
    CONSTRAINT check_opinion_score CHECK (((opinion_score >= 1.0) AND (opinion_score <= 10.0))),
    CONSTRAINT check_volatility_percentile CHECK (((volatility_percentile >= 0) AND (volatility_percentile <= 100)))
);


ALTER TABLE public.conditions OWNER TO keryx;

--
-- Name: COLUMN conditions.tv_alert_message; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.conditions.tv_alert_message IS 'Original TradingView alert message for debugging/traceability';


--
-- Name: contract_rollovers; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.contract_rollovers (
    id integer NOT NULL,
    ticker text NOT NULL,
    roll_date date NOT NULL,
    expiration_date date NOT NULL,
    expiry_month character(1) NOT NULL,
    expiry_year smallint NOT NULL,
    offset_points numeric(10,2),
    detected_at timestamp with time zone,
    dismissed_at timestamp with time zone,
    notes text
);


ALTER TABLE public.contract_rollovers OWNER TO keryx;

--
-- Name: contract_rollovers_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.contract_rollovers_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.contract_rollovers_id_seq OWNER TO keryx;

--
-- Name: contract_rollovers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.contract_rollovers_id_seq OWNED BY public.contract_rollovers.id;


--
-- Name: daily_closes; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.daily_closes (
    id integer NOT NULL,
    ticker character varying(20) NOT NULL,
    trading_date date NOT NULL,
    close_price numeric(10,2) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.daily_closes OWNER TO keryx;

--
-- Name: daily_closes_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.daily_closes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.daily_closes_id_seq OWNER TO keryx;

--
-- Name: daily_closes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.daily_closes_id_seq OWNED BY public.daily_closes.id;


--
-- Name: directional_states; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.directional_states (
    ticker text NOT NULL,
    source text NOT NULL,
    direction text NOT NULL,
    timeframe text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.directional_states OWNER TO keryx;

--
-- Name: ematag_prime_requests; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.ematag_prime_requests (
    id integer NOT NULL,
    ticker text NOT NULL,
    window_start date NOT NULL,
    window_end date NOT NULL,
    profile_name text,
    requested_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone
);


ALTER TABLE public.ematag_prime_requests OWNER TO keryx;

--
-- Name: ematag_prime_requests_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.ematag_prime_requests_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.ematag_prime_requests_id_seq OWNER TO keryx;

--
-- Name: ematag_prime_requests_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: keryx
--

ALTER SEQUENCE public.ematag_prime_requests_id_seq OWNED BY public.ematag_prime_requests.id;


--
-- Name: events; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.events (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    event_type character varying(50) NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.events OWNER TO keryx;

--
-- Name: TABLE events; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.events IS 'Durable log of application events for audit and debugging';


--
-- Name: COLUMN events.event_type; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.events.event_type IS 'Event type (e.g., trade_lifecycle, trade_alert_received, error)';


--
-- Name: COLUMN events.payload; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.events.payload IS 'Event payload as JSON';


--
-- Name: gaps; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.gaps (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    distance numeric(10,2) NOT NULL,
    direction text NOT NULL,
    fill_price numeric(10,2) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    filled_at timestamp with time zone,
    tv_alert_message text,
    replaced_by_backfill_id integer,
    CONSTRAINT check_direction CHECK ((direction = ANY (ARRAY[('up'::character varying)::text, ('down'::character varying)::text])))
);


ALTER TABLE public.gaps OWNER TO keryx;

--
-- Name: ibkr_errors; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.ibkr_errors (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    ibkr_error_code integer NOT NULL,
    ibkr_error_message text,
    ibkr_order_id bigint,
    keryx_orders_id uuid,
    context jsonb,
    event_class text,
    pushed_at timestamp with time zone,
    dedupe_key text
);


ALTER TABLE public.ibkr_errors OWNER TO keryx;

--
-- Name: COLUMN ibkr_errors.event_class; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.ibkr_errors.event_class IS 'Discriminator from services/ibkr_events.IbkrEventClass. Null on rows written before migration 146.';


--
-- Name: COLUMN ibkr_errors.pushed_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.ibkr_errors.pushed_at IS 'When a Pushover notification was sent. Null = no push (policy said suppress, or pre-146 row).';


--
-- Name: COLUMN ibkr_errors.dedupe_key; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.ibkr_errors.dedupe_key IS 'Per-class natural key for restart-safe dedupe. Null on rows that do not participate in dedupe.';


--
-- Name: ibkr_executions; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.ibkr_executions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    keryx_trade_id uuid,
    ibkr_exec_id text NOT NULL,
    ibkr_order_id bigint NOT NULL,
    ibkr_perm_id bigint NOT NULL,
    acct_number text NOT NULL,
    ticker text NOT NULL,
    side text NOT NULL,
    quantity numeric(10,2) NOT NULL,
    price numeric(10,4) NOT NULL,
    avg_price numeric(10,4) NOT NULL,
    cum_qty numeric(10,2) NOT NULL,
    exchange text NOT NULL,
    order_ref text,
    commission numeric(10,4),
    commission_currency text,
    realized_pnl numeric(10,4),
    executed_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    contract_ticker text,
    client_id integer
);


ALTER TABLE public.ibkr_executions OWNER TO keryx;

--
-- Name: ibkr_orders; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.ibkr_orders (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ibkr_perm_id bigint NOT NULL,
    ibkr_order_id bigint NOT NULL,
    keryx_trade_id uuid,
    ticker text NOT NULL,
    contract_ticker text,
    action text NOT NULL,
    order_type text NOT NULL,
    quantity numeric(10,2) NOT NULL,
    limit_price numeric(10,4),
    aux_price numeric(10,4),
    tif text,
    ibkr_parent_order_id bigint,
    transmit boolean,
    outside_rth boolean,
    status text NOT NULL,
    filled_qty numeric(10,2) DEFAULT 0 NOT NULL,
    remaining_qty numeric(10,2) DEFAULT 0 NOT NULL,
    avg_fill_price numeric(10,4),
    submitted_at timestamp with time zone NOT NULL,
    last_status_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    client_id integer
);


ALTER TABLE public.ibkr_orders OWNER TO keryx;

--
-- Name: indicator_heartbeats; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.indicator_heartbeats (
    indicator_name text NOT NULL,
    ticker text NOT NULL,
    last_seen_at timestamp with time zone NOT NULL,
    timeframe text
);


ALTER TABLE public.indicator_heartbeats OWNER TO keryx;

--
-- Name: indicator_values; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.indicator_values (
    ticker text NOT NULL,
    indicator text NOT NULL,
    ts timestamp with time zone NOT NULL,
    value numeric(10,4) NOT NULL
);


ALTER TABLE public.indicator_values OWNER TO keryx;

--
-- Name: TABLE indicator_values; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.indicator_values IS 'Precomputed indicator values (BB %B, SMA, etc.) for fast backtest lookups';


--
-- Name: COLUMN indicator_values.indicator; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.indicator_values.indicator IS 'Indicator key encoding config, e.g. bb_pctb_5m_20_2 = BB %B on 5m candles, period 20, 2 stddev';


--
-- Name: keryx_brackets; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.keryx_brackets (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    trade_id uuid NOT NULL,
    tp_rank integer NOT NULL,
    quantity integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    entry_abandoned_at timestamp with time zone,
    CONSTRAINT trade_brackets_quantity_check CHECK ((quantity > 0)),
    CONSTRAINT trade_brackets_tp_rank_check CHECK ((tp_rank = ANY (ARRAY[1, 2])))
);


ALTER TABLE public.keryx_brackets OWNER TO keryx;

--
-- Name: TABLE keryx_brackets; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.keryx_brackets IS 'One row per native IBKR bracket (parent+SL+TP). N rows per Keryx trade — one per TP slot.';


--
-- Name: COLUMN keryx_brackets.tp_rank; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_brackets.tp_rank IS 'Which TP slot this bracket serves (0 or 1 in the current 2-TP invariant).';


--
-- Name: COLUMN keryx_brackets.quantity; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_brackets.quantity IS 'Contracts on this bracket. parent_qty == sl_qty == tp_qty within a bracket.';


--
-- Name: COLUMN keryx_brackets.entry_abandoned_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_brackets.entry_abandoned_at IS 'Set once when this bracket''s entry went terminal-unfilled (rejected/cancelled before any fill) and its quantity was dropped from the trade. CAS NULL→now() makes the drop idempotent across the racing rejection/fill events.';


--
-- Name: keryx_orders; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.keryx_orders (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    trade_id uuid NOT NULL,
    bracket_id uuid NOT NULL,
    order_role text NOT NULL,
    order_type text NOT NULL,
    intended_price numeric(10,4),
    intended_quantity integer NOT NULL,
    tif text DEFAULT 'GTC'::text NOT NULL,
    ibkr_order_id bigint,
    pending_since timestamp with time zone,
    pending_modification jsonb,
    last_confirmed_at timestamp with time zone,
    exit_reason text,
    CONSTRAINT trade_orders_keryx_order_role_check CHECK ((order_role = ANY (ARRAY['entry'::text, 'stop_loss'::text, 'take_profit'::text, 'exit'::text]))),
    CONSTRAINT trade_orders_keryx_order_type_check CHECK ((order_type = ANY (ARRAY['MKT'::text, 'LMT'::text, 'STP'::text, 'STP_LMT'::text])))
);


ALTER TABLE public.keryx_orders OWNER TO keryx;

--
-- Name: COLUMN keryx_orders.exit_reason; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_orders.exit_reason IS 'Why this order was placed, as Keryx intent. Populated at INSERT by the placement site and UPDATEd by stop-management modifies. NULL for order_role=entry. Read by the fill handler when writing trade_exits instead of recomputing reason from exit_settings.targets. See Phase 3 design spec in plans/ibkr-truth-read-model.md.';


--
-- Name: keryx_trades; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.keryx_trades (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    opened_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker text NOT NULL,
    direction text NOT NULL,
    entry_price numeric(10,2) NOT NULL,
    closed_at timestamp with time zone,
    exit_price numeric(10,2),
    status text DEFAULT 'open'::character varying,
    max_drawdown_pts numeric(10,2) DEFAULT 0,
    peak_pnl_pts numeric(10,2) DEFAULT 0,
    trading_account text NOT NULL,
    trade_alert_qualification_id uuid,
    manual boolean DEFAULT false,
    backtest_run_id uuid,
    exit_settings jsonb,
    remaining_quantity integer DEFAULT 1 NOT NULL,
    initial_quantity integer DEFAULT 1 NOT NULL,
    pnl_points numeric(10,2),
    tighter_stop_triggered boolean DEFAULT false NOT NULL,
    contract_ticker text,
    CONSTRAINT check_direction CHECK ((direction = ANY (ARRAY[('long'::character varying)::text, ('short'::character varying)::text]))),
    CONSTRAINT check_remaining_quantity CHECK (((remaining_quantity >= 0) AND (remaining_quantity <= initial_quantity))),
    CONSTRAINT trades_status_check CHECK ((status = ANY (ARRAY['pending_approval'::text, 'pending'::text, 'open'::text, 'closing'::text, 'closed'::text, 'cancelled'::text])))
);


ALTER TABLE public.keryx_trades OWNER TO keryx;

--
-- Name: COLUMN keryx_trades.id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.id IS 'Primary key';


--
-- Name: COLUMN keryx_trades.opened_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.opened_at IS '[Entry] Timestamp when trade was opened';


--
-- Name: COLUMN keryx_trades.ticker; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.ticker IS '[Setup] Underlying symbol (SPX, SPY)';


--
-- Name: COLUMN keryx_trades.direction; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.direction IS 'Market direction: bullish (long) or bearish (short)';


--
-- Name: COLUMN keryx_trades.entry_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.entry_price IS '[Entry] SPX/underlying price at entry';


--
-- Name: COLUMN keryx_trades.closed_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.closed_at IS '[Exit] Timestamp when trade was closed';


--
-- Name: COLUMN keryx_trades.exit_price; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.exit_price IS '[Exit] SPX/underlying price at exit';


--
-- Name: COLUMN keryx_trades.status; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.status IS '[Performance] Trade status: open, closed, pending';


--
-- Name: COLUMN keryx_trades.max_drawdown_pts; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.max_drawdown_pts IS '[Performance] Largest drawdown in points during trade';


--
-- Name: COLUMN keryx_trades.peak_pnl_pts; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.peak_pnl_pts IS '[Performance] Highest P&L in points reached during trade';


--
-- Name: COLUMN keryx_trades.trading_account; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.trading_account IS '[Identity] Account context: Brokerage, Roth IRA, Backtest, etc.';


--
-- Name: COLUMN keryx_trades.trade_alert_qualification_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.trade_alert_qualification_id IS '[Identity] FK to trade_alert_qualifications - NULL for manual trades';


--
-- Name: COLUMN keryx_trades.manual; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.manual IS '[Identity] True if manually opened by user, false if triggered by alert';


--
-- Name: COLUMN keryx_trades.backtest_run_id; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.backtest_run_id IS 'Reference to backtest run that generated this trade (NULL for live trades)';


--
-- Name: COLUMN keryx_trades.exit_settings; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.exit_settings IS 'Resolved exit configuration stored at trade entry. Contains stop_loss and take_profit settings.';


--
-- Name: COLUMN keryx_trades.remaining_quantity; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.remaining_quantity IS 'Contracts still open (decreases with each partial exit)';


--
-- Name: COLUMN keryx_trades.initial_quantity; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.initial_quantity IS 'Original number of contracts at trade open (immutable)';


--
-- Name: COLUMN keryx_trades.pnl_points; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.keryx_trades.pnl_points IS '[Performance] P&L in points per contract (weighted avg across all exits)';


--
-- Name: level_alerts; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.level_alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker text NOT NULL,
    source text NOT NULL,
    level_name text NOT NULL,
    level_price numeric(10,2) NOT NULL,
    current_price numeric(10,2) NOT NULL,
    distance numeric(10,2) NOT NULL,
    proximity_type text NOT NULL,
    tv_alert_message text NOT NULL,
    icons text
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
    ticker text NOT NULL,
    name text NOT NULL,
    price numeric(10,2) NOT NULL,
    source text,
    display_name text,
    tv_alert_message text,
    replaced_by_backfill_id integer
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
-- Name: option_prices; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.option_prices (
    ts timestamp with time zone NOT NULL,
    symbol text NOT NULL,
    open numeric(10,2),
    high numeric(10,2),
    low numeric(10,2),
    close numeric(10,2) NOT NULL,
    volume integer
);


ALTER TABLE public.option_prices OWNER TO keryx;

--
-- Name: prices_id_seq; Type: SEQUENCE; Schema: public; Owner: keryx
--

CREATE SEQUENCE public.prices_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.prices_id_seq OWNER TO keryx;

--
-- Name: prices; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.prices (
    id integer DEFAULT nextval('public.prices_id_seq'::regclass) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker character varying(20) NOT NULL,
    price numeric(10,2) NOT NULL,
    source character varying(20) NOT NULL,
    volume integer,
    contract_ticker text
);


ALTER TABLE public.prices OWNER TO keryx;

--
-- Name: system_settings; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.system_settings (
    key character varying(100) NOT NULL,
    value jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.system_settings OWNER TO keryx;

--
-- Name: TABLE system_settings; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.system_settings IS 'Runtime system settings that persist across restarts. Settings that need hot-reload capability.';


--
-- Name: COLUMN system_settings.key; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.system_settings.key IS 'Setting identifier (e.g., live_trading, require_approval_always)';


--
-- Name: COLUMN system_settings.value; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.system_settings.value IS 'Setting value as JSONB (supports bool, int, string, null)';


--
-- Name: trade_alert_qualifications; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trade_alert_qualifications (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    trade_alert_id uuid NOT NULL,
    qualification_details jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    qualification_trace jsonb,
    backtest_run_id uuid,
    trade_skip_reason text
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
    ticker text NOT NULL,
    source text NOT NULL,
    bias text NOT NULL,
    price numeric(10,2) NOT NULL,
    tv_alert_message text NOT NULL,
    icons text,
    metadata jsonb,
    replaced_by_backfill_id integer,
    alert_tvid text,
    zone_tvid text,
    created_by_backfill_id integer,
    CONSTRAINT trade_alerts_bias_check CHECK ((bias = ANY (ARRAY['bullish'::text, 'bearish'::text])))
);


ALTER TABLE public.trade_alerts OWNER TO keryx;

--
-- Name: TABLE trade_alerts; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.trade_alerts IS 'Actionable trade signals from indicators (reversals, future strategies)';


--
-- Name: COLUMN trade_alerts.metadata; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_alerts.metadata IS 'Alert-specific metadata (FVGREV: cancel_pending_price, zone_low, zone_high)';


--
-- Name: trade_exits; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trade_exits (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    trade_id uuid NOT NULL,
    exit_sequence integer NOT NULL,
    quantity integer NOT NULL,
    exit_price numeric(10,2) NOT NULL,
    exit_reason text NOT NULL,
    pnl_points numeric(10,2) NOT NULL,
    closed_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    ibkr_exit_order_id bigint,
    level_tvid text,
    closed_by_ref text
);


ALTER TABLE public.trade_exits OWNER TO keryx;

--
-- Name: TABLE trade_exits; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.trade_exits IS 'Tracks individual partial exits for scale-out trading strategies';


--
-- Name: COLUMN trade_exits.exit_sequence; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_exits.exit_sequence IS 'Order of this exit (1 = first target, 2 = second, etc.)';


--
-- Name: COLUMN trade_exits.exit_reason; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_exits.exit_reason IS 'Why this exit triggered: target_1, target_2, stop_loss, runner_be_exit, etc.';


--
-- Name: COLUMN trade_exits.pnl_points; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_exits.pnl_points IS 'P&L in points for this partial exit';


--
-- Name: COLUMN trade_exits.closed_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_exits.closed_at IS 'When this partial exit occurred';


--
-- Name: COLUMN trade_exits.level_tvid; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_exits.level_tvid IS 'Zone TVID from the FVG boundary target that triggered this exit';


--
-- Name: COLUMN trade_exits.closed_by_ref; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_exits.closed_by_ref IS 'Reference to what caused this exit (for direction_change exits): trade:{uuid} or alert:{uuid}';


--
-- Name: trade_logs; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trade_logs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    trade_id uuid NOT NULL,
    log text NOT NULL,
    context_time_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.trade_logs OWNER TO keryx;

--
-- Name: TABLE trade_logs; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON TABLE public.trade_logs IS 'Logs for trade lifecycle events (open, exit checks, close)';


--
-- Name: COLUMN trade_logs.context_time_at; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.trade_logs.context_time_at IS 'The logical time of the event (may be historical for backtests)';


--
-- Name: trading_profiles; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.trading_profiles (
    name text NOT NULL,
    settings jsonb NOT NULL,
    is_active boolean DEFAULT false,
    is_system boolean DEFAULT false,
    description text,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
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
-- Name: zones; Type: TABLE; Schema: public; Owner: keryx
--

CREATE TABLE public.zones (
    id integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ticker text NOT NULL,
    name text NOT NULL,
    top_price numeric(10,2) NOT NULL,
    bottom_price numeric(10,2) NOT NULL,
    invalidated_at timestamp with time zone,
    tv_alert_message text,
    health numeric(5,4) DEFAULT 1.0 NOT NULL,
    replaced_by_backfill_id integer,
    tvid text
);


ALTER TABLE public.zones OWNER TO keryx;

--
-- Name: COLUMN zones.health; Type: COMMENT; Schema: public; Owner: keryx
--

COMMENT ON COLUMN public.zones.health IS 'Zone health ratio 0.0-1.0. Updated on each 5m bar close. 0 = fully depleted.';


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
-- Name: backfill_history id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.backfill_history ALTER COLUMN id SET DEFAULT nextval('public.backfill_history_id_seq'::regclass);


--
-- Name: contract_rollovers id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.contract_rollovers ALTER COLUMN id SET DEFAULT nextval('public.contract_rollovers_id_seq'::regclass);


--
-- Name: daily_closes id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.daily_closes ALTER COLUMN id SET DEFAULT nextval('public.daily_closes_id_seq'::regclass);


--
-- Name: ematag_prime_requests id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ematag_prime_requests ALTER COLUMN id SET DEFAULT nextval('public.ematag_prime_requests_id_seq'::regclass);


--
-- Name: levels id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.levels ALTER COLUMN id SET DEFAULT nextval('public.levels_id_seq'::regclass);


--
-- Name: zones id; Type: DEFAULT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.zones ALTER COLUMN id SET DEFAULT nextval('public.zones_id_seq'::regclass);


--
-- Name: alert_observations alert_observations_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.alert_observations
    ADD CONSTRAINT alert_observations_pkey PRIMARY KEY (source, ticker, tf, indicator);


--
-- Name: backfill_history backfill_history_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.backfill_history
    ADD CONSTRAINT backfill_history_pkey PRIMARY KEY (id);


--
-- Name: backtest_runs backtest_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.backtest_runs
    ADD CONSTRAINT backtest_runs_pkey PRIMARY KEY (id);


--
-- Name: conditions conditions_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.conditions
    ADD CONSTRAINT conditions_pkey PRIMARY KEY (id);


--
-- Name: contract_rollovers contract_rollovers_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.contract_rollovers
    ADD CONSTRAINT contract_rollovers_pkey PRIMARY KEY (id);


--
-- Name: contract_rollovers contract_rollovers_ticker_roll_date_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.contract_rollovers
    ADD CONSTRAINT contract_rollovers_ticker_roll_date_key UNIQUE (ticker, roll_date);


--
-- Name: daily_closes daily_closes_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.daily_closes
    ADD CONSTRAINT daily_closes_pkey PRIMARY KEY (id);


--
-- Name: daily_closes daily_closes_ticker_trading_date_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.daily_closes
    ADD CONSTRAINT daily_closes_ticker_trading_date_key UNIQUE (ticker, trading_date);


--
-- Name: directional_states directional_states_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.directional_states
    ADD CONSTRAINT directional_states_pkey PRIMARY KEY (ticker, source);


--
-- Name: ematag_prime_requests ematag_prime_requests_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ematag_prime_requests
    ADD CONSTRAINT ematag_prime_requests_pkey PRIMARY KEY (id);


--
-- Name: events events_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.events
    ADD CONSTRAINT events_pkey PRIMARY KEY (id);


--
-- Name: gaps gaps_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.gaps
    ADD CONSTRAINT gaps_pkey PRIMARY KEY (id);


--
-- Name: ibkr_errors ibkr_errors_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_errors
    ADD CONSTRAINT ibkr_errors_pkey PRIMARY KEY (id);


--
-- Name: indicator_heartbeats indicator_heartbeats_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.indicator_heartbeats
    ADD CONSTRAINT indicator_heartbeats_pkey PRIMARY KEY (indicator_name, ticker);


--
-- Name: indicator_values indicator_values_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.indicator_values
    ADD CONSTRAINT indicator_values_pkey PRIMARY KEY (ticker, indicator, ts);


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
-- Name: option_prices option_prices_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.option_prices
    ADD CONSTRAINT option_prices_pkey PRIMARY KEY (symbol, ts);


--
-- Name: prices prices_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.prices
    ADD CONSTRAINT prices_pkey PRIMARY KEY (id);


--
-- Name: system_settings system_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.system_settings
    ADD CONSTRAINT system_settings_pkey PRIMARY KEY (key);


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
-- Name: keryx_brackets trade_brackets_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_brackets
    ADD CONSTRAINT trade_brackets_pkey PRIMARY KEY (id);


--
-- Name: keryx_brackets trade_brackets_trade_id_target_index_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_brackets
    ADD CONSTRAINT trade_brackets_trade_id_target_index_key UNIQUE (trade_id, tp_rank);


--
-- Name: ibkr_executions trade_executions_ibkr_exec_id_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_executions
    ADD CONSTRAINT trade_executions_ibkr_exec_id_key UNIQUE (ibkr_exec_id);


--
-- Name: ibkr_executions trade_executions_ibkr_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_executions
    ADD CONSTRAINT trade_executions_ibkr_pkey PRIMARY KEY (id);


--
-- Name: trade_exits trade_exits_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_exits
    ADD CONSTRAINT trade_exits_pkey PRIMARY KEY (id);


--
-- Name: trade_exits trade_exits_trade_id_exit_sequence_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_exits
    ADD CONSTRAINT trade_exits_trade_id_exit_sequence_key UNIQUE (trade_id, exit_sequence);


--
-- Name: trade_logs trade_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_logs
    ADD CONSTRAINT trade_logs_pkey PRIMARY KEY (id);


--
-- Name: ibkr_orders trade_orders_ibkr_perm_id_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_orders
    ADD CONSTRAINT trade_orders_ibkr_perm_id_key UNIQUE (ibkr_perm_id);


--
-- Name: ibkr_orders trade_orders_ibkr_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_orders
    ADD CONSTRAINT trade_orders_ibkr_pkey PRIMARY KEY (id);


--
-- Name: keryx_orders trade_orders_keryx_bracket_id_order_role_key; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_orders
    ADD CONSTRAINT trade_orders_keryx_bracket_id_order_role_key UNIQUE (bracket_id, order_role);


--
-- Name: keryx_orders trade_orders_keryx_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_orders
    ADD CONSTRAINT trade_orders_keryx_pkey PRIMARY KEY (id);


--
-- Name: keryx_trades trades_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_trades
    ADD CONSTRAINT trades_pkey PRIMARY KEY (id);


--
-- Name: trading_profiles trading_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trading_profiles
    ADD CONSTRAINT trading_profiles_pkey PRIMARY KEY (name);


--
-- Name: prices underlying_prices_ticker_created_at_unique; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.prices
    ADD CONSTRAINT underlying_prices_ticker_created_at_unique UNIQUE (ticker, created_at, source);


--
-- Name: zones zones_pkey; Type: CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.zones
    ADD CONSTRAINT zones_pkey PRIMARY KEY (id);


--
-- Name: ibkr_errors_dedupe_key_pushed_at_idx; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX ibkr_errors_dedupe_key_pushed_at_idx ON public.ibkr_errors USING btree (dedupe_key, pushed_at DESC) WHERE (dedupe_key IS NOT NULL);


--
-- Name: idx_backfill_history_ticker_source; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_backfill_history_ticker_source ON public.backfill_history USING btree (ticker, source);


--
-- Name: idx_backtest_runs_group; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_backtest_runs_group ON public.backtest_runs USING btree (group_id) WHERE (group_id IS NOT NULL);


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
-- Name: idx_conditions_backfill_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_conditions_backfill_unique ON public.conditions USING btree (ticker, source, created_at);


--
-- Name: idx_daily_closes_ticker_date; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_daily_closes_ticker_date ON public.daily_closes USING btree (ticker, trading_date);


--
-- Name: idx_ematag_prime_requests_open; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_ematag_prime_requests_open ON public.ematag_prime_requests USING btree (ticker, requested_at DESC) WHERE (resolved_at IS NULL);


--
-- Name: idx_events_created_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_events_created_at ON public.events USING btree (created_at DESC);


--
-- Name: idx_events_event_type; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_events_event_type ON public.events USING btree (event_type);


--
-- Name: idx_events_type_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_events_type_time ON public.events USING btree (event_type, created_at DESC);


--
-- Name: idx_gaps_active; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_gaps_active ON public.gaps USING btree (ticker, filled_at) WHERE (filled_at IS NULL);


--
-- Name: idx_gaps_backfill_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_gaps_backfill_unique ON public.gaps USING btree (ticker, created_at) WHERE (replaced_by_backfill_id IS NULL);


--
-- Name: idx_gaps_replaced; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_gaps_replaced ON public.gaps USING btree (replaced_by_backfill_id) WHERE (replaced_by_backfill_id IS NOT NULL);


--
-- Name: idx_gaps_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_gaps_ticker_time ON public.gaps USING btree (ticker, created_at DESC);


--
-- Name: idx_ibkr_errors_ibkr_order_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_ibkr_errors_ibkr_order_id ON public.ibkr_errors USING btree (ibkr_order_id) WHERE (ibkr_order_id IS NOT NULL);


--
-- Name: idx_ibkr_errors_keryx_orders_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_ibkr_errors_keryx_orders_id ON public.ibkr_errors USING btree (keryx_orders_id) WHERE (keryx_orders_id IS NOT NULL);


--
-- Name: idx_ibkr_errors_occurred_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_ibkr_errors_occurred_at ON public.ibkr_errors USING btree (occurred_at DESC);


--
-- Name: idx_indicator_heartbeats_last_seen; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_indicator_heartbeats_last_seen ON public.indicator_heartbeats USING btree (last_seen_at DESC);


--
-- Name: idx_indicator_values_lookup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_indicator_values_lookup ON public.indicator_values USING btree (ticker, indicator, ts DESC);


--
-- Name: idx_level_alerts_backfill_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_level_alerts_backfill_unique ON public.level_alerts USING btree (ticker, source, level_name, created_at);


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
-- Name: idx_levels_backfill_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_levels_backfill_unique ON public.levels USING btree (ticker, source, name, created_at) WHERE (replaced_by_backfill_id IS NULL);


--
-- Name: idx_levels_lookup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_levels_lookup ON public.levels USING btree (ticker, name, created_at DESC);


--
-- Name: idx_levels_raw_message; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_levels_raw_message ON public.levels USING gin (to_tsvector('english'::regconfig, tv_alert_message));


--
-- Name: idx_levels_replaced; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_levels_replaced ON public.levels USING btree (replaced_by_backfill_id) WHERE (replaced_by_backfill_id IS NOT NULL);


--
-- Name: idx_market_conditions_momentum; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_momentum ON public.conditions USING btree (momentum_state, created_at DESC) WHERE (momentum_state IS NOT NULL);


--
-- Name: idx_market_conditions_opinion; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_opinion ON public.conditions USING btree (opinion_score DESC, created_at DESC);


--
-- Name: idx_market_conditions_ticker_latest; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_ticker_latest ON public.conditions USING btree (ticker, id DESC);


--
-- Name: idx_market_conditions_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_market_conditions_ticker_time ON public.conditions USING btree (ticker, created_at DESC);


--
-- Name: idx_option_prices_ts; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_option_prices_ts ON public.option_prices USING btree (ts DESC);


--
-- Name: idx_prices_latest; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_prices_latest ON public.prices USING btree (ticker, source, created_at DESC);


--
-- Name: idx_prices_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_prices_ticker_time ON public.prices USING btree (ticker, created_at DESC);


--
-- Name: idx_system_settings_updated_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_system_settings_updated_at ON public.system_settings USING btree (updated_at);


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
-- Name: idx_trade_alert_qualifications_trace; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_trace ON public.trade_alert_qualifications USING gin (qualification_trace);


--
-- Name: idx_trade_alert_qualifications_trade_alert_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alert_qualifications_trade_alert_id ON public.trade_alert_qualifications USING btree (trade_alert_id);


--
-- Name: idx_trade_alerts_backfill_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_trade_alerts_backfill_unique ON public.trade_alerts USING btree (ticker, source, bias, created_at) WHERE (replaced_by_backfill_id IS NULL);


--
-- Name: idx_trade_alerts_created_by_backfill; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_created_by_backfill ON public.trade_alerts USING btree (ticker, created_at) WHERE (created_by_backfill_id IS NOT NULL);


--
-- Name: idx_trade_alerts_replaced; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_replaced ON public.trade_alerts USING btree (replaced_by_backfill_id) WHERE (replaced_by_backfill_id IS NOT NULL);


--
-- Name: idx_trade_alerts_ticker_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_ticker_time ON public.trade_alerts USING btree (ticker, created_at DESC);


--
-- Name: idx_trade_alerts_timestamp; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_alerts_timestamp ON public.trade_alerts USING btree (created_at DESC);


--
-- Name: idx_trade_brackets_trade_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_brackets_trade_id ON public.keryx_brackets USING btree (trade_id);


--
-- Name: idx_trade_exec_ibkr_executed_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_exec_ibkr_executed_at ON public.ibkr_executions USING btree (executed_at);


--
-- Name: idx_trade_exec_ibkr_keryx_trade_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_exec_ibkr_keryx_trade_id ON public.ibkr_executions USING btree (keryx_trade_id);


--
-- Name: idx_trade_exec_ibkr_order_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_exec_ibkr_order_id ON public.ibkr_executions USING btree (ibkr_order_id);


--
-- Name: idx_trade_executions_ibkr_client_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_executions_ibkr_client_id ON public.ibkr_executions USING btree (client_id);


--
-- Name: idx_trade_exits_ibkr_exit_order_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_exits_ibkr_exit_order_id ON public.trade_exits USING btree (ibkr_exit_order_id) WHERE (ibkr_exit_order_id IS NOT NULL);


--
-- Name: idx_trade_exits_trade_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_exits_trade_id ON public.trade_exits USING btree (trade_id);


--
-- Name: idx_trade_logs_context_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_logs_context_time ON public.trade_logs USING btree (trade_id, context_time_at);


--
-- Name: idx_trade_logs_trade_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_logs_trade_id ON public.trade_logs USING btree (trade_id);


--
-- Name: idx_trade_orders_ibkr_client_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_ibkr_client_id ON public.ibkr_orders USING btree (client_id);


--
-- Name: idx_trade_orders_ibkr_keryx_trade_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_ibkr_keryx_trade_id ON public.ibkr_orders USING btree (keryx_trade_id);


--
-- Name: idx_trade_orders_ibkr_order_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_ibkr_order_id ON public.ibkr_orders USING btree (ibkr_order_id);


--
-- Name: idx_trade_orders_ibkr_submitted_at; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_ibkr_submitted_at ON public.ibkr_orders USING btree (submitted_at);


--
-- Name: idx_trade_orders_keryx_ibkr_order_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_keryx_ibkr_order_id ON public.keryx_orders USING btree (ibkr_order_id);


--
-- Name: idx_trade_orders_keryx_order_role; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_keryx_order_role ON public.keryx_orders USING btree (order_role);


--
-- Name: idx_trade_orders_keryx_pending; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_keryx_pending ON public.keryx_orders USING btree (pending_since) WHERE (pending_since IS NOT NULL);


--
-- Name: idx_trade_orders_keryx_trade_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trade_orders_keryx_trade_id ON public.keryx_orders USING btree (trade_id);


--
-- Name: idx_trades_account; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_account ON public.keryx_trades USING btree (trading_account, status);


--
-- Name: idx_trades_active_lifecycle; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_active_lifecycle ON public.keryx_trades USING btree (status) WHERE (status = ANY (ARRAY['pending_approval'::text, 'pending'::text]));


--
-- Name: idx_trades_backtest_run; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_backtest_run ON public.keryx_trades USING btree (backtest_run_id) WHERE (backtest_run_id IS NOT NULL);


--
-- Name: idx_trades_exit_settings; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_exit_settings ON public.keryx_trades USING gin (exit_settings);


--
-- Name: idx_trades_open; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_open ON public.keryx_trades USING btree (status, ticker) WHERE (status = 'open'::text);


--
-- Name: idx_trades_qualification_id; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_qualification_id ON public.keryx_trades USING btree (trade_alert_qualification_id);


--
-- Name: idx_trades_time; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_trades_time ON public.keryx_trades USING btree (opened_at DESC);


--
-- Name: idx_trading_profiles_active; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_trading_profiles_active ON public.trading_profiles USING btree (is_active) WHERE (is_active = true);


--
-- Name: idx_zones_backfill_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX idx_zones_backfill_unique ON public.zones USING btree (ticker, name, created_at) WHERE (replaced_by_backfill_id IS NULL);


--
-- Name: idx_zones_lookup; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_zones_lookup ON public.zones USING btree (ticker, name, created_at DESC);


--
-- Name: idx_zones_replaced; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_zones_replaced ON public.zones USING btree (replaced_by_backfill_id) WHERE (replaced_by_backfill_id IS NOT NULL);


--
-- Name: idx_zones_tvid; Type: INDEX; Schema: public; Owner: keryx
--

CREATE INDEX idx_zones_tvid ON public.zones USING btree (tvid) WHERE (tvid IS NOT NULL);


--
-- Name: trade_alert_qualifications_alert_run_unique; Type: INDEX; Schema: public; Owner: keryx
--

CREATE UNIQUE INDEX trade_alert_qualifications_alert_run_unique ON public.trade_alert_qualifications USING btree (trade_alert_id, COALESCE(backtest_run_id, '00000000-0000-0000-0000-000000000000'::uuid));


--
-- Name: trading_profiles update_trading_profiles_updated_at; Type: TRIGGER; Schema: public; Owner: keryx
--

CREATE TRIGGER update_trading_profiles_updated_at BEFORE UPDATE ON public.trading_profiles FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();


--
-- Name: backtest_runs backtest_runs_profile_name_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.backtest_runs
    ADD CONSTRAINT backtest_runs_profile_name_fkey FOREIGN KEY (profile_name) REFERENCES public.trading_profiles(name) ON DELETE SET NULL;


--
-- Name: gaps gaps_replaced_by_backfill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.gaps
    ADD CONSTRAINT gaps_replaced_by_backfill_id_fkey FOREIGN KEY (replaced_by_backfill_id) REFERENCES public.backfill_history(id);


--
-- Name: ibkr_errors ibkr_errors_trade_orders_keryx_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_errors
    ADD CONSTRAINT ibkr_errors_trade_orders_keryx_id_fkey FOREIGN KEY (keryx_orders_id) REFERENCES public.keryx_orders(id) ON DELETE CASCADE;


--
-- Name: levels levels_replaced_by_backfill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.levels
    ADD CONSTRAINT levels_replaced_by_backfill_id_fkey FOREIGN KEY (replaced_by_backfill_id) REFERENCES public.backfill_history(id);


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
-- Name: trade_alerts trade_alerts_created_by_backfill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_alerts
    ADD CONSTRAINT trade_alerts_created_by_backfill_id_fkey FOREIGN KEY (created_by_backfill_id) REFERENCES public.backfill_history(id) ON DELETE SET NULL;


--
-- Name: trade_alerts trade_alerts_replaced_by_backfill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_alerts
    ADD CONSTRAINT trade_alerts_replaced_by_backfill_id_fkey FOREIGN KEY (replaced_by_backfill_id) REFERENCES public.backfill_history(id);


--
-- Name: keryx_brackets trade_brackets_trade_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_brackets
    ADD CONSTRAINT trade_brackets_trade_id_fkey FOREIGN KEY (trade_id) REFERENCES public.keryx_trades(id) ON DELETE CASCADE;


--
-- Name: ibkr_executions trade_executions_ibkr_trade_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_executions
    ADD CONSTRAINT trade_executions_ibkr_trade_id_fkey FOREIGN KEY (keryx_trade_id) REFERENCES public.keryx_trades(id) ON DELETE CASCADE;


--
-- Name: trade_exits trade_exits_trade_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_exits
    ADD CONSTRAINT trade_exits_trade_id_fkey FOREIGN KEY (trade_id) REFERENCES public.keryx_trades(id) ON DELETE CASCADE;


--
-- Name: trade_logs trade_logs_trade_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.trade_logs
    ADD CONSTRAINT trade_logs_trade_id_fkey FOREIGN KEY (trade_id) REFERENCES public.keryx_trades(id) ON DELETE CASCADE;


--
-- Name: ibkr_orders trade_orders_ibkr_trade_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.ibkr_orders
    ADD CONSTRAINT trade_orders_ibkr_trade_id_fkey FOREIGN KEY (keryx_trade_id) REFERENCES public.keryx_trades(id) ON DELETE CASCADE;


--
-- Name: keryx_orders trade_orders_keryx_bracket_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_orders
    ADD CONSTRAINT trade_orders_keryx_bracket_id_fkey FOREIGN KEY (bracket_id) REFERENCES public.keryx_brackets(id) ON DELETE CASCADE;


--
-- Name: keryx_orders trade_orders_keryx_trade_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_orders
    ADD CONSTRAINT trade_orders_keryx_trade_id_fkey FOREIGN KEY (trade_id) REFERENCES public.keryx_trades(id) ON DELETE CASCADE;


--
-- Name: keryx_trades trades_backtest_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_trades
    ADD CONSTRAINT trades_backtest_run_id_fkey FOREIGN KEY (backtest_run_id) REFERENCES public.backtest_runs(id) ON DELETE CASCADE;


--
-- Name: keryx_trades trades_qualification_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.keryx_trades
    ADD CONSTRAINT trades_qualification_id_fkey FOREIGN KEY (trade_alert_qualification_id) REFERENCES public.trade_alert_qualifications(id);


--
-- Name: zones zones_replaced_by_backfill_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: keryx
--

ALTER TABLE ONLY public.zones
    ADD CONSTRAINT zones_replaced_by_backfill_id_fkey FOREIGN KEY (replaced_by_backfill_id) REFERENCES public.backfill_history(id);


--
-- Name: SCHEMA public; Type: ACL; Schema: -; Owner: keryx
--

REVOKE USAGE ON SCHEMA public FROM PUBLIC;


--
-- PostgreSQL database dump complete
--

\unrestrict ESTav7zyLTbLO9BbY75bMeadehMPsjrTD4hVlJKL6dsz5GUd6WYu2aJEKF0DnW5

