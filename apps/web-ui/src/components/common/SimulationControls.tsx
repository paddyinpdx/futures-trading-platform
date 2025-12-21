import { useEffect, useState } from 'react'
import { Play, Pause, Square, Gauge } from 'lucide-react'
import { api } from '@/api/client'
import { cn } from '@/lib/utils'
import type { SimulationStatus } from '@/api/types'

export function SimulationControls() {
  const [status, setStatus] = useState<SimulationStatus>({ active: false })
  const [showStartDialog, setShowStartDialog] = useState(false)
  const [startTime, setStartTime] = useState('')
  const [endTime, setEndTime] = useState('')
  const [speed, setSpeed] = useState(1.0)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    const pollStatus = async () => {
      try {
        const replayStatus = await api.getSimulationStatus()
        setStatus(replayStatus)
      } catch (error) {
        console.error('Failed to fetch replay status:', error)
      }
    }

    // Poll every second when active, every 5 seconds when inactive
    const interval = setInterval(pollStatus, status.active ? 1000 : 5000)
    pollStatus()

    return () => clearInterval(interval)
  }, [status.active])

  const handleStart = async () => {
    if (!startTime || !endTime) return

    setLoading(true)
    try {
      await api.startReplay({
        start_time: startTime,
        end_time: endTime,
        speed,
      })
      setShowStartDialog(false)
      setStartTime('')
      setEndTime('')
      setSpeed(1.0)
    } catch (error) {
      console.error('Failed to start replay:', error)
    } finally {
      setLoading(false)
    }
  }

  const handlePause = async () => {
    try {
      await api.pauseReplay()
    } catch (error) {
      console.error('Failed to pause replay:', error)
    }
  }

  const handleResume = async () => {
    try {
      await api.resumeReplay()
    } catch (error) {
      console.error('Failed to resume replay:', error)
    }
  }

  const handleStop = async () => {
    try {
      await api.stopReplay()
    } catch (error) {
      console.error('Failed to stop replay:', error)
    }
  }

  const handleSpeedChange = async (newSpeed: number) => {
    try {
      await api.setReplaySpeed(newSpeed)
      setSpeed(newSpeed)
    } catch (error) {
      console.error('Failed to change replay speed:', error)
    }
  }

  const formatReplayTime = (isoString?: string) => {
    if (!isoString) return '--:--:--'
    const date = new Date(isoString)
    return date.toLocaleTimeString('en-US', { hour12: false })
  }

  if (!status.active) {
    return (
      <>
        <button
          onClick={() => setShowStartDialog(true)}
          className="flex items-center gap-2 px-3 py-1.5 rounded-md border border-border bg-card hover:bg-muted transition-colors text-sm"
        >
          <Play size={14} />
          <span>Replay</span>
        </button>

        {showStartDialog && (
          <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
            <div className="bg-card border border-border rounded-lg p-6 w-96 space-y-4">
              <h2 className="text-lg font-semibold">Start Replay Session</h2>

              <div className="space-y-2">
                <label className="text-sm text-muted-foreground">Start Time</label>
                <input
                  type="datetime-local"
                  value={startTime}
                  onChange={(e) => setStartTime(e.target.value)}
                  className="w-full px-3 py-2 bg-background border border-border rounded-md text-sm font-mono"
                />
              </div>

              <div className="space-y-2">
                <label className="text-sm text-muted-foreground">End Time</label>
                <input
                  type="datetime-local"
                  value={endTime}
                  onChange={(e) => setEndTime(e.target.value)}
                  className="w-full px-3 py-2 bg-background border border-border rounded-md text-sm font-mono"
                />
              </div>

              <div className="space-y-2">
                <label className="text-sm text-muted-foreground">Speed: {speed}x</label>
                <input
                  type="range"
                  min="0.5"
                  max="10"
                  step="0.5"
                  value={speed}
                  onChange={(e) => setSpeed(parseFloat(e.target.value))}
                  className="w-full"
                />
                <div className="flex justify-between text-xs text-muted-foreground">
                  <span>0.5x</span>
                  <span>1x</span>
                  <span>5x</span>
                  <span>10x</span>
                </div>
              </div>

              <div className="flex gap-2 justify-end">
                <button
                  onClick={() => setShowStartDialog(false)}
                  className="px-4 py-2 rounded-md border border-border hover:bg-muted transition-colors"
                >
                  Cancel
                </button>
                <button
                  onClick={handleStart}
                  disabled={!startTime || !endTime || loading}
                  className={cn(
                    'px-4 py-2 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors',
                    (!startTime || !endTime || loading) && 'opacity-50 cursor-not-allowed'
                  )}
                >
                  {loading ? 'Starting...' : 'Start Replay'}
                </button>
              </div>
            </div>
          </div>
        )}
      </>
    )
  }

  return (
    <div className="flex items-center gap-3 px-3 py-1.5 rounded-md border border-primary bg-primary/10">
      {/* Replay indicator */}
      <div className="flex items-center gap-2">
        <div className="h-2 w-2 rounded-full bg-primary animate-pulse" />
        <span className="text-xs font-semibold text-primary">REPLAY</span>
      </div>

      {/* Time display */}
      <div className="text-xs font-mono text-muted-foreground">
        {formatReplayTime(status.simulation_time)}
      </div>

      {/* Progress bar */}
      {status.progress && (
        <div className="flex items-center gap-2">
          <div className="w-32 h-1.5 bg-muted rounded-full overflow-hidden">
            <div
              className="h-full bg-primary transition-all duration-300"
              style={{ width: `${status.progress.percent}%` }}
            />
          </div>
          <span className="text-xs text-muted-foreground">
            {status.progress.percent.toFixed(0)}%
          </span>
        </div>
      )}

      {/* Speed display and controls */}
      <div className="flex items-center gap-1">
        <Gauge size={12} className="text-muted-foreground" />
        <select
          value={status.speed || 1.0}
          onChange={(e) => handleSpeedChange(parseFloat(e.target.value))}
          className="text-xs bg-background border border-border rounded px-1 py-0.5"
        >
          <option value="0.5">0.5x</option>
          <option value="1.0">1x</option>
          <option value="2.0">2x</option>
          <option value="3.0">3x</option>
          <option value="5.0">5x</option>
          <option value="10.0">10x</option>
        </select>
      </div>

      {/* Playback controls */}
      <div className="flex items-center gap-1">
        {status.status === 'running' ? (
          <button
            onClick={handlePause}
            className="p-1 hover:bg-muted rounded transition-colors"
            title="Pause"
          >
            <Pause size={14} />
          </button>
        ) : (
          <button
            onClick={handleResume}
            className="p-1 hover:bg-muted rounded transition-colors"
            title="Resume"
          >
            <Play size={14} />
          </button>
        )}
        <button
          onClick={handleStop}
          className="p-1 hover:bg-destructive/20 text-destructive rounded transition-colors"
          title="Stop"
        >
          <Square size={14} />
        </button>
      </div>
    </div>
  )
}
