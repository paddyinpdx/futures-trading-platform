export class AudioService {
  private context: AudioContext | null = null
  private queue: AudioBuffer[] = []
  private playing = false
  private enabled = false

  async enable() {
    if (this.enabled) return

    try {
      this.context = new AudioContext()
      this.enabled = true
      console.log('[Audio] Enabled')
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
    console.log('[Audio] Disabled')
  }

  async play(audioBytes: ArrayBuffer) {
    if (!this.enabled || !this.context) {
      console.warn('[Audio] Not enabled, skipping playback')
      return
    }

    try {
      // Decode audio data
      const buffer = await this.context.decodeAudioData(audioBytes.slice(0))

      // Add to queue
      this.queue.push(buffer)

      // Start playback if not already playing
      if (!this.playing) {
        this.playNext()
      }
    } catch (error) {
      console.error('[Audio] Failed to play:', error)
    }
  }

  private playNext() {
    if (this.queue.length === 0) {
      this.playing = false
      return
    }

    if (!this.context) {
      console.warn('[Audio] Context lost during playback')
      this.playing = false
      return
    }

    this.playing = true
    const buffer = this.queue.shift()!

    const source = this.context.createBufferSource()
    source.buffer = buffer
    source.connect(this.context.destination)

    source.onended = () => {
      this.playNext()
    }

    source.start()
  }

  isEnabled(): boolean {
    return this.enabled
  }

  getQueueLength(): number {
    return this.queue.length
  }
}

export const audioService = new AudioService()
