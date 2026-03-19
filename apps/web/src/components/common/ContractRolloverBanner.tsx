import { api } from '@/api/client'
import type { ContractRollover } from '@/types/system'
import { useEffect, useState } from 'react'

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
  }, [])

  if (rollovers.length === 0) return null

  return (
    <div className='bg-indigo-600 text-white px-6 py-3 flex items-center justify-center shadow-lg border-b-2 border-indigo-700'>
      <div className='flex items-center gap-3'>
        <span className='text-2xl'>🔄</span>
        <div className='text-center'>
          <span className='font-bold'>Contract Rollover</span>
          <span className='mx-2'>—</span>
          <span className='text-indigo-100'>
            {rollovers.map((r) => `${r.ticker}: ${r.old_contract} → ${r.new_contract}`).join(', ')}
            . Move TV alerts to new contract until continuous contract updates.
          </span>
        </div>
      </div>
    </div>
  )
}
