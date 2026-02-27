/**
 * WebSocket Service
 *
 * Manages WebSocket connection to the backend for real-time updates.
 * Event types and shapes are defined in @/types/events.ts
 *
 * Connection URL: ws://localhost:8000/ws (production) or ws://localhost:8100/ws (test)
 *
 * Features:
 * - Automatic reconnection with exponential backoff (1s → 30s max)
 * - Binary audio message support (TTS)
 * - JSON message routing to typed handlers
 *
 * @see {@link @/types/events.ts} for event type definitions
 */
import type { AudioMessage, WebSocketMessage, WebSocketMessageHandlers } from '@/types/events'

// Re-export types for consumers
export type { AudioMessage, WebSocketMessage, WebSocketMessageHandlers as MessageHandlers }

export class WebSocketService {
  private ws: WebSocket | null = null
  private reconnectAttempts = 0
  private reconnectDelay = 1000
  private maxReconnectDelay = 30000 // Cap at 30 seconds
  private handlers: WebSocketMessageHandlers = {}
  private urlBuilder: (() => Promise<string>) | null = null
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private intentionalDisconnect = false

  connect(urlBuilder: () => Promise<string>, handlers: WebSocketMessageHandlers) {
    // Cancel any pending reconnect from a previous connection
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }

    this.urlBuilder = urlBuilder
    this.handlers = handlers
    this.intentionalDisconnect = false

    this.openConnection()
  }

  private async openConnection() {
    if (!this.urlBuilder) return

    try {
      const url = await this.urlBuilder()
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

      this.ws.onclose = (event) => {
        console.log(`[WS] Disconnected (code=${event.code}, reason=${event.reason || 'none'})`)
        this.handlers.onDisconnect?.()
        if (!this.intentionalDisconnect) {
          this.attemptReconnect()
        }
      }
    } catch (error) {
      console.error('[WS] Connection failed:', error)
      if (!this.intentionalDisconnect) {
        this.attemptReconnect()
      }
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
        sentAt: header.ts,
      })
    } catch (error) {
      console.error('[WS] Failed to parse audio message:', error)
    }
  }

  private handleDataMessage(data: string) {
    try {
      const message: WebSocketMessage = JSON.parse(data)

      // Route message to appropriate handler
      // eslint-disable-next-line @typescript-eslint/no-explicit-any -- WebSocket dispatch is inherently dynamic
      const handler = this.handlers[message.type] as ((data: any) => void) | undefined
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
    // Don't reconnect if we already have an active/connecting WebSocket
    // This prevents duplicate connections from stale onclose events
    if (
      this.ws
      && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)
    ) {
      console.log('[WS] Skipping reconnect - already connected/connecting')
      return
    }

    // Calculate delay with exponential backoff, capped at maxReconnectDelay
    const delay = Math.min(
      this.reconnectDelay * Math.pow(2, this.reconnectAttempts),
      this.maxReconnectDelay,
    )

    console.log(`[WS] Reconnecting in ${delay}ms... (attempt ${this.reconnectAttempts + 1})`)

    // Store timer so it can be cancelled if connect() is called again
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      // Double-check we still need to reconnect
      if (this.intentionalDisconnect) return
      if (
        this.ws
        && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)
      ) {
        console.log('[WS] Skipping reconnect - already connected/connecting')
        return
      }
      this.reconnectAttempts++
      this.openConnection()
    }, delay)
  }

  disconnect() {
    this.intentionalDisconnect = true
    // Cancel any pending reconnect
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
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
