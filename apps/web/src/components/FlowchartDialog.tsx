import { useState, useEffect } from 'react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { FlowchartViewer } from './FlowchartViewer'
import { api } from '@/api/client'
import { Loader2 } from 'lucide-react'

interface FlowchartDialogProps {
  alertId: string
  isOpen: boolean
  onClose: () => void
  ticker?: string
  direction?: string
}

export function FlowchartDialog({
  alertId,
  isOpen,
  onClose,
  ticker,
  direction,
}: FlowchartDialogProps) {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [flowchart, setFlowchart] = useState<string>('')
  const [metadata, setMetadata] = useState<any>(null)

  useEffect(() => {
    if (isOpen && alertId) {
      loadFlowchart()
    }
  }, [isOpen, alertId])

  const loadFlowchart = async () => {
    setLoading(true)
    setError(null)

    try {
      const result = await api.getAlertFlowchart(alertId, 'mermaid')

      if ('error' in result) {
        setError((result as any).error)
      } else {
        setFlowchart(result.flowchart as string)
        setMetadata(result.metadata)
      }
    } catch (err) {
      console.error('Failed to load flowchart:', err)
      setError('Failed to load flowchart')
    } finally {
      setLoading(false)
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className="max-w-6xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Signal Qualification Flowchart</DialogTitle>
          <DialogDescription>
            {ticker && direction && (
              <span>
                {ticker} - {direction.toUpperCase()} Signal
                {metadata && (
                  <span className="ml-3">
                    {metadata.original_confidence}% → {metadata.final_confidence}% (
                    <span
                      className={
                        metadata.total_adjustment > 0
                          ? 'text-green-500'
                          : metadata.total_adjustment < 0
                          ? 'text-red-500'
                          : ''
                      }
                    >
                      {metadata.total_adjustment > 0 ? '+' : ''}
                      {metadata.total_adjustment}
                    </span>
                    )
                  </span>
                )}
              </span>
            )}
          </DialogDescription>
        </DialogHeader>

        <div className="py-4">
          {loading && (
            <div className="flex items-center justify-center py-12">
              <Loader2 className="w-8 h-8 animate-spin text-muted-foreground" />
              <span className="ml-3 text-muted-foreground">Loading flowchart...</span>
            </div>
          )}

          {error && (
            <div className="flex items-center justify-center py-12">
              <p className="text-red-500">{error}</p>
            </div>
          )}

          {!loading && !error && flowchart && (
            <div className="bg-card border rounded-lg p-4 overflow-auto">
              <FlowchartViewer diagram={flowchart} />
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
