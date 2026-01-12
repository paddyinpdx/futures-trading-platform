import type { Position, PositionsPnL, Trade, Alert, Level, Condition, SystemStatus, DailyReport, SimulationStatus, TradingProfile, TradingProfileCreate, TradingProfileUpdate, TradingProfileDuplicate, ProfileType, ActiveProfiles, BacktestRun, BacktestRunListResponse, BacktestRequest, PreflightResponse } from './types'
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
    }>('/positions/open')
    return {
      positions: response.positions,
      current_price: response.current_price,
      open_price: response.open_price,
      open_price_timestamp: response.open_price_timestamp,
      ticker_prices: response.ticker_prices
    }
  }

  async getClosedPositions(): Promise<Position[]> {
    const response = await this.request<{ positions: Position[] }>('/positions/closed')
    return response.positions
  }

  async getHistoricalPositions(date?: string): Promise<Position[]> {
    const path = date ? `/positions/history?date=${date}` : '/positions/history'
    const response = await this.request<{ positions: Position[] }>(path)
    return response.positions
  }

  async getPositionsSummary(): Promise<PositionsPnL> {
    return this.request('/positions/summary')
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
    spx_profit_target?: number | null
    spx_stop_loss?: number | null
    spx_breakeven_price?: number | null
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

  async updateSPXProfitTarget(tradeId: string, spxProfitTarget: number | null): Promise<void> {
    await this.request(`/trades/${tradeId}/spx-profit-target`, {
      method: 'PATCH',
      body: JSON.stringify({ spx_profit_target: spxProfitTarget }),
    }, true)
    if (spxProfitTarget === null) {
      toast.success('SPX profit target removed')
    } else {
      toast.success(`SPX profit target set to $${spxProfitTarget.toFixed(2)}`)
    }
  }

  async updateSPXStopLoss(tradeId: string, spxStopLoss: number | null): Promise<void> {
    await this.request(`/trades/${tradeId}/spx-stop-loss`, {
      method: 'PATCH',
      body: JSON.stringify({ spx_stop_loss: spxStopLoss }),
    }, true)
    if (spxStopLoss !== null) {
      toast.success(`SPX stop loss set to $${spxStopLoss.toFixed(2)}`)
    } else {
      toast.success(`SPX stop loss cleared`)
    }
  }

  async updateOptionPriceStop(tradeId: string, optionPrice: number | null): Promise<void> {
    await this.request(`/trades/${tradeId}/option-price-stop`, {
      method: 'PATCH',
      body: JSON.stringify({ stop_loss_option_price: optionPrice }),
    }, true)
    if (optionPrice !== null) {
      toast.success(`Option stop set to $${optionPrice.toFixed(2)}`)
    } else {
      toast.success(`Option stop cleared`)
    }
  }

  async updateOptionPriceTarget(tradeId: string, optionPrice: number | null): Promise<void> {
    await this.request(`/trades/${tradeId}/option-price-target`, {
      method: 'PATCH',
      body: JSON.stringify({ profit_target_option_price: optionPrice }),
    }, true)
    if (optionPrice !== null) {
      toast.success(`Option target set to $${optionPrice.toFixed(2)}`)
    } else {
      toast.success(`Option target cleared`)
    }
  }

  async openTradeFromAlert(alertId: string): Promise<Trade> {
    return this.request(`/trades/from-alert/${alertId}`, { method: 'POST' })
  }

  async openManualTrade(params: {
    ticker: string
    account: string
    direction: string
    price: number
    entry_price_mode?: string
    target_mode?: string
    spx_profit_target?: number
    spx_stop_loss?: number
    breakeven_mode?: string
    spx_breakeven_price?: number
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

  async getOptionQuotes(ticker: string, price: number, direction: string): Promise<any> {
    return this.request(`/options/quotes?ticker=${ticker}&price=${price}&direction=${direction}`)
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

  async getIndicatorVersions(source = 'reversals'): Promise<Array<{ indicator_version: string; indicator_settings: string; count: number }>> {
    const response = await this.request<{ items: Array<{ indicator_version: string; indicator_settings: string; count: number }>, count: number }>(`/alerts/indicator-versions?source=${source}`)
    return response.items
  }

  // Levels
  async getLevels(ticker = 'SPX', date?: string): Promise<Level[]> {
    let path = `/levels/current?ticker=${ticker}`
    if (date) {
      path += `&date=${date}`
    }
    const response = await this.request<{ items: Level[], count: number }>(path)
    return response.items
  }

  async getZones(ticker = 'SPX', startDate?: string, endDate?: string): Promise<Zone[]> {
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

  async getConditions(ticker = 'SPX', limit = 100): Promise<Condition[]> {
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

  // Reports
  async getReports(limit = 30, offset = 0): Promise<Array<{ report_date: string; total_trades: number; win_rate: number; total_pnl_dollars: number }>> {
    const response = await this.request<{ items: Array<{ report_date: string; total_trades: number; win_rate: number; total_pnl_dollars: number }>, count: number }>(`/reports?limit=${limit}&offset=${offset}`)
    return response.items
  }

  async getReport(date?: string): Promise<DailyReport> {
    const path = date ? `/reports/daily?report_date=${date}` : '/reports/daily'
    return this.request(path)
  }

  async triggerEOD(): Promise<DailyReport> {
    return this.request('/reports/eod', { method: 'POST' })
  }

  // Backtest
  async runBacktest(config: any): Promise<any> {
    return this.request('/backtest', {
      method: 'POST',
      body: JSON.stringify(config),
    })
  }

  // Replay
  async startReplay(params: { start_time: string; end_time: string; speed?: number }): Promise<{ session_id: string }> {
    const result = await this.request<{ session_id: string }>('/simulation/start', {
      method: 'POST',
      body: JSON.stringify(params),
    }, true)
    toast.success('Replay started')
    return result
  }

  async pauseReplay(): Promise<void> {
    await this.request('/simulation/pause', { method: 'PATCH' }, true)
    toast.success('Replay paused')
  }

  async resumeReplay(): Promise<void> {
    await this.request('/simulation/resume', { method: 'PATCH' }, true)
    toast.success('Replay resumed')
  }

  async stopReplay(): Promise<void> {
    await this.request('/simulation/stop', { method: 'PATCH' }, true)
    toast.success('Replay stopped')
  }

  async setReplaySpeed(speed: number): Promise<void> {
    await this.request('/simulation/speed', {
      method: 'PATCH',
      body: JSON.stringify({ speed }),
    }, true)
    toast.success(`Replay speed: ${speed}x`)
  }

  async getSimulationStatus(): Promise<SimulationStatus> {
    return this.request('/simulation/status')
  }

  async checkMissingData(startDate: string, endDate: string, ticker = 'SPX'): Promise<any> {
    return this.request(`/backtest/check-missing-data?start_date=${startDate}&end_date=${endDate}&ticker=${ticker}`)
  }

  async preflightCheck(date: string, endDate?: string, ticker?: string): Promise<PreflightResponse> {
    const params = new URLSearchParams({ date })
    if (endDate) params.append('end_date', endDate)
    if (ticker) params.append('ticker', ticker)
    return this.request(`/backtest/preflight?${params}`)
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
    return this.request('/webhook/alert', {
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

  async getAllActiveProfiles(): Promise<ActiveProfiles> {
    return this.request('/trading-profiles/active/all')
  }

  async getProfilesByType(profileType: ProfileType): Promise<{ profiles: TradingProfile[]; total: number }> {
    return this.request(`/trading-profiles/by-type/${profileType}`)
  }

  async activateProfileForType(name: string, profileType: ProfileType): Promise<TradingProfile> {
    const result = await this.request<TradingProfile>(
      `/trading-profiles/${encodeURIComponent(name)}/activate/${profileType}`,
      { method: 'POST' },
      true
    )
    toast.success(`Profile "${name}" activated for ${profileType} trades`)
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

  async getBacktestRunTrades(runId: string): Promise<{ trades: Trade[]; total: number }> {
    return this.request(`/backtest/runs/${runId}/trades`)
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
      ? `${this.baseURL}/backfill/preview?data_type=${dataType}`
      : `${this.baseURL}/backfill/preview`

    const response = await fetch(url, {
      method: 'POST',
      body: formData,
    })

    if (!response.ok) {
      const error = await response.json()
      throw new Error(error.detail || `HTTP ${response.status}`)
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
      ? `${this.baseURL}/backfill/upload?data_type=${dataType}`
      : `${this.baseURL}/backfill/upload`

    const response = await fetch(url, {
      method: 'POST',
      body: formData,
    })

    if (!response.ok) {
      const error = await response.json()
      throw new Error(error.detail || `HTTP ${response.status}`)
    }

    return response.json()
  }
}

export const api = new KeryxAPI()
