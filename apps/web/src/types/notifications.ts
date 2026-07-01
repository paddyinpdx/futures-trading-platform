export type PushPriority = 'waking' | 'all_hours' | 'critical'
export type VoiceRole = 'scheduled' | 'bullish' | 'bearish' | 'default'

export interface EventNotify {
  tts: boolean
  push: boolean
  push_priority: PushPriority
}

export interface TimeCondition {
  type: 'time_of_day'
  time: string
  days: string[]
  skip_holidays: boolean
  early_close_only: boolean
  skip_early_close: boolean
}

export interface CustomRule {
  id: string
  name: string
  message: string
  tts: boolean
  push: boolean
  push_priority: PushPriority
  voice: VoiceRole
  condition: TimeCondition
  enabled: boolean
}

export interface WakingHours {
  enabled: boolean
  start: string
  end: string
}

export interface NotificationsConfig {
  waking_hours: WakingHours
  voices: Record<VoiceRole, string>
  events: Record<string, EventNotify>
  custom_rules: CustomRule[]
}
