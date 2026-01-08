import { useEffect, useState } from 'react'
import { Play, Pause, StopCircle } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { DataGapWarning } from '@/components/common/DataGapWarning'
import { SimulatorControls } from '@/components/simulator/SimulatorControls'
import { SimulatorConfig } from '@/components/simulator/SimulatorConfig'
import { EventTimeline } from '@/components/simulator/EventTimeline'
import { SimulatorSummary } from '@/components/simulator/SimulatorSummary'
import { useSimulatorStore } from '@/stores/useSimulatorStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { api } from '@/api/client'
import { toast } from 'sonner'

export function Simulator() {
  const {
    status,
    config,
    progress,
    summary,
    gapReport,
    setStatus,
    setSessionId,
    setGapReport,
    setSummary,
    setError,
    reset,
  } = useSimulatorStore()

  const { positions } = usePositionsStore()
  const [isLoading, setIsLoading] = useState(false)

  // Check for data gaps when date changes
  useEffect(() => {
    async function checkGaps() {
      if (!config.date) return

      try {
        const report = await api.checkMissingData(config.date, config.date)
        setGapReport(report)
      } catch (error) {
        console.error('Failed to check data gaps:', error)
      }
    }

    checkGaps()
  }, [config.date, setGapReport])

  const handleStart = async () => {
    if (!config.date) {
      toast.error('Please select a date')
      return
    }

    // Check if blocked by critical gaps
    if (gapReport?.status === 'blocked') {
      toast.error('Cannot start: Critical data gaps found')
      return
    }

    setIsLoading(true)

    try {
      // Build start/end time from date and time strings
      const startTime = `${config.date}T${config.startTime}:00-08:00` // Pacific time
      const endTime = `${config.date}T${config.endTime}:00-08:00`

      // Start replay
      const result = await api.startReplay({
        start_time: startTime,
        end_time: endTime,
        speed: config.speed,
      })

      setSessionId(result.session_id)
      setStatus('running')
      toast.success('Simulator started')
    } catch (error: any) {
      console.error('Failed to start simulator:', error)
      setError(error.message || 'Failed to start simulator')
      toast.error(error.message || 'Failed to start simulator')
    } finally {
      setIsLoading(false)
    }
  }

  const handlePause = async () => {
    try {
      await api.pauseReplay()
      setStatus('paused')
    } catch (error: any) {
      toast.error(error.message || 'Failed to pause')
    }
  }

  const handleResume = async () => {
    try {
      await api.resumeReplay()
      setStatus('running')
    } catch (error: any) {
      toast.error(error.message || 'Failed to resume')
    }
  }

  const handleStop = async () => {
    try {
      await api.stopReplay()
      setStatus('stopped')

      // Fetch final summary
      // TODO: Get summary from backend when replay stops
      toast.success('Simulator stopped')
    } catch (error: any) {
      toast.error(error.message || 'Failed to stop')
    }
  }

  const handleReset = () => {
    reset()
    toast.info('Simulator reset')
  }

  const isBlocked = gapReport?.status === 'blocked'
  const canStart = status === 'idle' && !isBlocked
  const canPause = status === 'running'
  const canResume = status === 'paused'
  const canStop = status === 'running' || status === 'paused'

  return (
    <div className="h-full flex gap-4">
      {/* Left Sidebar - Configuration */}
      <div className="w-80 flex-shrink-0 space-y-4">
        <SimulatorConfig disabled={status !== 'idle'} />

        {/* Control Buttons */}
        <Card className="p-4 space-y-2">
          <Button
            onClick={handleStart}
            disabled={!canStart || isLoading}
            className="w-full bg-green-600 hover:bg-green-700"
            size="lg"
          >
            <Play className="mr-2 h-4 w-4" />
            {isLoading ? 'Starting...' : 'Start Simulator'}
          </Button>

          {canPause && (
            <Button
              onClick={handlePause}
              className="w-full bg-yellow-600 hover:bg-yellow-700"
              size="lg"
            >
              <Pause className="mr-2 h-4 w-4" />
              Pause
            </Button>
          )}

          {canResume && (
            <Button
              onClick={handleResume}
              className="w-full bg-green-600 hover:bg-green-700"
              size="lg"
            >
              <Play className="mr-2 h-4 w-4" />
              Resume
            </Button>
          )}

          {canStop && (
            <Button
              onClick={handleStop}
              variant="destructive"
              className="w-full"
              size="lg"
            >
              <StopCircle className="mr-2 h-4 w-4" />
              Stop
            </Button>
          )}

          {status === 'stopped' && (
            <Button
              onClick={handleReset}
              variant="outline"
              className="w-full"
            >
              Reset
            </Button>
          )}
        </Card>
      </div>

      {/* Main Content */}
      <div className="flex-1 space-y-4 overflow-auto">
        {/* Data Gap Warning */}
        {gapReport && gapReport.status !== 'ok' && (
          <DataGapWarning gapReport={gapReport} />
        )}

        {/* Playback Controls */}
        {(status === 'running' || status === 'paused') && (
          <SimulatorControls />
        )}

        {/* Position Cards - Reuse from Dashboard */}
        {(status === 'running' || status === 'paused' || status === 'stopped') && (
          <div>
            <h2 className="text-lg font-semibold mb-3">Open Positions</h2>
            {positions && positions.length > 0 ? (
              <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
                {positions.map((position) => (
                  <Card key={position.trade_id} className="p-4">
                    <div className="space-y-2">
                      <div className="flex justify-between items-start">
                        <div>
                          <div className="font-medium">
                            {position.option_type.toUpperCase()} {position.strike}
                          </div>
                          <div className="text-sm text-muted-foreground">
                            {position.quantity} contracts
                          </div>
                        </div>
                        <div
                          className={`text-right font-mono ${
                            position.current_pnl_pct >= 0
                              ? 'text-green-500'
                              : 'text-red-500'
                          }`}
                        >
                          <div className="text-lg font-semibold">
                            {position.current_pnl_pct >= 0 ? '+' : ''}
                            {position.current_pnl_pct.toFixed(1)}%
                          </div>
                          <div className="text-sm">
                            ${position.current_pnl_dollars.toFixed(2)}
                          </div>
                        </div>
                      </div>

                      <div className="text-xs text-muted-foreground space-y-1">
                        <div>Entry: ${position.entry_price.toFixed(2)}</div>
                        <div>Current: ${position.current_price.toFixed(2)}</div>
                        {position.profit_target_pct && (
                          <div>Target: {position.profit_target_pct}%</div>
                        )}
                        {position.stop_loss_pct && (
                          <div>Stop: {position.stop_loss_pct}%</div>
                        )}
                      </div>
                    </div>
                  </Card>
                ))}
              </div>
            ) : (
              <div className="text-center text-muted-foreground py-8">
                No open positions
              </div>
            )}
          </div>
        )}

        {/* Summary */}
        {status === 'stopped' && summary && (
          <SimulatorSummary summary={summary} />
        )}

        {/* Event Timeline */}
        {(status === 'running' || status === 'paused' || status === 'stopped') && (
          <EventTimeline />
        )}

        {/* Idle State */}
        {status === 'idle' && (
          <Card className="p-8 text-center">
            <h3 className="text-xl font-semibold mb-2">Ready to Simulate</h3>
            <p className="text-muted-foreground mb-4">
              Select a date, configure your settings, and click "Start Simulator" to begin
            </p>
            <div className="text-sm text-muted-foreground">
              {gapReport && gapReport.status === 'ok' && (
                <div className="text-green-600">✓ All required data available</div>
              )}
            </div>
          </Card>
        )}
      </div>
    </div>
  )
}
