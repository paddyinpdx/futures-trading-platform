import { Card } from '@/components/ui/card'
import { TrendingUp, TrendingDown, Target, Award } from 'lucide-react'
import type { SimulatorSummary as SummaryType } from '@/stores/useSimulatorStore'

interface SimulatorSummaryProps {
  summary: SummaryType
}

export function SimulatorSummary({ summary }: SimulatorSummaryProps) {
  return (
    <Card className="p-6">
      <h2 className="text-xl font-semibold mb-4">Simulation Complete</h2>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
        {/* Total Trades */}
        <div className="text-center p-4 bg-muted/50 rounded-lg">
          <Target className="h-8 w-8 mx-auto mb-2 text-blue-500" />
          <div className="text-2xl font-bold">{summary.tradesOpened}</div>
          <div className="text-sm text-muted-foreground">Total Trades</div>
        </div>

        {/* Win Rate */}
        <div className="text-center p-4 bg-muted/50 rounded-lg">
          <Award className="h-8 w-8 mx-auto mb-2 text-purple-500" />
          <div className="text-2xl font-bold">{(summary.winRate * 100).toFixed(1)}%</div>
          <div className="text-sm text-muted-foreground">Win Rate</div>
        </div>

        {/* Total P&L */}
        <div className="text-center p-4 bg-muted/50 rounded-lg">
          <div className="h-8 w-8 mx-auto mb-2">
            {summary.totalPnl >= 0 ? (
              <TrendingUp className="h-8 w-8 text-green-500" />
            ) : (
              <TrendingDown className="h-8 w-8 text-red-500" />
            )}
          </div>
          <div
            className={`text-2xl font-bold font-mono ${
              summary.totalPnl >= 0 ? 'text-green-500' : 'text-red-500'
            }`}
          >
            {summary.totalPnl >= 0 ? '+' : ''}${summary.totalPnl.toFixed(2)}
          </div>
          <div className="text-sm text-muted-foreground">Total P&L</div>
        </div>

        {/* Average P&L */}
        <div className="text-center p-4 bg-muted/50 rounded-lg">
          <div className="text-lg text-muted-foreground mb-2">Avg P&L</div>
          <div
            className={`text-2xl font-bold font-mono ${
              summary.avgPnl >= 0 ? 'text-green-500' : 'text-red-500'
            }`}
          >
            {summary.avgPnl >= 0 ? '+' : ''}${summary.avgPnl.toFixed(2)}
          </div>
          <div className="text-sm text-muted-foreground">Per Trade</div>
        </div>
      </div>

      {/* Additional Stats */}
      <div className="grid grid-cols-2 gap-4 text-sm">
        <div className="flex justify-between p-3 bg-green-50 dark:bg-green-950/20 rounded">
          <span className="text-muted-foreground">Largest Win</span>
          <span className="font-mono font-semibold text-green-600">
            +${summary.largestWin.toFixed(2)}
          </span>
        </div>

        <div className="flex justify-between p-3 bg-red-50 dark:bg-red-950/20 rounded">
          <span className="text-muted-foreground">Largest Loss</span>
          <span className="font-mono font-semibold text-red-600">
            -${Math.abs(summary.largestLoss).toFixed(2)}
          </span>
        </div>

        <div className="flex justify-between p-3 bg-muted/50 rounded col-span-2">
          <span className="text-muted-foreground">Duration Simulated</span>
          <span className="font-semibold">{summary.durationSimulated}</span>
        </div>
      </div>
    </Card>
  )
}
