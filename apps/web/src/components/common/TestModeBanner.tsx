import { useSystemStore } from '@/stores/useSystemStore'
import { AlertTriangle } from 'lucide-react'

export function TestModeBanner() {
  const { mockTimeEnabled, mockTime } = useSystemStore()

  if (!mockTimeEnabled) return null

  return (
    <div className='bg-orange-500 text-white py-2 px-4 text-center font-semibold flex items-center justify-center gap-2'>
      <AlertTriangle size={20} />
      <span>TEST MODE: RTH day starts at {mockTime}</span>
      <AlertTriangle size={20} />
    </div>
  )
}
