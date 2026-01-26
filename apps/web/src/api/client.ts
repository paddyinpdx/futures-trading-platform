import type { Position, PositionsPnL, Trade, Alert, Level, Condition, SystemStatus, MarketStatus, TradingProfile, TradingProfileCreate, TradingProfileUpdate, TradingProfileDuplicate, BacktestRun, BacktestRunListResponse, BacktestRequest, DataAvailabilityResponse } from './types'
import { toast } from 'sonner'

class KeryxAPI {
  private baseURL: string

  constructor() {
    // In development, use the proxy configured in vite.config.ts
    // In production, API is served from the same origin
    this.baseURL = import.meta.env.DEV ? '/api' : ''
  }

  private async request<T>(path: string, options?: RequestInit, showToast = false): Promise<T> {
    const url = `${this.baseURL}${path}`

    try {
      const response = await fetch(url, {
        ...options,
        headers: {
          'Content-Type': 'application/json',
          ...options?.headers,
        },
      })

      if (!response.ok) {
        const errorMsg = `HTTP ${response.status}: ${response.statusText}`
        if (showToast) {
          toast.error(`Request failed: ${errorMsg}`)
        }
        throw new Error(errorMsg)
      }

      const data = await response.json()
      return data
    } catch (error) {
      console.error(`API request failed: ${path}`, error)
      if (showToast && error instanceof Error) {
        toast.error(`Error: ${error.message}`)
      }
      throw error
    }
  }

  // Health Status
  async getStatus(): Promise<SystemStatus> {
    return this.request('/health')
  }

  // Market Status - SINGLE SOURCE OF TRUTH for market open/closed
  async getMarketStatus(ticker: string): Promise<MarketStatus> {
    return this.request(`/trades/market-status?ticker=${ticker}`)
  }

  // Check if a specific date is a trading day
  async isDateTradingDay(date: string, ticker: string): Promise<{ is_closed: boolean; is_trading_day: boolean; reason: string | null }> {
    return this.request(`/trades/market-status?date=${date}&ticker=${ticker}`)
  }


  // Positions
  async getOpenPositions(): Promise<{
    positions: Position[],
    current_price: number,
    open_price: number | null,
    open_price_timestamp: string | null,
    ticker_prices?: {
      [key: string]: {
        current: number | null,
        reference: number | null,
        reference_type: string
      }
    }
  }> {
    const response = await this.request<{
      positions: Position[],
      current_price: number,
      open_price: number | null,
      open_price_timestamp: string | null,
      price_time: string,
      open_positions: number,
      total_pnl_pct: number,
      total_pnl_dollars: number,
      ticker_prices?: {
        [key: string]: {
          current: number | null,
          reference: number | null,
          reference_type: string
        }
      }
    }>('/trades/open')
    return {
      positions: response.trades,
      current_price: 0, // Prices now come via WebSocket
      open_price: null,
      open_price_timestamp: null,
      ticker_prices: {} // Prices now come via WebSocket
    }
  }

  async getClosedPositions(): Promise<Position[]> {
    const response = await this.request<{ trades: Position[] }>('/trades/closed')
    return response.trades
  }

  async getHistoricalPositions(date?: string): Promise<Position[]> {
    const path = date ? `/trades/closed?date=${date}` : '/trades/closed'
    const response = await this.request<{ trades: Position[] }>(path)
    return response.trades
  }

  async getPositionsSummary(): Promise<PositionsPnL> {
    // Use new unified stats endpoint
    const stats = await this.request<{
      open_count: number
      total_trades: number
      breakeven_count: number
      total_pnl_dollars: number
      exit_breakdown: Record<string, number>
    }>('/trades/stats')
    return {
      open_count: stats.open_count,
      closed_count: stats.total_trades,
      breakeven_count: stats.breakeven_count,
      total_pnl_dollars: stats.total_pnl_dollars,
      exit_breakdown: stats.exit_breakdown
    }
  }

  async getHistoricalSummary(date: string): Promise<{
    date: string
    total_trades: number
    wins: number
    losses: number
    win_rate: number
    total_pnl_dollars: number
    total_points: number
    exit_breakdown: Record<string, number>
  }> {
    return this.request(`/trades/stats?date=${date}`)
  }

  // Full trade stats (unified endpoint) - SINGLE SOURCE OF TRUTH for all stats
  async getTradeStats(date?: string): Promise<{
    date: string
    total_trades: number
    wins: number
    losses: number
    open_count: number
    breakeven_count: number
    win_rate: number
    total_pnl_dollars: number
    total_points: number
    avg_win_dollars: number
    avg_loss_dollars: number
    profit_factor: number
    exit_breakdown: Record<string, number>
    tag_analysis: Record<string, { count: number; wins: number; total_pnl: number }>
    time_of_day_analysis: Record<string, { count: number; wins: number; win_rate: number; total_pnl: number; avg_pnl: number }>
    // Alert stats (added for backtest view)
    alerts_total: number
    alerts_traded: number
    alerts_skipped: number
  }> {
    const path = date ? `/trades/stats?date=${date}` : '/trades/stats'
    return this.request(path)
  }

  // Trades
  async getTrades(): Promise<Trade[]> {
    const response = await this.request<{ open_trades: Trade[] }>('/trades')
    return response.open_trades
  }

  async closeTrade(tradeId: string): Promise<void> {
    await this.request(`/trades/${tradeId}/close`, { method: 'POST' }, true)
    toast.success('Trade closed successfully')
  }

  async closeAllTrades(): Promise<any> {
    const result = await this.request<any>('/trades/close-all', { method: 'POST' }, true)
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

  async getPendingOrders(): Promise<{ pending_trades: any[]; count: number }> {
    return this.request('/trades/pending')
  }

  async cancelPendingOrder(tradeId: string): Promise<void> {
    await this.request(`/trades/${tradeId}/cancel`, { method: 'POST' }, true)
    toast.success('Pending order cancelled')
  }

  async updatePendingOrder(tradeId: string, updates: {
    direction?: string
    limit_price?: number
    price_profit_target?: number | null
    price_stop_loss?: number | null
    price_breakeven?: number | null
  }): Promise<void> {
    await this.request(`/trades/${tradeId}/pending`, {
      method: 'PATCH',
      body: JSON.stringify(updates)
    }, true)
  }

  async updateTradeMode(tradeId: string, mode: string): Promise<void> {
    await this.request(`/trades/${tradeId}/mode`, {
      method: 'PATCH',
      body: JSON.stringify({ mode }),
    }, true)
    toast.success(`Mode changed to ${mode}`)
  }

  async updateStopLoss(tradeId: string, stopLossPct: number, action?: string): Promise<void> {
    await this.request(`/trades/${tradeId}/stop-loss`, {
      method: 'PATCH',
      body: JSON.stringify({ stop_loss_pct: stopLossPct }),
    }, true)
    const actionText = action || 'updated'
    toast.success(`Stop loss ${actionText} to -${stopLossPct}%`)
  }

  async updateProfitTarget(tradeId: string, profitTargetPct: number | null): Promise<void> {
    await this.request(`/trades/${tradeId}/profit-target`, {
      method: 'PATCH',
      body: JSON.stringify({ profit_target_pct: profitTargetPct }),
    }, true)
    if (profitTargetPct === null) {
      toast.success('Profit target removed')
    } else {
      toast.success(`Profit target set to +${profitTargetPct}%`)
    }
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

  async updatePriceStopLoss(tradeId: string, priceStopLoss: number | null): Promise<void> {
    await this.request(`/trades/${tradeId}/price-stop-loss`, {
      method: 'PATCH',
      body: JSON.stringify({ price_stop_loss: priceStopLoss }),
    }, true)
    if (priceStopLoss !== null) {
      toast.success(`Stop loss set to $${priceStopLoss.toFixed(2)}`)
    } else {
      toast.success(`Stop loss cleared`)
    }
  }

  async openManualTrade(params: {
    ticker: string
    account: string
    direction: string
    price: number
    entry_price_mode?: string
    target_mode?: string
    price_profit_target?: number
    price_stop_loss?: number
    breakeven_mode?: string
    price_breakeven?: number
  }): Promise<Trade> {
    return this.request('/trades/manual', {
      method: 'POST',
      body: JSON.stringify(params),
    }, true)
  }

  async confirmTrade(params: {
    alert_id: string
    action: 'confirm' | 'decline'
    alert: any
    qualified_confidence: number
    qualification_tags: string[]
  }): Promise<{ status: string; trade_id?: string; alert_id: string }> {
    return this.request('/trades/confirm', {
      method: 'POST',
      body: JSON.stringify(params),
    })
  }

  async getAccounts(): Promise<{
    accounts: Array<{
      name: string
      type: string
      default_ticker: string
      enabled: boolean
      is_demo: boolean
      can_place_orders: boolean
    }>
    active_account: string
  }> {
    return this.request('/accounts')
  }

  // Schwab Auth
  async getSchwabStatus(): Promise<{ authenticated: boolean; credentials_configured?: boolean; expired?: boolean; message?: string }> {
    return this.request('/schwab/status')
  }

  async getSchwabHealth(): Promise<{ status: string; authenticated: boolean; api_connected: boolean; spx_price?: number; message: string }> {
    return this.request('/schwab/health')
  }

  getSchwabLoginUrl(): string {
    return `${this.baseURL}/schwab/login`
  }

  // Alerts
  async getAlerts(limit = 100, offset = 0, alertType?: string, startDate?: string, endDate?: string): Promise<Alert[]> {
    let path = `/alerts?limit=${limit}&offset=${offset}`
    if (alertType) {
      path += `&alert_type=${alertType}`
    }
    if (startDate) {
      path += `&start_date=${startDate}`
    }
    if (endDate) {
      path += `&end_date=${endDate}`
    }
    const response = await this.request<{ items: Alert[], count: number }>(path)
    return response.items
  }

  // Levels
  async getLevels(ticker: string, date?: string): Promise<Level[]> {
    let path = `/levels/current?ticker=${ticker}`
    if (date) {
      path += `&date=${date}`
    }
    const response = await this.request<{ items: Level[], count: number }>(path)
    return response.items
  }

  async getZones(ticker: string, startDate?: string, endDate?: string): Promise<Zone[]> {
    let path = `/zones/current?ticker=${ticker}`
    if (startDate) {
      path += `&start_date=${startDate}`
    }
    if (endDate) {
      path += `&end_date=${endDate}`
    }
    const response = await this.request<{ items: Zone[], count: number }>(path)
    return response.items
  }

  async getConditions(ticker: string, limit = 100): Promise<Condition[]> {
    const response = await this.request<{ items: Condition[], count: number }>(`/conditions/current?ticker=${ticker}&limit=${limit}`)
    return response.items
  }

  async getConditionsCriteria(): Promise<{
    volatility: { min_percentile: number; excellent_threshold: number }
    overextension: { high_threshold: number; extreme_threshold: number }
    opinion_score: { prime_threshold: number; developing_threshold: number; weak_threshold: number }
    price_deviation: { significant_threshold: number }
  }> {
    return this.request('/conditions/criteria')
  }

  // Backtest
  async runBacktest(config: any): Promise<any> {
    return this.request('/backtest', {
      method: 'POST',
      body: JSON.stringify(config),
    })
  }

  async checkMissingData(startDate: string, endDate: string, ticker: string): Promise<any> {
    return this.request(`/backtest/check-missing-data?start_date=${startDate}&end_date=${endDate}&ticker=${ticker}`)
  }

  /**
   * Check data availability for a backtest BEFORE running it.
   * Returns profile-aware validation with detailed requirements.
   */
  async checkAvailability(profileName: string, startDate: string, endDate?: string): Promise<DataAvailabilityResponse> {
    const params = new URLSearchParams({
      profile_name: profileName,
      start_date: startDate,
    })
    if (endDate) params.append('end_date', endDate)
    // Use cache: no-store to prevent browser caching stale results
    return this.request(`/backtest/check-availability?${params}`, { cache: 'no-store' })
  }

  /**
   * Get the most recent trading day (excludes weekends and market holidays).
   * Use this to set smart defaults in date pickers.
   */
  async getMostRecentTradingDay(ticker: string): Promise<{
    date: string
    today_is_trading_day: boolean
    today_closed_reason: string | null
  }> {
    return this.request(`/backtest/most-recent-trading-day?ticker=${ticker}`)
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

  async submitManualAlert(params: {
    ticker: string
    direction: 'bullish' | 'bearish'
    pattern: string
    confidence: number
    price: number
    timestamp?: string  // ISO format timestamp for historical alerts
  }): Promise<any> {
    const { ticker, direction, pattern, confidence, price, timestamp } = params
    const message = `REVM|${ticker}|${direction}|${pattern} (${confidence}%)|${price}`
    const payload: Record<string, any> = { message }
    if (timestamp) {
      payload.timestamp = timestamp
    }
    return this.request('/alerts/manual', {
      method: 'POST',
      body: JSON.stringify(payload),
    }, true)
  }

  async getRequireApproval(): Promise<{ require_approval: boolean }> {
    return this.request('/settings/require-approval')
  }

  async setRequireApproval(enabled: boolean): Promise<{ require_approval: boolean }> {
    return this.request('/settings/require-approval', {
      method: 'PATCH',
      body: JSON.stringify({ enabled }),
    })
  }

  // Trading Profiles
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
    const result = await this.request<TradingProfile>(`/trading-profiles/${encodeURIComponent(name)}`, {
      method: 'PATCH',
      body: JSON.stringify(updates),
    }, true)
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
    const result = await this.request<TradingProfile>(`/trading-profiles/${encodeURIComponent(name)}/activate`, {
      method: 'POST',
    }, true)
    toast.success(`Profile "${name}" activated for live trading`)
    return result
  }

  async duplicateTradingProfile(name: string, duplicate: TradingProfileDuplicate): Promise<TradingProfile> {
    const result = await this.request<TradingProfile>(`/trading-profiles/${encodeURIComponent(name)}/duplicate`, {
      method: 'POST',
      body: JSON.stringify(duplicate),
    }, true)
    toast.success(`Profile "${duplicate.new_name}" created from "${name}"`)
    return result
  }

  // Backtest Runs
  async getBacktestRuns(limit = 50, offset = 0, status?: string): Promise<BacktestRunListResponse> {
    let path = `/backtest/runs?limit=${limit}&offset=${offset}`
    if (status) {
      path += `&status=${status}`
    }
    return this.request(path)
  }

  async getBacktestRun(runId: string): Promise<BacktestRun> {
    return this.request(`/backtest/runs/${runId}`)
  }

  async deleteBacktestRun(runId: string): Promise<void> {
    await this.request(`/backtest/runs/${runId}`, {
      method: 'DELETE',
    }, true)
    toast.success('Backtest run deleted')
  }

  async compareBacktestRuns(runIds: string[]): Promise<{ runs: Array<{
    id: string
    name: string
    profile_name: string | null
    date_range: string
    total_trades: number
    wins: number
    losses: number
    win_rate: number
    total_pnl_dollars: number
    profit_factor: number
    max_drawdown_pct: number
  }> }> {
    return this.request('/backtest/compare', {
      method: 'POST',
      body: JSON.stringify({ run_ids: runIds }),
    })
  }

  // Updated runBacktest to use new types
  async runBacktestWithProfile(config: BacktestRequest): Promise<any> {
    return this.request('/backtest', {
      method: 'POST',
      body: JSON.stringify(config),
    })
  }

  // Backfill - CSV Upload
  async previewBackfillUpload(file: File, dataType?: string): Promise<{
    filename: string
    data_type: string
    total_rows: number
    date_range: { start: string; end: string }
    sample_rows: Record<string, string>[]
    settings: Record<string, string> | null
  }> {
    const formData = new FormData()
    formData.append('file', file)

    const url = dataType
      ? `${this.baseURL}/alerts/backfill/preview?data_type=${dataType}`
      : `${this.baseURL}/alerts/backfill/preview`

    const response = await fetch(url, {
      method: 'POST',
      body: formData,
    })

    if (!response.ok) {
      const error = await response.json()
      throw new Error(error.message || error.detail || `HTTP ${response.status}`)
    }

    return response.json()
  }

  async uploadBackfill(file: File, dataType?: string): Promise<{
    filename: string
    data_type: string
    total_rows: number
    inserted: number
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

    const response = await fetch(url, {
      method: 'POST',
      body: formData,
    })

    if (!response.ok) {
      const error = await response.json()
      throw new Error(error.message || error.detail || `HTTP ${response.status}`)
    }

    return response.json()
  }

  // Errors
  async getErrors(params?: {
    limit?: number
    severity?: string
    context?: string
    grouped?: boolean
  }): Promise<{
    errors: Array<{
      id: string
      message: string
      context: string | null
      severity: string
      error_code: string | null
      details: Record<string, unknown> | null
      traceback: string | null
      created_at: string
      count?: number // Present when grouped=true
    }>
    count: number // Number of unique errors returned
    total_count: number // Total occurrences (sum of counts)
    grouped: boolean
    filters: {
      severity: string | null
      context: string | null
      limit: number
    }
  }> {
    const searchParams = new URLSearchParams()
    if (params?.limit) searchParams.append('limit', String(params.limit))
    if (params?.severity) searchParams.append('severity', params.severity)
    if (params?.context) searchParams.append('context', params.context)
    if (params?.grouped !== undefined) searchParams.append('grouped', String(params.grouped))
    const query = searchParams.toString()
    return this.request(`/errors${query ? `?${query}` : ''}`)
  }

  async dismissError(errorId: string): Promise<{ dismissed: boolean; error_id: string }> {
    return this.request(`/errors/${errorId}`, { method: 'DELETE' })
  }

  async dismissAllErrors(): Promise<{ dismissed_count: number }> {
    return this.request('/errors', { method: 'DELETE' })
  }
}

export const api = new KeryxAPI()
