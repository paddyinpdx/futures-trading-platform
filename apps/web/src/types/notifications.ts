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
  voice: VoiceRole
  condition: TimeCondition
  enabled: boolean
}

export interface RandomMessage {
  id: string
  name: string
  message: string
  voice: VoiceRole
  /** How many times this message is spoken at random during the session. */
  qty_per_session: number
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
  /** Per-ticker mute for Range Bias Flips (futures root → enabled). ANDed with the per-TF toggle. */
  range_bias_flip_tickers: Record<string, boolean>
  /** Per-ticker mute for Range Bias Aligned Entries (futures root → enabled). ANDed with the per-HTF toggle. */
  range_bias_align_tickers: Record<string, boolean>
  custom_rules: CustomRule[]
  random_messages: RandomMessage[]
  level_cross_within_pts: number
  /** Minutes between level-cross notifications for the same level (per-level). 0 = off. */
  level_cross_cooldown_min: number
  /** Bypass the cooldown when price moved this many MNQ pts from the last fire. 0 = off. */
  level_cross_cooldown_move_pts: number
  /** Include the crossing price in the spoken level-cross TTS. */
  level_cross_include_price_in_tts: boolean
  /** MNQ pts within which multiple levels group into one confluence announcement. */
  level_cross_confluence_pts: number
  /** Min levels within confluence_pts before a cross announces. 3 = confluence only; 1 = all. */
  level_cross_min_confluence: number
  // Special-case levels (settlement, prior RTH POC) ignore every knob above and use these.
  // Not UI-editable — server-side constants, listed so the DTO type stays honest.
  /** Touch band for the special-case levels on NQ-family tickers. Not auto-scaled. */
  level_cross_special_within_mnq_pts: number
  /** Touch band for the special-case levels on ES-family tickers. */
  level_cross_special_within_mes_pts: number
  /** PT wall-clock time the special-case levels start announcing (HH:MM). */
  level_cross_special_start: string
  /** PT wall-clock time the special-case levels stop announcing (HH:MM). */
  level_cross_special_end: string
  /** Minutes between announcements for the same special-case level. No move bypass. */
  level_cross_special_cooldown_min: number
  /** Acronym (UPPER) -> spoken. Merged OVER the server defaults. */
  phonetics: Record<string, string>
  /** Whole word (lower) -> spoken. Merged OVER the server defaults. */
  word_phonetics: Record<string, string>
  /** Finest candle-close narrative TF announced; that TF + coarser fire. */
  candle_narrative_min_tf: '5m' | '15m' | '1h' | '4h'
}

/** GET /settings/notifications/phonetic-defaults — the built-in seed maps. */
export interface PhoneticDefaults {
  acronyms: Record<string, string>
  words: Record<string, string>
}
