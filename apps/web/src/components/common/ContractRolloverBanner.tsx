import { api } from '@/api/client'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import type { ContractRollover } from '@/types/system'
import { type ReactNode, useEffect, useState } from 'react'

/** Derive old (expiring) and new contract symbols from the rollover row */
function contractSymbols(r: ContractRollover): { old: string; new: string } {
  const nextMonth: Record<string, string> = { H: 'M', M: 'U', U: 'Z', Z: 'H' }
  const nextYearDelta: Record<string, number> = { H: 0, M: 0, U: 0, Z: 1 }

  const newMonth = nextMonth[r.expiry_month] ?? '?'
  const newYear = (r.expiry_year + (nextYearDelta[r.expiry_month] ?? 0)) % 10

  return {
    old: `${r.ticker}${r.expiry_month}${r.expiry_year % 10}`,
    new: `${r.ticker}${newMonth}${newYear}`,
  }
}

// Operator runbook surfaced on every rollover so the steps + caveats are at hand
// without digging. Source of truth: CLAUDE-data-architecture.md § "Contract
// Rollover Handling" / "Backtesting Across Roll Boundaries".
function WhatToDoNow({ newContracts }: { newContracts: string }) {
  return (
    <TooltipProvider delayDuration={100}>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type='button'
            className='ml-2 cursor-help font-semibold text-white underline underline-offset-2 hover:text-amber-200'
          >
            What To Do Now ⓘ
          </button>
        </TooltipTrigger>
        <TooltipContent
          side='bottom'
          className='max-w-xs space-y-2 border-blue-700 bg-blue-600 text-left text-white'
        >
          <ul className='list-disc space-y-1 pl-4'>
            <li>
              Switch TV charts to <strong>{newContracts}</strong> until TV converges (~1 day).
            </li>
            <li>Trading is halted until you dismiss the rollover (after CSV backfill).</li>
            <li>Don't backtest across the roll until after convergence + CSV backfill.</li>
          </ul>
          <div className='text-xs opacity-80'>
            Details: CLAUDE-data-architecture.md → Contract Rollover Handling
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}

export function ContractRolloverBanner() {
  const [rollovers, setRollovers] = useState<ContractRollover[]>([])

  useEffect(() => {
    const checkStatus = async () => {
      try {
        const data = await api.getStatus(true)
        setRollovers(data.active_rollovers ?? [])
      } catch {
        setRollovers([])
      }
    }

    checkStatus()
    // Re-check every 5 minutes
    const interval = setInterval(checkStatus, 5 * 60 * 1000)
    return () => clearInterval(interval)
  }, [])

  if (rollovers.length === 0) return null

  // MES & MNQ roll together — collapse to a single line keyed off the most urgent
  // state rather than one line per contract.
  const active = rollovers.filter((r) => r.detected_at && !r.dismissed_at)
  const pending = active.filter((r) => !r.tv_converged_at)
  const converged = active.filter((r) => r.tv_converged_at)
  const upcoming = rollovers.filter((r) => !r.detected_at)

  const newContracts = (pending.length ? pending : converged.length ? converged : upcoming)
    .map((r) => contractSymbols(r).new)
    .join(' / ')

  const needsAction = active.length > 0
  const bgColor = needsAction ? 'bg-amber-600 border-amber-700' : 'bg-indigo-600 border-indigo-700'

  let body: ReactNode = null
  if (pending.length) {
    body = (
      <span className='text-amber-100'>
        Quarterly contract rollover detected from IBKR prices.
        <WhatToDoNow newContracts={newContracts} />
      </span>
    )
  } else if (converged.length) {
    body = (
      <span className='text-amber-100'>
        Quarterly contract rollover — TV converged.
        <strong className='ml-1 text-white'>Run CSV backfill for all indicators.</strong>
        <WhatToDoNow newContracts={newContracts} />
      </span>
    )
  } else if (upcoming.length) {
    body = (
      <span className='text-indigo-100'>
        Quarterly contract rollover expected{' '}
        {upcoming[0].roll_date}. Positions force-close & trading halts at EOD before the roll.
      </span>
    )
  }

  if (!body) return null

  return (
    <div
      className={`${bgColor} flex items-center justify-center border-b-2 px-6 py-3 text-white shadow-lg`}
    >
      <div className='flex items-center gap-3'>
        <span className='text-2xl'>🔄</span>
        <div className='text-center'>{body}</div>
      </div>
    </div>
  )
}
