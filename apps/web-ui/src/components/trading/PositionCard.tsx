import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { PnLDisplay } from './PnLDisplay'
import { DirectionBadge } from './DirectionBadge'
import { formatPrice } from '@/lib/utils'
import type { Position } from '@/api/types'
import { api } from '@/api/client'

interface PositionCardProps {
  position: Position
  onClose?: () => void
  isClosed?: boolean
}

const MODES = ['runner', 'scalper', 'trailing', 'aggressive']

export function PositionCard({ position, onClose, isClosed = false }: PositionCardProps) {
  const [changing, setChanging] = useState(false)

  // Direction should match option type: call = bullish, put = bearish
  const direction = position.option_type.toLowerCase() === 'call' ? 'bullish' : 'bearish'

  const handleClose = async () => {
    try {
      await api.closeTrade(position.id)
      onClose?.()
    } catch (error) {
      console.error('Failed to close trade:', error)
    }
  }

  const handleModeChange = async (event: React.ChangeEvent<HTMLSelectElement>) => {
    const newMode = event.target.value
    if (newMode === position.management_mode) return

    setChanging(true)
    try {
      await api.updateTradeMode(position.id, newMode)
      onClose?.() // Trigger refresh
    } catch (error) {
      console.error('Failed to change mode:', error)
    } finally {
      setChanging(false)
    }
  }

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <CardTitle className="text-sm font-medium">
          {position.ticker} {position.option_type.toUpperCase()}
        </CardTitle>
        <div className="flex items-center gap-2">
          {position.breakeven_triggered && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-500 border border-blue-500/20">
              BE
            </span>
          )}
          <DirectionBadge direction={direction} />
        </div>
      </CardHeader>
      <CardContent>
        <div className="space-y-3">
          <div className="flex items-baseline justify-between">
            <span className="text-2xl font-bold">
              <PnLDisplay value={position.pnl_pct} type="percent" />
            </span>
            <span className="text-sm text-muted-foreground">
              <PnLDisplay value={position.pnl_dollars} type="currency" />
            </span>
          </div>

          <div className="grid grid-cols-2 gap-2 text-sm">
            <div>
              <p className="text-muted-foreground">Strike</p>
              <p className="font-medium">${formatPrice(position.strike)}</p>
            </div>
            <div>
              <p className="text-muted-foreground">Entry</p>
              <p className="font-medium">${formatPrice(position.entry_option_price)}</p>
            </div>
            <div>
              <p className="text-muted-foreground">{isClosed ? 'Exit' : 'Current'}</p>
              <p className="font-medium">
                ${formatPrice(isClosed ? (position.exit_option_price ?? 0) : (position.current_option_price ?? 0))}
              </p>
            </div>
            <div>
              <p className="text-muted-foreground">Confidence</p>
              <div className="font-medium flex items-center gap-1">
                <span>{position.original_confidence}%</span>
                <span
                  className={`cursor-pointer ${
                    position.confidence > position.original_confidence
                      ? 'text-green-500'
                      : position.confidence < position.original_confidence
                      ? 'text-red-500'
                      : 'text-blue-500'
                  }`}
                  title={position.tags || 'No enrichment applied'}
                >
                  {position.confidence > position.original_confidence
                    ? '↑'
                    : position.confidence < position.original_confidence
                    ? '↓'
                    : '•'}
                </span>
                <span>{position.confidence}%</span>
              </div>
            </div>
          </div>

          {isClosed ? (
            <div className="text-sm">
              <p className="text-muted-foreground">Exit Reason</p>
              <p className="font-medium">{position.exit_reason || 'Manual'}</p>
            </div>
          ) : (
            <>
              <div>
                <label className="text-xs text-muted-foreground mb-1 block">Mode</label>
                <Select
                  value={position.management_mode}
                  onChange={handleModeChange}
                  disabled={changing}
                  className="text-sm"
                >
                  {MODES.map(mode => (
                    <option key={mode} value={mode}>{mode}</option>
                  ))}
                </Select>
              </div>

              <Button
                variant="destructive"
                size="sm"
                className="w-full"
                onClick={handleClose}
              >
                Close Position
              </Button>
            </>
          )}
        </div>
      </CardContent>
    </Card>
  )
}
