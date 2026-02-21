import { api } from '@/api/client'
import { useEffect, useState } from 'react'

export function FomcWarningBanner() {
  const [isFomcDay, setIsFomcDay] = useState(false)

  useEffect(() => {
    const checkStatus = async () => {
      try {
        const data = await api.getStatus(true)
        setIsFomcDay(data.is_fomc_day === true)
      } catch {
        setIsFomcDay(false)
      }
    }

    checkStatus()
  }, [])

  if (!isFomcDay) return null

  return (
    <div className='bg-amber-600 text-white px-6 py-3 flex items-center justify-center shadow-lg border-b-2 border-amber-700'>
      <div className='flex items-center gap-3'>
        <span className='text-2xl'>⚠️</span>
        <div className='text-center'>
          <span className='font-bold'>FOMC Day</span>
          <span className='mx-2'>—</span>
          <span className='text-amber-100'>
            Expect chop, quiet, then wild swings. Consider not trading.
          </span>
        </div>
      </div>
    </div>
  )
}
