import { Card } from '@/components/ui/card'
import { useSimulatorStore } from '@/stores/useSimulatorStore'

interface SimulatorConfigProps {
  disabled?: boolean
}

export function SimulatorConfig({ disabled = false }: SimulatorConfigProps) {
  const { config, setConfig } = useSimulatorStore()

  return (
    <Card className="p-4">
      <h3 className="font-semibold mb-4">Configuration</h3>

      <div className="space-y-4">
        {/* Date Selection */}
        <div>
          <label className="text-sm font-medium block mb-1">
            Date
          </label>
          <input
            type="date"
            value={config.date}
            onChange={(e) => setConfig({ date: e.target.value })}
            disabled={disabled}
            className="w-full px-3 py-2 border rounded-md bg-background"
          />
        </div>

        {/* Time Range */}
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className="text-sm font-medium block mb-1">
              Start Time
            </label>
            <input
              type="time"
              value={config.startTime}
              onChange={(e) => setConfig({ startTime: e.target.value })}
              disabled={disabled}
              className="w-full px-3 py-2 border rounded-md bg-background"
            />
          </div>
          <div>
            <label className="text-sm font-medium block mb-1">
              End Time
            </label>
            <input
              type="time"
              value={config.endTime}
              onChange={(e) => setConfig({ endTime: e.target.value })}
              disabled={disabled}
              className="w-full px-3 py-2 border rounded-md bg-background"
            />
          </div>
        </div>

        {/* Initial Speed */}
        <div>
          <label className="text-sm font-medium block mb-1">
            Initial Speed
          </label>
          <select
            value={config.speed}
            onChange={(e) => setConfig({ speed: parseFloat(e.target.value) })}
            disabled={disabled}
            className="w-full px-3 py-2 border rounded-md bg-background"
          >
            <option value="0.5">0.5x (Slow)</option>
            <option value="1">1x (Normal)</option>
            <option value="2">2x (Default)</option>
            <option value="5">5x (Fast)</option>
            <option value="10">10x (Very Fast)</option>
          </select>
        </div>

        {/* Management Mode */}
        <div>
          <label className="text-sm font-medium block mb-1">
            Management Mode
          </label>
          <select
            value={config.managementMode}
            onChange={(e) => setConfig({ managementMode: e.target.value })}
            disabled={disabled}
            className="w-full px-3 py-2 border rounded-md bg-background"
          >
            <option value="runner">Runner</option>
            <option value="scalper">Scalper</option>
            <option value="aggressive">Aggressive</option>
            <option value="trailing">Trailing</option>
          </select>
        </div>

        {/* Confidence Threshold */}
        <div>
          <label className="text-sm font-medium block mb-1">
            Min Confidence
            <span className="ml-2 text-muted-foreground font-normal">
              {config.minConfidence}
            </span>
          </label>
          <input
            type="range"
            min="0"
            max="100"
            step="5"
            value={config.minConfidence}
            onChange={(e) => setConfig({ minConfidence: parseInt(e.target.value) })}
            disabled={disabled}
            className="w-full"
          />
          <div className="flex justify-between text-xs text-muted-foreground mt-1">
            <span>0</span>
            <span>50</span>
            <span>100</span>
          </div>
        </div>

        {/* Max Open Trades */}
        <div>
          <label className="text-sm font-medium block mb-1">
            Max Open Trades
          </label>
          <input
            type="number"
            min="1"
            max="10"
            value={config.maxOpenTrades || ''}
            onChange={(e) =>
              setConfig({
                maxOpenTrades: e.target.value ? parseInt(e.target.value) : null,
              })
            }
            disabled={disabled}
            placeholder="Unlimited"
            className="w-full px-3 py-2 border rounded-md bg-background"
          />
        </div>
      </div>
    </Card>
  )
}
