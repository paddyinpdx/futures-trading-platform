import { useSettingsStore } from '@/stores/useSettingsStore'
import { configService, log } from './config'

function shouldPlayAlert(alertText: string): boolean {
  const settings = useSettingsStore.getState().alertSettings
  const text = alertText.toLowerCase()

  // Check trade notifications
  if (text.includes('opened') || text.includes('closed') || text.includes('trade')) {
    return settings.trade_notifications
  }

  // Check alert types
  if (text.includes('golden cross') || text.includes('death cross') || text.includes('ema')) {
    return settings.ema_crossovers
  }
  if (text.includes('vwap')) {
    return settings.vwap
  }
  if (text.includes('momentum') || text.includes('bullish') || text.includes('bearish')) {
    return settings.momentum
  }
  if (text.includes('pbr') || text.includes('reversal')) {
    return settings.pbr_reversals
  }
  if (text.includes('breakout') || text.includes('broke')) {
    return settings.breakouts
  }
  if (text.includes('bounce') || text.includes('reclaim')) {
    return settings.bounces
  }

  // Check level types
  if (text.includes('poc')) {
    return settings.poc
  }
  if (text.includes('vah') || text.includes('val')) {
    return settings.vah_val
  }
  if (text.includes('settlement') || text.includes('sett')) {
    return settings.settlement
  }
  if (text.includes('rth')) {
    return settings.rth_levels
  }
  // MA filtering - use word boundaries to avoid false positives (e.g., "manual")
  if (
    text.match(/\b(sma|ema|moving average|simple moving|exponential moving)\b/)
    || text.match(/\b\d+\s*ma\b/)
  ) { // e.g., "20 MA", "50MA"
    return settings.ma_levels
  }

  // Default: play if no specific match
  return true
}

export class AudioService {
  private context: AudioContext | null = null
  private queue: AudioBuffer[] = []
  private playing = false
  private enabled = false
  private recentAlerts: Map<string, number> = new Map() // alertText -> timestamp
  private dedupeWindow = 5000 // 5 seconds
  private currentSource: AudioBufferSourceNode | null = null

  async enable() {
    if (this.enabled) return

    try {
      this.context = new AudioContext()
      this.enabled = true
      log('Audio enabled')
    } catch (error) {
      console.error('[Audio] Failed to enable:', error)
    }
  }

  disable() {
    if (this.context) {
      this.context.close()
      this.context = null
    }
    this.enabled = false
    this.queue = []
    this.playing = false
    this.recentAlerts.clear()
    log('Audio disabled')
  }

  async play(audioBytes: ArrayBuffer, alertText?: string) {
    // Deduplicate: check if same alert was played recently
    if (alertText) {
      const now = Date.now()
      const lastPlayed = this.recentAlerts.get(alertText)
      if (lastPlayed && (now - lastPlayed) < this.dedupeWindow) {
        log(`🔇 Suppressed (duplicate): ${alertText}`)
        return
      }
      this.recentAlerts.set(alertText, now)

      // Cleanup old entries (older than 10 seconds)
      for (const [key, timestamp] of this.recentAlerts.entries()) {
        if (now - timestamp > 10000) {
          this.recentAlerts.delete(key)
        }
      }
    }

    // Check quiet period
    if (configService.isQuietTime()) {
      log(`🔇 Suppressed (quiet period): ${alertText || 'Audio'}`)
      return
    }

    // Check if alert should be suppressed before alerts start time
    if (alertText && configService.shouldSuppressAlert(alertText)) {
      log(`🔇 Suppressed (before alerts start time): ${alertText}`)
      return
    }

    // Check alert settings filter
    if (alertText && !shouldPlayAlert(alertText)) {
      log(`🔇 Suppressed (settings filter): ${alertText}`)
      return
    }

    if (!this.enabled || !this.context) {
      log('Audio not enabled, skipping playback')
      return
    }

    try {
      // Resume context if suspended (browser autoplay policy)
      if (this.context.state === 'suspended') {
        await this.context.resume()
        log('Audio context resumed')
      }

      // Decode audio data
      const buffer = await this.context.decodeAudioData(audioBytes.slice(0))

      // Add to queue
      this.queue.push(buffer)

      // Start playback if not already playing
      if (!this.playing) {
        this.playNext()
      }

      if (alertText) {
        log(`Playing audio for: ${alertText}`)
      }
    } catch (error) {
      console.error('[Audio] Failed to play:', error)
    }
  }

  private playNext() {
    if (this.queue.length === 0) {
      this.playing = false
      this.currentSource = null
      return
    }

    if (!this.context) {
      console.warn('[Audio] Context lost during playback')
      this.playing = false
      this.currentSource = null
      return
    }

    this.playing = true
    const buffer = this.queue.shift()!

    const source = this.context.createBufferSource()
    source.buffer = buffer
    source.connect(this.context.destination)
    this.currentSource = source

    source.onended = () => {
      this.currentSource = null
      this.playNext()
    }

    source.start()
  }

  clearQueue() {
    // Stop current playback
    if (this.currentSource) {
      try {
        this.currentSource.stop()
      } catch {
        // Ignore if already stopped
      }
      this.currentSource = null
    }

    // Clear queue
    this.queue = []
    this.playing = false
    log('🔇 Queue cleared')
  }

  isEnabled(): boolean {
    return this.enabled
  }

  getQueueLength(): number {
    return this.queue.length
  }
}

export const audioService = new AudioService()
