import type { DataHealthCheck } from './system'

// Backtest Run Types

export interface BacktestResults {
  total_trades: number
  wins: number
  losses: number
  win_rate: number
  total_pnl_dollars: number
  total_pnl_pct?: number
  avg_win_pct?: number
  avg_loss_pct?: number
  profit_factor: number
  max_drawdown_pct: number
  alerts_processed?: number
  alerts_skipped?: number
  tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
  source_performance?: Record<
    string,
    {
      count: number
      wins: number
      losses: number
      win_rate: number
      total_pnl: number
      avg_pnl: number
      total_points: number
      avg_points: number
    }
  >
  time_of_day_analysis?: Record<
    string,
    {
      count: number
      wins: number
      win_rate: number
      total_pnl: number
      avg_pnl: number
      total_points: number
      avg_points: number
      by_source?: Record<string, number>
    }
  >
  daily_results?: Array<{ date: string; trades: number; pnl: number; win_rate: number }>
}

/**
 * Inline summary returned from the backtest API response.
 * Mirrors backend TradeStatsDict (all fields optional since total=False)
 * plus daily_results added by _run_backtest_impl.
 */
export interface SourceQualBreakdown {
  total: number
  trade: number
  skip: number
  exit_only: number
  skip_reasons: Record<string, number>
}

export interface SkipReasonSourceDetail {
  total: number
  dates: Record<string, number>
}

export interface SkipReasonDetail {
  total: number
  by_source: Record<string, SkipReasonSourceDetail>
}

export interface QualificationBreakdown {
  total_alerts: number
  by_action: Record<string, number>
  by_source: Record<string, SourceQualBreakdown>
  skip_detail: Record<string, SkipReasonDetail>
  per_day: Record<string, number>
}

export interface FVGRevEntryBreakdown {
  total: number
  immediate: number
  limit: Record<string, number>
  pending?: number
}

export interface BacktestSummary {
  total_trades?: number
  wins?: number
  losses?: number
  win_rate?: number
  total_pnl_dollars?: number
  total_points?: number
  avg_win_dollars?: number
  avg_loss_dollars?: number
  profit_factor?: number
  max_drawdown?: number
  max_drawdown_points?: number | null
  circuit_breaker_days?: string[]
  circuit_breaker_count?: number
  exit_breakdown?: Record<string, number>
  source_breakdown?: Record<string, number>

  qualification_breakdown?: QualificationBreakdown
  fvgrev_entry_breakdown?: FVGRevEntryBreakdown
  source_performance?: Record<
    string,
    {
      count: number
      wins: number
      losses: number
      win_rate: number
      total_pnl: number
      avg_pnl: number
      total_points: number
      avg_points: number
    }
  >
  tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
  time_of_day_analysis?: Record<
    string,
    {
      count: number
      wins: number
      win_rate: number
      total_pnl: number
      avg_pnl: number
      total_points: number
      avg_points: number
      by_source?: Record<string, number>
    }
  >
  daily_results?: Array<
    BacktestSummary & {
      date: string
      disqual_count?: number
      max_open?: number
      circuit_breaker?: CircuitBreakerInfo
      trade_summaries?: Array<{
        alert_source: string
        opened_at: string
        pnl_dollars: number
        pnl_points: number
      }>
    }
  >
  anomaly_total?: number
  anomaly_counts?: Record<string, number>
}

export interface CircuitBreakerInfo {
  triggered: boolean
  triggered_at: string
  trades_closed: number
  daily_pnl_at_trigger: number
}

export interface ContextDataDay {
  date: string
  overall_status: 'ok' | 'warning' | 'degraded' | 'error'
  levels: Record<string, DataHealthCheck>
  zones: DataHealthCheck
}

export interface BacktestRun {
  id: string
  profile_name: string | null
  config_snapshot: Record<string, unknown>
  date_range_start: string
  date_range_end: string
  ticker: string
  instrument_type: string
  quantity: number
  status: 'running' | 'completed' | 'failed' | 'cancelled'
  started_at: string
  completed_at: string | null
  error_message: string | null
  results: BacktestResults | null
  data_availability: { price_coverage?: PriceCoverageDay[]; context_data?: ContextDataDay[] } | null
  summary?: BacktestSummary | null
  group_id?: string | null
}

export interface BacktestRunListResponse {
  runs: BacktestRun[]
  total: number
}

export interface BacktestCompareRequest {
  run_ids: string[]
}

export interface BacktestRequest {
  date?: string
  date_range?: {
    start: string
    end: string
  }
  profile_name?: string
  settings_override?: Record<string, unknown>
  trade_alert_qualification?: Record<string, unknown>
  alert_origin?: 'backfill' | 'live'
  mode?: string
  ticker?: string
  instrument_type?: string
  quantity?: number
  group_id?: string
  // Run a backfill backtest despite a stale/missing EMATAG prime (deliberate A/B).
  force_stale_ematag?: boolean
}

// === EMATAG prime staleness guard (POST /backtest 409 payload) ===
// See plans/ematag-backtest-prime-guard.md.
export interface EmatagPrimeCause {
  kind: 'profile_setting' | 'rollover_offsets' | 'detector_code'
  path?: string // dotted profile path, only for kind === 'profile_setting'
  label: string
  primed?: unknown
  current?: unknown
}

export interface EmatagPrimeStale {
  error: 'ematag_prime_stale'
  status: 'missing' | 'stale' | 'window_mismatch'
  primed: { window: [string, string]; backfilled_at: string } | null
  causes: EmatagPrimeCause[]
  skill_hint: string
}

export class EmatagPrimeStaleError extends Error {
  payload: EmatagPrimeStale

  constructor(payload: EmatagPrimeStale) {
    super('ematag_prime_stale')
    this.name = 'EmatagPrimeStaleError'
    this.payload = payload
  }
}

export interface RunSlot {
  label: string // "Base" | auto-generated from override
  profileName: string // which profile this slot uses
  settingsOverride: Record<string, unknown> // {} for base
  overrideText: string // raw textarea content
  result: BacktestResult | null
  runId: string | null
  completedAt: string | null
  status: 'idle' | 'running' | 'done' | 'error'
  error: string | null
}

// Data Availability types
export interface DataRequirement {
  data_type: string
  ticker: string
  name: string | null
  status: 'ok' | 'partial' | 'missing'
  coverage_pct: number
  available: number
  expected: number
  priority: string
  details: string
  /** Max distance (points) for zones to be considered relevant (only on zones requirement) */
  proximity_threshold?: number
}

export interface DataAvailabilityResponse {
  profile_name: string
  start_date: string
  end_date: string
  can_proceed: boolean
  has_gaps: boolean
  summary: string
  requirements: DataRequirement[]
}

export interface PriceCoverageDay {
  date: string
  expected_points: number
  covered_points: number
  coverage_pct: number
  check_range: string
  significant_gaps: Array<
    { start: string; end: string; duration: string; missing_points: number; trades_open?: string[] }
  >
  minor_gap_count: number
  minor_missing_points: number
}

// UI-level backtest result used by the Backtest view and store
export interface BacktestResult {
  run_id?: string
  date?: string
  date_range?: { start: string; end: string; days: number }
  params?: Record<string, unknown>
  alerts_processed: number
  alerts_skipped?: number
  open_count?: number
  total_trades: number
  wins: number
  losses: number
  win_rate: number
  total_pnl_dollars: number
  total_points: number
  avg_win_dollars?: number
  avg_loss_dollars?: number
  profit_factor?: number
  max_drawdown?: number | null
  max_drawdown_points?: number | null
  max_drawdown_pct?: number
  circuit_breaker_count?: number
  circuit_breaker_days?: string[]
  anomaly_total?: number
  anomaly_counts?: Record<string, number>
  tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
  source_performance?: Record<
    string,
    {
      count: number
      wins: number
      losses: number
      win_rate: number
      total_pnl: number
      avg_pnl: number
      total_points: number
      avg_points: number
    }
  >
  time_of_day_analysis?: Record<
    string,
    {
      count: number
      wins: number
      win_rate: number
      total_pnl: number
      avg_pnl: number
      total_points: number
      avg_points: number
      by_source?: Record<string, number>
    }
  >

  qualification_breakdown?: QualificationBreakdown
  fvgrev_entry_breakdown?: FVGRevEntryBreakdown
  daily_results?: Array<{
    date: string
    trades: number
    wins: number
    losses: number
    pnl_dollars: number
    points?: number
    alerts_processed?: number
    open_count?: number
    disqual_count?: number
    max_open?: number
    win_rate?: number
    tag_analysis?: Record<string, { count: number; wins: number; total_pnl: number }>
    source_performance?: Record<
      string,
      {
        count: number
        wins: number
        losses: number
        win_rate: number
        total_pnl: number
        avg_pnl: number
        total_points: number
        avg_points: number
      }
    >
    time_of_day_analysis?: Record<
      string,
      {
        count: number
        wins: number
        win_rate: number
        total_pnl: number
        avg_pnl: number
        total_points: number
        avg_points: number
        by_source?: Record<string, number>
      }
    >
    exit_breakdown?: Record<string, number>
    source_breakdown?: Record<string, number>
    max_drawdown?: number | null
    max_drawdown_points?: number | null
    circuit_breaker?: CircuitBreakerInfo
    trade_summaries?: Array<{
      alert_source: string
      opened_at: string
      pnl_dollars: number
      pnl_points: number
    }>
  }>
  trade_log?: string[]
  trades_detail?: Record<string, unknown>[]
  exit_breakdown?: Record<string, number>
  source_breakdown?: Record<string, number>
  trade_summaries?: Array<{
    alert_source: string
    opened_at: string
    pnl_dollars: number
    pnl_points: number
  }>
  price_coverage?: Array<PriceCoverageDay>
  context_data?: Array<ContextDataDay>
}
