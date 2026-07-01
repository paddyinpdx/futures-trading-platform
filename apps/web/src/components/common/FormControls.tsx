import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Copy } from 'lucide-react'
import type { KeyboardEvent } from 'react'
import type * as React from 'react'

// Commit single-line text/number/time edits on Enter (blur triggers the onBlur save).
// eslint-disable-next-line react-refresh/only-export-components -- shared form helper co-located with the controls
export const blurOnEnter = (e: KeyboardEvent<HTMLInputElement>) => {
  if (e.key === 'Enter') e.currentTarget.blur()
}

export function Section(
  { title, action, children }: {
    title: string
    action?: React.ReactNode
    children: React.ReactNode
  },
) {
  return (
    <div className='space-y-4'>
      <div className='flex items-center gap-3'>
        <h3 className='text-lg font-semibold'>{title}</h3>
        {action}
      </div>
      {children}
    </div>
  )
}

export function Label(
  { children, className, htmlFor, path }: {
    children: React.ReactNode
    className?: string
    htmlFor?: string
    path?: string
  },
) {
  const label = (
    <label htmlFor={htmlFor} className={className ?? 'text-sm text-muted-foreground'}>
      {children}
    </label>
  )
  if (!path) return label
  return <PathTip path={path}>{label}</PathTip>
}

// Wraps any control (input/select/radio/span) in the copy-the-json-field hovertip.
// Use directly on value inputs that don't have an adjacent path-bearing <Label>,
// so every setting exposes its JSON path.
export function PathTip({ path, children }: { path: string; children: React.ReactNode }) {
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>{children}</TooltipTrigger>
        <TooltipContent
          side='top'
          className='bg-blue-600 text-white border-blue-600 font-mono text-xs'
        >
          <span className='inline-flex items-center gap-1.5'>
            {path}
            <Copy
              size={11}
              className='cursor-pointer opacity-70 hover:opacity-100 shrink-0'
              onClick={(e) => {
                e.stopPropagation()
                navigator.clipboard.writeText(path)
              }}
            />
          </span>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}
