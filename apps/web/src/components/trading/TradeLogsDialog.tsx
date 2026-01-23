import { useState, useEffect } from 'react'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { api } from '@/api/client'

interface TradeLog {
  id: string
  log: string
  context_time_at: string
  created_at: string
}

interface TradeLogsDialogProps {
  isOpen: boolean
  onClose: () => void
  tradeId: string
  ticker: string
}

function formatLogTime(timestamp: string): string {
  const date = new Date(timestamp)
  return date.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  })
}

function getLogStyle(log: string): string {
  if (log.startsWith('OPENED:')) return 'text-blue-400'
  if (log.startsWith('CLOSED:')) return 'text-purple-400'
  if (log.startsWith('EXIT TRIGGERED:')) return 'text-yellow-400'
  if (log.startsWith('BREAKEVEN TRIGGERED:')) return 'text-cyan-400'
  if (log.startsWith('TRAILING ACTIVATED:')) return 'text-orange-400'
  if (log.startsWith('EMA TRACKING:')) return 'text-muted-foreground'
  if (log.startsWith('STOP EDITED:') || log.startsWith('TARGET EDITED:')) return 'text-amber-400'
  return 'text-foreground'
}

export function TradeLogsDialog({ isOpen, onClose, tradeId, ticker }: TradeLogsDialogProps) {
  const [logs, setLogs] = useState<TradeLog[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!isOpen || !tradeId) return

    let cancelled = false

    const fetchLogs = async () => {
      setLoading(true)
      setError(null)
      try {
        const response = await api.getTradeLogs(tradeId)
        if (!cancelled) {
          setLogs(response.logs)
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load logs')
        }
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    }

    fetchLogs()

    return () => {
      cancelled = true
    }
  }, [isOpen, tradeId])

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-2xl max-h-[80vh] overflow-hidden flex flex-col">
        <DialogHeader>
          <DialogTitle>Trade Log - {ticker}</DialogTitle>
        </DialogHeader>

        <div className="flex-1 overflow-y-auto">
          {loading ? (
            <div className="flex items-center justify-center py-8">
              <span className="text-muted-foreground">Loading logs...</span>
            </div>
          ) : error ? (
            <div className="flex items-center justify-center py-8">
              <span className="text-red-500">{error}</span>
            </div>
          ) : logs.length === 0 ? (
            <div className="flex items-center justify-center py-8">
              <span className="text-muted-foreground">No logs found for this trade</span>
            </div>
          ) : (
            <div className="space-y-2 font-mono text-sm">
              {logs.map((log) => (
                <div key={log.id} className="flex gap-3 py-1 border-b border-border/50">
                  <span className="text-muted-foreground whitespace-nowrap">
                    {formatLogTime(log.context_time_at)}
                  </span>
                  <span className={getLogStyle(log.log)}>{log.log}</span>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="text-xs text-muted-foreground pt-2 border-t">
          Trade ID: {tradeId}
        </div>
      </DialogContent>
    </Dialog>
  )
}
