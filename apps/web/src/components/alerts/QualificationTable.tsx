import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { cn } from '@/lib/utils'

interface QualificationStep {
  check: string
  effect: string
  score_after: number
  against?: string | null
  reported_at?: string | null
}

export interface QualificationTrace {
  signal: {
    direction: string
    original_confidence: number
  }
  steps: QualificationStep[]
  result: {
    action: string
    final_confidence: number
    change: string
  }
}

interface QualificationTableProps {
  trace: QualificationTrace
  isOpen: boolean
  onClose: () => void
  ticker?: string
}

function getEffectColor(effect: string): string {
  if (effect.startsWith('BLOCKED')) {
    return 'text-red-600 dark:text-red-400 font-semibold'
  }
  if (effect.startsWith('+')) {
    return 'text-green-600 dark:text-green-400'
  }
  if (effect.startsWith('-')) {
    return 'text-red-600 dark:text-red-400'
  }
  // "Pass" or neutral effects
  return 'text-muted-foreground'
}

export function QualificationTable({ trace, isOpen, onClose, ticker }: QualificationTableProps) {
  // Check if this is the old flowchart format (has 'nodes' instead of 'steps')
  const isOldFormat = trace && 'nodes' in trace && !('steps' in trace)

  // Guard against malformed trace data
  if (!trace?.signal || !trace?.result || !trace?.steps) {
    return (
      <Dialog open={isOpen} onOpenChange={onClose}>
        <DialogContent className='max-w-md'>
          <DialogHeader>
            <DialogTitle>Trade Alert Qualification</DialogTitle>
            <DialogDescription>
              {isOldFormat
                ? 'This alert uses an older data format. New alerts will show detailed qualification steps.'
                : 'No qualification data available for this alert.'}
            </DialogDescription>
          </DialogHeader>
        </DialogContent>
      </Dialog>
    )
  }

  const totalChange = trace.result.final_confidence - trace.signal.original_confidence

  // Helper to format the reported_at timestamp
  const formatReportedAt = (isoString: string | null | undefined): string => {
    if (!isoString) return '-'
    try {
      const date = new Date(isoString)
      return date.toLocaleTimeString('en-US', {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false,
      })
    } catch {
      return '-'
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent className='max-w-4xl max-h-[80vh] overflow-y-auto'>
        <DialogHeader>
          <DialogTitle>Trade Alert Qualification</DialogTitle>
          <DialogDescription>
            {ticker && (
              <span>
                {ticker} - {trace.signal.direction.toUpperCase()} Trade Alert
                <span className='ml-3'>
                  {trace.signal.original_confidence} &rarr; {trace.result.final_confidence} (
                  <span
                    className={cn(
                      totalChange > 0 ? 'text-green-500' : totalChange < 0 ? 'text-red-500' : '',
                    )}
                  >
                    {trace.result.change}
                  </span>
                  )
                </span>
              </span>
            )}
          </DialogDescription>
        </DialogHeader>

        <div className='py-2'>
          <table className='w-full text-sm'>
            <thead>
              <tr className='border-b'>
                <th className='text-left py-2 px-3 font-semibold text-muted-foreground'>Check</th>
                <th className='text-left py-2 px-3 font-semibold text-muted-foreground'>Against</th>
                <th className='text-left py-2 px-3 font-semibold text-muted-foreground'>
                  Reported At
                </th>
                <th className='text-left py-2 px-3 font-semibold text-muted-foreground'>Effect</th>
                <th className='text-right py-2 px-3 font-semibold text-muted-foreground'>Score</th>
              </tr>
            </thead>
            <tbody>
              {trace.steps.map((step, idx) => (
                <tr key={idx} className='border-b border-border/50 hover:bg-muted/30'>
                  <td className='py-2 px-3'>{step.check}</td>
                  <td className='py-2 px-3 text-muted-foreground font-mono text-xs'>
                    {step.against || '-'}
                  </td>
                  <td className='py-2 px-3 text-muted-foreground font-mono text-xs'>
                    {formatReportedAt(step.reported_at)}
                  </td>
                  <td className={cn('py-2 px-3', getEffectColor(step.effect))}>{step.effect}</td>
                  <td className='py-2 px-3 text-right font-mono'>{step.score_after}</td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr className='bg-muted/50 font-semibold'>
                <td className='py-2 px-3'>
                  Result:{' '}
                  <span
                    className={cn(
                      trace.result.action === 'trade' || trace.result.action === 'qualified'
                        ? 'text-green-600 dark:text-green-400'
                        : 'text-red-600 dark:text-red-400',
                    )}
                  >
                    {/* Display consistent terminology regardless of old/new format */}
                    {trace.result.action === 'trade'
                      ? 'QUALIFIED'
                      : trace.result.action === 'skip'
                      ? 'DISQUALIFIED'
                      : trace.result.action.toUpperCase()}
                  </span>
                </td>
                <td className='py-2 px-3'></td>
                <td className='py-2 px-3'></td>
                <td
                  className={cn(
                    'py-2 px-3',
                    totalChange > 0
                      ? 'text-green-600 dark:text-green-400'
                      : totalChange < 0
                      ? 'text-red-600 dark:text-red-400'
                      : '',
                  )}
                >
                  {trace.result.change}
                </td>
                <td className='py-2 px-3 text-right font-mono'>{trace.result.final_confidence}</td>
              </tr>
            </tfoot>
          </table>
        </div>
      </DialogContent>
    </Dialog>
  )
}
