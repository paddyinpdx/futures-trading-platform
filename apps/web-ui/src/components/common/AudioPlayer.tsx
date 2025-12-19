import { useState } from 'react'
import { Button } from '@/components/ui/button'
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
      <Button
        variant="ghost"
        size="sm"
        onClick={handleDisable}
        className="text-xs"
      >
        🔊 Audio On
      </Button>
    )
  }

  return (
    <Button
      variant="outline"
      size="sm"
      onClick={handleEnable}
      disabled={enabling}
      className="text-xs"
    >
      {enabling ? 'Enabling...' : '🔇 Enable Audio'}
    </Button>
  )
}
