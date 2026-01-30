import yaml from 'js-yaml'

export interface QuietPeriod {
  start: { hour: number; minute: number }
  end: { hour: number; minute: number }
  days: number[] // 0=Mon, 1=Tue, etc.
}

export interface Announcement {
  time: { hour: number; minute: number }
  message: string
  days: number[]
  skipHolidays: boolean
  skipEarlyClose: boolean
  earlyCloseOnly: boolean
}

export interface VoiceConfig {
  voices: {
    scheduled: string
    bullish: string
    bearish: string
    default: string
  }
  alertsStartTime: { hour: number; minute: number } | null
  quietPeriods: QuietPeriod[]
  announcements: Announcement[]
  holidays: Set<string>
  earlyClose: Set<string>
}

const DAY_MAP: Record<string, number> = {
  mon: 0,
  tue: 1,
  wed: 2,
  thu: 3,
  fri: 4,
  sat: 5,
  sun: 6,
}

// Shape of raw YAML config
interface RawVoiceConfig {
  voices?: {
    scheduled?: string
    bullish?: string
    bearish?: string
    default?: string
  }
  alerts_start_time?: string
  quiet_periods?: Array<{
    start: string
    end: string
    days?: string[]
  }>
  announcements?: Array<{
    time: string
    message: string
    days?: string[]
    skip_holidays?: boolean
    skip_early_close?: boolean
    early_close_only?: boolean
  }>
  holidays?: string[]
  early_close?: string[]
}

function log(message: string) {
  const timestamp = new Date().toLocaleString('en-US', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
  console.log(`[${timestamp}] ${message}`)
}

class ConfigService {
  private config: VoiceConfig | null = null

  async load(): Promise<VoiceConfig> {
    try {
      log('Loading config/voice.yml...')
      const response = await fetch('/config/voice.yml')
      const text = await response.text()
      const raw = yaml.load(text) as RawVoiceConfig

      const config: VoiceConfig = {
        voices: {
          scheduled: raw.voices?.scheduled || 'bm_daniel',
          bullish: raw.voices?.bullish || 'af_heart',
          bearish: raw.voices?.bearish || 'am_onyx',
          default: raw.voices?.default || 'af_sarah',
        },
        alertsStartTime: null,
        quietPeriods: [],
        announcements: [],
        holidays: new Set<string>(),
        earlyClose: new Set<string>(),
      }

      // Parse alerts start time
      if (raw.alerts_start_time) {
        const [hour, minute] = raw.alerts_start_time.split(':').map(Number)
        config.alertsStartTime = { hour, minute }
      }

      // Parse quiet periods
      for (const item of raw.quiet_periods || []) {
        const [startH, startM] = item.start.split(':').map(Number)
        const [endH, endM] = item.end.split(':').map(Number)
        const days = (item.days || ['mon', 'tue', 'wed', 'thu', 'fri']).map(
          (d: string) => DAY_MAP[d.toLowerCase()],
        )

        config.quietPeriods.push({
          start: { hour: startH, minute: startM },
          end: { hour: endH, minute: endM },
          days,
        })
      }

      // Parse announcements
      for (const item of raw.announcements || []) {
        const [hour, minute] = item.time.split(':').map(Number)
        const days = (item.days || ['mon', 'tue', 'wed', 'thu', 'fri']).map(
          (d: string) => DAY_MAP[d.toLowerCase()],
        )

        config.announcements.push({
          time: { hour, minute },
          message: item.message,
          days,
          skipHolidays: item.skip_holidays || false,
          skipEarlyClose: item.skip_early_close || false,
          earlyCloseOnly: item.early_close_only || false,
        })
      }

      // Parse holidays
      for (const d of raw.holidays || []) {
        config.holidays.add(String(d))
      }

      // Parse early close days
      for (const d of raw.early_close || []) {
        config.earlyClose.add(String(d))
      }

      this.config = config

      log(
        `Config loaded: ${config.announcements.length} announcements, `
          + `${config.holidays.size} holidays, ${config.earlyClose.size} early close days, `
          + `${config.quietPeriods.length} quiet periods`,
      )

      // Log quiet periods
      for (const period of config.quietPeriods) {
        const days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
        const dayStr = period.days.map((d) => days[d]).join(', ')
        log(
          `  Quiet period: ${String(period.start.hour).padStart(2, '0')}:${
            String(period.start.minute).padStart(2, '0')
          } - `
            + `${String(period.end.hour).padStart(2, '0')}:${
              String(period.end.minute).padStart(2, '0')
            } [${dayStr}]`,
        )
      }

      return config
    } catch (error) {
      console.error('Failed to load config:', error)
      throw error
    }
  }

  getConfig(): VoiceConfig | null {
    return this.config
  }

  isQuietTime(now: Date = new Date()): boolean {
    if (!this.config) return false

    const currentTime = { hour: now.getHours(), minute: now.getMinutes() }
    const weekday = now.getDay() === 0 ? 6 : now.getDay() - 1 // Convert Sunday=0 to Sunday=6

    for (const period of this.config.quietPeriods) {
      if (!period.days.includes(weekday)) continue

      const start = period.start
      const end = period.end

      const currentMinutes = currentTime.hour * 60 + currentTime.minute
      const startMinutes = start.hour * 60 + start.minute
      const endMinutes = end.hour * 60 + end.minute

      // Handle overnight periods (e.g., 22:00 - 06:00)
      if (startMinutes <= endMinutes) {
        if (currentMinutes >= startMinutes && currentMinutes <= endMinutes) {
          return true
        }
      } else {
        if (currentMinutes >= startMinutes || currentMinutes <= endMinutes) {
          return true
        }
      }
    }

    return false
  }

  isHoliday(date: Date = new Date()): boolean {
    if (!this.config) return false
    const dateStr = date.toISOString().split('T')[0]
    return this.config.holidays.has(dateStr)
  }

  isEarlyClose(date: Date = new Date()): boolean {
    if (!this.config) return false
    const dateStr = date.toISOString().split('T')[0]
    return this.config.earlyClose.has(dateStr)
  }

  shouldAnnounce(announcement: Announcement, now: Date = new Date()): boolean {
    const weekday = now.getDay() === 0 ? 6 : now.getDay() - 1

    if (!announcement.days.includes(weekday)) return false
    if (announcement.skipHolidays && this.isHoliday(now)) return false

    const isEarly = this.isEarlyClose(now)
    if (announcement.earlyCloseOnly && !isEarly) return false
    if (announcement.skipEarlyClose && isEarly) return false

    return true
  }

  isBeforeAlertsStart(now: Date = new Date()): boolean {
    if (!this.config?.alertsStartTime) return false

    const currentMinutes = now.getHours() * 60 + now.getMinutes()
    const startMinutes = this.config.alertsStartTime.hour * 60 + this.config.alertsStartTime.minute

    return currentMinutes < startMinutes
  }

  shouldSuppressAlert(alertText: string): boolean {
    if (!this.isBeforeAlertsStart()) return false

    // Always allow trade notifications
    if (
      alertText.toLowerCase().includes('opened')
      || alertText.toLowerCase().includes('closed')
      || alertText.toLowerCase().includes('trade')
    ) {
      return false
    }

    // Always allow REV reversals
    if (
      alertText.toLowerCase().includes('rev')
      || alertText.toLowerCase().includes('reversal')
    ) {
      return false
    }

    // Suppress everything else before alerts start time
    return true
  }
}

export const configService = new ConfigService()
export { log }
