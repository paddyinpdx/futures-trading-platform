import { useState, useEffect } from 'react'
import { audioService } from '@/services/audio'
import { useSystemStore } from '@/stores/useSystemStore'
import { XCircle } from 'lucide-react'

export function AudioPlayer() {
  const { audioEnabled, setAudioEnabled } = useSystemStore()
  const [enabling, setEnabling] = useState(false)
  const [queueLength, setQueueLength] = useState(0)

  // Poll queue length
  useEffect(() => {
    const interval = setInterval(() => {
      setQueueLength(audioService.getQueueLength())
    }, 200)
    return () => clearInterval(interval)
  }, [])

  const handleEnable = async () => {
    setEnabling(true)
    try {
      await audioService.enable()
      setAudioEnabled(true)
    } catch (error) {
      console.error('Failed to enable audio:', error)
    } finally {
      setEnabling(false)
    }
  }

  const handleDisable = () => {
    audioService.disable()
    setAudioEnabled(false)
  }

  const handleClearQueue = () => {
    audioService.clearQueue()
    setQueueLength(0)
  }

  if (audioEnabled) {
    return (
      <div className="flex items-center gap-2">
        <button
          onClick={handleDisable}
          className="text-xs text-muted-foreground hover:text-foreground cursor-pointer transition-colors"
        >
          🔊 Audio On
        </button>
        {queueLength > 0 && (
          <button
            onClick={handleClearQueue}
            className="flex items-center gap-1 text-xs font-medium text-destructive hover:text-destructive/80 cursor-pointer transition-colors"
            title={`Clear ${queueLength} queued alert${queueLength > 1 ? 's' : ''}`}
          >
            <XCircle size={14} />
            Stop ({queueLength})
          </button>
        )}
      </div>
    )
  }

  return (
    <button
      onClick={handleEnable}
      disabled={enabling}
      className="text-xs font-bold text-destructive hover:text-destructive/80 cursor-pointer transition-colors disabled:opacity-50"
    >
      {enabling ? 'Enabling...' : '🔇 Enable Audio'}
    </button>
  )
}
