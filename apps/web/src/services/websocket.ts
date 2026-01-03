export interface WebSocketMessage {
  type: 'positions_snapshot' | 'trade_update' | 'position_update' | 'price_update' | 'alert' | 'error'
  data: any
}

export interface AudioMessage {
  text: string
  audio: ArrayBuffer
}

export interface MessageHandlers {
  positions_snapshot?: (data: any) => void
  trade_update?: (data: any) => void
  position_update?: (data: any) => void
  price_update?: (data: any) => void
  alert?: (data: any) => void
  error?: (data: any) => void
  onAudio?: (message: AudioMessage) => void
  onConnect?: () => void
  onDisconnect?: () => void
  onError?: (error: Event) => void
}

export class WebSocketService {
  private ws: WebSocket | null = null
  private reconnectAttempts = 0
  private reconnectDelay = 1000
  private maxReconnectDelay = 30000 // Cap at 30 seconds
  private handlers: MessageHandlers = {}
  private url: string = ''

  connect(url: string, handlers: MessageHandlers) {
    this.url = url
    this.handlers = handlers

    try {
      this.ws = new WebSocket(url)

      this.ws.onopen = () => {
        console.log('[WS] Connected')
        this.reconnectAttempts = 0
        this.handlers.onConnect?.()
      }

      this.ws.onmessage = async (event) => {
        if (event.data instanceof Blob) {
          // Check if this is JSON or binary audio
          const buffer = await event.data.arrayBuffer()
          const firstByte = new Uint8Array(buffer)[0]

          // If starts with '{' (0x7B), it's JSON
          if (firstByte === 0x7B) {
            const text = new TextDecoder().decode(buffer)
            this.handleDataMessage(text)
          } else {
            // Binary audio message
            await this.handleAudioMessage(event.data)
          }
        } else {
          // Text message (data)
          this.handleDataMessage(event.data)
        }
      }

      this.ws.onerror = (error) => {
        console.error('[WS] Error:', error)
        this.handlers.onError?.(error)
      }

      this.ws.onclose = () => {
        console.log('[WS] Disconnected')
        this.handlers.onDisconnect?.()
        this.attemptReconnect()
      }
    } catch (error) {
      console.error('[WS] Connection failed:', error)
      this.attemptReconnect()
    }
  }

  private async handleAudioMessage(blob: Blob) {
    try {
      const buffer = await blob.arrayBuffer()
      const view = new DataView(buffer)

      // Read header length (first 4 bytes, big-endian)
      const headerLen = view.getUint32(0, false) // false = big-endian

      // Extract header JSON
      const headerBytes = buffer.slice(4, 4 + headerLen)
      const headerText = new TextDecoder().decode(headerBytes)
      const header = JSON.parse(headerText)

      // Extract audio bytes
      const audioBytes = buffer.slice(4 + headerLen)

      this.handlers.onAudio?.({
        text: header.text || 'Audio received',
        audio: audioBytes,
      })
    } catch (error) {
      console.error('[WS] Failed to parse audio message:', error)
    }
  }

  private handleDataMessage(data: string) {
    try {
      const message: WebSocketMessage = JSON.parse(data)

      // Route message to appropriate handler
      const handler = this.handlers[message.type]
      if (handler) {
        handler(message.data)
      } else {
        console.warn('[WS] Unknown message type:', message.type)
      }
    } catch (error) {
      console.error('[WS] Failed to parse data message:', error)
    }
  }

  private attemptReconnect() {
    // Calculate delay with exponential backoff, capped at maxReconnectDelay
    const delay = Math.min(
      this.reconnectDelay * Math.pow(2, this.reconnectAttempts),
      this.maxReconnectDelay
    )

    console.log(`[WS] Reconnecting in ${delay}ms... (attempt ${this.reconnectAttempts + 1})`)

    setTimeout(() => {
      this.reconnectAttempts++
      this.connect(this.url, this.handlers)
    }, delay)
  }

  disconnect() {
    if (this.ws) {
      this.ws.close()
      this.ws = null
    }
  }

  isConnected(): boolean {
    return this.ws !== null && this.ws.readyState === WebSocket.OPEN
  }
}

export const wsService = new WebSocketService()
