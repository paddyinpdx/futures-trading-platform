import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import type { EmatagPrimeStale } from '@/types/backtest'
import { AlertTriangle, Copy } from 'lucide-react'
import { toast } from 'sonner'

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  payload: EmatagPrimeStale
  onRunAnyway: () => void // re-issues the backtest with force_stale_ematag
}

const REASON: Record<EmatagPrimeStale['status'], string> = {
  missing: 'No primed EMATAG alert set exists for this run.',
  stale: 'The EMATAG alert set is out of date.',
  window_mismatch: "The primed window doesn't cover this run's date range.",
}

export function EmatagPrimeStaleModal({ open, onOpenChange, payload, onRunAnyway }: Props) {
  const copy = (s: string) => {
    void navigator.clipboard.writeText(s)
    toast.success('Copied')
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='sm:max-w-lg'>
        <DialogHeader>
          <DialogTitle className='flex items-center gap-2'>
            <AlertTriangle className='h-5 w-5 text-amber-500' />
            EMATAG alerts are out of date
          </DialogTitle>
        </DialogHeader>

        <div className='space-y-4 text-sm'>
          <p className='text-muted-foreground'>{REASON[payload.status]}</p>

          {/* What changed — and which profile setting (if any) caused it */}
          {payload.causes.length > 0 && (
            <div className='space-y-2'>
              <div className='text-xs font-medium uppercase text-muted-foreground'>
                What changed
              </div>
              {payload.causes.map((c, i) =>
                c.kind === 'profile_setting'
                  ? (
                    <div
                      key={i}
                      className='flex items-center justify-between gap-3 rounded-md border px-3 py-2'
                    >
                      <div className='min-w-0'>
                        <div>{c.label}</div>
                        {c.path && (
                          <code
                            className='cursor-pointer text-xs text-muted-foreground'
                            title='Copy path'
                            onClick={() => copy(c.path!)}
                          >
                            {c.path}
                          </code>
                        )}
                      </div>
                      <div className='whitespace-nowrap font-mono text-xs'>
                        <span className='text-muted-foreground'>{String(c.primed)}</span>
                        {' → '}
                        <span className='font-medium'>{String(c.current)}</span>
                      </div>
                    </div>
                  )
                  : (
                    <div
                      key={i}
                      className='rounded-md border border-dashed px-3 py-2 text-xs italic text-muted-foreground'
                    >
                      Not a profile change — {c.label}
                    </div>
                  )
              )}
            </div>
          )}

          {payload.primed && (
            <p className='text-xs text-muted-foreground'>
              Last primed {new Date(payload.primed.backfilled_at).toLocaleString()} for{' '}
              {payload.primed.window[0]} → {payload.primed.window[1]}.
            </p>
          )}

          {/* What to do */}
          <div className='rounded-md bg-muted/50 p-3'>
            <div className='mb-1 text-xs text-muted-foreground'>
              Run this in your Claude session, then click Run again:
            </div>
            <div className='flex items-center justify-between gap-2'>
              <code className='text-sm'>{payload.skill_hint}</code>
              <Button variant='ghost' size='icon' onClick={() => copy(payload.skill_hint)}>
                <Copy className='h-4 w-4' />
              </Button>
            </div>
          </div>
        </div>

        <DialogFooter className='gap-2'>
          <Button
            variant='outline'
            onClick={() => {
              onOpenChange(false)
              onRunAnyway()
            }}
          >
            Run anyway
          </Button>
          <Button onClick={() => onOpenChange(false)}>Close</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
