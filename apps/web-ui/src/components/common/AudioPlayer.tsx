import { useState } from 'react'
import { audioService } from '@/services/audio'
import { useSystemStore } from '@/stores/useSystemStore'

export function AudioPlayer() {
  const { audioEnabled, setAudioEnabled } = useSystemStore()
  const [enabling, setEnabling] = useState(false)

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

  if (audioEnabled) {
    return (
      <button
        onClick={handleDisable}
        className="text-xs text-muted-foreground hover:text-foreground cursor-pointer transition-colors"
      >
        🔊 Audio On
      </button>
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
