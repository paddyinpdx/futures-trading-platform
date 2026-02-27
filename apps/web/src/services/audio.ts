import { configService, log } from './config'

/** Trade lifecycle messages that should always play, even during quiet periods. */
function isTradeLifecycleMessage(alertText: string): boolean {
  const text = alertText.toLowerCase()
  return text.includes('opened') || text.includes('closed') || text.includes('pending')
    || text.includes('scaled') || text.includes('triggered') || text.includes('trade alert')
    || text.includes('profile changed')
}

/** Max age (ms) for a TTS message before it's considered stale and dropped. */
const MAX_AUDIO_AGE_MS = 30_000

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

  async play(audioBytes: ArrayBuffer, alertText?: string, sentAt?: number) {
    // Drop stale messages (e.g., buffered by OS while laptop was asleep)
    if (sentAt && (Date.now() - sentAt) > MAX_AUDIO_AGE_MS) {
      log(`🔇 Dropped stale TTS (${Math.round((Date.now() - sentAt) / 1000)}s old): ${alertText}`)
      return
    }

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

    // Check quiet period — trade lifecycle messages always play
    if (alertText && configService.isQuietTime()) {
      if (!isTradeLifecycleMessage(alertText)) {
        log(`🔇 Suppressed (quiet period): ${alertText}`)
        return
      }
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
