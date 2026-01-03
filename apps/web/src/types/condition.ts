export interface Condition {
  id: string
  ticker: string
  timestamp: string
  opinion_score: number
  overextension: number | null
  momentum_state: string | null
  volatility_percentile: number | null
  price_deviation: number | null
  volume_surge: boolean | null
  price_structure: string | null
  time_multiplier: number | null
  session_progress: number | null
  source: string | null
  version: string | null
}
