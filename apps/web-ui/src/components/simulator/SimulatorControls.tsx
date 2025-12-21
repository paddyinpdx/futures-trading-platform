import { Gauge, FastForward, Rewind } from 'lucide-react'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { useSimulatorStore } from '@/stores/useSimulatorStore'
import { api } from '@/api/client'
import { toast } from 'sonner'

const SPEED_OPTIONS = [0.5, 1, 2, 5, 10]

export function SimulatorControls() {
  const { config, progress, setConfig } = useSimulatorStore()

  const handleSpeedChange = async (speed: number) => {
    try {
      await api.setReplaySpeed(speed)
      setConfig({ speed })
    } catch (error: any) {
      toast.error(error.message || 'Failed to change speed')
    }
  }

  return (
    <Card className="p-4">
      <div className="flex items-center justify-between">
        {/* Current Time & Progress */}
        <div className="flex-1">
          <div className="text-sm text-muted-foreground">Replay Time</div>
          <div className="text-lg font-mono font-semibold">
            {progress?.currentTime
              ? new Date(progress.currentTime).toLocaleTimeString('en-US', {
                  hour: '2-digit',
                  minute: '2-digit',
                  second: '2-digit',
                  timeZone: 'America/Los_Angeles',
                })
              : '--:--:--'}
          </div>
          {progress && (
            <div className="mt-2">
              <div className="w-full bg-gray-200 dark:bg-gray-700 rounded-full h-2">
                <div
                  className="bg-blue-600 h-2 rounded-full transition-all"
                  style={{ width: `${progress.progress * 100}%` }}
                />
              </div>
              <div className="text-xs text-muted-foreground mt-1">
                {(progress.progress * 100).toFixed(1)}% complete
              </div>
            </div>
          )}
        </div>

        {/* Speed Controls */}
        <div className="ml-8 flex items-center gap-2">
          <Gauge className="h-4 w-4 text-muted-foreground" />
          <div className="text-sm text-muted-foreground mr-2">Speed:</div>
          {SPEED_OPTIONS.map((speed) => (
            <Button
              key={speed}
              onClick={() => handleSpeedChange(speed)}
              variant={config.speed === speed ? 'default' : 'outline'}
              size="sm"
              className="min-w-[60px]"
            >
              {speed}x
            </Button>
          ))}
        </div>

        {/* Stats */}
        {progress && (
          <div className="ml-8 flex gap-6 text-sm">
            <div>
              <div className="text-muted-foreground">Open</div>
              <div className="font-semibold">{progress.openTrades}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Opened</div>
              <div className="font-semibold">{progress.tradesOpened}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Closed</div>
              <div className="font-semibold">{progress.tradesClosed}</div>
            </div>
            <div>
              <div className="text-muted-foreground">P&L</div>
              <div
                className={`font-semibold font-mono ${
                  progress.sessionPnl >= 0 ? 'text-green-500' : 'text-red-500'
                }`}
              >
                ${progress.sessionPnl.toFixed(2)}
              </div>
            </div>
          </div>
        )}
      </div>
    </Card>
  )
}
