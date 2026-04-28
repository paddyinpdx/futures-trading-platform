import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Info } from 'lucide-react'

const RTH_DATE_TOOLTIP =
  'This date is the calendar date for an RTH session, and starts at 15:00 PT on the previous calendar day.'

interface RthDateLabelProps {
  /** Override the full label (e.g., "RTH Start", "RTH End"). Default "RTH Date". */
  label?: string
}

/** "RTH Date:" label + info icon explaining the 15:00 PT session boundary. */
export function RthDateLabel({ label = 'RTH Date' }: RthDateLabelProps) {
  return (
    <span className='inline-flex items-center gap-1.5 text-sm text-muted-foreground'>
      {label}:
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <span className='cursor-help shrink-0 inline-flex' aria-label='RTH date info'>
              <Info size={14} className='text-muted-foreground' />
            </span>
          </TooltipTrigger>
          <TooltipContent className='bg-blue-600 text-white border-blue-600 max-w-sm'>
            <p>{RTH_DATE_TOOLTIP}</p>
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </span>
  )
}
