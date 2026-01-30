import { api } from '@/api/client'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { usePendingTradeStore } from '@/stores/usePendingTradeStore'
import { AlertTriangle, Clock } from 'lucide-react'
import { useState } from 'react'
import { DirectionBadge } from './DirectionBadge'

export function TradeConfirmationModal() {
  const { pendingTrade, clearPendingTrade } = usePendingTradeStore()
  const [confirming, setConfirming] = useState(false)
  const [declining, setDeclining] = useState(false)

  if (!pendingTrade) return null

  const { alert, qualified_confidence, qualification_tags, reason } = pendingTrade

  const handleConfirm = async () => {
    setConfirming(true)
    try {
      await api.confirmTrade({
        alert_id: pendingTrade.alert_id,
        action: 'confirm',
        alert: pendingTrade.alert,
        qualified_confidence: pendingTrade.qualified_confidence,
        qualification_tags: pendingTrade.qualification_tags,
      })
      clearPendingTrade()
    } catch (error) {
      console.error('Failed to confirm trade:', error)
      alert('Failed to confirm trade. Please try again.')
    } finally {
      setConfirming(false)
    }
  }

  const handleDecline = async () => {
    setDeclining(true)
    try {
      await api.confirmTrade({
        alert_id: pendingTrade.alert_id,
        action: 'decline',
        alert: pendingTrade.alert,
        qualified_confidence: pendingTrade.qualified_confidence,
        qualification_tags: pendingTrade.qualification_tags,
      })
      clearPendingTrade()
    } catch (error) {
      console.error('Failed to decline trade:', error)
    } finally {
      setDeclining(false)
    }
  }

  return (
    <Dialog open={!!pendingTrade} onOpenChange={(open) => !open && clearPendingTrade()}>
      <DialogContent className='sm:max-w-md'>
        <DialogHeader>
          <DialogTitle className='flex items-center gap-2'>
            <Clock className='h-5 w-5 text-amber-500' />
            Trade Confirmation Required
          </DialogTitle>
          <DialogDescription>
            This trade opportunity occurred after the last entry time.
          </DialogDescription>
        </DialogHeader>

        <div className='space-y-4'>
          {/* Reason */}
          <div className='flex items-center gap-2 p-3 bg-amber-500/10 border border-amber-500/30 rounded'>
            <AlertTriangle className='h-4 w-4 text-amber-500' />
            <span className='text-sm text-amber-600 dark:text-amber-400'>
              {reason === 'past last entry time' ? 'Past Last Entry Time' : reason}
            </span>
          </div>

          {/* Trade Details */}
          <div className='space-y-3 p-4 bg-muted/50 rounded-lg border'>
            <div className='flex items-center justify-between'>
              <span className='text-sm text-muted-foreground'>Direction</span>
              <DirectionBadge direction={alert.direction} />
            </div>

            <div className='flex items-center justify-between'>
              <span className='text-sm text-muted-foreground'>Ticker</span>
              <span className='font-mono font-semibold'>{alert.ticker}</span>
            </div>

            <div className='flex items-center justify-between'>
              <span className='text-sm text-muted-foreground'>Price</span>
              <span className='font-mono font-semibold'>${alert.price.toFixed(2)}</span>
            </div>

            <div className='flex items-center justify-between'>
              <span className='text-sm text-muted-foreground'>Confidence</span>
              <div className='flex items-center gap-2'>
                {alert.confidence !== qualified_confidence && (
                  <span className='text-xs text-muted-foreground line-through'>
                    {alert.confidence}
                  </span>
                )}
                <span
                  className={`font-semibold ${
                    qualified_confidence >= 75
                      ? 'text-green-600'
                      : qualified_confidence >= 50
                      ? 'text-yellow-600'
                      : 'text-red-600'
                  }`}
                >
                  {qualified_confidence}
                </span>
              </div>
            </div>

            {qualification_tags && qualification_tags.length > 0 && (
              <div className='flex items-start justify-between'>
                <span className='text-sm text-muted-foreground'>Tags</span>
                <div className='flex flex-wrap gap-1 justify-end max-w-[200px]'>
                  {qualification_tags.map((tag) => (
                    <span
                      key={tag}
                      className='text-xs px-1.5 py-0.5 rounded bg-primary/10 text-primary border border-primary/20'
                    >
                      {tag}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Action Buttons */}
          <div className='flex gap-2'>
            <Button
              variant='outline'
              className='flex-1'
              onClick={handleDecline}
              disabled={confirming || declining}
            >
              {declining ? 'Declining...' : 'Decline'}
            </Button>
            <Button
              variant='default'
              className='flex-1'
              onClick={handleConfirm}
              disabled={confirming || declining}
            >
              {confirming ? 'Confirming...' : 'Confirm Trade'}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
