import { api } from '@/api/client'
import type { ContractRollover } from '@/types/system'
import { useEffect, useState } from 'react'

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

function RolloverStatus({ r }: { r: ContractRollover }) {
  const { old: oldContract, new: newContract } = contractSymbols(r)

  if (r.detected_at && !r.tv_converged_at) {
    // Detected but TV hasn't converged yet
    return (
      <span className='text-amber-100'>
        <strong>{r.ticker}:</strong> Rollover detected ({oldContract} →{' '}
        {newContract}). Alert prices being adjusted. Waiting for TV convergence.
      </span>
    )
  }

  if (r.detected_at && r.tv_converged_at && !r.dismissed_at) {
    // TV converged, awaiting backfill
    return (
      <span className='text-amber-100'>
        <strong>{r.ticker}:</strong> TV converged ({oldContract} → {newContract}).
        <strong className='text-white ml-1'>Do CSV backfill for all indicators.</strong>
      </span>
    )
  }

  if (!r.detected_at) {
    // Upcoming roll (within 3 days)
    return (
      <span className='text-indigo-100'>
        <strong>{r.ticker}:</strong> Contract rollover expected {r.roll_date} ({oldContract} →{' '}
        {newContract}). Trades will be halted at EOD before roll.
      </span>
    )
  }

  return null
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

  // Determine banner color based on urgency
  const needsAction = rollovers.some((r) => r.detected_at && !r.dismissed_at)
  const bgColor = needsAction ? 'bg-amber-600 border-amber-700' : 'bg-indigo-600 border-indigo-700'

  return (
    <div
      className={`${bgColor} text-white px-6 py-3 flex items-center justify-center shadow-lg border-b-2`}
    >
      <div className='flex items-center gap-3'>
        <span className='text-2xl'>🔄</span>
        <div className='text-center space-y-1'>
          {rollovers.map((r) => (
            <div key={r.id}>
              <RolloverStatus r={r} />
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
