export interface TunnelStatus {
  healthy: boolean
  configured: boolean
  error?: string
}

export interface SystemStatus {
  status: string
  tts_available: boolean
  database_connected: boolean
  trading_enabled: boolean
  connected_clients: number
  mock_time_enabled: boolean
  mock_time?: string
  gaps: Array<{
    ticker: string
    distance: number
    direction: string
    fill_price: number
    created_at: string
  }>
  tunnel?: TunnelStatus
}
