export interface Zone {
  zone_type: string
  direction: string
  top: number
  bottom: number
  timestamp: string
  source: string
  ticker?: string
  health?: number
  tvid?: string | null
  tv_alert_message?: string
  invalidated_at?: string | null
}
