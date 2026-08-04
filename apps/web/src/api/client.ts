import { getAccessToken } from '@/services/auth'
import { toast } from 'sonner'
import type {
  Alert,
  AlertCoverage,
  AssessmentReport,
  BacktestRequest,
  BacktestRun,
  BacktestRunListResponse,
  Candle,
  ConfluenceConfig,
  DataAvailabilityResponse,
  Level,
  LevelCatalog,
  MarketStatus,
  NotificationsConfig,
  OrderCapacity,
  PhoneticDefaults,
  Position,
  ScenariosConfig,
  SourceFilterInfo,
  SystemStatus,
  Trade,
  TradingProfile,
  TradingProfileCreate,
  TradingProfileDuplicate,
  TradingProfileUpdate,
  Zone,
} from './types'

class KeryxAPI {
  private baseURL: string

  constructor() {
    // Both dev (Vite proxy) and prod (Caddy handle_path) strip /api prefix
    this.baseURL = '/api'
  }

  private async request<T>(
    path: string,
    options?: RequestInit,
    showToast = false,
    silent = false,
  ): Promise<T> {
    const url = `${this.baseURL}${path}`

    // Inject auth header in production
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      ...(options?.headers as Record<string, string>),
    }

    const token = await getAccessToken()
    if (token) {
      headers['Authorization'] = `Bearer ${token}`
    }

    try {
      const response = await fetch(url, {
        ...options,
        headers,
      })

      // Handle 401 — clear auth and redirect to login
      if (response.status === 401) {
        const { useAuthStore } = await import('@/stores/useAuthStore')
        useAuthStore.getState().logout()
        throw new Error('Session expired')
      }

      if (!response.ok) {
        let detail = ''
        let parsed: unknown = undefined
        try {
          parsed = await response.json()
          const body = parsed as { detail?: unknown; message?: unknown }
          const raw = body.detail ?? body.message ?? parsed
          detail = typeof raw === 'string' ? raw : JSON.stringify(raw)
        } catch { /* no body */ }
        // The EMATAG prime guard is surfaced by a dedicated modal, not the toast.
        const handledByCaller = response.status === 409
          && ((parsed as { detail?: { error?: string } } | undefined)?.detail?.error
            === 'ematag_prime_stale')
        const errorMsg = `HTTP ${response.status}: ${response.statusText}`
        if (!silent && !handledByCaller) {
          // Always surface API errors — persist until manually dismissed
          toast.error(detail ? `${errorMsg}\n${detail}` : errorMsg, { duration: Infinity })
        }
        if (detail && !handledByCaller) {
          console.error(`Response detail: ${detail}`)
        }
        const err = new Error(errorMsg) as Error & { status?: number; body?: unknown }
        err.status = response.status
        err.body = parsed
        throw err
      }

      const data = await response.json()
      return data
    } catch (error) {
      console.error(`API request failed: ${path}`, error)
      if (!silent && showToast && error instanceof Error) {
        toast.error(`Error: ${error.message}`)
      }
      throw error
    }
  }

  async getStatus(silent = false): Promise<SystemStatus> {
    return this.request('/health', undefined, false, silent)
  }

  // Market Status - SINGLE SOURCE OF TRUTH for market open/closed
  async getMarketStatus(ticker: string): Promise<MarketStatus> {
    return this.request(`/trades/market-status?ticker=${ticker}`)
  }

  // Effective margin headroom for a manual order — shared with the
  // placement-time margin gate so the dialog default can't be over-cap.
  async getOrderCapacity(ticker: string): Promise<OrderCapacity> {
    return this.request(`/trades/order-capacity?ticker=${ticker}`)
  }

  async isDateTradingDay(
    date: string,
    ticker: string,
  ): Promise<{ is_closed: boolean; is_trading_day: boolean; reason: string | null }> {
    return this.request(`/trades/market-status?date=${date}&ticker=${ticker}`)
  }

  async getOpenPositions(excludeBacktest?: boolean): Promise<{
    positions: Position[]
    current_price: number
    open_price: number | null
    open_price_timestamp: string | null
    ticker_prices?: {
      [key: string]: {
        current: number | null
        reference: number | null
        reference_type: string
      }
    }
  }> {
    const params = new URLSearchParams()
    if (excludeBacktest !== undefined) params.set('exclude_backtest', String(excludeBacktest))
    const query = params.toString()
    const response = await this.request<{
      trades: Position[]
      count: number
      total_pnl_pct: number
      total_pnl_dollars: number
      ticker_prices?: {
        [key: string]: {
          current: number | null
          reference: number | null
          reference_type: string
        }
      }
    }>(`/trades/open${query ? `?${query}` : ''}`)
    return {
      positions: response.trades,
      current_price: 0, // Prices now come via WebSocket
      open_price: null,
      open_price_timestamp: null,
      ticker_prices: {}, // Prices now come via WebSocket
    }
  }

  async getClosedPositions(
    date?: string,
    excludeBacktest?: boolean,
    backtestRunId?: string,
  ): Promise<
    {
      trades: Position[]
      carried_over: Position[]
      open_positions: Position[]
      stuck_closing: Position[]
    }
  > {
    const params = new URLSearchParams()
    if (date) params.append('date', date)
    if (excludeBacktest) params.append('exclude_backtest', 'true')
    if (backtestRunId) params.append('backtest_run_id', backtestRunId)
    const qs = params.toString()
    const path = qs ? `/trades/closed?${qs}` : '/trades/closed'
    const response = await this.request<{
      trades: Position[]
      carried_over?: Position[]
      open_positions?: Position[]
      stuck_closing?: Position[]
    }>(path)
    return {
      trades: response.trades,
      carried_over: response.carried_over ?? [],
      open_positions: response.open_positions ?? [],
      stuck_closing: response.stuck_closing ?? [],
    }
  }

  // Full trade stats (unified endpoint) - SINGLE SOURCE OF TRUTH for all stats
  async getTradeStats(date?: string, excludeBacktest?: boolean, backtestRunId?: string): Promise<{
    date: string
    backtest_run_id: string | null
    total_trades: number
    wins: number
    losses: number
    open_count: number
    carried_over_count: number
    win_rate: number
    total_pnl_dollars: number
    total_points: number
    avg_win_dollars: number
    avg_loss_dollars: number
    profit_factor: number
    exit_breakdown: Record<string, number>
    source_breakdown: Record<string, number>
    source_performance: Record<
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
    tag_analysis: Record<string, { count: number; wins: number; total_pnl: number }>
    time_of_day_analysis: Record<
      string,
      {
        count: number
        wins: number
        win_rate: number
        total_pnl: number
        avg_pnl: number
        total_points: number
        avg_points: number
      }
    >
    // Per-trade summaries for cross-filtering (e.g. source x time-of-day)
    trade_summaries: Array<{
      alert_source: string
      opened_at: string
      pnl_dollars: number
      pnl_points: number
    }>
    // Alert stats (added for backtest view)
    alerts_total: number
    alerts_traded: number
    alerts_skipped: number
    // Max drawdown
    max_drawdown: number
    max_drawdown_points: number | null
  }> {
    const params = new URLSearchParams()
    if (date) params.append('date', date)
    if (excludeBacktest) params.append('exclude_backtest', 'true')
    if (backtestRunId) params.append('backtest_run_id', backtestRunId)
    const qs = params.toString()
    const path = qs ? `/trades/stats?${qs}` : '/trades/stats'
    return this.request(path)
  }

  async getTrades(): Promise<Trade[]> {
    const response = await this.request<{ open_trades: Trade[] }>('/trades')
    return response.open_trades
  }

  async closeTrade(tradeId: string, quantity?: number): Promise<{ status: string }> {
    const url = quantity
      ? `/trades/${tradeId}/close?quantity=${quantity}`
      : `/trades/${tradeId}/close`
    const result = await this.request<{ status: string }>(url, { method: 'POST' }, true)
    if (result.status === 'partial_close') {
      toast.success(`Closed ${quantity} contract(s)`)
    } else if (result.status === 'partial_close_initiated') {
      // Live bracketed partial close is async — the MKT is placed; the card
      // updates when the fill lands (TradePartialCloseEvent over the WS).
      toast.success(`Closing ${quantity} contract(s) — awaiting fill`)
    } else {
      toast.success('Trade closed successfully')
    }
    return result
  }

  async closeAllTrades(excludeBacktest?: boolean): Promise<{ count: number }> {
    const params = new URLSearchParams()
    if (excludeBacktest !== undefined) params.set('exclude_backtest', String(excludeBacktest))
    const qs = params.toString()
    const path = qs ? `/trades/close-all?${qs}` : '/trades/close-all'
    const result = await this.request<{ count: number }>(
      path,
      { method: 'POST' },
      true,
    )
    toast.success(`Closed ${result.count || 0} trade(s)`)
    return result
  }

  async getTradeLogs(tradeId: string): Promise<{
    trade_id: string
    backtest_run_id: string | null
    logs: Array<{
      id: string
      log: string
      context_time_at: string
      created_at: string
    }>
  }> {
    return this.request(`/trades/${tradeId}/logs`)
  }

  async getPendingOrders(): Promise<{
    pending_trades: Position[]
    count: number
  }> {
    return this.request('/trades/pending')
  }

  async cancelPendingOrder(tradeId: string): Promise<void> {
    await this.request(`/trades/${tradeId}/cancel`, { method: 'POST' }, true)
    toast.success('Pending order cancelled')
  }

  async approvePendingApprovalTrade(
    tradeId: string,
    limitPrice?: number,
  ): Promise<{ status: string; trade_id: string; limit_price: number }> {
    const body = limitPrice !== undefined ? { limit_price: limitPrice } : {}
    const res = await this.request<{ status: string; trade_id: string; limit_price: number }>(
      `/trades/${tradeId}/approve`,
      { method: 'POST', body: JSON.stringify(body) },
      true,
    )
    toast.success('Trade approved — LMT placed at IBKR')
    return res
  }

  async updatePendingOrder(tradeId: string, updates: {
    direction?: string
    limit_price?: number
    price_profit_target?: number | null
    price_stop_loss?: number | null
    quantity?: number
    targets?: { points: number; quantity: number; level?: string }[]
  }): Promise<void> {
    await this.request(`/trades/${tradeId}/pending`, {
      method: 'PATCH',
      body: JSON.stringify(updates),
    }, true)
  }

  async updatePriceProfitTarget(tradeId: string, priceProfitTarget: number | null): Promise<void> {
    await this.request(`/trades/${tradeId}/price-profit-target`, {
      method: 'PATCH',
      body: JSON.stringify({ price_profit_target: priceProfitTarget }),
    }, true)
    if (priceProfitTarget === null) {
      toast.success('Profit target removed')
    } else {
      toast.success(`Profit target set to $${priceProfitTarget.toFixed(2)}`)
    }
  }

  async updateTargets(
    tradeId: string,
    targets: { points: number; quantity: number; level?: string }[],
  ): Promise<void> {
    await this.request(`/trades/${tradeId}/price-profit-target`, {
      method: 'PATCH',
      body: JSON.stringify({ targets }),
    }, true)
    toast.success(`${targets.length} take profit target${targets.length !== 1 ? 's' : ''} set`)
  }

  async updatePriceStopLoss(
    tradeId: string,
    priceStopLoss: number | null,
    stopLevel?: string,
  ): Promise<void> {
    await this.request(`/trades/${tradeId}/price-stop-loss`, {
      method: 'PATCH',
      body: JSON.stringify({ price_stop_loss: priceStopLoss, stop_level: stopLevel ?? null }),
    }, true)
    if (priceStopLoss !== null) {
      toast.success(`Stop loss set to $${priceStopLoss.toFixed(2)}`)
    } else {
      toast.success(`Stop loss cleared`)
    }
  }

  async getTickerPrice(ticker: string): Promise<{ ticker: string; price: number }> {
    return this.request(`/trades/price/${ticker}`)
  }

  async openManualTrade(params: {
    ticker: string
    direction: string
    price: number
    quantity?: number
    order_type?: 'market' | 'limit'
    targets?: { points: number; quantity: number }[]
    price_stop_loss?: number
    stop_level?: string
  }): Promise<Trade> {
    return this.request('/trades/manual', {
      method: 'POST',
      body: JSON.stringify(params),
    }, true)
  }

  async getActiveGaps(): Promise<
    Array<{
      ticker: string
      distance: number
      direction: 'up' | 'down'
      fill_price: number
      created_at: string
    }>
  > {
    return this.request('/gaps/active')
  }

  async getCurrentGap(ticker: string): Promise<
    {
      ticker: string
      distance: number
      direction: 'up' | 'down'
      fill_price: number
      created_at: string
    } | null
  > {
    return this.request(`/gaps/current?ticker=${ticker}`)
  }

  async getGapForDate(ticker: string, date: string): Promise<
    {
      distance: number
      direction: 'up' | 'down'
      fill_price: number
      filled_at: string | null
    } | null
  > {
    const res = await this.request<{
      items: Array<{
        distance: number
        direction: 'up' | 'down'
        fill_price: number
        filled_at: string | null
      }>
    }>(`/gaps/history?ticker=${ticker}&start_date=${date}&end_date=${date}&limit=1`)
    return res.items[0] ?? null
  }

  async getGapHistory(ticker: string, limit?: number): Promise<{
    items: Array<{
      id: string
      ticker: string
      distance: number
      direction: string
      fill_price: number
      filled_at: string | null
      created_at: string
    }>
    count: number
    limit: number
  }> {
    const params = new URLSearchParams({ ticker })
    if (limit) params.append('limit', String(limit))
    return this.request(`/gaps/history?${params}`)
  }

  async getAlerts(
    limit = 100,
    offset = 0,
    alertType?: string,
    startDate?: string,
    endDate?: string,
    profileName?: string,
    hoursFilter?: string,
    excludeBacktest?: boolean,
    backtestRunId?: string,
    native?: boolean,
  ): Promise<{ items: Alert[]; source_filter: SourceFilterInfo | null }> {
    let path = `/alerts?limit=${limit}&offset=${offset}`
    if (alertType) {
      path += `&alert_type=${alertType}`
    }
    if (native) {
      path += `&native=true`
    }
    if (startDate) {
      path += `&start_date=${startDate}`
    }
    if (endDate) {
      path += `&end_date=${endDate}`
    }
    if (profileName) {
      path += `&profile_name=${encodeURIComponent(profileName)}`
    }
    if (hoursFilter) {
      path += `&hours_filter=${hoursFilter}`
    }
    if (excludeBacktest !== undefined) {
      path += `&exclude_backtest=${excludeBacktest}`
    }
    if (backtestRunId) {
      path += `&backtest_run_id=${backtestRunId}`
    }
    const response = await this.request<{
      items: Alert[]
      count: number
      source_filter: SourceFilterInfo | null
    }>(path)
    return { items: response.items, source_filter: response.source_filter ?? null }
  }

  async getAlertCoverage(silent = false): Promise<AlertCoverage> {
    return this.request('/alerts/coverage', undefined, false, silent)
  }

  async setAlertNotify(
    alert: string,
    ticker: string,
    notify: boolean,
  ): Promise<{ alert: string; ticker: string; notify: boolean }> {
    return this.request('/alerts/coverage/notify', {
      method: 'PUT',
      body: JSON.stringify({ alert, ticker, notify }),
    })
  }

  async getLevels(ticker: string, date?: string): Promise<Level[]> {
    const q = date ? `?ticker=${ticker}&date=${date}` : `?ticker=${ticker}`
    const res = await this.request<{ items: Level[]; count: number }>(`/levels/current${q}`)
    return res.items
  }

  async getConfluenceConfig(): Promise<ConfluenceConfig> {
    return this.request('/settings/confluence')
  }

  async updateConfluenceConfig(config: ConfluenceConfig): Promise<ConfluenceConfig> {
    return this.request('/settings/confluence', {
      method: 'PUT',
      body: JSON.stringify(config),
    })
  }

  async getConfluenceLevelCatalog(): Promise<LevelCatalog> {
    return this.request('/settings/confluence/levels-catalog')
  }

  async getAssessment(
    mnqDirection: 'long' | 'short',
    mesDirection: 'long' | 'short',
    at?: string,
    exclude?: string[],
    require?: string[],
  ): Promise<AssessmentReport> {
    let path = `/assess?mnq_direction=${mnqDirection}&mes_direction=${mesDirection}`
    if (at) {
      path += `&at=${encodeURIComponent(at)}`
    }
    for (const key of exclude ?? []) {
      path += `&exclude=${encodeURIComponent(key)}`
    }
    for (const key of require ?? []) {
      path += `&require=${encodeURIComponent(key)}`
    }
    return this.request<AssessmentReport>(path)
  }

  async getScenariosConfig(): Promise<ScenariosConfig> {
    return this.request('/settings/scenarios')
  }

  async updateScenariosConfig(config: ScenariosConfig): Promise<ScenariosConfig> {
    return this.request('/settings/scenarios', {
      method: 'PUT',
      body: JSON.stringify(config),
    })
  }

  async getCandles(ticker: string, date: string, interval = 5): Promise<Candle[]> {
    const res = await this.request<{ items: Candle[]; count: number }>(
      `/candles/${ticker}?date=${date}&interval=${interval}`,
    )
    return res.items
  }

  async getZones(
    ticker: string,
    startDate?: string,
    endDate?: string,
    includeInvalidated?: boolean,
  ): Promise<Zone[]> {
    let path = `/zones/current?ticker=${ticker}`
    if (startDate) {
      path += `&start_date=${startDate}`
    }
    if (endDate) {
      path += `&end_date=${endDate}`
    }
    if (includeInvalidated) {
      path += '&include_invalidated=true'
    }
    const response = await this.request<{ items: Zone[]; count: number }>(path)
    return response.items
  }

  async getZonesByTvids(tvids: string[]): Promise<Zone[]> {
    if (tvids.length === 0) return []
    const response = await this.request<{ items: Zone[]; count: number }>('/zones/by-tvids', {
      method: 'POST',
      body: JSON.stringify(tvids),
    })
    return response.items
  }

  async runBacktest(config: BacktestRequest, signal?: AbortSignal): Promise<{
    run_id: string
    date_range_start: string
    date_range_end: string
    error?: string
    price_coverage?: Array<{
      date: string
      expected_points: number
      covered_points: number
      coverage_pct: number
      check_range: string
      significant_gaps: Array<
        { start: string; end: string; duration: string; missing_points: number }
      >
      minor_gap_count: number
      minor_missing_points: number
    }>
    context_data?: Array<import('@/types/backtest').ContextDataDay>
    summary?: import('@/types/backtest').BacktestSummary
  }> {
    try {
      return await this.request('/backtest', {
        method: 'POST',
        body: JSON.stringify(config),
        signal,
      })
    } catch (e) {
      const err = e as {
        status?: number
        body?: { detail?: import('@/types/backtest').EmatagPrimeStale }
      }
      if (err?.status === 409 && err.body?.detail?.error === 'ematag_prime_stale') {
        const { EmatagPrimeStaleError } = await import('@/types/backtest')
        throw new EmatagPrimeStaleError(err.body.detail)
      }
      throw e
    }
  }

  /**
   * Check data availability for a backtest BEFORE running it.
   * Returns profile-aware validation with detailed requirements.
   */
  async checkAvailability(
    profileName: string,
    startDate: string,
    endDate?: string,
  ): Promise<DataAvailabilityResponse> {
    const params = new URLSearchParams({
      profile_name: profileName,
      start_date: startDate,
    })
    if (endDate) params.append('end_date', endDate)
    // Use cache: no-store to prevent browser caching stale results
    return this.request(`/backtest/check-availability?${params}`, { cache: 'no-store' })
  }

  /**
   * Check if the market is closed on a specific date.
   */
  async checkMarketClosed(date: string, ticker: string): Promise<{
    is_closed: boolean
    reason: string | null
  }> {
    return this.request(`/trades/market-status?date=${date}&ticker=${ticker}`)
  }

  async getTradingProfiles(): Promise<{ profiles: TradingProfile[]; total: number }> {
    return this.request('/trading-profiles')
  }

  async getActiveProfile(): Promise<TradingProfile> {
    return this.request('/trading-profiles/active')
  }

  async getTradingProfile(name: string): Promise<TradingProfile> {
    return this.request(`/trading-profiles/${encodeURIComponent(name)}`)
  }

  async createTradingProfile(profile: TradingProfileCreate): Promise<TradingProfile> {
    const result = await this.request<TradingProfile>('/trading-profiles', {
      method: 'POST',
      body: JSON.stringify(profile),
    }, true)
    toast.success(`Profile "${profile.name}" created`)
    return result
  }

  async updateTradingProfile(name: string, updates: TradingProfileUpdate): Promise<TradingProfile> {
    const result = await this.request<TradingProfile>(
      `/trading-profiles/${encodeURIComponent(name)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(updates),
      },
      true,
    )
    toast.success(`Profile "${name}" updated`)
    return result
  }

  async deleteTradingProfile(name: string): Promise<void> {
    await this.request(`/trading-profiles/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }, true)
    toast.success(`Profile "${name}" deleted`)
  }

  async activateTradingProfile(name: string): Promise<TradingProfile> {
    const result = await this.request<TradingProfile>(
      `/trading-profiles/${encodeURIComponent(name)}/activate`,
      {
        method: 'POST',
      },
      true,
    )
    toast.success(`Profile "${name}" activated for live trading`)
    return result
  }

  async duplicateTradingProfile(
    name: string,
    duplicate: TradingProfileDuplicate,
  ): Promise<TradingProfile> {
    const result = await this.request<TradingProfile>(
      `/trading-profiles/${encodeURIComponent(name)}/duplicate`,
      {
        method: 'POST',
        body: JSON.stringify(duplicate),
      },
      true,
    )
    toast.success(`Profile "${duplicate.new_name}" created from "${name}"`)
    return result
  }

  async getBacktestRuns(
    limit = 50,
    offset = 0,
    status?: string,
    lightweight = false,
    groupId?: string,
  ): Promise<BacktestRunListResponse> {
    let path = `/backtest/runs?limit=${limit}&offset=${offset}`
    if (status) {
      path += `&status=${status}`
    }
    if (lightweight) {
      path += '&lightweight=true'
    }
    if (groupId) {
      path += `&group_id=${groupId}`
    }
    return this.request(path)
  }

  async getLatestBacktestForDate(
    date: string,
  ): Promise<{ id: string; completed_at: string } | null> {
    return this.request(`/backtest/runs/latest-for-date?date=${date}`)
  }

  async getBacktestRun(runId: string, lightweight = false): Promise<BacktestRun> {
    const path = lightweight
      ? `/backtest/runs/${runId}?lightweight=true`
      : `/backtest/runs/${runId}`
    return this.request(path)
  }

  async getBacktestRunDetails(
    runId: string,
  ): Promise<
    {
      data_availability: BacktestRun['data_availability']
    }
  > {
    return this.request(`/backtest/runs/${runId}/details`)
  }

  async cancelBacktestRun(runId: string): Promise<void> {
    return this.request(`/backtest/runs/${runId}/cancel`, { method: 'POST' })
  }

  async exportBacktest(
    runId: string,
  ): Promise<{ blob: Blob; filename: string; anomalyCount: number }> {
    const url = `${this.baseURL}/backtest/runs/${runId}/export`
    const headers: Record<string, string> = {}
    const token = await getAccessToken()
    if (token) {
      headers['Authorization'] = `Bearer ${token}`
    }
    const response = await fetch(url, { headers })
    if (!response.ok) {
      throw new Error(`Export failed: HTTP ${response.status}`)
    }
    const blob = await response.blob()
    const cd = response.headers.get('Content-Disposition') || ''
    const match = cd.match(/filename="?([^"]+)"?/)
    const filename = match?.[1] || `backtest_${runId}.xlsx`
    const anomalyCount = parseInt(response.headers.get('X-Anomaly-Count') || '0', 10)
    return { blob, filename, anomalyCount }
  }

  async getTradeExecutions(tradeId: string): Promise<{
    trade_id: string
    executions: Array<{
      id: string
      ibkr_exec_id: string
      ibkr_order_id: number
      keryx_trade_id: string | null
      ticker: string
      side: string
      quantity: number
      price: number
      avg_price: number
      exchange: string
      commission: number | null
      realized_pnl: number | null
      client_id: number | null
      executed_at: string
    }>
  }> {
    return this.request(`/trades/${tradeId}/executions`)
  }

  async getBrokerExecutions(date: string): Promise<{
    date: string
    executions: Array<{
      id: string
      ibkr_exec_id: string
      ibkr_order_id: number
      keryx_trade_id: string | null
      ticker: string
      side: string
      quantity: number
      price: number
      avg_price: number
      exchange: string
      commission: number | null
      realized_pnl: number | null
      client_id: number | null
      executed_at: string
      trade_direction: string | null
    }>
    count: number
  }> {
    return this.request(`/broker/executions?date=${date}`)
  }

  async syncBrokerExecutions(ticker = ''): Promise<{ synced: number }> {
    const params = ticker ? `?ticker=${ticker}` : ''
    return this.request(`/broker/executions/sync${params}`, { method: 'POST' })
  }

  async getBrokerOrders(date: string): Promise<{
    date: string
    orders: Array<{
      id: string
      ibkr_perm_id: number
      ibkr_order_id: number
      keryx_trade_id: string | null
      ticker: string
      contract_ticker: string | null
      action: string
      order_type: string
      quantity: number
      limit_price: number | null
      aux_price: number | null
      tif: string | null
      ibkr_parent_order_id: number | null
      transmit: boolean | null
      outside_rth: boolean | null
      client_id: number | null
      status: string
      filled_qty: number
      remaining_qty: number
      avg_fill_price: number | null
      submitted_at: string
      last_status_at: string
    }>
    count: number
  }> {
    return this.request(`/broker/orders?date=${date}`)
  }

  async syncBrokerOrders(): Promise<{ synced: number }> {
    return this.request('/broker/orders/sync', { method: 'POST' })
  }

  async getBrokerPositions(): Promise<{
    positions: Array<{
      ticker: string
      quantity: number
      avg_cost: number
      unrealized_pnl: number
    }>
    connected: boolean
  }> {
    return this.request('/broker/positions', undefined, false, true)
  }

  async getOpenPositionFills(): Promise<{
    positions: Array<{
      ticker: string
      ibkr_quantity: number
      ibkr_avg_cost: number
      ibkr_unrealized_pnl: number
      keryx_quantity: number
      mismatch: boolean
    }>
    fills: Array<{
      id: string
      ibkr_exec_id: string
      ibkr_order_id: number
      keryx_trade_id: string | null
      ticker: string
      side: string
      quantity: number
      price: number
      executed_at: string
      trade_direction: string | null
      trade_entry_price: number | null
      trade_status: string | null
    }>
    connected: boolean
  }> {
    return this.request('/broker/open-position-fills', undefined, false, true)
  }

  async getPositionReconciliation(): Promise<{
    mismatches: Array<{
      ticker: string
      ibkr_quantity: number
      keryx_quantity: number
      difference: number
    }>
    connected: boolean
  }> {
    return this.request('/broker/reconciliation', undefined, false, true)
  }

  async getBrokerDailyPnl(date: string): Promise<{
    date: string
    realized_pnl: number
    commission: number
    net_pnl: number
    points: number
    unlinked_fill_count: number
  }> {
    return this.request(`/broker/daily-pnl?date=${date}`)
  }

  private async getAuthHeaders(): Promise<Record<string, string>> {
    const token = await getAccessToken()
    return token ? { Authorization: `Bearer ${token}` } : {}
  }

  /**
   * A long backfill can outlast the reverse proxy, which answers with its own HTML
   * page. Parsing that as JSON reported "Unexpected token '<'" and hid the real
   * cause — the request timed out while the write completed server-side.
   */
  private async errorFromResponse(response: Response): Promise<Error> {
    const body = await response.text()
    try {
      const parsed = JSON.parse(body)
      return new Error(parsed.message || parsed.detail || `HTTP ${response.status}`)
    } catch {
      if (response.status === 504 || response.status === 524) {
        return new Error(
          `HTTP ${response.status}: the request timed out at the proxy. The upload may `
            + `still be running server-side — check before retrying.`,
        )
      }
      return new Error(`HTTP ${response.status}: ${response.statusText || 'request failed'}`)
    }
  }

  async previewBackfillUpload(file: File, dataType?: string): Promise<{
    filename: string
    data_type: string
    total_rows: number
    date_range: { start: string; end: string }
    sample_rows: Record<string, string>[]
    settings: Record<string, string> | null
    coverage: {
      ticker: string
      source: string
      name: string
      csv_rows: number
      csv_median_spacing_s: number
      live_rows_in_range: number
      rows_that_would_insert: number
    }[]
  }> {
    const formData = new FormData()
    formData.append('file', file)

    const url = dataType
      ? `${this.baseURL}/alerts/backfill/preview?data_type=${dataType}`
      : `${this.baseURL}/alerts/backfill/preview`

    const authHeaders = await this.getAuthHeaders()
    const response = await fetch(url, {
      method: 'POST',
      headers: authHeaders,
      body: formData,
    })

    if (!response.ok) {
      throw await this.errorFromResponse(response)
    }

    return response.json()
  }

  async uploadBackfill(file: File, dataType?: string): Promise<{
    filename: string
    data_type: string
    total_rows: number
    inserted: number
    skipped_already_covered: number
    skipped_duplicates: number
    skipped_zero_price: number
    errors: number
    date_range: { start: string; end: string }
  }> {
    const formData = new FormData()
    formData.append('file', file)

    const url = dataType
      ? `${this.baseURL}/alerts/backfill/upload?data_type=${dataType}`
      : `${this.baseURL}/alerts/backfill/upload`

    const authHeaders = await this.getAuthHeaders()
    const response = await fetch(url, {
      method: 'POST',
      headers: authHeaders,
      body: formData,
    })

    if (!response.ok) {
      throw await this.errorFromResponse(response)
    }

    return response.json()
  }
  async getNotificationsConfig(): Promise<NotificationsConfig> {
    return this.request('/settings/notifications')
  }

  async updateNotificationsConfig(config: NotificationsConfig): Promise<NotificationsConfig> {
    return this.request('/settings/notifications', {
      method: 'PUT',
      body: JSON.stringify(config),
    })
  }

  async getPhoneticDefaults(): Promise<PhoneticDefaults> {
    return this.request('/settings/notifications/phonetic-defaults')
  }
}

export const api = new KeryxAPI()
