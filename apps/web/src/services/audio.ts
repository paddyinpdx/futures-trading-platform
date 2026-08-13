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

/** Global TTS playback gain (0..1) applied to every spoken message. 0.5 = half
 * amplitude (~6 dB quieter). Tune here to change the overall TTS loudness. */
const TTS_VOLUME = 0.5

export class AudioService {
  private context: AudioContext | null = null
  private queue: AudioBuffer[] = []
  private playing = false
  private enabled = false
  private recentAlerts: Map<string, number> = new Map() // alertText -> timestamp
  private dedupeWindow = 5000 // 5 seconds
  private currentSource: AudioBufferSourceNode | null = null
  private gainNode: GainNode | null = null

  /**
   * Safe to call repeatedly. The mount-time call cannot start a context —
   * autoplay policy gives it state 'suspended', and only a resume() running
   * inside a real user gesture flips it to 'running'. A suspended context
   * accepts decodeAudioData and start() and plays nothing, so `enabled` alone
   * never means audible; isRunning() is what the UI must trust.
   */
  async enable() {
    try {
      if (!this.context) {
        this.context = new AudioContext()
      }
      if (!this.gainNode) {
        this.gainNode = this.context.createGain()
        this.gainNode.gain.value = TTS_VOLUME
        this.gainNode.connect(this.context.destination)
      }
      if (this.context.state === 'suspended') {
        await this.context.resume()
      }
      this.enabled = true
      log(`Audio enabled (context: ${this.context.state})`)
    } catch (error) {
      console.error('[Audio] Failed to enable:', error)
    }
  }

  /** Enabled AND actually able to make sound — see enable(). */
  isRunning(): boolean {
    return this.enabled && this.context?.state === 'running'
  }

  disable() {
    if (this.context) {
      // close() on an already-closed context throws InvalidStateError, which would
      // escape handleDisable and abort the rest of the tear-down — leaving `enabled`
      // true and audio still playing.
      if (this.context.state !== 'closed') {
        this.context.close().catch(() => {/* already closing */})
      }
      this.context = null
    }
    this.gainNode = null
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

    if (alertText) {
      const now = Date.now()
      const lastPlayed = this.recentAlerts.get(alertText)
      if (lastPlayed && (now - lastPlayed) < this.dedupeWindow) {
        log(`🔇 Suppressed (duplicate): ${alertText}`)
        return
      }
      this.recentAlerts.set(alertText, now)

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

      const buffer = await this.context.decodeAudioData(audioBytes.slice(0))

      this.queue.push(buffer)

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
    source.connect(this.gainNode ?? this.context.destination)
    this.currentSource = source

    source.onended = () => {
      this.currentSource = null
      this.playNext()
    }

    source.start()
  }

  clearQueue() {
    if (this.currentSource) {
      try {
        this.currentSource.stop()
      } catch { /* already stopped */ }
      this.currentSource = null
    }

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
