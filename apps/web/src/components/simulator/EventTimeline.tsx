import { useRef, useEffect } from 'react'
import { TrendingUp, TrendingDown, Activity, Target } from 'lucide-react'
import { Card } from '@/components/ui/card'
import { useSimulatorStore } from '@/stores/useSimulatorStore'

export function EventTimeline() {
  const { events, progress } = useSimulatorStore()
  const timelineRef = useRef<HTMLDivElement>(null)

  // Auto-scroll to latest event
  useEffect(() => {
    if (timelineRef.current) {
      timelineRef.current.scrollTop = timelineRef.current.scrollHeight
    }
  }, [events])

  const getEventIcon = (type: string) => {
    switch (type) {
      case 'alert':
        return <Activity className="h-4 w-4" />
      case 'trade_opened':
        return <Target className="h-4 w-4 text-green-500" />
      case 'trade_closed':
        return <Target className="h-4 w-4 text-red-500" />
      case 'price':
        return <Activity className="h-3 w-3 text-gray-400" />
      default:
        return <Activity className="h-4 w-4" />
    }
  }

  const getEventColor = (type: string, data?: any) => {
    switch (type) {
      case 'alert':
        return data?.direction === 'bullish' ? 'text-green-600' : 'text-red-600'
      case 'trade_opened':
        return 'text-green-600'
      case 'trade_closed':
        return 'text-gray-600'
      case 'price':
        return 'text-gray-400'
      default:
        return 'text-gray-600'
    }
  }

  const getEventDescription = (event: any) => {
    switch (event.type) {
      case 'alert':
        return `${event.data.direction === 'bullish' ? '↑' : '↓'} ${event.data.ticker} ${
          event.data.direction
        } trade alert (${event.data.confidence})`
      case 'trade_opened':
        return `Opened ${event.data.option_type} ${event.data.strike} @ $${event.data.entry_price}`
      case 'trade_closed':
        return `Closed ${event.data.option_type} ${event.data.strike} (${event.data.exit_reason}): ${
          event.data.pnl >= 0 ? '+' : ''
        }${event.data.pnl_pct}%`
      case 'price':
        return `SPX ${event.data.price.toFixed(2)}`
      case 'level':
        return `Level update: ${event.data.name} @ ${event.data.price}`
      default:
        return event.type
    }
  }

  if (events.length === 0) {
    return (
      <Card className="p-4">
        <h3 className="font-semibold mb-2">Event Timeline</h3>
        <div className="text-center text-muted-foreground py-4">
          No events yet. Events will appear here during replay.
        </div>
      </Card>
    )
  }

  return (
    <Card className="p-4">
      <h3 className="font-semibold mb-3">Event Timeline</h3>

      <div
        ref={timelineRef}
        className="space-y-2 max-h-[400px] overflow-y-auto pr-2"
      >
        {events.map((event, index) => (
          <div
            key={index}
            className={`flex items-start gap-3 p-2 rounded hover:bg-muted/50 ${
              event.type === 'price' ? 'opacity-50' : ''
            }`}
          >
            <div className={`mt-0.5 ${getEventColor(event.type, event.data)}`}>
              {getEventIcon(event.type)}
            </div>

            <div className="flex-1 min-w-0">
              <div className="flex items-baseline gap-2">
                <span className="text-xs text-muted-foreground font-mono">
                  {new Date(event.timestamp).toLocaleTimeString('en-US', {
                    hour: '2-digit',
                    minute: '2-digit',
                    second: '2-digit',
                    timeZone: 'America/Los_Angeles',
                  })}
                </span>
                <span className={`text-sm ${getEventColor(event.type, event.data)}`}>
                  {getEventDescription(event)}
                </span>
              </div>

              {event.data.message && event.type === 'alert' && (
                <div className="text-xs text-muted-foreground mt-0.5 truncate">
                  {event.data.message}
                </div>
              )}
            </div>
          </div>
        ))}
      </div>
    </Card>
  )
}
